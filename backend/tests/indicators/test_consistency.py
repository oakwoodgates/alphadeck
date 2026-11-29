"""The warm-up rule as a property: a value depends only on the L bars ending at it.

A seeded 900-bar OHLCV walk; every catalog indicator at its default, min and max parameters; slices
``bars[s:e]`` with s in {0, 1, 7, 50, L-1, L, L+13} and e in {n, n-1, n-37}. At every shared bar where both the
slice and the full series are set the floats are exactly equal and the rounded wire values are equal, and a
slice slot is ``None`` exactly when fewer than L bars end at it. Weekly: daily reads starting on different
Mondays give identical completed weeks, and identical indicator values on them.
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from indicators.catalog import CATALOG, BoundSpec, Indicator
from indicators.kernel import round_values
from indicators.resample import to_weekly
from tests.indicators._walk import ohlcv_walk

N = 900
WALK = ohlcv_walk(N)


def _series(bars: list[dict]) -> dict[str, list]:
    return {k: [b[k] for b in bars] for k in ("open", "high", "low", "close", "volume")}


def _param_sets(ind: Indicator) -> list[tuple[str, dict[str, float]]]:
    sets = [
        ("default", {p.key: p.default for p in ind.params}),
        ("min", {p.key: p.min for p in ind.params}),
        ("max", {p.key: p.max for p in ind.params}),
    ]
    for _, params in sets:
        assert ind.check(params) is None, f"{ind.name} {params} fails its own check"
    return sets


CASES = [
    pytest.param(ind, params, id=f"{ind.name}-{label}")
    for ind in CATALOG.values()
    for label, params in _param_sets(ind)
]


@pytest.mark.parametrize("ind, params", CASES)
def test_slices_agree_with_the_full_series(ind: Indicator, params: dict[str, float]):
    spec = BoundSpec(ind, params)
    full = spec.compute(_series(WALK))
    windows = spec.line_windows()
    big = spec.window
    assert big + 13 < N - 37, "the walk is too short for this window"
    for s in sorted({0, 1, 7, 50, big - 1, big, big + 13}):
        for e in (N, N - 1, N - 37):
            part = spec.compute(_series(WALK[s:e]))
            for line in ind.lines:
                key, window = line.key, windows[line.key]
                got, ref = part[key], full[key]
                got_r = round_values(got, line.decimals)
                ref_r = round_values(ref, line.decimals)
                assert len(got) == e - s
                for i, v in enumerate(got):
                    j = s + i
                    # No input is missing on the walk and no value is undefined on it, so a slot is blank
                    # exactly in its warm-up.
                    assert (v is None) == (i + 1 < window), (key, s, e, i)
                    assert (ref[j] is None) == (j + 1 < window), (key, j)
                    if v is not None and ref[j] is not None:
                        assert v == ref[j], (key, s, e, i)  # exact float equality
                        assert got_r[i] == ref_r[j]


def test_weekly_slices_from_different_mondays_agree():
    mondays = [i for i, b in enumerate(WALK) if b["d"].weekday() == 0]
    starts = [mondays[0], mondays[1], mondays[7], mondays[30]]
    full = to_weekly(WALK)
    by_date = {w["d"]: w for w in full}
    rsi = BoundSpec(CATALOG["rsi"], {"period": 2})
    sma = BoundSpec(CATALOG["sma"], {"period": 4})
    full_rsi = dict(zip([w["d"] for w in full], rsi.compute(_series(full))["rsi"]))
    full_sma = dict(zip([w["d"] for w in full], sma.compute(_series(full))["sma"]))
    for s in starts:
        for e in (N, N - 3, N - 11):  # end mid-week too, so the last week is sometimes partial
            weeks = to_weekly(WALK[s:e])
            assert weeks[0]["week_start"] == WALK[s]["d"]
            completed = [w for w in weeks if not w["partial"]]
            assert completed, "no completed week"
            for w in completed:
                assert w == by_date[w["d"]]
            part_rsi = rsi.compute(_series(weeks))["rsi"]
            part_sma = sma.compute(_series(weeks))["sma"]
            for w, a, b in zip(weeks, part_rsi, part_sma, strict=True):
                if w["partial"]:
                    continue
                if a is not None:
                    assert a == full_rsi[w["d"]]
                if b is not None:
                    assert b == full_sma[w["d"]]


def test_walk_is_weekday_only_and_ascending():
    assert all(b["d"].weekday() < 5 for b in WALK)
    assert all(b["d"] - a["d"] >= timedelta(days=1) for a, b in zip(WALK, WALK[1:]))
