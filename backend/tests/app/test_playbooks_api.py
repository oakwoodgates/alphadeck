"""End-to-end API tests for Umbrella Playbooks (`/playbooks/*`):
- Create / List / Detail Roll-Up / Update / Archive / Unarchive
- Live calls + 1W/1M median returns across sibling cards
- Deduped combined universe with multi-card badges, combined ETF sleeves, combined Catalyst Calendar,
  and rolled-up unseen Inbox count
- Strict cross-workspace 404 isolation
"""

from __future__ import annotations

import uuid
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from app import auth
from app.deps import get_conn
from app.main import app
from domain.scopes import DATA_TENANT_ID
from domain.settings import get_settings
from domain.thesis import BasketMember, Catalyst, Segment, Thesis
from domain.trading_days import is_scheduled_day
from ingest.prices.eod_loader import ingest_prices
from ingest.revenue_mix import ingest_revenue_mix
from repositories import candidate_repo, thesis_repo
from tests.auth_fixtures import sign_out

PASSWORD = "correct horse battery"


def _workspace(db, label: str) -> uuid.UUID:
    wid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO tenant (id, name, kind) VALUES (%s, %s, 'workspace')", (wid, label)
        )
    return wid


def _client(email: str) -> TestClient:
    c = TestClient(app, base_url="https://testserver", raise_server_exceptions=False)
    r = c.post("/auth/login", json={"email": email, "password": PASSWORD})
    assert r.status_code == 200, r.text
    return c


def _security(db, ticker: str, *, kind: str = "equity", sector: str = "Industrials") -> uuid.UUID:
    sid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, name, instrument_kind, sector, valid_from) "
            "VALUES (%s, %s, %s, %s, %s, %s, '2025-01-01')",
            (sid, DATA_TENANT_ID, ticker, f"{ticker} Holdings", kind, sector),
        )
    db.commit()
    return sid


def _bars_trending_up(asof: date, n: int, *, start: float = 10.0, step: float = 0.25) -> list[dict]:
    days: list[date] = []
    d = asof
    while len(days) < n:
        if is_scheduled_day(d):
            days.append(d)
        d -= timedelta(days=1)
    days.reverse()
    return [
        {
            "d": day,
            "open": start + step * i,
            "high": start + step * i + 0.5,
            "low": start + step * i - 0.5,
            "close": start + step * i,
            "volume": 300_000,
        }
        for i, day in enumerate(days)
    ]


