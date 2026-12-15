"""THE STEWARD'S ACTIONS on a platform value (V2 W2c): approve a candidate, correct a value, dismiss a candidate,
undo a decision, pin, unpin; and a stale company's reason or decision and its reopen (``stale_decide``,
``stale_reopen``, migration 0232) (``docs/PLATFORM_VALUES.md``).

ONE MODULE, ONE SHAPE. Every action:

1. reads what it acts on (a candidate, a decision: append-only rows, so the company they name cannot change) and
   ends that read;
2. takes the company write lock (``db.write_lock.acquire_company_lock``, the request wait
   ``Settings.ingest_lock_request_wait_s``): ``CompanyLockBusy`` when another writer or a repair holds it, with
   nothing written;
3. RE-READS the state under the lock and checks its rule;
4. APPENDS (never updates): the fact (approve, correct; through ``ingest_shares_outstanding`` /
   ``ingest_cash_burn``, stamped ``ratified_by=<the steward's email>``), then the decision (or the pin event);
5. stamps the company changed in the SAME transaction (``db.change_stamp.mark_changed``), commits, releases.

The steward's email (``by``) is the signed-in user's, never a request body's. A value is written only when it
will be SHOWN: the correction rule (``domain.platform_values.correction_wins``, approved decision D1 (a)) runs
under the lock before the write, and the meter's own pick is re-read after it; a value that would not be shown is
REFUSED with the date that blocks it, never silently stored.

THE TRANSACTION IS THE ACTION'S. It must start with no open transaction on ``conn`` (``RuntimeError`` otherwise):
the write's ``recorded_at`` is its transaction's start, which then falls after the lock was taken, so the new row
is the company's newest write (the tie-break of D1 (a)). On any failure the transaction is rolled back.

THE ERRORS (``app.routers.admin_platform_values`` maps them to statuses):

- ``LookupError`` — no such company, candidate or decision (404);
- ``PlatformValueConflict`` — the state refuses it (409): ``already_decided``, ``older_than_shown`` (with the
  ``blocking`` row), ``not_shown``, ``wrong_candidate``, ``undo_of_undo``, ``already_undone``,
  ``already_pinned``, ``not_pinned``;
- ``PlatformValueInvalid`` (a ``ValueError``) — the request cannot be stored (422): ``after_today``,
  ``nothing`` (a "nothing" candidate has no value), ``no_value`` (a flag without the value), ``no_basis`` (a
  share count held for its basis, ``platform_values.basis.BASIS_HOLDS``: only a Fix that sets the basis closes it),
  ``bad_ads``,
  ``bad_values`` (also a currency that is not an ISO code, an investment part below zero or above the cash),
  ``blank_reason``, ``decision_note`` (an approve or correct
  whose note is missing or under ``DECISION_NOTE_MIN`` characters);
- ``db.write_lock.CompanyLockBusy`` — busy (409).

Display only: neither table is a call input, so no action here can move a call, a verdict or a grade. Company
catalysts are not here (approved decision D5: W6).
"""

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

# The values each type takes (``correct``'s ``values``). A cash/burn value's ``currency`` (the statement's ISO
# code) and ``investments_usd`` (the investment part inside the cash) are optional: None = not recorded (0208);
# so is its year-to-date pace, ``ytd_quarterly_burn_usd`` with its span ``ytd_burn_days`` (both or neither, 0209).
_PACE_KEYS = ("ytd_quarterly_burn_usd", "ytd_burn_days")
_VALUE_KEYS: dict[str, frozenset[str]] = {
    "shares_outstanding": frozenset(
        {
            "shares",
            "ads_ratio",
            "ads_ratio_status",
            "ads_ratio_changes_on",
            "ads_ratio_read_on",  # 0229: the day the ratio was read, and the count's share basis
            "count_basis_date",
        }
    ),
    "cash_burn": frozenset(
        {"cash_usd", "quarterly_burn_usd", "currency", "investments_usd", *_PACE_KEYS}
    ),
}
# Where approve reads a value key on the candidate when the names differ: the candidate keeps the extractor's
# ``statement_currency`` (0200), the fact stores it as ``currency`` (0208).
_CANDIDATE_COLUMN: dict[str, str] = {"currency": "statement_currency"}
_CURRENCY = re.compile(CURRENCY_CODE_PATTERN)
_REQUIRED: dict[str, tuple[str, ...]] = {
    "shares_outstanding": ("shares",),
    "cash_burn": ("cash_usd", "quarterly_burn_usd"),
}


