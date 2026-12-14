"""The data flags' READER (split plan S3): one function per security, as of the view's day, on the view's clock.

The model and its pure rules are ``domain/data_flags.py``; this module reads the view and composes the
kinds in ``KINDS`` (and the one quiet marker) from the monitors that already exist — it adds no detector of its own:

- ``possible_unconfirmed_split`` — the S5 split-night hold's own rule (``domain/split_hold.py``: ``hold_for``
  over the view's last bars and the split list as the view knows it — what ``signals.split_hold.find_holds``
  reads for the call, so the flag and the card's held line agree).
- ``split_needs_review`` — the split list (``PointInTimeData.split_events``).
- ``mixed_scale_history`` — T4's pure detectors (``pipeline.split_basis.tape_findings`` / ``flap_findings``)
  over the view's WHOLE stored tape (the nightly scan reads 430 days; a stale tail older than that — JAGX's
  2024-09 bars the repair refused — is still a tape that mixes scales, and the flag says which cells it reaches,
  usually none). Flaps are a property of OUR stored versions, so they are read on the LIVE view only, and the
  S2 follow-up applies: a flapping bar whose newest version sits on the split list's scale is SETTLED
  (``settled_flaps``) — the repaired names' old flip history draws nothing. A name whose flap has bars left
  then gets T4's name-level settle check (``split_basis.settle_flap`` — the rule behind Admin's quiet
  "settled" line): when no night's view reads two bases, its flap draws nothing either.
- ``price_feed_stopped`` — ``pipeline.tape_health.is_tape_stale`` on the view's newest bar, read as renamed /
  closed / a plain feed gap by the nightly classifier's carried inventory when the view is today's (a history
  view never borrows today's EDGAR reading — no lookahead, #1).
- ``market_cap_share_count`` — the market cap's own inputs (``workbench.scoring._market_cap``): the newest
  share count and the newest bar, against the splits the list has NOT applied. On the live view a share count the
  steward withheld on the Stale companies tab (``platform_values.stale``) is read as none: no screen shows its
  cap, so it raises no flag (a steward's decision is not a data fault).
- ``fundamentals_not_current`` — ``pipeline.fundamentals_lag`` over the EDGAR cache on disk (the company's
  cached submissions index and companyfacts; no request), on the LIVE view only: the cached copy is today's,
  so a history view cannot say when SEC's data caught up (no lookahead, #1). A company still onboarding is
  not judged.
- ``insider_row_held`` — the held insider rows the READ leaves out because they are owed a steward decision:
  ``domain.insider_holds.hold_states`` over the read's own inputs (``db.insider_resolution.load_inputs``) on the
  view's clock, so the flag says exactly what the insider read did (a history view sees only holds public by its
  night and decisions made by then — no lookahead, #1).
- ``insider_history_mixed`` — the steward's standing insider history flag (``repositories.
  insider_history_data_flag_repo.standing_for``, migration 0226): insider rows dated before its cutoff may hold
  other securities' trades. It describes OUR store, not the market, so every view reads it (a past as-of is where
  it matters most); it never feeds a call.
- ``predecessor_share_basis`` — ``pipeline.predecessor_basis.read_bases`` over the EDGAR cache on disk (the
  current CIK's and each confirmed predecessor's cached companyfacts; no request), on the LIVE view only: the same
  pure judge the fundamentals ingest applies (``ingest.edgar.lineage_facts.share_basis``), so the flag says exactly
  which predecessor's share counts the stored history held out.
- ``fundamentals_refresh_failed`` — ``pipeline.fundamentals_failures.last_failures`` over the run artifacts
  ``run_reads`` already reads (``artifact_reads``): the newest live pass that walked the company decides. On the
  LIVE view only, like ``fundamentals_not_current`` (the artifacts are tonight's record), and skipped under
  ``price_only`` (it reaches no price cell).
- ``fundamentals_newly_missing`` — ``pipeline.fundamentals_failures.newly_missing`` over the same artifacts: the
  newest listing is a 404 after a clean one inside the walk, or, with no clean listing in the walk, the company has
  stored ``fact_fundamentals`` rows (``repositories.fundamentals_repo.with_stored_rows``, one SELECT over the
  candidates). Gated exactly like ``fundamentals_refresh_failed``.
- the ``short_price_history`` marker — ``domain.data_flags.short_history_note`` over the view's tape.

Nothing here writes, and nothing on the call path imports it (``tests/domain/test_data_flags.py``).
"""

from __future__ import annotations

import json
import logging
import math
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from uuid import UUID

from domain import ads
from domain import insider_history_flag as insider_history
from domain.data_flags import (
    BAR,
    FEED_STOPPED,
    FUNDAMENTALS_LAG,
    FUNDAMENTALS_NEWLY_MISSING,
    FUNDAMENTALS_REFRESH_FAILED,
    IN_DOUBT,
    INSIDER,
    INSIDER_DAYS,
    INSIDER_HISTORY_MIXED,
    INSIDER_HOLD_OWED,
    KNOWN_WRONG,
    MARKET_CAP,
    MIXED_SCALE,
    MKTCAP_SHARES,
    PREDECESSOR_SHARE_BASIS,
    PRICE,
    SPLIT_HOLD,
    SPLIT_REVIEW,
    STEP,
    VOLUME,
    DataFlag,
    Evidence,
    Mark,
    MemberFlags,
    SplitLabel,
    all_cells,
    cells_for,
    md,
    short_history_note,
    sort_flags,
)
from domain.insider_history_flag import InsiderHistoryFlag
from domain.insider_holds import (
    BUCKET_OWED,
    OWED_FLAG_CLEARS,
    filing_market_date,
    hold_states,
    owed_flag_reason,
)
from domain.market_time import market_tz
from domain.platform_values import pick_current
from domain.settings import get_settings
from domain.split_hold import COVER_SESSIONS, Hold, hold_for, nearby
from domain.splits import (
    LIVE_STATUSES,
    STATUS_ANNOUNCED,
    STATUS_CONFIRMED,
    STATUS_NEEDS_REVIEW,
    VIA_AUTO,
    VIA_OPERATOR,
    VIA_POLYGON_TAPE,
    VIA_SEC_TAPE,
    ListedSplit,
    direction,
    is_applicable,
    listed_from_row,
    session_distance,
)
from ingest.edgar.lineage_facts import DIFFERS, ShareBasis
from ingest.prices.split_normalize import VENDOR_NOISE
from pipeline.fundamentals_failures import (
    NewlyMissing,
    RefreshFailure,
    last_failures,
    missing_walk,
)
from pipeline.fundamentals_lag import FundamentalsLag, read_lag
from pipeline.predecessor_basis import read_bases
from pipeline.split_basis import (
    CLIFF,
    FLAP,
    FLAP_RECENT_DAYS,
    ISLAND,
    K_MIN,
    BarVersion,
    Finding,
    TapeBar,
    flap_findings,
    read_public_tapes,
    settle_flap,
    tape_findings,
    view_lookback_days,
    window_days,
)
from pipeline.tape_health import is_tape_stale
from platform_values.stale import is_permanent, withhold_rows, withholds
from repositories import fundamentals_repo, insider_history_data_flag_repo, stale_company_repo
from signals.split_hold import HOLD_LOOKBACK_DAYS  # the hold's own read window — one definition

# How near a list row's first session must sit to a hold's step to be "the same split" (the hold's own
# ``COVER_SESSIONS``): a needs-review row the hold already names is not flagged twice.
NEAR_SESSIONS = COVER_SESSIONS

# The repair tool's provenance (``pipeline.repair_split_basis``: KIND / KIND_REVOKE / its log dir) — local
# copies so this read path does not import the repair tool's ingest graph; pinned equal by test.
REPAIR_KIND = "repair_split_basis"
REPAIR_REVOKE_KIND = "repair_split_basis_revoke"
DEFAULT_REPAIRS_DIR = Path(__file__).resolve().parents[2] / "data" / "repairs"

_CONFIRMED_BY = {
    VIA_AUTO: "the SEC filing and Massive.com agree",
    VIA_SEC_TAPE: "the SEC filing and the price tape agree",
    VIA_POLYGON_TAPE: "Massive.com and the price tape agree",
    VIA_OPERATOR: "you confirmed it",
}

_log = logging.getLogger(__name__)


def _num(v: Any) -> float | None:
    return None if v is None else float(v)


def _day(v: Any) -> date:
    return (
        v
        if isinstance(v, date) and not isinstance(v, datetime)
        else date.fromisoformat(str(v)[:10])
    )


def _fmt_k(k: float) -> str:
    return f"{k:.0f}" if k >= 10 else f"{k:.1f}"


# --- the stopped-feed reading the nightly made (the carried stale inventory) ------------------------------


