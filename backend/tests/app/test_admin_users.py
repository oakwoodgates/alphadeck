"""The Admin Users tab's routes (``app/routers/admin_users.py``, docs/AUTH.md "The Users tab").

Real users, real sessions and real bearer tokens (no signed-in override): two stewards and a plain user, each on a
workspace of their own, signed in through ``POST /auth/login``. Every count is a ``count(*)`` of the table, never
a read through the route under test. DB-backed.
"""

from __future__ import annotations

from datetime import timedelta
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient

from app import allowance, auth
from app.deps import get_conn
from app.main import app
from app.oauth import store as oauth_store
from app.routers import admin_users
from domain import market_time
from domain.scopes import DATA_TENANT_ID
from domain.settings import get_settings
from pipeline import backup, onboarding
from tests.auth_fixtures import sign_out
from tests.workspaces import new_workspace

PASSWORD = "correct horse battery"
WEBHOOK = "https://hooks.slack.com/services/T000/B000/users-tab-secret"
TABLES = (
    "app_user",
    "tenant",
    "user_session",
    "api_token",
    "user_meta",
    "user_action_count",
    "account_audit",
)


def _bare() -> TestClient:
    return TestClient(app, base_url="https://testserver", raise_server_exceptions=False)


@pytest.fixture
def world(db, monkeypatch):
    """Stewards ``s`` and ``s2`` and plain user ``p``, each on a workspace of their own; ``s`` and ``p`` signed
    in with a session cookie."""
    sign_out(app)
    app.dependency_overrides[get_conn] = lambda: db
    with db.cursor() as cur:
        cur.execute("TRUNCATE app_user CASCADE")
    auth.reset_throttle()
    monkeypatch.delenv("ALPHADECK_SYSTEM_TOKEN", raising=False)
    get_settings.cache_clear()
    ids, spaces = {}, {}
    for key, role in (("s", "super_admin"), ("s2", "super_admin"), ("p", "user")):
        spaces[key] = new_workspace(db, f"users tab {key} {uuid4().hex[:6]}")
        ids[key] = auth.create_user(
            db,
            email=f"{key}@users-tab.test",
            display_name=key.upper(),
            password=PASSWORD,
            role=role,
            workspace_id=spaces[key],
        )
    db.commit()
    clients = {}
    for key in ("s", "p"):
        c = _bare()
        r = c.post("/auth/login", json={"email": f"{key}@users-tab.test", "password": PASSWORD})
        assert r.status_code == 200, r.text
        clients[key] = c
    yield {"ids": ids, "spaces": spaces, **clients}
    app.dependency_overrides.clear()
    auth.reset_throttle()
    get_settings.cache_clear()


def _count(db, table: str) -> int:
    with db.cursor() as cur:
        cur.execute(f"SELECT count(*) AS n FROM {table}")  # a fixed name from TABLES
        n = cur.fetchone()["n"]
    db.commit()
    return n


def _members(db, workspace_id) -> int:
    with db.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM app_user WHERE workspace_id = %s", (workspace_id,))
        n = cur.fetchone()["n"]
    db.commit()
    return n


def _counts(db) -> dict[str, int]:
    return {t: _count(db, t) for t in TABLES}


def _dump(db) -> dict[str, list]:
    """Every row of every table the tab reads, as text, in a fixed order."""
    out = {}
    with db.cursor() as cur:
        for t in TABLES:
            cur.execute(f"SELECT t::text AS row FROM {t} t ORDER BY 1")
            out[t] = [r["row"] for r in cur.fetchall()]
    db.commit()
    return out


def _audit(db) -> list[dict]:
    with db.cursor() as cur:
        cur.execute(
            "SELECT actor_user_id, target_user_id, target_workspace_id, action, before, after "
            "FROM account_audit ORDER BY recorded_at, id"
        )
        rows = list(cur.fetchall())
    db.commit()
    return rows


