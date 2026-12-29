from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Iterable
from datetime import date, datetime
from typing import Any, NamedTuple
from uuid import UUID

import psycopg

from db.clock import db_now  # the ONE-CLOCK rule; see that module for why
from domain.trading_days import NYSE_CLOSURES, closure_name


class _Bar(NamedTuple):
    """One deduped, non-holiday, non-null-close bar held in the per-security tape cache."""

    d: date
    open: float | None
    high: float | None
    low: float | None
    close: float
    volume: float | None


# A bar dated an NYSE full-day closure is never a scoring bar: a vendor may store flat carries on a
# holiday when there was no session. Every read below skips one, the same rule as the DuckDB twin
# (``replay.scoring.RealizedPrices``). Nothing is deleted.


def _f(x: Any) -> float | None:
    """Coerce a nullable numeric column (psycopg returns ``Decimal``/``None``) to ``float``/``None``."""
    return float(x) if x is not None else None


def market_tape_edge(
    conn: psycopg.Connection,
    *,
    tenant_id: UUID,
    cap: date,
    known_at: datetime | None = None,
) -> date | None:
    """The latest bar date anywhere in this tenant's tape, under the same double cap as every read
    here (``d <= cap``, ``recorded_at <= known_at``, null closes and closures skipped). ``None``
    when the tenant has no priced bar. It costs a table scan, so resolve it once per tenant per
    request and thread it into the readers.
    """
    with conn.cursor() as cur:
        cur.execute(
            "SELECT max(d) AS edge FROM fact_price_eod "
            "WHERE tenant_id = %s AND d <= %s AND recorded_at <= %s AND close IS NOT NULL "
            "AND d <> ALL(%s)",  # a closure-dated bar never proves the market printed
            [
                tenant_id,
                cap,
                known_at or db_now(conn),
                list(NYSE_CLOSURES),
            ],  # the clock that STAMPS recorded_at
        )
        row = cur.fetchone()
    return row["edge"] if row else None


# The Postgres twin of ``replay.scoring.RealizedPrices`` — the same six-read surface
# ``score_episode`` duck-types against, but over the live SoR and CAPPED at the request asof
# (``d <= cap``): the Scoreboard reads realized closes only up to the day it is asked about, so a
# scrubbed-back asof can never see a later bar (no-lookahead, applied to a forward reader) and an
# in-flight episode's return naturally runs to the last bar <= asof (``truncated`` rides the Outcome).
# ``known_at`` caps the transaction axis (a re-versioned bar: the latest version recorded by then
# wins — the same ``recorded_at DESC, id DESC`` tiebreak as ``db.bitemporal._as_of``).


