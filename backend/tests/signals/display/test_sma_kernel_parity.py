"""Plan ruling R3, as the overseer ruled it: the display SMA moves onto the indicator kernel's ``math.fsum`` mean.

The kernel's mean is the one definition. The old rolling sum's last bit depends on where the read starts, so a
chart line drawn from a different read could disagree with the chip at the 4th decimal on about a quarter of days;
a one-time last-decimal change in an unrecorded display value is the better trade. The contract, exactly:

- headline (key, label, glyph, detail), every event (key, date, direction, label) and the basis: identical, zero
  tolerance;
- ``ma_fast`` / ``ma_slow``, and every slot of the 50- and 200-bar series: at most ONE 4-dp step (0.0001);
- ``pct_vs_fast`` / ``pct_vs_slow``: at most ONE 2-dp step (0.01), and ONLY at an as-of where the SMA it is
  computed from (rounded to 4 dp first) moved by its one step. A pct that moves while its SMA did not, or by more
  than one step, fails;
- every other metric (``close``): identical.

The OLD arithmetic is frozen below, verbatim. Each fixture runs ``sma.compute`` twice, once with the frozen
rolling sum patched in and once on the kernel. The values that moved are counted per class and printed (run with
``-s``); nothing is widened past the contract above.
"""

from __future__ import annotations

import random
from collections import Counter
from datetime import date, timedelta

import pytest

from signals.display import sma

_ASOF = date(2026, 7, 1)
_METRICS = ("close", "ma_fast", "ma_slow", "pct_vs_fast", "pct_vs_slow")
_MA_STEP = 0.0001
_PCT_STEP = 0.01
_PCT_OF = {"pct_vs_fast": "ma_fast", "pct_vs_slow": "ma_slow"}
# The display read trims by 600 calendar days, about 410 bars: each as-of of a long walk sees that many.
_READ_BARS = 410


def _old_sma_series(closes: list[float], window: int) -> list[float | None]:
    """FROZEN: the rolling-sum SMA ``signals/display/sma.py`` used before the kernel. Do not edit."""
    out: list[float | None] = [None] * len(closes)
    total = 0.0
    for i, close in enumerate(closes):
        total += close
        if i >= window:
            total -= closes[i - window]
        if i >= window - 1:
            out[i] = total / window
    return out


def _bars(closes: list[float | None], end: date = _ASOF) -> list[dict]:
    start = end - timedelta(days=len(closes) - 1)
    return [{"d": start + timedelta(days=i), "close": c} for i, c in enumerate(closes)]


def _walk(n: int, seed: int, *, cents: bool) -> list[float]:
    rng = random.Random(seed)
    price = 20.0
    out = []
    for _ in range(n):
        price = max(1.0, price * (1.0 + rng.gauss(0.0, 0.02)))
        out.append(round(price, 2) if cents else price)
    return out


# (a) every bar fixture the existing sma tests use (tests/signals/display/test_sma.py)
_SMA_TEST_FIXTURES: dict[str, list[float | None]] = {
    "monotonic_260": [float(i) for i in range(1, 261)],
    "thin_140": [float(i) for i in range(1, 141)],
    "none_padded_60": [None] + [100.0] * 60 + [None],
    "cross_up_53": [100.0] * 50 + [90.0, 90.0, 120.0],
    "golden_cross_300": [100.0] * 210 + [50.0] * 30 + [150.0] * 60,
    "rolling_over_260": [10.0] * 200 + [100.0] * 55 + [90.0] * 5,
    "repairing_245": [100.0] * 210 + [50.0] * 30 + [150.0] * 5,
    "flat_260": [100.0] * 260,
    "stale_60": [float(i) for i in range(1, 61)],
}


def _steps(a: float, b: float, step: float) -> int:
    """How many grid steps apart, counted on the grid the values are rounded to: 15.2854 against 15.2855 is one
    step of 0.0001, though its float difference prints as 0.00010000000000065512."""
    return abs(round(a / step) - round(b / step))


