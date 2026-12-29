from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path

import pytest

from ingest.prices.eod_loader import (
    LastPrice,
    ingest_prices,
    latest_bar_date,
    parse_stooq_csv,
    parse_yahoo_chart,
    recent_distinct_bar_count,
    recent_distinct_bar_counts,
)

_CSV = (Path(__file__).resolve().parent.parent / "fixtures" / "prices" / "DEVCO.csv").read_text(
    encoding="utf-8"
)


def test_parse_stooq_csv():
    rows = parse_stooq_csv(_CSV)
    assert len(rows) == 10
    assert rows[0]["d"] == date(2026, 5, 18)
    last = rows[-1]
    assert last["d"] == date(2026, 6, 1)
    assert last["close"] == 21.3
    assert last["volume"] == 2400000


def test_parse_yahoo_chart():
    payload = {
        "chart": {
            "result": [
                {
                    "timestamp": [1748908800, 1748995200, 1749081600],
                    "indicators": {
                        "quote": [
                            {
                                "open": [10.0, 11.0, None],  # a null bar is skipped
                                "high": [10.5, 12.0, None],
                                "low": [9.8, 10.9, None],
                                "close": [10.2, 11.8, None],
                                "volume": [1000, 2000, None],
                            }
                        ]
                    },
                }
            ]
        }
    }
    rows = parse_yahoo_chart(payload)
    assert len(rows) == 2  # the null close is dropped
    assert isinstance(rows[0]["d"], date) and rows[0]["d"] < rows[1]["d"]
    assert rows[0]["close"] == 10.2 and rows[1]["volume"] == 2000


def test_parse_yahoo_chart_deduplicates_same_utc_date_and_skips_invalid_entries():
    # 1748908800 = 2025-06-03 00:00:00Z, 1748966400 = 2025-06-03 16:00:00Z (same UTC date)
    # 1748995200 = 2025-06-04 00:00:00Z, 1748822400 = 2025-06-02 00:00:00Z (out-of-order earlier date)
    payload = {
        "chart": {
            "result": [
                {
                    "timestamp": [
                        1748908800,
                        1748966400,
                        None,
                        1748995200,
                        1749081600,
                        1748822400,
                    ],
                    "indicators": {
                        "quote": [
                            {
                                "open": [10.0, 10.1, 9.0, 12.0, 13.0, 8.0],
                                "high": [10.5, 10.9, 9.5, 12.5, 13.5, 8.5],
                                "low": [9.8, 10.0, 8.5, 11.5, 12.5, 7.5],
                                "close": [10.2, 10.8, 9.2, float("nan"), float("inf"), 8.2],
                                "volume": [1000, 2500, 500, 3000, 4000, 800],
                            }
                        ]
                    },
                }
            ]
        }
    }
    rows = parse_yahoo_chart(payload)
    assert [r["d"] for r in rows] == [date(2025, 6, 2), date(2025, 6, 3)]
    assert rows[0]["close"] == 8.2
    # Duplicate date keeps the later bar's OHLCV
    assert rows[1] == {
        "d": date(2025, 6, 3),
        "open": 10.1,
        "high": 10.9,
        "low": 10.0,
        "close": 10.8,
        "volume": 2500,
    }


def test_parse_yahoo_chart_refuses_a_close_of_zero_or_less():
    """Left out like a blank, with its day on the result."""
    closes = [10.2, 0, -0.01, 0.0001, None]
    stamps = [1748822400 + i * 86400 for i in range(5)]
    quote = {k: [1.0] * len(closes) for k in ("open", "high", "low", "volume")}
    quote["close"] = closes
    rows = parse_yahoo_chart(
        {"chart": {"result": [{"timestamp": stamps, "indicators": {"quote": [quote]}}]}}
    )
    assert [(r["d"], r["close"]) for r in rows] == [
        (date(2025, 6, 2), 10.2),
        (date(2025, 6, 5), 0.0001),
    ]
    assert rows.refused_closes == (date(2025, 6, 3), date(2025, 6, 4))
    assert parse_yahoo_chart({"chart": {"result": []}}).refused_closes == ()


@pytest.mark.parametrize("closes", [(5.0, 5.1, 0), (5.0, 0, 5.1)])
def test_a_day_with_a_good_bar_is_not_refused(closes):
    """Yahoo can send one UTC date twice: the good bar stands and nothing was lost, in either order."""
    stamps = [
        int(datetime(2026, 12, d, h, 30, tzinfo=timezone.utc).timestamp())
        for d, h in ((21, 14), (22, 14), (22, 21))
    ]
    quote = {"close": list(closes)}
    rows = parse_yahoo_chart(
        {"chart": {"result": [{"timestamp": stamps, "indicators": {"quote": [quote]}}]}}
    )
    assert [(r["d"], r["close"]) for r in rows] == [
        (date(2026, 12, 21), 5.0),
        (date(2026, 12, 22), 5.1),
    ]
    assert rows.refused_closes == ()


