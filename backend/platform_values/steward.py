"""The steward's actions on a platform value: approve, correct (Fix), dismiss, undo, pin, unpin, and a stale
company's reason, decision and reopen.

Every action takes the company write lock, re-reads and checks under it, appends (never updates), stamps the
company and commits in one transaction it starts itself. A value is written only when it will be shown, else it
is refused with the date that blocks it. Display only: no action here moves a call."""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, TypeVar
from uuid import UUID

import psycopg
from psycopg.pq import TransactionStatus
from psycopg.rows import dict_row

from db.change_stamp import mark_changed
from db.write_lock import acquire_company_lock
from domain import ads, market_time
from domain.burn_pace import drop_pace
from domain.filing_refs import filing_accession
from domain.platform_values import (
    TABLE_OF,
    FactType,
    correction_wins,
    is_steward_email,
    pick_current,
)
from domain.scopes import DATA_TENANT_ID
from domain.splits import session_distance
from domain.text_types import CURRENCY_CODE_PATTERN, DECISION_NOTE_MIN, PROSE_MAX
from ingest.cash_burn import ingest_cash_burn
from ingest.shares import cik_of_source_ref, ingest_shares_outstanding, shares_publication
from platform_values import basis, state
from repositories import platform_value_repo as repo

# A steward's correction carries this ``source`` unless its caller names the candidate's basis (the Workbench
# confirm keeps the basis it was shown, e.g. ``10-q-cover``).
CORRECTED_SOURCE = "ratified"
# An approved candidate with no recorded basis (``extraction_candidate.source`` is nullable).
CANDIDATE_SOURCE_FALLBACK = "extractor"

# The values each type takes (``correct``'s ``values``). A cash/burn value's ``currency``, ``investments_usd`` and
# year-to-date pace (with its span, both or neither) are optional: None = not recorded.
_PACE_KEYS = ("ytd_quarterly_burn_usd", "ytd_burn_days")
_VALUE_KEYS: dict[str, frozenset[str]] = {
    "shares_outstanding": frozenset(
        {
            "shares",
            "ads_ratio",
            "ads_ratio_status",
            "ads_ratio_changes_on",
            "ads_ratio_read_on",  # the day the ratio was read, and the count's share basis
            "count_basis_date",
        }
    ),
    "cash_burn": frozenset(
        {"cash_usd", "quarterly_burn_usd", "currency", "investments_usd", *_PACE_KEYS}
    ),
}
# Where approve reads a value key on the candidate when the names differ.
_CANDIDATE_COLUMN: dict[str, str] = {"currency": "statement_currency"}
_CURRENCY = re.compile(CURRENCY_CODE_PATTERN)
_REQUIRED: dict[str, tuple[str, ...]] = {
    "shares_outstanding": ("shares",),
    "cash_burn": ("cash_usd", "quarterly_burn_usd"),
}


class PlatformValueConflict(Exception):
    """The value's state refuses the action (409). ``kind`` names why; ``blocking`` is the row that would still be
    shown, else None."""

    def __init__(self, kind: str, message: str, *, blocking: Mapping[str, Any] | None = None):
        super().__init__(message)
        self.kind = kind
        self.blocking = blocking


class PlatformValueInvalid(ValueError):
    """The request cannot be stored (422). ``kind`` names why."""

    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind


@dataclass(frozen=True)
class StewardOutcome:
    """What one action wrote; each id is None when not written."""

    security_id: UUID
    fact_type: FactType
    decision_id: UUID | None = None
    fact_id: UUID | None = None
    pin_id: UUID | None = None


# --- the shared frame --------------------------------------------------------------------------------------------

_T = TypeVar("_T")


def _require_idle(conn: psycopg.Connection) -> None:
    if conn.info.transaction_status != TransactionStatus.IDLE:
        raise RuntimeError(
            "a steward action needs a connection with no open transaction (commit or roll back first): "
            "its write must start after the company lock is taken"
        )


def _require_email(by: str) -> None:
    if not is_steward_email(by):
        raise ValueError("a steward action records the steward's email")


def _wait_s(wait_s: float | None) -> float:
    if wait_s is not None:
        return wait_s
    from domain.settings import get_settings

    return get_settings().ingest_lock_request_wait_s


def _locked(
    conn: psycopg.Connection, security_id: UUID, wait_s: float | None, body: Callable[[], _T]
) -> _T:
    """Run ``body`` under the company lock in one transaction: stamp the company, commit on success, roll back on any
    failure, release after the commit."""
    lock = acquire_company_lock(conn, security_id, wait_s=_wait_s(wait_s))
    with lock:
        try:
            out = body()
            mark_changed(conn, [security_id])  # the stamp, in the action's own transaction
            conn.commit()
            return out
        except BaseException:
            conn.rollback()
            raise


def _today() -> date:
    return market_time.market_today()


def _company_exists(conn: psycopg.Connection, security_id: UUID) -> None:
    if security_id not in repo.companies(conn, [security_id]):
        raise LookupError(f"no company with id {security_id}")


def _candidate(conn: psycopg.Connection, candidate_id: UUID) -> dict:
    cand = repo.candidate(conn, candidate_id)
    if cand is None:
        raise LookupError(f"no candidate with id {candidate_id}")
    return cand


