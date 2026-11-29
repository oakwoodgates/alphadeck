"""A seeded, made-up OHLCV walk for the indicator tests (no real security)."""

from __future__ import annotations

import random
from datetime import date, timedelta


def ohlcv_walk(n: int, *, seed: int = 20261129, start: date = date(2023, 1, 2)) -> list[dict]:
    """``n`` weekday bars from ``start`` (a Monday), a multiplicative walk with a two-decimal close."""
    rng = random.Random(seed)
    close = 50.0
    bars: list[dict] = []
    d = start
    while len(bars) < n:
        if d.weekday() < 5:
            open_ = round(close * (1 + rng.gauss(0, 0.004)), 2)
            close = round(max(1.0, close * (1 + rng.gauss(0, 0.02))), 2)
            high = round(max(open_, close) * (1 + abs(rng.gauss(0, 0.006))), 2)
            low = round(min(open_, close) * (1 - abs(rng.gauss(0, 0.006))), 2)
            volume = int(rng.uniform(1e5, 1e6))
            bars.append(
                {"d": d, "open": open_, "high": high, "low": low, "close": close, "volume": volume}
            )
        d += timedelta(days=1)
    return bars
