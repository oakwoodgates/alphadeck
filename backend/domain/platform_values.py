"""Pure rules for a company's platform values (share count, cash and burn): the one pick, who set a
value, its state, the correction rule and the machine's AUTO rule. No database, I/O or clock; every
date is a parameter (``docs/PLATFORM_VALUES.md``).

Every reader that shows "the value" picks with ``pick_current``. A candidate is never the value:
``DerivedState.meter_value`` is the picked fact or None. Display only: the detector protocol
(``signals/base.py``) has no accessor for these tables, so nothing here moves a call.
"""

from __future__ import annotations

import math
import re
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Literal, NamedTuple

from domain.filing_refs import filing_on_file

if TYPE_CHECKING:
    from domain.extraction import ExtractedFact

FactType = Literal["shares_outstanding", "cash_burn"]

# The two platform value types, in display order, and the fact table each lives in.
FACT_TYPES: tuple[FactType, ...] = ("shares_outstanding", "cash_burn")
TABLE_OF: dict[FactType, str] = {
    "shares_outstanding": "fact_shares_outstanding",
    "cash_burn": "fact_cash_burn",
}


class ValueState(StrEnum):
    """The state of one platform value."""

    NO_VALUE = "no_value"  # nothing to show; ``reason`` says why
    FROM_FILING = "from_filing"  # the machine applied a clean filing value (``auto`` / NULL)
    AWAITING_STEWARD = "awaiting_steward"  # no value; a flagged candidate waits for the steward
    VERIFIED = "verified"  # the steward set it, or a V1 row carried over (``operator``)


Ratifier = Literal["machine", "carried", "steward"]

# The ``ratified_by`` vocabulary (migration 0206): the machine's word, the V1 word, and a steward's email (the
# same pattern as the database check: one ``@``, no whitespace).
MACHINE = "auto"
CARRIED = "operator"
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+$")

# The reasons a value is missing (``DerivedState.reason`` when the state is ``no_value``). A "nothing" candidate's
# own reason (no-annual-filing, cover-not-located, cash-generative, ...) is passed through as it is.
NOT_EXTRACTED = (
    "not-extracted"  # no value and no candidate: the extractor has not run (or found no company)
)
DISMISSED = "dismissed"  # the newest candidate was dismissed by the steward
NOT_SHOWN = (
    "not-shown"  # defensive: a standing approve / correct whose fact the read does not return
)

# The decision actions that close a candidate while they stand (``platform_value_decision.action``).
CLOSING_ACTIONS: frozenset[str] = frozenset({"approve", "correct", "dismiss"})

# The "nothing" reasons that are a DETERMINED state of the company, not a failed read: a newer "nothing" with one of
# these, for a period at least as new as the flag's, closes an older open flag (``settles``, ``open_flag``). Only
# ``cash-generative`` (the operating cash flow's sign was read: no runway applies). Every other reason says a read failed or found no filing (``no-annual-filing``,
# ``cover-not-located``, ``no-candidate``, ``financials-in-exhibit``, ``exhibit-ambiguous``,
# ``statements-not-located``, ``purity-not-covered``, and any reason not named yet): it never hides a flag. TODAY THE
# MACHINE WRITES NO DATED "nothing" (its "nothing" candidate carries no ``event_date``, ``machine._candidate_columns``),
# and ``settles`` closes nothing without one: the cash-generative exception closes no flag yet.
SETTLED_NOTHING_REASONS: frozenset[str] = frozenset({"cash-generative"})


def is_steward_email(ratified_by: str | None) -> bool:
    """Is ``ratified_by`` a steward's email (the vocabulary's third word)?"""
    return ratified_by is not None and _EMAIL.match(ratified_by) is not None


def ratifier_kind(ratified_by: str | None) -> Ratifier:
    """Who set a value: ``auto`` or NULL -> ``machine``; an email -> ``steward``; ``operator`` (and any other V1
    free text a shell once stored, which 0206's NOT VALID check leaves in place) -> ``carried``."""
    if ratified_by is None or ratified_by == MACHINE:
        return "machine"
    if is_steward_email(ratified_by):
        return "steward"
    return "carried"


# --- THE ONE PICK -----------------------------------------------------------------------------------------------


def pick_key(row: Mapping[str, Any]) -> tuple:
    """The pick's sort key: ``(valid_from, the write instant, id)``.

    The write instant is ``ingested_at`` when present (a public-clock row), else ``recorded_at``. A
    row without the column sorts below one with it. The id compares as text, which orders UUIDs the
    way Postgres does."""
    written = row.get("ingested_at") or row.get("recorded_at")
    rid = row.get("id")
    return (
        row["valid_from"],
        (0,) if written is None else (1, written),
        "" if rid is None else str(rid),
    )