def _open(conn: psycopg.Connection, cand: Mapping[str, Any]) -> None:
    """Refuse a candidate a standing decision already closes."""
    standing = repo.standing_decision_for_candidate(conn, cand["id"])
    if standing is not None:
        raise PlatformValueConflict(
            "already_decided",
            f"candidate {cand['id']} already has a standing {standing['action']} "
            f"(decision {standing['id']}, by {standing['decided_by']}); undo it first",
        )


def _describe(row: Mapping[str, Any]) -> str:
    return f"the value dated {row['valid_from'].isoformat()} from {row.get('source_ref')}"


def _check_shown(
    conn: psycopg.Connection,
    security_id: UUID,
    fact_type: FactType,
    *,
    source_ref: str,
    event_date: date,
    today: date,
) -> None:
    """The correction rule against the rows the meter reads now, under the lock."""
    winners = state.winners(conn, security_id, fact_type, asof=today)
    verdict = correction_wins(winners, {"source_ref": source_ref, "valid_from": event_date}, today)
    if verdict.reason == "after_today":
        raise PlatformValueInvalid(
            "after_today",
            f"the value is dated {event_date.isoformat()}, after today ({today.isoformat()}); "
            "a value dated after today is never shown",
        )
    if not verdict.wins:
        assert verdict.blocking is not None
        raise PlatformValueConflict(
            "older_than_shown",
            f"the value is dated {event_date.isoformat()}, before {_describe(verdict.blocking)}, "
            "which would still be shown",
            blocking=verdict.blocking,
        )


def _verify_shown(
    conn: psycopg.Connection, security_id: UUID, fact_type: FactType, fact_id: UUID, today: date
) -> None:
    """After the write, in the same transaction: the meter's own pick must be the new row, else refuse, so a value
    nobody sees is never stored."""
    picked = pick_current(state.winners(conn, security_id, fact_type, asof=today), not_after=today)
    if picked is None or picked.get("id") != fact_id:
        raise PlatformValueConflict(
            "not_shown",
            "the value would not be shown"
            + (f": {_describe(picked)} is shown instead" if picked is not None else ""),
            blocking=picked,
        )


def _default_cache_dir() -> Path | None:
    from ingest.edgar.client import EdgarClient  # the EDGAR cache on disk; never a request

    return EdgarClient(allow_live=False).cache_dir


def _write_fact(
    conn: psycopg.Connection,
    security_id: UUID,
    fact_type: FactType,
    values: Mapping[str, Any],
    *,
    source: str,
    source_ref: str,
    event_date: date,
    note: str | None,
    by: str,
    vouched: str | None,
    filing_accession: str | None = None,
    filing_accepted: Any = None,
    cache_dir: Path | None = None,
) -> UUID:
    common = dict(
        source=source,
        source_ref=source_ref,
        event_date=event_date,
        note=note,
        ratified_by=by,  # the steward's email
        vouched=vouched,
        tenant_id=DATA_TENANT_ID,  # platform data: one value for every workspace
    )
    if fact_type == "shares_outstanding":
        shares = float(values["shares"])
        splits = basis.live_splits(conn, security_id)
        _refuse_a_basis_before_a_split(values, event_date, splits)
        _refuse_a_split_ahead(values, event_date, splits)
        if filing_accession is None and filing_accepted is None:
            # a filing that states this count on this date and its acceptance, from the cache only; none = it counts
            # from now (late, never early)
            from securities import master

            cik = master.ciks_for(conn, {security_id}, tenant_id=DATA_TENANT_ID).get(security_id)
            filing_accession, filing_accepted = shares_publication(
                cache_dir if cache_dir is not None else _default_cache_dir(),
                cik or cik_of_source_ref(source_ref),
                shares,
                event_date,
                cited=source_ref,
            )
            if filing_accepted is not None and not _read_by(
                values, filing_accepted, found=filing_accession, source_ref=source_ref
            ):
                # invariant 1: the filing found by count and date was public before a date this version carries
                # (or cannot be shown to state its ratio): it counts from its own save
                filing_accession, filing_accepted = None, None
        on_file = _same_count_versions(conn, security_id, shares, event_date)
        if filing_accepted is not None and any(not _same_ads(row, values) for row in on_file):
            # invariant 1: this count on this date is already on file with other ADS or basis fields, so this
            # version is a new statement that no filing found here carries; it counts from its own save
            filing_accession, filing_accepted = None, None
        if filing_accepted is None:
            _refuse_an_open_basis(values, event_date, splits)
        else:
            _refuse_a_split_listed_at_acceptance(values, event_date, splits, filing_accepted)
        return ingest_shares_outstanding(
            conn,
            security_id,
            shares=shares,
            ads_ratio=values.get("ads_ratio"),
            ads_ratio_status=values.get("ads_ratio_status"),
            ads_ratio_changes_on=values.get("ads_ratio_changes_on"),
            ads_ratio_read_on=values.get("ads_ratio_read_on"),
            count_basis_date=values.get("count_basis_date"),
            filing_accession=filing_accession,
            filing_accepted=filing_accepted,
            **common,
        )
    investments = values.get("investments_usd")
    pace, days = values.get("ytd_quarterly_burn_usd"), values.get("ytd_burn_days")
    return ingest_cash_burn(
        conn,
        security_id,
        cash_usd=float(values["cash_usd"]),
        quarterly_burn_usd=float(values["quarterly_burn_usd"]),
        currency=values.get("currency"),  # None = not recorded, never assumed USD
        investments_usd=float(investments) if investments is not None else None,
        ytd_quarterly_burn_usd=float(pace) if pace is not None else None,
        ytd_burn_days=int(days) if days is not None else None,
        **common,
    )


