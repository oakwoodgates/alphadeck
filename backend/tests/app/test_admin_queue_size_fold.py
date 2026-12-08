"""The steward's queue by value and by size (``GET /admin/platform-values/queue``; ``docs/ADMIN_FACTS.md``).

- ``section=facts``: every company waiting on anything but cash and burn, each ONCE; a company waiting only on cash
  and burn is not in it, and ``pen=only`` with it lists only the pen-only companies of that section.
- A flag from a user or an audit finding lists under the value it is about: on cash and burn under ``cash_burn``,
  never under ``user_flags`` or ``facts``.
- Each row's approximate market cap and tier (``cap_usd``, ``cap_tier``) come from the dashboards' own rule
  (``platform_values.market_cap.live_caps``): the latest close times the share count shown, divided by the ADS ratio for an
  ADR. A count the steward withheld, no recent close, or a split awaiting review gives an unknown cap (both None).
- ``sort=size`` puts the smallest cap first (an unknown cap last either way); ``size_group`` keeps ``small_caps``
  (nano, micro, small and every unknown cap) or ``rest`` (mid and large); ``size_counts`` counts both groups of the
  section, pens left out. The statement count does not depend on the size parameters or the number of rows.

DB-backed (the shared ``db`` fixture; skips when Postgres is unreachable).
"""

from __future__ import annotations

from datetime import datetime, time, timedelta, timezone
from decimal import Decimal

from db.bitemporal import append_fact
from domain.scopes import DATA_TENANT_ID
from ingest.shares import ingest_shares_outstanding
from platform_values import steward
from repositories import split_repo
from tests.app import test_admin_platform_values_queue_api as queue_proof
from tests.app.test_admin_platform_values_queue_api import (
    QUEUE,
    _audit_finding,
    _body,
    _card,
    _company,
    _flag,
    _scene,
    _statements,
    _tickers,
    _user_flag,
)

world = queue_proof.world  # the queue proof's real sign-ins (plain users A and B, the steward S)

COUNT = 10_000_000.0
REF = "https://www.sec.gov/Archives/edgar/data/9/0009-q3.htm"


def _count(world, db, sid, n: float = COUNT, days: int = 30, **ads) -> None:
    """A machine-applied share count dated ``days`` back, filed five days later."""
    d = world["asof"] - timedelta(days=days)
    ingest_shares_outstanding(
        db,
        sid,
        shares=n,
        source="cover",
        source_ref=REF,
        event_date=d,
        ratified_by="auto",
        tenant_id=DATA_TENANT_ID,
        filing_accepted=datetime.combine(d + timedelta(days=5), time(16), tzinfo=timezone.utc),
        **ads,
    )
    db.commit()


def _bar(world, db, sid, close: float) -> None:
    d = world["asof"] - timedelta(days=1)
    append_fact(
        db,
        "fact_price_eod",
        {
            "tenant_id": DATA_TENANT_ID,
            "security_id": sid,
            "d": d,
            "close": close,
            "volume": 1000.0,
            "valid_from": d,
        },
    )
    db.commit()


def _cash_company(
    world, db, ticker: str, close: float | None, n: float = COUNT, days: int = 30, **ads
):
    """A company on one of A's cards with a cash and burn candidate waiting, a share count ``days`` old and
    (unless None) a close."""
    sid = _company(db, ticker)
    _card(world, db, "a", [(sid, "Fuel")])
    _count(world, db, sid, n, days, **ads)
    if close is not None:
        _bar(world, db, sid, close)
    _flag(db, sid, world["asof"] - timedelta(days=10), fact_type="cash_burn")
    return sid