def pick_current(
    rows: Iterable[Mapping[str, Any]], *, not_after: date | None = None
) -> Mapping[str, Any] | None:
    """The value shown among a company's per-filing rows, or None when none is eligible.

    Picks the max of ``pick_key``; a row dated after ``not_after`` is never picked. Returns the row
    itself, never a copy."""
    eligible = [r for r in rows if not_after is None or r["valid_from"] <= not_after]
    if not eligible:
        return None
    return max(eligible, key=pick_key)


# --- THE STATE --------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class DerivedState:
    """One platform value's state (``derive_state``).

    ``value`` is the picked fact (or None). ``awaiting`` is the flagged candidate waiting when there
    is no value; ``pending`` a newer flagged candidate beside a shown value. ``reason`` is set only
    for ``no_value``. ``pinned``: the steward reviews every future filing value. ``withheld``: the
    steward withheld this old count, so ``meter_value`` is None.
    """

    state: ValueState
    reason: str | None
    ratifier: Ratifier | None
    value: Mapping[str, Any] | None
    awaiting: Mapping[str, Any] | None
    pending: Mapping[str, Any] | None
    pinned: bool
    withheld: bool = False

    @property
    def meter_value(self) -> Mapping[str, Any] | None:
        """The only value a meter may use: the picked fact. A candidate (``awaiting`` / ``pending``) is never
        returned here — "awaiting the steward" is not used by meters, and this is where that is enforced. A withheld
        count is not returned either.
        """
        if self.withheld:
            return None
        if self.state in (ValueState.FROM_FILING, ValueState.VERIFIED):
            return self.value
        return None


def write_key(row: Mapping[str, Any]) -> tuple:
    """A candidate's write order: ``(recorded_at, id)``, the store's total order (the id as its canonical text,
    which orders UUIDs the way Postgres does)."""
    return (row["recorded_at"], str(row["id"]))


def settles(settled: Mapping[str, Any], flag: Mapping[str, Any]) -> bool:
    """Does a "nothing" with a settled reason (``SETTLED_NOTHING_REASONS``) close ``flag``? Only
    when written after the flag (``write_key``) and dated on or after the flag's ``event_date``. A
    "nothing" without a date closes nothing."""
    return (
        settled.get("reason") in SETTLED_NOTHING_REASONS
        and settled.get("event_date") is not None
        and flag.get("event_date") is not None
        and settled["event_date"] >= flag["event_date"]
        and write_key(settled) > write_key(flag)
    )


def open_flag(
    *,
    newest_flag: Mapping[str, Any] | None,
    flag_decision: str | None,
    newest_settled: Mapping[str, Any] | None,
) -> Mapping[str, Any] | None:
    """The flag that waits for the steward (one company and type), or None.

    ``flag_decision`` is the action of the newest flag's standing decision, or None. The flag waits
    while no closing action stands and ``newest_settled`` does not ``settles`` it.
    ``platform_value_repo.awaiting`` is the same rule in SQL.
    """
    if newest_flag is None or flag_decision in CLOSING_ACTIONS:
        return None
    if newest_settled is not None and settles(newest_settled, newest_flag):
        return None
    return newest_flag


_FROM_NEWEST: Any = (
    object()
)  # ``derive_state``'s default: the waiting flag is the newest candidate's own