def _same_count_versions(
    conn: psycopg.Connection, security_id: UUID, shares: float, event_date: date
) -> list[dict[str, Any]]:
    """Every stored version of this count on this date that a read can see, with its ADS and basis fields. A new
    version that differs from one of them in those fields is a new statement, so it takes no inherited acceptance
    and counts from its own save (invariant 1). A set-aside version is skipped (WB#1)."""
    from psycopg import sql

    from db.set_aside import exclusion_sql

    query = sql.SQL(
        "SELECT shares, valid_from, filing_accepted, ads_ratio, ads_shares_per_ads, ads_ratio_status, "
        "ads_ratio_changes_on, ads_ratio_read_on, count_basis_date FROM fact_shares_outstanding "
        "WHERE tenant_id = %s AND security_id = %s AND valid_from = %s AND shares = %s"
    ) + exclusion_sql("fact_shares_outstanding")
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(query, (DATA_TENANT_ID, security_id, event_date, shares))
        return list(cur.fetchall())


def _on_or_before_filing(d: date, accepted: datetime) -> bool:
    """Whether ``d`` is on or before the filing's own day, strictly: the ET date of its acceptance, or the next weekday
    for an acceptance between the roll time and EDGAR's close. No holiday slack, so a version can only count late,
    never early. An instant after the close is a stored filing-date bound: its ET date is the filing date.
    """
    from ingest.edgar.acceptance import EDGAR_CLOSES, EDGAR_TZ, FILING_DATE_ROLL

    et = accepted.astimezone(EDGAR_TZ)
    day = et.date()
    if FILING_DATE_ROLL <= et.time() <= EDGAR_CLOSES:
        day += timedelta(days=1)
        while day.weekday() >= 5:
            day += timedelta(days=1)
    return d <= day


def _read_by(
    values: Mapping[str, Any], accepted: Any, *, found: str | None, source_ref: str
) -> bool:
    """Whether this version's fields can have been read from the filing found by count and date (invariant 1): its
    ratio read day and count basis are on or before that filing's day, and a ``known`` ratio with no read day needs
    the found filing to be the cited one. A ratio change date is not judged."""
    if accepted is None:
        return False
    if isinstance(accepted, str):
        accepted = datetime.fromisoformat(accepted)
    if accepted.tzinfo is None:
        accepted = accepted.replace(tzinfo=timezone.utc)
    if (
        values.get("ads_ratio_status") == ads.STATUS_KNOWN
        and values.get("ads_ratio_read_on") is None
    ):
        if found is None or found != filing_accession(source_ref):
            return False
    return all(
        d is None or _on_or_before_filing(d, accepted)
        for d in (values.get("ads_ratio_read_on"), values.get("count_basis_date"))
    )


BASIS_NEEDED = (
    "a split listed on {d} (its first trading session) falls after this count's date; say which basis the count "
    "is on by setting the count basis in the same Fix (the count's own date when the count is pre-split; {d} or "
    "later when it is already post-split, even when the filing names an earlier legal date)"
)
BASIS_BEFORE_SPLIT = (
    "the count basis {basis} sits {n} session(s) before the split the list carries on {d} (its first trading "
    "session), so it reads as that split's legal date and the split would be applied to the count a second time. "
    "Choose one: {d} (or later) if the count already includes this split (post-split: the split is not applied to "
    "it), or {counted}, the count's own date, if the count is from before the split (pre-split: the split is "
    "applied once)"
)


def _refuse_an_open_basis(values: Mapping[str, Any], event_date: date, splits: list) -> None:
    """Refuse (``bad_values``) a count with no acceptance and no basis while a live split in force falls after its
    date (``basis.open_basis_split``), until the Fix sets the basis."""
    open_ = basis.open_basis_split(values, event_date, splits, _today())
    if open_ is not None:
        raise PlatformValueInvalid(
            "bad_values", BASIS_NEEDED.format(d=open_.effective_date.isoformat())
        )


BASIS_AHEAD = (
    "a split listed on {d} (its first trading session) is not in force yet and falls after this count's date; stored "
    "with no basis, the count would have that split applied once it takes effect, and a count already post-split "
    "would read as pre-split. Set the count basis: the count's own date if the count is pre-split; a post-split "
    "count waits until {d}, when {d} can be set"
)


def _refuse_a_split_ahead(values: Mapping[str, Any], event_date: date, splits: list) -> None:
    """Refuse (``bad_values``) a count with no basis while a live split not yet in force falls after its date
    (``basis.split_ahead``), whatever its acceptance."""
    ahead = basis.split_ahead(values, event_date, splits, _today())
    if ahead is not None:
        raise PlatformValueInvalid(
            "bad_values", BASIS_AHEAD.format(d=ahead.effective_date.isoformat())
        )


BASIS_LISTED = (
    "a split listed on {d} (its first trading session) falls after this count's date and was already on the split "
    "list when the count's filing was accepted ({accepted}), so the filing may state the count on either basis; set "
    "the count basis in the same Fix (the count's own date when the count is pre-split; {d} or later when it is "
    "post-split, once {d} has passed)"
)


def _refuse_a_split_listed_at_acceptance(
    values: Mapping[str, Any], event_date: date, splits: list, accepted: Any
) -> None:
    """Refuse (``bad_values``) a count with an acceptance and no basis while a live split after its date was already
    listed when the filing was accepted (``basis.split_listed_at_acceptance``)."""
    listed = basis.split_listed_at_acceptance(values, event_date, splits, accepted)
    if listed is not None:
        raise PlatformValueInvalid(
            "bad_values",
            BASIS_LISTED.format(d=listed.effective_date.isoformat(), accepted=str(accepted)),
        )


