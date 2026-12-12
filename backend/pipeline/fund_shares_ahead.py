"""Fetch the pass's fund share counts AHEAD, on one background thread (``Settings.nightly_fund_shares_ahead``).

WHY. With a Massive.com key the fund-shares source paces its live requests one per 13 s (``ingest.funds.polygon``,
``_MIN_INTERVAL_S``, a free-tier limit). MEASURED on prod: 154 s a night in the fund-shares leg, 145 s of it the
writer thread asleep on that spacing for 34 requests. The spacing stays; the sleeping now overlaps the rest of the
pass instead of blocking the writer.

WHAT. Before the per-thesis loop, ``run_daily`` plans the distinct tickers of the ETF members the leg applies to
(``fund_shares_applies``), in walk order (thesis order, then basket order), skipping the catch-up's skipped
theses. ONE thread then calls the real source's ``get_snapshot(ticker, allow_live=True, force_refresh=...)`` for
each, in that order, and keeps the outcome: the snapshot (possibly ``None``) or the exception object. The thread
never touches the database. ``ingest_thesis`` gets a wrapping ``fund_source``: the FIRST read of a ticker, with
the flags that were prefetched, waits for that ticker's future and returns its snapshot or re-raises the SAME
exception object, so the leg records the same ``fund_shares: {e}`` text; every other read (a later read of the
same ticker, a ticker with no future, other flags, a cancelled or broken future) goes to the real source in
line, exactly as before. The ``ReplayingPrices`` shape of ``pipeline/fetch_ahead.py``. Nothing stored changes:
the same source, the same flags, the same sample, whose date is still the queried market date (Massive.com
stamps ``market_today()`` at call time; the scrapers stamp the page's own date).

NO OVERLAP. The source's cache-file writes are not atomic, so an in-line read of a ticker never runs while that
ticker's prefetch is in flight: the writer waits for the future first, and a later read happens only after it.

SHUTDOWN. ``close`` cancels futures not started and waits for the one in flight; that wait is bounded by the HTTP
timeout and, on a 429, the source's own 61 s retry wait. No thread outlives ``run_daily``.

METERING. The job runs under ``pass_timings.in_worker`` and the wrapper ``absorb``s its child meter when it takes
a result, so the thread's seconds land in ``concurrent_s`` under ``fund_shares`` and its request counts under
``fund_shares``, as ``FetchAhead.take`` does. The writer's wait on a future is the ``fund_shares`` leg's own
(exclusive) time: the leg is already timed.

ACCEPTED DIFFERENCES (docs/FEED_LOOP.md, "Fetch fund share counts ahead"):
- the composite source's warning line ("fund-shares Massive.com leg failed") prints from the background thread,
  so it can appear under another thesis's section of the pass log, and for a ticker nobody ends up consuming;
- the Massive.com limiter (``polygon.LIMITER``) is shared with the pass's other Massive.com reads (split
  reference, gap fill, reference reads): one of those can wait one extra 13 s slot behind this thread;
- a prefetched ticker no walk consumes (an onboarding-deferred ETF, a thesis whose ingest raised) costs one
  request;
- a fund is sampled near the start of the pass rather than when its thesis is reached; the date is still the
  queried market date.

FAIL-OPEN. A planning fault or an executor that cannot start leaves ``run_daily`` exactly as without the feature.
"""

from __future__ import annotations

import threading
from collections.abc import Collection, Iterable
from concurrent.futures import CancelledError, Future, ThreadPoolExecutor
from typing import Any
from uuid import UUID

import psycopg

from domain.scopes import DATA_TENANT_ID
from domain.thesis import Thesis
from ingest.funds.ingest_security import fund_shares_applies
from ingest.funds.source import FundSharesSource, default_fund_source
from pipeline import pass_timings
from pipeline.pass_timings import timed
from securities import master

THREAD_PREFIX = "fund-shares-ahead"

# one prefetch's outcome: ("ok", snapshot-or-None) or ("err", the exception object)
_Outcome = tuple[str, Any]


def plan_tickers(
    conn: psycopg.Connection, theses: Iterable[Thesis], *, skip: Collection[UUID] = ()
) -> list[str]:
    """The distinct tickers the fund-shares leg applies to, in walk order (thesis order, then basket order),
    skipping theses in ``skip`` (the catch-up's on-time set). Reads each member's master row under the DATA
    tenant, the way the leg resolves it. Does NOT consult the onboarding plan (it mutates state: a deferred
    ETF just costs one unused request) nor the walk memo. The caller ends the read's transaction."""
    wanted: list[tuple[UUID, ...]] = []
    for thesis in theses:
        if thesis.id in skip:
            continue
        wanted.append(tuple(m.security_id for m in thesis.basket if m.security_id is not None))
    secs = master.get_many(conn, {sid for ids in wanted for sid in ids}, tenant_id=DATA_TENANT_ID)
    out: list[str] = []
    seen: set[str] = set()
    for ids in wanted:
        for sid in ids:
            sec = secs.get(sid)
            if sec is None or not fund_shares_applies(sec) or sec.ticker in seen:
                continue
            seen.add(sec.ticker)
            out.append(sec.ticker)
    return out


