from __future__ import annotations

from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from datetime import date
from typing import TYPE_CHECKING, Any, Callable, NamedTuple
from uuid import UUID

from db.session import DEFAULT_TENANT_ID
from domain.trading_days import NYSE_CLOSURES, closure_name
from replay.schema import Episode, Outcome

if TYPE_CHECKING:  # duckdb is the optional .[replay] extra, annotation-only in this module — the
    import duckdb  # live Scoreboard imports the scorer in the lean prod image (no duckdb installed).

# The SCORING pass. RealizedPrices is a FORWARD-windowed reader with NO as-of / known_at cap — the
# deliberate opposite of ReplayPointInTimeData (which is as-of-capped). It is the ONLY reader the scorer
# uses, and the scorer takes NO pit, so forward data can never reach an as-of call (the lookahead boundary).
# This module MUST NOT import replay.pit (an import-graph test enforces it).


def _f(x: Any) -> float | None:
    """Coerce a nullable numeric OHLCV column to ``float``/``None`` (the twin of ``scoreboard.prices._f``)."""
    return float(x) if x is not None else None


class _Bar(NamedTuple):
    """One deduped bar off the mirror, as the tape memo holds it."""

    d: date
    open: float | None
    high: float | None
    low: float | None
    close: float
    volume: float | None


class RealizedPrices:
    """Realized EOD bars from the mirror, read forward with no asof/known_at cap: the latest version
    per ``(security_id, d)``. Used only by the scorer and the null models, never the replay loop.

    Each security's tape is read once and sliced; the dedup partitions by date, so a slice equals
    the uncached read.
    """

    def __init__(
        self, con: duckdb.DuckDBPyConnection, *, tenant_id: UUID = DEFAULT_TENANT_ID
    ) -> None:
        self.con = con
        self.tenant_id = tenant_id
        self._market_edge: date | None = None  # lazily resolved once; see market_tape_edge
        self._tapes: dict[UUID, list[_Bar]] = {}
        self._dates: dict[UUID, list[date]] = {}  # the parallel key list bisect searches

    def _tape(self, security_id: UUID) -> list[_Bar]:
        """This security's whole deduped tape, read once and uncapped. Rows with no close, or dated
        an NYSE full-day closure, are skipped; the other OHLCV columns stay nullable, never
        invented."""
        tape = self._tapes.get(security_id)
        if tape is None:
            rows = self.con.execute(
                "SELECT d, open, high, low, close, volume FROM fact_price_eod "
                "WHERE tenant_id = ? AND security_id = ? "
                "QUALIFY ROW_NUMBER() OVER "
                "(PARTITION BY security_id, d ORDER BY recorded_at DESC, id DESC) = 1 "
                "ORDER BY d",
                [str(self.tenant_id), str(security_id)],
            ).fetchall()
            tape = [
                _Bar(r[0], _f(r[1]), _f(r[2]), _f(r[3]), float(r[4]), _f(r[5]))
                for r in rows
                if r[4] is not None and closure_name(r[0]) is None
            ]
            self._tapes[security_id] = tape
            self._dates[security_id] = [b.d for b in tape]
        return tape

    def _window(self, security_id: UUID, lo: date | None, hi: date | None) -> list[_Bar]:
        """The bars in ``[lo, hi]``, either end open — a bisect over the cached tape."""
        tape = self._tape(security_id)
        dates = self._dates[security_id]
        i = bisect_left(dates, lo) if lo is not None else 0
        j = bisect_right(dates, hi) if hi is not None else len(tape)
        return tape[i:j]

    def first_close_on_or_after(self, security_id: UUID, d: date) -> tuple[date, float] | None:
        rows = self._window(security_id, d, None)
        return (rows[0].d, rows[0].close) if rows else None

    def last_close_through(self, security_id: UUID, through: date) -> tuple[date, float] | None:
        rows = self._window(security_id, None, through)
        return (rows[-1].d, rows[-1].close) if rows else None

    def closes_between(self, security_id: UUID, start: date, end: date) -> list[tuple[date, float]]:
        return [(b.d, b.close) for b in self._window(security_id, start, end)]

    def bars_between(self, security_id: UUID, start: date, end: date) -> list[dict]:
        """Full OHLCV bars over ``[start, end]`` — the mirroring twin of
        ``scoreboard.prices.PgRealizedPrices.bars_between``, and the ONE read behind the scorer's close
        pair (peak/trough), wick pair (intraday high/low) and sparkline path."""
        return [
            {
                "d": b.d,
                "open": b.open,
                "high": b.high,
                "low": b.low,
                "close": b.close,
                "volume": b.volume,
            }
            for b in self._window(security_id, start, end)
        ]

    def tape_edge(self, security_id: UUID, on_or_after: date) -> date | None:
        """The date of this name's last bar at or after ``on_or_after`` (where its tape ends), or
        ``None``. Built on ``_window`` so it keeps this reader's shape rather than a hand-written
        query that could drift from it."""
        rows = self._window(security_id, on_or_after, None)
        return rows[-1].d if rows else None

    def market_tape_edge(self, security_id: UUID) -> date | None:
        """The latest non-closure bar date anywhere in this tenant's mirror, resolved once and
        cached. ``security_id`` is unused; it keeps the signature of the Postgres peer, which needs
        it."""
        if self._market_edge is None:
            # a bar dated an NYSE closure never proves the market printed (like ``_tape``)
            rows = self.con.execute(
                "SELECT max(d) FROM fact_price_eod WHERE tenant_id = ? AND close IS NOT NULL "
                "AND NOT list_contains(?, d)",
                [str(self.tenant_id), list(NYSE_CLOSURES)],
            ).fetchone()
            self._market_edge = rows[0] if rows else None
        return self._market_edge


