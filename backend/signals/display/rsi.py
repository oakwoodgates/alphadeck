"""RSI(14): Wilder's relative strength index of the close, and its last crossings of the two guide levels.

Display-only tape context, read off the indicator kernel (``indicators``) so this chip, the Ticker Lookup tape
figure and the per-name indicator read print the same number for the same bar. The number is a literal reading of
the tape and the events are worded literally ("RSI(14) crossed below 30"), stamped with the bar they printed on.
No headline: a headline is hoisted into the name panel's top strip, and this reading stays quiet (invariant 7).
"""

from __future__ import annotations

from datetime import date
from typing import Any
from uuid import UUID

from indicators.catalog import bind, fmt_number
from indicators.serve import serve
from signals.display.base import (
    DisplayBasis,
    DisplayEvent,
    DisplayMember,
    DisplayMetric,
    DisplayPointInTimeData,
    DisplaySignal,
)
from signals.display.registry import register_display_member

MEMBER_NAME = "rsi"
PERIOD = 14
# The guide levels whose crossings are stated. They are the catalog's RSI guides, the levels the kernel words
# its crossings against; the check below fails at import if the two ever drift apart.
LOW_LEVEL = 30.0
HIGH_LEVEL = 70.0
# Calendar days read: about 206 bars, three times the kernel's 69-bar window, so the crossing search
# covers most of a year. Inside ``display_bounds()`` (the SMA member's 600 days set it).
LOOKBACK_DAYS = 300
# Basis note when the last bar lags asof by more than this (the stale/delisted-tape tell).
STALE_GAP_DAYS = 10

_SPEC = bind("rsi", period=PERIOD)
if tuple(_SPEC.indicator.guides) != (LOW_LEVEL, HIGH_LEVEL):
    raise ValueError(
        f"rsi member levels {(LOW_LEVEL, HIGH_LEVEL)} differ from the catalog's {_SPEC.indicator.guides}"
    )
WINDOW_BARS = _SPEC.window  # the kernel's L: the bars one RSI value stands on
LABEL = _SPEC.label  # "RSI(14)"
_LINE = _SPEC.indicator.lines[0]

# (event key, the kernel's literal wording, direction)
_CROSSINGS = (
    (
        f"cross_below_{fmt_number(LOW_LEVEL)}",
        f"{LABEL} crossed below {fmt_number(LOW_LEVEL)}",
        "down",
    ),
    (
        f"cross_above_{fmt_number(HIGH_LEVEL)}",
        f"{LABEL} crossed above {fmt_number(HIGH_LEVEL)}",
        "up",
    ),
)


def compute(bars: list[dict[str, Any]], asof: date) -> DisplaySignal | None:
    """Pure RSI over ascending EOD bars; a bar dated after ``asof`` is never read (invariant 1)."""
    bars = [b for b in bars if b["d"] <= asof]
    if not any(b.get("close") is not None for b in bars):
        return None
    result = serve(bars, [_SPEC], points=len(bars), asof=asof)
    value = result.lines[0].values[-1]
    note = None
    if value is None:
        # The kernel's own note for the last bar alone ("n/a: k/L bars" on a thin tape).
        last = serve(bars[-WINDOW_BARS:], [_SPEC], points=1, asof=asof).lines[0].notes
        note = last[0] if last else "n/a"
    metrics = [
        DisplayMetric(
            key=_LINE.key, label=_SPEC.line_label(_LINE), value=value, unit=None, note=note
        )
    ]

    events: list[DisplayEvent] = []
    for key, wording, direction in _CROSSINGS:
        hit = next((e for e in reversed(result.events) if e.label == wording), None)
        if hit is not None:
            events.append(DisplayEvent(key=key, label=hit.label, date=hit.d, direction=direction))

    last_bar = bars[-1]["d"]
    gap = (asof - last_bar).days
    basis = DisplayBasis(
        source="fact_price_eod",
        params={
            "period": PERIOD,
            "low_level": LOW_LEVEL,
            "high_level": HIGH_LEVEL,
            "lookback_days": LOOKBACK_DAYS,
            "window_bars": WINDOW_BARS,
        },
        bars_used=len(bars),
        window_start=bars[0]["d"],
        window_end=last_bar,
        note=f"stale: last bar {gap}d before asof" if gap > STALE_GAP_DAYS else None,
    )
    return DisplaySignal(kind=MEMBER_NAME, label=LABEL, metrics=metrics, events=events, basis=basis)


def display(pit: DisplayPointInTimeData, security_id: UUID, asof: date) -> DisplaySignal | None:
    """Read EOD bars via the point-in-time view; all arithmetic happens in the kernel, through ``compute``."""
    return compute(pit.price_history(security_id, lookback_days=LOOKBACK_DAYS), asof)


# The READ-HORIZON declaration (``signals/horizons.py``): exactly the lookback ``display`` passes to
# ``price_history`` — the display PIT's price bound is derived from the max over every member.
HORIZONS: dict[str, int | None] = {"fact_price_eod": LOOKBACK_DAYS}


MEMBER = register_display_member(
    DisplayMember(name=MEMBER_NAME, compute=display, horizons=HORIZONS)
)
