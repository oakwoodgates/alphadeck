"""The Stale companies tab's routes (``/admin/stale-companies``), proven with REAL sign-ins (the ``world`` pattern of
``tests/app/test_admin_platform_values_api.py``): a plain user A whose card holds the company, and the steward S.

A plain user gets 403 on every route and writes nothing; the steward reads the proposal from a stored Form 15,
decides, sees the company leave the share-count queue's ``past-age-limit`` list, and reopens it back.

DB-backed (the shared ``db`` fixture; skips when Postgres is unreachable).
"""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from app import auth
from app.deps import get_conn
from app.errors import PLATFORM_VALUE_SENTENCES
from app.main import app
from dashboards.cache import CACHE
from domain.scopes import DATA_TENANT_ID
from domain.settings import get_settings
from ingest.shares import ingest_shares_outstanding
from tests.auth_fixtures import sign_out

PASSWORD = "correct horse battery"
BASE = "/admin/stale-companies"
REF = "https://www.sec.gov/Archives/edgar/data/1234567/000123456724000001/q.htm"
F15 = "https://www.sec.gov/Archives/edgar/data/1234567/000123456724000009/"


def _client(email: str) -> TestClient:
    c = TestClient(app, base_url="https://testserver", raise_server_exceptions=False)
    r = c.post("/auth/login", json={"email": email, "password": PASSWORD})
    assert r.status_code == 200, r.text
    return c


@pytest.fixture
def world(db, security_id, pinned_today, monkeypatch):
    sign_out(app)
    app.dependency_overrides[get_conn] = lambda: db
    with db.cursor() as cur:
        cur.execute("TRUNCATE app_user CASCADE")
    auth.reset_throttle()
    monkeypatch.delenv("ALPHADECK_SYSTEM_TOKEN", raising=False)
    monkeypatch.delenv("ALPHADECK_COOKIE_SECURE", raising=False)
    get_settings.cache_clear()
    CACHE.clear()
    ws = {}
    for x in ("A", "S"):
        ws[x] = uuid.uuid4()
        with db.cursor() as cur:
            cur.execute(
                "INSERT INTO tenant (id, name, kind) VALUES (%s, %s, 'workspace')",
                (ws[x], f"stale proof {x}"),
            )
    auth.create_user(
        db, email="a@sc.test", display_name="A", password=PASSWORD, workspace_id=ws["A"]
    )
    auth.create_user(
        db,
        email="s@sc.test",
        display_name="S",
        password=PASSWORD,
        role="super_admin",
        workspace_id=ws["S"],
    )
    db.commit()
    a = _client("a@sc.test")
    r = a.post(
        "/workbench/theses",
        json={
            "name": f"A card {uuid.uuid4().hex[:8]}",
            "narrative": "A synthetic narrative for the stale-company proof",
            "basket": [{"ticker": "DEVCO", "role": "the name", "security_id": str(security_id)}],
            "segments": [],
        },
    )
    assert r.status_code == 200, r.text
    count_day = pinned_today - timedelta(days=700)
    fid = ingest_shares_outstanding(
        db,
        security_id,
        shares=5_000_000,
        source="cover",
        source_ref=REF,
        event_date=count_day,
        ratified_by="auto",
        tenant_id=DATA_TENANT_ID,
    )
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO fact_filing_index (tenant_id, security_id, form, accession, filed, source_ref, "
            "valid_from) VALUES (%s, %s, '15-12G', '0001234567-24-000009', %s, %s, %s)",
            (
                DATA_TENANT_ID,
                security_id,
                count_day + timedelta(days=50),
                F15,
                count_day + timedelta(days=50),
            ),
        )
    db.commit()
    yield {"sid": security_id, "fid": fid, "asof": pinned_today, "a": a, "s": _client("s@sc.test")}
    app.dependency_overrides.clear()
    auth.reset_throttle()
    get_settings.cache_clear()
    CACHE.clear()


def _rows(db) -> int:
    db.rollback()
    with db.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM stale_company_decision")
        n = cur.fetchone()["n"]
    db.rollback()
    return n


def _aged_in_queue(client: TestClient, sid: uuid.UUID) -> bool:
    r = client.get(
        "/admin/platform-values/queue", params={"section": "all", "flag": "past-age-limit"}
    )
    assert r.status_code == 200, r.text
    return any(i["security_id"] == str(sid) for i in r.json()["items"])