def _refuse_a_basis_before_a_split(
    values: Mapping[str, Any], event_date: date, splits: list
) -> None:
    """Refuse (``bad_values``) a basis that names a live split's legal date (``basis.split_after_basis``), giving the
    listed date to use, since ``count_scale`` would apply that split again."""
    near = basis.split_after_basis(values, event_date, splits)
    if near is None:
        return
    b = values["count_basis_date"]
    raise PlatformValueInvalid(
        "bad_values",
        BASIS_BEFORE_SPLIT.format(
            basis=b.isoformat(),
            n=session_distance(b, near.effective_date),
            d=near.effective_date.isoformat(),
            counted=event_date.isoformat(),
        ),
    )


def _same_ads(cand: Mapping[str, Any], values: Mapping[str, Any]) -> bool:
    """Whether the fix states the candidate's ADS reading and count basis too. One that changes any of them is another
    statement, so it never inherits the candidate filing's acceptance."""
    return (
        cand.get("ads_ratio_status") == values.get("ads_ratio_status")
        and ads.ratio_of(cand) == ads.ratio_of({"ads_ratio": values.get("ads_ratio")})
        and cand.get("ads_ratio_changes_on") == values.get("ads_ratio_changes_on")
        and cand.get("ads_ratio_read_on") == values.get("ads_ratio_read_on")
        and cand.get("count_basis_date") == values.get("count_basis_date")
    )


def _candidate_publication(
    cand: Mapping[str, Any], values: Mapping[str, Any], event_date: date
) -> dict[str, Any]:
    """The candidate's own stored filing and acceptance, for a fix that closes it, only when the fix states the
    candidate's count, date and ADS reading. Share counts only."""
    if (
        cand.get("fact_type") != "shares_outstanding"
        or cand.get("filing_accession") is None
        or cand.get("filing_accepted") is None
        or cand.get("shares") is None
        or values.get("shares") is None
        or float(cand["shares"]) != float(values["shares"])
        or cand.get("event_date") != event_date
        or not _same_ads(cand, values)
    ):
        return {}
    return {
        "filing_accession": cand["filing_accession"],
        "filing_accepted": cand["filing_accepted"],
    }


def _check_cash_parts(values: Mapping[str, Any]) -> None:
    """A cash/burn value's optional parts: an ISO ``currency``, the pace with its span (both or neither), and
    ``investments_usd`` finite, non-negative and no larger than the cash it sits inside. Else ``bad_values``.
    """
    currency = values.get("currency")
    if currency is not None and (
        not isinstance(currency, str) or not _CURRENCY.fullmatch(currency)
    ):
        raise PlatformValueInvalid(
            "bad_values", f"a currency is an ISO code of three capital letters, not {currency!r}"
        )
    pace, days = values.get("ytd_quarterly_burn_usd"), values.get("ytd_burn_days")
    if (pace is None) != (days is None) or (
        pace is not None and (not math.isfinite(float(pace)) or int(days) != days or int(days) <= 0)
    ):
        raise PlatformValueInvalid(
            "bad_values",
            "a year-to-date pace is a finite burn a quarter together with its span in whole days above zero",
        )
    part = values.get("investments_usd")
    if part is None:
        return
    part, cash = float(part), float(values["cash_usd"])
    if not math.isfinite(part) or part < 0 or part > cash:
        raise PlatformValueInvalid(
            "bad_values",
            f"the short-term investments ({part:,.0f}) are part of the cash ({cash:,.0f}): "
            "never negative and never more than the cash",
        )


def _check_ads_parts(values: Mapping[str, Any]) -> None:
    """A share count's ADS fields must pair up: ``known`` with a positive exact ratio, ``terminated`` with a change
    date, no change date on None or ``unread``, a read day only with ``known``. Else ``bad_ads``."""
    ratio, status = values.get("ads_ratio"), values.get("ads_ratio_status")
    changes_on = values.get("ads_ratio_changes_on")
    bad = (
        status not in (None, *ads.STATUSES)
        or (status == ads.STATUS_KNOWN) != (ratio is not None)
        or (status == ads.STATUS_TERMINATED and changes_on is None)
        or (status in (None, ads.STATUS_UNREAD) and changes_on is not None)
        or (status != ads.STATUS_KNOWN and values.get("ads_ratio_read_on") is not None)
    )
    if not bad and ratio is not None:
        try:
            ads.storage(ratio)
        except ValueError:
            bad = True  # quiet: refused as bad_ads just below
    if bad:
        raise PlatformValueInvalid(
            "bad_ads",
            "an ADS ratio (above zero, an exact decimal) goes with ads_ratio_status 'known', and 'known' needs "
            "a ratio; 'unread' carries no ratio; 'terminated' carries no ratio and needs ads_ratio_changes_on "
            "(the day the ADR program ended); a change date goes only with 'known' or 'terminated'; the day the "
            "ratio was read goes only with 'known'",
        )


