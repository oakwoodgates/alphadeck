"""The comparison cell the Track Record and the Scoreboard share: a return minus a benchmark's over the
same two dates, and the n, hit count, median and quartiles of a set of them. ``MIN_N`` is the one
too-small cutoff, for both pages, the replay and the backtest (``docs/SCOREBOARD.md``, "Setup strength and
the n >= 10 gate"). Stdlib only, so the replay engine can import it. Pure; display only.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import NamedTuple

COMPARISONS: tuple[str, ...] = ("iwm", "spy", "raw")

# A cell or metric under this many observations is too small to read. The frontend reads it off the wire
# (``min_n``); a stored backtest run keeps the one it was written with.
MIN_N = 10


@dataclass(frozen=True)
class Benchmarks:
    """Each benchmark's close by date (``IWM``, ``SPY``)."""

    closes: Mapping[str, Mapping[date, float]]

    def ret(self, symbol: str, start: date, end: date) -> float | None:
        """The benchmark's return between two DATES; ``None`` when it has no bar on either (never a nearby
        stand-in)."""
        series = self.closes.get(symbol)
        if not series:
            return None
        a, b = series.get(start), series.get(end)
        if a is None or b is None or a <= 0:
            return None
        return b / a - 1.0


def quantile(ordered: Sequence[float], p: float) -> float:
    """The ``p`` quantile of ascending values by linear interpolation between order statistics (the median at 0.5,
    the mean of the two middle values for an even count). The page mirrors this rule exactly."""
    n = len(ordered)
    if n == 0:
        raise ValueError("quantile of nothing")
    h = (n - 1) * p
    lo = math.floor(h)
    hi = min(lo + 1, n - 1)
    return ordered[lo] + (h - lo) * (ordered[hi] - ordered[lo])


def excess(ret: float, bench: float | None) -> float | None:
    """The name's return minus the benchmark's; ``None`` when the benchmark has no return for the span."""
    return None if bench is None else ret - bench


def hit(value: float) -> bool:
    """Did it hold? Strictly above zero (excess under a comparison, the raw return under "raw")."""
    return value > 0


class Obs(NamedTuple):
    """One counted episode's span, as a cell sees it: the name's return and the comparison's (``None`` under
    "raw", or when the benchmark had no bar)."""

    ret: float
    bench: float | None


@dataclass(frozen=True)
class CellStats:
    """One table cell. ``n`` = the episodes it rests on; ``held`` = how many were above zero; ``no_comparison`` =
    counted spans left out because the comparison had no bar on one of the dates. ``too_small`` = 0 < n < MIN_N: the
    page prints n only. ``name_median`` / ``bench_median`` = the medians of the raw returns of the same episodes.
    """

    n: int
    held: int = 0
    hit_rate: float | None = None
    median: float | None = None
    q1: float | None = None
    q3: float | None = None
    name_median: float | None = None
    bench_median: float | None = None
    no_comparison: int = 0
    too_small: bool = False


def cell_stats(obs: Sequence[Obs], comparison: str, *, no_comparison: int = 0) -> CellStats:
    """The cell for the observations that have a counted span at one horizon. Under "raw" the value is the raw
    return; under IWM or SPY it is the excess, and an observation without that benchmark's return is not in the cell
    (it is counted in ``no_comparison`` instead)."""
    if comparison not in COMPARISONS:
        raise ValueError(f"unknown comparison {comparison!r}")
    if comparison == "raw":
        used = [(o.ret, None, o.ret) for o in obs]
    else:
        used = [(o.ret, o.bench, e) for o in obs if (e := excess(o.ret, o.bench)) is not None]
        no_comparison += len(obs) - len(used)
    n = len(used)
    if n == 0:
        return CellStats(n=0, no_comparison=no_comparison)
    values = sorted(v for _, _, v in used)
    held = sum(1 for v in values if hit(v))
    benches = sorted(b for _, b, _ in used if b is not None)
    return CellStats(
        n=n,
        held=held,
        hit_rate=held / n,
        median=quantile(values, 0.5),
        q1=quantile(values, 0.25),
        q3=quantile(values, 0.75),
        name_median=quantile(sorted(r for r, _, _ in used), 0.5),
        bench_median=quantile(benches, 0.5) if benches else None,
        no_comparison=no_comparison,
        too_small=n < MIN_N,
    )