def _bar(d: date) -> dict:
    return {"d": d, "open": 1.0, "high": 1.0, "low": 1.0, "close": 1.0, "volume": 100.0}


def test_latest_bar_date_none_then_max(db, security_id):
    assert latest_bar_date(db, security_id) is None  # nothing stored yet
    # insert out of order — the helper must return the MAX date, not the last inserted
    ingest_prices(
        db, security_id, [_bar(date(2026, 6, 15)), _bar(date(2026, 6, 17)), _bar(date(2026, 6, 16))]
    )
    db.commit()
    assert latest_bar_date(db, security_id) == date(2026, 6, 17)


def test_recent_distinct_bar_count_windows_and_dedups(db, security_id):
    """The thin-history measure: DISTINCT bar-dates within the trailing window ending at asof. A re-version
    of a date counts ONCE (distinct); a bar OUTSIDE the window (older than a year, or after asof) is
    excluded (no-lookahead upper bound); a security with no bars reads 0."""
    from datetime import datetime, timezone

    asof = date(2026, 6, 30)
    ingest_prices(
        db,
        security_id,
        [
            _bar(date(2026, 6, 15)),
            _bar(date(2026, 6, 16)),
            _bar(date(2025, 1, 1)),  # older than the trailing year — excluded
            _bar(date(2026, 7, 5)),  # AFTER asof — excluded (no-lookahead)
        ],
    )
    # a re-version of 2026-06-15 (a later recorded_at, the bitemporal move) — DISTINCT d counts it ONCE
    ingest_prices(
        db,
        security_id,
        [_bar(date(2026, 6, 15))],
        recorded_at=datetime(2026, 8, 1, tzinfo=timezone.utc),
    )
    db.commit()
    assert recent_distinct_bar_count(db, security_id, asof=asof) == 2  # the two in-window dates
    # a security with no bars in the window reads 0 (omitted from the batch map)
    import uuid

    assert recent_distinct_bar_count(db, uuid.uuid4(), asof=asof) == 0
    assert recent_distinct_bar_counts(db, [security_id], asof=asof) == {security_id: 2}
    # a bar stored on a market holiday stays stored and is no session of history
    ingest_prices(db, security_id, [_bar(date(2026, 6, 19))])
    db.commit()
    assert recent_distinct_bar_count(db, security_id, asof=asof) == 2


def _with_meta(meta) -> dict:
    quote = {k: [10.0, None] for k in ("open", "high", "low", "close", "volume")}
    ts = [1748908800, 1748995200]
    return {
        "chart": {"result": [{"meta": meta, "timestamp": ts, "indicators": {"quote": [quote]}}]}
    }


def test_the_answers_last_price_rides_the_bars_and_is_never_one():
    bars = parse_yahoo_chart(
        _with_meta({"regularMarketPrice": 11.5, "regularMarketTime": 1748995200})
    )
    assert [r["d"] for r in bars] == [date(2025, 6, 3)]
    assert bars.last_price == LastPrice(11.5, datetime(2025, 6, 4, tzinfo=timezone.utc))
    assert bars.last_price_unreadable is False


@pytest.mark.parametrize(
    ("meta", "unreadable"),
    [
        (None, False),
        ({}, False),
        ({"regularMarketPrice": 11.5}, False),
        ("junk", True),
        ({"regularMarketPrice": "11.5", "regularMarketTime": 1748995200}, True),
        ({"regularMarketPrice": True, "regularMarketTime": 1748995200}, True),
        ({"regularMarketPrice": 0, "regularMarketTime": 1748995200}, True),
        ({"regularMarketPrice": 10**400, "regularMarketTime": 1748995200}, True),
        ({"regularMarketPrice": 11.5, "regularMarketTime": 10**30}, True),
        ({"regularMarketPrice": 11.5, "regularMarketTime": float("nan")}, True),
    ],
)
def test_a_last_price_that_cannot_be_read_is_flagged_and_costs_no_bar(meta, unreadable):
    bars = parse_yahoo_chart(_with_meta(meta))
    assert (len(bars), bars.last_price, bars.last_price_unreadable) == (1, None, unreadable)