@dataclass(frozen=True)
class WindowScore:
    """One priced window: where it entered, where it left, and what it returned. Null draws price
    through this so their arithmetic matches the episodes they are compared with."""

    entry_date: date
    entry_close: float
    exit_date: date
    exit_close: float
    forward_return: float
    bars: list[dict]


def score_window(
    realized: "RealizedPrices", security_id: UUID, entry_date: date, exit_date: date
) -> WindowScore | None:
    """Price ``[entry_date, exit_date]`` for one name, or ``None`` when the tape cannot support it.

    The exit is the last bar inside the window, never an earlier bar, so an exit can never precede
    the entry. An empty window returns ``None``.
    """
    entry = realized.first_close_on_or_after(security_id, entry_date)
    if entry is None:
        return None
    _, entry_close = entry
    if entry_close <= 0:
        return None
    bars = realized.bars_between(security_id, entry_date, exit_date)
    if not bars:
        return None
    return WindowScore(
        entry_date=entry[0],
        entry_close=entry_close,
        exit_date=bars[-1]["d"],
        exit_close=bars[-1]["close"],
        forward_return=bars[-1]["close"] / entry_close - 1,
        bars=bars,
    )


def _extreme(
    window: list[dict], key: str, pick: Callable[..., dict]
) -> tuple[date | None, float | None]:
    """The ``(date, price)`` of the window's extreme on one OHLCV column, all-or-nothing: one bar
    missing the column gives ``(None, None)``, since the true extreme could sit in that bar. A wick
    never falls back to the close. On a tie the first bar wins."""
    if not window or any(b[key] is None for b in window):
        return (None, None)
    best = pick(window, key=lambda b: b[key])
    return (best["d"], best[key])


def _base_outcome(ep: Episode) -> Outcome:
    return Outcome(
        thesis_id=ep.thesis_id,
        security_id=ep.security_id,
        is_headline=ep.is_headline,
        verdict=ep.verdict,
        entry_grade=ep.entry_grade,
        conviction_grade=ep.conviction_grade,
        confidence=ep.confidence,
        theme_armed=ep.theme_armed,
        close_reason=ep.close_reason,
        arm_date=ep.arm_date,
        exit_by=ep.exit_by,
    )


