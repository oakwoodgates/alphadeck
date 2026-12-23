"""The state read of a platform value: for a company and a value type, the value the meters show and its state,
plus a newer candidate awaiting the steward beside a shown value.

The value is read exactly as the meters read it, then ``pick_current``; the state is ``derive_state``'s. A
candidate is never a value. A withheld share count keeps its picked ``value`` but has no ``meter_value``.
Read-only, no lock: a writer re-reads the state inside the company write lock."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
from typing import Any
from uuid import UUID

import psycopg

from domain.market_time import market_today
from domain.platform_values import (
    FACT_TYPES,
    DerivedState,
    FactType,
    ValueState,
    derive_state,
    machine_replacement,
    open_flag,
    pick_current,
)
from domain.scopes import DATA_TENANT_ID
from platform_values import stale
from repositories import platform_value_repo as repo
from repositories import stale_company_repo as stale_repo

# How many candidates and decisions a company read carries per type (newest first).
CANDIDATES_SHOWN = 20
DECISIONS_SHOWN = 50


def winners(
    conn: psycopg.Connection,
    security_id: UUID,
    fact_type: FactType,
    *,
    asof: date | None = None,
    known_at: datetime | None = None,
) -> list[Mapping[str, Any]]:
    """The rows the meters read for (company, type) on the data tenant, as of ``asof`` (default today's market
    date) and ``known_at``. ``pick_current`` over these is the value shown."""
    from signals.base import PointInTimeData  # the meters' own accessor

    pit = PointInTimeData(
        conn,
        asof=asof or market_today(),
        known_at=known_at,
        workspace=DATA_TENANT_ID,  # a DATA-only view: the two tables live in the data tenant
        basket=[security_id],
    )
    if fact_type == "shares_outstanding":
        return pit.shares_outstanding_facts(security_id)
    return pit.cash_burn_facts(security_id)


def read_states(
    conn: psycopg.Connection,
    security_ids: Iterable[UUID],
    fact_type: FactType,
    *,
    asof: date | None = None,
) -> dict[UUID, DerivedState]:
    """``{security_id: DerivedState}`` for one value type, one entry per id, in a fixed number of queries whatever
    the set's size. The answer per company matches a one-company read."""
    from signals.base import PointInTimeData  # the meters' own accessor

    ids = list(dict.fromkeys(security_ids))
    if not ids:
        return {}
    day = asof or market_today()
    pit = PointInTimeData(conn, asof=day, workspace=DATA_TENANT_ID, basket=ids)
    facts = (
        pit.shares_outstanding_facts if fact_type == "shares_outstanding" else pit.cash_burn_facts
    )
    cands = repo.latest_candidates(conn, ids, fact_type)
    # the flag that waits may be older than the newest candidate: a newer empty read never hides it (``open_flag``)
    flags = repo.flag_and_settled_candidates(conn, ids, fact_type)
    standing = repo.standing_decisions_for_candidates(
        conn,
        [c["id"] for c in cands.values()]
        + [f["flag"]["id"] for f in flags.values() if "flag" in f],
    )
    pins = repo.latest_pins(conn, ids, fact_type)
    # a share count the steward withheld: one more query, share counts only
    held = stale.withhold_rows(conn, ids) if fact_type == "shares_outstanding" else {}
    out: dict[UUID, DerivedState] = {}
    for sid in ids:
        cand = cands.get(sid)
        decision = standing.get(cand["id"]) if cand is not None else None
        pin = pins.get(sid)
        picked = pick_current(facts(sid), not_after=day)
        mine = flags.get(sid, {})
        flag = mine.get("flag")
        flag_decision = standing.get(flag["id"]) if flag is not None else None
        st = derive_state(
            picked=picked,
            candidate=cand,
            candidate_decision=decision["action"] if decision is not None else None,
            pinned=pin is not None and pin["action"] == "pin",
            waiting=open_flag(
                newest_flag=flag,
                flag_decision=flag_decision["action"] if flag_decision is not None else None,
                newest_settled=mine.get("settled"),
            ),
        )
        if stale.withholds(held.get(sid), picked):
            st = replace(st, withheld=True)
        out[sid] = st
    return out


def read_state(
    conn: psycopg.Connection,
    security_id: UUID,
    fact_type: FactType,
    *,
    asof: date | None = None,
) -> DerivedState:
    """``read_states`` for one company, so there is one way to read a state."""
    return read_states(conn, [security_id], fact_type, asof=asof)[security_id]