def _check_basis(values: Mapping[str, Any], event_date: date, today: date) -> None:
    """A share count's ``count_basis_date`` is on or after the count's date and on or before ``today``; a basis after
    today would silently skip every split before it. ``ads_ratio_read_on`` is on or before today. Else
    ``bad_values``."""
    basis = values.get("count_basis_date")
    if basis is not None and basis < event_date:
        raise PlatformValueInvalid(
            "bad_values",
            f"a count's share basis ({basis.isoformat()}) is never before the count's own date "
            f"({event_date.isoformat()})",
        )
    if basis is not None and basis > today:
        raise PlatformValueInvalid(
            "bad_values",
            f"a count's share basis ({basis.isoformat()}) is never after today ({today.isoformat()})",
        )
    read_on = values.get("ads_ratio_read_on")
    if read_on is not None and read_on > today:
        raise PlatformValueInvalid(
            "bad_values",
            f"the day the ADS ratio was read ({read_on.isoformat()}) is never after today "
            f"({today.isoformat()})",
        )


def _check_values(fact_type: FactType, values: Mapping[str, Any]) -> None:
    unknown = set(values) - _VALUE_KEYS[fact_type]
    missing = [k for k in _REQUIRED[fact_type] if values.get(k) is None]
    if unknown or missing:
        raise PlatformValueInvalid(
            "bad_values",
            f"a {fact_type} value takes {sorted(_VALUE_KEYS[fact_type])}"
            + (f"; unknown: {sorted(unknown)}" if unknown else "")
            + (f"; missing: {missing}" if missing else ""),
        )
    if fact_type == "cash_burn":
        _check_cash_parts(values)
    if fact_type == "shares_outstanding":
        _check_ads_parts(values)


def decision_note(note: str | None) -> str:
    """The steward's note on an approve or correct, trimmed, between ``DECISION_NOTE_MIN`` and ``PROSE_MAX``
    characters, so a later reader can check why the value was chosen. Else ``decision_note``."""
    text = (note or "").strip()
    if len(text) < DECISION_NOTE_MIN or len(text) > PROSE_MAX:
        raise PlatformValueInvalid(
            "decision_note",
            f"an approve or fix needs a note of {DECISION_NOTE_MIN} to {PROSE_MAX} characters "
            f"(got {len(text)})",
        )
    return text


# --- the six actions ---------------------------------------------------------------------------------------------


def approve(
    conn: psycopg.Connection,
    candidate_id: UUID,
    *,
    by: str,
    note: str | None,
    wait_s: float | None = None,
    cache_dir: Path | None = None,
) -> StewardOutcome:
    """Approve a flagged candidate: write its own values, filing and note as the company's value, stamped with the
    steward's email, plus an ``approve`` decision carrying ``note``. Refused: a "nothing" candidate or one missing
    its value, a share count held for its basis, a candidate already decided, a value that would not be shown, or a
    date after today."""
    _require_email(by)
    reason = decision_note(note)
    _require_idle(conn)
    cand = _candidate(conn, candidate_id)
    conn.rollback()  # end the read before the lock
    sid, fact_type = cand["security_id"], cand["fact_type"]

    def body() -> StewardOutcome:
        current = _candidate(conn, candidate_id)
        if current["outcome"] == "nothing":
            raise PlatformValueInvalid(
                "nothing",
                f"candidate {candidate_id} records that no value was found ({current.get('reason')}); "
                "there is nothing to approve",
            )
        values = {k: current.get(_CANDIDATE_COLUMN.get(k, k)) for k in _VALUE_KEYS[fact_type]}
        if fact_type == "shares_outstanding":
            # the candidate's exact ratio, never its integer column alone (a fraction has none)
            values["ads_ratio"] = ads.ratio_float(current)
        missing = [k for k in _REQUIRED[fact_type] if values.get(k) is None]
        if missing:
            raise PlatformValueInvalid(
                "no_value",
                f"candidate {candidate_id} has no {', '.join(missing)}; correct the value instead",
            )
        held = (
            basis.held_for_basis(current.get("flags"))
            if fact_type == "shares_outstanding"
            else None
        )
        if held is not None:
            # stored as it stands (no basis), a post-split count would have its split applied again once in force,
            # and the read side cannot tell it from a pre-split one: whatever its acceptance, a Fix names the basis
            raise PlatformValueInvalid(
                "no_basis",
                f"candidate {candidate_id} is held for its share basis ({held}); set the count basis with a Fix "
                "instead (the count's own date if the count is pre-split; the split's listed first session or later "
                "if it is post-split)",
            )
        # the candidate's currency/investment part and ADS pairing, by the same rules as a correction
        if fact_type == "cash_burn":
            _check_cash_parts(values)
        if fact_type == "shares_outstanding":
            _check_ads_parts(values)
            _check_basis(values, current["event_date"], _today())
        _open(conn, current)
        today = _today()
        _check_shown(
            conn,
            sid,
            fact_type,
            source_ref=current["source_ref"],
            event_date=current["event_date"],
            today=today,
        )
        fid = _write_fact(
            conn,
            sid,
            fact_type,
            values,
            source=current.get("source") or CANDIDATE_SOURCE_FALLBACK,
            source_ref=current["source_ref"],
            event_date=current["event_date"],
            note=current.get("note"),
            by=by,
            vouched="confirmed",  # the candidate's own value, as shown
            filing_accession=current.get("filing_accession"),
            filing_accepted=current.get("filing_accepted"),
            cache_dir=cache_dir,
        )
        _verify_shown(conn, sid, fact_type, fid, today)
        did = repo.append_decision(
            conn,
            security_id=sid,
            fact_type=fact_type,
            action="approve",
            candidate_id=candidate_id,
            fact_id=fid,
            reason=reason,
            decided_by=by,
        )
        return StewardOutcome(sid, fact_type, decision_id=did, fact_id=fid)

    return _locked(conn, sid, wait_s, body)


