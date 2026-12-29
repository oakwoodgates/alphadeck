"""Read Massive.com's share count for every company whose share count shows or is in the steward's
share-count queue, store it and compare it with the count shown and the waiting candidate. Dry run
by default.

Evidence only: it never writes a platform value. The queue is read first, a company whose last read
failed last. The symbol asked for is the company's own (invariant 11).
Refuses inside the nightly window (exit 75). An ``--apply`` run ends with the filing search.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import sys
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Protocol, TextIO
from uuid import UUID

import psycopg

from domain.market_time import market_now, market_today
from domain.platform_values import DerivedState
from domain.scopes import DATA_TENANT_ID
from domain.settings import get_settings
from domain.splits import ListedSplit, listed_from_row
from ingest import CacheMiss
from ingest.edgar.client import RECURRING_CACHE_TTL_S, EdgarClient
from ingest.massive_bars import massive_symbol
from ingest.massive_reference import (
    MassiveReferenceError,
    ShareOverview,
    default_reference_source,
    is_massive_symbol,
)
from pipeline import vendor_share_filing_search as filing_search
from pipeline.onboarding import window_bounds
from pipeline.schedule import parse_run_at
from platform_values import flags as value_flags
from platform_values import state as value_state
from platform_values.vendor_check import (
    AGREES,
    DIFFERS,
    OUTCOMES,
    VendorCheck,
    candidate_row,
    compare,
    compare_row,
)
from repositories import platform_value_repo, split_repo, vendor_share_repo

NAME = "vendor_share_check"
EXIT_FAILED = 1
EXIT_REFUSED = 2
EXIT_BUSY = 75

_DEFAULT_DIR = Path(__file__).resolve().parents[2] / "data" / "vendor_share_check"
_ERROR_CLIP = 200
_GAPS_SHOWN = 20
# Failed reads IN A ROW that stop a run: the vendor or the network is down, and going on would only spend the
# vendor's budget on failures. A lone failure is its company's alone and the run goes on.
MAX_FAILURES_IN_A_ROW = 3
# The companies whose LAST read failed (``{security_id: {symbol, failed_on, error}}``), kept by an ``--apply``
# run and the nightly read (``pipeline/vendor_share_evidence.py``); ``covered`` reads them last.
FAILED_READS_PATH = _DEFAULT_DIR / "failed_reads.json"

# how one company's line was read (the CSV's ``read`` column)
READ_THIS_RUN = "this_run"
READ_STORED_TODAY = "stored_today"
READ_NOT_READ = "not_read"  # past --limit, or after the run stopped
READ_NOT_CACHED = "not_cached"  # --no-live and no cached answer
READ_FAILED = "failed"  # the vendor read failed (the note says how); nothing stored
READ_SKIPPED = "skipped"  # no symbol the reader can ask for
READS = (
    READ_THIS_RUN,
    READ_STORED_TODAY,
    READ_NOT_READ,
    READ_NOT_CACHED,
    READ_FAILED,
    READ_SKIPPED,
)

SKIP_NO_SYMBOL = "no ticker or vendor price symbol on the security master"
SKIP_BAD_SYMBOL = "its symbol {s!r} is not one the Massive.com reader can ask for"

# why a company is in the steward's share-count queue (the CSV's ``queue_reasons`` column)
QUEUE_CANDIDATE = (
    "candidate"  # an undecided share-count candidate still waits (awaiting, or pending)
)
QUEUE_USER_FLAG = "user_flag"  # an open flag from a user on the share count
QUEUE_AUDIT_FINDING = "audit_finding"  # an open audit finding on the share count
QUEUE_PAST_AGE_LIMIT = "past_age_limit"  # the count shown is past the age limit

CSV_FIELDS = (
    "ticker",
    "security_id",
    "symbol",
    "in_queue",
    "queue_reasons",
    "stored_shares",
    "as_of",
    "source",
    "source_ref",
    "value_state",
    "ads_ratio_status",
    "ads_shares_per_ads",
    "ads_ratio_changes_on",
    "count_basis_date",
    "candidate_shares",
    "candidate_as_of",
    "vendor_shares",
    "vendor_listed",
    "vendor_type",
    "vendor_active",
    "read_on",
    "read",
    "outcome",
    "stored_in_vendor_units",
    "gap_pct",
    "candidate_outcome",
    "candidate_in_vendor_units",
    "candidate_gap_pct",
    "note",
)


class ShareSource(Protocol):
    def share_overview(self, symbol: str, *, day: date, allow_live: bool) -> ShareOverview: ...


@dataclass
class Company:
    """One covered company: why it is in the steward's queue (``queue``; empty = it is not), its
    waiting candidate, its latest reading, and ``check`` against the count shown and
    ``candidate_check`` against the candidate (``None`` = no candidate with a count)."""

    security_id: UUID
    ticker: str | None
    symbol: str | None  # the Massive.com symbol to ask for; None = skipped
    state: DerivedState
    splits: list[ListedSplit]
    reading: Mapping[str, Any] | None = None
    read: str = READ_NOT_READ
    note: str | None = None
    check: VendorCheck | None = None
    queue: tuple[str, ...] = ()
    candidate: Mapping[str, Any] | None = None
    candidate_check: VendorCheck | None = None
    failed_before: bool = False  # its last read failed (``FAILED_READS_PATH``): read last

    @property
    def in_queue(self) -> bool:
        return bool(self.queue)

    @property
    def label(self) -> str:
        return self.ticker or str(self.security_id)


@dataclass
class Report:
    """One run. ``failed`` = why it stopped for failed reads (``MAX_FAILURES_IN_A_ROW`` in a row;
    key-free); ``stopped`` = why it stopped early for the nightly window; ``stored`` = rows written
    (``--apply``). The companies whose read failed are the ones with ``read == READ_FAILED``."""

    day: date
    apply: bool
    companies: list[Company] = field(default_factory=list)
    failed: str | None = None
    stopped: str | None = None
    stored: int = 0

    @property
    def failures(self) -> list[Company]:
        return [c for c in self.companies if c.read == READ_FAILED]


def load_failed_reads(path: Path | None = None) -> dict[str, dict[str, Any]]:
    """The companies whose last read failed, by security id (text). A missing, unreadable or
    malformed file is no company: the memory only orders the reads, so it fails open."""
    try:
        doc = json.loads((path or FAILED_READS_PATH).read_text(encoding="utf-8"))
    except (OSError, ValueError):  # quiet: the memory only orders the reads; none is skipped
        return {}
    if not isinstance(doc, dict):
        return {}
    return {str(k): v for k, v in doc.items() if isinstance(v, dict)}


def save_failed_reads(failed: Mapping[str, Mapping[str, Any]], path: Path | None = None) -> None:
    """Write the memory whole (a temp file, then a rename). A write that fails is dropped: it never
    costs a run."""
    target = path or FAILED_READS_PATH
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(failed, indent=0, sort_keys=True), encoding="utf-8")
        os.replace(tmp, target)
    except OSError:  # quiet: only the next run's read order is lost
        return


def read_order(c: Company) -> tuple:
    """The sort key of the reads: a company whose last read failed LAST; before those the steward's
    queue first; inside each group never-read first, then the oldest reading; the ticker (then the
    id) as the tiebreak. PURE.
    """
    return (
        c.failed_before,
        not c.in_queue,
        c.reading is not None,
        c.reading["read_on"] if c.reading is not None else date.min,
        c.ticker or "",
        str(c.security_id),
    )


def resolve_symbol(ticker: str | None, price_symbol: str | None) -> tuple[str | None, str | None]:
    """``(the Massive.com symbol to ask for, None)`` or ``(None, why the company is skipped)``. The
    company's own vendor price symbol, else its ticker (the price feed's resolution), exact: nothing
    is searched. PURE.
    """
    sym = massive_symbol(price_symbol or ticker)
    if sym is None:
        return None, SKIP_NO_SYMBOL
    if not is_massive_symbol(sym):
        return None, SKIP_BAD_SYMBOL.format(s=sym)
    return sym, None


@dataclass(frozen=True)
class QueueEntry:
    """One company of the steward's share-count queue: why it is there, and its waiting candidate
    (None = it is there for a flag, a finding or its count's age only)."""

    reasons: tuple[str, ...]
    candidate: Mapping[str, Any] | None = None


def steward_queue(conn: psycopg.Connection, day: date) -> dict[UUID, QueueEntry]:
    """The steward's share-count queue, by company: waiting candidates, open user flags, audit
    findings on the value shown today and counts past the age limit, the same reads the Admin queue
    route unions. A company queued for its cash only is not listed. Read-only."""
    reasons: dict[UUID, list[str]] = {}
    candidates: dict[UUID, Mapping[str, Any]] = {}
    for item in value_state.awaiting(conn, limit=None, asof=day):
        if item.fact_type == "shares_outstanding":
            reasons.setdefault(item.security_id, []).append(QUEUE_CANDIDATE)
            candidates[item.security_id] = item.candidate
    for sid, by_origin in value_flags.open_by_company(conn).items():
        if by_origin.user is not None and by_origin.user.shares > 0:
            reasons.setdefault(sid, []).append(QUEUE_USER_FLAG)
    # an audit finding counts only on the value shown today: one on a value since replaced is not owed
    # (``flags.audit_findings_by_company``, the route's own split)
    for sid, found in value_flags.audit_findings_by_company(conn).items():
        if found.current is not None and found.current.shares > 0:
            reasons.setdefault(sid, []).append(QUEUE_AUDIT_FINDING)
    for sid in value_state.aged_share_counts(conn, asof=day):
        reasons.setdefault(sid, []).append(QUEUE_PAST_AGE_LIMIT)
    return {sid: QueueEntry(tuple(why), candidates.get(sid)) for sid, why in reasons.items()}


def covered(conn: psycopg.Connection, day: date, *, flagged: bool = False) -> list[Company]:
    """Every company the sweep covers on ``day``, in ``read_order``: the steward's queue (a count
    showing or not), then every other company whose share count shows. ``flagged`` = the queue only.
    A fixed number of batched reads. Read-only."""
    queue = steward_queue(conn, day)
    stored = (
        []
        if flagged
        else platform_value_repo.share_counts_dated_before(conn, day + timedelta(days=1), asof=day)
    )
    ids = list(dict.fromkeys([*queue, *stored]))
    states = value_state.read_states(conn, ids, "shares_outstanding", asof=day)
    shown = [sid for sid in ids if sid in queue or states[sid].meter_value is not None]
    if not shown:
        return []
    with conn.cursor() as cur:
        cur.execute(
            "SELECT id, ticker, price_symbol FROM security_master WHERE id = ANY(%s)", (shown,)
        )
        master = {r["id"]: r for r in cur.fetchall()}
    splits: dict[UUID, list[ListedSplit]] = {}
    for v in split_repo.latest_versions(conn, tenant_id=DATA_TENANT_ID, security_ids=shown):
        splits.setdefault(v.security_id, []).append(listed_from_row(v.model_dump()))
    readings = vendor_share_repo.latest_readings(conn, shown)
    failed = load_failed_reads()
    out: list[Company] = []
    for sid in shown:
        m = master.get(sid)
        if m is None:
            continue  # quiet: a count's company is a foreign key, so this cannot happen
        symbol, why = resolve_symbol(m["ticker"], m["price_symbol"])
        c = Company(
            security_id=sid,
            ticker=m["ticker"],
            symbol=symbol,
            state=states[sid],
            splits=splits.get(sid, []),
            reading=readings.get(sid),
            failed_before=str(sid) in failed,
        )
        entry = queue.get(sid)
        if entry is not None:
            c.queue, c.candidate = entry.reasons, entry.candidate
        if symbol is None:
            c.read, c.note = READ_SKIPPED, why
        out.append(c)
    out.sort(key=read_order)
    return out


def _reading(symbol: str, day: date, found: ShareOverview) -> dict[str, Any]:
    """One overview answer as a ``vendor_share_reading`` row's fields (a symbol not listed carries
    nothing)."""
    o = found.overview
    return {
        "symbol": symbol,
        "read_on": day,
        "listed": o is not None,
        "type": o.type if o is not None else None,
        "active": o.active if o is not None else None,
        "weighted_shares": found.weighted_shares if o is not None else None,
    }


def _failure(e: BaseException) -> str:
    """A read failure in key-free words: the reader's own message (scrubbed there), else the error's
    type only."""
    if isinstance(e, MassiveReferenceError):
        return " ".join(str(e).split())[:_ERROR_CLIP]
    return type(e).__name__


def run(
    conn: psycopg.Connection,
    companies: Sequence[Company],
    source: ShareSource,
    *,
    day: date,
    apply: bool,
    allow_live: bool,
    limit: int | None,
    threshold_pct: float,
    window: Callable[[], str | None] = lambda: None,
) -> Report:
    """Read what is owed in the order given, then compare every company (``compare_all``). A company
    with a reading for ``day`` is not read again; ``window()`` is asked before every read. With
    ``apply`` each reading is committed before the next and the failed-reads memory is kept.
    ``MAX_FAILURES_IN_A_ROW`` failed reads in a row stop the reads (``Report.failed``)."""
    report = Report(day=day, apply=apply, companies=list(companies))
    reads = 0
    in_a_row = 0
    memory = load_failed_reads() if apply else {}
    for c in report.companies:
        if c.symbol is None:
            continue  # quiet: already marked skipped with the reason (``covered``)
        if c.reading is not None and c.reading["read_on"] == day:
            c.read = READ_STORED_TODAY
            continue  # quiet: read earlier today, and marked so
        if limit is not None and reads >= limit:
            c.note = "past --limit"
            continue  # quiet: the note says it is past the limit
        if report.failed is not None or report.stopped is not None:
            c.note = "the run stopped before this company"
            continue  # quiet: the note says the run stopped first
        why = window()
        if why is not None:
            report.stopped = why
            c.note = "the run stopped before this company"
            continue  # quiet: the note and ``report.stopped`` say why
        reads += 1
        try:
            found = source.share_overview(c.symbol, day=day, allow_live=allow_live)
        except CacheMiss:  # quiet: marked not cached, with a note
            c.read, c.note = READ_NOT_CACHED, "no cached vendor answer for today (--no-live)"
            continue
        except (
            Exception
        ) as e:  # noqa: BLE001 — one failed read stops the reads, never a retry storm
            why_failed = _failure(e)
            c.read, c.note = READ_FAILED, f"the read failed: {why_failed}"
            in_a_row += 1
            if in_a_row >= MAX_FAILURES_IN_A_ROW:
                report.failed = f"{in_a_row} vendor reads failed in a row (the last: {why_failed})"
            if apply:
                memory[str(c.security_id)] = {
                    "symbol": c.symbol,
                    "failed_on": day.isoformat(),
                    "error": why_failed,
                }
                save_failed_reads(memory)
            continue
        in_a_row = 0
        c.reading, c.read = _reading(c.symbol, day, found), READ_THIS_RUN
        if apply:
            wrote = vendor_share_repo.append_reading(conn, security_id=c.security_id, **c.reading)
            conn.commit()  # per company: a killed run keeps what it read
            report.stored += int(wrote)
            if memory.pop(str(c.security_id), None) is not None:
                save_failed_reads(memory)
    compare_all(report.companies, day=day, threshold_pct=threshold_pct)
    return report


def compare_all(companies: Sequence[Company], *, day: date, threshold_pct: float) -> None:
    """Set ``check`` and ``candidate_check`` on every company from the reading it holds. No vendor
    read, no database; a caller that reads no vendor calls it alone."""
    for c in companies:
        c.check = compare(c.state, c.splits, c.reading, today=day, threshold_pct=threshold_pct)
        if c.candidate is not None and c.candidate.get("shares") is not None:
            c.candidate_check = compare_row(
                candidate_row(c.candidate),
                c.splits,
                c.reading,
                today=day,
                threshold_pct=threshold_pct,
            )


# --- the words ------------------------------------------------------------------------------------------------


def _n(v: Any) -> str:
    """A count for a person: 2,680,110,496 (a fraction to one decimal)."""
    if v is None:
        return ""
    f = float(v)
    return f"{f:,.0f}" if f == int(f) else f"{f:,.1f}"


def _plain(v: Any) -> str:
    """A count for the CSV: no separators, exact when whole."""
    if v is None:
        return ""
    f = float(v)
    return str(int(f)) if f == int(f) else repr(f)


def _cell(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, date):
        return v.isoformat()
    return str(v)


def _gap(k: VendorCheck | None) -> str:
    return f"{k.gap_pct:.4f}" if k is not None and k.gap_pct is not None else ""


def csv_rows(report: Report) -> list[dict[str, str]]:
    """The CSV's lines, one per covered company. PURE."""
    rows = []
    for c in report.companies:
        shown = c.state.meter_value or {}
        r, k, ck = c.reading or {}, c.check, c.candidate_check
        cand = c.candidate or {}
        note = c.note or (k.reason if k is not None else None)
        rows.append(
            {
                "ticker": _cell(c.ticker),
                "security_id": str(c.security_id),
                "symbol": _cell(c.symbol),
                "in_queue": _cell(c.in_queue),
                "queue_reasons": ";".join(c.queue),
                "stored_shares": _plain(shown.get("shares")),
                "as_of": _cell(shown.get("valid_from")),
                "source": _cell(shown.get("source")),
                "source_ref": _cell(shown.get("source_ref")),
                "value_state": str(c.state.state.value),
                "ads_ratio_status": _cell(shown.get("ads_ratio_status")),
                "ads_shares_per_ads": _cell(
                    shown.get("ads_shares_per_ads")
                    if shown.get("ads_shares_per_ads") is not None
                    else shown.get("ads_ratio")
                ),
                "ads_ratio_changes_on": _cell(shown.get("ads_ratio_changes_on")),
                "count_basis_date": _cell(shown.get("count_basis_date")),
                "candidate_shares": _plain(cand.get("shares")),
                "candidate_as_of": _cell(cand.get("event_date")),
                "vendor_shares": _plain(r.get("weighted_shares")),
                "vendor_listed": _cell(r.get("listed")),
                "vendor_type": _cell(r.get("type")),
                "vendor_active": _cell(r.get("active")),
                "read_on": _cell(r.get("read_on")),
                "read": c.read,
                "outcome": k.outcome if k is not None else "",
                "stored_in_vendor_units": _plain(k.stored) if k is not None else "",
                "gap_pct": _gap(k),
                "candidate_outcome": ck.outcome if ck is not None else "",
                "candidate_in_vendor_units": _plain(ck.stored) if ck is not None else "",
                "candidate_gap_pct": _gap(ck),
                "note": " ".join((note or "").split()),
            }
        )
    return rows


def write_csv(report: Report, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=CSV_FIELDS)
        w.writeheader()
        w.writerows(csv_rows(report))


def _outcomes(checks: Sequence[VendorCheck]) -> str:
    by = Counter(k.outcome for k in checks)
    return " · ".join(f"{o} {by[o]}" for o in OUTCOMES if by[o]) or "none"


def _kinds(checks: Sequence[VendorCheck]) -> list[str]:
    kinds = Counter(f"{k.outcome}: {k.kind}" for k in checks if k.outcome not in (AGREES, DIFFERS))
    return [f"    {k} {n}" for k, n in sorted(kinds.items())]


def _gap_lines(title: str, pairs: Sequence[tuple[Company, VendorCheck]]) -> list[str]:
    differs = sorted(
        ((c, k) for c, k in pairs if k.outcome == DIFFERS), key=lambda p: -abs(p[1].gap_pct or 0.0)
    )
    if not differs:
        return []
    lines = [
        f"  largest gaps, {title} vs Massive.com (the vendor's units; neither is called right), "
        f"{min(len(differs), _GAPS_SHOWN)} of {len(differs)}:"
    ]
    for c, k in differs[:_GAPS_SHOWN]:
        assert k.gap_pct is not None
        lines.append(
            f"    {c.label:<8} {k.gap_pct:+9.2f}%  {title} {_n(k.stored)}  vendor {_n(k.vendor)}"
        )
    return lines


def summary_lines(report: Report, *, threshold_pct: float) -> list[str]:
    """The printed summary: how each company was read, how many of the steward's queue were read and
    remain, the outcomes of those with a reading in hand (against the count shown, then against the
    waiting candidate), the largest gaps of each. PURE."""
    cs = report.companies
    by_read = Counter(c.read for c in cs)
    queue = [c for c in cs if c.in_queue]
    read_today = [
        c for c in queue if c.reading is not None and c.reading.get("read_on") == report.day
    ]
    unasked = sum(1 for c in queue if c.read == READ_SKIPPED)
    lines = [
        f"{NAME}: {len(cs)} companies covered · market day {report.day.isoformat()}",
        f"  steward's queue: {len(queue)} companies · read {len(read_today)} · "
        f"remain {len(queue) - len(read_today) - unasked} · no symbol to ask for {unasked}",
        "  read: " + " · ".join(f"{k} {by_read[k]}" for k in READS if by_read[k]),
    ]
    shown = [(c, c.check) for c in cs if c.reading is not None and c.check is not None]
    lines.append(
        f"  count shown, outcomes of the {len(shown)} with a reading (threshold {threshold_pct:g}%): "
        + _outcomes([k for _, k in shown])
    )
    lines += _kinds([k for _, k in shown])
    cands = [
        (c, c.candidate_check)
        for c in cs
        if c.reading is not None and c.candidate_check is not None
    ]
    lines.append(
        f"  awaiting candidate, outcomes of the {len(cands)} with a reading: "
        + _outcomes([k for _, k in cands])
    )
    lines += _kinds([k for _, k in cands])
    lines += _gap_lines("shown", shown)
    lines += _gap_lines("candidate", cands)
    skipped = [c for c in cs if c.read == READ_SKIPPED]
    if skipped:
        lines.append(f"  skipped (no symbol to ask for), {len(skipped)}:")
        for c in skipped[:_GAPS_SHOWN]:
            lines.append(f"    {c.label}: {c.note}")
        if len(skipped) > _GAPS_SHOWN:
            lines.append(f"    +{len(skipped) - _GAPS_SHOWN} more (see the CSV)")
    if report.apply:
        lines.append(f"  stored: {report.stored} reading(s) written")
    else:
        lines.append("  DRY RUN: no reading was stored (--apply stores them)")
    failures = report.failures
    if failures:
        lines.append(
            f"  failed reads (nothing stored for them; read last next time), {len(failures)}:"
        )
        for c in failures[:_GAPS_SHOWN]:
            lines.append(f"    {c.label}: {c.note}")
        if len(failures) > _GAPS_SHOWN:
            lines.append(f"    +{len(failures) - _GAPS_SHOWN} more (see the CSV)")
    if report.failed:
        lines.append(f"  STOPPED: {report.failed}; the rest were not read")
    if report.stopped:
        lines.append(f"  STOPPED: {report.stopped}; the rest were not read")
    return lines


# --- the CLI --------------------------------------------------------------------------------------------------


def _inside_the_window() -> str | None:
    """Why the sweep may not read now (inside the nightly window), or None (``fill_price_gaps``'s
    rule)."""
    s = get_settings()
    bounds = window_bounds(
        market_now(),
        run_at=parse_run_at(s.cron_run_at),
        before_min=s.onboard_window_before_min,
        after_min=s.onboard_window_after_min,
    )
    if bounds is None:
        return None
    start, end = bounds
    return f"inside the nightly window ({start:%H:%M}-{end:%H:%M}); run it after {end:%H:%M}"


def _tickers(raw: str | None) -> list[str] | None:
    if raw is None:
        return None
    return [t.strip().upper() for t in raw.split(",") if t.strip()]


def main(argv: list[str] | None = None, *, out: TextIO | None = None) -> int:
    from db.session import connect

    out = out or sys.stdout
    p = argparse.ArgumentParser(
        prog=f"python -m pipeline.{NAME}",
        description="Read Massive.com's share count for every company with a share count shown or in the "
        "steward's share-count queue, and compare it with the count shown and with the candidate awaiting the "
        "steward (steward evidence only: it never changes a platform value). Dry run by default: the vendor is "
        "read and the CSV written, but no database row. The vendor allows about one request every 13 seconds, so "
        "the full list (about 1,700 companies) takes about 6 hours; the steward's queue is read FIRST, then the "
        "rest, in each group the companies never read and then the oldest reading first, so a killed or --limit "
        "run has served the queue before anything else and the next run starts with the longest wait. A failed "
        "read is listed for its company and the run goes on (that company is read last next time); 3 failed "
        "reads in a row stop the run (exit 1). A run is resumable, and --flagged, --limit or --tickers bounds "
        "it. Refuses inside the nightly window. An --apply run ends with the filing search: for each company "
        "whose latest Massive.com count differs and was not searched yet, one EDGAR full-text search for that "
        "exact number in the company's own SEC filings, stored as steward evidence (--filings-only runs that "
        "search alone).",
    )
    p.add_argument("--apply", action="store_true", help="store the readings (default: dry run)")
    p.add_argument(
        "--flagged",
        action="store_true",
        help="only the companies in the steward's share-count queue: a waiting candidate, an open flag or audit "
        "finding, a count past the age limit (about 480 companies, about 1.7 hours)",
    )
    p.add_argument(
        "--limit",
        type=int,
        default=None,
        help="read at most N companies this run (the steward's queue first, the longest wait first)",
    )
    p.add_argument(
        "--tickers", default=None, help="only these companies: master tickers, comma-separated"
    )
    p.add_argument(
        "--no-live", action="store_true", help="the cache only (no Massive.com or SEC request)"
    )
    p.add_argument(
        "--filings-only",
        action="store_true",
        help="read NO vendor data: only search SEC filings for Massive.com's number, for the stored readings "
        "that differ and were not searched yet. Without --apply it lists what it would search and makes no "
        "request and no write; --limit bounds the searches",
    )
    p.add_argument(
        "--csv",
        type=Path,
        default=None,
        help="where the CSV goes (default: data/vendor_share_check/<market day>.<mode>.csv)",
    )
    args = p.parse_args(argv)
    if args.limit is not None and args.limit < 0:
        print(f"{NAME}: REFUSED: --limit must be 0 or more (nothing was read)", file=out)
        return EXIT_REFUSED
    want = _tickers(args.tickers)
    if want is not None and not want:
        print(f"{NAME}: REFUSED: --tickers names no ticker (nothing was read)", file=out)
        return EXIT_REFUSED
    why = _inside_the_window()
    if why is not None:
        print(f"{NAME}: REFUSED, {why}. Nothing was read or written (exit {EXIT_BUSY})", file=out)
        return EXIT_BUSY
    source = None if args.filings_only else default_reference_source()
    if source is None and not args.filings_only:
        print(
            f"{NAME}: no MASSIVE_API_KEY — nothing to read. Nothing was read or written.", file=out
        )
        return 0
    s = get_settings()
    threshold = float(s.vendor_share_check_threshold_pct)
    day = market_today()
    mode = "APPLY" if args.apply else "DRY-RUN (read-only connection; no reading stored)"
    if args.filings_only:
        mode = (
            "FILINGS ONLY · APPLY (no vendor read)"
            if args.apply
            else "FILINGS ONLY · DRY-RUN (no vendor read, no SEC request, nothing stored)"
        )
    print(f"{NAME} · {mode} · market day {day.isoformat()}", file=out)

    def edgar() -> EdgarClient:
        return EdgarClient(allow_live=not args.no_live, cache_ttl_s=RECURRING_CACHE_TTL_S)

    conn = connect()
    try:
        conn.read_only = not args.apply  # a dry run PHYSICALLY cannot write
        companies = covered(conn, day, flagged=args.flagged)
        conn.rollback()  # the reads are done: no transaction is held across the vendor reads
        if want is not None:
            known = {c.ticker for c in companies}
            unknown = [t for t in want if t not in known]
            if unknown:
                print(
                    f"{NAME}: REFUSED: no covered company"
                    f"{' in the steward queue' if args.flagged else ''} has the ticker "
                    f"{', '.join(unknown)} (an exact master ticker; nothing was read)",
                    file=out,
                )
                return EXIT_REFUSED
            companies = [c for c in companies if c.ticker in set(want)]
        if args.filings_only:
            compare_all(companies, day=day, threshold_pct=threshold)
            searched = filing_search.run_filing_search(
                conn,
                companies,
                apply=args.apply,
                client_factory=edgar,
                limit=args.limit,
                window=_inside_the_window,
            )
            for line in filing_search.summary_lines(searched, listing=True):
                print(line, file=out)
            if searched.status == filing_search.STATUS_FAILED or searched.failed:
                return EXIT_FAILED
            return EXIT_BUSY if searched.stopped else 0
        assert source is not None
        report = run(
            conn,
            companies,
            source,
            day=day,
            apply=args.apply,
            allow_live=not args.no_live,
            limit=args.limit,
            threshold_pct=threshold,
            window=_inside_the_window,
        )
        # the filing search, LAST: the readings are stored. It never raises and never changes the exit code.
        searched = filing_search.run_filing_search(
            conn,
            report.companies,
            apply=args.apply,
            client_factory=edgar,
            window=_inside_the_window,
        )
    finally:
        conn.rollback()
        conn.close()
    path = (
        args.csv or _DEFAULT_DIR / f"{day.isoformat()}.{'apply' if args.apply else 'dry-run'}.csv"
    )
    write_csv(report, path)
    for line in summary_lines(report, threshold_pct=threshold):
        print(line, file=out)
    for line in filing_search.summary_lines(searched):
        print(line, file=out)
    print(f"  CSV: {path}", file=out)
    if report.failed:
        return EXIT_FAILED
    if report.stopped:
        return EXIT_BUSY
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
