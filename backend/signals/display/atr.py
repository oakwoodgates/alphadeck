"""ATR(14): Wilder's average true range, in price units and as a percent of the close.

Display-only tape context, read off the indicator kernel (``indicators``) so this chip, the Ticker Lookup tape
figure and the per-name indicator read print the same number for the same bar. ATR is a volatility reading and
nothing else: this member states how wide the bars have been, and no level, size or instruction is derived from
it (invariant 5). No events and no headline: the reading stays quiet (invariant 7).
"""

from __future__ import annotations

from datetime import date
from typing import Any
from uuid import UUID

from indicators.catalog import bind
from indicators.serve import serve
from signals.display.base import (
    DisplayBasis,
    DisplayMember,
    DisplayMetric,
    DisplayPointInTimeData,
    DisplaySignal,
)
from signals.display.registry import register_display_member

MEMBER_NAME = "atr"
PERIOD = 14
# Calendar days read: about 206 bars, more than twice the kernel's 96-bar window. Inside ``display_bounds()``
# (the SMA member's 600 days set it).
LOOKBACK_DAYS = 300
# Basis note when the last bar lags asof by more than this (the stale/delisted-tape tell).
STALE_GAP_DAYS = 10

_SPEC = bind("atr", period=PERIOD)
WINDOW_BARS = _SPEC.window  # the kernel's L: the bars one ATR value stands on
LABEL = _SPEC.label  # "ATR(14)"


def compute(bars: list[dict[str, Any]], asof: date) -> DisplaySignal | None:
    """Pure ATR over ascending EOD bars; a bar dated after ``asof`` is never read (invariant 1)."""
    bars = [b for b in bars if b["d"] <= asof]
    if not any(b.get("close") is not None for b in bars):
        return None
    # Only the last value is read, and the kernel's value at a bar is a pure function of the WINDOW_BARS bars
    # ending at it (its warm-up rule), so the kernel is handed exactly those: the same float, a fraction of the work.
    lines = serve(bars[-WINDOW_BARS:], [_SPEC], points=1, asof=asof).lines
    metrics = []
    for line, out in zip(_SPEC.indicator.lines, lines, strict=True):
        value = out.values[-1]
        note = None if value is not None else (out.notes[0] if out.notes else "n/a")
        # ATR in the security's price units; ATR% scale-free (unit None, so every surface prints one string)
        metrics.append(
            DisplayMetric(
                key=line.key, label=_SPEC.line_label(line), value=value, unit=line.unit, note=note
            )
        )

    last_bar = bars[-1]["d"]
    gap = (asof - last_bar).days
    basis = DisplayBasis(
        source="fact_price_eod",
        params={"period": PERIOD, "lookback_days": LOOKBACK_DAYS, "window_bars": WINDOW_BARS},
        bars_used=len(bars),
        window_start=bars[0]["d"],
        window_end=last_bar,
        note=f"stale: last bar {gap}d before asof" if gap > STALE_GAP_DAYS else None,
    )
    return DisplaySignal(kind=MEMBER_NAME, label=LABEL, metrics=metrics, basis=basis)


def display(pit: DisplayPointInTimeData, security_id: UUID, asof: date) -> DisplaySignal | None:
    """Read EOD bars via the point-in-time view; all arithmetic happens in the kernel, through ``compute``."""
    return compute(pit.price_history(security_id, lookback_days=LOOKBACK_DAYS), asof)


# The READ-HORIZON declaration (``signals/horizons.py``): exactly the lookback ``display`` passes to
# ``price_history`` — the display PIT's price bound is derived from the max over every member.
HORIZONS: dict[str, int | None] = {"fact_price_eod": LOOKBACK_DAYS}


MEMBER = register_display_member(
    DisplayMember(name=MEMBER_NAME, compute=display, horizons=HORIZONS)
)