def _user_row(db, user_id) -> dict:
    with db.cursor() as cur:
        cur.execute("SELECT * FROM app_user WHERE id = %s", (user_id,))
        row = cur.fetchone()
    db.commit()
    return row


def _listed(client: TestClient, user_id) -> dict:
    body = client.get("/admin/users").json()
    return next(u for u in body["users"] if u["id"] == str(user_id))


# --- the read ----------------------------------------------------------------------------------------------------


def test_the_read_lists_accounts_and_workspaces_and_carries_no_secret(world, db):
    ids, spaces = world["ids"], world["spaces"]
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO user_meta (user_id, slack_webhook_url) VALUES (%s, %s)",
            (ids["p"], WEBHOOK),
        )
    _tid, token = auth.create_api_token(db, ids["p"], "laptop", scopes=["read"])
    assert allowance.take(db, ids["p"], "extract", 2)
    db.commit()

    r = world["s"].get("/admin/users")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["market_day"] == market_time.market_today().isoformat()
    assert body["allowance_limits"]["extract"] == allowance.limit_for("extract")
    assert set(body["allowance_limits"]) == set(allowance.LABELS)

    by_id = {u["id"]: u for u in body["users"]}
    assert set(by_id) == {str(v) for v in ids.values()}
    p, s, s2 = by_id[str(ids["p"])], by_id[str(ids["s"])], by_id[str(ids["s2"])]
    assert (p["email"], p["role"], p["workspace_id"]) == (
        "p@users-tab.test",
        "user",
        str(spaces["p"]),
    )
    assert p["webhook_set"] is True and s["webhook_set"] is False
    assert (p["live_sessions"], p["live_tokens"]) == (1, 1)
    assert (s2["live_sessions"], s2["live_tokens"], s2["last_seen_at"]) == (0, 0, None)
    assert p["last_seen_at"] is not None and p["disabled_at"] is None
    assert p["allowance_exempt"] is False and p["allowance_used"]["extract"] == 2
    assert p["allowance_used"]["holdings"] == 0
    assert s["allowance_exempt"] is True and s["role"] == "super_admin"

    spaces_out = {w["id"]: w for w in body["workspaces"]}
    w = spaces_out[str(spaces["p"])]
    assert w["members"] == 1
    assert (w["cap_live_cards"], w["cap_companies"], w["cap_terms_per_card"]) == (None, None, None)
    assert (w["live_cards"], w["companies"], w["max_terms_on_a_card"]) == (0, 0, 0)

    # no hash, no token, no webhook URL anywhere in the body
    stored = _user_row(db, ids["p"])
    for secret in (stored["password_hash"], token, auth.token_hash(token), WEBHOOK, "argon2"):
        assert secret not in r.text
    for u in body["users"]:
        assert not {"password_hash", "password", "token", "slack_webhook_url"} & set(u)


def test_the_read_writes_nothing(world, db):
    world["s"].get("/admin/users")  # the gate's own first touch, if any, is behind us
    before = _dump(db)
    assert world["s"].get("/admin/users").status_code == 200
    assert _dump(db) == before


# --- who may call ------------------------------------------------------------------------------------------------


def _routes(world) -> list[tuple[str, str, dict | None]]:
    ids, spaces = world["ids"], world["spaces"]
    return [
        ("GET", "/admin/users", None),
        ("POST", "/admin/users", {"email": "new@users-tab.test", "display_name": "New"}),
        ("POST", f"/admin/users/{ids['p']}/disable", None),
        ("POST", f"/admin/users/{ids['p']}/enable", None),
        ("POST", f"/admin/users/{ids['p']}/role", {"role": "super_admin"}),
        ("POST", f"/admin/workspaces/{spaces['p']}/caps", {"live_cards": 3}),
    ]


