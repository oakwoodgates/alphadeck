"""The indicator math against first principles.

The references here are written independently of ``indicators.kernel`` in exact rational arithmetic
(``fractions.Fraction``), and with the classic textbook algebra where the kernel uses an equivalent form (RSI as
100 - 100 / (1 + RS)). A float result is compared to the exact reference with ``rel_tol=1e-12``: the kernel runs
at most ~600 floating-point steps, each with relative error 2^-53 (~1.1e-16), and the recursions are
contractive, so 1e-12 is the float-rounding bound, not a fitted tolerance.

Because of the windowed seed, a kernel value can differ slightly from a book's running-recursion table. Where
that matters the test asserts against the windowed reference, and separately asserts the gap to the classic
running recursion is within the bound the seed weight implies: (1 - alpha)^(L - p) <= e^-4 times the input
range (both the window's seed and the running value at that point are means of inputs, so they differ by at
most the range).
"""

from __future__ import annotations

import math
from datetime import date, timedelta
from fractions import Fraction

import pytest

from indicators import kernel
from indicators.catalog import CATALOG, SpecError, bind, parse_spec
from indicators.serve import serve
from tests.indicators._walk import ohlcv_walk

REL = 1e-12  # float rounding over <= ~600 contractive steps (module docstring)

# --- exact references ----------------------------------------------------------------------------------


def ref_ema_window(xs: list[float], p: int) -> Fraction:
    a = Fraction(2, p + 1)
    e = sum(Fraction(x) for x in xs[:p]) / p
    for x in xs[p:]:
        e = a * Fraction(x) + (1 - a) * e
    return e


def ref_wilder_window(xs: list[Fraction], p: int) -> Fraction:
    a = sum(xs[:p], Fraction(0)) / p
    for x in xs[p:]:
        a = (a * (p - 1) + x) / p
    return a


def ref_rsi_window(closes: list[float], p: int) -> Fraction | None:
    cs = [Fraction(c) for c in closes]
    gains = [max(cs[i] - cs[i - 1], Fraction(0)) for i in range(1, len(cs))]
    losses = [max(cs[i - 1] - cs[i], Fraction(0)) for i in range(1, len(cs))]
    g, loss = ref_wilder_window(gains, p), ref_wilder_window(losses, p)
    if g == 0 and loss == 0:
        return None
    if loss == 0:
        return Fraction(100)
    return 100 - Fraction(100) / (1 + g / loss)  # Wilder's printed form


def ref_atr_window(rows: list[tuple[float, float, float]], p: int) -> Fraction:
    trs = []
    for i in range(1, len(rows)):
        h, lo, _ = (Fraction(v) for v in rows[i])
        pc = Fraction(rows[i - 1][2])
        trs.append(max(h - lo, abs(h - pc), abs(lo - pc)))
    return ref_wilder_window(trs, p)


def _close(a: float | None, b: Fraction | float | None) -> bool:
    if a is None or b is None:
        return a is None and b is None
    return math.isclose(a, float(b), rel_tol=REL, abs_tol=1e-12)


@pytest.fixture(scope="module")
def walk() -> list[dict]:
    return ohlcv_walk(400)


# --- windows -------------------------------------------------------------------------------------------


def test_reference_windows_follow_the_formula():
    # L = p + ceil(4 / -ln(1 - alpha)); RSI and ATR add the one prior close their first difference needs.
    # Wilder(14): 4 / -ln(13/14) = 53.98 -> 54; 14 + 54 = 68; +1 = 69.
    assert kernel.rsi_window(14) == 69
    assert kernel.atr_window(14) == 69
    # EMA(26): 4 / -ln(25/27) = 51.97 -> 52 -> 78. EMA(9): 4 / -ln(0.8) = 17.93 -> 18 -> 27.
    # MACD(12,26,9) signal: 78 + 27 - 1 = 104.
    assert kernel.ema_window(26) == 78 and kernel.ema_window(9) == 27
    assert kernel.macd_windows(12, 26, 9) == (78, 104)
    # EMA(50): 4 / -ln(49/51) = 99.99 -> 100 -> 150. EMA(200): 4 / -ln(199/201) = 399.997 -> 400 -> 600.
    assert kernel.ema_window(50) == 150
    assert kernel.ema_window(200) == 600
    assert kernel.SEED_EFOLDS == 4