def correct(
    conn: psycopg.Connection,
    security_id: UUID,
    fact_type: FactType,
    values: Mapping[str, Any],
    *,
    source_ref: str,
    event_date: date,
    by: str,
    note: str | None,
    candidate_id: UUID | None = None,
    source: str = CORRECTED_SOURCE,
    vouched: str | None = None,
    wait_s: float | None = None,
    cache_dir: Path | None = None,
) -> StewardOutcome:
    """Correct the company's value with the steward's own ``values``, citing ``source_ref`` and dated ``event_date``,
    plus a ``correct`` decision that closes ``candidate_id`` when given. ``note`` is stored only on the decision;
    the fact's note is the closed candidate's. A fixed share count counts from the closed candidate's filing, else a
    filing found on file, else its own save."""
    _require_email(by)
    reason = decision_note(note)
    if not source_ref or not source_ref.strip():
        raise PlatformValueInvalid("bad_values", "a correction cites its filing (source_ref)")
    _check_values(fact_type, values)
    if fact_type == "shares_outstanding":
        _check_basis(values, event_date, _today())
    _require_idle(conn)
    _company_exists(conn, security_id)
    conn.rollback()  # end the read before the lock
    # a cash/burn correction that does not state the year-to-date pace stores none, and keeps no old pace in its
    # note either: that pace would no longer describe the corrected burn
    drop = fact_type == "cash_burn" and values.get("ytd_quarterly_burn_usd") is None

    def body() -> StewardOutcome:
        publication: dict[str, Any] = {}
        # the fact's note is the closed candidate's own (machine) note, never the steward's words: a fact note
        # reaches every workspace
        kept_note: str | None = None
        if candidate_id is not None:
            cand = _candidate(conn, candidate_id)
            if cand["security_id"] != security_id or cand["fact_type"] != fact_type:
                raise PlatformValueConflict(
                    "wrong_candidate",
                    f"candidate {candidate_id} is not this company's {fact_type} candidate",
                )
            _open(conn, cand)
            publication = _candidate_publication(cand, values, event_date)
            kept_note = cand.get("note")
        if drop:
            kept_note = drop_pace(kept_note)
        today = _today()
        _check_shown(
            conn, security_id, fact_type, source_ref=source_ref, event_date=event_date, today=today
        )
        fid = _write_fact(
            conn,
            security_id,
            fact_type,
            values,
            source=source,
            source_ref=source_ref,
            event_date=event_date,
            note=kept_note,
            by=by,
            vouched=vouched,
            cache_dir=cache_dir,
            **publication,
        )
        _verify_shown(conn, security_id, fact_type, fid, today)
        did = repo.append_decision(
            conn,
            security_id=security_id,
            fact_type=fact_type,
            action="correct",
            candidate_id=candidate_id,
            fact_id=fid,
            reason=reason,
            decided_by=by,
        )
        return StewardOutcome(security_id, fact_type, decision_id=did, fact_id=fid)

    return _locked(conn, security_id, wait_s, body)


def dismiss(
    conn: psycopg.Connection,
    candidate_id: UUID,
    *,
    by: str,
    reason: str,
    wait_s: float | None = None,
) -> StewardOutcome:
    """Dismiss a candidate: a ``dismiss`` decision closes it; no fact changes. ``reason`` is required."""
    _require_email(by)
    if reason is None or not reason.strip():
        raise PlatformValueInvalid("blank_reason", "a dismissal needs a reason")
    _require_idle(conn)
    cand = _candidate(conn, candidate_id)
    conn.rollback()
    sid, fact_type = cand["security_id"], cand["fact_type"]

    def body() -> StewardOutcome:
        _open(conn, _candidate(conn, candidate_id))
        did = repo.append_decision(
            conn,
            security_id=sid,
            fact_type=fact_type,
            action="dismiss",
            candidate_id=candidate_id,
            reason=reason.strip(),
            decided_by=by,
        )
        return StewardOutcome(sid, fact_type, decision_id=did)

    return _locked(conn, sid, wait_s, body)


def undo(
    conn: psycopg.Connection,
    decision_id: UUID,
    *,
    by: str,
    reason: str | None = None,
    wait_s: float | None = None,
) -> StewardOutcome:
    """Undo a decision: an ``undo`` row names it. Every read skips the fact version of an undone approve or correct,
    and an undone decision reopens its candidate. An undo cannot itself be undone."""
    _require_email(by)
    _require_idle(conn)
    target = repo.decision(conn, decision_id)
    if target is None:
        raise LookupError(f"no decision with id {decision_id}")
    conn.rollback()
    sid, fact_type = target["security_id"], target["fact_type"]

    def body() -> StewardOutcome:
        current = repo.decision(conn, decision_id)
        assert current is not None  # append-only: it cannot have gone
        if current["action"] == "undo":
            raise PlatformValueConflict(
                "undo_of_undo",
                f"decision {decision_id} is itself an undo; make a new decision instead",
            )
        if current["undone"]:
            raise PlatformValueConflict(
                "already_undone", f"decision {decision_id} is already undone"
            )
        did = repo.append_decision(
            conn,
            security_id=sid,
            fact_type=fact_type,
            action="undo",
            revokes=decision_id,
            reason=reason.strip() if reason and reason.strip() else None,
            decided_by=by,
        )
        return StewardOutcome(sid, fact_type, decision_id=did)

    return _locked(conn, sid, wait_s, body)


