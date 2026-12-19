"""The scored read's price-flag check (``platform_values.market_cap.price_flag_reasons``) costs one read of the
prices, not two: the flags reuse the scored view's bars, and a second read of the same view answers from
``FLAG_CACHE`` without the flags read. Counts reads, never time."""

from __future__ import annotations

import uuid
from datetime import date, timedelta

from db.session import DEFAULT_TENANT_ID
from domain.market_time import serve_view
from domain.thesis import BasketMember, Thesis
from ingest.shares import ingest_shares_outstanding

ASOF = date(2026, 7, 1)
LAST_BAR = date(2026, 6, 22)  # 9 days before the as-of: the price feed reads as stopped


def _company(db, i: int) -> uuid.UUID:
    sid = uuid.uuid4()
    days = [LAST_BAR - timedelta(days=n) for n in range(60)]
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, cik, valid_from) VALUES (%s, %s, %s, %s, %s)",
            (sid, DEFAULT_TENANT_ID, f"F{i}", f"{9_000_000 + i:010d}", "2020-01-01"),
        )
        cur.executemany(
            "INSERT INTO fact_price_eod (tenant_id, security_id, d, close, volume, valid_from) "
            "VALUES (%s, %s, %s, %s, %s, %s)",
            [(DEFAULT_TENANT_ID, sid, d, 10.0, 1_000.0, d) for d in days if d.weekday() < 5],
        )
    ingest_shares_outstanding(
        db,
        sid,
        shares=1_000_000,
        source="10-Q",
        source_ref=f"https://sec.gov/{sid}",
        event_date=date(2026, 3, 31),
        ratified_by="operator",
    )
    return sid


def _counting(monkeypatch):
    import pipeline.data_flags as flags
    import signals.base as base

    seen = {"prices": 0, "flags": 0}
    reads, read_flags = base.as_of_many, flags.read_flags

    def as_of_many(conn, table, **kw):
        seen["prices"] += table == "fact_price_eod"
        return reads(conn, table, **kw)

    def counted_flags(*a, **kw):
        seen["flags"] += 1
        seen["ids"] = list(kw["security_ids"])
        return read_flags(*a, **kw)

    monkeypatch.setattr(base, "as_of_many", as_of_many)
    monkeypatch.setattr(flags, "read_flags", counted_flags)
    return seen


def test_the_flag_check_reads_the_prices_once_and_a_second_read_is_cached(db, monkeypatch):
    from app.routers.workbench import read_scored

    sids = [_company(db, i) for i in range(4)]
    db.commit()
    thesis = Thesis(
        id=uuid.uuid4(),
        name="t",
        narrative="n",
        tenant_id=DEFAULT_TENANT_ID,
        basket=[BasketMember(ticker=f"F{i}", role="r", security_id=s) for i, s in enumerate(sids)],
    )
    view = serve_view(ASOF)
    seen = _counting(monkeypatch)
    first = read_scored(db, thesis, ASOF, view=view)
    assert (seen["prices"], seen["flags"]) == (1, 1)
    assert all(m.market_cap.provenance[-1].detail.get("gap") == "flagged" for m in first.members)
    second = read_scored(db, thesis, ASOF, view=view)
    assert (seen["prices"], seen["flags"]) == (2, 1)  # the scorer's own read; no flags read
    assert [m.market_cap for m in second.members] == [m.market_cap for m in first.members]


def test_a_company_whose_stamp_moved_is_read_again(db, monkeypatch):
    from db.change_stamp import mark_changed
    from platform_values.market_cap import price_flag_reasons

    sids = [_company(db, i) for i in range(2)]
    db.commit()
    known_at, clock = serve_view(ASOF)
    assert set(price_flag_reasons(db, sids, ASOF, known_at=known_at, clock=clock)) == set(sids)
    seen = _counting(monkeypatch)
    mark_changed(db, [sids[0]])
    db.commit()
    reasons = price_flag_reasons(db, sids, ASOF, known_at=known_at, clock=clock)
    assert seen["flags"] == 1 and seen["ids"] == [sids[0]] and set(reasons) == set(sids)