def test_a_plain_user_gets_403_on_every_route_and_writes_nothing(world, db):
    a, sid = world["a"], world["sid"]
    for method, path, body in (
        ("get", BASE, None),
        (
            "post",
            f"{BASE}/{sid}/decide",
            {"action": "keep", "reason": "deregistered", "note": "x"},
        ),
        ("post", f"{BASE}/decisions/{uuid.uuid4()}/reopen", {}),
    ):
        r = getattr(a, method)(path, **({"json": body} if body is not None else {}))
        assert r.status_code == 403, (path, r.text)
    assert _rows(db) == 0


def test_the_steward_reads_the_proposal_decides_and_reopens(world, db):
    s, sid = world["s"], world["sid"]
    r = s.get(BASE)
    assert r.status_code == 200, r.text
    (row,) = [c for c in r.json()["to_decide"] if c["security_id"] == str(sid)]
    assert row["cards"] == 1 and row["age_days"] == 700 and not row["withheld"]
    assert row["proposal"]["reason"] == "deregistered"
    assert row["proposal"]["form"] == "15-12G"
    assert row["proposal"]["url"] == F15
    assert _rows(db) == 0  # the proposal wrote nothing
    assert _aged_in_queue(s, sid)

    r = s.post(
        f"{BASE}/{sid}/decide",
        json={"action": "withhold", "reason": "deregistered", "note": "Form 15 in 2024"},
    )
    assert r.status_code == 200, r.text
    (row,) = r.json()["decided"]
    assert row["withheld"] and row["standing"]["action"] == "withhold"
    assert row["standing"]["evidence_form"] == "15-12G"
    assert row["standing"]["decided_by"] == "s@sc.test"
    assert not _aged_in_queue(s, sid)
    # the company page says the count is withheld; the user's read shows no count
    assert s.get(f"/admin/platform-values/{sid}").json()["shares"]["withheld"] is True
    mine = world["a"].get(f"/platform-values/{sid}").json()["shares"]
    assert (mine["state"], mine["reason"], mine.get("value")) == ("no_value", "withheld", None)

    r = s.post(
        f"{BASE}/{sid}/decide", json={"action": "keep", "reason": "deregistered", "note": "x"}
    )
    assert r.status_code == 409
    assert r.json()["detail"].startswith(PLATFORM_VALUE_SENTENCES["stale_already_decided"])
    assert _rows(db) == 1

    r = s.post(f"{BASE}/decisions/{row['standing']['id']}/reopen", json={})
    assert r.status_code == 200, r.text
    (back,) = [c for c in r.json()["to_decide"] if c["security_id"] == str(sid)]
    assert not back["withheld"] and back["standing"] is None
    assert [h["action"] for h in back["history"]] == ["reopen", "withhold"]
    assert _aged_in_queue(s, sid)
    assert _rows(db) == 2


def test_a_bad_request_is_refused_with_its_sentence(world, db):
    s, sid = world["s"], world["sid"]
    r = s.post(f"{BASE}/{sid}/decide", json={"action": "keep", "reason": "late_filer", "note": "x"})
    assert r.status_code == 422
    assert r.json()["detail"].startswith(PLATFORM_VALUE_SENTENCES["stale_needs_permanent"])
    r = s.post(f"{BASE}/{uuid.uuid4()}/decide", json={"action": "reason", "reason": "late_filer"})
    assert r.status_code == 404
    assert _rows(db) == 0


def test_the_awaiting_route_drops_a_decided_no_count_company_and_reopen_brings_it_back(world, db):
    from repositories import platform_value_repo as repo

    s = world["s"]
    sid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, cik, valid_from) "
            "VALUES (%s, %s, 'NOCT', '0000000088', '2020-01-01')",
            (sid, DATA_TENANT_ID),
        )
    repo.append_candidate(
        db,
        security_id=sid,
        fact_type="shares_outstanding",
        outcome="flag",
        flags=["no-current-sec-count"],
        source="cover",
        source_ref=REF,
        event_date=world["asof"] - timedelta(days=900),
    )
    db.commit()

    def awaiting() -> bool:
        r = s.get("/admin/platform-values/awaiting")
        assert r.status_code == 200, r.text
        return any(i["security_id"] == str(sid) for i in r.json()["items"])

    assert awaiting()
    r = s.post(
        f"{BASE}/{sid}/decide", json={"action": "keep", "reason": "wound_down", "note": "bankrupt"}
    )
    assert r.status_code == 200, r.text
    assert not awaiting()
    (row,) = [c for c in r.json()["decided"] if c["security_id"] == str(sid)]
    assert row["no_count"] and row["cards"] == 0  # on no card, listed for its own row
    r = s.post(f"{BASE}/decisions/{row['standing']['id']}/reopen", json={})
    assert r.status_code == 200, r.text
    assert awaiting()
