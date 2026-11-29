"""One pure entry point: ascending daily bars and bound specs in; drawn bars, lines, events, states, notes and
basis out.

Everything is computed on the full bars given, then trimmed to the last ``points`` bars, so trimming never
changes a value (the warm-up rule in ``kernel``). Bars dated after ``asof`` are dropped before anything is
computed (invariant 1: nothing past the as-of reaches a value).

Events and states are literal statements of the tape, stamped with the bar's date: "RSI(14) crossed below
30", and a state "RSI(14) below 30" with the date its run began. They compare the rounded values a person
sees, so a stated crossing always matches the printed numbers. A crossing is never stated across a gap (a
blank slot): the run restarts after it.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import date

from indicators.catalog import BoundSpec, fmt_number
from indicators.kernel import round_values
from indicators.resample import to_weekly

TIMEFRAMES = ("daily", "weekly")
STALE_DAYS = 10
_PRICE_DECIMALS = 4  # the close is compared with a price line at the line's own precision
SCALE_NOTE = (
    "Price-unit lines are in this as-of's split view and move by the split factor across a split between "
    "two as-ofs; RSI, ATR% and Bollinger width are scale-free."
)


@dataclass
class LineOut:
    spec: str
    key: str
    label: str
    pane: str
    unit: str | None
    decimals: int
    window: int
    values: list[float | None]
    guides: list[float]
    notes: list[str] = field(default_factory=list)


@dataclass
class Event:
    d: date
    spec: str
    line: str
    label: str


@dataclass
class State:
    spec: str
    line: str
    label: str
    since: date
    # True when the run reaches the first value after the start of the data or a gap: it began on or
    # before ``since``, which the bars given cannot show.
    since_open_ended: bool


@dataclass
class SpecBasis:
    spec: str
    label: str
    params: dict[str, float]
    window: int
    line_windows: dict[str, int]


@dataclass
class Basis:
    timeframe: str
    asof: date
    specs: list[SpecBasis]
    bars_used: int
    daily_bars_used: int
    data_start: date | None
    window_start: date | None
    window_end: date | None
    stale: str | None
    scale_note: str = SCALE_NOTE


@dataclass
class ServeResult:
    timeframe: str
    asof: date
    bars: list[dict]
    lines: list[LineOut]
    events: list[Event]
    states: list[State]
    basis: Basis

    def to_dict(self) -> dict:
        return asdict(self)


def _float(v: object) -> float | None:
    return None if v is None else float(v)  # type: ignore[arg-type]


def _daily(bars: Sequence[Mapping[str, object]], asof: date) -> list[dict]:
    out: list[dict] = []
    prev: date | None = None
    for bar in bars:
        d = bar["d"]
        if not isinstance(d, date):
            raise TypeError(f"bar date must be a datetime.date, got {type(d).__name__}")
        if prev is not None and d <= prev:
            raise ValueError(f"bars must be strictly ascending by date ({prev} then {d})")
        prev = d
        if d > asof:
            continue
        out.append(
            {
                "d": d,
                "open": _float(bar.get("open")),
                "high": _float(bar.get("high")),
                "low": _float(bar.get("low")),
                "close": _float(bar.get("close")),
                "volume": bar.get("volume"),
            }
        )
    return out


# --- notes ---------------------------------------------------------------------------------------------


def _line_notes(
    values: Sequence[float | None],
    window: int,
    start: int,
    dates: Sequence[date],
    gaps: Sequence[list[str]],
) -> list[str]:
    """Why drawn slots are blank: too few bars, a missing input in the window, or a value undefined on its
    window. ``gaps[j]`` lists the inputs bar j lacks."""
    n = len(values)
    if n == 0:
        return [f"n/a: 0/{window} bars"]
    notes: list[str] = []
    if n < window:
        notes.append(f"n/a: {n}/{window} bars")
    elif start + 1 < window:
        notes.append(
            f"n/a: {start + 1}/{window} bars at {dates[start].isoformat()}; "
            f"the first full window ends {dates[window - 1].isoformat()}"
        )
    blanked = [False] * n
    for j, missing in enumerate(gaps):
        if not missing:
            continue
        last = min(j + window - 1, n - 1)
        for t in range(max(j, window - 1), last + 1):
            blanked[t] = True
        if last >= start:
            notes.append(
                f"n/a: no {', '.join(missing)} on {dates[j].isoformat()}; every value whose "
                f"{window}-bar window holds it is blank (through {dates[last].isoformat()})"
            )
    undefined = [
        t for t in range(max(start, window - 1), n) if values[t] is None and not blanked[t]
    ]
    if undefined:
        notes.append(
            f"n/a on {len(undefined)} bar(s), the last {dates[undefined[-1]].isoformat()}: the value is "
            "undefined on its window (no change across it, or a close at or below 0)"
        )
    return notes


# --- events and states ---------------------------------------------------------------------------------


@dataclass
class _Relation:
    spec: str
    line: str
    left: Sequence[float | None]
    right: Sequence[float | None]
    left_name: str
    right_name: str
    states: tuple[int, ...]  # the sides (+1 above, -1 below) that read as a state


def _sides(left: Sequence[float | None], right: Sequence[float | None]) -> list[int | None]:
    out: list[int | None] = []
    for a, b in zip(left, right, strict=True):
        if a is None or b is None:
            out.append(None)
        else:
            out.append((a > b) - (a < b))
    return out


def _walk(
    rel: _Relation, dates: Sequence[date], start: int, events: list[Event], states: list[State]
) -> None:
    sides = _sides(rel.left, rel.right)
    effective: int | None = None  # the last nonzero side since the last gap
    run_start = 0
    open_ended = True
    for t, side in enumerate(sides):
        if side is None:
            effective, open_ended = None, True
            continue
        if side == 0:
            continue
        if effective is None:
            effective, run_start = side, t
            continue
        if side != effective:
            effective, run_start, open_ended = side, t, False
            if t >= start:
                word = "above" if side > 0 else "below"
                events.append(
                    Event(
                        dates[t],
                        rel.spec,
                        rel.line,
                        f"{rel.left_name} crossed {word} {rel.right_name}",
                    )
                )
    if sides and sides[-1] is not None and effective in rel.states:
        word = "above" if effective > 0 else "below"
        states.append(
            State(
                rel.spec,
                rel.line,
                f"{rel.left_name} {word} {rel.right_name}",
                dates[run_start],
                open_ended,
            )
        )


def _relations(
    spec: BoundSpec, rounded: Mapping[str, list[float | None]], closes: list[float | None]
) -> list[_Relation]:
    name = spec.indicator.name
    key, label = spec.key, spec.label
    if name in ("sma", "ema"):
        return [_Relation(key, name, closes, rounded[name], "Close", label, (1, -1))]
    if name == "rsi":
        guides = spec.indicator.guides
        out = []
        for level in guides:
            outer = (-1,) if level == min(guides) else (1,) if level == max(guides) else ()
            out.append(
                _Relation(
                    key,
                    "rsi",
                    rounded["rsi"],
                    [level] * len(closes),
                    label,
                    fmt_number(level),
                    outer,
                )
            )
        return out
    if name == "macd":
        return [
            _Relation(
                key, "macd", rounded["macd"], rounded["signal"], label, "its signal line", (1, -1)
            )
        ]
    if name == "bollinger":
        return [
            _Relation(
                key, "upper", closes, rounded["upper"], "Close", f"the {label} upper band", (1,)
            ),
            _Relation(
                key, "lower", closes, rounded["lower"], "Close", f"the {label} lower band", (-1,)
            ),
        ]
    return []


# --- entry point ---------------------------------------------------------------------------------------


def serve(
    bars: Sequence[Mapping[str, object]],
    specs: Sequence[BoundSpec],
    *,
    timeframe: str = "daily",
    points: int,
    asof: date,
    last_week_complete: bool | None = None,
) -> ServeResult:
    """Compute every spec on the full bars (as of ``asof``) in ``timeframe``, then draw the last ``points``."""
    if timeframe not in TIMEFRAMES:
        raise ValueError(f"timeframe must be one of {', '.join(TIMEFRAMES)}; got {timeframe!r}")
    if isinstance(points, bool) or not isinstance(points, int) or points < 1:
        raise ValueError(f"points must be a whole number of at least 1; got {points!r}")
    daily = _daily(bars, asof)
    tf_bars = (
        daily if timeframe == "daily" else to_weekly(daily, last_week_complete=last_week_complete)
    )
    n = len(tf_bars)
    start = max(0, n - points)
    dates = [b["d"] for b in tf_bars]
    series = {k: [b[k] for b in tf_bars] for k in ("open", "high", "low", "close", "volume")}
    closes = [None if c is None else round(c, _PRICE_DECIMALS) + 0.0 for c in series["close"]]

    lines: list[LineOut] = []
    events: list[Event] = []
    states: list[State] = []
    spec_basis: list[SpecBasis] = []
    for spec in specs:
        ind = spec.indicator
        raw = spec.compute(series)
        windows = spec.line_windows()
        gaps = [[k for k in ind.inputs if series[k][j] is None] for j in range(n)]
        rounded: dict[str, list[float | None]] = {}
        for ln in ind.lines:
            values = round_values(raw[ln.key], ln.decimals)
            rounded[ln.key] = values
            lines.append(
                LineOut(
                    spec=spec.key,
                    key=ln.key,
                    label=spec.line_label(ln),
                    pane=ln.pane or ind.pane,
                    unit=ln.unit,
                    decimals=ln.decimals,
                    window=windows[ln.key],
                    values=values[start:],
                    guides=list(ind.guides),
                    notes=_line_notes(values, windows[ln.key], start, dates, gaps),
                )
            )
        for rel in _relations(spec, rounded, closes):
            _walk(rel, dates, start, events, states)
        spec_basis.append(
            SpecBasis(spec.key, spec.label, dict(spec.params), spec.window, dict(windows))
        )
    events.sort(key=lambda e: e.d)

    stale: str | None
    if not daily:
        stale = "no price bars"
    else:
        last = daily[-1]["d"]
        lag = (asof - last).days
        stale = (
            f"stale: the last bar is {last.isoformat()}, {lag} days before the as-of {asof.isoformat()}"
            if lag > STALE_DAYS
            else None
        )
    drawn = [dict(b) for b in tf_bars[start:]]
    basis = Basis(
        timeframe=timeframe,
        asof=asof,
        specs=spec_basis,
        bars_used=n,
        daily_bars_used=len(daily),
        data_start=dates[0] if dates else None,
        window_start=drawn[0]["d"] if drawn else None,
        window_end=drawn[-1]["d"] if drawn else None,
        stale=stale,
    )
    return ServeResult(timeframe, asof, drawn, lines, events, states, basis)