def _size_scene(world, db) -> dict:
    ids = {
        "NANO": _cash_company(world, db, "NANO", 1.0),  # $10M
        "MICRO": _cash_company(world, db, "MICRO", 10.0),  # $100M
        # 100M ordinary shares, 10 per ADS: 10M ADS at $30 = $300M (small, on the boundary); 1:1 it would be $3B
        "ADR": _cash_company(
            world, db, "ADR", 30.0, 100_000_000.0, ads_ratio=10, ads_ratio_status="known"
        ),
        "MIDCO": _cash_company(world, db, "MIDCO", 500.0),  # $5B
        "BIGCO": _cash_company(world, db, "BIGCO", 2000.0),  # $20B
        # $5B, but its count is 700 days old and the steward withheld it on the Stale companies tab
        "HELD": _cash_company(world, db, "HELD", 500.0, days=700),
        "REVIEW": _cash_company(world, db, "REVIEW", 2000.0),  # $20B, but a split awaits review
        "NOPX": _cash_company(world, db, "NOPX", None),  # no close
    }
    db.rollback()
    steward.stale_decide(
        db, ids["HELD"], action="withhold", reason="deregistered", note="too old", by="s@q.test"
    )
    when = world["asof"] - timedelta(days=200)
    split_repo.append_version(
        db,
        tenant_id=DATA_TENANT_ID,
        security_id=ids["REVIEW"],
        key_date=when,
        values={
            "effective_date": when,
            "ratio_from": Decimal(1),
            "ratio_to": Decimal(2),
            "status": "needs_review",
            "value_source": "sec",
            "valid_from": when,
        },
        action=split_repo.ACTION_BACKFILL,
        author=split_repo.AUTHOR_BACKFILL,
    )
    db.commit()
    return ids


UNKNOWN = ["HELD", "REVIEW", "NOPX"]  # one card each, written in this order: the longest wait first


def test_each_row_carries_its_approximate_cap_and_tier(world, db):
    _size_scene(world, db)
    by = {i["ticker"]: i for i in _body(world, section="cash_burn")["items"]}
    got = {t: (i["cap_usd"], i["cap_tier"]) for t, i in by.items()}
    assert got == {
        "NANO": (10_000_000.0, "nano"),
        "MICRO": (100_000_000.0, "micro"),
        "ADR": (300_000_000.0, "small"),  # divided by its ADS ratio
        "MIDCO": (5_000_000_000.0, "mid"),
        "BIGCO": (20_000_000_000.0, "large"),
        "HELD": (None, None),  # a withheld count is unknown, never a number
        "REVIEW": (None, None),  # a split awaiting review: not trusted silently
        "NOPX": (None, None),
    }


def test_size_sort_puts_the_smallest_first_and_the_unknown_last(world, db):
    _size_scene(world, db)
    known = ["NANO", "MICRO", "ADR", "MIDCO", "BIGCO"]
    assert _tickers(world, section="cash_burn", sort="size") == known + UNKNOWN
    assert _tickers(world, section="cash_burn", sort="size", order="asc") == known + UNKNOWN
    assert _tickers(world, section="cash_burn", sort="size", order="desc") == known[::-1] + UNKNOWN


def test_the_size_groups_fold_mid_and_large_and_keep_the_unknown_with_the_small(world, db):
    _size_scene(world, db)
    small = _body(world, section="cash_burn", size_group="small_caps", sort="size")
    assert [i["ticker"] for i in small["items"]] == ["NANO", "MICRO", "ADR", *UNKNOWN]
    assert (small["total"], small["pen_only_total"]) == (6, 0)
    rest = _body(world, section="cash_burn", size_group="rest", sort="size")
    assert [i["ticker"] for i in rest["items"]] == ["MIDCO", "BIGCO"]
    assert (rest["total"], rest["pen_only_total"]) == (2, 0)
    every = _body(world, section="cash_burn")
    assert every["total"] == 8
    # the groups' counts are the section's, whatever group was asked for
    for body in (small, rest, every):
        assert body["size_counts"] == {"small_caps": 6, "rest": 2}
        assert body["section_counts"]["cash_burn"] == 8


def test_the_size_counts_leave_the_pen_out(world, db):
    sid = _company(db, "PENBIG")
    _card(world, db, "a", [(sid, "Discovered")])
    _count(world, db, sid)
    _bar(world, db, sid, 2000.0)
    _flag(db, sid, world["asof"] - timedelta(days=10), fact_type="cash_burn")
    got = _body(world, section="cash_burn", size_group="rest")
    assert (got["total"], got["pen_only_total"]) == (1, 1)
    assert got["size_counts"] == {"small_caps": 0, "rest": 0}
    assert _tickers(world, section="cash_burn", size_group="rest", pen="only") == ["PENBIG"]


