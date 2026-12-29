"""Benchmark EOD bars into ``fact_price_eod``, for relative strength, Scoreboard and dashboards.

Seeds the master rows and pulls each tape through the ``PriceSource`` seam, from the nightly or
this CLI. Every version is stamped now, from the database clock. Only settled, session-dated bars
are stored; inside a trailing window a revised bar gets a new version. The nightly fills a close
the vendor lacks from Massive.com's files. One benchmark's error never aborts another.

    python -m pipeline.ingest_benchmarks [--range 10y] [--no-live]
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from uuid import UUID

import psycopg

from db.clock import db_now
from db.session import DEFAULT_TENANT_ID, connect
from db.write_lock import CompanyLockBusy, acquire_company_lock
from domain.settings import get_settings
from ingest.prices.eod_loader import ingest_prices, stored_bars
from ingest.prices.gap_fill import (
    REASON_REREAD,
    REASON_SESSION,
    REREAD_FILLED,
    WHY_FAULT,
    WHY_NO_TAPE,
    WHY_UNREADABLE,
    FillPlan,
    GapSource,
)
from ingest.prices.ingest_security import (
    _restated,
    listed_splits,
    plan_fills,
    plan_reread,
    record_fills,
    reread_skipped,
)
from ingest.prices.refused_close import (
    RefusedRange,
    refused_ranges,
    refused_sessions,
    report_ranges,
    report_refused,
)
from ingest.prices.restatement import restated_old
from ingest.prices.session_plan import (
    SessionOutcome,
    plan_tonight,
    pull_bars,
    read_yahoo,
    report_held,
)
from ingest.prices.settle import withhold_closed_days, withhold_unsettled
from ingest.prices.source import PriceSource, YahooPriceSource, vendor_answer
from ingest.prices.vendor_read import protected_closes, record_vendor_reads
from securities.benchmarks import seed_benchmarks
from skips.tally import Skip, SkipTally

# a deep-but-bounded default for the lab: a broad-market ETF has liquid history well past this, and
# 5y comfortably covers the RS column's 13-week window plus a multi-year backtest sweep.
DEFAULT_RANGE = "5y"

# why a benchmark's own refresh stored nothing (``BenchmarkResult.why``), beside ``gap_fill``'s ``WHY_*``
WHY_BUSY = "busy"  # another writer held it past the wait
WHY_PULL_FAILED = "pull_failed"
WHY_STORE_FAILED = "store_failed"


@dataclass
class BenchmarkResult:
    """One benchmark's outcome; ``error`` is the captured failure, if any.

    ``bars_appended``: first versions stored, fills included; ``bars_restated``: new versions of
    revised bars; ``bars_withheld``: unsettled bars not stored; ``bars_closed_day``: bars dated a day
    with no session; ``filled_dates``: sessions stored from Massive.com; ``fill_error``: a fill fault, for
    the log; ``why``: the code for a failure or a refused fill."""

    ticker: str
    security_id: UUID
    bars_appended: int
    error: str | None = None
    bars_restated: int = 0
    bars_withheld: int = 0
    bars_closed_day: int = 0
    filled_dates: tuple[date, ...] = ()
    fill_error: str | None = None
    why: str | None = None
    # what the previous session's re-read did (``gap_fill.REREAD_*``); its fill is not in ``filled_dates``
    reread: str | None = None
    # tonight's session: whose bar, and how the sources compared (``session_plan``)
    session: SessionOutcome | None = None
    # what the leg refused or held, for the pass's skip list; a refusal even when the leg then failed
    ingest_skips: tuple[Skip, ...] = ()


@dataclass(frozen=True)
class BenchmarkPlan:
    """What one pass would write for one benchmark.

    ``tail``: settled bars newer than the latest stored; ``holes``: in-window dates with no stored
    bar; ``restated``: in-window bars the vendor revised (new values); ``withheld`` /
    ``closed_day``: counts dropped; ``window``: the session dates compared, ascending;
    ``settled``: the vendor's bars kept.
    """

    tail: list[dict] = field(default_factory=list)
    holes: list[dict] = field(default_factory=list)
    restated: list[dict] = field(default_factory=list)
    withheld: int = 0
    window: list[date] = field(default_factory=list)
    closed_day: int = 0
    settled: list[dict] = field(default_factory=list)


def plan_benchmark_bars(
    fresh: list[dict],
    stored: dict[date, dict],
    *,
    now: datetime,
    window_sessions: int,
) -> BenchmarkPlan:
    """Pure: split a fresh vendor pull against the stored tape (latest version per date) into what a
    pass writes. The window is the vendor's newest ``window_sessions`` settled session dates; only
    stored dates inside it are compared. ``window_sessions <= 0`` (or an empty store) yields the
    tail only."""
    settled, withheld = withhold_unsettled(fresh, now=now)
    settled, closed_day = withhold_closed_days(settled)
    last = max(stored) if stored else None
    tail = [r for r in settled if last is None or r["d"] > last]
    if window_sessions <= 0 or last is None:
        return BenchmarkPlan(tail=tail, withheld=withheld, closed_day=closed_day, settled=settled)
    window = sorted({r["d"] for r in settled})[-window_sessions:]
    start = window[0] if window else None
    inside = [r for r in settled if start is not None and start <= r["d"] <= last]
    holes = [r for r in inside if r["d"] not in stored]
    restated = [r for r in inside if r["d"] in stored and _restated(r, stored[r["d"]])]
    return BenchmarkPlan(
        tail=tail,
        holes=holes,
        restated=restated,
        withheld=withheld,
        window=window,
        closed_day=closed_day,
        settled=settled,
    )


def _why_no_fill(fill: FillPlan, session: date, *, fault: bool, has_tape: bool) -> str | None:
    """The code for a session the fill left empty; ``None`` when it was filled or was no gap."""
    if session in fill.unreadable:
        return WHY_UNREADABLE
    if refused := next((r.why for r in fill.refused if r.d == session), None):
        return refused
    if fault:
        return WHY_FAULT
    return None if has_tape else WHY_NO_TAPE


def ingest_benchmarks(
    conn: psycopg.Connection,
    *,
    tenant_id: UUID = DEFAULT_TENANT_ID,
    allow_live: bool = True,
    force_refresh: bool = False,
    source: PriceSource | None = None,
    range_: str = DEFAULT_RANGE,
    window_sessions: int | None = None,
    now: datetime | None = None,
    gap_source: GapSource | None = None,
) -> list[BenchmarkResult]:
    """Seed the benchmark rows, then ingest each tape per ``plan_benchmark_bars``, every version
    stamped ``recorded_at = now``. An identical re-run appends zero. Each commits
    alone, under its company write lock. ``now`` (aware) is both the settle guard's clock and
    the stamp; it defaults to the database clock, read after each pull. ``gap_source`` fills from
    its files alone; ``None`` means no fill."""
    window = get_settings().benchmark_restate_window if window_sessions is None else window_sessions
    ids = seed_benchmarks(conn, tenant_id=tenant_id)
    conn.commit()
    src = source or YahooPriceSource(range_=range_)
    files = gap_source.files_only() if gap_source is not None else None
    results: list[BenchmarkResult] = []
    for ticker, sid in ids.items():
        # The per-company write lock (`db/write_lock.py`): SPY / IWM are ordinary securities (a thesis can
        # hold one as an ETF sleeve, so a Workbench ingest can write the same tape), and this leg is a
        # read-compare-append on their `fact_price_eod` rows, so it runs only while this connection holds the
        # company. A benchmark still held after the bounded wait is this benchmark's captured error (visible on
        # the artifact as `benchmark_errors`), never a hang and never a silent skip.
        try:
            lock = acquire_company_lock(conn, sid, wait_s=get_settings().ingest_lock_wait_s)
        except CompanyLockBusy as busy:  # quiet: its result carries the error to benchmark_errors
            results.append(BenchmarkResult(ticker, sid, 0, f"not refreshed: {busy}", why=WHY_BUSY))
            continue
        pulled = False
        skips: SkipTally[Skip] = SkipTally()
        reporter = skips.reporter(security_id=sid, ticker=ticker)
        ranges: tuple[RefusedRange, ...] = ()  # the refused ranges known so far
        try:
            fresh, fault = pull_bars(
                src,
                ticker,
                files,
                clock=lambda: now or db_now(conn),
                allow_live=allow_live,
                force_refresh=force_refresh,
            )
            pulled = fault is None
            # read AFTER the pull: the stamp must not predate the moment the bars were in hand
            stamp = now or db_now(conn)
            report_refused(reporter, refused_sessions(fresh, now=stamp))
            ranges = refused_ranges(fresh, (), now=stamp)
            stored = stored_bars(conn, sid, tenant_id=tenant_id)
            listed = listed_splits(conn, sid, tenant_id=tenant_id) if files is not None else []
            plan = plan_benchmark_bars(fresh, stored, now=stamp, window_sessions=window)
            yahoo, day = read_yahoo(
                files,
                plan.settled,
                vendor_answer(fresh, plan.settled),
                stored,
                listed,
                symbol=ticker,
                now=stamp,
            )
            if yahoo.note or yahoo.undone:  # its bars are no longer the ones planned from
                again = plan_benchmark_bars(yahoo.bars, stored, now=stamp, window_sessions=window)
                revised = [
                    r
                    for r in again.restated
                    if r["d"] not in yahoo.undone or restated_old(r, stored[r["d"]])
                ]
                plan = replace(
                    again, restated=revised, withheld=plan.withheld, closed_day=plan.closed_day
                )
            fill, fill_error = plan_fills(
                files if fault is None else None,
                plan.settled,
                stored,
                listed,
                symbol=ticker,
                now=stamp,
                on=day,
            )
            tonight = plan_tonight(
                conn,
                sid,
                files,
                yahoo,
                stored,
                fill,
                symbol=ticker,
                now=stamp,
                tenant_id=tenant_id,
                fault=fault,
            )
            pulled = True
            ranges = refused_ranges(fresh, fill.fills, now=stamp)
            why = None
            if files is not None and files.tonight is not None:
                why = _why_no_fill(
                    fill,
                    files.tonight.session,
                    fault=fill_error is not None,
                    has_tape=bool(stored or plan.settled),
                )
            if fill.unreadable:
                fill_error = fill_error or "its row in Massive.com's file could not be read"
            kept_days = {r["d"] for r in tonight.fresh}
            own = [r for r in plan.tail + plan.holes if r["d"] in kept_days]
            rows = own + [f.bar() for f in fill.fills]
            appended = ingest_prices(conn, sid, rows, tenant_id=tenant_id, recorded_at=stamp)
            record_fills(conn, sid, fill.fills, tenant_id=tenant_id, recorded_at=stamp)
            kept = protected_closes(conn, sid, tenant_id=tenant_id)
            reread, newer = plan_reread(
                conn,
                sid,
                files,
                plan.settled,
                stored,
                yahoo.in_force,
                kept=kept,
                tenant_id=tenant_id,
            )
            written = [*fill.fills, *([newer] if newer is not None else [])]
            ranges = refused_ranges(fresh, written, now=stamp, kept=kept)
            # a restatement is news learned NOW — never backdated (a backdated correction would also
            # collide with a backdated original on the (security, d, recorded_at) key)
            revised = [r for r in plan.restated if r["d"] not in kept]
            restated = ingest_prices(conn, sid, revised, tenant_id=tenant_id, recorded_at=stamp)
            if newer is not None:
                restated += ingest_prices(
                    conn, sid, [newer.bar()], tenant_id=tenant_id, recorded_at=stamp, reread=True
                )
                record_fills(conn, sid, [newer], tenant_id=tenant_id, recorded_at=stamp)
            late = {f.d for f in fill.fills if f.reason == REASON_REREAD}
            no_gap = late | {f.d for f in fill.fills if f.reason == REASON_SESSION}
            if force_refresh and allow_live:  # a cached answer is not a new one
                record_vendor_reads(
                    conn,
                    sid,
                    plan.settled,
                    tenant_id=tenant_id,
                    recorded_at=stamp,
                    scales=tonight.answer_scale,
                )
            conn.commit()
            report_ranges(reporter, ranges)
            report_held(reporter, tonight.outcome, ticker)
            results.append(
                BenchmarkResult(
                    ticker,
                    sid,
                    appended,
                    bars_restated=restated,
                    bars_withheld=plan.withheld,
                    bars_closed_day=plan.closed_day,
                    filled_dates=tuple(d for d in fill.dates if d not in no_gap),
                    fill_error=fill_error,
                    why=why,
                    reread=REREAD_FILLED if late else reread,
                    session=tonight.outcome,
                    ingest_skips=skips.rows(),
                )
            )
        except Exception as e:  # noqa: BLE001  # quiet: its result carries the error
            conn.rollback()
            why = WHY_STORE_FAILED if pulled else WHY_PULL_FAILED
            missed = reread_skipped(conn, sid, files, tenant_id=tenant_id)
            conn.rollback()  # end the read
            report_ranges(reporter, ranges)
            results.append(
                BenchmarkResult(
                    ticker, sid, 0, str(e), why=why, reread=missed, ingest_skips=skips.rows()
                )
            )
        finally:
            lock.release()  # AFTER this benchmark's commit / rollback — never before its writes land
    return results


def _report(results: list[BenchmarkResult]) -> int:
    """Print a per-benchmark summary; return the number that errored (the process exit signal). The
    restated / withheld counts ride only when nonzero (loudness marks the exception)."""
    errored = [r for r in results if r.error]
    for r in results:
        tail = f"   ERROR: {r.error}" if r.error else ""
        rs = f", {r.bars_restated} RESTATED (vendor revised)" if r.bars_restated else ""
        wh = f", {r.bars_withheld} unsettled bar(s) withheld" if r.bars_withheld else ""
        cd = (
            f", {r.bars_closed_day} bar(s) dated a day with no session not stored"
            if r.bars_closed_day
            else ""
        )
        print(f"  {r.ticker}: +{r.bars_appended} bars (recorded now){rs}{wh}{cd}{tail}")
        for s in r.ingest_skips:
            print(s.line())
    total = sum(r.bars_appended for r in results)
    print(f"done: {len(results)} benchmarks, +{total} price bars, {len(errored)} errored")
    return len(errored)


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(
        description="One-shot pull of SPY + IWM EOD bars into fact_price_eod for the RS column "
        "(Signals §2.1) — incremental, settled bars only, every version stamped recorded_at = now."
    )
    p.add_argument(
        "--no-live",
        action="store_true",
        help="cache-only (no network); else live (needs ALPHADECK_USER_AGENT)",
    )
    p.add_argument(
        "--force-refresh",
        action="store_true",
        help="re-pull live + overwrite the cache (bypass a stale cache hit)",
    )
    p.add_argument(
        "--range",
        default=DEFAULT_RANGE,
        help=f"Yahoo history range to pull (default {DEFAULT_RANGE}); e.g. 2y, 5y, 10y, max",
    )
    args = p.parse_args(argv)

    conn = connect()
    try:
        # stamped now like every other writer: a backdated stamp would claim a close was known
        # before its session settled
        results = ingest_benchmarks(
            conn,
            allow_live=not args.no_live,
            force_refresh=args.force_refresh,
            range_=args.range,
        )
    finally:
        conn.close()
    if _report(results):
        raise SystemExit(1)  # surface partial failure to a wrapper, non-silently


if __name__ == "__main__":
    main()
