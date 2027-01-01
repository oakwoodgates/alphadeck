"""The NARROW batched as-of read (``as_of_many(columns=...)``) and the market cap's bar read built on it
(``platform_values.market_cap.cap_bars``): the same rows as the full read and as ``PointInTimeData.price_history``,
fewer columns.

The fixture carries what could make a hand-written read diverge: a bar with a superseded version (the newer one
must win), a bar dated a market holiday (dropped from the view), a bar older than the 630-day bound and one after
the as-of (both out), a split on the company's list (a live record-clock view returns the stored bars as they are),
and a second company (the batch must not mix them). DB-backed (needs the tests' Postgres).
"""

from __future__ import annotations

import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest

from db.bitemporal import append_fact, as_of_many
from db.clock import db_now
from domain.scopes import DATA_TENANT_ID
from domain.trading_days import closure_name
from platform_values.market_cap import CAP_BAR_COLUMNS, LIVE_CAP_BAR_DAYS, cap_bars
from repositories import split_repo
from signals.base import PointInTimeData

ASOF = date(2026, 1, 15)
HOLIDAY = date(2025, 12, 25)  # Christmas: an NYSE full-day closure


def _company(db, ticker: str) -> uuid.UUID:
    sid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, name, valid_from) "
            "VALUES (%s, %s, %s, %s, '2020-01-01')",
            (sid, DATA_TENANT_ID, ticker, f"{ticker} Corp"),
        )
    db.commit()
    return sid


def _bar(db, sid: uuid.UUID, d: date, close: float, volume: float) -> None:
    append_fact(
        db,
        "fact_price_eod",
        {
            "tenant_id": DATA_TENANT_ID,
            "security_id": sid,
            "d": d,
            "open": close,
            "high": close * 1.01,
            "low": close * 0.99,
            "close": close,
            "volume": volume,
            "valid_from": d,
        },
    )


@pytest.fixture
def tape(db):
    assert closure_name(HOLIDAY) is not None
    a, b = _company(db, "NARA"), _company(db, "NARB")
    days = [
        ASOF - timedelta(days=n) for n in range(0, 60)
    ]  # a calendar-day tape: it holds the holiday
    assert HOLIDAY in days
    for i, d in enumerate(days):
        _bar(db, a, d, 10.0 + i, 1000.0 + i)
        _bar(db, b, d, 50.0 + i, 9000.0 - i)
    _bar(db, a, ASOF - timedelta(days=LIVE_CAP_BAR_DAYS + 5), 3.0, 10.0)  # past the bound
    _bar(db, a, ASOF + timedelta(days=1), 99.0, 1.0)  # after the as-of
    db.commit()
    # a superseded bar: a later version of one day (recorded in a later transaction) restates it
    _bar(db, a, ASOF - timedelta(days=3), 123.0, 456.0)
    db.commit()
    when = ASOF - timedelta(days=20)
    split_repo.append_version(
        db,
        tenant_id=DATA_TENANT_ID,
        security_id=a,
        key_date=when,
        values={
            "effective_date": when,
            "ratio_from": Decimal(1),
            "ratio_to": Decimal(2),
            "status": "confirmed",
            "confirmed_via": "operator",
            "value_source": "sec",
            "valid_from": when,
        },
        action=split_repo.ACTION_BACKFILL,
        author=split_repo.AUTHOR_BACKFILL,
    )
    db.commit()
    return a, b


def _seq(rows):
    return [(r["d"], float(r["close"]), float(r["volume"])) for r in rows]


def test_the_narrow_read_is_the_full_reads_rows_with_fewer_columns(db, tape):
    known_at = db_now(db)
    kw = dict(
        security_ids=list(tape),
        asof=ASOF,
        known_at=known_at,
        tenant_id=DATA_TENANT_ID,
        valid_from_lower=ASOF - timedelta(days=LIVE_CAP_BAR_DAYS),
    )
    full = as_of_many(db, "fact_price_eod", **kw)
    narrow = as_of_many(db, "fact_price_eod", columns=CAP_BAR_COLUMNS, **kw)
    for sid in tape:
        assert {tuple(sorted(r)) for r in narrow[sid]} == {("close", "d", "security_id", "volume")}
        assert [(r["d"], r["close"], r["volume"]) for r in narrow[sid]] == [
            (r["d"], r["close"], r["volume"]) for r in full[sid]
        ]
        assert all(r["security_id"] == sid for r in narrow[sid])


def test_the_cap_bars_are_price_history_on_the_live_view(db, tape):
    pit = PointInTimeData(
        db,
        asof=ASOF,
        workspace=DATA_TENANT_ID,
        basket=list(tape),
        bounds={"fact_price_eod": LIVE_CAP_BAR_DAYS},
    )
    got = cap_bars(db, list(tape), asof=ASOF, known_at=pit.known_at)
    a, _b = tape
    for sid in tape:
        assert _seq(got[sid]) == _seq(pit.price_history(sid))
    seq = _seq(got[a])
    days = [d for d, _c, _v in seq]
    assert days == sorted(days)
    assert HOLIDAY not in days  # the holiday carry is out of the view
    assert (ASOF - timedelta(days=3), 123.0, 456.0) in seq  # the newer version wins
    assert all(ASOF - timedelta(days=LIVE_CAP_BAR_DAYS) <= d <= ASOF for d in days)
    tape_days = [ASOF - timedelta(days=n) for n in range(60)]
    # 60 days less the closures among them (Thanksgiving, Christmas and New Year's Day)
    assert len(seq) == len([d for d in tape_days if closure_name(d) is None]) == 57


@pytest.mark.parametrize(
    "table, kw",
    [
        ("fact_price_eod", {"clock": "public"}),
        ("fact_fundamentals", {}),
        ("fact_insider_txn", {}),
    ],
)
def test_a_narrow_read_is_refused_where_the_pick_needs_whole_rows(db, table, kw):
    with pytest.raises(ValueError):
        as_of_many(
            db,
            table,
            security_ids=[uuid.uuid4()],
            asof=ASOF,
            known_at=db_now(db),
            tenant_id=DATA_TENANT_ID,
            columns=("d",),
            **kw,
        )


def test_a_narrow_column_name_is_never_interpolated(db):
    with pytest.raises(ValueError):
        as_of_many(
            db,
            "fact_price_eod",
            security_ids=[uuid.uuid4()],
            asof=ASOF,
            known_at=db_now(db),
            tenant_id=DATA_TENANT_ID,
            columns=("close; DROP TABLE x",),
        )
