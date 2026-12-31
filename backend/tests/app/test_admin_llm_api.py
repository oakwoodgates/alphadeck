"""The Model routing tab's routes (``/admin/llm/routes``), proven with REAL sign-ins: a plain user P and the steward S.

A plain user gets 403 on every route and writes nothing; the steward reads every seam, routes one, sees the next
client built on it, and clears it back. Every count is a ``count(*)`` of the table, never the read under test. No
route calls a model. The model check (one GET of a provider's models listing) is replaced by a recording fake here,
so no test reaches a provider; its transport is proven in ``tests/llm/test_model_check.py``. DB-backed.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app import auth, llm_routing
from app.deps import get_conn
from app.main import app
from domain.settings import get_settings
from llm.providers import PROVIDERS
from llm.providers.base import ModelCheck
from llm.seams import SEAMS, client_for
from tests.auth_fixtures import sign_out
from tests.db_reset import reset_users
from tests.workspaces import new_workspace

PASSWORD = "correct horse battery"
BASE = "/admin/llm/routes"


def _client(email: str) -> TestClient:
    c = TestClient(app, base_url="https://testserver", raise_server_exceptions=False)
    r = c.post("/auth/login", json={"email": email, "password": PASSWORD})
    assert r.status_code == 200, r.text
    return c


def _count(db) -> int:
    db.rollback()
    with db.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM llm_seam_route")
        n = int(cur.fetchone()["n"])
    db.rollback()
    return n


@pytest.fixture
def world(db, monkeypatch):
    sign_out(app)
    app.dependency_overrides[get_conn] = lambda: db
    reset_users(db)
    with db.cursor() as cur:
        cur.execute("TRUNCATE llm_seam_route")
    auth.reset_throttle()
    monkeypatch.delenv("ALPHADECK_SYSTEM_TOKEN", raising=False)
    monkeypatch.delenv("ALPHADECK_COOKIE_SECURE", raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-not-a-real-key")
    monkeypatch.delenv("ALPHADECK_LLM_OPENAI_API_KEY", raising=False)
    get_settings.cache_clear()
    # the model check: every call recorded; the answer per model id, else found
    checks: dict = {"calls": [], "answers": {}}

    def fake_check(provider: str, model: str, **_kw) -> ModelCheck:
        checks["calls"].append((provider, model))
        return checks["answers"].get(model) or ModelCheck("found", f"{provider} has {model}.")

    monkeypatch.setattr(llm_routing, "check_model", fake_check)
    ids = {}
    for key, role in (("p", "user"), ("s", "super_admin")):
        ids[key] = auth.create_user(
            db,
            email=f"{key}@llm-routing.test",
            display_name=key.upper(),
            password=PASSWORD,
            role=role,
            workspace_id=new_workspace(db, f"llm routing {key}"),
        )
    db.commit()
    yield {
        "ids": ids,
        "checks": checks,
        "p": _client("p@llm-routing.test"),
        "s": _client("s@llm-routing.test"),
    }
    app.dependency_overrides.clear()
    db.rollback()
    with db.cursor() as cur:
        cur.execute("TRUNCATE llm_seam_route")
    db.commit()
    auth.reset_throttle()
    get_settings.cache_clear()


def _seam(body: dict, name: str) -> dict:
    return next(s for s in body["seams"] if s["seam"] == name)


def test_a_plain_user_reaches_no_route_and_writes_nothing(world, db):
    p = world["p"]
    assert p.get(BASE).status_code == 403
    assert p.put(f"{BASE}/keyword", json={"model_setting": "openai:gpt-x"}).status_code == 403
    assert p.delete(f"{BASE}/keyword").status_code == 403
    assert p.post(f"{BASE}/keyword/check", json={}).status_code == 403
    assert _count(db) == 0
    assert world["checks"]["calls"] == []


def test_the_readout_names_every_seam_its_default_and_the_providers(world, db):
    r = world["s"].get(BASE)
    assert r.status_code == 200, r.text
    body = r.json()
    assert [s["seam"] for s in body["seams"]] == list(SEAMS)
    s = get_settings()
    for row in body["seams"]:
        c = client_for(row["seam"])
        assert (row["env_provider"], row["env_model"], row["env_max_tokens"]) == (
            c.provider,
            c.model,
            c.max_tokens,
        )
        assert (row["provider"], row["model"], row["max_tokens"]) == (
            c.provider,
            c.model,
            c.max_tokens,
        )
        assert row["override"] is None and row["override_valid"] is True
        assert row["key_present"] is True  # the Anthropic key is set; a boolean only
        assert row["supports_seam"] is True
        assert row["changes_recall"] is (row["seam"] in {"keyword", "decompose", "research"})
    assert s.llm_keyword_model  # the env dial the readout reflects
    assert "sk-test" not in r.text
    assert {p["name"] for p in body["providers"]} == set(PROVIDERS)
    assert {p["name"]: p["supports_research"] for p in body["providers"]}["openai"] is False
    assert body["history"] == []
    assert _count(db) == 0  # a read writes nothing
    assert world["checks"]["calls"] == []  # and checks nothing: no network call


def test_a_new_provider_appears_with_no_change_here(world, monkeypatch):
    monkeypatch.setitem(PROVIDERS, "zz-new", PROVIDERS["openai"])
    names = [p["name"] for p in world["s"].get(BASE).json()["providers"]]
    assert "zz-new" in names


def test_route_then_clear_a_seam(world, db):
    s = world["s"]
    r = s.put(
        f"{BASE}/keyword",
        json={"model_setting": "openai:gpt-routed", "max_tokens": 900, "note": "Anthropic is down"},
    )
    assert r.status_code == 200, r.text
    assert _count(db) == 1
    assert world["checks"]["calls"] == [("openai", "gpt-routed")]  # the save checked the id once
    row = _seam(r.json(), "keyword")
    assert (row["provider"], row["model"], row["max_tokens"]) == ("openai", "gpt-routed", 900)
    o = row["override"]
    assert (o["model_check"], o["model_check_detail"]) == ("found", "openai has gpt-routed.")
    assert o["model_setting"] == "openai:gpt-routed" and o["note"] == "Anthropic is down"
    assert o["set_by"] == str(world["ids"]["s"]) and o["set_by_email"] == "s@llm-routing.test"
    assert row["key_present"] is False  # no openai key set
    # the next client the seam builds runs on the route
    c = llm_routing.seam_client("keyword")
    assert (c.provider, c.model, c.max_tokens) == ("openai", "gpt-routed", 900)
    assert len(world["checks"]["calls"]) == 1  # building a client checks nothing

    r = s.delete(f"{BASE}/keyword")
    assert r.status_code == 200, r.text
    assert _count(db) == 2  # the clear is a row; nothing was deleted
    row = _seam(r.json(), "keyword")
    assert row["override"] is None
    assert (row["provider"], row["model"]) == (row["env_provider"], row["env_model"])
    assert [h["model_setting"] for h in r.json()["history"]] == [None, "openai:gpt-routed"]
    assert [h["model_check"] for h in r.json()["history"]] == [
        None,
        "found",
    ]  # a clear carries no check
    c = llm_routing.seam_client("keyword")
    assert (c.provider, c.model) == (client_for("keyword").provider, client_for("keyword").model)

    # a clear with nothing in force appends nothing
    assert s.delete(f"{BASE}/keyword").status_code == 200
    assert _count(db) == 2


def test_a_bare_model_id_runs_on_the_default_provider(world, db):
    r = world["s"].put(f"{BASE}/purity", json={"model_setting": "claude-routed"})
    assert r.status_code == 200, r.text
    row = _seam(r.json(), "purity")
    assert row["override"]["model_setting"] == "anthropic:claude-routed"
    assert row["max_tokens"] == get_settings().llm_purity_max_tokens


@pytest.mark.parametrize(
    ("seam", "body", "status", "words"),
    [
        ("research", {"model_setting": "openai:gpt-x"}, 422, "no web search"),
        ("keyword", {"model_setting": "openai:"}, 422, "Name a model id"),
        ("keyword", {"model_setting": "openai:gpt-x", "max_tokens": 0}, 422, None),
        ("keyword", {"model_setting": "openai:gpt-x", "max_tokens": 64001}, 422, None),
        ("nope", {"model_setting": "openai:gpt-x"}, 404, "No such model seam"),
    ],
)
def test_a_route_that_cannot_run_is_refused_and_writes_nothing(
    world, db, seam, body, status, words
):
    r = world["s"].put(f"{BASE}/{seam}", json=body)
    assert r.status_code == status, r.text
    if words:
        assert words in r.json()["detail"]
    assert _count(db) == 0
    assert world["checks"]["calls"] == []  # refused before any check


def test_clearing_an_unknown_seam_is_404(world, db):
    assert world["s"].delete(f"{BASE}/nope").status_code == 404
    assert _count(db) == 0


def test_a_stored_route_on_an_unregistered_provider_shows_invalid_and_is_ignored(world, db):
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO llm_seam_route (seam, model_setting, set_by) VALUES ('flag', 'gone:m', %s)",
            (world["ids"]["s"],),
        )
    db.commit()
    row = _seam(world["s"].get(BASE).json(), "flag")
    assert row["override"]["model_setting"] == "gone:m"
    assert row["override_valid"] is False
    c = client_for("flag")
    assert (row["provider"], row["model"]) == (c.provider, c.model)


# --- the model check -----------------------------------------------------------------------------------------------


def test_a_model_the_provider_does_not_have_is_refused_and_writes_nothing(world, db):
    world["checks"]["answers"]["gpt-6.3-astra"] = ModelCheck(
        "not_found", "anthropic has no model named gpt-6.3-astra."
    )
    r = world["s"].put(f"{BASE}/keyword", json={"model_setting": "anthropic:gpt-6.3-astra"})
    assert r.status_code == 422, r.text
    assert r.json()["detail"] == "anthropic has no model named gpt-6.3-astra."
    assert _count(db) == 0
    assert _seam(world["s"].get(BASE).json(), "keyword")["override"] is None


def test_an_unverifiable_model_is_saved_and_marked_not_verified(world, db):
    world["checks"]["answers"]["gpt-x"] = ModelCheck("unverified", "No key set for this provider.")
    r = world["s"].put(f"{BASE}/keyword", json={"model_setting": "openai:gpt-x"})
    assert r.status_code == 200, r.text
    assert _count(db) == 1
    o = _seam(r.json(), "keyword")["override"]
    assert (o["model_check"], o["model_check_detail"]) == (
        "unverified",
        "No key set for this provider.",
    )
    # the stored outcome is read back as stored; GET runs no check
    calls = len(world["checks"]["calls"])
    o = _seam(world["s"].get(BASE).json(), "keyword")["override"]
    assert o["model_check"] == "unverified"
    assert len(world["checks"]["calls"]) == calls


def test_a_row_saved_before_checks_reads_not_checked(world, db):
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO llm_seam_route (seam, model_setting, set_by) VALUES ('flag', 'openai:m', %s)",
            (world["ids"]["s"],),
        )
    db.commit()
    o = _seam(world["s"].get(BASE).json(), "flag")["override"]
    assert o["model_check"] is None and o["model_check_detail"] is None


@pytest.mark.parametrize(
    ("answer", "status"),
    [
        (ModelCheck("found", "openai has gpt-x."), "found"),
        (ModelCheck("not_found", "openai has no model named gpt-x."), "not_found"),
        (ModelCheck("unverified", "The provider answered HTTP 401."), "unverified"),
    ],
)
def test_the_check_route_answers_each_outcome_and_writes_nothing(world, db, answer, status):
    world["checks"]["answers"]["gpt-x"] = answer
    r = world["s"].post(f"{BASE}/keyword/check", json={"model_setting": "openai:gpt-x"})
    assert r.status_code == 200, r.text
    assert r.json() == {
        "provider": "openai",
        "model": "gpt-x",
        "status": status,
        "detail": answer.detail,
    }
    assert _count(db) == 0
    assert world["checks"]["calls"] == [("openai", "gpt-x")]


def test_the_check_route_with_no_model_checks_what_the_seam_runs_on_now(world, db):
    s = world["s"]
    # a default row: its env provider and model
    r = s.post(f"{BASE}/purity/check")
    assert r.status_code == 200, r.text
    c = client_for("purity")
    assert (r.json()["provider"], r.json()["model"]) == (c.provider, c.model)
    assert s.post(f"{BASE}/purity/check", json={}).status_code == 200
    # an overridden row: its route in force
    assert s.put(f"{BASE}/purity", json={"model_setting": "openai:gpt-routed"}).status_code == 200
    n = _count(db)
    r = s.post(f"{BASE}/purity/check", json={"model_setting": None})
    assert (r.json()["provider"], r.json()["model"]) == ("openai", "gpt-routed")
    assert _count(db) == n


@pytest.mark.parametrize(
    ("seam", "body", "status"),
    [
        ("nope", {}, 404),
        ("research", {"model_setting": "openai:gpt-x"}, 422),
        ("keyword", {"model_setting": "openai:"}, 422),
    ],
)
def test_the_check_route_refuses_what_a_save_would(world, db, seam, body, status):
    r = world["s"].post(f"{BASE}/{seam}/check", json=body)
    assert r.status_code == status, r.text
    assert world["checks"]["calls"] == []
    assert _count(db) == 0


def test_no_response_carries_the_key(world, db):
    s = world["s"]
    texts = [
        s.get(BASE).text,
        s.post(f"{BASE}/keyword/check", json={"model_setting": "claude-x"}).text,
        s.put(f"{BASE}/keyword", json={"model_setting": "claude-x"}).text,
    ]
    assert all("sk-test" not in t for t in texts)
