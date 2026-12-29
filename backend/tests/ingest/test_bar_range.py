"""A bar's open, high or low that cannot be right is blanked, and its close never is. Made-up prices."""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from fractions import Fraction
from uuid import UUID

import pytest

from domain.config import DEFAULT_CONFIG
from domain.enums import Grade
from domain.trading_days import is_scheduled_day
from ingest.massive_bars import parse_grouped
from ingest.prices.bar_range import CLOSE_OUTSIDE, INVERTED, NOT_A_PRICE, checked_range
from ingest.prices.eod_loader import parse_yahoo_chart
from ingest.prices.gap_fill import REASON_TONIGHT, FillBar
from signals.volume_breakout import score

NAN = float("nan")
SESSION = date(2026, 12, 17)


@pytest.mark.parametrize(
    ("bar", "want"),
    [
        ((10.0, 11.0, 9.0, 10.5), (10.0, 11.0, 9.0, None)),
        ((0, 11.0, 9.0, 10.5), (None, 11.0, 9.0, NOT_A_PRICE)),
        ((10.0, 11.0, 0.0, 10.5), (10.0, 11.0, None, NOT_A_PRICE)),
        ((10.0, -1, 9.0, 10.5), (10.0, None, 9.0, NOT_A_PRICE)),
        ((NAN, 11.0, 9.0, 10.5), (None, 11.0, 9.0, NOT_A_PRICE)),
        ((10.0, 9.0, 11.0, 10.0), (None, None, None, INVERTED)),
        ((10.0, 11.0, 9.0, 22.0), (None, None, None, CLOSE_OUTSIDE)),
        ((10.0, 11.0, 9.0, 4.5), (None, None, None, CLOSE_OUTSIDE)),
        ((0, 11.0, 9.0, 22.0), (None, None, None, CLOSE_OUTSIDE)),
        ((10.0, 11.0, None, 22.0), (None, None, None, CLOSE_OUTSIDE)),
        ((None, None, None, 10.5), (None, None, None, None)),  # not sent is not a contradiction
        ((10.0, None, 9.0, 10.5), (10.0, None, 9.0, None)),
    ],
)
def test_the_rule(bar, want):
    assert tuple(checked_range(*bar)) == want


@pytest.mark.parametrize(
    ("close", "edge", "past"), [(1.0, 0.991, 0.989), (100.0, 99.51, 99.49)], ids=["cent", "0.5%"]
)
def test_a_close_may_round_past_its_range_by_a_cent_or_half_a_percent(close, edge, past):
    assert checked_range(None, edge, None, close).why is None
    assert checked_range(None, past, None, close).why == CLOSE_OUTSIDE
    assert checked_range(None, None, 2 * close - edge, close).why is None
    assert checked_range(None, None, 2 * close - past, close).why == CLOSE_OUTSIDE


def _yahoo(bars):
    """Yahoo's chart answer for ``(day, open, high, low, close)`` rows."""
    at = [datetime(2026, 12, b[0], 14 + i, tzinfo=timezone.utc) for i, b in enumerate(bars)]
    ts = [int(t.timestamp()) for t in at]
    quote = {k: [b[j] for b in bars] for j, k in enumerate(("open", "high", "low", "close"), 1)}
    quote["volume"] = [1000] * len(bars)
    return parse_yahoo_chart(
        {"chart": {"result": [{"timestamp": ts, "indicators": {"quote": [quote]}}]}}
    )


def test_yahoos_reader_blanks_and_reports_and_keeps_the_close():
    rows = _yahoo([(15, 10, 11, 9, 10.5), (16, 0, 11, 9, 10.5), (17, 10, 11, 9, 22.0)])
    assert [(r["open"], r["high"], r["low"], r["close"], r["volume"]) for r in rows] == [
        (10, 11, 9, 10.5, 1000),
        (None, 11, 9, 10.5, 1000),
        (None, None, None, 22.0, 1000),
    ]
    assert rows.refused_ranges == {
        date(2026, 12, 16): NOT_A_PRICE,
        date(2026, 12, 17): CLOSE_OUTSIDE,
    }
    assert rows.refused_closes == ()


def test_a_day_sent_twice_is_judged_by_the_bar_kept():
    bad, good = (16, 10, 11, 9, 22.0), (16, 10, 11, 9, 10.5)
    assert _yahoo([bad, good]).refused_ranges == {}
    assert _yahoo([good, bad]).refused_ranges == {date(2026, 12, 16): CLOSE_OUTSIDE}


def test_massives_bar_is_checked_where_it_becomes_a_stored_one():
    row = {"T": "ZQ00", "o": 10, "h": 11, "l": 9, "c": 22, "v": 500}
    bar = parse_grouped(json.dumps({"results": [row]}), session=SESSION).bars["ZQ00"]
    fill = FillBar.of(bar, SESSION, vendor_symbol="ZQ00", reason=REASON_TONIGHT, factor=Fraction(1))
    assert fill.range_refused == CLOSE_OUTSIDE
    assert fill.bar() == {
        "d": SESSION,
        "open": None,
        "high": None,
        "low": None,
        "close": Decimal(22),
        "volume": Decimal(500),
    }


def test_a_bar_on_two_price_scales_no_longer_cuts_a_breakouts_grade():
    """The day's range on twice the close's scale reads as a close far below its low."""
    days = [r["d"] for r in _session_bars()]
    before = _session_bars(high=25.0, low=24.0)
    ohl = checked_range(before[-1]["open"], 25.0, 24.0, before[-1]["close"])
    after = _session_bars(open=ohl.open, high=ohl.high, low=ohl.low)
    sid = UUID(int=1)
    assert score(before, sid, days[-1], DEFAULT_CONFIG).grade is Grade.FLIP
    assert score(after, sid, days[-1], DEFAULT_CONFIG).grade is Grade.CORE


def _session_bars(**last):
    span = [date(2026, 1, 2) + timedelta(days=n) for n in range(200)]
    days = [d for d in span if is_scheduled_day(d)]
    bars = [
        {"d": d, "open": 10.0, "high": 10.2, "low": 9.8, "close": 10.0, "volume": 100.0}
        for d in days
    ]
    bars[-1] |= {"open": 10.5, "high": 12.1, "low": 10.4, "close": 12.0, "volume": 400.0} | last
    return bars