@pytest.fixture
def world(db, pinned_today, monkeypatch):
    sign_out(app)
    app.dependency_overrides[get_conn] = lambda: db
    with db.cursor() as cur:
        cur.execute("TRUNCATE app_user CASCADE")
    auth.reset_throttle()
    monkeypatch.delenv("ALPHADECK_SYSTEM_TOKEN", raising=False)
    monkeypatch.delenv("ALPHADECK_COOKIE_SECURE", raising=False)
    get_settings.cache_clear()

    w_a = _workspace(db, "pb A")
    w_b = _workspace(db, "pb B")
    auth.create_user(db, email="a@pb.test", display_name="A", password=PASSWORD, workspace_id=w_a)
    auth.create_user(db, email="b@pb.test", display_name="B", password=PASSWORD, workspace_id=w_b)
    db.commit()

    asof = pinned_today
    s_shared = _security(db, "GRID")
    s_u1 = _security(db, "NUK1")
    s_d1 = _security(db, "COOL")
    s_etf = _security(db, "NLRX", kind="etf")

    ingest_prices(db, s_shared, _bars_trending_up(asof, 30, start=10.0, step=0.2))
    ingest_prices(db, s_u1, _bars_trending_up(asof, 30, start=20.0, step=0.4))
    ingest_prices(db, s_d1, _bars_trending_up(asof, 30, start=30.0, step=0.1))
    ingest_prices(db, s_etf, _bars_trending_up(asof, 30, start=50.0, step=0.3))

    ingest_revenue_mix(
        db,
        s_shared,
        segment_label="Grid Equipment",
        mix_pct=78.0,
        tenant_id=w_a,
        source="10-k-segment",
        source_ref="https://www.sec.gov/Archives/edgar/data/1000001/000100000126000001/",
        event_date=asof - timedelta(days=5),
        ratified_by="a@pb.test",
    )

    t1_id, t2_id = uuid.uuid4(), uuid.uuid4()
    t1 = Thesis(
        id=t1_id,
        tenant_id=w_a,
        name="AI Power Generation",
        narrative="Upstream baseload generation for AI data centers.",
        segments=[Segment(label="Generation"), Segment(label="ETFs")],
        basket=[
            BasketMember(ticker="NUK1", role="reactor", security_id=s_u1, segment="Generation"),
            BasketMember(ticker="GRID", role="grid", security_id=s_shared, segment="Generation"),
            BasketMember(ticker="NLRX", role="etf", security_id=s_etf, segment="ETFs"),
        ],
    )
    t2 = Thesis(
        id=t2_id,
        tenant_id=w_a,
        name="AI Cooling & Grid",
        narrative="Downstream thermal and transformer bottlenecks.",
        segments=[Segment(label="Thermal"), Segment(label="ETFs")],
        basket=[
            BasketMember(ticker="COOL", role="cooling", security_id=s_d1, segment="Thermal"),
            BasketMember(ticker="GRID", role="grid", security_id=s_shared, segment="Thermal"),
            BasketMember(ticker="NLRX", role="etf", security_id=s_etf, segment="ETFs"),
        ],
    )
    thesis_repo.upsert(db, t1)
    thesis_repo.upsert(db, t2)
    thesis_repo.set_catalysts(
        db,
        t1_id,
        [
            Catalyst(
                id=uuid.uuid4(),
                label="DOE loan close",
                kind="policy",
                when_date=asof + timedelta(days=15),
            )
        ],
        tenant_id=w_a,
    )
    thesis_repo.set_catalysts(
        db,
        t2_id,
        [
            Catalyst(
                id=uuid.uuid4(),
                label="Hyperscaler capex guide",
                kind="earnings",
                when_date=asof + timedelta(days=5),
            )
        ],
        tenant_id=w_a,
    )
    # Seed unseen inbox candidates on both cards.
    s_in1 = _security(db, "NEW1")
    s_in2 = _security(db, "NEW2")
    candidate_repo.upsert_candidates(
        db,
        t1_id,
        w_a,
        [
            candidate_repo.CandidateUpsert(
                security_id=s_in1, ticker="NEW1", company_name="New Entrant 1", state="inbox"
            )
        ],
    )
    candidate_repo.upsert_candidates(
        db,
        t2_id,
        w_a,
        [
            candidate_repo.CandidateUpsert(
                security_id=s_in2, ticker="NEW2", company_name="New Entrant 2", state="inbox"
            )
        ],
    )
    db.commit()

    yield {
        "db": db,
        "asof": asof,
        "w_a": w_a,
        "w_b": w_b,
        "a": _client("a@pb.test"),
        "b": _client("b@pb.test"),
        "t1_id": t1_id,
        "t2_id": t2_id,
        "s_shared": s_shared,
        "s_etf": s_etf,
    }
    app.dependency_overrides.clear()
    auth.reset_throttle()
    get_settings.cache_clear()