@dataclass(frozen=True)
class StopReading:
    """The nightly classifier's reading of one stopped price tape (``pipeline.tape_health.StaleTape`` as the
    run artifact carries it): its edge, and closed / renamed / acknowledged."""

    edge: date | None
    closed_at: date | None = None
    renamed: bool = False
    edgar_tickers: tuple[str, ...] | None = None
    acknowledged: bool = False
    asof: date | None = None  # the pass's as-of (the reading is today's EDGAR, judged that night)


def stop_readings(doc: Mapping[str, Any] | None) -> dict[UUID, StopReading]:
    """``security_id -> StopReading`` from a carried stale inventory (``cron_run_log.carried_inventory(...)
    .as_doc()`` — the SAME carry-forward the Admin price-feed panel renders). Price rows only; fail-open per
    row (a malformed row is skipped, never a raise)."""
    out: dict[UUID, StopReading] = {}
    if not doc:
        return out
    try:
        pass_asof = _day(doc["asof"]) if doc.get("asof") else None
    except ValueError:
        pass_asof = None
    for t in doc.get("theses") or []:
        if not isinstance(t, Mapping):
            continue
        for s in t.get("tape_stale") or []:
            try:
                if not isinstance(s, Mapping) or (s.get("kind") or "price") != "price":
                    continue
                sid = UUID(str(s["security_id"]))
                if sid in out:
                    continue
                listed = s.get("edgar_tickers")
                out[sid] = StopReading(
                    edge=_day(s["edge"]) if s.get("edge") else None,
                    closed_at=_day(s["closed_at"]) if s.get("closed_at") else None,
                    renamed=bool(s.get("renamed")),
                    edgar_tickers=(
                        tuple(str(x) for x in listed) if isinstance(listed, list) else None
                    ),
                    acknowledged=bool(s.get("acknowledged")),
                    asof=pass_asof,
                )
            except Exception:  # noqa: BLE001 — skip a malformed row, never blank the flags
                continue
    return out


# --- history corrected: the repair tool's provenance, and the price leg's first-night application ---------


@dataclass(frozen=True)
class Correction:
    """Alpha Deck re-scaled the vendor's bars before one listed split: when, how many, and why (the repair's
    per-bar labels — ``raw`` = the vendor had not adjusted them)."""

    on: date
    bars: int
    labels: tuple[str, ...] = ()
    source: str = "repair"


_CORRECTIONS_CACHE: dict[str, Any] = {"key": None, "value": {}}