class Tally:
    def __init__(self) -> None:
        self.moved: Counter[str] = Counter()
        self.outside: list[tuple[date, str, float, float]] = []

    def report(self, name: str, extra: str = "") -> None:
        counts = {k: self.moved.get(k, 0) for k in _METRICS}
        first = f" (first: {self.outside[0]!r})" if self.outside else ""
        print(
            f"\n[R3 parity] {name}: moved per class {counts}; "
            f"{len(self.outside)} outside the contract{first}{extra}"
        )


def _compute(bars: list[dict], old: bool, monkeypatch: pytest.MonkeyPatch):
    with monkeypatch.context() as m:
        if old:
            m.setattr(sma, "_sma_series", _old_sma_series)
        return sma.compute(bars, bars[-1]["d"] if bars else _ASOF)


def _compare(bars: list[dict], monkeypatch: pytest.MonkeyPatch, tally: Tally) -> None:
    """Headline, events and basis identical (hard asserts); each metric value tallied by class, and any value
    outside the contract recorded. The caller prints the tally before it asserts on it."""
    old, new = _compute(bars, True, monkeypatch), _compute(bars, False, monkeypatch)
    if old is None or new is None:
        assert old is None and new is None
        return
    assert (old.headline is None) == (new.headline is None)
    if old.headline is not None:
        assert new.headline.model_dump() == old.headline.model_dump()
    assert [(e.key, e.date, e.direction, e.label) for e in new.events] == [
        (e.key, e.date, e.direction, e.label) for e in old.events
    ]
    assert new.basis.model_dump() == old.basis.model_dump()
    o, n = {m.key: m for m in old.metrics}, {m.key: m for m in new.metrics}
    assert list(o) == list(n) == list(_METRICS)
    moved: set[str] = set()
    for key in _METRICS:
        a, b = o[key], n[key]
        assert (a.value is None) == (b.value is None), key
        assert (a.unit, a.label, a.note) == (b.unit, b.label, b.note), key
        if a.value is not None and a.value != b.value:
            moved.add(key)
            tally.moved[key] += 1
    for key in sorted(moved):
        a, b = o[key].value, n[key].value
        if key in ("ma_fast", "ma_slow"):
            ok = _steps(a, b, _MA_STEP) <= 1
        elif key in _PCT_OF:
            ok = _steps(a, b, _PCT_STEP) <= 1 and _PCT_OF[key] in moved
        else:
            ok = False  # close: identical, zero tolerance
        if not ok:
            tally.outside.append((bars[-1]["d"], key, a, b))


def _series_moved(closes: list[float]) -> int:
    """Slots of the full 50- and 200-bar series whose 4-dp value moved (every bar, not only the last)."""
    moved = 0
    for window in (sma.SMA_FAST, sma.SMA_SLOW):
        old, new = _old_sma_series(closes, window), sma._sma_series(closes, window)
        assert [v is None for v in old] == [v is None for v in new]
        for a, b in zip(old, new):
            if a is not None:
                assert _steps(a, b, _MA_STEP) <= 1, (window, a, b)
                moved += round(a, 4) != round(b, 4)
    return moved


@pytest.mark.parametrize("name", list(_SMA_TEST_FIXTURES))
def test_the_existing_sma_fixtures_hold_the_contract(name, monkeypatch):
    closes = _SMA_TEST_FIXTURES[name]
    end = _ASOF - timedelta(days=15) if name == "stale_60" else _ASOF
    bars = _bars(closes, end)
    tally = Tally()
    for t in range(1, len(bars) + 1):  # every as-of along the fixture
        _compare(bars[:t], monkeypatch, tally)
    tally.report(name)
    assert tally.outside == []


@pytest.mark.parametrize(
    ("name", "cents", "seed"),
    [("walk_full_precision_2000", False, 20261129), ("walk_two_decimal_2000", True, 20261130)],
)
def test_a_2000_bar_walk_holds_the_contract_at_every_asof(name, cents, seed, monkeypatch):
    closes = _walk(2000, seed, cents=cents)
    bars = _bars(closes)
    tally = Tally()
    for t in range(1, len(bars) + 1):  # every as-of, each reading the display read's ~410 bars
        _compare(bars[max(0, t - _READ_BARS) : t], monkeypatch, tally)
    series = _series_moved(closes)
    tally.report(
        name, f"; of {len(bars)} as-ofs; {series} of the 50/200 series slots moved at 4 dp"
    )
    assert tally.outside == []
