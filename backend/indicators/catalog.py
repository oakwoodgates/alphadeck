"""The indicator catalog: one spec per indicator, and ``parse_spec``.

A spec names the indicator, its parameters (default, min, max, whole number or not), the inputs it reads, its
output lines (unit and decimals), where it draws, its literal guide levels and its warm-up window L. Every
string here is a literal description of the tape: no verdict, no instruction (invariant 5;
``tests/indicators/test_wording.py``).

``unit`` is ``"price"`` for a line in the security's price units (it moves by the split factor across a split
between two as-ofs) and ``None`` for a scale-free line (RSI, ATR%, Bollinger width), so every surface prints
the same string.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field

from indicators import kernel

Series = Mapping[str, list]  # input key ("close", "high", ...) -> values aligned to the bars


class SpecError(ValueError):
    """A spec string that names no indicator or a parameter outside its range; the message says why."""


@dataclass(frozen=True)
class Param:
    key: str
    label: str
    default: float
    min: float
    max: float
    integer: bool = True

    def describe_range(self) -> str:
        kind = "a whole number" if self.integer else "a number"
        return f"{kind} from {fmt_number(self.min)} to {fmt_number(self.max)}"


@dataclass(frozen=True)
class Line:
    key: str
    label: (
        str  # a template: "{spec}" is the bound spec's label, "{params}" its comma-joined numbers
    )
    unit: str | None
    decimals: int
    pane: str | None = None  # None: the indicator's pane


@dataclass(frozen=True)
class Indicator:
    name: str
    label: str
    description: str
    params: tuple[Param, ...]
    inputs: tuple[str, ...]
    lines: tuple[Line, ...]
    pane: str  # "price" (overlay on the price pane) or "own" (its own pane)
    guides: tuple[float, ...]
    line_windows: Callable[[Mapping[str, float]], dict[str, int]]
    compute: Callable[[Series, Mapping[str, float]], dict[str, list]]
    check: Callable[[Mapping[str, float]], str | None] = field(default=lambda _p: None)

    def window(self, params: Mapping[str, float]) -> int:
        """L: the bars the indicator needs before every one of its lines has a value."""
        return max(self.line_windows(params).values())

    def defaults(self) -> dict[str, float]:
        return {p.key: p.default for p in self.params}


@dataclass(frozen=True)
class BoundSpec:
    """An indicator with its parameters bound. ``key`` is the canonical spec string ("rsi(14)")."""

    indicator: Indicator
    params: dict[str, float]

    @property
    def numbers(self) -> str:
        return ",".join(fmt_number(self.params[p.key]) for p in self.indicator.params)

    @property
    def key(self) -> str:
        return f"{self.indicator.name}({self.numbers})"

    @property
    def label(self) -> str:
        return f"{self.indicator.label}({self.numbers})"

    @property
    def window(self) -> int:
        return self.indicator.window(self.params)

    def line_windows(self) -> dict[str, int]:
        return self.indicator.line_windows(self.params)

    def line_label(self, line: Line) -> str:
        return line.label.format(spec=self.label, params=self.numbers)

    def compute(self, series: Series) -> dict[str, list]:
        return self.indicator.compute(series, self.params)


def fmt_number(v: float) -> str:
    """Whole numbers print without a decimal point; others in their shortest form ("2", "2.5")."""
    if float(v).is_integer():
        return str(int(v))
    return f"{v:g}"


# --- the specs -----------------------------------------------------------------------------------------


def _int(params: Mapping[str, float], key: str) -> int:
    return int(params[key])


def _compute_sma(s: Series, p: Mapping[str, float]) -> dict[str, list]:
    return {"sma": kernel.sma(s["close"], _int(p, "period"))}


def _compute_ema(s: Series, p: Mapping[str, float]) -> dict[str, list]:
    return {"ema": kernel.ema(s["close"], _int(p, "period"))}


def _compute_rsi(s: Series, p: Mapping[str, float]) -> dict[str, list]:
    return {"rsi": kernel.rsi(s["close"], _int(p, "period"))}


def _compute_atr(s: Series, p: Mapping[str, float]) -> dict[str, list]:
    values = kernel.atr(s["high"], s["low"], s["close"], _int(p, "period"))
    return {"atr": values, "atr_pct": kernel.atr_pct(values, s["close"])}


def _compute_macd(s: Series, p: Mapping[str, float]) -> dict[str, list]:
    line, sig, hist = kernel.macd(s["close"], _int(p, "fast"), _int(p, "slow"), _int(p, "signal"))
    return {"macd": line, "signal": sig, "histogram": hist}


def _compute_bollinger(s: Series, p: Mapping[str, float]) -> dict[str, list]:
    upper, middle, lower, width = kernel.bollinger(s["close"], _int(p, "period"), float(p["mult"]))
    return {"upper": upper, "middle": middle, "lower": lower, "width": width}


def _macd_windows(p: Mapping[str, float]) -> dict[str, int]:
    line, sig = kernel.macd_windows(_int(p, "fast"), _int(p, "slow"), _int(p, "signal"))
    return {"macd": line, "signal": sig, "histogram": sig}


def _macd_check(p: Mapping[str, float]) -> str | None:
    if p["fast"] >= p["slow"]:
        return "MACD fast period must be less than its slow period"
    return None


def _period(default: int, lo: int, hi: int) -> Param:
    return Param("period", "period", default, lo, hi)


SMA = Indicator(
    name="sma",
    label="SMA",
    description="Simple moving average of the close over the last `period` bars.",
    params=(_period(50, 2, 400),),
    inputs=("close",),
    lines=(Line("sma", "{spec}", "price", 4),),
    pane="price",
    guides=(),
    line_windows=lambda p: {"sma": _int(p, "period")},
    compute=_compute_sma,
)

EMA = Indicator(
    name="ema",
    label="EMA",
    description=(
        "Exponential moving average of the close (alpha = 2 / (period + 1)), computed per bar from its own "
        "window and seeded with the window's first `period` closes."
    ),
    params=(_period(20, 2, 200),),
    inputs=("close",),
    lines=(Line("ema", "{spec}", "price", 4),),
    pane="price",
    guides=(),
    line_windows=lambda p: {"ema": kernel.ema_window(_int(p, "period"))},
    compute=_compute_ema,
)

RSI = Indicator(
    name="rsi",
    label="RSI",
    description=(
        "Wilder's relative strength index of the close, 0 to 100: average gain over average gain plus "
        "average loss, with Wilder's smoothing (alpha = 1 / period)."
    ),
    params=(_period(14, 2, 50),),
    inputs=("close",),
    lines=(Line("rsi", "{spec}", None, 1),),
    pane="own",
    guides=(30.0, 70.0),
    line_windows=lambda p: {"rsi": kernel.rsi_window(_int(p, "period"))},
    compute=_compute_rsi,
)

ATR = Indicator(
    name="atr",
    label="ATR",
    description=(
        "Wilder's average true range, a volatility reading: in price units, and as a percent of the close."
    ),
    params=(_period(14, 2, 50),),
    inputs=("high", "low", "close"),
    lines=(
        Line("atr", "{spec}", "price", 4),
        Line("atr_pct", "ATR%({params})", None, 2),
    ),
    pane="own",
    guides=(),
    line_windows=lambda p: {
        "atr": kernel.atr_window(_int(p, "period")),
        "atr_pct": kernel.atr_window(_int(p, "period")),
    },
    compute=_compute_atr,
)

MACD = Indicator(
    name="macd",
    label="MACD",
    description=(
        "EMA(fast) minus EMA(slow) of the close, its EMA(signal) signal line, and the histogram (line minus "
        "signal), in price units."
    ),
    params=(
        Param("fast", "fast period", 12, 2, 50),
        Param("slow", "slow period", 26, 3, 100),
        Param("signal", "signal period", 9, 2, 50),
    ),
    inputs=("close",),
    lines=(
        Line("macd", "{spec}", "price", 4),
        Line("signal", "{spec} signal", "price", 4),
        Line("histogram", "{spec} histogram", "price", 4),
    ),
    pane="own",
    guides=(),
    line_windows=_macd_windows,
    compute=_compute_macd,
    check=_macd_check,
)

BOLLINGER = Indicator(
    name="bollinger",
    label="Bollinger",
    description=(
        "Bands at the `period`-bar mean of the close plus and minus `mult` population standard deviations; "
        "width is upper minus lower as a percent of the middle."
    ),
    params=(
        _period(20, 2, 200),
        Param("mult", "band multiplier", 2.0, 0.5, 4.0, integer=False),
    ),
    inputs=("close",),
    lines=(
        Line("upper", "{spec} upper", "price", 4),
        Line("middle", "{spec} middle", "price", 4),
        Line("lower", "{spec} lower", "price", 4),
        Line("width", "{spec} width", None, 2, pane="own"),
    ),
    pane="price",
    guides=(),
    line_windows=lambda p: {k: _int(p, "period") for k in ("upper", "middle", "lower", "width")},
    compute=_compute_bollinger,
)

CATALOG: dict[str, Indicator] = {i.name: i for i in (SMA, EMA, RSI, ATR, MACD, BOLLINGER)}


# --- parsing -------------------------------------------------------------------------------------------

_SPEC_RE = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*(?:\(\s*(.*?)\s*\))?\s*$")
_INT_RE = re.compile(r"^[+-]?\d+$")


def parse_spec(text: str) -> BoundSpec:
    """``"rsi(14)"`` -> RSI bound to period 14; ``"rsi"`` or ``"rsi()"`` -> defaults. Numbers go in catalog
    order; any left off take their defaults. A bad spec raises ``SpecError`` naming the allowed range.
    """
    m = _SPEC_RE.match(text or "")
    if not m:
        raise SpecError(f"cannot read {text!r}: write a name and optional numbers, like rsi(14)")
    name = m.group(1).lower()
    indicator = CATALOG.get(name)
    if indicator is None:
        raise SpecError(f"unknown indicator {name!r}; the catalog has {', '.join(CATALOG)}")
    raw = m.group(2)
    parts = [] if raw is None or raw == "" else [x.strip() for x in raw.split(",")]
    if len(parts) > len(indicator.params):
        keys = ", ".join(p.key for p in indicator.params)
        raise SpecError(
            f"{indicator.label} takes at most {len(indicator.params)} number(s) ({keys}); "
            f"got {len(parts)}"
        )
    params = indicator.defaults()
    for param, part in zip(indicator.params, parts):
        params[param.key] = _parse_number(indicator, param, part)
    problem = indicator.check(params)
    if problem:
        raise SpecError(problem)
    return BoundSpec(indicator, params)


def bind(name: str, **params: float) -> BoundSpec:
    """Bind by keyword, validated the same way as ``parse_spec`` (for code, not user text)."""
    indicator = CATALOG[name]
    values = indicator.defaults()
    unknown = set(params) - set(values)
    if unknown:
        raise SpecError(f"{indicator.label} has no parameter {', '.join(sorted(unknown))}")
    for param in indicator.params:
        if param.key in params:
            values[param.key] = _parse_number(indicator, param, repr(params[param.key]))
    problem = indicator.check(values)
    if problem:
        raise SpecError(problem)
    return BoundSpec(indicator, values)


def _parse_number(indicator: Indicator, param: Param, text: str) -> float:
    where = f"{indicator.label} {param.label} must be {param.describe_range()}"
    if param.integer:
        if text.endswith(".0"):
            text = text[:-2]
        if not _INT_RE.match(text):
            raise SpecError(f"{where}; got {text!r}")
        value: float = int(text)
    else:
        try:
            value = float(text)
        except ValueError:
            raise SpecError(f"{where}; got {text!r}") from None
        if not math.isfinite(value):
            raise SpecError(f"{where}; got {text!r}")
    if not param.min <= value <= param.max:
        raise SpecError(f"{where}; got {fmt_number(value)}")
    return value


def describe() -> list[dict]:
    """The catalog as plain data (for a route or a tool), defaults' windows included."""
    out = []
    for ind in CATALOG.values():
        defaults = ind.defaults()
        bound = BoundSpec(ind, defaults)
        out.append(
            {
                "name": ind.name,
                "label": ind.label,
                "description": ind.description,
                "params": [
                    {
                        "key": p.key,
                        "label": p.label,
                        "default": p.default,
                        "min": p.min,
                        "max": p.max,
                        "integer": p.integer,
                        "range": p.describe_range(),
                    }
                    for p in ind.params
                ],
                "inputs": list(ind.inputs),
                "lines": [
                    {
                        "key": ln.key,
                        "label": bound.line_label(ln),
                        "unit": ln.unit,
                        "decimals": ln.decimals,
                        "pane": ln.pane or ind.pane,
                    }
                    for ln in ind.lines
                ],
                "pane": ind.pane,
                "guides": list(ind.guides),
                "default_spec": bound.key,
                "default_window": bound.window,
            }
        )
    return out