def repair_corrections(base_dir: Path | None = None) -> dict[tuple[str, date], Correction]:
    """``(security_id, key_date) -> Correction`` from every split-basis repair provenance file under
    ``data/repairs`` that was not revoked: a split counts as corrected when the repair re-scaled at least one
    bar dated before its first session. Cached on the directory's (name, mtime) listing; a missing directory
    or an unreadable file reads as no correction (fail-open — a display read)."""
    run_dir = base_dir or DEFAULT_REPAIRS_DIR
    if not run_dir.exists():
        return {}
    files = sorted(run_dir.glob("*split-basis*.json"))
    key = (str(run_dir), tuple((p.name, p.stat().st_mtime_ns) for p in files))
    if _CORRECTIONS_CACHE["key"] == key:
        return _CORRECTIONS_CACHE["value"]
    applies: list[dict] = []
    revoked: set[str] = set()
    for p in files:
        try:
            blob = json.loads(p.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            continue
        if not isinstance(blob, dict):
            continue
        if blob.get("kind") == REPAIR_REVOKE_KIND and blob.get("revokes"):
            revoked.add(str(blob["revokes"]))
        elif blob.get("kind") == REPAIR_KIND and blob.get("recorded_at"):
            applies.append(blob)
    out: dict[tuple[str, date], Correction] = {}
    for blob in applies:
        if str(blob["recorded_at"]) in revoked:
            continue
        try:
            on = datetime.fromisoformat(str(blob["recorded_at"])).astimezone(market_tz()).date()
        except ValueError:
            continue
        for comp in blob.get("companies") or []:
            if not isinstance(comp, dict) or not comp.get("security_id"):
                continue
            splits: list[tuple[date, date, float]] = []
            for s in comp.get("splits") or []:
                try:
                    splits.append(
                        (_day(s["key_date"]), _day(s["effective_date"]), float(s["factor"]))
                    )
                except (KeyError, ValueError, TypeError):
                    continue
            hits: dict[date, list[str]] = defaultdict(list)
            for b in comp.get("bars") or []:
                if not isinstance(b, dict) or not b.get("d"):
                    continue
                for kd in _corrected_splits(_day(b["d"]), str(b.get("factor") or ""), splits):
                    hits[kd].append(str(b.get("label") or ""))
            for kd, labels in hits.items():
                out[(str(comp["security_id"]), kd)] = Correction(
                    on=on, bars=len(labels), labels=tuple(sorted({x for x in labels if x}))
                )
    _CORRECTIONS_CACHE["key"], _CORRECTIONS_CACHE["value"] = key, out
    return out


def _factor_of(text: str) -> float | None:
    """The repair's per-bar correction ("x16", "x4/25", "x1.0441") as a number, or None."""
    t = text.strip().lstrip("x")
    try:
        if "/" in t:
            a, b = t.split("/", 1)
            return float(a) / float(b)
        return float(t)
    except (ValueError, ZeroDivisionError):
        return None


def _corrected_splits(
    d: date, factor_text: str, splits: Sequence[tuple[date, date, float]]
) -> list[date]:
    """Which listed splits (key dates) one re-scaled bar was corrected for: the NEWEST splits after it whose
    factors multiply to the bar's correction (a raw bar lacks the newest splits; a doubled bar carries them
    twice: the inverse), else — a mis-factored bar, or no product that matches — the first split after it.
    """
    after = sorted((s for s in splits if s[1] > d), key=lambda s: s[1], reverse=True)
    if not after:
        return []
    f = _factor_of(factor_text)
    if f is not None and f > 0:
        p = 1.0
        for i, s in enumerate(after):
            p *= s[2]
            if abs(abs(math.log(p)) - abs(math.log(f))) < 0.01:
                return [x[0] for x in after[: i + 1]]
    return [after[-1][0]]


def first_night_corrections(
    payloads: Iterable[Mapping[str, Any]],
) -> dict[tuple[str, date], Correction]:
    """``(security_id, first_session) -> Correction`` from the run artifacts' ``split_reads`` (S2): the price
    leg re-scaled a split's pre-split history on the split's first night ("1-for-200 reverse split
    2026-10-26"). Keyed by the split's FIRST SESSION (the label carries no key date — they agree on every
    list row except an operator re-date). Only the payloads handed in (the newest passes)."""
    out: dict[tuple[str, date], Correction] = {}
    for doc in payloads:
        if doc.get("mode") != "live" or not isinstance(doc.get("split_reads"), Mapping):
            continue
        try:
            on = _day(doc["asof"])
        except (KeyError, ValueError):
            continue
        for sid, v in doc["split_reads"].items():
            if not isinstance(v, Mapping):
                continue
            n = int((v.get("reasons") or {}).get("first_night") or 0)
            for lab in v.get("first_night") or []:
                try:
                    eff = date.fromisoformat(str(lab).rsplit(" ", 1)[-1])
                except ValueError:
                    continue
                out.setdefault(
                    (str(sid), eff),
                    Correction(on=on, bars=n, labels=("raw",), source="first_night"),
                )
    return out


@dataclass(frozen=True)
class ArtifactReads:
    """Everything ``read_flags`` borrows from the run artifacts on disk, from ONE read of them (``artifact_reads``):
    the stopped-feed readings, the "history corrected" record, the fundamentals refresh failures and the companies
    whose SEC fundamentals newly went missing.
    """

    readings: dict[UUID, StopReading]
    corrections: dict[tuple[str, date], Correction]
    refresh_failures: dict[UUID, RefreshFailure]
    newly_missing: dict[UUID, NewlyMissing] = field(default_factory=dict)
    # the 404-now companies with no clean listing in the walk: id -> the first 404 of the run (stored rows decide)
    missing_unproven: dict[UUID, date | None] = field(default_factory=dict)


def artifact_reads() -> ArtifactReads:
    """The nightly's readings the flags borrow on TODAY's view (read from the run artifacts on disk, the same
    carry-forward the Admin price-feed panel renders), the "history corrected" record (the repair tool's
    provenance + the price leg's first-night application), the companies whose fundamentals refresh failed on
    the newest pass that walked them (``fundamentals_failures.last_failures``) and the ones whose companyfacts
    newly 404 after a clean listing (``fundamentals_failures.newly_missing``). Fail-open: no artifacts -> none.
    """
    # lazy: the run-artifact module is the nightly's writer; keep this reader's import graph unchanged
    from pipeline.cron_run_log import carried_inventory, list_run_logs

    logs = list_run_logs(limit=20)
    inv = carried_inventory(logs, evaluated_key="tape_evaluated")
    readings = stop_readings(inv.as_doc() if inv else None)
    corrections = {**first_night_corrections(logs), **repair_corrections()}
    found, unproven = missing_walk(logs)
    return ArtifactReads(readings, corrections, last_failures(logs), found, unproven)


def run_reads() -> tuple[dict[UUID, StopReading], dict[tuple[str, date], Correction]]:
    """``(readings, corrections)`` for ``read_flags`` (``artifact_reads`` without the refresh failures): ONE
    definition for every caller of ``read_flags`` that serves a view (the ``/data-flags`` routes read
    ``artifact_reads`` itself for the fundamentals refresh flag; the dashboards' ``price_flags`` read this).
    """
    reads = artifact_reads()
    return reads.readings, reads.corrections


# --- the pure composition --------------------------------------------------------------------------------


def _bar_dates(bars: Sequence[Mapping[str, Any]]) -> list[date]:
    """The view's priced bar dates, ascending (a bar without a positive close is no reading)."""
    return [_day(b["d"]) for b in bars if (c := _num(b.get("close"))) is not None and c > 0]


def _first_bar_on_or_after(dates: Sequence[date], d: date) -> date | None:
    return next((x for x in dates if x >= d), None)


def _sec_evidence(row: Mapping[str, Any]) -> list[Evidence]:
    out: list[Evidence] = []
    if row.get("sec_accession") or row.get("sec_filed"):
        form = row.get("sec_form") or "filing"
        filed = row.get("sec_filed")
        out.append(
            Evidence(
                label=f"SEC {form}" + (f" filed {_day(filed).isoformat()}" if filed else ""),
                url=row.get("sec_url"),
            )
        )
    if row.get("polygon_id"):
        ex = row.get("polygon_execution_date")
        out.append(
            Evidence(
                label="Massive.com split reference"
                + (f" (first session {_day(ex).isoformat()})" if ex else "")
            )
        )
    return out


def _sources(row: Mapping[str, Any]) -> str:
    sec = bool(row.get("sec_accession") or row.get("sec_filed"))
    poly = bool(row.get("polygon_id"))
    if sec and poly:
        return "the SEC filing and Massive.com disagree"
    if sec:
        return f"only an SEC {row.get('sec_form') or 'filing'} states it"
    if poly:
        return "only Massive.com lists it"
    return "one source only"


def hold_flag(
    hold: Hold, bar_dates: Sequence[date], asof: date, near_rows: Sequence[Mapping]
) -> DataFlag:
    """The S5 hold as a flag: in doubt across the step (price + volume), the call affected."""
    step = hold.step
    marks = [Mark(step.d, STEP)]
    evidence: list[Evidence] = []
    for r in near_rows:
        evidence += _sec_evidence(r)
    reason = hold.reason[:1].upper() + hold.reason[1:]
    return DataFlag(
        kind=SPLIT_HOLD,
        level=IN_DOUBT,
        reason=f"{reason}. The price triggers on this name are held on the call card while it stands.",
        clears=(
            "Clears when a second source confirms the split (the history is put on one scale the next "
            "night), or three sessions after the step; a step no source ever lists then goes to Admin → "
            "Splits."
        ),
        since=step.d,
        affects=(PRICE, VOLUME),
        columns=cells_for(marks, bar_dates, asof, (PRICE, VOLUME)),
        dates=tuple(d for d in bar_dates if d >= step.d),
        evidence=tuple(evidence),
        call_affected=True,
    )


def review_flags(
    split_rows: Sequence[Mapping[str, Any]],
    bar_dates: Sequence[date],
    asof: date,
    *,
    skip: Callable[[Mapping[str, Any]], bool] = lambda r: False,
) -> list[DataFlag]:
    """A needs-review split whose first session the view has reached: not applied, so the numbers across it are
    in doubt. One flag per such split; a split whose date no cell reads still yields its flag (columns empty).
    """
    out: list[DataFlag] = []
    for r in split_rows:
        if r.get("status") != STATUS_NEEDS_REVIEW or skip(r):
            continue
        s = listed_from_row(r)
        last = bar_dates[-1] if bar_dates else asof
        if s.effective_date > min(asof, last):
            continue  # its first session is still ahead: nothing it could put in doubt yet
        marks = [Mark(s.effective_date, STEP)]
        groups = (PRICE, VOLUME, INSIDER)
        first = _first_bar_on_or_after(bar_dates, s.effective_date)
        k = float(s.factor)
        small = abs(math.log(k)) < math.log(1 + VENDOR_NOISE)
        columns = () if small else cells_for(marks, bar_dates, asof, groups)
        reason = (
            f"Split needs review: a {s.label} listed for {s.effective_date.isoformat()} "
            f"({_sources(r)}). It is not applied until it is confirmed, so prices across that day "
            "may sit on two scales."
        )
        if small:
            reason += (
                f" Its factor (×{k:.4g}) is within the vendor's own noise, so no number on the row moves "
                "by more than that."
            )
        elif not columns:
            reason += " No column on this row reads across it (history only)."
        out.append(
            DataFlag(
                kind=SPLIT_REVIEW,
                level=IN_DOUBT,
                reason=reason,
                clears="Clears when the split is confirmed or rejected in Admin → Splits.",
                since=s.effective_date,
                affects=groups,
                columns=columns,
                dates=(first,) if first else (),
                evidence=tuple(_sec_evidence(r)),
            )
        )
    return out


def settled_flaps(
    flap_dates: Iterable[date],
    tape: Sequence[TapeBar],
    listed: Sequence[ListedSplit],
    *,
    asof: date,
    unsettled: Iterable[date] = (),
) -> set[date]:
    """The S2 follow-up (split plan section 12a): the flapping bars whose NEWEST version sits on the split
    list's scale — SETTLED, so the old flip history draws no mixed-scale flag. A bar is settled when (1) a
    split on the list in force on ``asof`` has its first session AFTER it (the flip is that split's, and the
    price leg keeps the bar on the list's scale every night since S2), (2) the tape's island / cliff shapes do
    not touch it (``unsettled``), and (3) its newest close sits within T4's ``K_MIN`` of an adjacent bar's
    newest close (no basis step at the bar itself). Pure."""
    live = [s for s in listed if is_applicable(s.status, s.effective_date, on=asof)]
    bad = set(unsettled)
    by_d = {b.d: i for i, b in enumerate(tape)}
    out: set[date] = set()
    for d in flap_dates:
        if d in bad or not any(s.effective_date > d for s in live):
            continue
        i = by_d.get(d)
        if i is None or tape[i].close is None or tape[i].close <= 0:
            continue
        c = tape[i].close
        near = [
            tape[j].close
            for j in (i - 1, i + 1)
            if 0 <= j < len(tape) and tape[j].close is not None and tape[j].close > 0
        ]
        if any(abs(math.log(c / n)) < math.log(K_MIN) for n in near):
            out.add(d)
    return out


def remaining_flaps(
    versions: Mapping[date, Sequence[BarVersion]],
    tape: Sequence[TapeBar],
    listed: Sequence[ListedSplit],
    *,
    asof: date,
    shaped: Iterable[date] = (),
) -> tuple[list[Finding], list[Finding]]:
    """``(flaps, left)``: T4's flap findings on the live view's re-versioned bars, and each one minus its
    S2-settled bars (``settled_flaps``) — only the ones with bars LEFT. Pure; ``member_flags`` draws ``left``,
    and ``read_flags`` runs T4's name-level settle check (``split_basis.settle_flap``) on a name only when
    something is left (the cost bound: no extra read for a name the S2 rule already settles)."""
    flaps = flap_findings(versions, flap_since=asof - timedelta(days=FLAP_RECENT_DAYS))
    bad = set(shaped)
    left: list[Finding] = []
    for f in flaps:
        settled = settled_flaps(f.dates, tape, listed, asof=asof, unsettled=bad)
        rest = tuple(d for d in f.dates if d not in settled)
        if rest:
            left.append(Finding(FLAP, rest, f.factor))
    return flaps, left


def mixed_scale_flag(
    findings: Sequence[Finding], bar_dates: Sequence[date], asof: date
) -> DataFlag | None:
    """T4's island / cliff / flap findings on one tape as ONE flag (the reason lists each shape)."""
    if not findings:
        return None
    marks: list[Mark] = []
    parts: list[str] = []
    dates: set[date] = set()
    for f in sorted(findings, key=lambda f: f.dates[0] if f.dates else date.min):
        if not f.dates:
            continue
        k = _fmt_k(f.factor)
        if f.kind == ISLAND:
            marks += [Mark(d, BAR) for d in f.dates]
            dates.update(f.dates)
            span = (
                f.dates[0].isoformat()
                if len(f.dates) == 1
                else f"{f.dates[0].isoformat()} to {f.dates[-1].isoformat()}"
            )
            parts.append(
                f"{len(f.dates)} bar(s) ({span}) sit on another scale than the bars around them (×{k})"
            )
        elif f.kind == CLIFF:
            marks.append(Mark(f.dates[0], STEP))
            dates.add(f.dates[0])
            parts.append(
                f"the prices change scale by about ×{k} at {f.dates[0].isoformat()} (the price stepped up, "
                "the volume down, with no split on the list there)"
            )
        elif f.kind == FLAP:
            marks += [Mark(d, BAR) for d in f.dates]
            dates.update(f.dates)
            parts.append(
                f"{len(f.dates)} bar(s) keep switching scale between nightly pulls (×{k}; the newest "
                f"{f.dates[-1].isoformat()})"
            )
    if not marks:
        return None
    groups = (PRICE, VOLUME, INSIDER)
    columns = cells_for(marks, bar_dates, asof, groups)
    reason = "Mixed-scale price history: " + "; ".join(parts) + "."
    if not columns:
        reason += " No column on this row reads those bars (history only)."
    return DataFlag(
        kind=MIXED_SCALE,
        level=IN_DOUBT,
        reason=reason,
        clears=(
            "Clears when the split behind it is on the list and the stored history is repaired "
            "(Admin → Splits, then the split repair), or, for bars that keep switching, once the vendor "
            f"settles for {FLAP_RECENT_DAYS} days."
        ),
        since=min(m.d for m in marks),
        affects=groups,
        columns=columns,
        dates=tuple(sorted(dates)),
    )


def stopped_flag(
    edge: date | None,
    *,
    asof: date,
    stale_days: int,
    reading: StopReading | None,
    ticker: str | None,
) -> DataFlag | None:
    """A stopped price tape (``tape_health.is_tape_stale``): the "today" numbers are not today's, so they are
    known wrong. ``reading`` (the nightly classifier's, only on today's view) names WHY: renamed, closed, or
    an unpriceable name the operator acknowledged (quiet: no flag)."""
    if not is_tape_stale(edge, asof=asof, stale_days=stale_days):
        return None
    if reading is not None and reading.edge != edge:
        reading = None  # the nightly read a different stop: say only what the tape shows
    if edge is None:
        if reading is not None and reading.acknowledged:
            return None  # the operator's "keep it, unpriced" — quiet, still listed on Admin
        reason = "No price on file: the vendor serves no series for this name."
        clears = "Clears when a price symbol the vendor serves is set (Admin → Price feed repairs)."
    elif reading is not None and reading.renamed:
        listed = ", ".join(reading.edgar_tickers or ()) or "another symbol"
        reason = (
            f"Price feed stopped {edge.isoformat()}: renamed (EDGAR now lists {listed}); the vendor's "
            f"series under {ticker or 'this symbol'} ended."
        )
        clears = (
            "Clears when the price symbol points at the new listing (Admin → Price feed repairs)."
        )
    elif reading is not None and reading.closed_at is not None and reading.closed_at <= asof:
        reason = (
            f"Stopped trading {edge.isoformat()}: a delisting form was filed "
            f"{reading.closed_at.isoformat()}. The last prices are final, not today's."
        )
        clears = "Does not clear: the company stopped trading."
    else:
        reason = (
            f"Price feed stopped: no price since {edge.isoformat()} ({(asof - edge).days} days), so these "
            "are not today's numbers."
        )
        clears = (
            "Clears when the vendor serves new bars, or the price symbol is fixed (Admin → Price feed "
            "repairs)."
        )
    groups = (PRICE, VOLUME, MARKET_CAP)
    return DataFlag(
        kind=FEED_STOPPED,
        level=KNOWN_WRONG,
        reason=reason,
        clears=clears,
        since=edge,
        affects=groups,
        columns=all_cells(groups),
    )


def market_cap_flag(
    shares: Mapping[str, Any] | None,
    last_bar: date | None,
    split_rows: Sequence[Mapping[str, Any]],
    *,
    asof: date,
    steps: Sequence[tuple[date, float, str]] = (),
) -> DataFlag | None:
    """The market cap's share count against the price it is multiplied by (``workbench.scoring._market_cap``):

    - the ADS ratio could not be read → the cap is WITHHELD (known wrong — it already reads "—"; the flag says
      why on the Cockpit);
    - the filing came after a split dated after the count and the count's share basis is not settled, or the count
      is past a split the price tape has not reached (``domain.ads.count_scale``) → WITHHELD the same way, the clear
      text saying which (the steward's basis, or the tape);
    - the count is dated before a split the list has NOT applied (``needs_review``), or before an unlisted
      split-shaped step (``steps``: the hold's step, a T4 cliff), with the newest close after it → in doubt:
      the cap may be off by that factor. A split IN FORCE is applied by the cap itself (S2) and flags nothing.
    """
    if not shares:
        return None
    sh_date = _day(shares["valid_from"])
    groups = (MARKET_CAP,)
    # the ADS ratio by THE one rule (W4, ``domain.ads.ads_divisor``): whatever withholds the cap flags it here
    read = (
        ads.ads_divisor(shares, [listed_from_row(r) for r in split_rows], last_bar)
        if last_bar is not None
        else None
    )
    if read is not None and read.withheld:
        return DataFlag(
            kind=MKTCAP_SHARES,
            level=KNOWN_WRONG,
            reason=(
                "Market cap withheld: this name trades as an ADR, and the ordinary shares per ADS could not "
                "be read from its filing, so the cap is not guessed at 1:1."
                if read.kind == "unread"
                else f"Market cap withheld: {read.reason}."
            ),
            clears=(
                "Clears when a share count with a known ratio is ratified (Workbench)."
                if read.kind == "unread"
                else "Clears when the split list carries the change (Splits) or the steward sets the count."
            ),
            since=sh_date,
            affects=groups,
            columns=all_cells(groups),
        )
    # the count's share basis by THE one rule (0229, ``domain.ads.count_scale``): whatever withholds the cap flags it
    scale = (
        ads.count_scale(shares, [listed_from_row(r) for r in split_rows], last_bar)
        if last_bar is not None
        else None
    )
    if scale is not None and scale.withheld:
        return DataFlag(
            kind=MKTCAP_SHARES,
            level=KNOWN_WRONG,
            reason=f"Market cap withheld: {scale.reason}.",
            clears=(
                # the count is past a split the price tape has not reached: the tape settles it, not the steward
                "Clears when the price tape reaches the split's first session (a split still in review on "
                "Splits can hold the tape back)."
                if ads.waits_for_tape(scale)
                # the window and no-basis withholds: the steward's basis settles them; a basis past the last close
                # then waits for the tape like any count past a split
                else "Clears when the steward sets the count's share basis (Admin, shared facts), which settles "
                "it, or a newer share count is filed; a basis dated after the last close then waits for the price "
                "tape to reach it."
            ),
            since=sh_date,
            affects=groups,
            columns=all_cells(groups),
        )
    if last_bar is None:
        return None
    on_basis = scale.basis if scale is not None and scale.basis is not None else sh_date
    hits: list[tuple[date, str]] = []
    for r in split_rows:
        if r.get("status") != STATUS_NEEDS_REVIEW:
            continue
        s = listed_from_row(r)
        if abs(math.log(float(s.factor))) < math.log(1 + VENDOR_NOISE):
            continue  # a factor within the vendor's own noise cannot put the cap in doubt
        if on_basis < s.effective_date <= last_bar:
            hits.append(
                (
                    s.effective_date,
                    f"the {s.label} on {s.effective_date.isoformat()} (needs review)",
                )
            )
    for d, k, what in steps:
        if on_basis < d <= last_bar:
            hits.append((d, f"{what} at {d.isoformat()} (about ×{_fmt_k(k)})"))
    if not hits:
        return None
    hits.sort()
    return DataFlag(
        kind=MKTCAP_SHARES,
        level=IN_DOUBT,
        reason=(
            f"Market cap in doubt: the share count is from {sh_date.isoformat()}, before "
            + "; ".join(h[1] for h in hits)
            + ", which the split list has not applied, so the cap may be off by that factor."
        ),
        clears="Clears when the split is confirmed (the count is then scaled) or a newer share count is filed.",
        since=hits[0][0],
        affects=groups,
        columns=all_cells(groups),
    )


def fundamentals_flag(lag: FundamentalsLag | None) -> DataFlag | None:
    """SEC's data is behind a filed report (``pipeline.fundamentals_lag.judge``): in doubt, reaching no Cockpit
    cell (no column reads fundamentals) — the NamePanel and Admin's quiet list say it. It clears on its own:
    the reading is the cached copy the nightly re-pulls once SEC's data carries the report."""
    if lag is None:
        return None
    filed = f"the {lag.form} filed {md(lag.filed)}"
    if lag.last_period is not None:
        reason = f"Fundamentals end at {md(lag.last_period)}; {filed} isn't in SEC's data yet."
    else:
        reason = (
            "SEC's data carries none of this company's recent 10-Q / 10-K reports; "
            f"{filed} isn't in it yet."
        )
    return DataFlag(
        kind=FUNDAMENTALS_LAG,
        level=IN_DOUBT,
        reason=reason,
        clears=(
            f"Clears on its own when SEC's data carries the {lag.form} for the period ending "
            f"{md(lag.period)} (read from the cached copy the nightly refreshes; no request)."
        ),
        since=lag.filed,
        evidence=(
            Evidence(label=f"SEC {lag.form} filed {md(lag.filed)}", url=lag.filing_url),
            Evidence(label="SEC's data (companyfacts)", url=lag.companyfacts_url),
        ),
    )


def refresh_failed_flag(failure: RefreshFailure | None) -> DataFlag | None:
    """The nightly fundamentals refresh failed for the company on the newest live pass that walked it
    (``fundamentals_failures.last_failures``): in doubt, reaching no Cockpit cell (no column reads fundamentals),
    so the NamePanel and Admin's quiet list say it. It carries the error the pass recorded and that pass's as-of,
    and clears when a later pass refreshes the company cleanly."""
    if failure is None:
        return None
    when = f" on the {md(failure.asof)} pass" if failure.asof is not None else ""
    error = f": {failure.error}" if failure.error else ""
    return DataFlag(
        kind=FUNDAMENTALS_REFRESH_FAILED,
        level=IN_DOUBT,
        reason=(
            f"The nightly fundamentals refresh failed{when}{error}. The stored fundamentals stay as last "
            "refreshed."
        ),
        clears=(
            "Clears when a later nightly pass refreshes this company's fundamentals without an error, "
            "or finds it has no companyfacts (a 404)."
        ),
        since=failure.asof,
    )


def newly_missing_flag(missing: NewlyMissing | None) -> DataFlag | None:
    """SEC's companyfacts for the company returned not found (a 404) on the newest live pass that walked it, after
    it last read clean inside the walk (``fundamentals_failures.newly_missing``): in doubt, reaching no Cockpit
    cell. The stored fundamentals may be stale since the clean as-of. Clears when a later pass reads the company
    clean, or fails (the refresh-failed flag then says it)."""
    if missing is None:
        return None
    if missing.beyond_walk:
        since = (
            f" on every recent pass, since at least the {md(missing.since)} pass"
            if missing.since is not None
            else " on every recent pass"
        )
        clean = "; it last read clean before the recent passes Admin reads, and fundamentals are stored for it"
    else:
        since = f" since the {md(missing.since)} pass" if missing.since is not None else ""
        clean = (
            f"; it last read clean on the {md(missing.last_clean)} pass"
            if missing.last_clean is not None
            else ""
        )
    stale = (
        f" The stored fundamentals may be stale since {md(missing.last_clean)}."
        if missing.last_clean is not None
        else " The stored fundamentals may be stale."
    )
    return DataFlag(
        kind=FUNDAMENTALS_NEWLY_MISSING,
        level=IN_DOUBT,
        reason=(
            f"SEC's companyfacts for this company returned not found (404){since}{clean}.{stale}"
        ),
        clears=(
            "Clears when a later nightly pass reads this company's companyfacts again. If the refresh fails "
            "instead, the fundamentals refresh failed flag takes over."
        ),
        since=missing.since,
    )


def held_rows_flag(
    owed: Sequence[Mapping[str, Any]], *, asof: date, issuer_cik: str | None = None
) -> DataFlag | None:
    """The company's held insider rows OWED a steward decision (``owed`` = the hold rows): in doubt, reaching
    each insider cell whose window ``(asof - N, asof]`` holds a held filing's market date — the latest its trade
    can be, so the trade can sit in that window only then. ``None`` when nothing is owed."""
    if not owed:
        return None
    accessions = sorted({str(h["accession"]) for h in owed})
    latest = [d for d in (filing_market_date(h) for h in owed) if d is not None]
    columns = tuple(
        cell
        for cell, days in INSIDER_DAYS.items()
        if any(asof - timedelta(days=days) < d <= asof for d in latest)
    )
    base = get_settings().sec_archives_base
    return DataFlag(
        kind=INSIDER_HOLD_OWED,
        level=IN_DOUBT,
        reason=owed_flag_reason(len(owed), accessions),
        clears=OWED_FLAG_CLEARS,
        since=min(latest) if latest else None,
        affects=(INSIDER,),
        columns=columns,
        evidence=tuple(
            Evidence(
                label=f"SEC Form 4 {a}",
                url=(
                    f"{base}/{int(issuer_cik)}/{a.replace('-', '')}/"
                    if issuer_cik and issuer_cik.strip().isdigit()
                    else None
                ),
            )
            for a in accessions
        ),
    )


def insider_history_data_flag(flag: InsiderHistoryFlag | None, *, asof: date) -> DataFlag | None:
    """The steward's insider history flag (``domain/insider_history_flag.py``): in doubt, reaching each insider cell
    whose window ``(asof - N, asof]`` holds a day before the cutoff (its oldest day, ``asof - N + 1``, is before
    it), else none: past the longest window the flag lists in the panel and marks no row (WB#3). ``until`` = the
    cutoff. ``None`` when no flag stands."""
    if flag is None:
        return None
    columns = tuple(
        cell
        for cell, days in INSIDER_DAYS.items()
        if asof - timedelta(days=days) + timedelta(days=1) < flag.cutoff
    )
    return DataFlag(
        kind=INSIDER_HISTORY_MIXED,
        level=IN_DOUBT,
        reason=insider_history.reason(flag),
        clears=insider_history.clears(flag),
        until=flag.cutoff,
        affects=(INSIDER,),
        columns=columns,
    )


def _cik_url(cik: str | int) -> str:
    return f"https://data.sec.gov/api/xbrl/companyfacts/CIK{int(cik):010d}.json"


def share_basis_flag(
    held: Sequence[ShareBasis], *, current_cik: str | int | None = None
) -> DataFlag | None:
    """S31 PR 2 — a successor issuer's predecessors whose share counts the share history holds out
    (``ingest.edgar.lineage_facts.share_basis``: ``differs`` or ``unproven``). In doubt, reaching no Cockpit cell
    (no column reads the fundamentals share series): the NamePanel and Admin's quiet list say it. ``None`` when
    every predecessor's basis is shown 1:1 (or there is none)."""
    if not held:
        return None
    parts: list[str] = []
    evidence: list[Evidence] = []
    for b in held:
        cik = int(b.predecessor_cik)
        if b.status == DIFFERS and b.pair is not None:
            parts.append(
                f"the predecessor (CIK {cik}) reported {b.pair.predecessor_value:,.0f} shares on "
                f"{b.pair.end}; this company's filing {b.pair.current_accession} reports "
                f"{b.pair.current_value:,.0f} for the same date"
            )
        else:
            parts.append(
                f"no filing of this company restates a share count of the predecessor (CIK {cik}) yet"
            )
        evidence.append(Evidence(label=f"Predecessor's SEC data (CIK {cik})", url=_cik_url(cik)))
    if current_cik:
        evidence.append(Evidence(label="This company's SEC data", url=_cik_url(current_cik)))
    return DataFlag(
        kind=PREDECESSOR_SHARE_BASIS,
        level=IN_DOUBT,
        reason=(
            "Share history starts at the succession: the predecessor's share counts are left out because "
            "SEC's data does not show one new share for one old (" + "; ".join(parts) + ")."
        ),
        clears=(
            "Clears when one of this company's filings restates a predecessor share count at the same number "
            "(read from the cached copy the nightly refreshes; no request). The predecessor's counts then join."
        ),
        evidence=tuple(evidence),
    )


def split_labels(
    security_id: UUID,
    split_rows: Sequence[Mapping[str, Any]],
    *,
    asof: date,
    corrections: Mapping[tuple[str, date], Correction] | None = None,
    bar_dates: Sequence[date] = (),
) -> list[SplitLabel]:
    """The company's split rows for the NamePanel and the chart, oldest first: every LIVE row (confirmed,
    announced, needs review) — a rejected / revoked row is not a split and is left to Admin's set-aside list.
    ``corrected_on`` only when Alpha Deck re-scaled the vendor's bars before it, and only once the view has
    reached that day (no lookahead). ``bars_ago`` places the first bar at the new price on ``bar_dates``.
    """
    corr = corrections or {}
    out: list[SplitLabel] = []
    for r in sorted(split_rows, key=lambda r: _day(r["effective_date"])):
        if r.get("status") not in (*LIVE_STATUSES, STATUS_NEEDS_REVIEW):
            continue
        s = listed_from_row(r)
        first = next((i for i, d in enumerate(bar_dates) if d >= s.effective_date), None)
        c = corr.get((str(security_id), s.key_date)) or corr.get(
            (str(security_id), s.effective_date)
        )
        if c is not None and c.on > asof:
            c = None
        note = None
        if c is not None:
            if "raw" in c.labels:
                note = (
                    f"the vendor had not adjusted {c.bars} bar(s) before it; Alpha Deck re-scaled them "
                    "from the listed ratio"
                )
            else:
                note = f"Alpha Deck re-scaled {c.bars} bar(s) before it onto the listed ratio"
        via = r.get("confirmed_via")
        filed = r.get("sec_filed")
        out.append(
            SplitLabel(
                key_date=s.key_date,
                effective_date=s.effective_date,
                label=s.label,
                factor=float(s.factor),
                direction=direction(s.ratio_from, s.ratio_to),
                status=s.status,
                confirmed_via=via,
                confirmed_by=(
                    confirmed_by(via) if s.status in (STATUS_CONFIRMED, STATUS_ANNOUNCED) else None
                ),
                value_source=r.get("value_source"),
                sec_form=r.get("sec_form"),
                sec_filed=_day(filed) if filed else None,
                sec_url=r.get("sec_url"),
                polygon=bool(r.get("polygon_id")),
                note=r.get("note"),
                took_effect=s.effective_date <= asof
                and s.status in (STATUS_CONFIRMED, STATUS_ANNOUNCED),
                corrected_on=c.on if c else None,
                corrected_note=note,
                version_id=s.version_id,
                bars_ago=None if first is None else len(bar_dates) - 1 - first,
            )
        )
    return out


def confirmed_by(via: str | None) -> str | None:
    """How a split was confirmed, in the operator's words (None when it is not)."""
    return _CONFIRMED_BY.get(via or "")


def member_flags(
    security_id: UUID,
    ticker: str | None,
    *,
    bars: Sequence[Mapping[str, Any]],
    split_rows: Sequence[Mapping[str, Any]],
    asof: date,
    stale_days: int,
    versions: Mapping[date, Sequence[BarVersion]] | None = None,
    shares: Mapping[str, Any] | None = None,
    reading: StopReading | None = None,
    corrections: Mapping[tuple[str, date], Correction] | None = None,
    flaps_settled: bool = False,
    fundamentals_lag: FundamentalsLag | None = None,
    owed_holds: Sequence[Mapping[str, Any]] = (),
    issuer_cik: str | None = None,
    insider_history_flag: InsiderHistoryFlag | None = None,
    held_bases: Sequence[ShareBasis] = (),
    current_cik: str | None = None,
    refresh_failure: RefreshFailure | None = None,
    newly_missing: NewlyMissing | None = None,
) -> MemberFlags:
    """Every flag and quiet marker on ONE security as of ``asof`` — pure over the view's reads.

    ``bars`` = the view's whole price tape through ``asof`` (ascending); ``split_rows`` = the split list as
    the view knows it; ``versions`` = the bar version history for the flap test (the LIVE view only; ``None``
    on a history view); ``shares`` = the newest share-count fact; ``reading`` = the nightly classifier's read
    of a stopped tape (today's view only); ``flaps_settled`` = T4's name-level settle check found no reader
    sees this name's flapping history on two bases (``split_basis.settle_flap``, run by ``read_flags``) — the
    same rule that moves it to Admin's quiet settled line, so a flap Admin calls settled draws no ⚑ here.
    ``fundamentals_lag`` = SEC's data behind a filed report (``pipeline.fundamentals_lag``, today's view only).
    ``owed_holds`` = the held insider rows the view's insider read leaves out, owed a steward decision
    (``owed_holds`` below); ``issuer_cik`` names their filings' EDGAR folder. ``insider_history_flag`` = the
    steward's standing insider history flag on this security (``None`` = none). ``held_bases`` = the predecessors
    whose share counts the share history holds out (``pipeline.predecessor_basis``, today's view only), and
    ``current_cik`` the company's CIK its evidence links. ``refresh_failure`` = the newest live pass that walked
    the company failed its fundamentals refresh (``fundamentals_failures.last_failures``, today's view only);
    ``newly_missing`` = its companyfacts newly 404 after a clean listing (``fundamentals_failures.newly_missing``,
    today's view only).
    """
    bar_dates = _bar_dates(bars)
    flags: list[DataFlag] = []

    # 1. the S5 split-night hold — its own rule over its own bars window (what ``signals.split_hold.
    #    find_holds`` reads for the call: the view's last HOLD_LOOKBACK_DAYS of bars + its split list), so the
    #    flag and the card's held line can never disagree
    hold: Hold | None = None
    if bar_dates:
        cutoff = asof - timedelta(days=HOLD_LOOKBACK_DAYS)
        recent = [b for b in bars if _day(b["d"]) >= cutoff]
        hold = hold_for(recent, split_rows, asof=asof)
        if hold is not None:
            near_rows = list(nearby(hold.step, split_rows))
            flags.append(hold_flag(hold, bar_dates, asof, near_rows))

    # 2. needs-review splits the view has reached (the one a hold already names is not flagged twice)
    def named_by_hold(r: Mapping[str, Any]) -> bool:
        if hold is None:
            return False
        return abs(session_distance(_day(r["effective_date"]), hold.step.d)) <= NEAR_SESSIONS

    flags += review_flags(split_rows, bar_dates, asof, skip=named_by_hold)

    # 3. mixed-scale history: T4 over the whole tape; flaps (live only) minus the settled bars — none at all
    #    when T4's name-level settle check found no reader sees them on two bases
    tape = [TapeBar(_day(b["d"]), _num(b.get("close")), _num(b.get("volume"))) for b in bars]
    findings = tape_findings(tape)
    if versions and not flaps_settled:
        listed = [listed_from_row(r) for r in split_rows]
        shaped = {d for f in findings for d in f.dates}
        findings += remaining_flaps(versions, tape, listed, asof=asof, shaped=shaped)[1]
    mixed = mixed_scale_flag(findings, bar_dates, asof)
    if mixed is not None:
        flags.append(mixed)

    # 4. a stopped feed
    stopped = stopped_flag(
        bar_dates[-1] if bar_dates else None,
        asof=asof,
        stale_days=stale_days,
        reading=reading,
        ticker=ticker,
    )
    if stopped is not None:
        flags.append(stopped)

    # 5. the market cap's share count (not on a stopped feed: that flag already covers the cap)
    if stopped is None:
        steps: list[tuple[date, float, str]] = []
        if hold is not None:
            steps.append(
                (hold.step.d, max(hold.step.step, 1 / hold.step.step), "a split-shaped step")
            )
        steps += [
            (f.dates[0], f.factor, "an unlisted split-shaped step")
            for f in findings
            if f.kind == CLIFF
        ]
        cap = market_cap_flag(
            shares, bar_dates[-1] if bar_dates else None, split_rows, asof=asof, steps=steps
        )
        if cap is not None:
            flags.append(cap)

    # 6. SEC's data behind a filed report (no Cockpit cell reads fundamentals: panel + Admin only)
    lagging = fundamentals_flag(fundamentals_lag)
    if lagging is not None:
        flags.append(lagging)

    # 7. held insider rows owed a steward decision (the insider counts leave them out)
    held = held_rows_flag(owed_holds, asof=asof, issuer_cik=issuer_cik)
    if held is not None:
        flags.append(held)

    # 8. the steward's insider history flag (rows before its cutoff may hold other securities' trades)
    mixed_history = insider_history_data_flag(insider_history_flag, asof=asof)
    if mixed_history is not None:
        flags.append(mixed_history)

    # 9. a successor issuer's predecessor share counts held out of the share history (panel + Admin only)
    basis = share_basis_flag(held_bases, current_cik=current_cik)
    if basis is not None:
        flags.append(basis)

    # 10. the nightly fundamentals refresh failed on the newest pass that walked it (panel + Admin only)
    refresh = refresh_failed_flag(refresh_failure)
    if refresh is not None:
        flags.append(refresh)

    # 11. SEC's companyfacts newly missing after a clean listing (panel + Admin only)
    missing = newly_missing_flag(newly_missing)
    if missing is not None:
        flags.append(missing)

    # the quiet marker: information, not a defect (never a row mark)
    note = short_history_note(bar_dates, asof)

    return MemberFlags(
        security_id=security_id,
        ticker=ticker,
        flags=tuple(sort_flags(flags)),
        splits=tuple(
            split_labels(
                security_id, split_rows, asof=asof, corrections=corrections, bar_dates=bar_dates
            )
        ),
        notes=(note,) if note is not None else (),
    )


# --- the read --------------------------------------------------------------------------------------------

_VERSIONS_SQL = """
    WITH multi AS (
        SELECT p.security_id, p.d
          FROM fact_price_eod p
         WHERE p.tenant_id = %(tenant_id)s AND p.security_id = ANY(%(ids)s) AND p.d <= %(asof)s
         GROUP BY p.security_id, p.d
        HAVING count(*) > 1 AND max(p.recorded_at) >= %(flap_since)s
    )
    SELECT p.security_id, p.d, p.recorded_at, p.close
      FROM fact_price_eod p
      JOIN multi m ON m.security_id = p.security_id AND m.d = p.d
     WHERE p.tenant_id = %(tenant_id)s
     ORDER BY p.security_id, p.d, p.recorded_at, p.id
"""


# A caller-set hook ``read_flags`` hands its point-in-time view and ids to when it finishes (a ContextVar, so
# ``read_flags``'s own signature is unchanged): ``dashboards.baskets`` shares the view's price + split rows.
_ON_PIT: ContextVar[Callable[[Any, list[UUID]], None] | None] = ContextVar(
    "data_flags_on_pit", default=None
)


def read_flags(
    conn: Any,
    *,
    tenant_id: UUID,
    security_ids: Sequence[UUID],
    tickers: Mapping[UUID, str | None],
    asof: date,
    known_at: datetime | None,
    clock: str,
    stale_days: int,
    readings: Mapping[UUID, StopReading] | None = None,
    corrections: Mapping[tuple[str, date], Correction] | None = None,
    edgar_cache_dir: Path | None = None,
    price_only: bool = False,
    refresh_failures: Mapping[UUID, RefreshFailure] | None = None,
    newly_missing: Mapping[UUID, NewlyMissing] | None = None,
    missing_unproven: Mapping[UUID, date | None] | None = None,
) -> dict[UUID, MemberFlags]:
    """Every requested security's ``MemberFlags`` as of ``asof`` on the view's clock (``serve_view``): ONE
    point-in-time view over the whole scope (each fact table read in one batched query), plus — on the live
    view only — one query for the recently re-versioned bars the flap test reads and one for the identities
    the fundamentals reading needs (``fundamentals_lags``, over the EDGAR cache on disk). SELECTs only.

    ``price_only`` is for a caller that keeps only the flags reaching a price cell (``dashboards.baskets``): it
    skips the five reads that feed flags reaching none (the fundamentals lag, the owed insider holds, the steward's
    insider history flag, the share count behind the market-cap flag, the predecessor share basis), so those flags are absent from the answer. Every price-reaching input
    (bars, splits, versions, settle check, corrections, stopped-feed reading) is read exactly as before.

    ``refresh_failures`` = the fundamentals refresh failures off the run artifacts (``artifact_reads``); read on
    the live view only and never under ``price_only`` (the flag reaches no price cell). ``None`` = none.
    ``newly_missing`` = the companies whose companyfacts newly 404 (``artifact_reads``), gated the same way;
    ``missing_unproven`` = the 404-now companies with no clean listing in the walk, flagged too when they have stored
    fundamentals rows (one SELECT over those among ``security_ids``).
    """
    from signals.base import (
        PointInTimeData,
    )  # the concrete PIT (the read path's, never the call's view)

    ids = list(dict.fromkeys(security_ids))
    pit = PointInTimeData(
        conn,
        asof=asof,
        known_at=known_at,
        data_tenant=tenant_id,
        workspace=tenant_id,  # a DATA-only view (flags read prices, splits, filings): no workspace rows
        basket=ids,
        bounds=None,
        clock=clock,  # type: ignore[arg-type]
    )
    live = clock == "record"
    versions: dict[UUID, dict[date, list[BarVersion]]] = defaultdict(lambda: defaultdict(list))
    if live and ids:
        with conn.cursor() as cur:
            cur.execute(
                _VERSIONS_SQL,
                {
                    "tenant_id": tenant_id,
                    "ids": ids,
                    "asof": asof,
                    "flap_since": asof - timedelta(days=FLAP_RECENT_DAYS),
                },
            )
            for r in cur.fetchall():
                versions[r["security_id"]][r["d"]].append(
                    BarVersion(r["recorded_at"], _num(r["close"]))
                )
    settled_names = _settled_flap_names(conn, pit, versions, tenant_id=tenant_id, asof=asof)
    # price_only: the four reads below feed only flags that reach no price cell (the fundamentals lag, the
    # steward's insider history flag, the owed insider holds and the market cap's share count), so a
    # price-only caller skips them
    lags = (
        fundamentals_lags(conn, tenant_id=tenant_id, ids=ids, asof=asof, cache_dir=edgar_cache_dir)
        if live and not price_only
        else {}
    )
    bases = (
        predecessor_bases(conn, ids, cache_dir=edgar_cache_dir) if live and not price_only else {}
    )
    owed: dict[UUID, list[Mapping[str, Any]]] = {}
    ciks: dict[UUID, str | None] = {}
    mixed: dict[UUID, InsiderHistoryFlag] = {}
    if not price_only:
        mixed = insider_history_data_flag_repo.standing_for(conn, ids)
        owed, ciks = owed_holds(
            conn,
            ids,
            known_at=known_at or datetime.now(timezone.utc),
            tenant_id=tenant_id,
            clock=clock,
        )
    # a share count the steward withheld (``platform_values.stale``, one read, on the live view only: invariant 1)
    # is read as none, so the market cap's flag says nothing about a cap no screen shows
    held = withhold_rows(conn, ids, live=live and not price_only)
    # the fundamentals refresh failures: today's record, so the live view only (a history view never borrows it)
    failures = (refresh_failures or {}) if live and not price_only else {}
    missing: dict[UUID, NewlyMissing] = {}
    if live and not price_only:
        missing = fundamentals_missing(
            conn,
            ids,
            newly_missing=newly_missing or {},
            missing_unproven=missing_unproven or {},
            tenant_id=tenant_id,
        )
    out: dict[UUID, MemberFlags] = {}
    for sid in ids:
        shares = None
        if not price_only:
            shares = pick_current(
                pit.shares_outstanding_facts(sid)
            )  # THE one pick (platform_values)
            if withholds(held.get(sid), shares):
                shares = None
        reading = (readings or {}).get(sid) if live else None
        out[sid] = member_flags(
            sid,
            tickers.get(sid),
            bars=pit.price_history(sid),
            split_rows=pit.split_events(sid),
            asof=asof,
            stale_days=stale_days,
            versions=versions.get(sid) if live else None,
            shares=shares,
            reading=reading,
            corrections=corrections,
            flaps_settled=sid in settled_names,
            fundamentals_lag=lags.get(sid),
            owed_holds=owed.get(sid, ()),
            issuer_cik=ciks.get(sid),
            insider_history_flag=mixed.get(sid),
            held_bases=bases[sid][0] if sid in bases else (),
            current_cik=bases[sid][1] if sid in bases else None,
            refresh_failure=failures.get(sid),
            newly_missing=missing.get(sid),
        )
    on_pit = _ON_PIT.get()
    if on_pit is not None:
        on_pit(pit, ids)
    return out


def stored_fundamentals(conn: Any, ids: Sequence[UUID], *, tenant_id: UUID) -> set[UUID]:
    """The ids with stored ``fact_fundamentals`` rows (``fundamentals_repo.with_stored_rows``, one SELECT in a
    SAVEPOINT). Raises on a read error: each caller picks its own fail-open."""
    if not ids:
        return set()
    with conn.transaction():
        return fundamentals_repo.with_stored_rows(conn, ids, tenant_id=tenant_id)


def permanent_decisions(conn: Any, ids: Sequence[UUID]) -> dict[UUID, str]:
    """``{security_id: reason}`` for the companies whose STANDING Stale companies decision
    (``stale_company_repo.standing``, the card's own read: the newest row no ``reopen`` names) carries a PERMANENT
    reason (``platform_values.stale.is_permanent``: deregistered, delisted, wound down, succeeded). One query in a
    SAVEPOINT, DATA scope (``stale_company_decision``). Raises on a read error: each caller picks its own fail-open.
    """
    if not ids:
        return {}
    with conn.transaction():
        rows = stale_company_repo.standing(conn, ids)
    return {sid: str(r["reason"]) for sid, r in rows.items() if is_permanent(r.get("reason"))}


def fundamentals_missing(
    conn: Any,
    ids: Sequence[UUID],
    *,
    newly_missing: Mapping[UUID, NewlyMissing],
    missing_unproven: Mapping[UUID, date | None],
    tenant_id: UUID,
) -> dict[UUID, NewlyMissing]:
    """The ``fundamentals_newly_missing`` flag's companies among ``ids`` for ``read_flags``: the walk's own, plus the
    unproven ones with stored fundamentals rows, minus the ones the steward decided gone for good
    (``permanent_decisions``: those sit on Admin's quiet no-SEC-fundamentals line instead). Fail-open both ways the
    loud side allows: a failed stored-rows read leaves the unproven companies out for this request (a flag cannot be
    proven without it); a failed decisions read keeps every flag (loud beats hidden). Each failure is logged once.
    """
    wanted = set(ids)
    missing = {s: m for s, m in newly_missing.items() if s in wanted}
    unproven = {s: d for s, d in missing_unproven.items() if s in wanted}
    try:
        stored = stored_fundamentals(conn, list(unproven), tenant_id=tenant_id)
    except Exception:  # noqa: BLE001 — a flag read, never the route
        _log.exception(
            "data flags: stored fundamentals read failed (fail-open: unproven not flagged)"
        )
        stored = set()
    for s in stored:
        missing.setdefault(s, NewlyMissing(since=unproven[s], last_clean=None, beyond_walk=True))
    try:
        decided = permanent_decisions(conn, list(missing))
    except Exception:  # noqa: BLE001 — a flag read, never the route
        _log.exception("data flags: steward decisions read failed (fail-open: flags kept)")
        decided = {}
    return {s: m for s, m in missing.items() if s not in decided}


def owed_holds(
    conn: Any,
    ids: Sequence[UUID],
    *,
    known_at: datetime,
    tenant_id: UUID,
    clock: str,
) -> tuple[dict[UUID, list[Mapping[str, Any]]], dict[UUID, str | None]]:
    """``(security_id -> its held rows OWED a steward decision, security_id -> its CIK)`` as the view's insider
    read sees them: the read's own inputs (``db.insider_resolution.load_inputs`` — the holds, the steward's
    decisions and the 4/A tables, gated on the view's clock at ``known_at``) through the read's own ladder
    (``domain.insider_holds.hold_states``). SELECTs only; a company with nothing owed is absent."""
    from db.insider_resolution import load_inputs  # lazy: the read's loader

    if not ids:
        return {}, {}
    inputs = load_inputs(conn, ids, known_at=known_at, tenant_id=tenant_id, clock=clock)  # type: ignore[arg-type]
    owed: dict[UUID, list[Mapping[str, Any]]] = {}
    for sid in ids:
        key = str(sid)
        holds = inputs.holds.get(key, ())
        if not holds:
            continue
        states = hold_states(
            holds,
            hold_decisions=inputs.hold_decisions.get(key, ()),
            links=inputs.links.get(key, ()),
            decisions=inputs.decisions.get(key, ()),
            amendments=inputs.amendments.get(key, ()),
            on_time_days=inputs.on_time_days,
        )
        mine = [
            h
            for h in holds
            if states[(str(h["accession"]), int(h["txn_seq"]), str(h.get("form") or "4"))].bucket
            == BUCKET_OWED
        ]
        if mine:
            owed[sid] = mine
    ciks: dict[UUID, str | None] = {}
    if owed:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, cik FROM security_master WHERE tenant_id = %s AND id = ANY(%s)",
                (tenant_id, list(owed)),
            )
            ciks = {r["id"]: r["cik"] for r in cur.fetchall()}
    return owed, ciks