def _pin_event(
    conn: psycopg.Connection,
    security_id: UUID,
    fact_type: FactType,
    *,
    action: str,
    by: str,
    note: str | None,
    wait_s: float | None,
) -> StewardOutcome:
    _require_email(by)
    if fact_type not in TABLE_OF:
        raise PlatformValueInvalid("bad_values", f"not a platform value type: {fact_type}")
    _require_idle(conn)
    _company_exists(conn, security_id)
    conn.rollback()

    def body() -> StewardOutcome:
        pinned = repo.is_pinned(conn, security_id, fact_type)
        if action == "pin" and pinned:
            raise PlatformValueConflict("already_pinned", f"this company's {fact_type} is pinned")
        if action == "unpin" and not pinned:
            raise PlatformValueConflict("not_pinned", f"this company's {fact_type} is not pinned")
        pid = repo.append_pin(
            conn,
            security_id=security_id,
            fact_type=fact_type,
            action=action,
            note=note.strip() if note and note.strip() else None,
            decided_by=by,
        )
        return StewardOutcome(security_id, fact_type, pin_id=pid)

    return _locked(conn, security_id, wait_s, body)


def pin(
    conn: psycopg.Connection,
    security_id: UUID,
    fact_type: FactType,
    *,
    by: str,
    note: str | None = None,
    wait_s: float | None = None,
) -> StewardOutcome:
    """Pin the company's value, so the machine records a newer filing value as a candidate instead of applying it."""
    return _pin_event(conn, security_id, fact_type, action="pin", by=by, note=note, wait_s=wait_s)


def unpin(
    conn: psycopg.Connection,
    security_id: UUID,
    fact_type: FactType,
    *,
    by: str,
    note: str | None = None,
    wait_s: float | None = None,
) -> StewardOutcome:
    """Unpin the company's value, the pin's inverse."""
    return _pin_event(conn, security_id, fact_type, action="unpin", by=by, note=note, wait_s=wait_s)


# --- stale companies (``platform_values.stale``) -----------------------------------------------------------------


@dataclass(frozen=True)
class StaleOutcome:
    """What one stale-company action wrote: the company, its new row and the audit findings it closed."""

    security_id: UUID
    decision_id: UUID
    closed_findings: tuple[UUID, ...] = ()


def _successor_cik(raw: str | None) -> str | None:
    digits = (raw or "").strip()
    if not digits:
        return None
    if not (digits.isascii() and digits.isdigit() and 0 < int(digits) and len(digits) <= 10):
        raise PlatformValueInvalid("stale_bad_cik", f"a CIK is 1 to 10 digits, got {raw!r}")
    return digits.zfill(10)


def _resolve_successor(
    conn: psycopg.Connection, ticker: str | None, cik: str | None
) -> UUID | None:
    """The successor's security id when the master holds exactly one company for what was typed, else None, kept as
    plain text. Never a fuzzy match (invariant 11)."""
    from repositories import stale_company_repo as stale_repo

    by_ticker, by_cik = stale_repo.master_matches(conn, ticker=ticker, cik=cik)
    pools = [set(ids) for given, ids in ((ticker, by_ticker), (cik, by_cik)) if given]
    pool = set.intersection(*pools) if pools else set()
    return next(iter(pool)) if len(pool) == 1 else None


def _is_stale(
    conn: psycopg.Connection, security_id: UUID, picked: Mapping[str, Any] | None
) -> bool:
    """Whether the company is stale now: its picked share count is past the age limit, or none is picked and the
    company is in ``no_current_count_companies``, the read the Stale tab lists by."""
    from domain.config import DEFAULT_EXTRACTOR_CONFIG
    from ingest.edgar.share_age import NO_CURRENT_SEC_COUNT, past_age_limit
    from repositories import stale_company_repo as stale_repo

    if picked is not None:
        return past_age_limit(
            picked["valid_from"], _today(), DEFAULT_EXTRACTOR_CONFIG.shares_max_age_days
        )
    return security_id in stale_repo.no_current_count_companies(
        conn, NO_CURRENT_SEC_COUNT, [security_id]
    )


