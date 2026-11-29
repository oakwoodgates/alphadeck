"""Daily bars to weekly bars, pure.

A week is Monday to Sunday. open = the first session's open, high = the highest high, low = the lowest low,
close = the last session's close, volume = the sum; the bar is dated by the week's last session present and
carries ``sessions`` (how many daily bars it holds) and ``week_start`` (its Monday).

A missing value is never filled: a week whose sessions lack a high (or low, or volume) has ``None`` for that
field, because a max or sum over the sessions that report would be a guess about the one that does not. A
missing first open or last close reads ``None`` the same way.

Only the last week can be partial. The caller may say whether it is complete (``last_week_complete``); without
that, the last week is partial unless it holds a Friday session. The Friday rule cannot see a holiday Friday
(a week that ends Thursday reads partial until the next week's first bar arrives). The caller floors its read
at a Monday so the first week is whole; this function does not trim a leading short week.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date, timedelta

Bar = Mapping[str, object]
_FRIDAY = 4


def week_start(d: date) -> date:
    return d - timedelta(days=d.weekday())


def _first(bars: Sequence[Bar], key: str) -> object:
    return bars[0].get(key)


def _all_or_none(bars: Sequence[Bar], key: str) -> list | None:
    vals = [b.get(key) for b in bars]
    if any(v is None for v in vals):
        return None
    return vals


def weekly_label(start: date, sessions: int, partial: bool) -> str:
    label = f"week of {start.isoformat()}"
    if partial:
        noun = "session" if sessions == 1 else "sessions"
        label += f", partial: {sessions} {noun}"
    return label


def to_weekly(bars: Sequence[Bar], *, last_week_complete: bool | None = None) -> list[dict]:
    """Group ascending daily bars ``{d, open, high, low, close, volume}`` into weekly bars."""
    groups: list[list[Bar]] = []
    prev: date | None = None
    for bar in bars:
        d = bar["d"]
        if not isinstance(d, date):
            raise TypeError(f"bar date must be a datetime.date, got {type(d).__name__}")
        if prev is not None and d <= prev:
            raise ValueError(f"bars must be strictly ascending by date ({prev} then {d})")
        prev = d
        if groups and week_start(groups[-1][-1]["d"]) == week_start(d):  # type: ignore[arg-type]
            groups[-1].append(bar)
        else:
            groups.append([bar])

    out: list[dict] = []
    for i, week in enumerate(groups):
        last = i == len(groups) - 1
        if last:
            if last_week_complete is None:
                partial = not any(b["d"].weekday() == _FRIDAY for b in week)  # type: ignore[union-attr]
            else:
                partial = not last_week_complete
        else:
            partial = False
        highs = _all_or_none(week, "high")
        lows = _all_or_none(week, "low")
        vols = _all_or_none(week, "volume")
        start = week_start(week[0]["d"])  # type: ignore[arg-type]
        out.append(
            {
                "d": week[-1]["d"],
                "week_start": start,
                "open": _first(week, "open"),
                "high": max(highs) if highs is not None else None,  # type: ignore[type-var]
                "low": min(lows) if lows is not None else None,  # type: ignore[type-var]
                "close": week[-1].get("close"),
                "volume": sum(vols) if vols is not None else None,  # type: ignore[arg-type]
                "sessions": len(week),
                "partial": partial,
                "label": weekly_label(start, len(week), partial),
            }
        )
    return out