class PgRealizedPrices:
    """Realized EOD closes from ``fact_price_eod`` up to ``cap``: the latest version per
    ``(security_id, d)`` recorded by ``known_at``, null closes and NYSE closures skipped. Each
    security's tape is cached on first touch; ``prefetch`` loads many in one query.
    """

    def __init__(
        self,
        conn: psycopg.Connection,
        *,
        tenant_id: UUID,
        cap: date,
        known_at: datetime | None = None,
        market_edge: date | None = None,
    ) -> None:
        self.conn = conn
        self.tenant_id = tenant_id
        self.cap = cap
        # Pinned ONCE, from the clock that stamps ``recorded_at`` (see ``db_now``) — so every method of
        # this reader answers against one transaction-axis bound, and that bound can never sit in the
        # database's past because a host clock drifted.
        self.known_at = known_at or db_now(conn)
        # The request-level market edge, threaded in by the caller that already resolved it once for
        # this tenant. ``None`` means "not supplied" and this reader resolves (and caches) its own on
        # first use — which is the standalone / replay / test path, never the hot one.
        self._market_edge = market_edge
        self._market_edge_loaded = market_edge is not None
        self._tapes: dict[UUID, list[_Bar]] = {}
        self._dates: dict[UUID, list[date]] = {}

    def prefetch(self, security_ids: Iterable[UUID]) -> None:
        """Load the capped, deduped tapes for ``security_ids`` not yet cached, in one query; a
        security with no bars is cached empty. Null closes are skipped after the dedup, not in SQL,
        so a later null-close restatement still supersedes an earlier bar.
        """
        missing = list({sid for sid in security_ids if sid not in self._tapes})
        if not missing:
            return
        for sid in missing:
            self._tapes[sid] = []
            self._dates[sid] = []
        with self.conn.cursor() as cur:
            cur.execute(
                "SELECT DISTINCT ON (security_id, d) "
                "security_id, d, open, high, low, close, volume "
                "FROM fact_price_eod "
                "WHERE tenant_id = %s AND security_id = ANY(%s) "
                "AND d <= %s AND recorded_at <= %s "
                "ORDER BY security_id, d, recorded_at DESC, id DESC",
                [self.tenant_id, missing, self.cap, self.known_at],
            )
            rows = cur.fetchall()
        for r in rows:
            if r["close"] is None or closure_name(r["d"]) is not None:  # no holiday bar
                continue  # quiet: no close, or a bar dated a market holiday
            sid = r["security_id"]
            d = r["d"]
            self._tapes[sid].append(
                _Bar(
                    d=d,
                    open=_f(r["open"]),
                    high=_f(r["high"]),
                    low=_f(r["low"]),
                    close=float(r["close"]),
                    volume=_f(r["volume"]),
                )
            )
            self._dates[sid].append(d)

    def _tape(self, security_id: UUID) -> tuple[list[_Bar], list[date]]:
        if security_id not in self._tapes:
            self.prefetch([security_id])
        return self._tapes[security_id], self._dates[security_id]

    def first_close_on_or_after(self, security_id: UUID, d: date) -> tuple[date, float] | None:
        tape, dates = self._tape(security_id)
        i = bisect_left(dates, d)
        return (tape[i].d, tape[i].close) if i < len(tape) else None

    def last_close_through(self, security_id: UUID, through: date) -> tuple[date, float] | None:
        tape, dates = self._tape(security_id)
        j = bisect_right(dates, through)
        return (tape[j - 1].d, tape[j - 1].close) if j > 0 else None

    def closes_between(self, security_id: UUID, start: date, end: date) -> list[tuple[date, float]]:
        tape, dates = self._tape(security_id)
        i = bisect_left(dates, start)
        j = bisect_right(dates, end)
        return [(b.d, b.close) for b in tape[i:j]]

    def bars_between(self, security_id: UUID, start: date, end: date) -> list[dict]:
        """Capped OHLCV bars over ``[start, end]``, from the same tape as ``closes_between``."""
        tape, dates = self._tape(security_id)
        i = bisect_left(dates, start)
        j = bisect_right(dates, end)
        return [
            {
                "d": b.d,
                "open": b.open,
                "high": b.high,
                "low": b.low,
                "close": b.close,
                "volume": b.volume,
            }
            for b in tape[i:j]
        ]

    def tape_edge(self, security_id: UUID, on_or_after: date) -> date | None:
        """The date of this name's last bar, when one exists at or after ``on_or_after``; else
        ``None``. It inherits this reader's cap, which the scorer relies on: a bar past the cap must
        never count as covering a horizon (invariant #1)."""
        tape, dates = self._tape(security_id)
        i = bisect_left(dates, on_or_after)
        return tape[-1].d if i < len(tape) else None

    def market_tape_edge(self, security_id: UUID) -> date | None:
        """The latest bar date anywhere in this tenant's tape (``market_tape_edge``): the value
        given at construction, else resolved once and cached. ``security_id`` is unused; it keeps
        the duck-typed price-reader protocol's shape.
        """
        if not self._market_edge_loaded:
            self._market_edge = market_tape_edge(
                self.conn, tenant_id=self.tenant_id, cap=self.cap, known_at=self.known_at
            )
            self._market_edge_loaded = True
        return self._market_edge