def stale_decide(
    conn: psycopg.Connection,
    security_id: UUID,
    *,
    action: str,
    reason: str,
    by: str,
    note: str | None = None,
    successor_ticker: str | None = None,
    successor_cik: str | None = None,
    wait_s: float | None = None,
) -> StaleOutcome:
    """Record a stale-company row for the share count picked now: a reason only, or a ``keep``, ``withhold`` or
    ``successor`` decision, which needs a permanent reason and a note. The reason and note already standing append
    nothing. A decision closes as ``kept`` each open audit finding on this count that names only ``stale-18m``.
    """
    from platform_values import flags, stale
    from repositories import stale_company_repo as stale_repo
    from repositories import value_flag_repo as flag_repo

    _require_email(by)
    if action not in stale.ACTIONS:
        raise PlatformValueInvalid("stale_bad_action", f"not a stale-company action: {action!r}")
    if reason not in stale.REASONS:
        raise PlatformValueInvalid("stale_bad_reason", f"not a stale-company reason: {reason!r}")
    text = (note or "").strip() or None
    ticker = (successor_ticker or "").strip().upper() or None
    cik = _successor_cik(successor_cik)
    if action in stale.DECIDING_ACTIONS:
        if not stale.is_permanent(reason):
            raise PlatformValueInvalid(
                "stale_needs_permanent", f"{action} needs a permanent reason, not {reason}"
            )
        if text is None:
            raise PlatformValueInvalid("stale_blank_note", f"{action} needs a note")
    if (action == "successor" and reason != "succeeded") or (
        action != "successor" and (ticker or cik)
    ):
        raise PlatformValueInvalid(
            "stale_successor_reason",
            "a successor is named only by the successor action, with the reason succeeded",
        )
    if action == "successor" and not (ticker or cik):
        raise PlatformValueInvalid("stale_no_successor", "name the successor's ticker or CIK")
    _require_idle(conn)
    _company_exists(conn, security_id)
    conn.rollback()

    def body() -> StaleOutcome:
        today = _today()
        picked = state.read_state(conn, security_id, "shares_outstanding", asof=today).value
        if not _is_stale(conn, security_id, picked):
            raise PlatformValueConflict(
                "stale_not_stale", "this company's share count is not past the age limit"
            )
        if action == "withhold" and picked is None:
            raise PlatformValueInvalid(
                "stale_nothing_to_withhold",
                "no share count is shown, so there is nothing to withhold",
            )
        current = stale.applying(stale_repo.standing(conn, [security_id]).get(security_id), picked)
        if stale.is_decided(current):
            raise PlatformValueConflict(
                "stale_already_decided",
                f"a {current['action']} stands on this count (row {current['id']}); reopen it first",
            )
        if (
            action == "reason"
            and current is not None
            and current["action"] == "reason"
            and current["reason"] == reason
            and current["note"] == text
        ):
            return StaleOutcome(
                security_id, current["id"]
            )  # the same reason already stands: no row
        count_date = picked["valid_from"] if picked is not None else None
        filings = stale_repo.ending_filings(conn, [security_id], stale.ENDING_FORMS, today=today)
        proposal = stale.propose(filings.get(security_id, []), count_date)
        evidence = proposal if proposal is not None and proposal.reason == reason else None
        successor_id = _resolve_successor(conn, ticker, cik) if action == "successor" else None
        if successor_id == security_id:
            raise PlatformValueInvalid("stale_self_successor", "a company cannot succeed itself")
        new = stale_repo.append(
            conn,
            security_id=security_id,
            action=action,
            reason=reason,
            count_fact_id=picked["id"] if picked is not None else None,
            count_valid_from=count_date,
            evidence_form=evidence.form if evidence else None,
            evidence_filed=evidence.filed if evidence else None,
            evidence_accession=evidence.accession if evidence else None,
            evidence_url=evidence.url if evidence else None,
            successor_security_id=successor_id,
            successor_ticker=ticker,
            successor_cik=cik,
            note=text,
            decided_by=by,
        )
        closed: list[UUID] = []
        if action in stale.DECIDING_ACTIONS and picked is not None:
            for f in flag_repo.company_open(conn, security_id):
                if f["origin"] != "audit" or f["value_type"] != "shares_outstanding":
                    continue  # quiet: a user's flag, or one on another value, is not this decision's to close
                if stale.stale_only_key(f.get("note")) is None:
                    continue  # quiet: the finding says more than stale, so it stays open
                if f.get("seen_fact_id") != picked["id"]:
                    continue  # quiet: the finding is about another version of the count
                flags.close(
                    conn,
                    f["id"],
                    outcome="kept",
                    note=stale.finding_close_note(action, reason, text or ""),
                    decision_id=None,
                    closed_by=by,
                )
                closed.append(f["id"])
        return StaleOutcome(security_id, new["id"], tuple(closed))

    return _locked(conn, security_id, wait_s, body)


def stale_reopen(
    conn: psycopg.Connection,
    decision_id: UUID,
    *,
    by: str,
    note: str | None = None,
    wait_s: float | None = None,
) -> StaleOutcome:
    """Reopen the company's standing stale-company row: a ``reopen`` row names it, and the row before it stands again
    (WB#1). A closed audit finding is not reopened here."""
    from platform_values import stale
    from repositories import stale_company_repo as stale_repo

    _require_email(by)
    _require_idle(conn)
    target = stale_repo.row(conn, decision_id)
    if target is None:
        raise LookupError(f"no stale-company row with id {decision_id}")
    conn.rollback()
    sid = target["security_id"]

    def body() -> StaleOutcome:
        if target["action"] == stale.REOPEN:
            raise PlatformValueConflict(
                "stale_reopen_of_reopen", "a reopen cannot be reopened; record a new row instead"
            )
        current = stale_repo.standing(conn, [sid]).get(sid)
        if current is None or current["id"] != decision_id:
            raise PlatformValueConflict(
                "stale_not_standing", f"row {decision_id} is not the company's standing row"
            )
        new = stale_repo.append(
            conn,
            security_id=sid,
            action=stale.REOPEN,
            revokes=decision_id,
            note=(note or "").strip() or None,
            decided_by=by,
        )
        return StaleOutcome(sid, new["id"])

    return _locked(conn, sid, wait_s, body)


__all__ = [
    "CORRECTED_SOURCE",
    "CANDIDATE_SOURCE_FALLBACK",
    "PlatformValueConflict",
    "PlatformValueInvalid",
    "StaleOutcome",
    "StewardOutcome",
    "stale_decide",
    "stale_reopen",
    "approve",
    "correct",
    "dismiss",
    "undo",
    "pin",
    "unpin",
]
