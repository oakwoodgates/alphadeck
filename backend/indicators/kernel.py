"""The indicator math, pure and stdlib only.

**The warm-up rule.** A value at bar t is a pure function of exactly the L bars ending at t. Nothing is
carried from bar to bar: a recursive indicator (EMA, Wilder's average, RSI, ATR, MACD) recomputes each bar's
value from its own window of L bars, seeded with the simple mean of the first p values of that window and run
forward to t. The same L bars therefore give the same float whether the caller passed 100 bars or 10,000,
whatever the chart span, read bound or as-of.

L = p + ceil(SEED_EFOLDS / -ln(1 - alpha)), with Wilder alpha = 1/p and EMA alpha = 2/(p + 1). After that
many recursion steps the seed's weight is (1 - alpha)^(L - p) <= e^-SEED_EFOLDS, so the windowed value sits
within e^-6 of the input range from the classic running recursion. RSI and ATR read a one-bar difference (a
change, a true range), so their window holds one more bar than the recursion: L = 1 + p + ceil(...). MACD's
signal line is an EMA of MACD values, each of which needs the slow EMA's window: L = slow L + signal L - 1.
SMA and Bollinger read exactly p bars with ``math.fsum``; Bollinger uses the population standard deviation.

A slot is ``None`` when fewer than L bars end at it, or when any bar in its window lacks an input the
indicator reads (a missing close, high or low is never filled or guessed).

Rounding happens once, in ``round_values``; every function here returns raw floats.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from typing import TypeVar

# The seed's weight after the recursion steps of one window is at most e^-SEED_EFOLDS. One named value; the
# operator may tune it (plan ruling R2).
SEED_EFOLDS = 6

Value = float | None
T = TypeVar("T")


# --- windows -------------------------------------------------------------------------------------------


def seeded_window(p: int, alpha: float) -> int:
    """Bars a recursion seeded with a p-bar mean needs before its seed weighs at most e^-SEED_EFOLDS."""
    return p + math.ceil(SEED_EFOLDS / -math.log1p(-alpha))


def ema_alpha(p: int) -> float:
    return 2.0 / (p + 1)


def wilder_alpha(p: int) -> float:
    return 1.0 / p


def ema_window(p: int) -> int:
    return seeded_window(p, ema_alpha(p))


def wilder_window(p: int) -> int:
    return seeded_window(p, wilder_alpha(p))


def rsi_window(p: int) -> int:
    """Wilder's window plus the one prior close the first change needs."""
    return 1 + wilder_window(p)


def atr_window(p: int) -> int:
    """Wilder's window plus the one prior close the first true range needs."""
    return 1 + wilder_window(p)


def macd_windows(fast: int, slow: int, signal: int) -> tuple[int, int]:
    """(MACD line window, signal and histogram window)."""
    line = max(ema_window(fast), ema_window(slow))
    return line, line + ema_window(signal) - 1


# --- one window ----------------------------------------------------------------------------------------


def ema_of_window(xs: Sequence[float], p: int) -> float:
    """EMA(p) at the last value of ``xs``: seed with the mean of the first p values, then recurse."""
    alpha = ema_alpha(p)
    e = math.fsum(xs[:p]) / p
    for x in xs[p:]:
        e = alpha * x + (1.0 - alpha) * e
    return e


def wilder_of_window(xs: Sequence[float], p: int) -> float:
    """Wilder's average (alpha = 1/p) at the last value of ``xs``, seeded with the mean of the first p."""
    a = math.fsum(xs[:p]) / p
    for x in xs[p:]:
        a = (a * (p - 1) + x) / p
    return a


def windowed(values: Sequence[T | None], window: int, fn: Callable[[Sequence[T]], object]) -> list:
    """``fn`` over each run of ``window`` values ending at a slot; ``None`` where the run is short or holds
    a ``None``. ``fn`` may itself return ``None`` (a value undefined on that window)."""
    n = len(values)
    out: list = [None] * n
    last_gap = -1  # index of the most recent None at or before t
    for t in range(n):
        if values[t] is None:
            last_gap = t
        start = t - window + 1
        if start < 0 or last_gap >= start:
            continue
        out[t] = fn(values[start : t + 1])  # type: ignore[arg-type]
    return out


# --- indicators ----------------------------------------------------------------------------------------


def sma(closes: Sequence[Value], p: int) -> list[Value]:
    return windowed(closes, p, lambda w: math.fsum(w) / p)


def ema(values: Sequence[Value], p: int) -> list[Value]:
    return windowed(values, ema_window(p), lambda w: ema_of_window(w, p))


def wilder(values: Sequence[Value], p: int) -> list[Value]:
    return windowed(values, wilder_window(p), lambda w: wilder_of_window(w, p))


def _clean_windows(values: Sequence[object | None], window: int):
    """(start, t) for every slot t whose run of ``window`` values ending at t is full and holds no ``None``: the
    same slots ``windowed`` fills."""
    last_gap = -1  # index of the most recent None at or before t
    for t in range(len(values)):
        if values[t] is None:
            last_gap = t
        start = t - window + 1
        if start < 0 or last_gap >= start:
            continue
        yield start, t