def test_a_stewards_full_bearer_token_gets_403_on_every_route(world, db):
    _tid, token = auth.create_api_token(db, world["ids"]["s"], "script", scopes=None)
    db.commit()
    headers = {"authorization": f"Bearer {token}"}
    # the token is live and IS a steward's everywhere else
    assert _bare().get("/admin/onboarding", headers=headers).status_code == 200
    before = _dump(db)
    for method, path, body in _routes(world):
        r = _bare().request(method, path, json=body, headers=headers)
        assert r.status_code == 403, f"{method} {path} -> {r.status_code}"
        assert r.json()["detail"] == auth.STEWARD_SESSION_ONLY
    after = _dump(db)
    # nothing changed but the token's own last-used stamp (the gate's)
    assert {t: v for t, v in after.items() if t != "api_token"} == {
        t: v for t, v in before.items() if t != "api_token"
    }
    assert _count(db, "account_audit") == 0


def test_a_stewards_read_only_token_gets_403_on_the_read(world, db):
    _tid, token = auth.create_api_token(db, world["ids"]["s"], "agent", scopes=["read", "steward"])
    db.commit()
    r = _bare().get("/admin/users", headers={"authorization": f"Bearer {token}"})
    assert r.status_code == 403 and "@" not in r.text


def test_a_plain_user_gets_403_on_every_route(world, db):
    before = _counts(db)
    for method, path, body in _routes(world):
        r = world["p"].request(method, path, json=body)
        assert r.status_code == 403, f"{method} {path} -> {r.status_code}"
    assert _counts(db) == before


def test_no_credential_is_401(world):
    for method, path, body in _routes(world):
        assert _bare().request(method, path, json=body).status_code == 401, path


# --- create ------------------------------------------------------------------------------------------------------


def test_create_shows_the_password_once_and_stores_only_a_hash(world, db):
    before = _counts(db)
    r = world["s"].post(
        "/admin/users", json={"email": "  Ana@Users-Tab.test ", "display_name": " Ana "}
    )
    assert r.status_code == 201, r.text
    assert r.headers["cache-control"] == "no-store"
    body = r.json()
    user, password = body["user"], body["password"]
    assert (user["email"], user["display_name"], user["role"]) == (
        "Ana@Users-Tab.test",
        "Ana",
        "user",
    )
    assert user["workspace_name"] == "Ana's workspace"
    assert len(password) >= auth.MIN_PASSWORD_LEN

    stored = _user_row(db, user["id"])
    assert stored["password_hash"] != password and password not in stored["password_hash"]
    assert auth.verify_password(stored["password_hash"], password)
    # the password signs in, and no later read carries it
    assert (
        _bare()
        .post("/auth/login", json={"email": "ana@users-tab.test", "password": password})
        .status_code
        == 200
    )
    assert password not in world["s"].get("/admin/users").text

    after = _counts(db)
    assert after["app_user"] == before["app_user"] + 1
    assert after["tenant"] == before["tenant"] + 1  # a workspace of their own
    assert after["account_audit"] == before["account_audit"] + 1
    (row,) = _audit(db)
    assert (row["actor_user_id"], str(row["target_user_id"]), row["action"]) == (
        world["ids"]["s"],
        user["id"],
        "create",
    )
    assert str(row["target_workspace_id"]) == user["workspace_id"]
    assert row["before"] is None and row["after"] == {"role": "user", "disabled_at": None}
    assert password not in str(row) and "argon2" not in str(row)


def test_create_never_attaches_to_an_existing_workspace(world, db):
    """The route has no ``workspace_id``: one sent anyway is ignored, as every unknown request field is, and the
    new account gets a workspace of its own. Only the CLI attaches an account to an existing workspace.
    """
    assert "workspace_id" not in admin_users.AdminUserCreateIn.model_fields
    before = _counts(db)
    members_before = _members(db, world["spaces"]["p"])
    r = world["s"].post(
        "/admin/users",
        json={
            "email": "cy@users-tab.test",
            "display_name": "Cy",
            "role": "super_admin",
            "workspace_id": str(world["spaces"]["p"]),
        },
    )
    assert r.status_code == 201, r.text
    user = r.json()["user"]
    assert user["role"] == "super_admin"
    spaces = {str(w) for w in world["spaces"].values()}
    assert user["workspace_id"] not in spaces  # not the workspace asked for, nor any other user's
    assert user["workspace_name"] == "Cy's workspace"
    after = _counts(db)
    assert after["tenant"] == before["tenant"] + 1  # a new workspace of their own
    assert _members(db, world["spaces"]["p"]) == members_before
    assert after["account_audit"] == before["account_audit"] + 1


