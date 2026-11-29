"""Daily bars to weekly bars."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from indicators import parse_spec, serve
from indicators.resample import to_weekly


def _bar(d: date, o: float, h: float, lo: float, c: float, v: int) -> dict:
    return {"d": d, "open": o, "high": h, "low": lo, "close": c, "volume": v}


MON = date(2026, 11, 16)


def _two_weeks() -> list[dict]:
    week1 = [
        _bar(MON, 10, 11, 9, 10.5, 100),
        _bar(MON + timedelta(1), 10.5, 12, 10, 11.5, 200),
        _bar(MON + timedelta(2), 11.5, 11.8, 8.5, 9.0, 300),
        _bar(MON + timedelta(3), 9.0, 9.5, 8.8, 9.2, 400),
        _bar(MON + timedelta(4), 9.2, 10.1, 9.1, 10.0, 500),
    ]
    week2 = [
        _bar(MON + timedelta(7), 10.0, 10.4, 9.9, 10.2, 10),
        _bar(MON + timedelta(8), 10.2, 10.9, 10.1, 10.8, 20),
        _bar(MON + timedelta(9), 10.8, 11.0, 10.3, 10.4, 30),
    ]
    return week1 + week2


def test_weekly_ohlcv_and_dating():
    w1, w2 = to_weekly(_two_weeks())
    assert w1 == {
        "d": MON + timedelta(4),
        "week_start": MON,
        "open": 10,
        "high": 12,
        "low": 8.5,
        "close": 10.0,
        "volume": 1500,
        "sessions": 5,
        "partial": False,
        "label": "week of 2026-11-16",
    }
    assert w2["d"] == MON + timedelta(9)  # dated by the last session present
    assert (w2["open"], w2["high"], w2["low"], w2["close"], w2["volume"]) == (
        10.0,
        11.0,
        9.9,
        10.4,
        60,
    )
    assert w2["sessions"] == 3


def test_last_week_partial_by_the_friday_rule_and_the_caller():
    *_, last = to_weekly(_two_weeks())
    assert last["partial"] is True
    assert last["label"] == "week of 2026-11-23, partial: 3 sessions"
    assert to_weekly(_two_weeks(), last_week_complete=True)[-1]["partial"] is False
    # A week holding its Friday is complete by default; the caller can still say it is not.
    full_week = _two_weeks()[:5]
    assert to_weekly(full_week)[-1]["partial"] is False
    assert to_weekly(full_week, last_week_complete=False)[-1]["partial"] is True
    one = to_weekly(_two_weeks()[:6])[-1]
    assert one["label"] == "week of 2026-11-23, partial: 1 session"


def test_only_the_last_week_can_be_partial():
    bars = _two_weeks()
    bars = [b for b in bars if b["d"] != MON + timedelta(4)]  # a holiday Friday mid-series
    weeks = to_weekly(bars)
    assert [w["partial"] for w in weeks] == [False, True]
    assert weeks[0]["d"] == MON + timedelta(3) and weeks[0]["sessions"] == 4


def test_missing_values_are_never_filled():
    bars = _two_weeks()
    bars[1] = {**bars[1], "high": None}
    bars[2] = {**bars[2], "volume": None}
    bars[0] = {**bars[0], "open": None}
    w1, w2 = to_weekly(bars)
    assert (w1["open"], w1["high"], w1["low"], w1["volume"]) == (None, None, 8.5, None)
    assert w1["close"] == 10.0
    assert w2["high"] == 11.0


def test_bars_must_ascend():
    bars = _two_weeks()
    with pytest.raises(ValueError, match="strictly ascending"):
        to_weekly([bars[1], bars[0]])
    with pytest.raises(ValueError, match="strictly ascending"):
        to_weekly([bars[0], bars[0]])


def test_week_crossing_a_year_boundary_groups_by_monday():
    days = [date(2025, 12, 29) + timedelta(i) for i in range(5)]  # Mon Dec 29 .. Fri Jan 2
    weeks = to_weekly([_bar(d, 1, 2, 0.5, 1.5, 1) for d in days])
    assert len(weeks) == 1 and weeks[0]["sessions"] == 5 and weeks[0]["d"] == date(2026, 1, 2)


def test_serve_weekly_draws_weekly_bars_with_the_partial_label():
    res = serve(
        _two_weeks(), [parse_spec("sma(2)")], timeframe="weekly", points=5, asof=MON + timedelta(9)
    )
    assert [b["sessions"] for b in res.bars] == [5, 3]
    assert res.bars[-1]["label"].endswith("partial: 3 sessions")
    assert res.lines[0].values == [None, round((10.0 + 10.4) / 2, 4)]
    assert res.basis.bars_used == 2 and res.basis.daily_bars_used == 8