@pytest.mark.parametrize("p", [2, 3, 9, 12, 14, 26, 50, 100, 200])
def test_window_is_the_least_that_bounds_the_seed_weight(p: int):
    for alpha, window in ((2 / (p + 1), kernel.ema_window(p)), (1 / p, kernel.wilder_window(p))):
        steps = window - p
        bound = math.exp(-kernel.SEED_EFOLDS)
        assert (1 - alpha) ** steps <= bound * (1 + 1e-12)
        assert (1 - alpha) ** (steps - 1) > bound


# --- SMA and Bollinger ---------------------------------------------------------------------------------


def test_sma_hand_worked():
    assert kernel.sma([1.0, 2.0, 3.0, 4.0, 5.0], 3) == [None, None, 2.0, 3.0, 4.0]


def test_bollinger_textbook_population_sd():
    # The classic population example: mean 5, population standard deviation exactly 2.
    xs = [2.0, 4.0, 4.0, 4.0, 5.0, 5.0, 7.0, 9.0]
    upper, middle, lower, width = kernel.bollinger(xs, 8, 2.0)
    assert (upper[-1], middle[-1], lower[-1]) == (9.0, 5.0, 1.0)
    assert width[-1] == 160.0  # (9 - 1) / 5 * 100
    assert upper[:-1] == [None] * 7


def test_bollinger_matches_exact_reference(walk):
    closes = [b["close"] for b in walk]
    upper, middle, lower, width = kernel.bollinger(closes, 20, 2.5)
    for t in range(19, len(closes)):
        w = [Fraction(c) for c in closes[t - 19 : t + 1]]
        m = sum(w) / 20
        var = sum((x - m) ** 2 for x in w) / 20
        sd = math.sqrt(var)  # the square root itself is float
        assert _close(middle[t], m)
        assert math.isclose(upper[t], float(m) + 2.5 * sd, rel_tol=REL)
        assert math.isclose(lower[t], float(m) - 2.5 * sd, rel_tol=REL)
        assert math.isclose(width[t], 5 * sd / float(m) * 100, rel_tol=1e-10)


# --- EMA -----------------------------------------------------------------------------------------------


def test_ema_constant_series_is_the_constant():
    xs = [7.25] * 50
    out = kernel.ema(xs, 5)
    window = kernel.ema_window(5)
    assert out[: window - 1] == [None] * (window - 1)
    assert all(v == 7.25 for v in out[window - 1 :])


@pytest.mark.parametrize("p", [2, 5, 20, 50])
def test_ema_matches_exact_windowed_reference(walk, p: int):
    closes = [b["close"] for b in walk]
    window = kernel.ema_window(p)
    out = kernel.ema(closes, p)
    for t in range(len(closes)):
        if t < window - 1:
            assert out[t] is None
        else:
            assert _close(out[t], ref_ema_window(closes[t - window + 1 : t + 1], p))


@pytest.mark.parametrize("p", [5, 20, 50])
def test_ema_gap_to_running_recursion_within_seed_bound(walk, p: int):
    closes = [b["close"] for b in walk]
    alpha = 2 / (p + 1)
    window = kernel.ema_window(p)
    running = [None] * len(closes)
    e = math.fsum(closes[:p]) / p
    running[p - 1] = e
    for t in range(p, len(closes)):
        e = alpha * closes[t] + (1 - alpha) * e
        running[t] = e
    out = kernel.ema(closes, p)
    weight = (1 - alpha) ** (window - p)
    assert weight <= math.exp(-4) * (1 + 1e-12)
    for t in range(window - 1, len(closes)):
        spread = max(closes[: t + 1]) - min(closes[: t + 1])
        assert abs(out[t] - running[t]) <= weight * spread + 1e-9  # 1e-9: float rounding only


# --- RSI -----------------------------------------------------------------------------------------------