def test_a_duplicate_email_is_409_and_writes_nothing(world, db):
    before = _dump(db)
    r = world["s"].post("/admin/users", json={"email": "P@USERS-TAB.TEST", "display_name": "Dup"})
    assert r.status_code == 409, r.text
    assert "already exists" in r.json()["detail"]
    assert "password" not in r.json()
    assert _dump(db) == before


def test_create_refuses_an_unknown_role(world, db):
    before = _counts(db)
    r = world["s"].post(
        "/admin/users", json={"email": "x@users-tab.test", "display_name": "X", "role": "owner"}
    )
    assert r.status_code == 422
    assert _counts(db) == before


# --- disable and enable ------------------------------------------------------------------------------------------


def test_disable_then_enable_and_one_audit_row_each(world, db):
    s, pid = world["s"], world["ids"]["p"]
    sessions = _count(db, "user_session")
    assert world["p"].get("/auth/me").status_code == 200

    r = s.post(f"/admin/users/{pid}/disable")
    assert r.status_code == 200, r.text
    stamped = r.json()["disabled_at"]
    assert stamped is not None and _user_row(db, pid)["disabled_at"] is not None
    assert world["p"].get("/auth/me").status_code == 401  # the live session stops at once
    assert _count(db, "user_session") == sessions  # no sign-in row deleted
    assert _count(db, "account_audit") == 1

    # a second disable changes nothing and appends nothing
    again = s.post(f"/admin/users/{pid}/disable")
    assert again.status_code == 200 and again.json()["disabled_at"] == stamped
    assert _count(db, "account_audit") == 1

    r = s.post(f"/admin/users/{pid}/enable")
    assert r.status_code == 200 and r.json()["disabled_at"] is None
    assert _user_row(db, pid)["disabled_at"] is None
    assert world["p"].get("/auth/me").status_code == 200  # the same session works again
    rows = _audit(db)
    assert [x["action"] for x in rows] == ["disable", "enable"]
    assert rows[0]["before"] == {"role": "user", "disabled_at": None}
    assert rows[0]["after"]["disabled_at"] is not None
    assert rows[1]["after"] == {"role": "user", "disabled_at": None}
    assert {x["actor_user_id"] for x in rows} == {world["ids"]["s"]}
    assert {x["target_user_id"] for x in rows} == {pid}


def test_disabling_the_last_steward_is_409_and_writes_nothing(world, db):
    s, ids = world["s"], world["ids"]
    assert s.post(f"/admin/users/{ids['s2']}/disable").status_code == 200
    before = _dump(db)
    r = s.post(f"/admin/users/{ids['s']}/disable")
    assert r.status_code == 409, r.text
    assert r.json()["detail"] == auth.LAST_SUPER_ADMIN
    assert _dump(db) == before
    assert _count(db, "account_audit") == 1  # the first disable's row only


def test_an_unknown_user_is_404_on_each_action(world, db):
    before = _counts(db)
    ghost = uuid4()
    assert world["s"].post(f"/admin/users/{ghost}/disable").status_code == 404
    assert world["s"].post(f"/admin/users/{ghost}/enable").status_code == 404
    assert world["s"].post(f"/admin/users/{ghost}/role", json={"role": "user"}).status_code == 404
    assert _counts(db) == before


# --- role --------------------------------------------------------------------------------------------------------