def derive_state(
    *,
    picked: Mapping[str, Any] | None,
    candidate: Mapping[str, Any] | None,
    candidate_decision: str | None,
    pinned: bool,
    waiting: Mapping[str, Any] | None = _FROM_NEWEST,
) -> DerivedState:
    """The state of one value.

    ``picked`` is ``pick_current``'s row; ``candidate`` the newest candidate; ``candidate_decision``
    the action of its standing decision, or None. ``waiting`` is ``open_flag``'s result (default: an
    undecided flag ``candidate``). A value gives ``from_filing`` or ``verified``, with ``pending``
    when the waiting flag is dated after it; else a waiting flag gives ``awaiting_steward``; else
    ``no_value``."""
    if waiting is _FROM_NEWEST:
        waiting = (
            candidate
            if candidate is not None
            and candidate.get("outcome") == "flag"
            and candidate_decision not in CLOSING_ACTIONS
            else None
        )
    if picked is not None:
        kind = ratifier_kind(picked.get("ratified_by"))
        pending = None
        if waiting is not None and waiting.get("event_date") is not None:
            if waiting["event_date"] > picked["valid_from"]:
                pending = waiting
        state = ValueState.FROM_FILING if kind == "machine" else ValueState.VERIFIED
        return DerivedState(state, None, kind, picked, None, pending, pinned)
    if waiting is not None:
        return DerivedState(ValueState.AWAITING_STEWARD, None, None, None, waiting, None, pinned)
    if candidate is None:
        return DerivedState(ValueState.NO_VALUE, NOT_EXTRACTED, None, None, None, None, pinned)
    if candidate.get("outcome") == "nothing":
        reason = candidate.get("reason") or NOT_EXTRACTED
        return DerivedState(ValueState.NO_VALUE, reason, None, None, None, None, pinned)
    reason = DISMISSED if candidate_decision == "dismiss" else NOT_SHOWN
    return DerivedState(ValueState.NO_VALUE, reason, None, None, None, None, pinned)


# --- THE CORRECTION RULE --------------------------------------------------------------------------


class CorrectionVerdict(NamedTuple):
    """Would a steward's new value be shown? ``reason``: ``wins`` / ``after_today`` / ``older_than_shown``;
    ``blocking`` = the row that would still be shown instead (``older_than_shown`` only)."""

    wins: bool
    blocking: Mapping[str, Any] | None
    reason: Literal["wins", "after_today", "older_than_shown"]


def correction_wins(
    winners: Iterable[Mapping[str, Any]], new_row: Mapping[str, Any], today: date
) -> CorrectionVerdict:
    """Would ``new_row`` (``source_ref`` + ``valid_from``) be the value shown once written?

    ``winners`` are the per-filing rows the meter reads as of ``today``. The new row is the newest
    write, so it wins when its date is on or after every other filing's date and not after
    ``today``."""
    if new_row["valid_from"] > today:
        return CorrectionVerdict(False, None, "after_today")
    others = [w for w in winners if w.get("source_ref") != new_row.get("source_ref")]
    best = pick_current(others, not_after=today)
    if best is not None and best["valid_from"] > new_row["valid_from"]:
        return CorrectionVerdict(False, best, "older_than_shown")
    return CorrectionVerdict(True, None, "wins")


# --- THE MACHINE'S AUTO RULE ----------------------------------------------------------------------


class MachineDecision(NamedTuple):
    """What the machine does with one clean AUTO value: ``apply`` (write a fact ``auto``), ``candidate`` (write a
    flagged candidate carrying ``flags``) or ``skip`` (write nothing). ``reason``: ``pinned`` (candidate),
    ``already_on_file`` / ``older_than_on_file`` / ``after_today`` (skip), None (apply)."""

    action: Literal["apply", "candidate", "skip"]
    reason: str | None
    flags: tuple[str, ...]


def machine_action(
    *,
    source_ref: str,
    source: str,
    event_date: date,
    stored_refs: Collection[str],
    shown: Mapping[str, Any] | None,
    pinned: bool,
    today: date,
) -> MachineDecision:
    """The AUTO rule, in order: skip a date after ``today``; skip a filing with any stored version
    (``stored_refs``, set-aside ones included, by ``filing_on_file``); skip a date on or before the
    shown value's unless ``annual_cover_replaces``; a pinned company gets a candidate; otherwise
    apply. The skips come first, so a pin never offers a reading Approve would refuse."""
    if event_date > today:
        return MachineDecision("skip", "after_today", ())
    if filing_on_file(source_ref, stored_refs):
        return MachineDecision("skip", "already_on_file", ())
    if shown is not None and event_date <= shown["valid_from"]:
        if not annual_cover_replaces(source=source, event_date=event_date, shown=shown):
            return MachineDecision("skip", "older_than_on_file", ())
    if pinned:
        return MachineDecision("candidate", "pinned", ("pinned",))
    return MachineDecision("apply", None, ())


def machine_replacement(
    versions: Iterable[Mapping[str, Any]],
) -> tuple[Mapping[str, Any], Mapping[str, Any]] | None:
    """The steward's newest version and the first machine version written after it and dated after
    it, or None. ``versions``: one company's versions of one type in write order, set-aside ones left
    out. A steward write was shown when made (``correction_wins``); whether it is still off screen is
    the caller's read."""
    rows = list(versions)
    last = max(
        (i for i, r in enumerate(rows) if ratifier_kind(r.get("ratified_by")) == "steward"),
        default=None,
    )
    if last is None:
        return None
    steward_row = rows[last]
    for r in rows[last + 1 :]:
        if (
            ratifier_kind(r.get("ratified_by")) == "machine"
            and r["valid_from"] > steward_row["valid_from"]
        ):
            return steward_row, r
    return None