def test_rsi_extremes_hand_worked():
    window = kernel.rsi_window(14)
    rising = [10.0 + i for i in range(window + 5)]
    falling = [200.0 - i for i in range(window + 5)]
    flat = [10.0] * (window + 5)
    assert kernel.rsi(rising, 14)[window - 1 :] == [100.0] * 6
    assert kernel.rsi(falling, 14)[window - 1 :] == [0.0] * 6
    assert kernel.rsi(flat, 14)[window - 1 :] == [None] * 6  # 0/0: never a guessed 50


def test_rsi_equal_alternating_moves_hand_worked():
    # +1, -1, +1, ...: with p = 2 Wilder's averages are a contractive mix; check the exact reference and
    # that RSI sits strictly between 0 and 100 on every window.
    closes = [10.0 + (i % 2) for i in range(40)]
    out = kernel.rsi(closes, 2)
    window = kernel.rsi_window(2)
    assert window == 1 + 2 + math.ceil(4 / math.log(2))  # 9
    for t in range(window - 1, 40):
        ref = ref_rsi_window(closes[t - window + 1 : t + 1], 2)
        assert _close(out[t], ref)
        assert 0 < out[t] < 100


@pytest.mark.parametrize("p", [2, 14, 30])
def test_rsi_matches_exact_wilder_reference(walk, p: int):
    closes = [b["close"] for b in walk]
    window = kernel.rsi_window(p)
    out = kernel.rsi(closes, p)
    for t in range(window - 1, len(closes)):
        assert _close(out[t], ref_rsi_window(closes[t - window + 1 : t + 1], p))
    assert out[: window - 1] == [None] * (window - 1)
    # RSI itself is a ratio of two Wilder averages, each within the seed bound of its running value; the
    # bound on the ratio depends on the averages' size, so the gap test is on the averages (ATR below).


# --- ATR -----------------------------------------------------------------------------------------------


def test_atr_constant_range_hand_worked():
    n = 120
    closes = [20.0] * n
    highs = [21.0] * n
    lows = [19.0] * n
    out = kernel.atr(highs, lows, closes, 14)
    window = kernel.atr_window(14)
    assert out[window - 2] is None
    assert all(v == 2.0 for v in out[window - 1 :])
    assert kernel.atr_pct(out, closes)[-1] == 10.0  # 2 / 20 * 100


def test_true_range_uses_the_prior_close_on_a_gap():
    # p = 2, window 12. Every bar has range 1 around a close of 10, except one gap up: high 15, low 14,
    # close 14.5 after a 10 close: TR = |15 - 10| = 5, then the next bar back at 10 has TR = |9.5 - 14.5| = 5.
    p = 2
    window = kernel.atr_window(p)
    rows = [(10.5, 9.5, 10.0)] * 20
    rows[15] = (15.0, 14.0, 14.5)
    highs, lows, closes = (list(c) for c in zip(*rows))
    out = kernel.atr(highs, lows, closes, p)
    for t in range(window - 1, 20):
        assert _close(out[t], ref_atr_window(rows[t - window + 1 : t + 1], p))
    # Hand-worked at t = 16 (TRs ..., 1, 5, 5): every earlier average is 1, then (1 + 5) / 2 = 3, then
    # (3 + 5) / 2 = 4.
    assert out[15] == 3.0 and out[16] == 4.0


@pytest.mark.parametrize("p", [2, 14, 50])
def test_atr_matches_exact_reference_and_running_recursion(walk, p: int):
    rows = [(b["high"], b["low"], b["close"]) for b in walk]
    highs, lows, closes = (list(c) for c in zip(*rows))
    window = kernel.atr_window(p)
    out = kernel.atr(highs, lows, closes, p)
    for t in range(window - 1, len(rows)):
        assert _close(out[t], ref_atr_window(rows[t - window + 1 : t + 1], p))
    # Classic running ATR from the series start: seed with the first p true ranges, then Wilder.
    trs = [
        max(h - lo, abs(h - closes[i - 1]), abs(lo - closes[i - 1]))
        for i, (h, lo, _) in enumerate(rows)
        if i > 0
    ]
    running: list[float | None] = [None] * len(rows)
    a = math.fsum(trs[:p]) / p
    running[p] = a
    for i in range(p, len(trs)):
        a = (a * (p - 1) + trs[i]) / p
        running[i + 1] = a
    weight = (1 - 1 / p) ** (window - 1 - p)
    assert weight <= math.exp(-4) * (1 + 1e-12)
    for t in range(window - 1, len(rows)):
        spread = max(trs[:t]) - min(trs[:t])
        assert abs(out[t] - running[t]) <= weight * spread + 1e-9  # 1e-9: float rounding only


