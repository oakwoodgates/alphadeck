"""The user's read of platform values: each value's state as a plain user may read it, and the caller's own flag.

Who set a value is a kind, never an email, and a candidate awaiting the steward shows its filing and passages,
never its figure. A company a runway means nothing for gets no pace. It describes today with no as-of, so a dated
view must not use it. Another user's flag is never read."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any
from uuid import UUID

import psycopg
from psycopg.rows import dict_row

from domain import ads
from domain.burn_pace import RunwayPace, stored_pace
from domain.cash_currency import currency_symbol
from domain.platform_values import FACT_TYPES, DerivedState, FactType, ValueState
from domain.scopes import DATA_TENANT_ID
from platform_values import words
from platform_values.state import read_states
from platform_values.words import SetBy
from securities.business_type import runway_applies

# The value types a user flags here.
_FLAG_VALUE_TYPES: tuple[str, ...] = FACT_TYPES

# The caller's flag per (company, value type): the open one first, else the newest closed one. Only a user's flag:
# an audit finding filed under a steward is never "my flag".
_MY_FLAGS_SQL = (
    "SELECT DISTINCT ON (security_id, value_type) "
    "id, security_id, value_type, note, opened_at, closed_at, outcome, outcome_note "
    "FROM value_flag "
    "WHERE user_id = %s AND origin = 'user' AND security_id = ANY(%s) AND value_type = ANY(%s) AND value_ref = '' "
    "ORDER BY security_id, value_type, (closed_at IS NULL) DESC, closed_at DESC NULLS FIRST, "
    "opened_at DESC, id DESC"
)


@dataclass(frozen=True)
class MyFlag:
    """The caller's own flag on one value: open while ``closed_at`` is None."""

    id: UUID
    note: str | None
    opened_at: datetime
    closed_at: datetime | None
    outcome: str | None
    outcome_note: str | None


@dataclass(frozen=True)
class AppliedValue:
    """The value the meters show. A share count fills ``shares`` and the ADS fields; cash and burn fill the cash
    fields, in the stored ``currency`` (None = not recorded), and ``pace`` unless runway does not apply.
    """

    source: str | None
    source_ref: str | None
    valid_from: date
    filing_accepted: datetime | None
    set_at: datetime | None
    shares: float | None = None
    ads_ratio: int | float | None = (
        None  # ordinary shares per ADS, exact as stored (a fraction allowed)
    )
    ads_ratio_status: str | None = None
    ads_ratio_changes_on: date | None = None
    cash_usd: float | None = None
    quarterly_burn_usd: float | None = None
    investments_usd: float | None = None
    currency: str | None = None
    currency_symbol: str | None = None
    pace: RunwayPace | None = None


@dataclass(frozen=True)
class FilingRef:
    """A candidate as a user sees it: its filing, the user's line and, when awaiting, the located passages. Never
    a figure, a flag name or the candidate's note."""

    source_ref: str | None
    event_date: date | None
    filing_accepted: datetime | None
    line: str
    located_passages: tuple[Mapping[str, Any], ...] = ()


@dataclass(frozen=True)
class UserValue:
    """One value of one company, as a user reads it."""

    fact_type: FactType
    state: ValueState
    reason: str | None
    label: str
    set_by: SetBy | None
    value: AppliedValue | None
    annual_line: str | None
    pending: FilingRef | None
    awaiting: FilingRef | None
    my_flag: MyFlag | None


@dataclass(frozen=True)
class UserCompanyValues:
    """Both values of one company."""

    security_id: UUID
    ticker: str | None
    name: str | None
    cik: str | None
    shares: UserValue
    cash_burn: UserValue
    runway_applies: bool = True


def _f(v: Any) -> float | None:
    return float(v) if v is not None else None


def _applied(fact_type: FactType, row: Mapping[str, Any], *, pace: bool = True) -> AppliedValue:
    common: dict[str, Any] = dict(
        source=row.get("source"),
        source_ref=row.get("source_ref"),
        valid_from=row["valid_from"],
        filing_accepted=row.get("filing_accepted"),
        set_at=row.get("recorded_at"),
    )
    if fact_type == "shares_outstanding":
        return AppliedValue(
            **common,
            shares=_f(row.get("shares")),
            ads_ratio=ads.ratio_float(row),
            ads_ratio_status=row.get("ads_ratio_status"),
            ads_ratio_changes_on=row.get("ads_ratio_changes_on"),
        )
    symbol = currency_symbol(row.get("currency"), source=row.get("source"))
    return AppliedValue(
        **common,
        cash_usd=_f(row.get("cash_usd")),
        quarterly_burn_usd=_f(row.get("quarterly_burn_usd")),
        investments_usd=_f(row.get("investments_usd")),
        currency=row.get("currency"),
        currency_symbol=symbol,
        pace=stored_pace(row, symbol=symbol) if pace else None,
    )


