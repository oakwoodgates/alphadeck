"""Nightly read of Massive.com's share count for the steward's share-count queue: evidence, never a
value.

It appends to ``vendor_share_reading`` only, through the weekly sweep's queue, reads and store, for
at most ``Settings.vendor_share_evidence_max_names`` companies lacking a fresh reading. The filing
search follows. Off without ``MASSIVE_API_KEY``, on a ``--no-live`` pass or at a cap of 0.
Fail-open: every outcome is a status on ``ShareEvidenceRun``, and no read starts with less than
``RESERVE_S`` of the pass's time bound left.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any

import psycopg

from domain.market_time import market_today
from domain.settings import get_settings
from domain.splits import ListedSplit, applicable
from ingest.edgar.client import RECURRING_CACHE_TTL_S, EdgarClient
from ingest.massive_reference import default_reference_source
from pipeline import vendor_share_check as sweep
from pipeline import vendor_share_filing_search as fsearch

STATUS_ON = "on"
STATUS_OFF = "off"
STATUS_FAILED = "failed"
STATUS_NOT_RUN = "not_run"

# Seconds of the pass's bound kept back: no read starts with less left. One read can take about 355 s against a
# throttled vendor (4 attempts, each up to 13 s of pacing and a 30 s timeout, and three 61 s waits), so 600 s
# covers a read in flight plus the pass's own close.
RESERVE_S = 600.0
STOP_NO_TIME = "the pass's time bound is near"

_ERROR_CLIP = 200


@dataclass
class ShareEvidenceRun:
    """One pass's share-count reads for the steward's queue. ``error`` = the unit's own fault;
    ``deferred`` = owed companies not asked tonight (the cap, a stop); ``failed`` = why failed reads
    stopped the reads; ``stopped`` = why the reads stopped for the time bound; ``filing_search`` is
    ``not_run`` when the reads did not run."""

    status: str = STATUS_NOT_RUN
    note: str | None = None
    error: str | None = None
    cap: int | None = None
    fresh_days: int | None = None
    queue: int = 0
    no_symbol: int = 0
    read: tuple[str, ...] = ()
    not_listed: tuple[str, ...] = ()
    stored: int = 0
    failures: tuple[str, ...] = ()
    deferred: int = 0
    failed: str | None = None
    stopped: str | None = None
    filing_search: fsearch.FilingSearchRun = field(default_factory=fsearch.FilingSearchRun)


def _recurring_client() -> EdgarClient:
    """The filing search's SEC client: the nightly legs' recurring one (the recurring lane of the
    shared budget)."""
    return EdgarClient(allow_live=True, cache_ttl_s=RECURRING_CACHE_TTL_S)


def _fault(e: BaseException) -> str:
    msg = " ".join(str(e).split())[:_ERROR_CLIP]
    return f"{type(e).__name__}: {msg}" if msg else type(e).__name__


def _now() -> datetime:
    """The wall clock the time-bound check reads (a seam: the test fakes it)."""
    return datetime.now(timezone.utc)


def is_fresh(
    reading: Any, splits: Sequence[ListedSplit] = (), *, day: date, fresh_days: int
) -> bool:
    """Does the company's latest ``reading`` spare it a read on ``day``? A reading of ``day`` always
    does; one fewer than ``fresh_days`` days old does unless a split in force on ``day`` took effect
    on or after it (that reading is on the old share basis). PURE.
    """
    if reading is None:
        return False
    read_on = reading["read_on"]
    if read_on >= day:
        return True
    if any(s.effective_date >= read_on for s in applicable(splits, on=day)):
        return False
    return read_on > day - timedelta(days=max(0, fresh_days))


def plan_reads(
    companies: Sequence[sweep.Company], *, day: date, fresh_days: int, cap: int
) -> tuple[list[sweep.Company], list[sweep.Company]]:
    """``(to read tonight, left for a later pass)``: the companies with a symbol the reader can ask
    for and no fresh reading (``is_fresh``), in the sweep's order (``read_order``): never-read
    first, then the oldest reading first, ticker (then id) as the tiebreak, a company whose last
    read failed after all of them; the first ``cap`` are read. PURE."""
    owed = [
        c
        for c in companies
        if c.symbol is not None
        and not is_fresh(c.reading, c.splits, day=day, fresh_days=fresh_days)
    ]
    owed.sort(key=sweep.read_order)
    cap = max(0, cap)
    return owed[:cap], owed[cap:]


def run_vendor_share_evidence(
    *,
    allow_live: bool,
    connect: Callable[[], psycopg.Connection],
    pass_started_at: datetime | None = None,
    source: Any = None,
    day: date | None = None,
    edgar: Callable[[], Any] | None = None,
) -> ShareEvidenceRun:
    """The nightly unit: plan and store the queue's reads, then run the filing search over the whole
    queue. ``pass_started_at`` = ``None`` skips the time-bound check; ``day`` = ``None`` is today's
    market day (a reading is stamped with the day it was read, never the pass's as-of). Never
    raises.
    """
    if not allow_live:
        return ShareEvidenceRun(note="a --no-live pass")
    try:
        s = get_settings()
        cap = int(s.vendor_share_evidence_max_names)
        fresh_days = int(s.vendor_share_evidence_fresh_days)
        run = ShareEvidenceRun(status=STATUS_ON, cap=cap, fresh_days=fresh_days)
        if cap <= 0:
            run.status, run.note = STATUS_OFF, "ALPHADECK_VENDOR_SHARE_EVIDENCE_MAX_NAMES=0"
            return run
        src = source if source is not None else default_reference_source()
        if src is None:
            run.status, run.note = STATUS_OFF, "no MASSIVE_API_KEY"
            return run
        today = day or market_today()
        limit_s = float(s.cron_run_timeout_s)

        def no_time() -> str | None:
            if pass_started_at is None:
                return None
            left = limit_s - (_now() - pass_started_at).total_seconds()
            return STOP_NO_TIME if left < RESERVE_S else None

        conn = connect()
        try:
            queue = sweep.covered(conn, today, flagged=True)
            conn.rollback()  # the reads are done: no transaction is held across the vendor reads
            todo, later = plan_reads(queue, day=today, fresh_days=fresh_days, cap=cap)
            run.queue = len(queue)
            run.no_symbol = sum(1 for c in queue if c.symbol is None)
            report = sweep.run(
                conn,
                todo,
                src,
                day=today,
                apply=True,
                allow_live=True,
                limit=None,
                threshold_pct=float(s.vendor_share_check_threshold_pct),
                window=no_time,
            )
            # the filing search, LAST: every queue company on its latest reading (tonight's or an earlier one)
            threshold = float(s.vendor_share_check_threshold_pct)
            sweep.compare_all(queue, day=today, threshold_pct=threshold)
            run.filing_search = fsearch.run_filing_search(
                conn,
                queue,
                apply=True,
                client_factory=edgar or _recurring_client,
                window=no_time,
            )
        finally:
            try:
                conn.rollback()
            finally:
                conn.close()
        done = [c for c in report.companies if c.read == sweep.READ_THIS_RUN]
        run.read = tuple(c.label for c in done)
        run.not_listed = tuple(
            c.label for c in done if c.reading is not None and not c.reading["listed"]
        )
        run.stored = report.stored
        run.failures = tuple(c.label for c in report.failures)
        run.failed, run.stopped = report.failed, report.stopped
        run.deferred = len(todo) - len(done) - len(run.failures) + len(later)
    except Exception as e:  # noqa: BLE001  # quiet: the run's status is failed, with the error
        return ShareEvidenceRun(status=STATUS_FAILED, error=_fault(e))
    return run


# --- the words (the cron log) --------------------------------------------------------------------------------


def report_lines(run: ShareEvidenceRun) -> list[str]:
    """The cron's printed lines (``pipeline.daily.main``): one quiet line when anything was read,
    failed or left for a later pass — "Massive.com share counts · 3 companies of the steward's queue
    read (20-a-night cap); 2 wait for a later pass"; the unit's own fault on one line; nothing on a
    quiet night. Never a page.
    """
    if run.error:
        return [
            f"MASSIVE.COM SHARE COUNTS FAILED — {run.error} (the steward's queue got no new reading tonight)"
        ]
    parts: list[str] = []
    if run.read:
        n = len(run.read)
        part = (
            f"{n} compan{'y' if n == 1 else 'ies'} of the steward's queue read "
            f"({run.cap}-a-night cap)"
        )
        if run.not_listed:
            part += f", {len(run.not_listed)} not listed"
        parts.append(part)
    if run.failures:
        n = len(run.failures)
        parts.append(f"{n} read{'' if n == 1 else 's'} failed (read last next time)")
    if run.failed:
        parts.append(f"stopped: {run.failed}")
    if run.stopped:
        parts.append(f"stopped ({run.stopped})")
    if run.deferred:
        parts.append(f"{run.deferred} wait for a later pass")
    lines = ["Massive.com share counts · " + "; ".join(parts)] if parts else []
    return lines + fsearch.report_lines(run.filing_search)