# --- MACD ----------------------------------------------------------------------------------------------


def test_macd_matches_exact_reference(walk):
    closes = [b["close"] for b in walk]
    fast, slow, sig = 12, 26, 9
    line_w, sig_w = kernel.macd_windows(fast, slow, sig)
    line, signal, hist = kernel.macd(closes, fast, slow, sig)
    wf, ws, wsig = kernel.ema_window(fast), kernel.ema_window(slow), kernel.ema_window(sig)
    ref_line: list[Fraction | None] = [None] * len(closes)
    for t in range(line_w - 1, len(closes)):
        f = ref_ema_window(closes[t - wf + 1 : t + 1], fast)
        s = ref_ema_window(closes[t - ws + 1 : t + 1], slow)
        ref_line[t] = f - s
        assert _close(line[t], ref_line[t])
    assert line[: line_w - 1] == [None] * (line_w - 1)
    for t in range(sig_w - 1, len(closes)):
        # The signal is an EMA over the (float) line values, each windowed itself.
        ref_sig = ref_ema_window(line[t - wsig + 1 : t + 1], sig)
        assert _close(signal[t], ref_sig)
        assert math.isclose(hist[t], line[t] - signal[t], rel_tol=0, abs_tol=0)
    assert signal[: sig_w - 1] == [None] * (sig_w - 1)


# --- missing inputs and rounding -----------------------------------------------------------------------


def test_missing_close_blanks_exactly_the_windows_that_hold_it(walk):
    closes = [b["close"] for b in walk]
    gapped = list(closes)
    j = 200
    gapped[j] = None
    for fn, window in (
        (lambda xs: kernel.sma(xs, 20), 20),
        (lambda xs: kernel.ema(xs, 20), kernel.ema_window(20)),
        (lambda xs: kernel.rsi(xs, 14), kernel.rsi_window(14)),
    ):
        clean, holed = fn(closes), fn(gapped)
        for t in range(len(closes)):
            if j <= t <= j + window - 1:
                assert holed[t] is None
            else:
                assert holed[t] == clean[t]


def test_missing_high_blanks_atr_windows_and_says_why(walk):
    bars = [dict(b) for b in walk]
    bars[300]["high"] = None
    window = kernel.atr_window(14)
    out = kernel.atr(
        [b["high"] for b in bars], [b["low"] for b in bars], [b["close"] for b in bars], 14
    )
    assert all(out[t] is None for t in range(300, 300 + window))
    assert out[299] is not None and out[300 + window] is not None
    res = serve(bars, [parse_spec("atr")], points=150, asof=bars[-1]["d"])
    notes = res.lines[0].notes
    assert any(n.startswith(f"n/a: no high on {bars[300]['d'].isoformat()}") for n in notes)


def test_rounding_happens_once_with_catalog_decimals():
    assert kernel.round_values([28.449999, 28.45001, None], 1) == [28.4, 28.5, None]
    zero = kernel.round_value(-0.00001, 4)
    assert zero == 0.0 and math.copysign(1, zero) == 1.0
    assert {ln.key: ln.decimals for ln in CATALOG["atr"].lines} == {"atr": 4, "atr_pct": 2}
    assert CATALOG["rsi"].lines[0].decimals == 1 and CATALOG["rsi"].lines[0].unit is None
    assert CATALOG["bollinger"].lines[-1].key == "width"
    assert (
        CATALOG["bollinger"].lines[-1].decimals == 2 and CATALOG["bollinger"].lines[-1].unit is None
    )
    assert all(ln.decimals == 4 for ln in CATALOG["macd"].lines)


# --- parse_spec ----------------------------------------------------------------------------------------