@dataclass(frozen=True)
class TypeValues:
    """One value type of a company: its ``state`` and the steward's working set. ``pin`` is the newest pin event,
    None when never pinned."""

    fact_type: FactType
    state: DerivedState
    versions: list[dict]
    candidates: list[dict]
    decisions: list[dict]
    pin: dict | None = None


@dataclass(frozen=True)
class CompanyValues:
    """Both platform values of one company, for the steward."""

    security_id: UUID
    ticker: str | None
    name: str | None
    shares: TypeValues
    cash_burn: TypeValues


def read_company(
    conn: psycopg.Connection, security_id: UUID, *, asof: date | None = None
) -> CompanyValues:
    """Both values of one company with their versions, candidates and decisions. ``LookupError`` for a company the
    master does not hold."""
    master = repo.companies(conn, [security_id]).get(security_id)
    if master is None:
        raise LookupError(f"no company with id {security_id}")
    day = asof or market_today()
    by_type = {
        ft: TypeValues(
            fact_type=ft,
            state=read_state(conn, security_id, ft, asof=day),
            versions=repo.versions(conn, security_id, ft),
            candidates=repo.candidates_for(conn, security_id, ft, limit=CANDIDATES_SHOWN),
            decisions=repo.decisions_for(conn, security_id, ft, limit=DECISIONS_SHOWN),
            pin=repo.latest_pin(conn, security_id, ft),
        )
        for ft in FACT_TYPES
    }
    return CompanyValues(
        security_id=security_id,
        ticker=master["ticker"],
        name=master["name"],
        shares=by_type["shares_outstanding"],
        cash_burn=by_type["cash_burn"],
    )


@dataclass(frozen=True)
class AwaitingItem:
    """One company-and-type with an open flag the steward has not decided: no value is shown, or the candidate is
    newer than the value shown."""

    security_id: UUID
    ticker: str | None
    name: str | None
    fact_type: FactType
    candidate: dict
    state: DerivedState


def awaiting(
    conn: psycopg.Connection, *, limit: int | None = 200, asof: date | None = None
) -> list[AwaitingItem]:
    """The steward's queue, newest candidate first, at most ``limit`` (None = all): each flag the state says still
    waits. A value-less ``no-current-sec-count`` candidate of a company with an applying stale-company decision
    waits on the Stale companies tab instead. The number of queries does not grow with the list."""
    from ingest.edgar.share_age import NO_CURRENT_SEC_COUNT

    day = asof or market_today()
    # the raw list can hold flags the state drops (older than the value shown), so it is read whole and cut here
    rows = repo.awaiting(conn, limit=None)
    states: dict[str, dict[UUID, DerivedState]] = {}
    for ft in FACT_TYPES:
        ids = [r["security_id"] for r in rows if r["fact_type"] == ft]
        states[ft] = read_states(conn, ids, ft, asof=day)
    no_count = [
        r["security_id"]
        for r in rows
        if r["fact_type"] == "shares_outstanding" and NO_CURRENT_SEC_COUNT in (r.get("flags") or ())
    ]
    stale_rows = stale_repo.standing(conn, no_count)
    out: list[AwaitingItem] = []
    for row in rows:
        fact_type: FactType = row["fact_type"]
        st = states[fact_type][row["security_id"]]
        shown = st.awaiting if st.state is ValueState.AWAITING_STEWARD else st.pending
        if shown is None or shown["id"] != row["id"]:
            continue  # quiet: an older candidate; the one shown has its own row
        if (
            st.value is None
            and row["security_id"] in stale_rows
            and NO_CURRENT_SEC_COUNT in (row.get("flags") or ())
            and stale.is_decided(stale.applying(stale_rows[row["security_id"]], None))
        ):
            continue  # quiet: it waits on the Stale companies tab, not here
        cand = {k: v for k, v in row.items() if k not in ("ticker", "name")}
        out.append(
            AwaitingItem(row["security_id"], row["ticker"], row["name"], fact_type, cand, st)
        )
        if limit is not None and len(out) >= limit:
            break
    return out


@dataclass(frozen=True)
class AwaitingCompany:
    """One company with anything waiting for the steward; a value that waits for nothing is None.
    ``waiting_since`` is the older waiting candidate's ``recorded_at``."""

    security_id: UUID
    ticker: str | None
    name: str | None
    shares: AwaitingItem | None
    cash_burn: AwaitingItem | None

    @property
    def waiting_since(self) -> datetime:
        return min(
            i.candidate["recorded_at"] for i in (self.shares, self.cash_burn) if i is not None
        )