class FundSharesAhead:
    """One background thread fetching ``tickers`` in order; ``source`` is the wrapper ``ingest_thesis`` reads."""

    def __init__(self, inner: FundSharesSource, tickers: list[str], *, force_refresh: bool) -> None:
        self._inner = inner
        self._force_refresh = force_refresh
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix=THREAD_PREFIX)
        # decided HERE, in the writer's context: a job runs under a child meter only on a metered pass
        self._job = pass_timings.in_worker(self._run)
        self._lock = threading.Lock()
        self._futures: dict[str, Future] = {}
        try:
            for ticker in tickers:
                self._futures[ticker] = self._pool.submit(self._job, ticker)
        except Exception:
            self.close()
            raise
        self.source = _AheadSource(inner, self)

    def _run(self, ticker: str) -> _Outcome:
        """The worker's read: the real source, flags exactly as the leg passes them. Never raises (the
        exception rides back as the outcome, so the child meter survives)."""
        try:
            fn = timed("fund_shares")(self._inner.get_snapshot)
            return ("ok", fn(ticker, allow_live=True, force_refresh=self._force_refresh))
        except Exception as exc:  # noqa: BLE001 — handed to the leg, which records it
            return ("err", exc)

    def take(self, ticker: str, allow_live: bool, force_refresh: bool) -> _Outcome | None:
        """The first read's outcome for ``ticker`` (waiting for the future), else ``None`` = read in line."""
        if not allow_live or force_refresh != self._force_refresh:
            return None  # not what was prefetched: leave the future for a matching read
        with self._lock:
            fut = self._futures.pop(ticker, None)
        if fut is None:
            return None
        try:
            outcome, child = fut.result()
        except (CancelledError, Exception) as exc:  # noqa: BLE001 — machinery fault: read in line
            print(
                f"  warn: {ticker} fund-shares fetch-ahead failed ({type(exc).__name__}) — read in line"
            )
            return None
        pass_timings.absorb(child)
        return outcome

    def close(self) -> None:
        """Cancel what has not started and wait for the one in flight (bounded by the HTTP timeout and, on a
        429, the source's own 61 s retry wait), so no thread outlives ``run_daily``."""
        with self._lock:
            for fut in self._futures.values():
                fut.cancel()
            self._futures.clear()
        self._pool.shutdown(wait=True, cancel_futures=True)


class _AheadSource:
    """The fund source as the leg sees it: the first read of a prefetched ticker returns (or raises) the
    prefetch's outcome; anything else goes to the real source unchanged."""

    def __init__(self, inner: FundSharesSource, ahead: FundSharesAhead) -> None:
        self._inner = inner
        self._ahead = ahead

    def get_snapshot(
        self, ticker: str, *, allow_live: bool = False, force_refresh: bool = False
    ) -> dict | None:
        found = self._ahead.take(ticker, allow_live, force_refresh)
        if found is None:
            return self._inner.get_snapshot(
                ticker, allow_live=allow_live, force_refresh=force_refresh
            )
        kind, value = found
        if kind == "err":
            raise value  # the SAME exception object: the leg records the same text
        return value

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


def start(
    conn: psycopg.Connection,
    theses: Iterable[Thesis],
    *,
    skip: Collection[UUID],
    force_refresh: bool,
) -> FundSharesAhead | None:
    """Plan and start the prefetch for a live pass; ``None`` when there is nothing to fetch or anything about
    the plan failed (fail-open: the pass runs as without the feature). Ends the planning read's transaction.
    """
    try:
        tickers = plan_tickers(conn, theses, skip=skip)
    except Exception as exc:  # noqa: BLE001 — a planning fault never costs the pass
        print(f"  warn: fund-shares fetch-ahead not planned ({type(exc).__name__}: {exc})")
        return None
    finally:
        conn.rollback()  # end the read transaction; the loop opens its own work
    if not tickers:
        return None
    try:
        return FundSharesAhead(default_fund_source(), tickers, force_refresh=force_refresh)
    except Exception as exc:  # noqa: BLE001
        print(f"  warn: fund-shares fetch-ahead not started ({type(exc).__name__}: {exc})")
        return None