def _pairwise(values: Sequence[T | None], fn: Callable[[T, T], float]) -> list[float | None]:
    """``fn(previous, current)`` for each bar after the first, once per series (slot 0 and any slot next to a
    ``None`` stay ``None``). A window reads a slice of these instead of rebuilding them: a clean window holds
    no ``None``, so every pair inside it is the same float the per-window loop computed."""
    out: list[float | None] = [None] * len(values)
    for i in range(1, len(values)):
        prev, cur = values[i - 1], values[i]
        if prev is not None and cur is not None:
            out[i] = fn(prev, cur)
    return out


def _rsi_of_averages(g: float, loss: float) -> float | None:
    if g + loss == 0.0:
        return None  # no change across the window: RSI is 0/0, never a guessed 50
    # Algebraically 100 - 100 / (1 + g/loss), written so an all-gain window reads 100 without dividing by 0.
    return 100.0 * g / (g + loss)


def rsi(closes: Sequence[Value], p: int) -> list[Value]:
    """Wilder's RSI(p). The window of L closes ending at t holds the L - 1 changes ending at t; each change is
    computed once per series and each window averages its own slice of them, seeded and run forward as ever.
    """
    gains = _pairwise(closes, lambda a, b: max(b - a, 0.0))
    losses = _pairwise(closes, lambda a, b: max(a - b, 0.0))
    out: list[Value] = [None] * len(closes)
    for start, t in _clean_windows(closes, rsi_window(p)):
        g = wilder_of_window(gains[start + 1 : t + 1], p)  # type: ignore[arg-type]
        loss = wilder_of_window(losses[start + 1 : t + 1], p)  # type: ignore[arg-type]
        out[t] = _rsi_of_averages(g, loss)
    return out


def _true_range(prev: tuple[float, float, float], cur: tuple[float, float, float]) -> float:
    high, low, _ = cur
    prev_close = prev[2]
    return max(high - low, abs(high - prev_close), abs(low - prev_close))


def atr(
    highs: Sequence[Value], lows: Sequence[Value], closes: Sequence[Value], p: int
) -> list[Value]:
    """Wilder's ATR(p) in price units. A bar missing its high, low or close blanks every window holding it. Each
    true range is computed once per series; each window averages its own slice of them."""
    rows: list[tuple[float, float, float] | None] = [
        (h, lo, c) if h is not None and lo is not None and c is not None else None
        for h, lo, c in zip(highs, lows, closes, strict=True)
    ]
    trs = _pairwise(rows, _true_range)
    out: list[Value] = [None] * len(rows)
    for start, t in _clean_windows(rows, atr_window(p)):
        out[t] = wilder_of_window(trs[start + 1 : t + 1], p)  # type: ignore[arg-type]
    return out


def atr_pct(atr_values: Sequence[Value], closes: Sequence[Value]) -> list[Value]:
    """ATR as a percent of the same bar's close (scale-free)."""
    return [
        a / c * 100.0 if a is not None and c is not None and c > 0 else None
        for a, c in zip(atr_values, closes, strict=True)
    ]


def macd(
    closes: Sequence[Value], fast: int, slow: int, signal: int
) -> tuple[list[Value], list[Value], list[Value]]:
    """(MACD line, signal line, histogram). The line is EMA(fast) - EMA(slow); the signal is EMA(signal) of
    the line, windowed over line values that are each windowed themselves."""
    f = ema(closes, fast)
    s = ema(closes, slow)
    line: list[Value] = [a - b if a is not None and b is not None else None for a, b in zip(f, s)]
    sig = ema(line, signal)
    hist: list[Value] = [
        a - b if a is not None and b is not None else None for a, b in zip(line, sig)
    ]
    return line, sig, hist


def _bollinger_of_window(w: Sequence[float], p: int, mult: float) -> tuple[float, float, float]:
    mid = math.fsum(w) / p
    sd = math.sqrt(math.fsum((x - mid) ** 2 for x in w) / p)
    return mid + mult * sd, mid, mid - mult * sd


def bollinger(
    closes: Sequence[Value], p: int, mult: float
) -> tuple[list[Value], list[Value], list[Value], list[Value]]:
    """(upper, middle, lower, width). Width is (upper - lower) / middle as a percent (scale-free)."""
    bands = windowed(closes, p, lambda w: _bollinger_of_window(w, p, mult))
    upper = [b[0] if b is not None else None for b in bands]
    middle = [b[1] if b is not None else None for b in bands]
    lower = [b[2] if b is not None else None for b in bands]
    width = [(b[0] - b[2]) / b[1] * 100.0 if b is not None and b[1] > 0 else None for b in bands]
    return upper, middle, lower, width


# --- rounding ------------------------------------------------------------------------------------------


def round_value(v: Value, decimals: int) -> Value:
    """The one rounding step. ``+ 0.0`` folds a rounded -0.0 into 0.0 so every surface prints "0"."""
    if v is None:
        return None
    return round(v, decimals) + 0.0


def round_values(values: Sequence[Value], decimals: int) -> list[Value]:
    return [round_value(v, decimals) for v in values]
