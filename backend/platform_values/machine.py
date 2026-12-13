"""THE MACHINE WRITER (V2 W2b): one extraction result in, platform values out — the only code that turns the
deterministic extractor's parse of a company's filings into a share count or a cash/burn value
(``docs/PLATFORM_VALUES.md``, "The machine writer").

``record_extraction`` takes an ``ExtractionResult`` (what ``ingest.edgar.extract.extract_with_annual_fallback``
returns; already fetched — no network here) and, for EACH value type, does exactly one thing:

- a clean **AUTO** value → ``domain.platform_values.machine_action`` decides: **apply** it (a fact stamped
  ``ratified_by='auto'`` in the data tenant), record it as a flagged **candidate** (the company is pinned: the
  steward reviews every new filing value), or **skip** it (``already_on_file`` — ANY stored version of the filing,
  set-aside ones included, so an undone approve is never re-applied; ``older_than_on_file`` — a date on or before
  the value shown, except an ``annual-cover`` count dated the same day as a machine ``10-q-cover`` value, which is
  applied (the same-day annual tie, PR D1); ``after_today`` — a value dated after today could never be shown, D1). A
  strictly newer filing is applied over a verified value unless the company is pinned (D3 (a)). A filing whose
  count and date are on file is never written again, whoever wrote it: when the share basis the reading settles
  (``settle``) is missing from that stored count, a flagged candidate (``count-basis-open``) asks the steward for a
  Fix instead, once; until then the stored count's cap is shown and can be off by the split ratio.
- an annual foreign filer's **FLAG share count that its financial statements confirm** (``statements-agree``) **and
  whose other flags are the annual ones** (``annual-cover``, ``stale-cover``), no older than ``ExtractorConfig.annual_shares_auto_max_age_days`` (400) on today's market date
  → treated as AUTO (``domain.platform_values.annual_shares_auto_eligible``, the extractor plan's PR 5): the same
  ``machine_action`` above, and an applied one's note adds that it is an annual figure, its as-of date, age and
  flags. Share counts only: annual cash and burn always waits for the steward.
- a **FLAG** value (or an AUTO value with no parsed number) → a ``flag`` candidate carrying the raw values, the
  flags, the filing and the located passages. Never a fact.
- **nothing** → a ``nothing`` candidate with the extractor's reason (``no-annual-filing``, ``cover-not-located``,
  ``cash-generative``, ``financials-in-exhibit``, ``exhibit-ambiguous``, ``statements-not-located``, else
  ``no-candidate``). Never a fact. ``cash-generative`` is a state ("runway does not apply"), stored the same way.

A candidate is not a value: it lives outside every fact table, so no meter, as-of read, signal, call or mirror can
read it (``tests/db/test_v2_schema.py``). A candidate that repeats the company's NEWEST candidate for that type
(same outcome, reason, filing, date, flags and values) is skipped, so re-clicking get-data adds no rows; so is a flag
that repeats a FLAG candidate a standing steward decision closes (approve, correct, dismiss), so a dismissed reading
never re-queues after other readings came between; an undone decision closes nothing, and its reading queues again.
A dismissed "nothing" decides no later read.

THE MODEL NEVER SOURCES A NUMBER (invariant #3): only the extractor's own parse is read. A fact carrying an
``estimate_source`` (a model's proposal; today only purity has one) is ignored as if absent, and this module
imports nothing from ``llm``.

LOCKING AND STAMPS (the W2 plan's Q7). The caller fetches first, with the company free; this function then takes
the company write lock (``db.write_lock.acquire_company_lock``: the shared fact-writer gate plus the company,
waiting at most ``wait_s``; ``CompanyLockBusy`` when it cannot, with NOTHING written), RE-READS what is on file
under it (the state, the pin, every stored filing), writes both types in ONE transaction, moves the company's change
stamp in that same transaction (the fact writers stamp; a candidate-only write stamps here), commits, and only then
releases (the release stamps again). Before V2 the route checked "on file?" before its SEC call and never again,
so two clicks at once could both append; under the lock the second re-reads and writes nothing. A fault rolls the
whole transaction back (neither type is half-written) and re-raises.

Caller: one per-company step, ``platform_values.extraction.extract_one``: background extraction (``run_extraction``,
which the nightly leg, onboarding and the ``pipeline.extract_values`` backfill run) and the steward's Extract now
(``app/routers/admin_platform_values.py``), with ``Settings.ingest_lock_request_wait_s``, so one busy company cannot
spend a run's budget. No route calls it directly.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal
from uuid import UUID

import psycopg

from db.change_stamp import mark_changed
from db.write_lock import acquire_company_lock
from domain import ads
from domain.config import DEFAULT_EXTRACTOR_CONFIG, ExtractorConfig
from domain.extraction import ExtractedFact, ExtractionResult, Tier
from domain.filing_refs import filing_on_file
from domain.market_time import market_today
from domain.platform_values import (
    FACT_TYPES,
    MACHINE,
    FactType,
    annual_shares_auto_eligible,
    machine_action,
)
from domain.scopes import DATA_TENANT_ID
from domain.splits import ListedSplit
from ingest.cash_burn import ingest_cash_burn
from ingest.shares import cik_of_source_ref, ingest_shares_outstanding, shares_publication
from platform_values import basis
from platform_values.state import read_state
from repositories import platform_value_repo as repo

# The reason a "nothing" candidate carries when the extractor emitted no value of that type and gave no reason.
NO_CANDIDATE = "no-candidate"

MachineReason = Literal[
    "applied",  # a fact stamped ``auto`` was written
    "already_on_file",  # a version of this filing is stored (set-aside ones too): nothing written
    "older_than_on_file",  # dated on or before the value shown: nothing written
    "after_today",  # dated after today's market date: never written (D1)
    "pinned",  # the company is pinned: a flagged candidate (flag ``pinned``) instead of a fact
    "flagged",  # a FLAG result: a flagged candidate
    "nothing_found",  # the extractor found no value: a "nothing" candidate
]


# The standing decision that closes a candidate (``domain.platform_values.CLOSING_ACTIONS``).
DecidedAction = Literal["approve", "correct", "dismiss"]


@dataclass(frozen=True)
class MachineOutcome:
    """What the machine did with one value type of one extraction.

    ``applied`` = a fact was written (``fact_id``). ``candidate_id`` = the candidate that stands for this result
    (the one written now, or the identical one already stored when ``written`` is False). ``written`` = any row was
    appended for this type now. ``decided_action`` = when nothing was written because the identical FLAG candidate is
    one a standing steward decision closes, that decision's action (``approve`` / ``correct`` / ``dismiss``): THIS
    reading is not queued again (another, newer flag may still wait), and undoing that decision lets it queue again
    (WB#1). None otherwise (written, or the identical candidate still waits)."""

    fact_type: FactType
    applied: bool
    reason: MachineReason
    fact_id: UUID | None = None
    candidate_id: UUID | None = None
    written: bool = False
    decided_action: DecidedAction | None = None


@dataclass(frozen=True)
class _Planned:
    """What the extraction says for one type, worked out BEFORE the lock (no database): ``auto`` (an appliable
    value), ``flag`` (a value for the steward) or ``nothing`` (with ``reason``)."""

    fact_type: FactType
    kind: Literal["auto", "flag", "nothing"]
    fact: ExtractedFact | None = None
    reason: str | None = None
    filing_accession: str | None = None
    filing_accepted: datetime | None = None
    # set when the annual share-count rule made a FLAG count appliable: the note the fact will carry if applied
    annual_note: str | None = None
    # set by ``settle`` when the share basis keeps the count from the meter: the kind the plan had BEFORE the hold.
    # A held plan already reads as one (``kind`` "flag", the hold's flag in the fact's flags and its sentence in the
    # note), for every consumer of the plan; the writer still knows an AUTO reading it would have skipped anyway
    # (already on file, older than shown, after today) and raises nothing new for it (``_decide_and_write``)
    held: Literal["auto", "flag"] | None = None


def _finite(x: float | None) -> bool:
    return x is not None and math.isfinite(x)


def _has_value(fact: ExtractedFact) -> bool:
    if fact.fact_type == "shares_outstanding":
        return _finite(fact.value)
    return _finite(fact.cash_usd) and _finite(fact.quarterly_burn_usd)


def _nothing_reason(result: ExtractionResult, fact_type: FactType) -> str:
    """The extractor's own reason there is no value of ``fact_type``: the runway leg's reason first for cash/burn
    (an annual filer), then the result's (no-annual-filing / cover-not-located), else ``no-candidate``.
    """
    if fact_type == "cash_burn" and result.runway_empty_reason:
        return result.runway_empty_reason
    return result.empty_reason or NO_CANDIDATE


def _annual_note(fact: ExtractedFact, today: date, max_age_days: int) -> str:
    """The sentence an annual count applied by the annual share-count rule adds to its stored note: that it is an
    annual figure, its as-of date and age, the flags it carried and the cap (the extractor's note before it already
    names the form, the as-of date and the ADS ratio)."""
    age = (today - fact.event_date).days
    return (
        f" Applied automatically as an annual figure (the annual share-count rule): a 20-F/40-F cover count as of "
        f"{fact.event_date.isoformat()}, {age} days old on {today.isoformat()}, flags {', '.join(fact.flags)}; "
        f"an annual count is applied up to {max_age_days} days old and waits for the steward after that."
    )


def plan(
    result: ExtractionResult,
    fact_type: FactType,
    *,
    cache_dir: Path | None = None,
    cik: str | int | None = None,
    today: date | None = None,
    cfg: ExtractorConfig = DEFAULT_EXTRACTOR_CONFIG,
    splits: Sequence[ListedSplit] | None = None,
) -> _Planned:
    """Map one value type of ``result`` to auto / flag / nothing (the W2 plan's Q6). No database.

    ``splits``: the company's live split list (``platform_values.basis.live_splits``), when the caller read it: the
    plan is then SETTLED against it (``settle``), exactly as the writer settles it under the lock, so a reader of the
    plan (the verify kit, the audit) sees the basis the machine would store. A share count's
    filing and acceptance (F9, its public instant; ``ingest.shares.shares_publication``, on AUTO and FLAG alike) are
    read from the EDGAR cache on disk, never a request.

    A FLAG share count the annual share-count rule accepts (``annual_shares_auto_eligible``: an annual cover count
    the statements confirm and whose other flags are the annual ones, at most ``cfg.annual_shares_auto_max_age_days`` old on ``today``, the
    market date by default) plans as ``auto`` and then meets ``machine_action`` like any AUTO value.
    """
    fact = next(
        (
            f
            for f in result.facts
            if f.fact_type == fact_type
            and f.estimate_source is None  # the extractor's own parse only
        ),
        None,
    )
    if fact is None:
        return _Planned(fact_type, "nothing", reason=_nothing_reason(result, fact_type))
    kind: Literal["auto", "flag"] = (
        "auto" if fact.tier == Tier.AUTO and _has_value(fact) else "flag"
    )
    annual_note = None
    if kind == "flag":
        day = today or market_today()
        cap = cfg.annual_shares_auto_max_age_days
        if annual_shares_auto_eligible(fact, day, cap):
            kind, annual_note = "auto", _annual_note(fact, day, cap)
    accession = accepted = None
    if fact_type == "shares_outstanding" and _finite(fact.value):
        # S13: a FLAG candidate carries its filing exactly as an AUTO value does; either basis (a companyfacts cover
        # row, or the cited filing's own inline cover) must state this count on this date, else none (late, never early)
        accession, accepted = shares_publication(
            cache_dir,
            cik or cik_of_source_ref(fact.source_ref),
            fact.value,
            fact.event_date,
            cited=fact.source_ref,
        )
    planned = _Planned(fact_type, kind, fact, None, accession, accepted, annual_note)
    if splits is not None:
        planned = settle(planned, splits, today or market_today())
    return planned


def _ads_ratio_columns(f: ExtractedFact) -> tuple[int | None, Decimal | None]:
    """Normalize ``(ads_ratio, ads_shares_per_ads)`` symmetrically via ``ads.storage`` (matching
    ``ingest_shares_outstanding``): a fact supplying either column writes both consistently."""
    if (
        f.ads_ratio is not None
        and f.ads_shares_per_ads is not None
        and ads.ratio_of({"ads_ratio": f.ads_ratio})
        != ads.ratio_of({"ads_shares_per_ads": f.ads_shares_per_ads})
    ):
        raise ValueError(
            f"ads_ratio {f.ads_ratio} and ads_shares_per_ads {f.ads_shares_per_ads} disagree"
        )
    raw = f.ads_shares_per_ads if f.ads_shares_per_ads is not None else f.ads_ratio
    return ads.storage(raw)


def _candidate_columns(p: _Planned, outcome: str, extra_flags: tuple[str, ...] = ()) -> dict:
    if p.fact is None:
        return {"outcome": outcome, "reason": p.reason}
    f = p.fact
    flags = list(f.flags) + [x for x in extra_flags if x not in f.flags]
    cols: dict[str, Any] = {
        "outcome": outcome,
        "flags": flags,
        "source": f.source,
        "source_ref": f.source_ref,
        "event_date": f.event_date,
        "note": f.note or None,
        "located_passages": [lp.model_dump(mode="json") for lp in f.located_passages],
        "filing_accession": p.filing_accession,
        "filing_accepted": p.filing_accepted,
    }
    if p.fact_type == "shares_outstanding":
        whole, exact = _ads_ratio_columns(f)
        cols.update(
            shares=f.value,
            ads_ratio=whole,
            ads_ratio_status=f.ads_ratio_status,
            ads_shares_per_ads=exact,
            ads_ratio_changes_on=f.ads_ratio_changes_on,
            ads_ratio_read_on=f.ads_ratio_read_on,
            count_basis_date=f.count_basis_date,
        )
    else:
        cols.update(
            cash_usd=f.cash_usd,
            quarterly_burn_usd=f.quarterly_burn_usd,
            statement_currency=f.statement_currency,
            investments_usd=f.investments_usd,
            ytd_quarterly_burn_usd=f.ytd_quarterly_burn_usd,
            ytd_burn_days=f.ytd_burn_days,
        )
    return cols


# The candidate columns that make two results "the same" (Q6: outcome, reason, filing, date, flags and values).
_SAME = (
    "reason",
    "source_ref",
    "event_date",
    "shares",
    "cash_usd",
    "quarterly_burn_usd",
    "statement_currency",
    "investments_usd",
    "ytd_quarterly_burn_usd",
    "ytd_burn_days",
    "ads_ratio",
    "ads_ratio_status",
    "ads_shares_per_ads",
    "ads_ratio_changes_on",
    "ads_ratio_read_on",
    "count_basis_date",
)
_NUMERIC = frozenset(
    {
        "shares",
        "cash_usd",
        "quarterly_burn_usd",
        "investments_usd",
        "ytd_quarterly_burn_usd",
        "ads_shares_per_ads",
    }
)


def _same_candidate(stored: Mapping[str, Any], cols: Mapping[str, Any]) -> bool:
    if stored["outcome"] != cols["outcome"]:
        return False
    if sorted(stored.get("flags") or []) != sorted(cols.get("flags") or []):
        return False
    for k in _SAME:
        a, b = stored.get(k), cols.get(k)
        if k in _NUMERIC and a is not None and b is not None:
            if float(a) != float(b):
                return False
        elif a != b:
            return False
    return True


@dataclass(frozen=True)
class _Recorded:
    """What ``_record_candidate`` did: the candidate that stands for the result, whether it was written now, and the
    action of the standing decision that closes it when it was not (``MachineOutcome.decided_action``).
    """

    candidate_id: UUID
    written: bool
    decided_action: DecidedAction | None = None


def _record_candidate(
    conn: psycopg.Connection, security_id: UUID, fact_type: FactType, cols: dict
) -> _Recorded:
    """Append the candidate unless it repeats the company's newest one for this type, or repeats a FLAG a person has
    DECIDED (a standing approve, correct or dismiss): a dismissed reading never comes back, even after other readings
    came between. An undone decision decides nothing, so its reading queues again (WB#1). When nothing is written the
    repeated candidate's id is returned, with its standing decision's action when one closes a repeated flag (the
    newest included), so no one is told a decided reading still awaits them."""
    newest = repo.latest_candidate(conn, security_id, fact_type)
    if newest is not None and _same_candidate(newest, cols):
        closing = (
            repo.standing_decision_for_candidate(conn, newest["id"])
            if newest["outcome"] == "flag"
            else None
        )
        return _Recorded(newest["id"], False, closing["action"] if closing is not None else None)
    decided = next(
        (
            c
            for c in repo.decided_candidates_for(conn, security_id, fact_type)
            if _same_candidate(c, cols)
        ),
        None,
    )
    if decided is not None:
        return _Recorded(decided["id"], False, decided["decided_action"])
    outcome = cols.pop("outcome")
    cid = repo.append_candidate(
        conn, security_id=security_id, fact_type=fact_type, outcome=outcome, **cols
    )
    return _Recorded(cid, True)


def _queued(fact_type: FactType, reason: MachineReason, rec: _Recorded) -> MachineOutcome:
    return MachineOutcome(
        fact_type,
        False,
        reason,
        candidate_id=rec.candidate_id,
        written=rec.written,
        decided_action=rec.decided_action,
    )


def _apply(conn: psycopg.Connection, security_id: UUID, p: _Planned) -> UUID:
    """Write the AUTO value as a fact stamped ``auto`` in the data tenant (the fact writer stamps the company)."""
    f = p.fact
    assert f is not None
    common = dict(
        source=f.source,
        source_ref=f.source_ref,
        event_date=f.event_date,
        note=f"{f.note}{p.annual_note or ''}",
        ratified_by=MACHINE,  # applied by the machine, never confirmed by a human
        vouched=None,  # no estimate was shown to anyone
        tenant_id=DATA_TENANT_ID,  # platform data (V2): one value for every workspace
    )
    if p.fact_type == "shares_outstanding":
        whole, exact = _ads_ratio_columns(f)
        return ingest_shares_outstanding(
            conn,
            security_id,
            shares=f.value,  # the extractor's own parse
            ads_ratio=whole,
            ads_ratio_status=f.ads_ratio_status,
            ads_shares_per_ads=exact,
            ads_ratio_changes_on=f.ads_ratio_changes_on,
            ads_ratio_read_on=f.ads_ratio_read_on,
            count_basis_date=f.count_basis_date,
            filing_accession=p.filing_accession,
            filing_accepted=p.filing_accepted,
            **common,
        )
    return ingest_cash_burn(
        conn,
        security_id,
        cash_usd=f.cash_usd,
        quarterly_burn_usd=f.quarterly_burn_usd,
        currency=f.statement_currency,  # None = not recorded (the periodic path sets none), never assumed USD
        investments_usd=f.investments_usd,
        ytd_quarterly_burn_usd=f.ytd_quarterly_burn_usd,  # the pace (0209); None = not recorded
        ytd_burn_days=f.ytd_burn_days,
        **common,
    )


def _hold(p: _Planned, f: ExtractedFact, flag: str, sentence: str) -> _Planned:
    """``p`` HELD for its share basis: a flagged reading (never a fact), the flag in its flags, the sentence in its
    note, the annual rule's note dropped (nothing is applied), ``held`` the kind it had."""
    flags = list(f.flags) + ([flag] if flag not in f.flags else [])
    return replace(
        p,
        kind="flag",
        fact=f.model_copy(update={"flags": flags, "note": f"{f.note}{sentence}"}),
        annual_note=None,
        held="auto" if p.kind == "auto" else "flag",
    )


def settle(p: _Planned, splits: Sequence[ListedSplit], today: date) -> _Planned:
    """A share count's basis against the company's live split list (``platform_values.basis``, the steward's rules
    too). THE ONE PLACE: the writer calls it under the lock, ``plan`` when given the list (the verify kit, the audit),
    so every consumer of a plan sees the same basis. Pure; idempotent.

    - a reader's basis sitting up to ``ads.BASIS_WINDOW_SESSIONS`` sessions before a live split's listed first
      session is that split's legal date: the listed date is stored instead, and the note says so; a listed date
      after ``today`` (an announced split) is never stored (a basis never lies after today): held,
      ``count-basis-unread``;
    - a reader's basis no live split is near (either side) is not a split the list knows: none is stored, held
      (``count-basis-unread``);
    - a count with no filing acceptance and no basis while a live split falls after its date and on or before today
      is held: ``count_scale`` would scale it from its own date, unwithheld (``count-basis-open``);
    - a count WITH a filing acceptance and no basis while a live split, in force or not, falls after its date and was
      already on the split list when the filing was accepted (``basis.split_listed_at_acceptance``) is held: the filer
      may state it post-split, and ``count_scale`` withholds only a filing accepted after the split's first session
      (``count-basis-open``);
    - any count with no basis while a live split not yet in force falls after its date (``basis.split_ahead``, the
      rule the steward's writes are refused by) is held (``count-basis-open``).

    Held (``_hold``): the plan reads as a flagged reading at once, so the verify kit and the audit see the hold the
    writer acts on; ``held`` keeps the kind it had, and ``_decide_and_write`` writes an AUTO reading's hold only where
    the count would otherwise be written."""
    f = p.fact
    if p.fact_type != "shares_outstanding" or f is None or not _finite(f.value) or p.held:
        return p
    named = f.count_basis_date
    values = {
        "count_basis_date": named,
        "ads_ratio_status": f.ads_ratio_status,
        "ads_ratio_changes_on": f.ads_ratio_changes_on,
    }
    if named is not None:
        after = basis.split_after_basis(values, f.event_date, splits)
        if after is not None and after.effective_date > today:
            d = after.effective_date.isoformat()
            return _hold(
                p,
                f.model_copy(update={"count_basis_date": None}),
                basis.COUNT_BASIS_UNREAD,
                f" The filing names {named.isoformat()} for the split; the split list carries its first trading "
                f"session on {d}, after today, so no count basis is stored yet: the steward settles it with a Fix "
                f"(Approve is refused), or the machine once {d} has passed.",
            )
        if after is not None:
            d = after.effective_date.isoformat()
            f = f.model_copy(
                update={
                    "count_basis_date": after.effective_date,
                    "note": f"{f.note} The filing names {named.isoformat()} for the split; the split list carries "
                    f"its first trading session on {d}, so the count basis is stored as {d} (never applying that "
                    "split twice).",
                }
            )
            p = replace(p, fact=f)
        elif basis.named_split(named, splits) is None:
            return _hold(
                p,
                f.model_copy(update={"count_basis_date": None}),
                basis.COUNT_BASIS_UNREAD,
                f" The filing names {named.isoformat()} for a split, but the split list has no live split within "
                f"{ads.BASIS_WINDOW_SESSIONS} sessions of it, so no count basis is stored: the steward settles it "
                "with a Fix.",
            )
    if p.filing_accepted is None and f.count_basis_date is None:
        open_ = basis.open_basis_split(values, f.event_date, splits, today)
        if open_ is not None:
            return _hold(
                p,
                f,
                basis.COUNT_BASIS_OPEN,
                f" No filing on file dates this count, and a split listed on {open_.effective_date.isoformat()} "
                "falls after its date: which share basis the count is on is open, so it waits for the steward's Fix.",
            )
    listed = basis.split_listed_at_acceptance(values, f.event_date, splits, p.filing_accepted)
    if listed is not None and f.count_basis_date is None:
        return _hold(
            p,
            f,
            basis.COUNT_BASIS_OPEN,
            f" A split listed on {listed.effective_date.isoformat()} falls after this count's date and was already "
            "on the split list when its filing was accepted, and the count names no share basis: it may be pre- or "
            "post-split, so it waits for the steward's Fix.",
        )
    ahead = (
        basis.split_ahead(values, f.event_date, splits, today)
        if f.count_basis_date is None
        else None
    )
    if ahead is not None:
        return _hold(
            p,
            f,
            basis.COUNT_BASIS_OPEN,
            f" A split listed on {ahead.effective_date.isoformat()} is not in force yet and falls after this count's "
            "date, and the count names no share basis: it may be pre- or post-split, so it waits for the steward's "
            "Fix.",
        )
    return p


def _decide_and_write(
    conn: psycopg.Connection, security_id: UUID, p: _Planned, today: date
) -> MachineOutcome:
    """One type, under the lock: re-read what is on file, settle a share count's basis against the split list
    (``settle``), decide, write (no commit). A HELD count (``_Planned.held``) becomes a flagged candidate only where
    it would otherwise be written: a FLAG reading (always a candidate), or an AUTO one the machine would apply or
    queue (pinned); one it skips (already on file, older than shown, after today) raises nothing new.

    A FILING ALREADY ON FILE is never written again, whoever wrote it. One exception to "raises nothing": when the
    skip is ``already_on_file`` and the settled reading names a basis this filing's count and date are stored without
    (``_on_file_without_basis``), a flagged candidate (``count-basis-open``) asks the steward for a Fix, once.
    """
    if p.fact_type == "shares_outstanding" and p.fact is not None:
        p = settle(p, basis.live_splits(conn, security_id), today)
    ft = p.fact_type
    if p.kind == "nothing":
        rec = _record_candidate(conn, security_id, ft, _candidate_columns(p, "nothing"))
        return _queued(ft, "nothing_found", rec)
    if p.kind == "flag" and p.held != "auto":
        rec = _record_candidate(conn, security_id, ft, _candidate_columns(p, "flag"))
        return _queued(ft, "flagged", rec)
    f = p.fact
    assert f is not None
    st = read_state(conn, security_id, ft, asof=today)  # what the meters show NOW, under the lock
    decision = machine_action(
        source_ref=f.source_ref,
        source=f.source,
        event_date=f.event_date,
        stored_refs=repo.stored_source_refs(conn, security_id, ft),
        shown=st.value,
        pinned=st.pinned,
        today=today,
    )
    if decision.action == "apply" and p.held is not None:
        rec = _record_candidate(conn, security_id, ft, _candidate_columns(p, "flag"))
        return _queued(ft, "flagged", rec)
    if decision.action == "apply":
        fid = _apply(conn, security_id, p)
        return MachineOutcome(ft, True, "applied", fact_id=fid, written=True)
    if decision.action == "candidate":
        cols = _candidate_columns(p, "flag", decision.flags)
        return _queued(ft, "pinned", _record_candidate(conn, security_id, ft, cols))
    if (
        decision.reason == "already_on_file"
        and p.held is None
        and _on_file_without_basis(conn, security_id, f)
    ):
        # never written again (a person fixes it): the steward settles the basis with a Fix
        cols = _candidate_columns(
            _hold(p, f, basis.COUNT_BASIS_OPEN, _no_basis_sentence(f)), "flag"
        )
        return _queued(ft, "flagged", _record_candidate(conn, security_id, ft, cols))
    return MachineOutcome(ft, False, decision.reason)  # type: ignore[arg-type] — a skip reason


def _no_basis_sentence(f: ExtractedFact) -> str:
    assert f.count_basis_date is not None
    return (
        f" This filing's count on {f.event_date.isoformat()} is on file with no share basis, and a split listed on "
        f"{f.count_basis_date.isoformat()} has since taken effect: the filing states the count on that split's "
        "basis, so the stored count may have the split applied twice. The machine never writes a filing on file "
        "again: the steward settles the basis with a Fix."
    )


def _on_file_without_basis(conn: psycopg.Connection, security_id: UUID, f: ExtractedFact) -> bool:
    """Is this filing's count on this date stored with NO share basis while the settled reading names one? True only
    when the reading carries a basis and every stored version of the filing is active (an undone version raises
    nothing), carries no basis (a stated basis is a statement, never questioned here), and one is this count on this
    date. Whoever wrote it (machine, steward or carried), nothing is written over it. Share counts only.
    """
    if f.fact_type != "shares_outstanding" or f.count_basis_date is None:
        return False
    refs = [
        r
        for r in repo.stored_source_refs(conn, security_id, f.fact_type)
        if filing_on_file(f.source_ref, [r])
    ]  # the filing under every URL form it is stored with (``machine_action`` matches it the same way)
    rows = [row for r in refs for row in repo.share_versions_of_filing(conn, security_id, r)]
    return (
        bool(rows)
        and all(not r["set_aside"] and r["count_basis_date"] is None for r in rows)
        and any(
            float(r["shares"]) == float(f.value) and r["valid_from"] == f.event_date for r in rows
        )
    )


def record_extraction(
    conn: psycopg.Connection,
    security_id: UUID,
    result: ExtractionResult,
    *,
    wait_s: float,
    cache_dir: Path | None = None,
    cik: str | int | None = None,
    today: date | None = None,
    fact_types: tuple[FactType, ...] = FACT_TYPES,
) -> dict[FactType, MachineOutcome]:
    """Turn ``result`` (the deterministic extractor's, already fetched) into platform values for ``security_id``:
    a fact stamped ``auto``, a candidate, or nothing, per value type (the module docstring has the rules).

    Takes the company write lock (waiting at most ``wait_s``; ``CompanyLockBusy`` with nothing written), re-reads
    what is on file under it, writes both types in ONE transaction with the company's change stamp, COMMITS, then
    releases. Any open transaction on ``conn`` is committed with it, so call it with none. A fault rolls back and
    re-raises. ``cache_dir`` / ``cik``: where to read a share count's filing acceptance (the EDGAR cache on disk;
    ``cik`` defaults to the one in the filing URL). ``today`` defaults to today's market date. ``fact_types``: the
    value types to write (both by default; the annual rescan writes the share count only, steward W3).
    """
    day = today or market_today()
    planned = [
        plan(result, ft, cache_dir=cache_dir, cik=cik, today=day) for ft in fact_types
    ]  # no database
    lock = acquire_company_lock(conn, security_id, wait_s=wait_s)
    with lock:  # released only after the commit below
        try:
            outcomes = {p.fact_type: _decide_and_write(conn, security_id, p, day) for p in planned}
            if any(o.written and not o.applied for o in outcomes.values()):
                mark_changed(
                    conn, [security_id]
                )  # a candidate write, stamped in the same transaction
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
    return outcomes


__all__ = [
    "NO_CANDIDATE",
    "DecidedAction",
    "MachineReason",
    "MachineOutcome",
    "plan",
    "record_extraction",
    "settle",
]
