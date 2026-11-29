"""No verdict or instruction word in anything the kernel can say (invariant 5).

Every string the catalog holds and every string a sample ``serve()`` output emits (line labels, notes, events,
states, the basis), plus the ``parse_spec`` error messages, is scanned for the banned words and their
inflections ("stops", "selling", "targets").
"""

from __future__ import annotations

import re
from dataclasses import fields, is_dataclass
from datetime import timedelta

import pytest

from indicators import CATALOG, SpecError, parse_spec, serve
from indicators.catalog import describe
from tests.indicators._walk import ohlcv_walk

BANNED = (
    "buy",
    "sell",
    "exit",
    "overbought",
    "oversold",
    "bullish",
    "bearish",
    "stop",
    "target",
)
_BANNED_RE = re.compile(r"\b(" + "|".join(BANNED) + r")", re.IGNORECASE)


def _strings(obj: object) -> list[str]:
    if isinstance(obj, str):
        return [obj]
    if isinstance(obj, dict):
        return [s for k, v in obj.items() for s in _strings(k) + _strings(v)]
    if isinstance(obj, (list, tuple, set)):
        return [s for v in obj for s in _strings(v)]
    if is_dataclass(obj) and not isinstance(obj, type):
        return [s for f in fields(obj) for s in _strings(getattr(obj, f.name))]
    return []


def _sample_output_strings() -> list[str]:
    bars = ohlcv_walk(700)
    bars[650] = {**bars[650], "high": None, "close": None}
    every = [parse_spec(name) for name in CATALOG]
    every += [parse_spec("sma(5)"), parse_spec("rsi(2)"), parse_spec("bollinger(5,0.5)")]
    out: list[str] = []
    for timeframe in ("daily", "weekly"):
        res = serve(
            bars,
            every,
            timeframe=timeframe,
            points=600,
            asof=bars[-1]["d"] + timedelta(days=12),  # stale, and the last week partial
        )
        out += _strings(res)
        thin = serve(bars[:30], every, timeframe=timeframe, points=30, asof=bars[29]["d"])
        out += _strings(thin)
        empty = serve([], every, timeframe=timeframe, points=30, asof=bars[0]["d"])
        out += _strings(empty)
    flat = [{**b, "close": 10.0, "high": 10.0, "low": 10.0} for b in bars[:120]]
    out += _strings(serve(flat, every, points=30, asof=flat[-1]["d"]))
    return out


def _error_strings() -> list[str]:
    out = []
    for text in ("rsi(1)", "bollinger(20,9)", "macd(30,20)", "rsi(14,2)", "wobble", "rsi("):
        try:
            parse_spec(text)
        except SpecError as e:
            out.append(str(e))
    return out


def test_the_sample_is_rich():
    strings = _sample_output_strings()
    assert any("crossed below 30" in s for s in strings)
    assert any("crossed above" in s and "signal line" in s for s in strings)
    assert any("Bollinger" in s and "band" in s and "crossed" in s for s in strings)
    assert any(s.startswith("n/a: no ") for s in strings)
    assert any(s.startswith("n/a: 30/") for s in strings)
    assert any("undefined on its window" in s for s in strings)
    assert any(s.startswith("stale: ") for s in strings)
    assert any("partial" in s for s in strings)


@pytest.mark.parametrize(
    "source",
    ["catalog", "output", "errors"],
)
def test_no_banned_word(source: str):
    strings = {
        "catalog": lambda: _strings(describe()),
        "output": _sample_output_strings,
        "errors": _error_strings,
    }[source]()
    assert strings
    hits = sorted({s for s in strings if _BANNED_RE.search(s)})
    assert hits == [], f"banned word in: {hits[:5]}"


def test_the_guard_catches_an_inflection():
    assert _BANNED_RE.search("Stops at the low")
    assert _BANNED_RE.search("a selling day")
    assert not _BANNED_RE.search("RSI(14) crossed below 30")
