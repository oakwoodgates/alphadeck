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

from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal

from db.bitemporal import append_fact
from domain.scopes import DATA_TENANT_ID
from domain.trading_days import is_scheduled_day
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
    _user_id,
)
from tests.session_days import last_session_through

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
    """One close, on the last market session before the as-of."""
    d = last_session_through(world["asof"] - timedelta(days=1))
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


def test_an_unknown_cap_says_why_on_the_row_and_on_the_company_page(world, db):
    """A withheld cap carries its specific reason (``cap_gap``, and ``cap_note`` in words where the rule gives one)
    on the queue row and on the steward's company page; a known cap carries none."""
    ids = _size_scene(world, db)
    by = {i["ticker"]: i for i in _body(world, section="cash_burn")["items"]}
    got = {t: i["cap_gap"] for t, i in by.items()}
    assert got == {
        "NANO": None,
        "MICRO": None,
        "ADR": None,
        "MIDCO": None,
        "BIGCO": None,
        "HELD": "withheld",
        "REVIEW": "flagged",
        "NOPX": "no_price",
    }
    assert "awaits review" in by["REVIEW"]["cap_note"]
    assert by["NANO"]["cap_note"] is None
    page = world["s"].get(f"/admin/platform-values/{ids['REVIEW']}")
    assert page.status_code == 200, page.text
    body = page.json()
    assert (body["cap_usd"], body["cap_gap"]) == (None, "flagged")
    assert body["cap_note"] == by["REVIEW"]["cap_note"]
    known = world["s"].get(f"/admin/platform-values/{ids['MICRO']}").json()
    assert (known["cap_usd"], known["cap_tier"], known["cap_gap"]) == (100_000_000.0, "micro", None)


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
    every = _body(world, section="cash_burn", sort="size")
    assert every["total"] == 8
    # the groups' counts are the section's, whatever group was asked for
    for body in (small, rest, every):
        assert body["size_counts"] == {"small_caps": 6, "rest": 2}
        assert body["section_counts"]["cash_burn"] == 8
    # a request that neither sorts nor groups by size reads the page's caps only, and states no size counts
    plain = _body(world, section="cash_burn")
    assert plain["size_counts"] is None
    assert {i["ticker"]: i["cap_tier"] for i in plain["items"]}["MIDCO"] == "mid"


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


# --- a cap that could be impossible (an unconfirmed reverse split) ---------------------------------------------


def _sessions(world, n: int) -> list[date]:
    """The last ``n`` market sessions through the day before the as-of, oldest first."""
    out: list[date] = []
    d = world["asof"] - timedelta(days=1)
    while len(out) < n:
        if is_scheduled_day(d):
            out.append(d)
        d -= timedelta(days=1)
    return out[::-1]


def _tape(db, sid, bars: list[tuple[date, float, float]]) -> None:
    for d, close, volume in bars:
        append_fact(
            db,
            "fact_price_eod",
            {
                "tenant_id": DATA_TENANT_ID,
                "security_id": sid,
                "d": d,
                "close": close,
                "volume": volume,
                "valid_from": d,
            },
        )
    db.commit()


def _reverse_split_company(world, db, ticker: str, *, step_at: int, sessions: int, adjusted: bool):
    """100M shares counted 120 days back (at $1 a $100M micro cap), on a tape that steps x20 ``step_at`` sessions
    from the end, the volume falling x20 with it: a 1-for-20 reverse split. ``adjusted`` = the stored history is on
    the new scale already (a confirmed split, the tape put on one scale), so it shows no step."""
    sid = _company(db, ticker)
    _card(world, db, "a", [(sid, "Fuel")])
    _count(world, db, sid, 100_000_000.0, days=120)
    days = _sessions(world, sessions)
    cut = len(days) - step_at
    bars = [
        (d, 20.0, 50_000.0) if (i >= cut or adjusted) else (d, 1.0, 1_000_000.0)
        for i, d in enumerate(days)
    ]
    _tape(db, sid, bars)
    _flag(db, sid, world["asof"] - timedelta(days=10), fact_type="cash_burn")
    return sid, days[cut]