def test_parse_spec_defaults_and_numbers():
    assert parse_spec("rsi").key == "rsi(14)"
    assert parse_spec(" RSI ( 21 ) ").key == "rsi(21)"
    assert parse_spec("sma(50.0)").key == "sma(50)"
    assert parse_spec("sma(50.00)").key == "sma(50)"
    assert parse_spec("sma(50.000)").key == "sma(50)"
    assert parse_spec("macd()").params == {"fast": 12, "slow": 26, "signal": 9}
    assert parse_spec("macd(8)").key == "macd(8,26,9)"
    assert parse_spec("bollinger(20,2.5)").label == "Bollinger(20,2.5)"
    assert parse_spec("rsi(14)").window == 69
    assert bind("ema", period=200).window == 600


@pytest.mark.parametrize(
    "text, words",
    [
        ("rsi(1)", "whole number from 2 to 50"),
        ("rsi(51)", "whole number from 2 to 50"),
        ("rsi(14.5)", "whole number from 2 to 50"),
        ("sma(50.)", "whole number from 2 to 400"),
        ("sma(50.5)", "whole number from 2 to 400"),
        ("sma(.0)", "whole number from 2 to 400"),
        ("bollinger(20,9)", "number from 0.5 to 4"),
        ("bollinger(20,nan)", "number from 0.5 to 4"),
        ("macd(30,20)", "fast period must be less than its slow period"),
        ("rsi(14,3)", "at most 1 number"),
        ("wobble(3)", "unknown indicator"),
        ("rsi(", "cannot read"),
    ],
)
def test_parse_spec_errors_name_the_range(text: str, words: str):
    with pytest.raises(SpecError, match=words.replace("(", r"\(")):
        parse_spec(text)


# --- serve ---------------------------------------------------------------------------------------------


def test_thin_series_is_none_with_the_note(walk):
    res = serve(
        walk[:50], [parse_spec("rsi"), parse_spec("sma(20)")], points=50, asof=walk[49]["d"]
    )
    rsi_line, sma_line = res.lines
    assert rsi_line.values == [None] * 50 and rsi_line.notes == ["n/a: 50/69 bars"]
    assert sma_line.values[19] is not None and sma_line.values[18] is None
    assert sma_line.notes[0].startswith("n/a: 1/20 bars at ")
    empty = serve([], [parse_spec("rsi")], points=10, asof=date(2026, 11, 27))
    assert empty.lines[0].notes == ["n/a: 0/69 bars"] and empty.basis.stale == "no price bars"


def test_trimming_never_changes_a_value(walk):
    specs = [parse_spec(s) for s in ("rsi", "macd", "bollinger", "atr", "ema(50)", "sma(50)")]
    asof = walk[-1]["d"]
    long = serve(walk, specs, points=400, asof=asof)
    short = serve(walk, specs, points=63, asof=asof)
    for a, b in zip(long.lines, short.lines, strict=True):
        assert a.values[-63:] == b.values
    assert short.bars == long.bars[-63:]
    assert short.basis.window_start == walk[-63]["d"]


def test_bars_after_the_asof_are_dropped(walk):
    asof = walk[300]["d"]
    res = serve(walk, [parse_spec("rsi")], points=500, asof=asof)
    cut = serve(walk[:301], [parse_spec("rsi")], points=500, asof=asof)
    assert res.bars[-1]["d"] == asof and res.lines[0].values == cut.lines[0].values


def test_stale_note_past_ten_days(walk):
    last = walk[-1]["d"]
    assert serve(walk, [], points=5, asof=last + timedelta(days=10)).basis.stale is None
    stale = serve(walk, [], points=5, asof=last + timedelta(days=11)).basis.stale
    assert stale == (
        f"stale: the last bar is {last.isoformat()}, 11 days before the as-of "
        f"{(last + timedelta(days=11)).isoformat()}"
    )