def awaiting_companies(
    conn: psycopg.Connection, *, asof: date | None = None
) -> list[AwaitingCompany]:
    """``awaiting`` grouped into one row per company, in no promised order."""
    by_company: dict[UUID, dict[str, Any]] = {}
    for item in awaiting(conn, limit=None, asof=asof):
        row = by_company.setdefault(
            item.security_id,
            {"security_id": item.security_id, "ticker": item.ticker, "name": item.name},
        )
        row["shares" if item.fact_type == "shares_outstanding" else "cash_burn"] = item
    return [
        AwaitingCompany(
            security_id=r["security_id"],
            ticker=r["ticker"],
            name=r["name"],
            shares=r.get("shares"),
            cash_burn=r.get("cash_burn"),
        )
        for r in by_company.values()
    ]


@dataclass(frozen=True)
class AgedValue:
    """A share count shown past the age limit; it stays shown. ``since`` is the first day it was past the limit, at
    midnight UTC."""

    security_id: UUID
    value: Mapping[str, Any]
    age_days: int
    limit_days: int
    # the reason the steward recorded for this count on the Stale companies tab, else None
    stale_reason: str | None = None

    @property
    def since(self) -> datetime:
        day = self.value["valid_from"] + timedelta(days=self.limit_days + 1)
        return datetime(day.year, day.month, day.day, tzinfo=timezone.utc)


def aged_share_counts(
    conn: psycopg.Connection,
    *,
    asof: date | None = None,
    limit_days: int | None = None,
) -> dict[UUID, AgedValue]:
    """Every company whose shown share count is past the age limit (default
    ``ExtractorConfig.shares_max_age_days``) on ``asof``. A company with an applying stale-company decision is left
    out; one with only a recorded reason carries it."""
    from domain.config import DEFAULT_EXTRACTOR_CONFIG
    from ingest.edgar.share_age import past_age_limit

    day = asof or market_today()
    limit = DEFAULT_EXTRACTOR_CONFIG.shares_max_age_days if limit_days is None else limit_days
    ids = repo.share_counts_dated_before(conn, day - timedelta(days=limit), asof=day)
    stale_rows = stale_repo.standing(conn, ids)
    out: dict[UUID, AgedValue] = {}
    for sid, st in read_states(conn, ids, "shares_outstanding", asof=day).items():
        shown = st.meter_value
        if shown is None or not past_age_limit(shown["valid_from"], day, limit):
            continue  # quiet: no count shown, or one still inside the age limit
        row = stale.applying(stale_rows.get(sid), shown)
        if stale.is_decided(row):
            continue  # quiet: decided on the Stale companies tab
        reason = row["reason"] if row is not None else None
        out[sid] = AgedValue(sid, shown, (day - shown["valid_from"]).days, limit, reason)
    return out


@dataclass(frozen=True)
class ReplacedValue:
    """A steward's value the machine has since replaced: ``steward`` the steward's newest version, ``machine`` the
    machine version that replaced it (``domain.platform_values.machine_replacement``)."""

    security_id: UUID
    ticker: str | None
    name: str | None
    fact_type: FactType
    steward: Mapping[str, Any]
    machine: Mapping[str, Any]


def replaced_steward_values(
    conn: psycopg.Connection, *, asof: date | None = None
) -> list[ReplacedValue]:
    """Every company and type whose value shown on ``asof`` is the machine's, written over a value the steward
    set, newest replacement first. Read-only; a fixed number of queries."""
    day = asof or market_today()
    out: list[ReplacedValue] = []
    for ft in FACT_TYPES:
        by_company: dict[UUID, list[dict]] = {}
        for row in repo.versions_of_steward_set_companies(conn, ft):
            by_company.setdefault(row["security_id"], []).append(row)
        pairs = {
            sid: pair
            for sid, rows in by_company.items()
            if (pair := machine_replacement(rows)) is not None
        }
        for sid, st in read_states(conn, list(pairs), ft, asof=day).items():
            if st.value is None or st.ratifier != "machine":
                continue  # quiet: the steward's value, or another person's, is shown again
            old, new = pairs[sid]
            out.append(ReplacedValue(sid, old.get("ticker"), old.get("name"), ft, old, new))
    out.sort(key=lambda r: (r.machine["recorded_at"], str(r.machine["id"])), reverse=True)
    return out


__all__ = [
    "AgedValue",
    "aged_share_counts",
    "ReplacedValue",
    "replaced_steward_values",
    "CANDIDATES_SHOWN",
    "DECISIONS_SHOWN",
    "winners",
    "read_states",
    "read_state",
    "TypeValues",
    "CompanyValues",
    "read_company",
    "AwaitingItem",
    "awaiting",
    "AwaitingCompany",
    "awaiting_companies",
]
