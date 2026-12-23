"""Fetch the pass's fund share counts ahead, on one background thread.

Gated by ``Settings.nightly_fund_shares_ahead``.

The Massive.com source paces its live requests; the wait overlaps the pass. The thread never touches
the database. The wrapping ``fund_source`` serves the first read of a prefetched ticker from its
future (the snapshot, or the same exception re-raised); every other read goes to the real source,
never while that ticker's prefetch is in flight. Fail-open on a planning or executor fault.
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
    """The distinct tickers the fund-shares leg applies to, in walk order (thesis order, then basket
    order), skipping theses in ``skip``. Reads each member's master row under the DATA tenant, as
    the leg does. It skips the onboarding plan, which mutates state. The caller ends the read's
    transaction."""
    wanted: list[tuple[UUID, ...]] = []
    for thesis in theses:
        if thesis.id in skip:
            continue  # quiet: its call for tonight already stands, so the pass does not ingest it
        wanted.append(tuple(m.security_id for m in thesis.basket if m.security_id is not None))
    secs = master.get_many(conn, {sid for ids in wanted for sid in ids}, tenant_id=DATA_TENANT_ID)
    out: list[str] = []
    seen: set[str] = set()
    for ids in wanted:
        for sid in ids:
            sec = secs.get(sid)
            if sec is None or not fund_shares_applies(sec) or sec.ticker in seen:
                continue  # quiet: not a tracked fund, or already planned; the ingest reports a member the master lacks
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
        except Exception as exc:  # noqa: BLE001  # quiet: handed to the leg, which records it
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
        except (CancelledError, Exception) as exc:  # noqa: BLE001  # quiet: the leg reads in line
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
    except Exception as exc:  # noqa: BLE001  # quiet: every ticker is then read in line
        print(f"  warn: fund-shares fetch-ahead not planned ({type(exc).__name__}: {exc})")
        return None
    finally:
        conn.rollback()  # end the read transaction; the loop opens its own work
    if not tickers:
        return None
    try:
        return FundSharesAhead(default_fund_source(), tickers, force_refresh=force_refresh)
    except Exception as exc:  # noqa: BLE001  # quiet: every ticker is then read in line
        print(f"  warn: fund-shares fetch-ahead not started ({type(exc).__name__}: {exc})")
        return None