def score_episode(ep: Episode, realized: RealizedPrices) -> Outcome:
    """Score one arm episode over its own hold horizon ``[arm_date, exit_by]``. The return runs to
    the last bar in that window; ``truncated`` says the horizon outran the name's tape.

    The window is read once as OHLCV bars, giving the exit, the close and wick excursions and the
    ``path``. ``warm_return`` measures from the warm date."""
    out = _base_outcome(ep)
    sid = ep.security_id
    entry = realized.first_close_on_or_after(sid, ep.arm_date)
    if entry is None or ep.exit_by is None:
        return out.model_copy(update={"insufficient_prices": True})
    _, entry_close = entry

    # One OHLCV read over the scored window: it is the sparkline's path and also the exit. The exit
    # is the last bar of the window, never an earlier bar <= exit_by, so an arm on a weekend with
    # exit_by the same day cannot pair a later entry with an earlier exit. An empty window is
    # insufficient_prices, not a signed number.
    window = realized.bars_between(sid, ep.arm_date, ep.exit_by)
    if not window or entry_close <= 0:
        return out.model_copy(update={"entry_close": entry_close, "insufficient_prices": True})
    exit_date, exit_close = window[-1]["d"], window[-1]["close"]
    peak_date, peak_close = _extreme(window, "close", max)
    trough_date, trough_close = _extreme(window, "close", min)
    high_date, high_px = _extreme(window, "high", max)
    low_date, low_px = _extreme(window, "low", min)

    # The de-arm's place on the path, composed here so the frontend never re-derives it. ``None``
    # when the de-arm fell outside the scored window, which reads as "no marker", not "never
    # de-armed".
    dearm_index: int | None = None
    if ep.dearm_date is not None and window and ep.dearm_date <= window[-1]["d"]:
        on_path = [i for i, b in enumerate(window) if b["d"] <= ep.dearm_date]
        dearm_index = on_path[-1] if on_path else None

    warm_close = None
    if ep.warm_date is not None:
        warm = realized.first_close_on_or_after(sid, ep.warm_date)
        warm_close = warm[1] if warm else None

    arm_until_close = None
    if ep.arm_until is not None:
        au = realized.last_close_through(sid, ep.arm_until)
        arm_until_close = au[1] if (au is not None and au[0] >= entry[0]) else None

    # ``truncated`` asks the tape, not the calendar: does this name's price series end before the
    # horizon? A weekend or holiday exit_by in the past sits before a live name's tape edge, so it
    # is not truncated; a delisted name's edge sits before its horizon. A running episode stays true
    # (the asof caps the tape edge too), which the frontend's phrasing relies on. A missing edge
    # reads as "not covered".
    edge = realized.tape_edge(sid, ep.arm_date)
    truncated = edge is None or ep.exit_by > edge

    # ``tape_behind_market``: the market has printed past this horizon and this name's tape has not
    # reached it. The market leg keeps a same-day maturity and a globally stalled feed from flagging
    # every row. It is a separate field because ``truncated`` must stay true for a running episode,
    # which this leg is false for by construction. An unknown market edge suppresses the flag.
    market_edge = realized.market_tape_edge(sid)
    tape_behind_market = truncated and market_edge is not None and ep.exit_by < market_edge

    return out.model_copy(
        update={
            "entry_close": entry_close,
            "exit_close": exit_close,
            "exit_date": exit_date,
            "forward_return": exit_close / entry_close - 1,
            "arm_until_return": (arm_until_close / entry_close - 1) if arm_until_close else None,
            "warm_return": (exit_close / warm_close - 1) if warm_close else None,
            "peak_return": (peak_close / entry_close - 1) if peak_close else None,
            "peak_date": peak_date,
            "trough_return": (trough_close / entry_close - 1) if trough_close else None,
            "trough_date": trough_date,
            "intraday_high_return": (high_px / entry_close - 1) if high_px else None,
            "intraday_high_date": high_date,
            "intraday_low_return": (low_px / entry_close - 1) if low_px else None,
            "intraday_low_date": low_date,
            "path": [b["close"] for b in window],
            "dearm_index": dearm_index,
            "exit_vs_peak_days": (exit_date - peak_date).days if peak_date else None,
            "truncated": truncated,  # the horizon extends past the end of this name's tape
            "tape_behind_market": tape_behind_market,  # ...and the market printed past it anyway
        }
    )


def score_episodes(episodes: list[Episode], realized: RealizedPrices) -> list[Outcome]:
    return [score_episode(ep, realized) for ep in episodes]