def test_playbook_crud_rollup_and_workspace_isolation(world):
    a, b = world["a"], world["b"]
    t1_id, t2_id = world["t1_id"], world["t2_id"]

    # 1. Create playbook with ordered sibling cards
    r_create = a.post(
        "/playbooks",
        json={
            "name": "AI Power Infrastructure",
            "narrative": "Full capital rotation from baseload generation to grid and cooling bottlenecks.",
            "cards": [
                {"thesis_id": str(t1_id), "position": 0, "role_note": "Lead liquidity"},
                {"thesis_id": str(t2_id), "position": 1, "role_note": "Bottleneck"},
            ],
        },
    )
    assert r_create.status_code == 200, r_create.text
    pb = r_create.json()
    pb_id = pb["id"]
    assert pb["name"] == "AI Power Infrastructure"
    assert [c["thesis_id"] for c in pb["cards"]] == [str(t1_id), str(t2_id)]
    assert pb["cards"][0]["role_note"] == "Lead liquidity"
    assert pb["cards"][0]["return_1w"] is not None and pb["cards"][0]["return_1w"] > 0
    assert pb["cards"][0]["return_1m"] is not None and pb["cards"][0]["return_1m"] > 0
    assert pb["total_unseen_inbox"] == 2

    # 2. Combined deduped universe (GRID appears ONCE with 2 card badges!), ETF sleeves, Catalyst Calendar
    by_ticker = {u["ticker"]: u for u in pb["universe"]}
    assert set(by_ticker) == {"GRID", "NUK1", "COOL"}
    assert len(by_ticker["GRID"]["cards"]) == 2
    assert by_ticker["GRID"]["confirmed_purity_pct"] == 78.0
    assert len(pb["etf_sleeves"]) == 1
    assert pb["etf_sleeves"][0]["ticker"] == "NLRX"
    assert len(pb["etf_sleeves"][0]["cards"]) == 2
    # Catalysts sorted chronologically across sibling cards
    assert [c["label"] for c in pb["catalysts"]] == ["Hyperscaler capex guide", "DOE loan close"]

    # 3. List playbooks
    r_list = a.get("/playbooks", params={"asof": world["asof"].isoformat()})
    assert r_list.status_code == 200, r_list.text
    listed = r_list.json()
    assert len(listed) == 1
    assert listed[0]["id"] == pb_id
    assert listed[0]["total_unseen_inbox"] == 2
    assert listed[0]["cards"][0]["voting_count"] == 2
    assert listed[0]["cards"][0]["return_1m"] is not None

    # 4. Update playbook (rename + reverse card order)
    r_upd = a.put(
        f"/playbooks/{pb_id}",
        json={
            "name": "AI Power & Grid Rotation",
            "cards": [
                {"thesis_id": str(t2_id), "position": 0, "role_note": "Primary bottleneck"},
                {"thesis_id": str(t1_id), "position": 1, "role_note": "Upstream"},
            ],
        },
    )
    assert r_upd.status_code == 200, r_upd.text
    assert r_upd.json()["name"] == "AI Power & Grid Rotation"
    assert [c["thesis_id"] for c in r_upd.json()["cards"]] == [str(t2_id), str(t1_id)]

    # 5. Archive & unarchive
    r_arch = a.post(f"/playbooks/{pb_id}/archive")
    assert r_arch.status_code == 200 and r_arch.json()["archived"] is True
    assert a.get("/playbooks").json() == []
    assert len(a.get("/playbooks", params={"include_archived": "true"}).json()) == 1

    r_unarch = a.post(f"/playbooks/{pb_id}/unarchive")
    assert r_unarch.status_code == 200 and r_unarch.json()["archived"] is False
    assert len(a.get("/playbooks").json()) == 1

    # 6. Strict cross-workspace isolation: B sees nothing and gets 404 everywhere.
    assert b.get("/playbooks").json() == []
    assert b.get(f"/playbooks/{pb_id}").status_code == 404
    assert b.put(f"/playbooks/{pb_id}", json={"name": "Hijack"}).status_code == 404
    assert b.post(f"/playbooks/{pb_id}/archive").status_code == 404
    assert b.post(f"/playbooks/{pb_id}/unarchive").status_code == 404
    # B cannot attach A's thesis to B's own playbook (404).
    r_foreign = b.post(
        "/playbooks",
        json={"name": "Sneaky", "cards": [{"thesis_id": str(t1_id)}]},
    )
    assert r_foreign.status_code == 404


def test_playbook_trailing_returns_respects_split_view_scale(world):
    from decimal import Decimal

    from app.routers.playbooks import _batch_trailing_returns
    from domain.splits import STATUS_CONFIRMED
    from repositories import split_repo

    db = world["db"]
    asof = world["asof"]
    s_split = _security(db, "SPLT")
    # 25 weekday bars: constant split-adjusted close = 10.0 across all bars, with a 2-for-1 forward
    # split effective 3 days before asof. At a past asof BEFORE the split, PointInTimeData unwinds the
    # future split via on_view_scale, so latest_price doubles to 20.0 while trailing return stays 0.0%.
    bars = _bars_trending_up(asof, 25, start=10.0, step=0.0)
    ingest_prices(db, s_split, bars)
    split_day = bars[-2]["d"]
    past_asof = bars[-4]["d"]
    split_repo.append_version(
        db,
        tenant_id=DATA_TENANT_ID,
        security_id=s_split,
        key_date=split_day,
        values={
            "effective_date": split_day,
            "ratio_from": Decimal("1"),
            "ratio_to": Decimal("2"),
            "status": STATUS_CONFIRMED,
            "confirmed_via": "operator",
            "value_source": "sec",
            "valid_from": split_day,
        },
        action=split_repo.ACTION_CONFIRM,
        author=split_repo.AUTHOR_OPERATOR,
    )
    db.commit()

    past_res = _batch_trailing_returns(db, [s_split], past_asof)[s_split]
    assert past_res["latest_price"] == pytest.approx(20.0)
    assert past_res["return_1w"] == 0.0
    assert past_res["return_1m"] == 0.0