def _filing(cand: Mapping[str, Any], line: str, *, passages: bool) -> FilingRef:
    """The candidate's filing only; its figures, flags and note are never copied."""
    return FilingRef(
        source_ref=cand.get("source_ref"),
        event_date=cand.get("event_date"),
        filing_accepted=cand.get("filing_accepted"),
        line=line,
        located_passages=tuple(cand.get("located_passages") or ()) if passages else (),
    )


def _user_value(
    fact_type: FactType, st: DerivedState, flag: MyFlag | None, *, runway: bool = True
) -> UserValue:
    shown = st.meter_value
    kind: SetBy | None = st.ratifier if shown is not None else None
    pending = (
        _filing(st.pending, words.pending_line(st.pending.get("event_date")), passages=False)
        if shown is not None and st.pending is not None
        else None
    )
    awaiting = (
        _filing(
            st.awaiting,
            words.awaiting_line(fact_type, st.awaiting.get("event_date")),
            passages=True,
        )
        if st.state is ValueState.AWAITING_STEWARD and st.awaiting is not None
        else None
    )
    annual = (
        words.annual_line(shown.get("source"), shown["valid_from"])
        if shown is not None and fact_type == "shares_outstanding"
        else None
    )
    # a share count the steward withheld reads as no value, with its reason's words
    shown_state, reason = (
        (ValueState.NO_VALUE, words.WITHHELD) if st.withheld else (st.state, st.reason)
    )
    return UserValue(
        fact_type=fact_type,
        state=shown_state,
        reason=reason,
        label=words.state_label(shown_state, reason, kind),
        set_by=kind,
        value=_applied(fact_type, shown, pace=runway) if shown is not None else None,
        annual_line=annual,
        pending=pending,
        awaiting=awaiting,
        my_flag=flag,
    )


def _companies(conn: psycopg.Connection, ids: list[UUID]) -> dict[UUID, dict]:
    """``{id: master row}`` for the ids that exist, in one statement."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            "SELECT id, ticker, name, cik, sector, instrument_kind FROM security_master"
            " WHERE id = ANY(%s) AND tenant_id = %s",
            (ids, DATA_TENANT_ID),
        )
        return {r["id"]: r for r in cur.fetchall()}


def my_flags(
    conn: psycopg.Connection, security_ids: Iterable[UUID], *, user_id: UUID
) -> dict[tuple[UUID, str], MyFlag]:
    """``{(security_id, value_type): the caller's flag}``: open, else newest closed; absent when never flagged.
    Filtered to ``user_id`` in SQL."""
    ids = list(dict.fromkeys(security_ids))
    if not ids:
        return {}
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(_MY_FLAGS_SQL, (user_id, ids, list(_FLAG_VALUE_TYPES)))
        rows = cur.fetchall()
    return {
        (r["security_id"], r["value_type"]): MyFlag(
            id=r["id"],
            note=r["note"],
            opened_at=r["opened_at"],
            closed_at=r["closed_at"],
            outcome=r["outcome"],
            outcome_note=r["outcome_note"],
        )
        for r in rows
    }


def values_for(
    conn: psycopg.Connection, security_ids: Iterable[UUID], *, user_id: UUID
) -> dict[UUID, UserCompanyValues]:
    """Both values of each company the master holds, as ``user_id`` reads them, in the order given. An id the
    master does not hold is absent."""
    ids = list(dict.fromkeys(security_ids))
    if not ids:
        return {}
    master = _companies(conn, ids)
    known = [i for i in ids if i in master]
    if not known:
        return {}
    states = {ft: read_states(conn, known, ft) for ft in FACT_TYPES}
    flags = my_flags(conn, known, user_id=user_id)
    out: dict[UUID, UserCompanyValues] = {}
    for sid in known:
        m = master[sid]
        applies = runway_applies(
            sector=m["sector"], ticker=m["ticker"], instrument_kind=m["instrument_kind"]
        )
        by_type = {
            ft: _user_value(ft, states[ft][sid], flags.get((sid, ft)), runway=applies)
            for ft in FACT_TYPES
        }
        out[sid] = UserCompanyValues(
            security_id=sid,
            ticker=m["ticker"],
            name=m["name"],
            cik=m["cik"],
            shares=by_type["shares_outstanding"],
            cash_burn=by_type["cash_burn"],
            runway_applies=applies,
        )
    return out


__all__ = [
    "AppliedValue",
    "FilingRef",
    "MyFlag",
    "UserCompanyValues",
    "UserValue",
    "my_flags",
    "values_for",
]
