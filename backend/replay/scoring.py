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
    """Realized EOD bars from the same frozen Parquet mirror, read FORWARD (no asof/known_at bound) —
    the latest version per ``(security_id, d)`` (a price correction's final value; harmless on the seed,
    which has none). Used only by the scorer and the null models, never the replay loop.

    **THE TAPE MEMO (M1).** Each security's whole tape is read ONCE and every read below is a slice of it.
    This is B5a's finding applied to the scoring side, and the arithmetic is the reason. A null draw costs
    one priced window for the name plus ONE PER BASKET MEMBER for its benchmark, and the timing null
    varies the entry date on every draw — so ``_BasketBenchmark``'s ``(thesis, entry, exit)`` memo, which
    exists and looks like it should help, MISSES ON EVERY DRAW. Per episode that is ``2·K·M + 4K + 2M``
    queries (K draws, basket size M): at K=5 on a 196-name basket, about 2,374 queries FOR ONE EPISODE.
    The cost is query COUNT, not query complexity — MEASURED on a two-week run, the nulls took 658 s at
    K=5 against seconds of scoring. Memoized, a whole pass costs ONE query per security touched.

    **WHY SLICING A CACHED TAPE IS EXACTLY THE UNCACHED READ.** The dedup is
    ``QUALIFY ROW_NUMBER() OVER (PARTITION BY security_id, d ...)`` — partitioned BY DATE, so which
    version of a bar wins does not depend on which other dates are in the result set. Dedup-then-slice and
    slice-then-dedup therefore return identical rows, and a date filter commutes with the whole query. A
    byte-identity test pins that against the un-memoized reader rather than leaving it as an argument.

    **THE CACHE IS KEYED ON THE SECURITY ALONE, AND MUST STAY THAT WAY.** It is tempting to add an as-of
    or ``known_at`` key by analogy with the PIT's memo (``db.bitemporal``, ``replay.pit``), where such a
    key is mandatory. Here it would be WRONG and would quietly break the scorer: this reader is
    deliberately forward-unbounded and time-capless — that is the whole distinction between it and
    ``ReplayPointInTimeData``, and it is what lets the scorer read past the as-of while no path exists by
    which forward data can reach an as-of call. There is no time key to get wrong because there is no time
    bound. ``tenant_id`` is fixed at construction, so a cache entry cannot cross a tenant either. The price
    tape is DATA (``domain.scopes``): callers pass the data tenant (``DATA_TENANT_ID``).

    **MEMORY.** One ``_Bar`` per row: about 104 B for the tuple, 32 B for the date, 24 B per NON-NULL
    float (``None`` is a singleton and costs nothing, and this tape is largely close-only). Roughly
    150-260 B per bar, so a pass touching 740 securities with about 1,250 bars each holds
    **140-240 MB** (PROPOSED — that is the arithmetic, not a measurement; the year run peaked around 2 GB
    for comparison). It is PER PROCESS, which is one reason a pool over the nulls is the second lever and
    not the first. Only securities actually touched are cached, and the reader is built once per batch
    run, never per request.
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
        """This security's whole deduped tape, read ONCE. Null-CLOSE rows are skipped (a bar with no
        close cannot price anything); the other OHLCV columns stay nullable per-column — a close-only
        free-EOD bar surfaces ``None``, never an invented number. No asof/known_at bound, copying THIS
        side's shape rather than the Postgres twin's double cap (the two readers are duck-typed peers,
        not a harmonized pair — see ``scoreboard/prices.py``).

        A bar dated an NYSE full-day closure is skipped (F5, the same rule as ``signals.base.window_prices``
        and the Postgres twin): the vendor's flat OTC carries on Labor Day 2026 are no session, so no entry,
        horizon or exit bar is ever one. Nothing is deleted from the mirror."""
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
        """The date of this name's LAST available bar at or after ``on_or_after`` — where its price
        tape ends, as this reader can see it. ``None`` when the tape holds no such bar.

        Built on ``_window`` (this side's memoized reader since M1), so it inherits THIS reader's shape
        unchanged: forward-unbounded, no asof/known_at cap, because the scoring reader is deliberately so.
        The Postgres twin's version is built on ITS ``_closes`` and keeps that side's double cap for the
        same reason. Deriving each from its own side's existing reader is what keeps the two from being
        harmonized by accident — an ``ORDER BY d DESC LIMIT 1`` hand-written here is precisely where a cap
        gets forgotten, and a forgotten cap would let a bar past the as-of prove that a horizon was
        covered (invariant #1)."""
        rows = self._window(security_id, on_or_after, None)
        return rows[-1].d if rows else None

    def market_tape_edge(self, security_id: UUID) -> date | None:
        """The latest bar date anywhere in this tenant's mirror — the ``truncated`` rule's second leg
        ("the market has printed past this horizon"). Forward-unbounded and uncapped, copying THIS
        side's shape (the Postgres twin applies its own double cap); resolved once and cached, since
        the scoring reader is built once per replay run rather than per thesis.

        ``security_id`` is unused — this reader is tenant-scoped — and taken only to keep the method
        the same shape as the routed peer's, which does need it to pick a tenant."""
        if self._market_edge is None:
            # a bar dated an NYSE closure never proves the market printed (F5, like ``_tape``)
            rows = self.con.execute(
                "SELECT max(d) FROM fact_price_eod WHERE tenant_id = ? AND close IS NOT NULL "
                "AND NOT list_contains(?, d)",
                [str(self.tenant_id), list(NYSE_CLOSURES)],
            ).fetchone()
            self._market_edge = rows[0] if rows else None
        return self._market_edge


@dataclass(frozen=True)
class WindowScore:
    """One priced window: where it entered, where it left, and what it returned.

    The ONE place a forward return is computed, so a null draw and a real arm episode cannot drift apart.
    That matters more than it looks: a null model whose arithmetic differs from the thing it is a null FOR
    measures the difference between two scorers, not between a decision and chance."""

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

    The exit is the last bar INSIDE the window, never the last bar anywhere <= ``exit_date`` -- a read
    unbounded below once paired a LATER entry with an EARLIER exit and measured a real move backwards
    (see ``score_episode``). An empty window has no exit to report, and ``None`` is the honest answer
    rather than a signed number.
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
    """The ``(date, price)`` of the window's extreme on ONE OHLCV column — **all-or-nothing**: a single
    bar missing that column returns ``(None, None)``, never a max over the bars that happen to carry it.

    The field answers *"what is the most extreme price this actually traded at during the window?"* If one
    bar's extremes are unknown, the true extreme could be INSIDE that bar, so an extreme over the rest is
    not conservative — it is wrong, and silently so (#6). A wick field therefore never falls back to the
    close. On ``close`` the check is vacuous (the reader skips null-close rows), so ``trough_return`` is
    available exactly whenever ``peak_return`` is. ``max``/``min`` keep the FIRST bar on a tie, as the
    close-only peak always did."""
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
    """Score one arm episode over its OWN hold horizon ``[arm_date, exit_by]`` on realized closes. The exit
    is the system's own ``exit_by`` (the honest yardstick); if it runs past the data, the return is measured
    to the last bar IN THAT WINDOW and ``truncated`` says the horizon outran the name's tape.
    ``warm_return`` (from the warm date) feeds the edge-preservation metric; ``peak_*`` feed the
    exit-by-vs-rollover metric.

    The window is read ONCE as full OHLCV bars, which serves five things off one query: the close-based
    excursion pair (``peak_*`` MFE / ``trough_*`` MAE), the wick-based pair (``intraday_high_*`` /
    ``intraday_low_*``) and the ``path`` the ledger's sparkline draws. Excursions and path are DESCRIPTIVE
    — nothing in ``replay.metrics`` reads them, so adding them moves no metric."""
    out = _base_outcome(ep)
    sid = ep.security_id
    entry = realized.first_close_on_or_after(sid, ep.arm_date)
    if entry is None or ep.exit_by is None:
        return out.model_copy(update={"insufficient_prices": True})
    _, entry_close = entry

    # ONE OHLC read over the scored window, replacing the close-only ``closes_between``: the same rows,
    # the same query count, four more columns. The window list IS the sparkline's path — the two are the
    # same read, not two reads that happen to agree.
    #
    # It is ALSO the EXIT. The exit is the last bar OF THE SCORED WINDOW, never (as it was) the last bar
    # anywhere <= exit_by — a read unbounded BELOW. The two are identical whenever the window holds a bar;
    # they diverge only when the last bar <= exit_by PRECEDES arm_date, and there the old read paired a
    # LATER entry with an EARLIER exit and measured the return backwards in time. That is not theoretical:
    # two episodes on the record arm on a Sunday with exit_by the SAME Sunday (market_today() does no
    # weekend skip by design, so a Sunday backfill records a Sunday as-of), so the entry read Monday's
    # close and the exit read the preceding Friday's — -4.33% and +3.32%, the negation of a real move,
    # one of them inside the live metrics. Taking the exit from the window makes that impossible by
    # construction, and an empty window then has no exit to report: insufficient_prices is the honest
    # answer, not a signed number (the render sites label a MATURED empty window for what it is).
    window = realized.bars_between(sid, ep.arm_date, ep.exit_by)
    if not window or entry_close <= 0:
        return out.model_copy(update={"entry_close": entry_close, "insufficient_prices": True})
    exit_date, exit_close = window[-1]["d"], window[-1]["close"]
    peak_date, peak_close = _extreme(window, "close", max)
    trough_date, trough_close = _extreme(window, "close", min)
    high_date, high_px = _extreme(window, "high", max)
    low_date, low_px = _extreme(window, "low", min)

    # The de-arm's place on the path, composed HERE so the FE never re-derives it from a date list it
    # does not receive (the ``ingest_note`` / ``dearm_detail`` precedent: one authority for the answer).
    # ``None`` when the de-arm fell OUTSIDE the scored window — the run outlived its own horizon — which
    # reads as "no marker", never as "never de-armed"; the copy at the render site says which.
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

    # ``truncated`` asks the TAPE, not the calendar: does this name's price series end before the
    # horizon the return claims to measure? It used to be `exit_date < exit_by`, which collapsed four
    # unrelated situations into one flag — still running (structural: an immature episode's window is
    # capped at the asof, so it is ALWAYS true and says nothing `matured == false` did not); exit_by on
    # a Saturday, Sunday or market holiday (nothing missed, and no later bar will ever exist); a dead
    # tape (the one case worth acting on); and a stale per-name ingest, which it could not see at all.
    # On the measured record it fired on 91% of episodes and every one of the matured fires was a
    # weekend or Labor Day: never once for the reason its own docstring gave.
    #
    # One condition now: the horizon extends past the end of the tape. That answers the trading-day
    # question WITHOUT a calendar — a Sunday exit_by in the past sits before a live name's tape edge,
    # so nothing was missed; a holiday resolves identically with no holiday table to rot; and a
    # delisted name's edge sits before its horizon, which is the flag doing its actual job. Immature
    # episodes stay true (the asof caps the tape edge too), which is load-bearing: `moveNote`,
    # `peakTimingPhrase` and the chart's "last bar" marker all anchor their phrasing on it.
    #
    # A missing edge means no tape at all on or after the arm — unreachable here (the window is
    # non-empty) but read as "the tape does not cover it" rather than silently as "covered".
    #
    edge = realized.tape_edge(sid, ep.arm_date)
    truncated = edge is None or ep.exit_by > edge

    # ``tape_behind_market`` adds the SECOND leg, and it is a separate field rather than a narrowing
    # of ``truncated`` on purpose. It reads as one sentence: the market has printed PAST this
    # horizon, and this name's tape still has not reached it.
    #
    #     tape_behind_market = exit_by > tape_edge(name)  AND  exit_by < tape_edge(market)
    #
    # It exists because the first leg alone, once a row is MATURED, is true of two situations that
    # are not a starved name. (1) An episode maturing TODAY: today's close does not exist until
    # after the bell, so every same-day maturity is momentarily "short of its horizon" on a
    # perfectly healthy feed — a transient that would flicker for part of every day and cost the
    # badge its credibility, which is exactly how the old rule died. (2) A globally stalled feed
    # (a frozen cron, a dev stack with the cron off): when the WHOLE tape is behind, no single name
    # is starved, and that alarm belongs to the record-freshness line rather than to 200 individual
    # rows. The market's own last bar separates both from a name that is genuinely behind — still
    # asking the data, never a schedule, so there is no calendar anywhere in this.
    #
    # Why the two are NOT merged: ``truncated`` answers "did the measurement reach the horizon?",
    # and on a RUNNING episode the honest answer is no — it is measured to the last bar <= asof.
    # The market leg is false for every running episode by construction (market_edge <= asof <
    # exit_by), so folding it in would silence them all, and three sites read that field precisely
    # to phrase a running episode honestly: ``moveNote`` ("measured to the last bar <= as-of"),
    # ``peakTimingPhrase`` ("last bar Nd after the peak" vs the false "horizon closed Nd after"),
    # and the chart's exit marker ("last bar" vs "exit"). The field states the fact; this field
    # states whether the fact is worth shouting about. (MEASURED: merging them turned
    # ``test_asof_cap_no_future_leak`` red — a running episode must stay truncated.)
    #
    # Degradation: an unknown market edge cannot establish that the horizon was printed past, so it
    # suppresses rather than fires — the conservative direction for a mark whose job is to caveat a
    # number. Unreachable on the live path: a non-empty window implies a non-empty tape.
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