# A company still loading its history (X1, ``security_onboarding``) is not judged: MEASURED 2026-10-24, 65 of the
# 73 basket companies missing their latest report from OUR store were queued there. ``pipeline.onboarding``'s
# own constant, copied so this read path does not import the onboarding job's graph; pinned equal by test.
ONBOARDING_DONE = "done"

_IDENTITY_SQL = """
    SELECT sm.id, sm.cik, sm.instrument_kind,
           (SELECT so.status FROM security_onboarding so
             WHERE so.tenant_id = sm.tenant_id AND so.security_id = sm.id) AS onboarding
      FROM security_master sm
     WHERE sm.tenant_id = %(tenant_id)s AND sm.id = ANY(%(ids)s)
"""


def fundamentals_lags(
    conn: Any,
    *,
    tenant_id: UUID,
    ids: Sequence[UUID],
    asof: date,
    cache_dir: Path | None = None,
) -> dict[UUID, FundamentalsLag]:
    """``security_id -> FundamentalsLag`` for the companies SEC's data is behind (``pipeline.fundamentals_lag``),
    read from the EDGAR cache on disk — never a request. Judged: a company with a CIK, not a fund
    (``instrument_kind = 'etf'``), and not still onboarding (a ``security_onboarding`` row that is not done;
    no row = a legacy name, judged). Fail-open per company: an unreadable file is no flag."""
    if not ids:
        return {}
    with conn.cursor() as cur:
        cur.execute(_IDENTITY_SQL, {"tenant_id": tenant_id, "ids": list(ids)})
        rows = cur.fetchall()
    out: dict[UUID, FundamentalsLag] = {}
    for r in rows:
        cik = r["cik"]
        if not cik or r["instrument_kind"] == "etf":
            continue
        if r["onboarding"] is not None and r["onboarding"] != ONBOARDING_DONE:
            continue
        try:
            lag = read_lag(cik, asof=asof, cache_dir=cache_dir)
        except Exception:  # noqa: BLE001 — a bad file is no flag, never a failed read of every flag
            continue
        if lag is not None:
            out[r["id"]] = lag
    return out