def test_an_unconfirmed_reverse_split_in_its_first_sessions_leaves_the_cap_unknown(world, db):
    """A nano or micro cap does a 1-for-20 reverse split the list does not carry: the newest close is x20 on a
    pre-split count, so the cap would read $2B (mid) and fold the company away. The split-night hold withholds it:
    unknown, listed with the small companies."""
    _reverse_split_company(world, db, "RSPLIT", step_at=2, sessions=25, adjusted=False)
    (row,) = _body(world, section="cash_burn", sort="size")["items"]
    assert (row["ticker"], row["cap_usd"], row["cap_tier"]) == ("RSPLIT", None, None)
    assert _tickers(world, section="cash_burn", size_group="small_caps") == ["RSPLIT"]
    assert _tickers(world, section="cash_burn", size_group="rest") == []


def test_an_unlisted_reverse_split_past_its_hold_still_leaves_the_cap_unknown(world, db):
    """The same step 30 sessions back: the hold has ended, and T4's cliff (and the count dated before it) still
    withholds the cap."""
    _reverse_split_company(world, db, "OLDSTEP", step_at=30, sessions=70, adjusted=False)
    (row,) = _body(world, section="cash_burn", size_group="small_caps")["items"]
    assert (row["ticker"], row["cap_usd"], row["cap_tier"]) == ("OLDSTEP", None, None)


def test_a_confirmed_split_that_covers_the_step_gives_a_known_cap(world, db):
    """The same reverse split, confirmed on the list and the history on one scale: the count is put on the new
    basis (100M / 20 = 5M shares at $20 = $100M), a known micro cap."""
    sid, first = _reverse_split_company(world, db, "CONFIRM", step_at=2, sessions=25, adjusted=True)
    split_repo.append_version(
        db,
        tenant_id=DATA_TENANT_ID,
        security_id=sid,
        key_date=first,
        values={
            "effective_date": first,
            "ratio_from": Decimal(20),
            "ratio_to": Decimal(1),
            "status": "confirmed",
            "confirmed_via": "operator",
            "value_source": "polygon",
            "valid_from": first,
        },
        action=split_repo.ACTION_BACKFILL,
        author=split_repo.AUTHOR_BACKFILL,
    )
    db.commit()
    (row,) = _body(world, section="cash_burn", sort="size")["items"]
    assert (row["ticker"], row["cap_usd"], row["cap_tier"]) == ("CONFIRM", 100_000_000.0, "micro")


# --- the pills of a size-grouped card count that group --------------------------------------------------------


def test_flag_counts_follow_the_size_group(world, db):
    _size_scene(world, db)  # every cash candidate carries "dual-class"
    for t, close in (("TINY2", 2.0), ("HUGE2", 3000.0)):
        sid = _company(db, t)
        _card(world, db, "a", [(sid, "Fuel")])
        _count(world, db, sid)
        _bar(world, db, sid, close)
        _flag(db, sid, world["asof"] - timedelta(days=5), fact_type="cash_burn", flags=("ytd-raw",))
    for group, want in (("small_caps", 7), ("rest", 3)):
        got = _body(world, section="cash_burn", size_group=group)
        pills = {f["flag"]: f["count"] for f in got["flag_counts"]["cash_burn"]}
        for slug, n in pills.items():
            listed = _body(world, section="cash_burn", size_group=group, flag=slug)
            assert listed["total"] - listed["pen_only_total"] == n, (group, slug)
        assert sum(1 for _ in got["items"]) == want
        assert pills["ytd-raw"] == 1
        # the pills do not move with the flag asked for
        assert (
            _body(world, section="cash_burn", size_group=group, flag="ytd-raw")["flag_counts"]
            == got["flag_counts"]
        )
        # nor with the sort, order, page or page size: the Cash & burn card takes its pills from its own page read
        for params in (
            {"sort": "size", "order": "asc"},
            {"sort": "size", "order": "desc", "offset": 2, "limit": 1},
            {"sort": "ticker", "offset": 50},
            {"sort": "waiting", "limit": 1, "pen": "only"},
        ):
            assert (
                _body(world, section="cash_burn", size_group=group, **params)["flag_counts"]
                == got["flag_counts"]
            ), (group, params)
    # with no size group the pills count the whole queue, as before
    whole = {f["flag"]: f["count"] for f in _body(world)["flag_counts"]["cash_burn"]}
    assert whole["ytd-raw"] == 2 and whole["dual-class"] == 8


