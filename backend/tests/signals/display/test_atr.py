from __future__ import annotations

import math
import re
from datetime import date, timedelta

from indicators import kernel
from signals.display import atr

_ASOF = date(2026, 7, 1)
# The pass's wording guard, plus ATR's own: a volatility reading, never a stop, target, risk or size.
_BANNED = re.compile(
    r"\b(buy|sell|exit|overbought|oversold|bullish|bearish|stop|target|risk|size|sizing)\b",
    re.IGNORECASE,
)


def _bars(n: int, end: date = _ASOF) -> list[dict]:
    """n consecutive-day bars ending at ``end`` with a varying range (hand-checkable through the kernel)."""
    start = end - timedelta(days=n - 1)
    out = []
    for i in range(n):
        close = round(50.0 + 0.05 * i + 3.0 * math.sin(i / 9), 4)
        half = 0.5 + 0.25 * (i % 4)
        out.append(
            {
                "d": start + timedelta(days=i),
                "open": close,
                "high": close + half,
                "low": close - half,
                "close": close,
                "volume": 1000.0,
            }
        )
    return out


def _by_key(sig) -> dict:
    return {m.key: m for m in sig.metrics}


def _col(bars: list[dict], key: str) -> list:
    return [b[key] for b in bars]


def test_both_readings_are_the_kernels_rounded_values():
    bars = _bars(220)
    sig = atr.compute(bars, _ASOF)
    assert sig is not None and sig.kind == "atr" and sig.label == "ATR(14)"
    raw = kernel.atr(_col(bars, "high"), _col(bars, "low"), _col(bars, "close"), 14)
    pct = kernel.atr_pct(raw, _col(bars, "close"))
    m = _by_key(sig)
    assert list(m) == ["atr", "atr_pct"]
    assert m["atr"].value == kernel.round_value(raw[-1], 4) and m["atr"].value is not None
    assert m["atr_pct"].value == kernel.round_value(pct[-1], 2) and m["atr_pct"].value is not None
    assert (m["atr"].label, m["atr"].unit) == ("ATR(14)", "price")
    assert (m["atr_pct"].label, m["atr_pct"].unit) == ("ATR%(14)", None)  # scale-free, printed raw
    assert m["atr"].note is None and m["atr_pct"].note is None


def test_no_events_no_headline_and_the_basis_shows_the_work():
    bars = _bars(220)
    sig = atr.compute(bars, _ASOF)
    assert sig.events == [] and sig.headline is None and sig.series == []
    assert atr.WINDOW_BARS == 69  # the plan's reference window for ATR(14)
    assert sig.basis.source == "fact_price_eod"
    assert sig.basis.params == {"period": 14, "lookback_days": 300, "window_bars": 69}
    assert sig.basis.bars_used == 220
    assert (sig.basis.window_start, sig.basis.window_end) == (bars[0]["d"], bars[-1]["d"])
    assert sig.basis.note is None


def test_a_thin_tape_is_an_honest_gap():
    m = _by_key(atr.compute(_bars(60), _ASOF))
    for key in ("atr", "atr_pct"):
        assert m[key].value is None and m[key].note == "n/a: 60/69 bars"


def test_a_bar_missing_its_high_blanks_the_reading_with_the_kernels_note():
    bars = _bars(220)
    bars[-3] = {**bars[-3], "high": None}
    m = _by_key(atr.compute(bars, _ASOF))
    assert m["atr"].value is None and m["atr_pct"].value is None
    assert m["atr"].note.startswith(f"n/a: no high on {bars[-3]['d'].isoformat()}")


def test_no_bars_returns_none():
    assert atr.compute([], _ASOF) is None
    assert atr.compute([{"d": _ASOF, "high": None, "low": None, "close": None}], _ASOF) is None


def test_bars_after_the_asof_never_change_the_reading():
    bars = _bars(220)
    asof = bars[-1]["d"]
    future = [
        {"d": asof + timedelta(days=i + 1), "high": 500.0, "low": 1.0, "close": 2.0}
        for i in range(30)
    ]
    assert atr.compute(bars + future, asof).model_dump() == atr.compute(bars, asof).model_dump()


def test_pure_reads_only_the_bars_handed_to_it_no_lookahead():
    bars = _bars(220)
    earlier = bars[150]["d"]
    assert atr.compute(bars, earlier).model_dump() == atr.compute(bars[:151], earlier).model_dump()


def test_a_stale_tape_notes_the_basis():
    sig = atr.compute(_bars(220, end=_ASOF - timedelta(days=15)), _ASOF)
    assert sig.basis.note == "stale: last bar 15d before asof"


def test_no_verdict_instruction_or_sizing_word_in_anything_it_emits():
    for bars in (_bars(220), _bars(30), _bars(220, end=_ASOF - timedelta(days=20))):
        sig = atr.compute(bars, _ASOF)
        texts = [sig.label, sig.basis.note or ""]
        texts += [t for m in sig.metrics for t in (m.label, m.note or "")]
        texts += [str(k) for k in sig.basis.params]
        for text in texts:
            assert not _BANNED.search(text), text