def test_promote_then_demote_and_one_audit_row_each(world, db):
    s, pid = world["s"], world["ids"]["p"]
    assert world["p"].get("/admin/onboarding").status_code == 403

    r = s.post(f"/admin/users/{pid}/role", json={"role": "super_admin"})
    assert r.status_code == 200 and r.json()["role"] == "super_admin"
    assert r.json()["allowance_exempt"] is True
    assert world["p"].get("/admin/onboarding").status_code == 200  # effective on the next request

    same = s.post(f"/admin/users/{pid}/role", json={"role": "super_admin"})
    assert same.status_code == 200 and _count(db, "account_audit") == 1  # no change, no row

    r = s.post(f"/admin/users/{pid}/role", json={"role": "user"})
    assert r.status_code == 200 and r.json()["role"] == "user"
    assert world["p"].get("/admin/onboarding").status_code == 403
    rows = _audit(db)
    assert [(x["action"], x["before"]["role"], x["after"]["role"]) for x in rows] == [
        ("set_role", "user", "super_admin"),
        ("set_role", "super_admin", "user"),
    ]


def test_demoting_the_last_steward_is_409_and_writes_nothing(world, db):
    s, ids = world["s"], world["ids"]
    assert s.post(f"/admin/users/{ids['s2']}/role", json={"role": "user"}).status_code == 200
    before = _dump(db)
    r = s.post(f"/admin/users/{ids['s']}/role", json={"role": "user"})
    assert r.status_code == 409, r.text
    assert r.json()["detail"] == auth.LAST_SUPER_ADMIN
    assert _dump(db) == before
    assert _user_row(db, ids["s"])["role"] == "super_admin"


# --- caps --------------------------------------------------------------------------------------------------------


def test_set_caps_then_clear_and_one_audit_row_each(world, db):
    s, wid = world["s"], world["spaces"]["p"]
    r = s.post(f"/admin/workspaces/{wid}/caps", json={"live_cards": 3, "terms_per_card": 0})
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["cap_live_cards"], body["cap_companies"], body["cap_terms_per_card"]) == (
        3,
        None,
        0,
    )
    with db.cursor() as cur:
        cur.execute(
            "SELECT cap_live_cards, cap_companies, cap_terms_per_card FROM tenant WHERE id = %s",
            (wid,),
        )
        assert tuple(cur.fetchone().values()) == (3, None, 0)
    db.commit()

    # one cap alone leaves the others
    r = s.post(f"/admin/workspaces/{wid}/caps", json={"companies": 40})
    assert (r.json()["cap_live_cards"], r.json()["cap_companies"]) == (3, 40)
    # the same value again: no change, no row
    assert s.post(f"/admin/workspaces/{wid}/caps", json={"companies": 40}).status_code == 200
    assert _count(db, "account_audit") == 2

    r = s.post(f"/admin/workspaces/{wid}/caps", json={"clear": True})
    assert r.status_code == 200
    assert (
        r.json()["cap_live_cards"],
        r.json()["cap_companies"],
        r.json()["cap_terms_per_card"],
    ) == (None, None, None)
    rows = _audit(db)
    assert [x["action"] for x in rows] == ["set_caps"] * 3
    assert all(x["target_user_id"] is None and x["target_workspace_id"] == wid for x in rows)
    none = {"live_cards": None, "companies": None, "terms_per_card": None}
    assert rows[0]["before"] == {"caps": none}
    assert rows[0]["after"] == {"caps": {**none, "live_cards": 3, "terms_per_card": 0}}
    assert rows[2]["after"] == {"caps": none}


def test_bad_caps_are_422_and_write_nothing(world, db):
    s, wid = world["s"], world["spaces"]["p"]
    before = _dump(db)
    clear_with_value = s.post(
        f"/admin/workspaces/{wid}/caps", json={"clear": True, "live_cards": 2}
    )
    assert clear_with_value.status_code == 422
    assert clear_with_value.json()["detail"] == "clear removes every cap; give it alone"
    assert s.post(f"/admin/workspaces/{wid}/caps", json={"live_cards": -1}).status_code == 422
    not_a_workspace = s.post(f"/admin/workspaces/{uuid4()}/caps", json={"live_cards": 2})
    assert not_a_workspace.status_code == 422
    assert "is not a workspace" in not_a_workspace.json()["detail"]
    assert _dump(db) == before