def annual_cover_replaces(*, source: str, event_date: date, shown: Mapping[str, Any]) -> bool:
    """Does an annual cover count replace a same-day shown value?

    True only when the new value is an ``annual-cover`` count dated exactly the shown ``valid_from``
    and the shown row is a machine-written quarterly cover count: a form switcher's mislabeled
    count. Never over a steward's or carried value.
    """
    return (
        source == ANNUAL_COVER_SOURCE
        and event_date == shown["valid_from"]
        and shown.get("source") == QUARTERLY_COVER_SOURCE
        and ratifier_kind(shown.get("ratified_by")) == "machine"
    )


# --- THE ANNUAL SHARE-COUNT RULE ------------------------------------------------------------------

# The source an annual foreign filer's cover count carries (``ingest.edgar.annual_shares``: a 20-F or 40-F cover).
ANNUAL_COVER_SOURCE = "annual-cover"
# The source a quarterly cover count carries (``ingest.edgar.extract``: a 10-Q cover).
QUARTERLY_COVER_SOURCE = "10-q-cover"
# The flags EVERY annual cover count carries by design: ``annual-cover`` always, ``stale-cover`` once its as-of date
# is more than ~6 months old (on an annual filer that is only its age). A count whose flags are all in this set
# carries no detected risk; any other flag (multi-value-cover, dual-class, ads-ratio-unread, source-disagreement,
# implausible-count, cover-after-filing, pinned, or one not named yet) still queues.
ANNUAL_ONLY_FLAGS: frozenset[str] = frozenset({"annual-cover", "stale-cover"})
# The second source: the filing's financial statements agree with the cover
# (``ingest.edgar.cover_statements``). A cover alone is never applied; this flag must be present.
STATEMENTS_AGREE_FLAG = "statements-agree"
# The ADS-ratio states an applied count may carry: read from the filing, or no ADR evidence (1:1).
_APPLIABLE_ADS_STATUS: frozenset[str | None] = frozenset({"known", None})


def annual_shares_auto_eligible(fact: ExtractedFact, today: date, max_age_days: int) -> bool:
    """Does the machine apply this flagged share count as if it were AUTO?

    True only for a finite ``annual-cover`` count carrying ``STATEMENTS_AGREE_FLAG``, with no flag
    outside ``ANNUAL_ONLY_FLAGS``, an ADS ratio read as at least 1 (or no ADR evidence), and an
    ``event_date`` 0 to ``max_age_days`` days before ``today``. An eligible count then meets
    ``machine_action``.
    """
    if fact.fact_type != "shares_outstanding" or fact.source != ANNUAL_COVER_SOURCE:
        return False
    if fact.value is None or not math.isfinite(fact.value):
        return False
    if STATEMENTS_AGREE_FLAG not in fact.flags:
        return False
    if not set(fact.flags) <= ANNUAL_ONLY_FLAGS | {STATEMENTS_AGREE_FLAG}:
        return False
    if fact.ads_ratio_status not in _APPLIABLE_ADS_STATUS:
        return False
    if fact.ads_ratio_status == "known" and (fact.ads_ratio is None or fact.ads_ratio < 1):
        return False
    age_days = (today - fact.event_date).days
    return 0 <= age_days <= max_age_days


__all__ = [
    "FactType",
    "FACT_TYPES",
    "TABLE_OF",
    "ValueState",
    "Ratifier",
    "MACHINE",
    "CARRIED",
    "NOT_EXTRACTED",
    "DISMISSED",
    "NOT_SHOWN",
    "CLOSING_ACTIONS",
    "SETTLED_NOTHING_REASONS",
    "write_key",
    "settles",
    "open_flag",
    "is_steward_email",
    "ratifier_kind",
    "pick_key",
    "pick_current",
    "DerivedState",
    "derive_state",
    "CorrectionVerdict",
    "correction_wins",
    "MachineDecision",
    "machine_action",
    "machine_replacement",
    "annual_cover_replaces",
    "ANNUAL_COVER_SOURCE",
    "QUARTERLY_COVER_SOURCE",
    "ANNUAL_ONLY_FLAGS",
    "STATEMENTS_AGREE_FLAG",
    "annual_shares_auto_eligible",
]