def predecessor_bases(
    conn: Any, ids: Sequence[UUID], *, cache_dir: Path | None = None
) -> dict[UUID, tuple[tuple[ShareBasis, ...], str]]:
    """S31 PR 2 — ``security_id -> (the predecessors whose share counts are held out, its current CIK)`` for every
    security with a confirmed predecessor (``securities.cik_lineage.ciks_for``: two SELECTs), judged from the
    EDGAR cache on disk (``pipeline.predecessor_basis.read_bases``) — never a request. Absent when nothing is held
    out. Fail-open per company: an unreadable file is no flag."""
    from securities.cik_lineage import ciks_for  # lazy: the read path's only lineage read

    if not ids:
        return {}
    out: dict[UUID, tuple[tuple[ShareBasis, ...], str]] = {}
    for sid, lineage in ciks_for(conn, ids).items():
        if len(lineage) < 2:
            continue
        try:
            held = read_bases(lineage[0], lineage[1:], cache_dir=cache_dir)
        except Exception:  # noqa: BLE001 — a bad file is no flag, never a failed read of every flag
            continue
        if held:
            out[sid] = (held, lineage[0])
    return out


def _settled_flap_names(
    conn: Any,
    pit: Any,
    versions: Mapping[UUID, Mapping[date, Sequence[BarVersion]]],
    *,
    tenant_id: UUID,
    asof: date,
) -> set[UUID]:
    """The live-view names whose flap T4's settle rule SETTLES (``split_basis.settle_flap`` — the newest
    tape has no break and no night's history view reads two bases): the rule Admin's quiet settled line
    uses, so the two surfaces agree. Judged only for a name with flap bars LEFT after the S2 per-bar rule
    (``remaining_flaps``) — any other name draws no flap anyway — in ONE read of their public-clock versions
    (``split_basis.read_public_tapes``). Empty on a history view (no ``versions``). SELECTs only."""
    need: dict[UUID, tuple[date, ...]] = {}
    for sid, vs in versions.items():
        if not vs:
            continue
        bars = pit.price_history(sid)
        tape = [TapeBar(_day(b["d"]), _num(b.get("close")), _num(b.get("volume"))) for b in bars]
        shaped = {d for f in tape_findings(tape) for d in f.dates}
        listed = [listed_from_row(r) for r in pit.split_events(sid)]
        flaps, left = remaining_flaps(vs, tape, listed, asof=asof, shaped=shaped)
        if left:
            need[sid] = tuple(sorted({d for f in flaps for d in f.dates}))
    if not need:
        return set()
    span, back = window_days(), view_lookback_days()
    tapes = read_public_tapes(
        conn,
        tenant_id=tenant_id,
        security_ids=list(need),
        asof=asof,
        since=asof - timedelta(days=span + back),
    )
    out: set[UUID] = set()
    for sid, dates in need.items():
        t = tapes.get(sid)
        if t is None:
            continue  # nothing to judge on is never settled
        verdict = settle_flap(
            dates,
            t.versions,
            asof=asof,
            window=span,
            lookback=back,
            split_rows=pit.split_events(sid),
            store_through=t.store_through,
        )
        if verdict.settled:
            out.add(sid)
    return out