# --- the audit table ---------------------------------------------------------------------------------------------


def test_the_audit_table_refuses_update_and_unknown_actions(world, db):
    assert world["s"].post(f"/admin/users/{world['ids']['p']}/disable").status_code == 200
    with pytest.raises(psycopg.errors.RaiseException, match="append-only"):
        with db.cursor() as cur:
            cur.execute("UPDATE account_audit SET action = 'enable'")
    db.rollback()
    with pytest.raises(psycopg.errors.CheckViolation):
        with db.cursor() as cur:
            cur.execute(
                "INSERT INTO account_audit (actor_user_id, action) VALUES (%s, 'delete')",
                (world["ids"]["s"],),
            )
    db.rollback()
    assert [x["action"] for x in _audit(db)] == ["disable"]


# --- the read's administrative additions: tokens and apps, usage by day, onboarding, totals ----------------------


def _company(db, ticker: str):
    sid = uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, name, cik, valid_from) "
            "VALUES (%s, %s, %s, %s, '0000000007', '2026-01-01')",
            (sid, DATA_TENANT_ID, ticker, f"{ticker} Corp"),
        )
    return sid


def _card(db, workspace, sids, *, archived: bool = False) -> tuple[str, str]:
    """A card in ``workspace`` holding ``sids``, with a recognizable secret name; returns (id, name)."""
    tid = uuid4()
    name = f"secret card {tid.hex[:8]}"
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO thesis (id, tenant_id, name, narrative, archived_at) "
            "VALUES (%s, %s, %s, 'a secret narrative', CASE WHEN %s THEN now() END)",
            (tid, workspace, name, archived),
        )
        for i, sid in enumerate(sids):
            cur.execute(
                "INSERT INTO basket_member (tenant_id, thesis_id, ordinal, ticker, role, security_id) "
                "VALUES (%s, %s, %s, 'T', 'secret role', %s)",
                (workspace, tid, i, sid),
            )
    return str(tid), name


_TEST_CLIENTS = ("known-app", "self-registered")


@pytest.fixture
def two_clients_gone(db):
    """``oauth_client`` hangs off no user, so it outlives ``TRUNCATE app_user CASCADE``: remove this file's two
    clients before the test (a re-run registers them again) and after it (no other test counts them). The grants
    under them go with the users first."""

    def clear() -> None:
        db.rollback()
        with db.cursor() as cur:
            cur.execute("TRUNCATE app_user CASCADE")
            cur.execute(
                "DELETE FROM oauth_client WHERE client_id = ANY(%s)", (list(_TEST_CLIENTS),)
            )
        db.commit()

    clear()
    yield
    clear()