def test_rsi_cross_event_and_state_are_literal_and_dated():
    # Up 1 a day for 110 bars, then down 3 a day: RSI(14) falls through 70 and then through 30.
    start = date(2025, 1, 6)
    closes = [100.0 + i for i in range(110)] + [209.0 - 3 * i for i in range(1, 30)]
    bars = []
    d = start
    for c in closes:
        while d.weekday() >= 5:
            d += timedelta(days=1)
        bars.append({"d": d, "open": c, "high": c + 1, "low": c - 1, "close": c, "volume": 1})
        d += timedelta(days=1)
    res = serve(bars, [parse_spec("rsi")], points=len(bars), asof=bars[-1]["d"])
    values = res.lines[0].values
    first_below = next(t for t, v in enumerate(values) if v is not None and v < 30)
    first_under_70 = next(t for t, v in enumerate(values) if v is not None and v < 70)
    labels = [(e.d, e.label) for e in res.events]
    assert labels == [
        (bars[first_under_70]["d"], "RSI(14) crossed below 70"),
        (bars[first_below]["d"], "RSI(14) crossed below 30"),
    ]
    assert [(s.label, s.since, s.since_open_ended) for s in res.states] == [
        ("RSI(14) below 30", bars[first_below]["d"], False)
    ]


def test_no_crossing_is_stated_across_a_gap():
    left = [1.0, 2.0, None, -1.0, -2.0]
    from indicators.serve import Event, State, _Relation, _walk

    events: list[Event] = []
    states: list[State] = []
    dates = [date(2026, 1, 5) + timedelta(days=i) for i in range(5)]
    _walk(_Relation("x", "x", left, [0.0] * 5, "X", "0", (1, -1)), dates, 0, events, states)
    assert events == []
    assert [(s.label, s.since, s.since_open_ended) for s in states] == [
        ("X below 0", dates[3], True)
    ]


def test_no_state_when_last_bar_is_equal_and_touch_and_return_keeps_semantics():
    from indicators.serve import Event, State, _Relation, _walk

    dates = [date(2026, 1, 5) + timedelta(days=i) for i in range(4)]

    # Last bar lands on exact equality (side == 0): no "below" state emitted.
    events: list[Event] = []
    states: list[State] = []
    _walk(
        _Relation("rsi(14)", "rsi", [28.0, 30.0], [30.0, 30.0], "RSI(14)", "30", (-1,)),
        dates[:2],
        0,
        events,
        states,
    )
    assert events == []
    assert states == []

    # Touch-and-return: below -> equal -> below is not a crossing, and keeps the run's original start.
    events, states = [], []
    _walk(
        _Relation("rsi(14)", "rsi", [28.0, 30.0, 29.0], [30.0, 30.0, 30.0], "RSI(14)", "30", (-1,)),
        dates[:3],
        0,
        events,
        states,
    )
    assert events == []
    assert [(s.label, s.since, s.since_open_ended) for s in states] == [
        ("RSI(14) below 30", dates[0], True)
    ]

    # Crossing through an equal bar stamps the first bar on the far side.
    events, states = [], []
    _walk(
        _Relation("x", "x", [-1.0, 0.0, 1.0], [0.0, 0.0, 0.0], "X", "0", (1, -1)),
        dates[:3],
        0,
        events,
        states,
    )
    assert [(e.d, e.label) for e in events] == [(dates[2], "X crossed above 0")]
    assert [(s.label, s.since, s.since_open_ended) for s in states] == [
        ("X above 0", dates[2], False)
    ]

    # End-to-end serve(): Close > SMA(2) on bar 1 (12 > 11), then Close == SMA(2) on bar 2 (12 == 12).
    bars = [
        {"d": dates[i], "open": c, "high": c, "low": c, "close": c, "volume": 1}
        for i, c in enumerate([10.0, 12.0, 12.0])
    ]
    at_equal = serve(bars, [parse_spec("sma(2)")], points=3, asof=dates[2])
    assert at_equal.lines[0].values == [None, 11.0, 12.0]
    assert at_equal.states == []
    # Next bar moves back above (14 > 13): touch-and-return, no crossing, original run preserved.
    bars.append(
        {"d": dates[3], "open": 14.0, "high": 14.0, "low": 14.0, "close": 14.0, "volume": 1}
    )
    returned = serve(bars, [parse_spec("sma(2)")], points=4, asof=dates[3])
    assert returned.events == []
    assert [(s.label, s.since, s.since_open_ended) for s in returned.states] == [
        ("Close above SMA(2)", dates[1], True)
    ]
