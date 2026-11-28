"""Playbooks on Core Dashboards: pure unit tests + DB-backed route & workspace-isolation tests.

Covers:
- ``dashboards.baskets.playbook_buckets`` (many-to-many membership + ``No Playbook`` fallback).
- ``dashboards.chain_wave.playbook_wave_inputs`` & ``playbook_chain_wave`` (capital-rotation order,
  deduped umbrella row, flagged names left out, window slicing).
- ``dashboards.rotation_quadrant`` and ``dashboards.rotation_map`` with ``group_by="playbook"``.
- DB-backed FastAPI endpoints:
  - ``GET /dashboards/chain-wave/playbooks`` and ``GET /dashboards/chain-wave/playbook/{playbook_id}``
    (ordered sibling cards, cache hit + invalidation on reorder, 404 on archived/foreign playbook,
    workspace isolation).
  - ``GET /dashboards/rotation-quadrant?group_by=playbook`` and
    ``GET /dashboards/rotation-map?group_by=playbook`` (derived live off cached base read, workspace
    isolation).
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, time, timedelta, timezone
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from app import auth
from app.deps import get_conn
from app.main import app
from dashboards.baskets import Membership, PlaybookSpec, playbook_buckets
from dashboards.cache import CACHE
from dashboards.chain_wave import (
    PLAYBOOK_ALL_LABEL,
    PlaybookCardSpec,
    playbook_chain_wave,
    playbook_wave_inputs,
)
from dashboards.rotation_map import CompanyTape, RotationInputs, rotation_map
from dashboards.rotation_quadrant import quadrant_inputs, rotation_quadrant
from db.bitemporal import append_fact
from domain.scopes import DATA_TENANT_ID
from domain.settings import get_settings
from domain.thesis import BENCH_LABEL, CONTEXT_LABEL, BasketMember, Segment, Thesis
from repositories import playbook_repo, thesis_repo
from tests.auth_fixtures import sign_out
from tests.session_days import bar_days

ASOF = date(2026, 6, 5)  # Friday
PASSWORD = "correct horse battery"


def _weekdays(start: date, end: date) -> list[date]:
    out: list[date] = []
    d = start
    while d <= end:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def _steps(
    ds: list[date], first: float, moves: dict[date, float] | None = None
) -> dict[date, float]:
    out: dict[date, float] = {}
    level = first
    for d in ds:
        level = (moves or {}).get(d, level)
        out[d] = level
    return out


def _ms(
    tid: UUID, card: str, ticker: str, sid: UUID | None, seg: str | None = "Core"
) -> Membership:
    return Membership(
        thesis_id=tid,
        thesis_name=card,
        ticker=ticker,
        security_id=sid,
        segment=seg,
        silent=seg in (CONTEXT_LABEL, BENCH_LABEL),
    )


# ---------------------------------------------------------------------------------------------------------
# Pure unit tests: baskets.playbook_buckets, chain_wave Playbook mode, rotation quadrant/map by Playbook
# ---------------------------------------------------------------------------------------------------------


def test_playbook_buckets_many_to_many_and_unassigned_fallback():
    t1, t2, t3 = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    s1, s2, s3 = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    pb_a, pb_b = uuid.uuid4(), uuid.uuid4()
    rows = [
        _ms(t1, "Turbines", "AAA", s1),
        _ms(t2, "Grid", "BBB", s2),
        _ms(t3, "Orphan", "CCC", s3),
    ]
    specs = [
        PlaybookSpec(playbook_id=pb_a, name="AI Power", thesis_ids=(t1, t2)),
        PlaybookSpec(playbook_id=pb_b, name="Utilities", thesis_ids=(t2,)),
    ]
    buckets = playbook_buckets(rows, specs)
    by_label = {label: (ms_list, meta) for ms_list, label, meta in buckets.values()}
    assert set(by_label) == {"AI Power", "Utilities", "No Playbook"}
    assert [m.ticker for m in by_label["AI Power"][0]] == ["AAA", "BBB"]
    assert by_label["AI Power"][1]["playbook_id"] == pb_a
    assert [m.ticker for m in by_label["Utilities"][0]] == ["BBB"]
    assert by_label["Utilities"][1]["playbook_id"] == pb_b
    assert [m.ticker for m in by_label["No Playbook"][0]] == ["CCC"]
    assert by_label["No Playbook"][1]["playbook_id"] is None


def test_playbook_chain_wave_preserves_rotation_order_and_dedupes_umbrella_row():
    sessions = _weekdays(date(2026, 5, 4), ASOF)
    pb_id, t1, t2 = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    s1, s2, s_flag = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    spy = _steps(sessions, 100.0)
    c1 = _steps(sessions, 10.0, {date(2026, 5, 20): 11.0})  # +10% in W1
    c2 = _steps(sessions, 20.0, {date(2026, 5, 27): 22.0})  # +10% in W2
    c_flag = _steps(sessions, 5.0, {date(2026, 5, 27): 500.0})

    # s1 appears on BOTH sibling cards: umbrella "All Playbook names" row must count s1 once
    cards = [
        PlaybookCardSpec(
            thesis_id=t1,
            thesis_name="Stage 1: Chips",
            order=1,
            position=0,
            role_note="First wave",
            memberships=(_ms(t1, "Stage 1: Chips", "CHP", s1),),
        ),
        PlaybookCardSpec(
            thesis_id=t2,
            thesis_name="Stage 2: Power",
            order=2,
            position=1,
            role_note="Second wave",
            memberships=(
                _ms(t2, "Stage 2: Power", "CHP", s1),
                _ms(t2, "Stage 2: Power", "PWR", s2),
                _ms(t2, "Stage 2: Power", "BAD", s_flag),
            ),
        ),
    ]
    inputs = playbook_wave_inputs(
        playbook_id=pb_id,
        playbook_name="AI Infra",
        cards=cards,
        closes={s1: c1, s2: c2, s_flag: c_flag},
        spy=spy,
        asof=ASOF,
        flagged={s_flag: "mixed-scale price history"},
    )
    page13 = playbook_chain_wave(inputs, asof=ASOF, weeks=13)
    assert [(r.kind, r.order, r.label, r.role_note) for r in page13.rows] == [
        ("card", 1, "Stage 1: Chips", "First wave"),
        ("card", 2, "Stage 2: Power", "Second wave"),
        ("all", None, PLAYBOOK_ALL_LABEL, None),
    ]
    # Stage 1: +10% vs flat SPY in W1 (third from last)
    assert page13.rows[0].cells[-3].diff == pytest.approx(10.0)
    assert page13.rows[0].cells[-2].diff == pytest.approx(0.0)
    # Stage 2 has CHP + PWR priced, BAD left out for flag
    assert (page13.rows[1].names, page13.rows[1].priced) == (3, 2)
    assert [(f.ticker, f.reason) for f in page13.flagged] == [("BAD", "mixed-scale price history")]
    # Umbrella row counts CHP once, PWR once, BAD once (names=3, priced=2)
    assert (page13.rows[2].names, page13.rows[2].priced) == (3, 2)
    # Window slicing
    page26 = playbook_chain_wave(inputs, asof=ASOF, weeks=26)
    assert len(page13.week_columns) == 13 and len(page26.week_columns) == 26
    assert page13.rows[0].cells == page26.rows[0].cells[-13:]


def test_rotation_quadrant_and_map_group_by_playbook_live():
    n = 140
    ds = [ASOF - timedelta(days=n - 1 - i) for i in range(n)]
    t1, t2, pb_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    sids = [uuid.uuid4() for _ in range(6)]
    spy = {d: 100.0 for d in ds}
    wave = [1.0 + 0.002 * i + 0.04 * ((i % 25) / 25.0) for i in range(n)]
    rows = [
        _ms(t1, "Power", "P1", sids[0]),
        _ms(t1, "Power", "P2", sids[1]),
        _ms(t1, "Power", "P3", sids[2]),
        _ms(t2, "Orphan", "O1", sids[3]),
        _ms(t2, "Orphan", "O2", sids[4]),
        _ms(t2, "Orphan", "O3", sids[5]),
    ]
    closes = {sids[i]: {d: 10.0 * w for d, w in zip(ds, wave)} for i in range(3)}
    closes |= {sids[i]: {d: 10.0 / w for d, w in zip(ds, wave)} for i in range(3, 6)}
    pb = PlaybookSpec(playbook_id=pb_id, name="Energy Stack", thesis_ids=(t1,))

    q_inputs = quadrant_inputs(
        memberships=rows,
        closes=closes,
        spy=spy,
        identity={},
        asof=ASOF,
        include_silent=False,
        live_cards=2,
        cards_counted=2,
        cards_not_yet_created=0,
        roster_fallback_cards=0,
    )
    q_page = rotation_quadrant(q_inputs, asof=ASOF, group_by="playbook", playbooks=[pb])
    assert {g.label for g in q_page.groups} == {"Energy Stack", "No Playbook"}
    pb_g = next(g for g in q_page.groups if g.playbook_id == pb_id)
    assert pb_g.status == "plotted" and pb_g.names == 3 and pb_g.priced == 3

    tapes = {
        sids[i]: CompanyTape(
            returns={
                "ret_1d": 0.5,
                "ret_7d": 2.0,
                "ret_30d": 5.0 if i < 3 else -3.0,
                "ret_90d": 8.0,
                "ret_1y": 15.0,
            },
            priced=True,
        )
        for i in range(6)
    }
    r_inputs = RotationInputs(
        live_cards=2,
        cards_counted=2,
        cards_not_yet_created=0,
        roster_fallback_cards=0,
        memberships=tuple(rows),
        tapes=tapes,
        spy={"ret_1d": 0.1, "ret_7d": 0.5, "ret_30d": 1.0, "ret_90d": 2.0, "ret_1y": 5.0},
    )
    r_page = rotation_map(r_inputs, {}, asof=ASOF, group_by="playbook", playbooks=[pb])
    assert {g.playbook_name or "No Playbook" for g in r_page.groups} == {
        "Energy Stack",
        "No Playbook",
    }
    pb_row = next(g for g in r_page.groups if g.playbook_id == pb_id)
    w_30d = next(w for w in pb_row.windows if w.key == "ret_30d")
    assert pb_row.names == 3 and w_30d.n == 3 and w_30d.median == pytest.approx(5.0)


# ---------------------------------------------------------------------------------------------------------
# DB-backed route & workspace-isolation tests
# ---------------------------------------------------------------------------------------------------------


def _workspace(db, label: str) -> UUID:
    wid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO tenant (id, name, kind) VALUES (%s, %s, 'workspace')", (wid, label)
        )
    return wid


def _security(db, ticker: str, cik: str | None, kind: str = "equity") -> UUID:
    sid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, cik, instrument_kind, valid_from) "
            "VALUES (%s, %s, %s, %s, %s, %s)",
            (sid, DATA_TENANT_ID, ticker, cik, kind, "2025-01-01"),
        )
    return sid


def _price(db, sid: UUID, d: date, close: float) -> None:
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
            "recorded_at": datetime.combine(d, time.min, tzinfo=timezone.utc),
        },
    )


def _login(email: str) -> TestClient:
    c = TestClient(app, base_url="https://testserver", raise_server_exceptions=False)
    r = c.post("/auth/login", json={"email": email, "password": PASSWORD})
    assert r.status_code == 200, r.text
    return c


def test_playbook_dashboard_routes_cache_reorder_and_workspace_isolation(db, monkeypatch):
    """End-to-end DB test:
    1. Workspace A has 2 sibling cards in a Playbook (each with 3 priced names) + 150 bars ending at ASOF.
    2. Chain Wave Playbooks list & Playbook wave return ordered sibling cards, cache on 2nd hit, and
       invalidate cleanly when card order changes (no stale cached order).
    3. Rotation Quadrant & Rotation Map support ``group_by=playbook`` live off the cached base read.
    4. Workspace B sees no Playbooks, gets 404 on A's Playbook wave, and sees no A Playbooks in
       ``group_by=playbook`` on Rotation Quadrant / Rotation Map.
    5. Archiving A's Playbook hides it from Chain Wave Playbooks and returns 404 on its wave endpoint.
    """
    sign_out(app)
    app.dependency_overrides[get_conn] = lambda: db
    with db.cursor() as cur:
        cur.execute("TRUNCATE app_user CASCADE")
    auth.reset_throttle()
    monkeypatch.delenv("ALPHADECK_COOKIE_SECURE", raising=False)
    get_settings.cache_clear()
    CACHE.clear()

    try:
        w_a = _workspace(db, "pb-dash-A")
        w_b = _workspace(db, "pb-dash-B")
        auth.create_user(
            db, email="pba@iso.test", display_name="A", password=PASSWORD, workspace_id=w_a
        )
        auth.create_user(
            db, email="pbb@iso.test", display_name="B", password=PASSWORD, workspace_id=w_b
        )

        n = 150
        ds = bar_days(ASOF, n)
        spy_id = _security(db, "SPY", None, kind="etf")
        tickers = ["PBA1", "PBA2", "PBA3", "PBB1", "PBB2", "PBB3"]
        sids = {t: _security(db, t, f"000777000{i}") for i, t in enumerate(tickers)}
        for i, d in enumerate(ds):
            _price(db, spy_id, d, 100.0 + 0.02 * i)
            for k, t in enumerate(tickers):
                drift = 0.08 if k < 3 else -0.04
                _price(db, sids[t], d, 20.0 + drift * i + (0.3 if i % 6 == 0 else 0.0))

        t1 = Thesis(
            id=uuid.uuid4(),
            tenant_id=w_a,
            name="Power Gen",
            narrative="n",
            segments=[Segment(label="Core")],
            basket=[
                BasketMember(ticker=t, role="m", security_id=sids[t], segment="Core")
                for t in tickers[:3]
            ],
        )
        t2 = Thesis(
            id=uuid.uuid4(),
            tenant_id=w_a,
            name="Grid Gear",
            narrative="n",
            segments=[Segment(label="Core")],
            basket=[
                BasketMember(ticker=t, role="m", security_id=sids[t], segment="Core")
                for t in tickers[3:]
            ],
        )
        thesis_repo.upsert(db, t1)
        thesis_repo.upsert(db, t2)
        with db.cursor() as cur:
            cur.execute(
                "UPDATE thesis SET created_at = %s WHERE id = ANY(%s)",
                ("2026-01-02", [t1.id, t2.id]),
            )
        pb = playbook_repo.create_playbook(
            db,
            w_a,
            name="AI Electricity",
            narrative="capital rotation",
            cards=[
                {"thesis_id": t1.id, "position": 0, "role_note": "Lead"},
                {"thesis_id": t2.id, "position": 1, "role_note": "Follow"},
            ],
        )
        db.commit()

        ca, cb = _login("pba@iso.test"), _login("pbb@iso.test")
        asof_s = ASOF.isoformat()

        # 1. Chain Wave Playbooks picker (A sees 1, B sees 0)
        list_a = ca.get("/dashboards/chain-wave/playbooks", params={"asof": asof_s})
        assert list_a.status_code == 200, list_a.text
        assert [p["playbook_id"] for p in list_a.json()["playbooks"]] == [str(pb.id)]
        assert list_a.json()["playbooks"][0]["cards"] == 2

        list_b = cb.get("/dashboards/chain-wave/playbooks", params={"asof": asof_s})
        assert list_b.status_code == 200 and list_b.json()["playbooks"] == []

        # 2. Chain Wave Playbook endpoint: ordered sibling cards + cache hit
        wave_url = f"/dashboards/chain-wave/playbook/{pb.id}"
        w1 = ca.get(wave_url, params={"asof": asof_s, "weeks": 13})
        assert w1.status_code == 200, w1.text
        b1 = w1.json()
        assert b1["cache"] == "computed"
        assert [r["label"] for r in b1["rows"]] == ["Power Gen", "Grid Gear", PLAYBOOK_ALL_LABEL]
        assert [r["order"] for r in b1["rows"]] == [1, 2, None]
        assert b1["cards_counted"] == 2 and b1["spy_available"] is True

        w2 = ca.get(wave_url, params={"asof": asof_s, "weeks": 26})
        assert w2.status_code == 200 and w2.json()["cache"] == "hit"
        assert len(w2.json()["week_columns"]) == 26

        # Workspace B cannot read A's Playbook wave
        assert cb.get(wave_url, params={"asof": asof_s}).status_code == 404

        # Reordering sibling cards invalidates the cached wave immediately
        playbook_repo.set_playbook_cards(
            db,
            pb.id,
            w_a,
            [{"thesis_id": t2.id, "position": 0}, {"thesis_id": t1.id, "position": 1}],
        )
        db.commit()
        w3 = ca.get(wave_url, params={"asof": asof_s, "weeks": 13})
        assert w3.status_code == 200
        assert w3.json()["cache"] == "computed"
        assert [r["label"] for r in w3.json()["rows"]] == [
            "Grid Gear",
            "Power Gen",
            PLAYBOOK_ALL_LABEL,
        ]

        # 3. Rotation Quadrant & Rotation Map with group_by=playbook
        rq_a = ca.get(
            "/dashboards/rotation-quadrant", params={"asof": asof_s, "group_by": "playbook"}
        )
        assert rq_a.status_code == 200, rq_a.text
        rq_body = rq_a.json()
        assert rq_body["group_by"] == "playbook"
        assert [g["playbook_name"] for g in rq_body["groups"]] == ["AI Electricity"]
        assert rq_body["groups"][0]["playbook_id"] == str(pb.id)
        assert rq_body["groups"][0]["status"] == "plotted" and rq_body["groups"][0]["priced"] == 6

        rq_b = cb.get(
            "/dashboards/rotation-quadrant", params={"asof": asof_s, "group_by": "playbook"}
        )
        assert rq_b.status_code == 200 and rq_b.json()["groups"] == []

        rm_a = ca.get("/dashboards/rotation-map", params={"asof": asof_s, "group_by": "playbook"})
        assert rm_a.status_code == 200, rm_a.text
        rm_body = rm_a.json()
        assert rm_body["group_by"] == "playbook"
        assert [g["playbook_name"] for g in rm_body["groups"]] == ["AI Electricity"]
        assert rm_body["groups"][0]["playbook_id"] == str(pb.id)

        rm_b = cb.get("/dashboards/rotation-map", params={"asof": asof_s, "group_by": "playbook"})
        assert rm_b.status_code == 200 and rm_b.json()["groups"] == []

        # 4. Archiving hides Playbook from Chain Wave
        playbook_repo.archive_playbook(db, pb.id, w_a, archived=True)
        db.commit()
        assert (
            ca.get("/dashboards/chain-wave/playbooks", params={"asof": asof_s}).json()["playbooks"]
            == []
        )
        assert ca.get(wave_url, params={"asof": asof_s}).status_code == 404
    finally:
        app.dependency_overrides.clear()
        auth.reset_throttle()
        get_settings.cache_clear()
        CACHE.clear()