def test_the_read_lists_live_tokens_and_connected_apps_and_no_secret(two_clients_gone, world, db):
    ids = world["ids"]
    _t1, read_token = auth.create_api_token(db, ids["p"], "laptop", scopes=["read"])
    _t2, full_token = auth.create_api_token(db, ids["p"], "cron script", scopes=None)
    gone_id, gone_token = auth.create_api_token(db, ids["p"], "old phone", scopes=["read"])
    auth.revoke_api_token(db, gone_id)
    client_secret = "users-tab-client-secret"
    assert oauth_store.insert_static_client(
        db,
        client_id="known-app",
        client_name="Known App",
        redirect_uris=["https://app.example/cb"],
        client_secret=client_secret,
    )
    oauth_store.insert_dcr_client(
        db,
        client_id="self-registered",
        client_name=None,
        redirect_uris=["https://other.example/cb"],
        scope="read",
        token_endpoint_auth_method="none",
        client_secret=None,
        grant_types=["authorization_code"],
        metadata={},
    )
    grant = oauth_store.upsert_grant(db, user_id=ids["p"], client_id="known-app", scopes=["read"])
    issued = oauth_store.issue_tokens(
        db, grant_id=grant, scopes=["read"], resource="https://x.example/mcp"
    )
    dropped = oauth_store.upsert_grant(
        db, user_id=ids["p"], client_id="self-registered", scopes=["read"]
    )
    oauth_store.revoke_grant(db, dropped)
    oauth_store.upsert_grant(
        db, user_id=ids["s2"], client_id="self-registered", scopes=["read", "steward"]
    )
    db.commit()

    r = world["s"].get("/admin/users")
    assert r.status_code == 200, r.text
    by_id = {u["id"]: u for u in r.json()["users"]}
    p, s, s2 = by_id[str(ids["p"])], by_id[str(ids["s"])], by_id[str(ids["s2"])]

    # live tokens only (the revoked one is not listed), each with its scopes as stored
    assert sorted((t["name"], t["scopes"]) for t in p["tokens"]) == [
        ("cron script", None),
        ("laptop", ["read"]),
    ]
    assert all(set(t) == {"name", "scopes", "created_at", "last_used_at"} for t in p["tokens"])
    assert p["live_tokens"] == len(p["tokens"]) == 2
    assert s["tokens"] == [] and s["apps"] == []
    # live grants only, by the client's name (its id when it gave none)
    assert [(a["client_name"], a["client_known"], a["scopes"]) for a in p["apps"]] == [
        ("Known App", True, ["read"])
    ]
    assert p["apps"][0]["granted_at"] is not None
    assert [(a["client_name"], a["client_known"], a["scopes"]) for a in s2["apps"]] == [
        ("self-registered", False, ["read", "steward"])
    ]

    secrets = [read_token, full_token, gone_token, issued.access_token, issued.refresh_token]
    secrets += [client_secret, oauth_store.hash_secret(client_secret)]
    secrets += [auth.token_hash(t) for t in (read_token, full_token)]
    secrets += [oauth_store.hash_secret(t) for t in (issued.access_token, issued.refresh_token)]
    for secret in secrets:
        assert secret not in r.text


def test_the_read_carries_usage_for_every_day_still_on_file(world, db):
    ids = world["ids"]
    today = market_time.market_today()
    assert allowance.take(db, ids["p"], "extract", 2)
    with db.cursor() as cur:
        cur.executemany(
            "INSERT INTO user_action_count (user_id, action, market_day, count) VALUES (%s, %s, %s, %s)",
            [
                (ids["p"], "extract", today - timedelta(days=1), 4),
                (ids["p"], "term_run", today - timedelta(days=1), 1),
                (ids["p"], "chain_draft", today - timedelta(days=3), 5),
                (ids["p"], "holdings", today - timedelta(days=3), 0),  # a zero is not a use
            ],
        )
    db.commit()

    body = world["s"].get("/admin/users").json()
    by_id = {u["id"]: u for u in body["users"]}
    p = by_id[str(ids["p"])]
    assert p["allowance_used"]["extract"] == 2  # today, as before
    assert p["allowance_history"] == [
        {
            "market_day": (today - timedelta(days=1)).isoformat(),
            "used": {"extract": 4, "term_run": 1},
        },
        {"market_day": (today - timedelta(days=3)).isoformat(), "used": {"chain_draft": 5}},
    ]
    assert by_id[str(ids["s2"])]["allowance_history"] == []