class PlatformValueConflict(Exception):
    """The value's state refuses the action (409). ``kind`` names why; ``blocking`` is the row that would still
    be shown (``older_than_shown`` / ``not_shown``), else None. The message carries the detail (dates, filing).
    """

    def __init__(self, kind: str, message: str, *, blocking: Mapping[str, Any] | None = None):
        super().__init__(message)
        self.kind = kind
        self.blocking = blocking


class PlatformValueInvalid(ValueError):
    """The request cannot be stored (422). ``kind`` names why; the message carries the detail."""

    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind


@dataclass(frozen=True)
class StewardOutcome:
    """What one action wrote: the company and type it acted on, the decision (approve / correct / dismiss /
    undo), the fact version (approve / correct) and the pin event (pin / unpin) — each None when not written.
    """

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
    """Run ``body`` under the company lock in one transaction: commit on success, roll back on any failure, release
    after the commit (``CompanyLockBusy`` from the lock itself, with nothing written)."""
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
    """The correction rule (D1 (a)) against the per-filing rows the meter reads now, under the lock."""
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
    """After the write, inside the same transaction: the meter's own pick must be the new row, else refuse (the
    caller's rollback discards it). Belt and braces for the rule above: never a stored value nobody sees.
    """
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
        ratified_by=by,  # the steward's email (the 0206 vocabulary)
        vouched=vouched,
        tenant_id=DATA_TENANT_ID,  # platform data: one value for every workspace
    )
    if fact_type == "shares_outstanding":
        shares = float(values["shares"])
        splits = basis.live_splits(conn, security_id)
        _refuse_a_basis_before_a_split(values, event_date, splits)
        _refuse_a_split_ahead(values, event_date, splits)
        if filing_accession is None and filing_accepted is None:
            # F9 / S13: a filing that states this count on this date (a companyfacts cover row, or the cited filing's
            # own inline cover) and its acceptance; cache only; none = it counts from now (late, never early)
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
                # invariant #1: the filing found by count and date was public before a date this version carries
                # (or cannot be shown to state its ratio): it counts from its own save
                filing_accession, filing_accepted = None, None
        on_file = _same_count_versions(conn, security_id, shares, event_date)
        if filing_accepted is not None and any(not _same_ads(row, values) for row in on_file):
            # invariant #1: this count on this date is already on file with other ADS or basis fields, so this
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
    """Every stored version of this count on this date that a read can see (a version an undo set aside is skipped,
    ``db.set_aside``), with the fields the ADS and basis rules read. If one differs from the new values in an ADS or basis field (``_same_ads``), the new version
    changes only those fields: a filing found by its count and date (``shares_publication``) or a candidate's stored
    filing states the OLDER fields, not these, so the new version takes no inherited acceptance and counts from its
    own ``recorded_at`` (late, never early; invariant #1). A first write of a count and date keeps the filing's
    acceptance. Any differing version blocks it, so a Fix back to an earlier reading still counts from its save.

    A set-aside version is skipped (WB#1): after an undone Fix, approving the original candidate states exactly what
    its filing carries, and no read on either clock ever sees the undone version, so nothing stated before that
    acceptance can change (invariant #1 holds); counting it would drop the acceptance and could then refuse the
    Approve for an open basis.
    """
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
    """Is ``d`` on or before the filing's own day, computed STRICTLY? The filing's day is the ET date of its
    acceptance, or, for an acceptance between 17:30 and 22:00 ET (EDGAR's close), the NEXT WEEKDAY (Regulation S-T
    13(a)(2): such a filing is deemed filed the next business day). No holiday slack (unlike
    ``ingest.edgar.acceptance._rolls_to``, which judges a stated filing date): a read or a basis one day later would
    ride an earlier acceptance. A real holiday then only makes the version count from its save: late, never early.
    An instant after 22:00 ET is no real acceptance but the end-of-day bound stored when only the filing date is
    known (``filing_date_bound``): its ET date IS the filing date.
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
    """Invariant #1 on a FIRST write: can this version's fields have been read from the filing found by count and
    date (``found``, accepted ``accepted``)? The test is the READ, never the effective dates the filing states:

    - ``ads_ratio_read_on`` and ``count_basis_date`` must be on or before that filing's own day
      (``_on_or_before_filing``: the after-17:30 roll never misfires); a read day or a basis after it is a later
      filing's statement;
    - ``ads_ratio_changes_on`` is NOT judged: a filing states a ratio change ahead of it (a future date is normal);
    - a ``known`` ratio with no read day (a candidate queued before 0229, or a Fix that leaves it blank) is read from
      the filing it cites: kept only when the found filing IS the cited one (``source_ref``), else not provably
      that filing's statement.

    Otherwise the version takes no acceptance and counts from its own save: late, never early."""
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
    """0229: a share count stored with NO filing acceptance and NO ``count_basis_date`` reads as a count on its own
    date's basis, so ``domain.ads.count_scale`` puts every later split on it, unwithheld. When a live split (in
    force, or in review: once confirmed it would be applied) has its first session after the count's date and on or
    before today, nothing says the count is pre-split: it may already be on the split's basis (a figure a filing or
    the steward states after the split). The write is refused (``bad_values``) until the Fix sets the basis. The
    rule is ``platform_values.basis.open_basis_split``, the machine's too. Not refused: a count dated on or after
    the newest live split, a count with a basis, a write carrying a filing acceptance (the reader's own rule
    withholds that cap when the filing came after the split; a split already listed at the acceptance is
    ``_refuse_a_split_listed_at_acceptance``'s; a split not yet in force is ``_refuse_a_split_ahead``'s,
    acceptance or not), a company with no live split after the count's date. Never a save time stored as an
    acceptance."""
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
    """A share count with no basis while a live split not yet in force falls after its date is refused
    (``bad_values``) WHATEVER its filing acceptance (``platform_values.basis.split_ahead``): the read side cannot tell
    a held post-split count from a pre-split one, so the write names the basis or waits. Every steward write of a
    share count passes here (Approve, Fix, the Workbench's ratify)."""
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
    """A share count WITH a filing acceptance and no basis while a live split, in force or not, has its first session
    after the count's date and was already listed when the filing was accepted (``platform_values.basis.
    split_listed_at_acceptance``, the machine's rule too): the filer may state it post-split, and the reader withholds
    the cap only for a filing accepted after that first session, so stored as it stands the split could be applied
    twice. Refused (``bad_values``) until the Fix names the basis. A split first listed after the acceptance leaves
    the write as it is."""
    listed = basis.split_listed_at_acceptance(values, event_date, splits, accepted)
    if listed is not None:
        raise PlatformValueInvalid(
            "bad_values",
            BASIS_LISTED.format(d=listed.effective_date.isoformat(), accepted=str(accepted)),
        )


def _refuse_a_basis_before_a_split(
    values: Mapping[str, Any], event_date: date, splits: list
) -> None:
    """A ``count_basis_date`` later than the count's own date and up to ``ads.BASIS_WINDOW_SESSIONS`` sessions
    before a live split's listed first session is that split's legal date: stored, ``count_scale`` would apply the
    split again (it withholds such a row). Refused (``bad_values``) with the listed date to use
    (``platform_values.basis.split_after_basis``)."""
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
    """W4: does the fix state the candidate's ADS reading too (status, exact ratio, change date, and since 0229 the
    day the ratio was read and the count's share basis)? A fix that changes any of them is another statement than
    the one the candidate's filing was found to carry (``db.public_clock._SAME_STATEMENT``), so it never inherits
    that filing's acceptance as its own."""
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
    """S13: the candidate's own stored filing and acceptance, for a fix that closes it, ONLY when the fix states the
    candidate's count on the candidate's date (the statement that filing was found to carry). A fix that changes
    the count or the date never inherits it: it is looked up afresh (``_write_fact``), else counts from the save.
    Share counts only (a cash/burn value stores no filing)."""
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
    """A cash/burn value's optional parts: ``currency`` an ISO code (three capital letters), the year-to-date pace
    (``ytd_quarterly_burn_usd`` finite with ``ytd_burn_days`` a whole number above zero, both or neither),
    ``investments_usd`` a finite, non-negative part no larger than ``cash_usd`` (it is INSIDE the cash). Else
    ``bad_values`` (422).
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
    """A share count's ADS fields: status in ``ads.STATUSES`` (or None), ``known`` paired with a positive exact
    decimal ratio, ``terminated`` with ``ads_ratio_changes_on``, no change date on ``None`` / ``unread``, and the
    day the ratio was read (0229) only with ``known``. Else ``bad_ads`` (422)."""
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
            bad = True
    if bad:
        raise PlatformValueInvalid(
            "bad_ads",
            "an ADS ratio (above zero, an exact decimal) goes with ads_ratio_status 'known', and 'known' needs "
            "a ratio; 'unread' carries no ratio; 'terminated' carries no ratio and needs ads_ratio_changes_on "
            "(the day the ADR program ended); a change date goes only with 'known' or 'terminated'; the day the "
            "ratio was read goes only with 'known'",
        )


def _check_basis(values: Mapping[str, Any], event_date: date, today: date) -> None:
    """A share count's ``count_basis_date`` (0229) is on or after the count's own date (``event_date``) and on or
    before ``today`` (the market date, ``domain.market_time``): the basis the count is stated on is never older
    than the count, and a basis after today would silently skip every split before it. Setting it to the count's
    date says "the count is on the basis of its own date" (pre-split), which settles a withheld cap the same as a
    later day does. ``ads_ratio_read_on`` is on or before today too (that it goes only with ``known`` is
    ``_check_ads_parts``). Else ``bad_values`` (422)."""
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
    """The steward's note on an approve or correct (the decision's ``reason``), trimmed: required, at least
    ``DECISION_NOTE_MIN`` and at most ``PROSE_MAX`` characters, so a later reader can check why the value was chosen
    (the filing, the sentence that decides it, the second source). ``decision_note`` (422) otherwise. No caller is
    exempt: no machine writes these decisions."""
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
    """APPROVE a flagged candidate: write its OWN values as the company's value (its ``source``, filing, date,
    ADS fields, filing acceptance, a cash/burn candidate's statement currency, investment part and year-to-date
    pace, and the candidate's own note), stamped
    with the steward's email, plus an ``approve`` decision that closes the candidate. ``note`` (required,
    ``decision_note``) is the steward's reason, stored on the decision.

    Refused: a "nothing" candidate or a flag missing its value (422); a share count held for its basis
    (``no_basis``, 422, whatever its acceptance: ``platform_values.basis.BASIS_HOLDS``); a candidate already decided,
    or one a newer
    value on file would still outrank (409, naming that value's date and filing); a date after today (422).
    """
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
            # W4: the candidate's EXACT ratio (0222), never its integer column alone (a fraction has none)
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
    """CORRECT the company's value: the steward's own values, citing the filing (``source_ref``, required) and
    its date (``event_date`` -> ``valid_from``), stamped with the steward's email, plus a ``correct`` decision.
    ``note`` (required, ``decision_note``) is the steward's reason, stored ONLY on the decision (steward routes
    read it): the fact's own note, which every workspace's meter provenance shows, is the closed candidate's note
    (``candidate_id``), else None, without its pace when the correction states none.
    With ``candidate_id`` the decision also closes that candidate (it must be this company's and type's, and
    open).

    ``values``: shares ``{shares, ads_ratio?, ads_ratio_status?, ads_ratio_changes_on?, ads_ratio_read_on?,
    count_basis_date?}`` (W4: a ratio may be a fraction; 0229: the day the ratio was read, and the share basis the
    count is stated on, never before ``event_date``; ``domain.ads``); cash/burn ``{cash_usd, quarterly_burn_usd,
    currency?, investments_usd?, ytd_quarterly_burn_usd?, ytd_burn_days?}`` (an ISO code; a non-negative part no
    larger than the cash; the pace with its span: else 422). A cash/burn correction that does not state the pace
    stores none, and the machine-written pace is dropped from its note (``domain.burn_pace.drop_pace``).
    THE RULE (D1 (a)): the value wins when its date is on or after the shown value's (another filing's) and not
    after today; else it is refused with the date that blocks it (``after_today`` 422, ``older_than_shown``
    409). ``source`` defaults to ``ratified``; ``vouched`` is confirm/override provenance (never a score input).

    WHEN A FIXED SHARE COUNT COUNTS FROM (S13, invariant #1): the filing of the candidate it closes when the fix
    keeps that candidate's count and date; else a filing on file that states this count on this date
    (``ingest.shares.shares_publication``: a companyfacts cover row, or the cited filing's own inline cover; cache
    only); else the save itself. Late, never early: a derived count (weighted, net of treasury) counts from the save,
    and so does a version that changes only the ADS or basis fields of a count and date already on file, whatever
    filing states that count and date (``_same_count_versions``). Any count it would store with no acceptance and no
    basis, when a live split falls after the count's date, is refused (``bad_values``, ``_refuse_an_open_basis``),
    and so is a count with an acceptance and no basis when such a split was already listed at that acceptance
    (``_refuse_a_split_listed_at_acceptance``). The Admin page calls this action Fix.
    """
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
    # note either: that pace would no longer describe the corrected burn (a reader falls back to the note only for
    # a row written before 0209, whose pace columns are NULL)
    drop = fact_type == "cash_burn" and values.get("ytd_quarterly_burn_usd") is None

    def body() -> StewardOutcome:
        publication: dict[str, Any] = {}
        # the fact's note is the closed candidate's own (machine) note, never the steward's words: a fact note
        # reaches every workspace through the meter provenance (``workbench.scoring._prov``)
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
    """DISMISS a candidate: a ``dismiss`` decision closes it; no fact changes. ``reason`` is required (422 when
    blank); 409 when a decision already stands."""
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
    """UNDO a decision: an ``undo`` row names it. An undone approve or correct has its fact version set aside
    (``db.set_aside``: every read skips it and falls back to the version before); an undone approve, correct or
    dismiss reopens its candidate. 409 for an undo (it cannot be undone: make a new decision) and for a decision
    already undone."""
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
    """PIN the company's value: from now on the machine records a newer clean filing value as a flagged candidate
    for the steward instead of applying it (W2b). 409 when already pinned."""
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
    """UNPIN the company's value (the pin's inverse): the machine applies a newer clean filing value again. 409
    when not pinned."""
    return _pin_event(conn, security_id, fact_type, action="unpin", by=by, note=note, wait_s=wait_s)


# --- stale companies (migration 0232; ``platform_values.stale``) -------------------------------------------------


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
    """The successor's security id when the master holds EXACTLY one company for what was typed (the ticker, the
    CIK, or both agreeing), else None: kept as plain text, unresolved. Never a fuzzy match (invariant 11).
    """
    from repositories import stale_company_repo as stale_repo

    by_ticker, by_cik = stale_repo.master_matches(conn, ticker=ticker, cik=cik)
    pools = [set(ids) for given, ids in ((ticker, by_ticker), (cik, by_cik)) if given]
    pool = set.intersection(*pools) if pools else set()
    return next(iter(pool)) if len(pool) == 1 else None


def _is_stale(
    conn: psycopg.Connection, security_id: UUID, picked: Mapping[str, Any] | None
) -> bool:
    """Is the company stale now: its picked share count past the age limit, or no count picked while its newest
    FLAG candidate carries ``no-current-sec-count`` (a newer "nothing" does not hide it)? The Stale tab lists by the
    same read (``stale_company_repo.no_current_count_companies``), so every company it lists can be decided.
    """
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
    """Record a STALE COMPANY row for the share count picked now (``platform_values.stale``): ``reason`` (a reason
    only), or a decision: ``keep`` (the count stays shown; the company leaves the queue), ``withhold`` (no ``meter_value``:
    the values block, the queue, the vendor check and the split rescale drop it; Admin still shows it; on a live view
    the market caps, Build Studio and the data flags read it as no count) or ``successor`` (names the successor: an exact master match, else plain text; nothing is re-pointed).
    A decision needs a permanent reason and a note. Recording the reason and note that already stand appends nothing
    (idempotent). When the reason matches the machine's proposal, its evidence is
    stored with the row. A decision closes, as ``kept`` with its note, each open audit finding on this count that
    names only ``stale-18m``. Under the company lock, appended, stamped and committed.

    422 (``PlatformValueInvalid``): ``stale_bad_action``, ``stale_bad_reason``, ``stale_needs_permanent``,
    ``stale_blank_note``, ``stale_successor_reason``, ``stale_no_successor``, ``stale_bad_cik``,
    ``stale_self_successor``, ``stale_nothing_to_withhold``. 409 (``PlatformValueConflict``): ``stale_not_stale``
    (the count is current), ``stale_already_decided`` (reopen first). 404: no such company."""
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
                    continue
                if stale.stale_only_key(f.get("note")) is None:
                    continue
                if f.get("seen_fact_id") != picked["id"]:
                    continue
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
    """REOPEN a stale-company row: a ``reopen`` row names it, and the row before it stands again (a true inverse,
    WB#1) when one still stands: undoing a Keep over a recorded reason leaves that reason standing. A reopened
    decision returns the company to the share-count queue, and a withheld count is no longer withheld. Only the
    company's standing row can be reopened. A closed audit finding is not reopened here (the company page's Reopen does that). 404 no such row;
    409 ``stale_reopen_of_reopen``, ``stale_not_standing``."""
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
