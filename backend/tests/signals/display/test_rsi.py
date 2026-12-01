from __future__ import annotations

import re
from datetime import date, timedelta

from indicators import kernel
from signals.display import rsi

_ASOF = date(2026, 7, 1)
_BANNED = re.compile(
    r"\b(buy|sell|exit|overbought|oversold|bullish|bearish|stop|target)\b", re.IGNORECASE
)


def _bars(closes: list[float | None], end: date = _ASOF) -> list[dict]:
    """Ascending consecutive-day bars ending at ``end`` (so the default is never stale vs _ASOF)."""
    start = end - timedelta(days=len(closes) - 1)
    return [
        {
            "d": start + timedelta(days=i),
            "open": c,
            "high": None if c is None else c + 1.0,
            "low": None if c is None else c - 1.0,
            "close": c,
            "volume": 1000.0,
        }
        for i, c in enumerate(closes)
    ]


def _swing() -> list[float]:
    """A zigzag base (RSI near 50), a 15-bar slide (RSI under 30), then a 25-bar climb (RSI over 70)."""
    base = [100.0 + (0.5 if i % 2 else -0.5) + 0.01 * i for i in range(120)]
    slide = [base[-1] - 2.0 * (i + 1) for i in range(15)]
    climb = [slide[-1] + 2.0 * (i + 1) for i in range(25)]
    return base + slide + climb


def _last_crossing(values: list[float | None], level: float, going: str) -> int | None:
    """An independent walk of the rounded series: the last bar whose side of ``level`` flips the way named,
    a bar ON the level skipped (a touch is not a crossing)."""
    prev, found = 0, None
    for t, v in enumerate(values):
        if v is None:
            prev = 0
            continue
        side = (v > level) - (v < level)
        if side == 0:
            continue
        if prev and side != prev and (side < 0) == (going == "below"):
            found = t
        prev = side
    return found


def _by_key(sig) -> dict:
    return {m.key: m for m in sig.metrics}


def test_the_reading_is_the_kernels_rounded_value():
    closes = _swing()
    sig = rsi.compute(_bars(closes), _ASOF)
    assert sig is not None and sig.kind == "rsi" and sig.label == "RSI(14)"
    m = _by_key(sig)["rsi"]
    expected = kernel.round_values(kernel.rsi(closes, 14), 1)[-1]
    assert expected is not None and m.value == expected
    assert m.label == "RSI(14)" and m.note is None
    assert m.unit is None  # scale-free: every surface prints the same raw string


def test_the_window_is_the_kernels_and_the_basis_shows_the_work():
    assert rsi.WINDOW_BARS == 69  # the plan's reference window for RSI(14)
    bars = _bars(_swing())
    sig = rsi.compute(bars, _ASOF)
    assert sig.basis.source == "fact_price_eod"
    assert sig.basis.params == {
        "period": 14,
        "low_level": 30.0,
        "high_level": 70.0,
        "lookback_days": 300,
        "window_bars": 69,
    }
    assert sig.basis.bars_used == len(bars)
    assert (sig.basis.window_start, sig.basis.window_end) == (bars[0]["d"], bars[-1]["d"])
    assert sig.basis.note is None


def test_no_headline_ever():
    for closes in (_swing(), [100.0 + i for i in range(150)], [100.0] * 30):
        assert rsi.compute(_bars(closes), _ASOF).headline is None


def test_a_thin_tape_is_an_honest_gap():
    sig = rsi.compute(_bars([100.0 + (i % 3) for i in range(50)]), _ASOF)
    m = _by_key(sig)["rsi"]
    assert m.value is None and m.note == "n/a: 50/69 bars"
    assert sig.events == []


def test_last_bar_na_notes_match_full_series_for_flat_and_missing_close():
    from indicators.serve import serve

    flat_bars = _bars([100.0] * 120)
    flat_sig = rsi.compute(flat_bars, _ASOF)
    flat_expected = serve(flat_bars, [rsi._SPEC], points=1, asof=_ASOF).lines[0].notes[0]
    assert _by_key(flat_sig)["rsi"].value is None
    assert _by_key(flat_sig)["rsi"].note == flat_expected
    assert "undefined on its window" in flat_expected

    gapped_closes: list[float | None] = [100.0 + (i % 5) for i in range(120)]
    gapped_closes[-10] = None
    gapped_bars = _bars(gapped_closes)
    gapped_sig = rsi.compute(gapped_bars, _ASOF)
    gapped_expected = serve(gapped_bars, [rsi._SPEC], points=1, asof=_ASOF).lines[0].notes[0]
    assert _by_key(gapped_sig)["rsi"].value is None
    assert _by_key(gapped_sig)["rsi"].note == gapped_expected
    assert gapped_expected.startswith(f"n/a: no close on {gapped_bars[-10]['d'].isoformat()}")


def test_no_bars_returns_none():
    assert rsi.compute([], _ASOF) is None
    assert rsi.compute(_bars([None, None]), _ASOF) is None


def test_each_crossing_is_dated_on_the_bar_it_printed_and_worded_literally():
    closes = _swing()
    bars = _bars(closes)
    rounded = kernel.round_values(kernel.rsi(closes, 14), 1)
    below = _last_crossing(rounded, 30.0, "below")
    above = _last_crossing(rounded, 70.0, "above")
    assert below is not None and above is not None and below < above
    sig = rsi.compute(bars, _ASOF)
    ev = {e.key: e for e in sig.events}
    assert set(ev) == {"cross_below_30", "cross_above_70"}
    assert ev["cross_below_30"].date == bars[below]["d"]
    assert ev["cross_below_30"].label == "RSI(14) crossed below 30"
    assert ev["cross_below_30"].direction == "down"
    assert ev["cross_above_70"].date == bars[above]["d"]
    assert ev["cross_above_70"].label == "RSI(14) crossed above 70"
    assert ev["cross_above_70"].direction == "up"


def test_bars_after_the_asof_never_change_the_reading():
    bars = _bars(_swing())
    asof = bars[-1]["d"]
    future = [
        {"d": asof + timedelta(days=i + 1), "high": 1.0, "low": 0.5, "close": 0.75}
        for i in range(30)
    ]
    assert rsi.compute(bars + future, asof).model_dump() == rsi.compute(bars, asof).model_dump()


def test_pure_reads_only_the_bars_handed_to_it_no_lookahead():
    # the reading at an EARLIER asof equals computing over ONLY the bars up to it (the PIT trims at the
    # API layer; this pins that the pure math reads nothing past the as-of it is handed)
    bars = _bars(_swing())
    cut = 130
    earlier = bars[cut]["d"]
    assert (
        rsi.compute(bars, earlier).model_dump()
        == rsi.compute(bars[: cut + 1], earlier).model_dump()
    )


def test_a_stale_tape_notes_the_basis():
    sig = rsi.compute(_bars(_swing(), end=_ASOF - timedelta(days=15)), _ASOF)
    assert sig.basis.note == "stale: last bar 15d before asof"


def test_no_verdict_or_instruction_word_in_anything_it_emits():
    fixtures = [
        _bars(_swing()),
        _bars([100.0] * 40),
        _bars([100.0] * 120),  # flat: RSI undefined on its window
        _bars(_swing(), end=_ASOF - timedelta(days=20)),
    ]
    for bars in fixtures:
        sig = rsi.compute(bars, _ASOF)
        texts = [sig.label, sig.basis.note or ""]
        texts += [t for m in sig.metrics for t in (m.label, m.note or "")]
        texts += [e.label for e in sig.events]
        texts += [str(k) for k in sig.basis.params]
        for text in texts:
            assert not _BANNED.search(text), text