def test_facts_counts_each_company_once_and_leaves_cash_only_out(world, db):
    ids = _scene(world, db)
    cash_only = _company(db, "CASHONLY")
    _card(world, db, "a", [(cash_only, "Fuel")])
    _flag(db, cash_only, world["asof"] - timedelta(days=10), fact_type="cash_burn")
    _user_flag(db, "a", ids["BIG"])  # BIG now waits on Share count AND User flags
    _audit_finding(db, ids["BIG"])  # and on Audit findings
    got = _body(world, section="facts")
    tickers = [i["ticker"] for i in got["items"]]
    assert sorted(tickers) == sorted(["BIG", "OLD1", "BOTH", "NEW1", "ZERO", "PEN"])
    assert tickers.count("BIG") == 1 and "CASHONLY" not in tickers
    assert (got["total"], got["pen_only_total"]) == (6, 1)
    sc = got["section_counts"]
    # the three cards' counts add to 7 (BIG in all three), the company count is 5: the exact badge
    assert (sc["shares_outstanding"], sc["user_flags"], sc["audit_findings"]) == (5, 1, 1)
    assert sc["facts"] == got["total"] - got["pen_only_total"] == 5
    assert sc["cash_burn"] == 2  # BOTH and CASHONLY
    assert "CASHONLY" in _tickers(world, section="cash_burn")


def test_facts_with_pen_only_lists_only_the_pen_companies_of_that_section(world, db):
    _scene(world, db)
    pen_cash = _company(db, "PENCASH")
    _card(world, db, "b", [(pen_cash, "Discovered")])
    _flag(db, pen_cash, world["asof"] - timedelta(days=10), fact_type="cash_burn")
    assert _tickers(world, section="facts", pen="only") == ["PEN"]
    assert _tickers(world, section="cash_burn", pen="only") == ["PENCASH"]
    assert _body(world, section="facts", pen="only")["pen_only_total"] == 1
    assert sorted(_tickers(world, pen="only")) == ["PEN", "PENCASH"]  # "all" keeps both


def test_a_flag_on_cash_and_burn_lists_under_cash_and_burn(world, db):
    sid = _company(db, "CASHFLAG")
    _card(world, db, "a", [(sid, "Fuel")])
    flag = _user_flag(db, "a", sid, "cash_burn")
    assert _tickers(world, section="user_flags") == []
    assert _tickers(world, section="facts") == []
    got = _body(world, section="cash_burn")
    (row,) = got["items"]
    assert row["ticker"] == "CASHFLAG" and row["cash_burn"] is None
    assert (row["open_flags"], row["open_flags_cash_burn"]) == (1, 1)
    assert datetime.fromisoformat(row["waiting_since"]) == flag["opened_at"]
    assert got["section_counts"]["cash_burn"] == 1 and got["section_counts"]["user_flags"] == 0
    assert got["section_counts"]["facts"] == 0
    _user_flag(db, "b", sid)  # a share-count flag too: now in both
    assert _tickers(world, section="user_flags") == ["CASHFLAG"]
    (row,) = _body(world, section="user_flags")["items"]
    assert (row["open_flags"], row["open_flags_cash_burn"]) == (2, 1)


def test_the_statement_count_does_not_depend_on_size_or_on_the_rows(world, db, monkeypatch):
    _size_scene(world, db)
    s = world["s"]
    assert s.get(QUEUE).status_code == 200  # warm-up
    seen = _statements(monkeypatch)
    assert s.get(QUEUE).status_code == 200
    base = len(seen)
    for params in (
        {"section": "cash_burn", "sort": "size"},
        {"section": "cash_burn", "size_group": "small_caps"},
        {"section": "cash_burn", "size_group": "rest", "sort": "size", "order": "desc"},
        {"section": "facts", "pen": "only"},
        {"section": "user_flags"},  # an empty section reads the same statements
    ):
        seen.clear()
        assert s.get(QUEUE, params=params).status_code == 200
        assert len(seen) == base, (params, seen)
    for n in range(6):
        _cash_company(world, db, f"GROW{n}", 10.0 * (n + 1))
    seen.clear()
    assert len(s.get(QUEUE, params={"section": "cash_burn", "sort": "size"}).json()["items"]) == 14
    assert len(seen) == base, seen


def test_the_size_group_is_bounded(world, db):
    for bad in ("small", "", "x" * 100):
        r = world["s"].get(QUEUE, params={"size_group": bad})
        assert r.status_code == 422, r.text
        assert [d["loc"] for d in r.json()["detail"]] == [["query", "size_group"]]
    r = world["a"].get(QUEUE, params={"size_group": "rest", "sort": "size"})
    assert r.status_code == 403
