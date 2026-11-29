"""RSI and ATR compute each change and true range once per series; the floats must be bit-identical to the
straightforward per-window code they replaced, kept here verbatim as the reference. Exact ``==`` at every slot,
``None`` in the same slots, at the default, min and max periods, on a seeded walk and on series with gaps.
"""

from __future__ import annotations

import random
from collections.abc import Sequence

import pytest

from indicators import catalog, kernel

# --- the reference: the per-window implementation as it was before (do not edit) ---------------------------


def _ref_rsi_of_window(w: Sequence[float], p: int) -> float | None:
    gains = [max(w[i] - w[i - 1], 0.0) for i in range(1, len(w))]
    losses = [max(w[i - 1] - w[i], 0.0) for i in range(1, len(w))]
    g = kernel.wilder_of_window(gains, p)
    loss = kernel.wilder_of_window(losses, p)
    if g + loss == 0.0:
        return None
    return 100.0 * g / (g + loss)


def _ref_rsi(closes, p):
    return kernel.windowed(closes, kernel.rsi_window(p), lambda w: _ref_rsi_of_window(w, p))


def _ref_atr_of_window(w, p):
    trs = []
    for i in range(1, len(w)):
        high, low, _ = w[i]
        prev_close = w[i - 1][2]
        trs.append(max(high - low, abs(high - prev_close), abs(low - prev_close)))
    return kernel.wilder_of_window(trs, p)


def _ref_atr(highs, lows, closes, p):
    rows = [
        (h, lo, c) if h is not None and lo is not None and c is not None else None
        for h, lo, c in zip(highs, lows, closes, strict=True)
    ]
    return kernel.windowed(rows, kernel.atr_window(p), lambda w: _ref_atr_of_window(w, p))


# --- fixtures --------------------------------------------------------------------------------------------


def _walk(n: int, seed: int) -> tuple[list, list, list]:
    rng = random.Random(seed)
    price, highs, lows, closes = 50.0, [], [], []
    for _ in range(n):
        price = max(1.0, price * (1.0 + rng.gauss(0.0, 0.02)))
        half = abs(rng.gauss(0.0, 0.01)) * price
        closes.append(price)
        highs.append(price + half)
        lows.append(price - half)
    return highs, lows, closes


def _with_gaps(series: list, at: Sequence[int]) -> list:
    out = list(series)
    for i in at:
        out[i] = None
    return out


_GAPS = (0, 5, 140, 141, 300, 520, 899)


def _periods(name: str) -> list[int]:
    param = catalog.CATALOG[name].params[0]
    return [int(param.default), int(param.min), int(param.max)]


def _same(a: list, b: list) -> None:
    assert len(a) == len(b)
    for t, (x, y) in enumerate(zip(a, b)):
        assert (x is None) == (y is None), t
        assert x == y, (t, x, y)  # exact float equality, never approx


@pytest.mark.parametrize("p", _periods("rsi"))
def test_rsi_is_bit_identical_to_the_per_window_reference(p):
    _, _, closes = _walk(900, 20261129)
    _same(kernel.rsi(closes, p), _ref_rsi(closes, p))
    gapped = _with_gaps(closes, _GAPS)
    _same(kernel.rsi(gapped, p), _ref_rsi(gapped, p))
    flat = [100.0] * 200 + closes[:200]  # a window with no change reads None in both
    _same(kernel.rsi(flat, p), _ref_rsi(flat, p))


@pytest.mark.parametrize("p", _periods("atr"))
def test_atr_is_bit_identical_to_the_per_window_reference(p):
    highs, lows, closes = _walk(900, 20261130)
    _same(kernel.atr(highs, lows, closes, p), _ref_atr(highs, lows, closes, p))
    # a missing close, high or low each blanks every window holding that bar, never leaks a range
    gh, gl, gc = (
        _with_gaps(highs, (5, 300)),
        _with_gaps(lows, (141, 520)),
        _with_gaps(closes, (0, 899)),
    )
    _same(kernel.atr(gh, gl, gc, p), _ref_atr(gh, gl, gc, p))


def test_a_gap_blanks_the_windows_that_hold_it():
    _, _, closes = _walk(300, 7)
    gapped = _with_gaps(closes, (150,))
    out = kernel.rsi(gapped, 14)
    window = kernel.rsi_window(14)
    assert all(out[t] is None for t in range(150, 150 + window))
    assert out[150 + window] is not None and out[149] is not None