def test_playbook_purity_respects_bitemporal_known_at_gate(world):
    from domain.market_time import known_at_for_asof

    db = world["db"]
    asof = world["asof"]
    a = world["a"]
    w_a = world["w_a"]
    t1_id = world["t1_id"]
    past_asof = asof - timedelta(days=10)

    # Create a fresh synthetic security with a purity fact whose valid_from <= past_asof
    # but whose recorded_at is AFTER known_at_for_asof(past_asof) (ratified later).
    s_late = _security(db, "ZRBX")
    t_hist = Thesis(
        id=uuid.uuid4(),
        tenant_id=w_a,
        name="Test Card Purity Bitemporal",
        narrative="Synthetic bitemporal purity test card.",
        segments=[Segment(label="Core")],
        basket=[BasketMember(ticker="ZRBX", role="member", security_id=s_late, segment="Core")],
    )
    thesis_repo.upsert(db, t_hist)
    ingest_revenue_mix(
        db,
        s_late,
        segment_label="Synthetic Segment",
        mix_pct=85.0,
        tenant_id=w_a,
        source="10-k-segment",
        source_ref="https://www.sec.gov/Archives/edgar/data/9990001/000999000126000001/",
        event_date=past_asof - timedelta(days=30),
        ratified_by="a@pb.test",
        recorded_at=known_at_for_asof(past_asof) + timedelta(hours=2),
    )
    db.commit()

    r_create = a.post(
        "/playbooks",
        json={
            "name": "Test Bitemporal Playbook",
            "cards": [
                {"thesis_id": str(t_hist.id), "position": 0},
                {"thesis_id": str(t1_id), "position": 1},
            ],
        },
    )
    assert r_create.status_code == 200, r_create.text
    pb_id = r_create.json()["id"]

    # Past asof BEFORE ratification: must NOT leak future-recorded purity.
    r_past = a.get(f"/playbooks/{pb_id}", params={"asof": past_asof.isoformat()})
    assert r_past.status_code == 200, r_past.text
    past_by_ticker = {u["ticker"]: u for u in r_past.json()["universe"]}
    assert past_by_ticker["ZRBX"]["confirmed_purity_pct"] is None

    # Live asof AFTER ratification: purity IS visible.
    r_live = a.get(f"/playbooks/{pb_id}")
    assert r_live.status_code == 200, r_live.text
    live_by_ticker = {u["ticker"]: u for u in r_live.json()["universe"]}
    assert live_by_ticker["ZRBX"]["confirmed_purity_pct"] == 85.0


def test_a_playbook_says_what_it_leaves_out(world):
    db, a, asof = world["db"], world["a"], world["asof"]
    s_new, s_bare = _security(db, "FRSH"), _security(db, "BARE")
    ingest_prices(db, s_new, _bars_trending_up(asof, 10))  # a week of prices, not a month
    t = Thesis(
        id=uuid.uuid4(),
        tenant_id=world["w_a"],
        name="Left out",
        narrative="Synthetic.",
        segments=[Segment(label="Core"), Segment(label="Other")],
        basket=[
            BasketMember(ticker="GRID", role="r", security_id=world["s_shared"], segment="Core"),
            BasketMember(ticker="FRSH", role="r", security_id=s_new, segment="Core"),
            BasketMember(ticker="BARE", role="r", security_id=s_bare, segment="Core"),
            BasketMember(ticker="NOID", role="r", segment="Core"),
            BasketMember(ticker="NOID", role="r", segment="Other"),
        ],
    )
    thesis_repo.upsert(db, t)
    db.commit()
    cards = [{"thesis_id": str(t.id)}, {"thesis_id": str(world["t1_id"])}]
    pb = a.post("/playbooks", json={"name": "Gaps", "cards": cards}).json()
    assert pb["left_out"] == [{"thesis_id": str(t.id), "thesis_name": "Left out", "ticker": "NOID"}]
    assert "NOID" not in {u["ticker"] for u in pb["universe"]}
    listed = a.get("/playbooks", params={"asof": asof.isoformat()}).json()[0]
    for payload in (pb, listed):
        gap, whole = (
            (c["unmatched_count"], c["unpriced_1w_count"], c["unpriced_1m_count"])
            for c in payload["cards"]
        )
        assert gap == (1, 1, 2)
        assert whole == (0, 0, 0)