# --- the caps only where they show ------------------------------------------------------------------------------


def test_only_cash_burn_and_all_carry_a_cap(world, db):
    """The share-count, user-flag, audit-finding and facts sections show no cap: none is computed there, so their
    rows carry none, whatever the sort or size group asked for."""
    ids = _size_scene(world, db)
    _flag(db, ids["NANO"], world["asof"] - timedelta(days=3))  # a share count waits too
    _audit_finding(db, ids["BIGCO"])
    _user_flag(db, "a", ids["MIDCO"])
    for section in ("cash_burn", "all"):
        caps = {i["ticker"]: i["cap_tier"] for i in _body(world, section=section)["items"]}
        assert caps["BIGCO"] == "large" and caps["NANO"] == "nano", section
    for section in ("shares_outstanding", "facts", "user_flags", "audit_findings"):
        for params in ({}, {"sort": "size"}, {"size_group": "small_caps"}):
            items = _body(world, section=section, **params)["items"]
            assert items, (section, params)
            assert all((i["cap_usd"], i["cap_tier"]) == (None, None) for i in items), (
                section,
                params,
            )


# --- a flag on any other value type still lists --------------------------------------------------------------


def test_a_flag_on_another_value_type_lists_under_facts_and_user_flags(world, db):
    """``value_flag.value_type`` admits ``catalyst`` (0202); no route raises one today, but if one is open its company
    still waits under Facts & flags, never in no section."""
    sid = _company(db, "CATFLAG")
    _card(world, db, "a", [(sid, "Fuel")])
    opened = world["asof"] - timedelta(days=3)
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO value_flag (origin, user_id, security_id, value_type, value_ref, opened_at) "
            "VALUES ('user', %s, %s, 'catalyst', 'a-catalyst', %s)",
            (_user_id(db, "a"), sid, datetime.combine(opened, time(12), tzinfo=timezone.utc)),
        )
    db.commit()
    got = _body(world, section="facts")
    assert [i["ticker"] for i in got["items"]] == ["CATFLAG"]
    assert got["section_counts"]["facts"] == 1 and got["section_counts"]["user_flags"] == 1
    assert got["section_counts"]["cash_burn"] == 0
    (row,) = _body(world, section="user_flags")["items"]
    assert row["ticker"] == "CATFLAG" and (row["open_flags"], row["open_flags_cash_burn"]) == (1, 0)
    assert row["waiting_since"].startswith(opened.isoformat())


def test_a_cap_read_that_fails_leaves_the_company_page_working_with_the_cap_unreadable(
    world, db, monkeypatch
):
    """A fault in the company page's cap read never fails the page and never reads as a real absence: the cap is
    unknown with ``cap_gap`` ``unreadable`` (the page says "could not be read")."""
    from app.routers import admin_platform_values as route

    ids = _size_scene(world, db)

    def _boom(*a, **k):
        raise RuntimeError("cap read down")

    monkeypatch.setattr(route, "live_caps", _boom)
    page = world["s"].get(f"/admin/platform-values/{ids['MICRO']}")
    assert page.status_code == 200, page.text
    body = page.json()
    assert (body["cap_usd"], body["cap_tier"], body["cap_gap"]) == (None, None, "unreadable")
    assert body["shares"]["value"] is not None  # the rest of the page is there