def test_a_workspace_shows_how_many_of_its_companies_wait_in_onboarding(world, db):
    spaces = world["spaces"]
    c = {t: _company(db, t) for t in ("QUE", "RUN", "DONE", "FAIL", "ARCH", "OTH")}
    cards = [
        _card(db, spaces["p"], [c["QUE"], c["RUN"], c["DONE"], c["FAIL"]]),
        _card(db, spaces["p"], [c["QUE"]]),  # the same company on a second card counts once
        _card(db, spaces["p"], [c["ARCH"]], archived=True),
        _card(db, spaces["s2"], [c["OTH"], c["QUE"]]),
    ]
    onboarding.enqueue(db, c.values(), tenant_id=DATA_TENANT_ID, source="cli")
    with db.cursor() as cur:
        for ticker, status in (("RUN", "in_progress"), ("DONE", "done"), ("FAIL", "failed")):
            cur.execute(
                "UPDATE security_onboarding SET status = %s WHERE security_id = %s",
                (status, c[ticker]),
            )
    db.commit()

    r = world["s"].get("/admin/users")
    assert r.status_code == 200, r.text
    waiting = {w["id"]: w["onboarding_waiting"] for w in r.json()["workspaces"]}
    assert waiting[str(spaces["p"])] == 2  # QUE and RUN: not the done, failed or archived-only ones
    assert waiting[str(spaces["s2"])] == 2  # OTH and QUE
    assert waiting[str(spaces["s"])] == 0
    # a count only: no card of any workspace is named
    for tid, name in cards:
        assert tid not in r.text and name not in r.text
    assert "secret" not in r.text


def test_the_totals_line_counts_the_tables(world, db, backups_dir):
    ids, spaces = world["ids"], world["spaces"]

    def totals() -> dict:
        r = world["s"].get("/admin/users")
        assert r.status_code == 200, r.text
        return r.json()["totals"]

    def scalar(sql: str) -> int:
        with db.cursor() as cur:
            cur.execute(sql)
            n = cur.fetchone()["n"]
        db.commit()
        return n

    before = totals()
    assert (before["users"], before["users_enabled"]) == (3, 3)
    assert before["workspaces"] == scalar(
        "SELECT count(*) AS n FROM tenant WHERE kind = 'workspace'"
    )
    assert before["live_cards"] == 0 and before["companies"] == 0
    assert before["calls"] == scalar("SELECT count(*) AS n FROM calls")
    assert before["newest_backup_at"] is None  # the redirected backup directory is empty

    sid = _company(db, "ONE")
    _card(db, spaces["p"], [sid])
    _card(db, spaces["s2"], [sid])
    _card(db, spaces["p"], [sid], archived=True)
    _card(db, DATA_TENANT_ID, [])  # a card no user can open is not a workspace's live card
    auth.set_disabled(db, ids["s2"], True)
    db.commit()
    backups_dir.mkdir(parents=True, exist_ok=True)
    complete = "alphadeck-20261130T031500.sql"
    assert backup._parse_backup_name(complete) is not None
    (backups_dir / complete).write_text(
        "-- dump\n" + backup.DUMP_COMPLETE_MARKER + "\n", encoding="utf-8"
    )
    (backups_dir / "alphadeck-20261201T031500.sql").write_text("-- cut short\n", encoding="utf-8")

    after = totals()
    assert (after["users"], after["users_enabled"]) == (3, 2)
    assert (after["live_cards"], after["companies"]) == (2, 1)
    # the newest COMPLETE snapshot: the later file has no trailer, so it is not the answer
    assert after["newest_backup_at"].startswith("2026-11-30T03:15:00")


def test_the_read_with_every_addition_writes_nothing(world, db):
    ids, spaces = world["ids"], world["spaces"]
    sid = _company(db, "QUE")
    _card(db, spaces["p"], [sid])
    onboarding.enqueue(db, [sid], tenant_id=DATA_TENANT_ID, source="cli")
    auth.create_api_token(db, ids["p"], "laptop", scopes=["read"])
    assert allowance.take(db, ids["p"], "extract", 1)
    db.commit()
    tables = (*TABLES, "oauth_grant", "oauth_client", "security_onboarding", "thesis", "calls")

    def dump() -> dict[str, list]:
        out = {}
        with db.cursor() as cur:
            for t in tables:
                cur.execute(f"SELECT t::text AS row FROM {t} t ORDER BY 1")  # a fixed list
                out[t] = [r["row"] for r in cur.fetchall()]
        db.commit()
        return out

    world["s"].get("/admin/users")  # the gate's own first touch, if any, is behind us
    before = dump()
    assert world["s"].get("/admin/users").status_code == 200
    assert dump() == before
