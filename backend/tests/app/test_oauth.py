"""Our own OAuth sign-in for the hosted endpoint (``app/oauth``, ``app/routers/oauth_consent.py``,
docs/CONNECTORS.md) against the REAL API and the REAL login door.

The authorization server's routes (the MCP SDK's own, over ``AlphaDeckAuthProvider`` on the test's connection) and
the hosted ``/mcp`` routes sit on throwaway Starlette apps whose upstream is the real ``app.main.app``, as Phase 1's
``tests/agent_tools/test_hosted.py`` does; the consent and account routes go through ``TestClient(app)`` with real
cookies from ``POST /auth/login`` (no signed-in override). Two plain users A and B on their own workspaces with one
card each, and a steward S.

DB-backed (the shared ``db`` fixture; SKIPS when Postgres is unreachable, which is not a pass).
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import re
import secrets
import uuid
from contextlib import contextmanager
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

pytest.importorskip("mcp")

from fastapi.testclient import TestClient  # noqa: E402
from starlette.applications import Starlette  # noqa: E402

from agent_tools.hosted import build_hosted  # noqa: E402
from app import auth  # noqa: E402
from app.deps import get_conn  # noqa: E402
from app.main import app  # noqa: E402
from app.oauth import store  # noqa: E402
from app.oauth.provider import AlphaDeckAuthProvider  # noqa: E402
from app.oauth.server import build_oauth_routes  # noqa: E402
from domain.scopes import DATA_TENANT_ID  # noqa: E402
from domain.settings import get_settings  # noqa: E402
from ingest.prices.eod_loader import ingest_prices  # noqa: E402
from tests.agent_tools.test_hosted import _session_call  # noqa: E402
from tests.agent_tools.test_server import TOOLS  # noqa: E402
from tests.app.test_auth_gate import OPEN, _fill, _operations  # noqa: E402
from tests.auth_fixtures import sign_out  # noqa: E402
from tests.workspaces import new_workspace  # noqa: E402
from workbench import ingest_jobs  # noqa: E402

ORIGIN = "http://127.0.0.1:8000"
MCP_URL = f"{ORIGIN}/mcp"
ISSUER = "http://127.0.0.1:8000/"
PASSWORD = "correct horse battery"
CLAUDE_CODE = "https://claude.ai/oauth/claude-code-client-metadata"
CLAUDE = "alphadeck-claude"
CLAUDE_CALLBACK = "https://claude.ai/api/mcp/auth_callback"
INIT = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "oauth-test", "version": "0"},
    },
}
MCP_HEADERS = {"content-type": "application/json", "accept": "application/json, text/event-stream"}
_APP_OAUTH = Path(__file__).resolve().parents[2] / "app" / "oauth"


def _bars(asof: date, n: int) -> list[dict]:
    days: list[date] = []
    d = asof
    while len(days) < n:
        if d.weekday() < 5:
            days.append(d)
        d -= timedelta(days=1)
    days.reverse()
    return [
        {
            "d": day,
            "open": 10.0,
            "high": 10.5,
            "low": 9.5,
            "close": 10 + 0.01 * i,
            "volume": 500_000,
        }
        for i, day in enumerate(days)
    ]


def _pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    )
    return verifier, challenge


class World:
    """The fixture's handles plus the flow helpers every test uses."""

    def __init__(self, db, users, pats, cards, server):
        self.db = db
        self.users = users
        self.pats = pats
        self.cards = cards
        self.server = server
        self.asx = TestClient(
            Starlette(routes=server.routes), base_url=ORIGIN, raise_server_exceptions=False
        )
        self.sessions: dict[str, TestClient] = {}

    def rebuild(self) -> None:
        """Build the authorization server again from the CURRENT settings (registration on or off), as a restart
        with a changed `.env` would."""
        get_settings.cache_clear()

        @contextmanager
        def same_conn():
            yield self.db

        self.server = build_oauth_routes(
            ORIGIN, AlphaDeckAuthProvider(same_conn, public_origin=ORIGIN)
        )
        app.state.oauth = self.server
        self.asx = TestClient(
            Starlette(routes=self.server.routes), base_url=ORIGIN, raise_server_exceptions=False
        )

    # --- the API, as a browser or a bearer -------------------------------------------------------------------

    def session(self, who: str) -> TestClient:
        if who not in self.sessions:
            c = TestClient(app, base_url="https://testserver", raise_server_exceptions=False)
            r = c.post("/auth/login", json={"email": f"{who}@oauth.test", "password": PASSWORD})
            assert r.status_code == 200, r.text
            self.sessions[who] = c
        return self.sessions[who]

    def api(self, method: str, path: str, token: str, **kw):
        c = TestClient(app, base_url="https://testserver", raise_server_exceptions=False)
        return c.request(method, path, headers={"authorization": f"Bearer {token}"}, **kw)

    # --- the authorization server -----------------------------------------------------------------------------

    def register(self, **body):
        doc = {
            "redirect_uris": [CLAUDE_CALLBACK],
            "client_name": "Research Desk",
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            **body,
        }
        return self.asx.post("/register", json=doc)

    def authorize(
        self,
        client_id: str,
        redirect_uri: str | None,
        challenge: str,
        *,
        scope: str | None = None,
        resource: str | None = MCP_URL,
        state: str = "st-1",
    ):
        params = {
            "response_type": "code",
            "client_id": client_id,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "state": state,
        }
        if redirect_uri is not None:
            params["redirect_uri"] = redirect_uri
        if scope is not None:
            params["scope"] = scope
        if resource is not None:
            params["resource"] = resource
        return self.asx.get("/authorize", params=params, follow_redirects=False)

    def consent_id(self, client_id, redirect_uri, challenge, **kw) -> str:
        r = self.authorize(client_id, redirect_uri, challenge, **kw)
        assert r.status_code == 302, r.text
        loc = r.headers["location"]
        m = re.fullmatch(re.escape(ORIGIN) + r"/oauth/consent/([0-9a-f-]{36})", loc)
        assert m, loc
        return m.group(1)

    def decide(self, who: str, consent_id: str, decision: str = "allow"):
        return self.session(who).post(f"/oauth/consent/{consent_id}", json={"decision": decision})

    def token(self, **form):
        return self.asx.post("/token", data=form)

    def connect(
        self,
        who: str,
        *,
        client_id: str = CLAUDE_CODE,
        redirect_uri: str = "http://localhost:54321/callback",
        scope: str | None = None,
        secret: str | None = None,
    ) -> dict:
        """The whole flow for one user: authorize -> allow -> token. Returns the token reply."""
        verifier, challenge = _pkce()
        cid = self.consent_id(client_id, redirect_uri, challenge, scope=scope)
        d = self.decide(who, cid)
        assert d.status_code == 200, d.text
        q = parse_qs(urlsplit(d.json()["redirect_to"]).query)
        form = {
            "grant_type": "authorization_code",
            "code": q["code"][0],
            "code_verifier": verifier,
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "resource": MCP_URL,
        }
        if secret:
            form["client_secret"] = secret
        r = self.token(**form)
        assert r.status_code == 200, r.text
        return r.json()

    # --- /mcp ------------------------------------------------------------------------------------------------

    def mcp(self, token: str, body):
        async def go():
            hosted = build_hosted(app, public_origin=ORIGIN)
            asgi = Starlette(routes=hosted.routes)
            async with hosted.lifespan():
                return await _session_call(asgi, token, body)

        return asyncio.run(go())

    def mcp_status(self, token: str) -> int:
        hosted = build_hosted(app, public_origin=ORIGIN)
        c = TestClient(
            Starlette(routes=hosted.routes, lifespan=lambda _: hosted.lifespan()), base_url=ORIGIN
        )
        with c:
            return c.post(
                "/mcp", json=INIT, headers={**MCP_HEADERS, "authorization": f"Bearer {token}"}
            ).status_code


@pytest.fixture
def ow(db, pinned_today, monkeypatch):
    """Users A, B (plain) and S (steward) on three workspaces; a card each for A and B on one synthetic security;
    the authorization server over the test's connection; ALPHADECK_PUBLIC_ORIGIN set for the consent routes.
    """
    sign_out(app)
    app.dependency_overrides[get_conn] = lambda: db
    ingest_jobs.reset_state()
    monkeypatch.setattr(ingest_jobs, "_DEFAULT_EXECUTOR", lambda job: None)
    monkeypatch.delenv("ALPHADECK_SYSTEM_TOKEN", raising=False)
    monkeypatch.setenv("ALPHADECK_PUBLIC_ORIGIN", ORIGIN)
    # the suite's self-registration tests run with it ON; section 10b turns it off
    monkeypatch.setenv("ALPHADECK_OAUTH_DYNAMIC_REGISTRATION", "true")
    get_settings.cache_clear()
    with db.cursor() as cur:
        cur.execute("TRUNCATE app_user CASCADE")  # cascades to every oauth table but oauth_client
        cur.execute("DELETE FROM oauth_client WHERE registration = 'dcr'")
        cur.execute("DELETE FROM oauth_client WHERE client_id LIKE 'steward-added-%'")
        cur.execute("UPDATE oauth_client SET disabled_at = NULL")
    auth.reset_throttle()

    w_a, w_b, w_s = (new_workspace(db, f"oauth {x}") for x in ("A", "B", "S"))
    users = {}
    for key, ws, role in (("a", w_a, "user"), ("b", w_b, "user"), ("s", w_s, "super_admin")):
        users[key] = auth.create_user(
            db,
            email=f"{key}@oauth.test",
            display_name=key.upper(),
            password=PASSWORD,
            role=role,
            workspace_id=ws,
        )
    sid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, cik, valid_from) VALUES (%s, %s, %s, %s, %s)",
            (sid, DATA_TENANT_ID, "TK01", "0009990001", "2026-01-01"),
        )
    ingest_prices(db, sid, _bars(pinned_today, 260))
    pats = {k: auth.create_api_token(db, uid, "oauth test")[1] for k, uid in users.items()}
    db.commit()

    cards = {}
    rest = TestClient(app, base_url="https://testserver", raise_server_exceptions=False)
    for key, label in (("a", "Thesis 01"), ("b", "Thesis 02")):
        name = f"{label} {uuid.uuid4().hex[:8]}"
        r = rest.post(
            "/workbench/theses",
            headers={"authorization": f"Bearer {pats[key]}"},
            json={
                "id": None,
                "name": name,
                "narrative": f"{name}: a synthetic narrative for the OAuth suite",
                "basket": [{"ticker": "TK01", "role": "the name", "security_id": str(sid)}],
                "segments": [],
            },
        )
        assert r.status_code == 200, r.text
        cards[key] = {"id": r.json()["id"], "name": name}
    db.commit()

    @contextmanager
    def same_conn():
        yield db

    server = build_oauth_routes(ORIGIN, AlphaDeckAuthProvider(same_conn, public_origin=ORIGIN))
    app.state.oauth = server
    yield World(db, users, pats, cards, server)
    del app.state.oauth
    app.dependency_overrides.clear()
    ingest_jobs.reset_state()
    auth.reset_throttle()
    get_settings.cache_clear()


def _count(db, table: str) -> int:
    with db.cursor() as cur:
        cur.execute(f"SELECT count(*) AS n FROM {table}")  # noqa: S608 - a fixed table name
        return cur.fetchone()["n"]


# --- 1. the happy path, as claude.ai does it -------------------------------------------------------------------


def test_the_claude_ai_flow_end_to_end(ow):
    reg = ow.register()  # no auth method: the SDK issues a secret (client_secret_post)
    assert reg.status_code == 201, reg.text
    client = reg.json()
    assert client["token_endpoint_auth_method"] == "client_secret_post" and client["client_secret"]
    with ow.db.cursor() as cur:
        cur.execute(
            "SELECT client_secret_hash, registration, metadata FROM oauth_client WHERE client_id = %s",
            (client["client_id"],),
        )
        row = cur.fetchone()
    assert row["registration"] == "dcr"
    assert row["client_secret_hash"] == store.hash_secret(client["client_secret"])
    assert "client_secret" not in row["metadata"]  # the secret is never stored in the clear

    verifier, challenge = _pkce()
    cid = ow.consent_id(client["client_id"], CLAUDE_CALLBACK, challenge, state="xyz-state")
    page = ow.session("a").get(f"/oauth/consent/{cid}")
    assert page.status_code == 200, page.text
    body = page.json()
    assert body["client_name"] == "Research Desk" and body["client_known"] is False
    assert body["scopes"] == [
        {"name": "read", "label": store.SCOPE_LABELS["read"], "grantable": True}
    ]
    assert body["redirect_host"] == "claude.ai"

    d = ow.decide("a", cid)
    assert d.status_code == 200, d.text
    target = urlsplit(d.json()["redirect_to"])
    assert f"{target.scheme}://{target.netloc}{target.path}" == CLAUDE_CALLBACK
    q = parse_qs(target.query)
    assert q["state"] == ["xyz-state"] and q["iss"] == [ISSUER]
    form = {
        "grant_type": "authorization_code",
        "code": q["code"][0],
        "code_verifier": verifier,
        "client_id": client["client_id"],
        "client_secret": client["client_secret"],
        "redirect_uri": CLAUDE_CALLBACK,
        "resource": MCP_URL,
    }
    wrong_secret = ow.token(**{**form, "client_secret": "not-the-secret"})
    assert wrong_secret.status_code == 401 and wrong_secret.json()["error"] == "invalid_client"
    tok = ow.token(**form)
    assert tok.status_code == 200, tok.text
    t = tok.json()
    assert t["token_type"] == "Bearer" and t["expires_in"] == 3600 and t["scope"] == "read"
    assert t["access_token"] and t["refresh_token"]
    with ow.db.cursor() as cur:  # only hashes in the tables
        cur.execute("SELECT token_hash FROM oauth_access_token")
        assert [r["token_hash"] for r in cur.fetchall()] == [store.hash_secret(t["access_token"])]

    async def body_fn(session, init):
        tools = await session.list_tools()
        listed = await session.call_tool("list_theses", {})
        return tools, listed

    tools, listed = ow.mcp(t["access_token"], body_fn)
    assert {x.name for x in tools.tools} == TOOLS and len(tools.tools) == 19
    assert [c["id"] for c in listed.structured_content["cards"]] == [ow.cards["a"]["id"]]
    me = ow.api("GET", "/auth/me", t["access_token"])
    assert me.status_code == 200
    assert me.json()["email"] == "a@oauth.test" and me.json()["role"] == "user"
    assert me.json()["token"] == {
        "principal": "oauth",
        "client_id": client["client_id"],
        "resource": MCP_URL,
        "scopes": ["read"],
    }
    # a browser session's /auth/me carries no token object
    assert "token" not in ow.session("a").get("/auth/me").json()


# --- 2. Claude Code's shape --------------------------------------------------------------------------------------


def test_claude_codes_static_client_any_loopback_port_no_secret(ow):
    t = ow.connect("a", redirect_uri="http://localhost:54321/callback")
    assert t["scope"] == "read"
    assert ow.mcp_status(t["access_token"]) == 200
    _, challenge = _pkce()
    other = ow.authorize(CLAUDE_CODE, "http://127.0.0.1:61000/callback", challenge)
    assert other.status_code == 302 and "/oauth/consent/" in other.headers["location"]
    bad = ow.authorize(CLAUDE_CODE, "http://localhost/other", challenge)
    assert (
        bad.status_code == 400 and bad.json()["error"] == "invalid_request"
    )  # direct, no redirect
    https_other = ow.authorize(CLAUDE_CODE, "https://localhost:54321/callback", challenge)
    assert https_other.status_code == 400


# --- 3. PKCE and binding -----------------------------------------------------------------------------------------


def test_pkce_single_use_redirect_and_resource_binding(ow):
    redirect = "http://localhost:50001/callback"
    verifier, challenge = _pkce()
    cid = ow.consent_id(CLAUDE_CODE, redirect, challenge)
    code = parse_qs(urlsplit(ow.decide("a", cid).json()["redirect_to"]).query)["code"][0]
    form = {
        "grant_type": "authorization_code",
        "code": code,
        "code_verifier": verifier,
        "client_id": CLAUDE_CODE,
        "redirect_uri": redirect,
        "resource": MCP_URL,
    }
    wrong = ow.token(**{**form, "code_verifier": "x" * 50})
    assert wrong.status_code == 400 and wrong.json()["error"] == "invalid_grant"
    moved = ow.token(**{**form, "redirect_uri": "http://localhost:50002/callback"})
    assert moved.status_code == 400 and moved.json()["error"] == "invalid_request"
    first = ow.token(**form)
    assert first.status_code == 200, first.text
    access = first.json()["access_token"]
    assert ow.mcp_status(access) == 200
    again = ow.token(**form)
    assert again.status_code == 400 and again.json()["error"] == "invalid_grant"
    assert ow.mcp_status(access) == 401  # the replayed code revoked the grant
    with ow.db.cursor() as cur:
        cur.execute("SELECT revoked_at FROM oauth_grant")
        assert all(r["revoked_at"] is not None for r in cur.fetchall())

    _, challenge2 = _pkce()
    foreign = ow.authorize(CLAUDE_CODE, redirect, challenge2, resource="https://evil.example/mcp")
    assert foreign.status_code == 302
    q = parse_qs(urlsplit(foreign.headers["location"]).query)
    assert q["error"] == ["invalid_target"] and q["state"] == ["st-1"]

    v3, c3 = _pkce()
    cid3 = ow.consent_id(
        CLAUDE_CODE, redirect, c3, resource=None
    )  # no resource: bound to ours anyway
    code3 = parse_qs(urlsplit(ow.decide("a", cid3).json()["redirect_to"]).query)["code"][0]
    t3 = ow.token(
        grant_type="authorization_code",
        code=code3,
        code_verifier=v3,
        client_id=CLAUDE_CODE,
        redirect_uri=redirect,
    )
    assert t3.status_code == 200, t3.text
    with ow.db.cursor() as cur:
        cur.execute(
            "SELECT resource FROM oauth_access_token WHERE token_hash = %s",
            (store.hash_secret(t3.json()["access_token"]),),
        )
        assert cur.fetchone()["resource"] == MCP_URL
    assert ow.mcp_status(t3.json()["access_token"]) == 200


# --- 4. refresh ------------------------------------------------------------------------------------------------


def test_refresh_rotates_and_a_replay_revokes_the_grant(ow):
    t = ow.connect("a")
    r1 = ow.token(
        grant_type="refresh_token", refresh_token=t["refresh_token"], client_id=CLAUDE_CODE
    )
    assert r1.status_code == 200, r1.text
    n = r1.json()
    assert n["refresh_token"] != t["refresh_token"] and n["access_token"] != t["access_token"]
    assert n["expires_in"] == 3600 and n["scope"] == "read"
    with ow.db.cursor() as cur:
        cur.execute(
            "SELECT rotated_to FROM oauth_refresh_token WHERE token_hash = %s",
            (store.hash_secret(t["refresh_token"]),),
        )
        assert cur.fetchone()["rotated_to"] == store.hash_secret(n["refresh_token"])
    assert ow.mcp_status(n["access_token"]) == 200
    outside = ow.token(
        grant_type="refresh_token",
        refresh_token=n["refresh_token"],
        client_id=CLAUDE_CODE,
        scope="steward",
    )
    assert outside.status_code == 400 and outside.json()["error"] == "invalid_scope"
    replay = ow.token(
        grant_type="refresh_token", refresh_token=t["refresh_token"], client_id=CLAUDE_CODE
    )
    assert replay.status_code == 400 and replay.json()["error"] == "invalid_grant"
    for access in (t["access_token"], n["access_token"]):
        assert ow.mcp_status(access) == 401
        assert ow.api("GET", "/theses", access).status_code == 401
    dead = ow.token(
        grant_type="refresh_token", refresh_token=n["refresh_token"], client_id=CLAUDE_CODE
    )
    assert dead.status_code == 400 and dead.json()["error"] == "invalid_grant"


def test_an_expired_refresh_token_is_invalid_grant(ow):
    t = ow.connect("b")
    with ow.db.cursor() as cur:
        cur.execute("UPDATE oauth_refresh_token SET expires_at = now() - interval '1 second'")
    ow.db.commit()
    r = ow.token(
        grant_type="refresh_token", refresh_token=t["refresh_token"], client_id=CLAUDE_CODE
    )
    assert r.status_code == 400 and r.json()["error"] == "invalid_grant"


# --- 5. consent is the session's -------------------------------------------------------------------------------


def test_only_a_browser_session_answers_a_consent(ow, monkeypatch):
    oauth_token = ow.connect("a")["access_token"]
    monkeypatch.setenv("ALPHADECK_SYSTEM_TOKEN", "system-token-for-the-oauth-suite")
    get_settings.cache_clear()
    _, challenge = _pkce()
    cid = ow.consent_id(CLAUDE_CODE, "http://localhost:5/callback", challenge)
    for bearer in (ow.pats["a"], oauth_token, "system-token-for-the-oauth-suite"):
        assert ow.api("GET", f"/oauth/consent/{cid}", bearer).status_code == 403
        post = ow.api("POST", f"/oauth/consent/{cid}", bearer, json={"decision": "allow"})
        assert post.status_code == 403
    with ow.db.cursor() as cur:
        cur.execute("SELECT decided_at FROM oauth_consent WHERE id = %s", (cid,))
        assert cur.fetchone()["decided_at"] is None


def test_whoever_signs_in_decides_for_their_own_account(ow):
    verifier, challenge = _pkce()
    redirect = "http://localhost:7000/callback"
    cid = ow.consent_id(CLAUDE_CODE, redirect, challenge)  # "A's" request, answered by B
    d = ow.decide("b", cid)
    assert d.status_code == 200
    code = parse_qs(urlsplit(d.json()["redirect_to"]).query)["code"][0]
    t = ow.token(
        grant_type="authorization_code",
        code=code,
        code_verifier=verifier,
        client_id=CLAUDE_CODE,
        redirect_uri=redirect,
    ).json()
    with ow.db.cursor() as cur:
        cur.execute("SELECT user_id FROM oauth_consent WHERE id = %s", (cid,))
        assert cur.fetchone()["user_id"] == ow.users["b"]
        cur.execute("SELECT user_id FROM oauth_grant")
        assert [r["user_id"] for r in cur.fetchall()] == [ow.users["b"]]
    listed = ow.api("GET", "/theses", t["access_token"]).json()
    assert [c["id"] for c in listed] == [ow.cards["b"]["id"]]
    assert ow.cards["a"]["name"] not in json.dumps(listed)


def test_expired_decided_and_denied_consents(ow):
    _, challenge = _pkce()
    redirect = "http://localhost:7001/callback"
    expired = ow.consent_id(CLAUDE_CODE, redirect, challenge)
    with ow.db.cursor() as cur:
        cur.execute(
            "UPDATE oauth_consent SET expires_at = now() - interval '1 second' WHERE id = %s",
            (expired,),
        )
    ow.db.commit()
    assert ow.session("a").get(f"/oauth/consent/{expired}").status_code == 410
    assert ow.decide("a", expired).status_code == 410
    assert ow.session("a").get(f"/oauth/consent/{uuid.uuid4()}").status_code == 404

    twice = ow.consent_id(CLAUDE_CODE, redirect, challenge)
    assert ow.decide("a", twice).status_code == 200
    assert ow.decide("a", twice).status_code == 409
    assert ow.session("a").get(f"/oauth/consent/{twice}").status_code == 410

    grants = _count(ow.db, "oauth_grant")
    denied = ow.consent_id(CLAUDE_CODE, redirect, challenge, state="deny-state")
    d = ow.decide("b", denied, "deny")
    assert d.status_code == 200
    q = parse_qs(urlsplit(d.json()["redirect_to"]).query)
    assert q["error"] == ["access_denied"] and q["state"] == ["deny-state"] and "code" not in q
    assert _count(ow.db, "oauth_grant") == grants  # no grant for a Deny
    with ow.db.cursor() as cur:
        cur.execute("SELECT decision, user_id FROM oauth_consent WHERE id = %s", (denied,))
        row = cur.fetchone()
    assert row["decision"] == "deny" and row["user_id"] == ow.users["b"]


# --- 6. scopes cap the role -----------------------------------------------------------------------------------


def test_a_plain_user_cannot_grant_steward(ow):
    _, challenge = _pkce()
    cid = ow.consent_id(CLAUDE, CLAUDE_CALLBACK, challenge, scope="read steward")
    page = ow.session("a").get(f"/oauth/consent/{cid}").json()
    assert page["client_name"] == "Claude" and page["client_known"] is True
    assert [(s["name"], s["grantable"]) for s in page["scopes"]] == [
        ("read", True),
        ("steward", False),
    ]
    t = ow.connect("a", client_id=CLAUDE, redirect_uri=CLAUDE_CALLBACK, scope="read steward")
    assert t["scope"] == "read"


def test_a_client_registered_without_a_scope_may_ask_for_steward_and_the_role_caps_it(ow):
    reg = ow.register(token_endpoint_auth_method="none")
    assert reg.status_code == 201, reg.text
    client_id = reg.json()["client_id"]
    _, challenge = _pkce()
    r = ow.authorize(client_id, CLAUDE_CALLBACK, challenge, scope="read steward")
    assert r.status_code == 302
    assert "invalid_scope" not in r.headers["location"]
    cid = ow.consent_id(client_id, CLAUDE_CALLBACK, challenge, scope="read steward")
    page = ow.session("a").get(f"/oauth/consent/{cid}").json()
    assert [(s["name"], s["grantable"]) for s in page["scopes"]] == [
        ("read", True),
        ("steward", False),
    ]
    plain = ow.connect("a", client_id=client_id, redirect_uri=CLAUDE_CALLBACK, scope="read steward")
    assert plain["scope"] == "read"
    steward = ow.connect(
        "s", client_id=client_id, redirect_uri=CLAUDE_CALLBACK, scope="read steward"
    )
    assert steward["scope"] == "read steward"


def test_the_stewards_scopes_decide_the_admin_role(ow):
    page_cid = ow.consent_id(CLAUDE, CLAUDE_CALLBACK, _pkce()[1], scope="read steward")
    page = ow.session("s").get(f"/oauth/consent/{page_cid}").json()
    assert all(s["grantable"] for s in page["scopes"])
    full = ow.connect("s", client_id=CLAUDE, redirect_uri=CLAUDE_CALLBACK, scope="read steward")
    assert full["scope"] == "read steward"
    read_only = ow.connect("s", client_id=CLAUDE_CODE, scope="read")
    assert read_only["scope"] == "read"
    assert ow.api("GET", "/admin/status", read_only["access_token"]).status_code == 403
    assert ow.api("GET", "/auth/me", read_only["access_token"]).json()["role"] == "user"
    assert ow.api("GET", "/admin/status", full["access_token"]).status_code == 200
    assert ow.api("GET", "/auth/me", full["access_token"]).json()["role"] == "super_admin"
    assert ow.session("s").get("/admin/status").status_code == 200  # the session is unaffected

    async def names(session, init):
        return sorted(t.name for t in (await session.list_tools()).tools)

    assert (
        len(ow.mcp(full["access_token"], names)) == 25
    )  # read + steward: the six steward reads join
    assert len(ow.mcp(read_only["access_token"], names)) == 19  # a steward's app granted read only


def test_a_steward_app_reads_the_split_list_only_with_the_steward_grant(ow):
    full = ow.connect("s", client_id=CLAUDE, redirect_uri=CLAUDE_CALLBACK, scope="read steward")
    read_only = ow.connect("s", client_id=CLAUDE_CODE, scope="read")
    api_splits = ow.api("GET", "/admin/splits", full["access_token"]).json()
    seen: list[str] = []

    async def spy(scope, receive, send):
        if scope["type"] == "http":
            seen.append(scope["path"])
        await app(scope, receive, send)

    async def listing(session, init):
        return sorted(t.name for t in (await session.list_tools()).tools)

    async def read(session, init):
        return await session.call_tool("get_splits", {})

    def mcp(token, body):
        async def go():
            hosted = build_hosted(spy, public_origin=ORIGIN)
            asgi = Starlette(routes=hosted.routes)
            async with hosted.lifespan():
                return await _session_call(asgi, token, body)

        return asyncio.run(go())

    refused = mcp(read_only["access_token"], read)  # the read-only grant: refused by the registry
    assert refused.is_error and json.loads(refused.content[0].text)["code"] == "forbidden"
    assert [p for p in seen if p.startswith("/admin")] == []
    seen.clear()
    assert "get_splits" in mcp(full["access_token"], listing)
    reply = mcp(full["access_token"], read)  # the steward grant: lists 20 and reads the list
    assert not reply.is_error, reply.content[0].text
    assert reply.structured_content["counts"]["total"] == api_splits["total"]
    assert [p for p in seen if p.startswith("/admin")] == ["/admin/splits"]


# --- 7. read-only tokens cannot write ---------------------------------------------------------------------------


def test_a_read_token_is_refused_on_every_non_get_operation(ow):
    token = ow.connect("a")["access_token"]
    wrong = []
    n = 0
    for method, path, op in _operations():
        if method in ("GET", "HEAD") or (method, path) in OPEN:
            continue  # POST /auth/login is open by nature: no credential is read there
        n += 1
        r = ow.api(method, _fill(path, op), token, json={})
        if r.status_code != 403:
            wrong.append(f"{method} {path} -> {r.status_code}")
    assert n > 50
    assert wrong == []
    assert ow.api("POST", "/workbench/theses", token, json={}).status_code == 403
    assert ow.api("DELETE", f"/account/tokens/{uuid.uuid4()}", token).status_code == 403
    # the reads answer as A, and the account is not the app's to read either
    assert [c["id"] for c in ow.api("GET", "/theses", token).json()] == [ow.cards["a"]["id"]]
    assert ow.api("GET", "/clock", token).status_code == 200
    assert ow.api("GET", "/account/tokens", token).status_code == 403
    assert ow.api("GET", "/account/connections", token).status_code == 403


# --- 8. connected apps -----------------------------------------------------------------------------------------


def test_connected_apps_list_and_disconnect(ow):
    t = ow.connect("a")
    a_list = ow.session("a").get("/account/connections")
    assert a_list.status_code == 200
    rows = a_list.json()["connections"]
    assert len(rows) == 1
    row = rows[0]
    assert row["client_name"] == "Claude Code" and row["client_known"] is True
    assert row["scopes"] == ["read"] and row["revoked_at"] is None and row["created_at"]
    assert ow.session("b").get("/account/connections").json() == {"connections": []}
    assert ow.session("b").delete(f"/account/connections/{row['id']}").status_code == 404
    assert ow.mcp_status(t["access_token"]) == 200
    assert ow.session("a").delete(f"/account/connections/{row['id']}").status_code == 204
    assert ow.mcp_status(t["access_token"]) == 401
    r = ow.token(
        grant_type="refresh_token", refresh_token=t["refresh_token"], client_id=CLAUDE_CODE
    )
    assert r.status_code == 400 and r.json()["error"] == "invalid_grant"
    assert ow.session("a").delete(f"/account/connections/{row['id']}").status_code == 204
    after = ow.session("a").get("/account/connections").json()["connections"]
    assert len(after) == 1 and after[0]["revoked_at"] is not None  # kept, never deleted
    # a self-registered app is not "known"
    reg = ow.register(token_endpoint_auth_method="none").json()
    ow.connect("a", client_id=reg["client_id"], redirect_uri=CLAUDE_CALLBACK)
    live = ow.session("a").get("/account/connections").json()["connections"][0]
    assert live["client_name"] == "Research Desk" and live["client_known"] is False


def test_agents_reports_the_oauth_sign_in(ow):
    agents = ow.session("a").get("/account/agents").json()
    assert agents["hosted"] is True and agents["oauth"] is True
    assert agents["connector_url"] == MCP_URL


# --- 9. the documents --------------------------------------------------------------------------------------------


def test_the_metadata_document_agrees_with_the_protected_resource_document(ow):
    meta = ow.asx.get("/.well-known/oauth-authorization-server")
    assert meta.status_code == 200
    doc = meta.json()
    hosted = build_hosted(app, public_origin=ORIGIN)
    prm = TestClient(Starlette(routes=hosted.routes), base_url=ORIGIN).get(
        "/.well-known/oauth-protected-resource/mcp"
    )
    assert prm.status_code == 200
    assert doc["issuer"] == prm.json()["authorization_servers"][0] == ISSUER
    assert doc["code_challenge_methods_supported"] == ["S256"]
    assert {"none", "client_secret_post"} <= set(doc["token_endpoint_auth_methods_supported"])
    assert "none" in doc["revocation_endpoint_auth_methods_supported"]
    assert doc["authorization_response_iss_parameter_supported"] is True
    assert doc["scopes_supported"] == ["read", "steward"]
    assert doc["authorization_endpoint"] == f"{ORIGIN}/authorize"
    assert doc["token_endpoint"] == f"{ORIGIN}/token"
    assert doc["registration_endpoint"] == f"{ORIGIN}/register"
    assert doc["revocation_endpoint"] == f"{ORIGIN}/revoke"
    as_json = ow.asx.post(
        "/token", json={"grant_type": "authorization_code", "client_id": CLAUDE_CODE}
    )
    assert 400 <= as_json.status_code < 500 and "error" in as_json.json()  # form only, never a 500


def test_revoke_endpoint_revokes_an_access_token_and_a_refresh_token_revokes_the_grant(ow):
    t = ow.connect("a")
    r = ow.asx.post("/revoke", data={"token": t["access_token"], "client_id": CLAUDE_CODE})
    assert r.status_code == 200
    assert ow.mcp_status(t["access_token"]) == 401
    t2 = ow.connect("b")
    r2 = ow.asx.post(
        "/revoke",
        data={
            "token": t2["refresh_token"],
            "token_type_hint": "refresh_token",
            "client_id": CLAUDE_CODE,
        },
    )
    assert r2.status_code == 200
    assert ow.mcp_status(t2["access_token"]) == 401
    with ow.db.cursor() as cur:
        cur.execute("SELECT revoked_at FROM oauth_grant WHERE user_id = %s", (ow.users["b"],))
        assert cur.fetchone()["revoked_at"] is not None


# --- 10. registration hygiene + a disabled client ------------------------------------------------------------------


def test_registration_hygiene(ow):
    evil = ow.register(redirect_uris=["http://evil.example/cb"])
    assert evil.status_code == 400 and evil.json()["error"] == "invalid_redirect_uri"
    loopback = ow.register(
        redirect_uris=["http://127.0.0.1:3000/cb"], token_endpoint_auth_method="none"
    )
    assert loopback.status_code == 201
    long_name = ow.register(client_name="R" * 200)
    with ow.db.cursor() as cur:
        cur.execute(
            "SELECT client_name FROM oauth_client WHERE client_id = %s",
            (long_name.json()["client_id"],),
        )
        assert cur.fetchone()["client_name"] == "R" * 60
    ok = 2  # two successful registrations so far
    while ok < 20:
        assert ow.register().status_code == 201
        ok += 1
    over = ow.register()
    assert over.status_code == 429
    assert _count(ow.db, "oauth_client") == 2 + 20  # the two static clients + twenty registrations


def test_a_disabled_client_is_refused(ow, db):
    from pipeline import users as users_cli

    t = ow.connect("a")
    out: list[str] = []
    assert (
        users_cli.run(["oauth-client", "disable", "--client-id", CLAUDE_CODE], db, emit=out.append)
        == 0
    )
    listed: list[str] = []
    users_cli.run(["oauth-client", "list"], db, emit=listed.append)
    assert any(line.startswith(CLAUDE_CODE) and "disabled" in line for line in listed)
    _, challenge = _pkce()
    r = ow.authorize(CLAUDE_CODE, "http://localhost:5/callback", challenge)
    assert r.status_code == 400 and "location" not in r.headers  # direct error, no redirect
    assert r.json()["error"] == "invalid_request"  # the SDK's answer for a client it does not know
    tok = ow.token(
        grant_type="refresh_token", refresh_token=t["refresh_token"], client_id=CLAUDE_CODE
    )
    assert tok.status_code == 401 and tok.json()["error"] == "invalid_client"
    assert ow.mcp_status(t["access_token"]) == 401
    assert (
        users_cli.run(["oauth-client", "disable", "--client-id", "nope"], db, emit=out.append) == 1
    )


def test_admin_status_counts_the_clients(ow):
    ow.register()
    status = ow.session("s").get("/admin/status")
    assert status.status_code == 200
    assert status.json()["oauth_clients"] == {"static": 2, "dcr": 1}


# --- 10b. self-registration is off by default (security PR 5 step 5) ---------------------------------------------


def test_with_registration_off_register_is_404_and_the_metadata_names_no_endpoint(ow, monkeypatch):
    monkeypatch.delenv("ALPHADECK_OAUTH_DYNAMIC_REGISTRATION", raising=False)
    ow.rebuild()
    assert get_settings().oauth_dynamic_registration is False
    clients = _count(ow.db, "oauth_client")
    r = ow.register()
    assert r.status_code == 404
    assert _count(ow.db, "oauth_client") == clients
    doc = ow.asx.get("/.well-known/oauth-authorization-server").json()
    assert "registration_endpoint" not in doc
    assert doc["authorization_endpoint"] == f"{ORIGIN}/authorize"
    assert doc["revocation_endpoint"] == f"{ORIGIN}/revoke"
    assert sorted(r.path for r in ow.server.routes) == sorted(
        ("/.well-known/oauth-authorization-server", "/authorize", "/token", "/revoke")
    )


def test_with_registration_off_both_built_in_clients_still_connect(ow, monkeypatch):
    monkeypatch.delenv("ALPHADECK_OAUTH_DYNAMIC_REGISTRATION", raising=False)
    ow.rebuild()
    code = ow.connect("a")  # Claude Code: a loopback redirect, no secret
    assert ow.mcp_status(code["access_token"]) == 200
    claude = ow.connect(
        "b", client_id=CLAUDE, redirect_uri=CLAUDE_CALLBACK
    )  # the claude.ai fallback
    assert ow.mcp_status(claude["access_token"]) == 200
    refreshed = ow.token(
        grant_type="refresh_token", refresh_token=code["refresh_token"], client_id=CLAUDE_CODE
    )
    assert refreshed.status_code == 200, refreshed.text


def test_a_client_registered_while_on_keeps_working_after_registration_is_turned_off(
    ow, monkeypatch
):
    reg = ow.register()
    assert reg.status_code == 201
    client = reg.json()
    before = ow.connect(
        "a",
        client_id=client["client_id"],
        redirect_uri=CLAUDE_CALLBACK,
        secret=client["client_secret"],
    )
    monkeypatch.setenv("ALPHADECK_OAUTH_DYNAMIC_REGISTRATION", "false")
    ow.rebuild()
    assert ow.register().status_code == 404
    assert ow.mcp_status(before["access_token"]) == 200  # its live connection
    after = ow.connect(  # and a brand new sign-in through it
        "b",
        client_id=client["client_id"],
        redirect_uri=CLAUDE_CALLBACK,
        secret=client["client_secret"],
    )
    assert ow.mcp_status(after["access_token"]) == 200
    r = ow.token(
        grant_type="refresh_token",
        refresh_token=before["refresh_token"],
        client_id=client["client_id"],
        client_secret=client["client_secret"],
    )
    assert r.status_code == 200, r.text


def test_with_registration_on_a_huge_or_greedy_registration_is_refused(ow):
    clients = _count(ow.db, "oauth_client")
    huge = ow.asx.post(
        "/register",
        content=json.dumps(
            {"redirect_uris": [CLAUDE_CALLBACK], "client_name": "x" * (65 * 1024)}
        ).encode(),
        headers={"content-type": "application/json"},
    )
    assert huge.status_code == 413
    many = ow.register(redirect_uris=[f"https://claude.ai/cb/{i}" for i in range(11)])
    assert many.status_code == 400 and many.json()["error"] == "invalid_redirect_uri"
    long_uri = ow.register(redirect_uris=["https://claude.ai/" + "a" * 2_000])
    assert long_uri.status_code == 400 and long_uri.json()["error"] == "invalid_redirect_uri"
    assert _count(ow.db, "oauth_client") == clients
    ten = ow.register(redirect_uris=[f"https://claude.ai/cb/{i}" for i in range(10)])
    assert ten.status_code == 201, ten.text


def test_a_client_the_steward_added_by_cli_completes_the_flow_with_registration_off(
    ow, db, monkeypatch
):
    """``pipeline.users oauth-client add`` (security PR 5 step 7): a public client and a confidential one, each
    signs a user in through consent and the token route; the consent page calls it known (D8)."""
    from pipeline import users as users_cli

    monkeypatch.delenv("ALPHADECK_OAUTH_DYNAMIC_REGISTRATION", raising=False)
    ow.rebuild()
    callback = "https://desk.example.test/cb"
    argv = ["oauth-client", "add", "--client-id", "steward-added-public", "--name", "Desk"]
    assert users_cli.run([*argv, "--redirect-uri", callback], db, emit=lambda _: None) == 0
    _, challenge = _pkce()
    cid = ow.consent_id("steward-added-public", callback, challenge)
    page = ow.session("a").get(f"/oauth/consent/{cid}").json()
    assert page["client_name"] == "Desk" and page["client_known"] is True
    public = ow.connect("a", client_id="steward-added-public", redirect_uri=callback)
    assert ow.mcp_status(public["access_token"]) == 200

    out: list[str] = []
    argv = ["oauth-client", "add", "--client-id", "steward-added-secret", "--name", "Vault"]
    argv += ["--redirect-uri", callback, "--confidential"]
    assert users_cli.run(argv, db, emit=out.append) == 0
    secret = next(x for x in out if x.startswith("client secret (shown once): ")).split(": ", 1)[1]
    with pytest.raises(AssertionError):  # no secret: the token route refuses the client
        ow.connect("b", client_id="steward-added-secret", redirect_uri=callback)
    confidential = ow.connect(
        "b", client_id="steward-added-secret", redirect_uri=callback, secret=secret
    )
    assert ow.mcp_status(confidential["access_token"]) == 200


# --- 10c. /authorize is bounded (security PR 5 step 6) --------------------------------------------------------


def _authorize_query(ow, *, challenge=None, state="st-1", scope=None, headers=None):
    params = {
        "response_type": "code",
        "client_id": CLAUDE_CODE,
        "redirect_uri": "http://localhost:6000/callback",
        "code_challenge": challenge or _pkce()[1],
        "code_challenge_method": "S256",
        "state": state,
        "resource": MCP_URL,
    }
    if scope is not None:
        params["scope"] = scope
    return ow.asx.get("/authorize", params=params, headers=headers or {}, follow_redirects=False)


def _error(r) -> str | None:
    if r.status_code == 302:
        q = parse_qs(urlsplit(r.headers["location"]).query)
        return q.get("error", [None])[0]
    return r.json().get("error")


def test_a_long_state_writes_no_row(ow):
    before = _count(ow.db, "oauth_consent")
    r = _authorize_query(ow, state="s" * 600)
    assert _error(r) == "invalid_request"
    assert "/oauth/consent/" not in r.headers.get("location", "")
    assert _count(ow.db, "oauth_consent") == before
    ok = _authorize_query(ow, state="s" * 512)
    assert "/oauth/consent/" in ok.headers["location"]


def test_a_code_challenge_outside_43_to_128_writes_no_row(ow):
    before = _count(ow.db, "oauth_consent")
    for bad in ("c" * 42, "c" * 129):
        assert _error(_authorize_query(ow, challenge=bad)) == "invalid_request"
    assert _count(ow.db, "oauth_consent") == before
    for good in ("c" * 43, "c" * 128):
        assert "/oauth/consent/" in _authorize_query(ow, challenge=good).headers["location"]


def test_a_long_scope_writes_no_row(ow):
    before = _count(ow.db, "oauth_consent")
    r = _authorize_query(ow, scope=" ".join(["read"] * 60))
    assert _error(r) == "invalid_request"
    assert _count(ow.db, "oauth_consent") == before


def test_the_31st_request_from_one_address_in_an_hour_writes_no_row(ow):
    for _ in range(30):
        assert "/oauth/consent/" in _authorize_query(ow).headers["location"]
    before = _count(ow.db, "oauth_consent")
    over = _authorize_query(ow, state="over")
    assert over.status_code == 302 and _error(over) == "temporarily_unavailable"
    assert parse_qs(urlsplit(over.headers["location"]).query)["state"] == ["over"]
    assert _count(ow.db, "oauth_consent") == before


def test_the_total_per_hour_is_counted_from_the_table(ow, monkeypatch):
    from app import client_address

    client_address.reset_cache()
    monkeypatch.setattr(client_address, "_resolve", lambda name: frozenset({"testclient"}))
    monkeypatch.setenv("ALPHADECK_OAUTH_AUTHORIZE_PER_HOUR", "3")
    get_settings.cache_clear()
    for i in range(3):
        r = _authorize_query(ow, headers={"X-Real-IP": f"203.0.113.{i}"})
        assert "/oauth/consent/" in r.headers["location"]
    before = _count(ow.db, "oauth_consent")
    fresh = _authorize_query(ow, headers={"X-Real-IP": "198.51.100.200"})  # a NEW address
    assert _error(fresh) == "temporarily_unavailable"
    assert _count(ow.db, "oauth_consent") == before
    ow.rebuild()  # a restart forgets the in-process counts, not the table
    again = _authorize_query(ow, headers={"X-Real-IP": "198.51.100.201"})
    assert _error(again) == "temporarily_unavailable"
    assert _count(ow.db, "oauth_consent") == before
    client_address.reset_cache()


def test_a_huge_authorize_post_is_413(ow):
    before = _count(ow.db, "oauth_consent")
    body = {
        "response_type": "code",
        "client_id": CLAUDE_CODE,
        "redirect_uri": "http://localhost:6000/callback",
        "code_challenge": _pkce()[1],
        "state": "x" * (65 * 1024),
    }
    r = ow.asx.post("/authorize", data=body, follow_redirects=False)
    assert r.status_code == 413
    assert _count(ow.db, "oauth_consent") == before
    small = ow.asx.post("/authorize", data={**body, "state": "ok"}, follow_redirects=False)
    assert small.status_code == 302 and "/oauth/consent/" in small.headers["location"]


# --- 11. the gate: tests/app/test_auth_gate.py lists the five AS routes and the two consent routes ------------


# --- 12. regression tests for demotion, scope narrowing, disabled code exchange, expiry & redirect hygiene ----


def test_demoting_a_steward_strips_steward_immediately_and_on_refresh(ow):
    from mcp.shared.exceptions import MCPError

    t = ow.connect("s", client_id=CLAUDE, redirect_uri=CLAUDE_CALLBACK, scope="read steward")
    assert t["scope"] == "read steward"
    me_before = ow.api("GET", "/auth/me", t["access_token"]).json()
    assert me_before["role"] == "super_admin"
    assert me_before["token"]["scopes"] == ["read", "steward"]

    # Promote another user so s is not the last super admin, then demote s.
    auth.set_role(ow.db, ow.users["a"], "super_admin")
    auth.set_role(ow.db, ow.users["s"], "user")
    ow.db.commit()

    # Existing access token immediately loses steward at /auth/me, the API gate, and /mcp.
    me_after = ow.api("GET", "/auth/me", t["access_token"]).json()
    assert (me_after["role"], me_after["account_role"]) == ("user", "user")
    assert me_after["token"]["scopes"] == ["read"]
    assert ow.api("GET", "/admin/status", t["access_token"]).status_code == 403

    async def inspect_mcp(session, init):
        tools = {x.name for x in (await session.list_tools()).tools}
        prompts = {p.name for p in (await session.list_prompts()).prompts}
        tool_call = await session.call_tool("get_splits", {})
        recipe_call = await session.call_tool("get_recipe", {"name": "splits-review"})
        recipe_index = await session.call_tool("get_recipe", {})
        try:
            await session.get_prompt("splits-review", {})
            prompt_err = None
        except MCPError as exc:
            prompt_err = exc
        return tools, prompts, tool_call, recipe_call, recipe_index, prompt_err

    tools, prompts, tool_call, recipe_call, recipe_index, prompt_err = ow.mcp(
        t["access_token"], inspect_mcp
    )
    assert tools == TOOLS and len(tools) == 19
    assert "splits-review" not in prompts and len(prompts) == 7
    assert tool_call.is_error and json.loads(tool_call.content[0].text)["code"] == "forbidden"
    assert recipe_call.is_error and json.loads(recipe_call.content[0].text)["code"] == "forbidden"
    assert "splits-review" not in {r["name"] for r in recipe_index.structured_content["recipes"]}
    assert prompt_err is not None and "steward scope" in prompt_err.error.message

    # Refreshing explicitly for steward is rejected; default refresh succeeds with read only.
    explicit = ow.token(
        grant_type="refresh_token",
        refresh_token=t["refresh_token"],
        client_id=CLAUDE,
        scope="read steward",
    )
    assert explicit.status_code == 400 and explicit.json()["error"] == "invalid_scope"

    refreshed = ow.token(
        grant_type="refresh_token",
        refresh_token=t["refresh_token"],
        client_id=CLAUDE,
    )
    assert refreshed.status_code == 200, refreshed.text
    n = refreshed.json()
    assert n["scope"] == "read"
    with ow.db.cursor() as cur:
        cur.execute(
            "SELECT scopes FROM oauth_refresh_token WHERE token_hash = %s",
            (store.hash_secret(n["refresh_token"]),),
        )
        assert cur.fetchone()["scopes"] == ["read"]

    # Even if s is re-promoted later, the rotated refresh token's capped scopes cannot reclaim steward.
    auth.set_role(ow.db, ow.users["s"], "super_admin")
    ow.db.commit()
    reclaim = ow.token(
        grant_type="refresh_token",
        refresh_token=n["refresh_token"],
        client_id=CLAUDE,
        scope="read steward",
    )
    assert reclaim.status_code == 400 and reclaim.json()["error"] == "invalid_scope"


def test_reconsent_narrowing_scopes_revokes_overscoped_access_and_caps_refresh_without_replay(ow):
    t1 = ow.connect("s", client_id=CLAUDE, redirect_uri=CLAUDE_CALLBACK, scope="read steward")
    assert t1["scope"] == "read steward"
    assert ow.api("GET", "/admin/status", t1["access_token"]).status_code == 200

    # Re-consent to the same client with read only.
    t2 = ow.connect("s", client_id=CLAUDE, redirect_uri=CLAUDE_CALLBACK, scope="read")
    assert t2["scope"] == "read"

    # The old steward-scoped access token is revoked immediately; the new read token works as read only.
    assert ow.mcp_status(t1["access_token"]) == 401
    assert ow.api("GET", "/auth/me", t1["access_token"]).status_code == 401
    assert ow.mcp_status(t2["access_token"]) == 200
    assert ow.api("GET", "/admin/status", t2["access_token"]).status_code == 403
    assert ow.api("GET", "/auth/me", t2["access_token"]).json()["token"]["scopes"] == ["read"]

    # Presenting the older refresh token for steward returns invalid_scope without revoking the live grant.
    over = ow.token(
        grant_type="refresh_token",
        refresh_token=t1["refresh_token"],
        client_id=CLAUDE,
        scope="read steward",
    )
    assert over.status_code == 400 and over.json()["error"] == "invalid_scope"
    assert ow.mcp_status(t2["access_token"]) == 200

    # Refreshing the older refresh token without an explicit scope succeeds with read only (no false replay).
    narrowed = ow.token(
        grant_type="refresh_token",
        refresh_token=t1["refresh_token"],
        client_id=CLAUDE,
    )
    assert narrowed.status_code == 200, narrowed.text
    assert narrowed.json()["scope"] == "read"
    assert ow.mcp_status(t2["access_token"]) == 200
    assert ow.api("GET", "/admin/status", narrowed.json()["access_token"]).status_code == 403
    with ow.db.cursor() as cur:
        cur.execute(
            "SELECT scopes FROM oauth_refresh_token WHERE token_hash = %s",
            (store.hash_secret(narrowed.json()["refresh_token"]),),
        )
        assert cur.fetchone()["scopes"] == ["read"]
        cur.execute("SELECT revoked_at FROM oauth_grant WHERE user_id = %s", (ow.users["s"],))
        assert [r["revoked_at"] for r in cur.fetchall()] == [None]


def test_disabled_user_cannot_exchange_authorization_code_and_grant_is_not_revoked(ow):
    redirect = "http://localhost:51001/callback"
    verifier, challenge = _pkce()
    cid = ow.consent_id(CLAUDE_CODE, redirect, challenge)
    code = parse_qs(urlsplit(ow.decide("a", cid).json()["redirect_to"]).query)["code"][0]

    auth.set_disabled(ow.db, ow.users["a"], True)
    ow.db.commit()

    access_before = _count(ow.db, "oauth_access_token")
    refresh_before = _count(ow.db, "oauth_refresh_token")
    r = ow.token(
        grant_type="authorization_code",
        code=code,
        code_verifier=verifier,
        client_id=CLAUDE_CODE,
        redirect_uri=redirect,
        resource=MCP_URL,
    )
    assert r.status_code == 400 and r.json()["error"] == "invalid_grant"
    assert _count(ow.db, "oauth_access_token") == access_before
    assert _count(ow.db, "oauth_refresh_token") == refresh_before
    # Direct store.use_code also refuses while user is disabled without spuriously revoking the grant.
    assert store.use_code(ow.db, code) is False
    ow.db.commit()
    with ow.db.cursor() as cur:
        cur.execute("SELECT revoked_at FROM oauth_grant WHERE user_id = %s", (ow.users["a"],))
        assert [r["revoked_at"] for r in cur.fetchall()] == [None]


def test_demoted_steward_code_exchange_caps_scopes_to_read(ow):
    redirect = CLAUDE_CALLBACK
    verifier, challenge = _pkce()
    cid = ow.consent_id(CLAUDE, redirect, challenge, scope="read steward")
    code = parse_qs(urlsplit(ow.decide("s", cid).json()["redirect_to"]).query)["code"][0]

    auth.set_role(ow.db, ow.users["a"], "super_admin")
    auth.set_role(ow.db, ow.users["s"], "user")
    ow.db.commit()

    r = ow.token(
        grant_type="authorization_code",
        code=code,
        code_verifier=verifier,
        client_id=CLAUDE,
        redirect_uri=redirect,
        resource=MCP_URL,
    )
    assert r.status_code == 200, r.text
    assert r.json()["scope"] == "read"


def test_revoking_an_expired_refresh_token_does_not_disconnect_a_live_grant(ow):
    t1 = ow.connect("a")
    t2 = ow.connect("a")  # a newer session sharing the same live grant
    with ow.db.cursor() as cur:
        cur.execute(
            "UPDATE oauth_refresh_token SET expires_at = now() - interval '1 second' WHERE token_hash = %s",
            (store.hash_secret(t1["refresh_token"]),),
        )
    ow.db.commit()

    rev = ow.asx.post(
        "/revoke",
        data={
            "token": t1["refresh_token"],
            "token_type_hint": "refresh_token",
            "client_id": CLAUDE_CODE,
        },
    )
    assert rev.status_code == 200
    assert ow.mcp_status(t2["access_token"]) == 200
    refreshed = ow.token(
        grant_type="refresh_token", refresh_token=t2["refresh_token"], client_id=CLAUDE_CODE
    )
    assert refreshed.status_code == 200, refreshed.text
    with ow.db.cursor() as cur:
        cur.execute("SELECT revoked_at FROM oauth_grant WHERE user_id = %s", (ow.users["a"],))
        assert [r["revoked_at"] for r in cur.fetchall()] == [None]


@pytest.mark.parametrize(
    "bad_uri",
    [
        "https://claude.ai/cb#frag",
        "https://claude.ai/cb#",
        "https://user:pass@claude.ai/cb",
        "https://user@claude.ai/cb",
        "https://:pass@claude.ai/cb",
        "http://localhost:3000/cb#frag",
        "http://user:pass@localhost:3000/cb",
    ],
)
def test_registration_rejects_redirect_uris_with_fragments_or_userinfo(ow, bad_uri):
    r = ow.register(redirect_uris=[bad_uri])
    assert r.status_code == 400 and r.json()["error"] == "invalid_redirect_uri"


def test_check_redirect_uris_rejects_empty_userinfo_directly():
    from mcp.server.auth.provider import RegistrationError

    from app.oauth.provider import check_redirect_uris

    with pytest.raises(RegistrationError):
        check_redirect_uris(["https://@claude.ai/cb"])
    with pytest.raises(RegistrationError):
        check_redirect_uris(["http://@localhost:3000/cb"])


@pytest.mark.parametrize(
    "bad_uri",
    [
        "http://localhost:54321/callback#frag",
        "http://localhost:54321/callback#",
        "http://user:pass@localhost:54321/callback",
        "http://user@localhost:54321/callback",
        "http://:pass@localhost:54321/callback",
        "http://127.0.0.1:54321/callback#frag",
    ],
)
def test_authorize_rejects_loopback_redirect_uris_with_fragments_or_userinfo(ow, bad_uri):
    _, challenge = _pkce()
    r = ow.authorize(CLAUDE_CODE, bad_uri, challenge)
    assert r.status_code == 400 and r.json()["error"] == "invalid_request"
    assert "location" not in r.headers


# --- 13. no tenant under app/oauth ----------------------------------------------------------------------------


@pytest.mark.parametrize("word", ["WORKSPACE_ANY", "DEFAULT_TENANT_ID", "tenant_id"])
def test_no_tenant_is_named_under_app_oauth(word):
    offenders = [
        p.name for p in sorted(_APP_OAUTH.rglob("*.py")) if word in p.read_text(encoding="utf-8")
    ]
    assert offenders == []


# --- 13. the limits under a parallel burst (app/throttle.py's reserve) ---------------------------------------
# Each limit's place is taken BEFORE the write it guards, so requests fired at once cannot all pass the check
# before any of them is counted. The slow step is held by a gate until the test has seen how many reached it.


async def _burst(asgi, requests, arrived, release) -> tuple[int, list]:
    """Send every request at once. Returns how many reached the gate before any was let through (``arrived()``),
    and the responses. ``release()`` opens the gate once each request has reached it or been answered.
    """
    import httpx

    done: list = []
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=asgi), base_url=ORIGIN, follow_redirects=False
    ) as http:

        async def one(req) -> None:
            done.append(await http.request(*req[:2], **req[2]))

        tasks = [asyncio.ensure_future(one(r)) for r in requests]
        for _ in range(6000):
            if arrived() + len(done) >= len(requests):
                break
            await asyncio.sleep(0.005)
        reached = arrived()
        release()
        await asyncio.gather(*tasks)
    return reached, done


def test_a_parallel_burst_on_authorize_stores_no_more_than_the_address_limit(ow, monkeypatch):
    import threading

    monkeypatch.setenv("ALPHADECK_OAUTH_AUTHORIZE_PER_ADDRESS_HOUR", "3")
    monkeypatch.setenv("ALPHADECK_OAUTH_AUTHORIZE_PER_HOUR", "0")  # the address limit alone
    get_settings.cache_clear()
    seen: list[int] = []
    gate = threading.Event()

    def held_insert(conn, **fields):
        seen.append(1)
        assert gate.wait(30)
        return uuid.uuid4()

    monkeypatch.setattr(store, "create_consent", held_insert)
    params = {
        "response_type": "code",
        "client_id": CLAUDE_CODE,
        "redirect_uri": "http://localhost:6000/callback",
        "code_challenge": _pkce()[1],
        "code_challenge_method": "S256",
        "state": "burst",
        "resource": MCP_URL,
    }
    asgi = Starlette(routes=ow.server.routes)
    reached, replies = asyncio.run(
        _burst(asgi, [("GET", "/authorize", {"params": params})] * 8, lambda: len(seen), gate.set)
    )
    assert reached == 3  # the old order let all eight reach the insert
    stored = [r for r in replies if "/oauth/consent/" in r.headers["location"]]
    assert len(stored) == 3
    assert [_error(r) for r in replies if r not in stored] == ["temporarily_unavailable"] * 5
    # the three are counted for the hour (one more from the burst's own address)
    _, after = asyncio.run(
        _burst(asgi, [("GET", "/authorize", {"params": params})], lambda: 0, gate.set)
    )
    assert _error(after[0]) == "temporarily_unavailable"


def test_a_refused_or_failed_authorize_gives_its_place_back(ow, monkeypatch):
    monkeypatch.setenv("ALPHADECK_OAUTH_AUTHORIZE_PER_ADDRESS_HOUR", "2")
    monkeypatch.setenv("ALPHADECK_OAUTH_AUTHORIZE_PER_HOUR", "1")
    get_settings.cache_clear()
    limit = ow.server.provider.authorize_limit
    assert "/oauth/consent/" in _authorize_query(ow).headers["location"]
    for _ in range(4):  # the hourly total refuses these: none takes the address's second place
        assert _error(_authorize_query(ow)) == "temporarily_unavailable"
    assert (limit.count("testclient"), limit.held("testclient")) == (1, 0)

    def broken(conn, **fields):
        raise RuntimeError("the insert failed")

    monkeypatch.setenv("ALPHADECK_OAUTH_AUTHORIZE_PER_HOUR", "0")
    get_settings.cache_clear()
    with monkeypatch.context() as m:
        m.setattr(store, "create_consent", broken)
        assert _error(_authorize_query(ow)) == "server_error"
    assert (limit.count("testclient"), limit.held("testclient")) == (1, 0)
    assert "/oauth/consent/" in _authorize_query(ow).headers["location"]


def test_the_hourly_total_holds_when_requests_arrive_together(ow, monkeypatch):
    """Eight requests on eight real connections, cap 3. Without ``store.lock_consent_cap`` every transaction
    counts the table before any other has inserted, and all eight fit under the cap."""
    import threading

    from mcp.server.auth.provider import AuthorizationParams, AuthorizeError
    from pydantic import AnyUrl

    from app.oauth.provider import CLIENT_ADDRESS, connection_from
    from db.session import connect

    monkeypatch.setenv("ALPHADECK_OAUTH_AUTHORIZE_PER_HOUR", "3")
    get_settings.cache_clear()
    provider = AlphaDeckAuthProvider(connection_from(connect), public_origin=ORIGIN)
    client = asyncio.run(provider.get_client(CLAUDE_CODE))
    before = _count(ow.db, "oauth_consent")
    ow.db.commit()
    # every transaction that has counted waits here for the others, so the counts overlap whenever they can; under
    # the lock only one transaction counts at a time, the wait times out once and the rest pass straight through
    together = threading.Barrier(8)
    real_count = store.count_recent_consents

    def counted_together(conn, **kw):
        n = real_count(conn, **kw)
        try:
            together.wait(1.0)
        except threading.BrokenBarrierError:
            pass
        return n

    monkeypatch.setattr(store, "count_recent_consents", counted_together)
    outcomes: list[str] = []

    async def one(i: int) -> str:
        CLIENT_ADDRESS.set(f"203.0.113.{i}")
        params = AuthorizationParams(
            state=f"s{i}",
            scopes=["read"],
            code_challenge=_pkce()[1],
            redirect_uri=AnyUrl("http://localhost:6000/callback"),
            redirect_uri_provided_explicitly=True,
            resource=MCP_URL,
        )
        try:
            await provider.authorize(client, params)
        except AuthorizeError as exc:
            return exc.error
        return "stored"

    threads = [
        threading.Thread(target=lambda i=i: outcomes.append(asyncio.run(one(i)))) for i in range(8)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    assert sorted(outcomes) == ["stored"] * 3 + ["temporarily_unavailable"] * 5
    assert _count(ow.db, "oauth_consent") - before == 3


def test_a_parallel_burst_on_register_creates_no_more_clients_than_the_address_limit(ow):
    from app.oauth.server import RegistrationThrottle

    provider = ow.server.provider
    server = build_oauth_routes(ORIGIN, provider, throttle=RegistrationThrottle(per_address_hour=3))
    seen: list[int] = []

    async def go():
        gate = asyncio.Event()

        async def held_register(client_info) -> None:
            seen.append(1)
            await gate.wait()

        provider.register_client = held_register  # the handler's own provider: nothing is stored
        body = {
            "redirect_uris": [CLAUDE_CALLBACK],
            "client_name": "Burst",
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
        }
        asgi = Starlette(routes=server.routes)
        post = ("POST", "/register", {"json": body})
        reached, replies = await _burst(asgi, [post] * 8, lambda: len(seen), gate.set)
        _, after = await _burst(asgi, [post], lambda: 0, gate.set)  # one more from the same address
        return reached, replies, after[0]

    try:
        reached, replies, after = asyncio.run(go())
    finally:
        del provider.register_client
    assert reached == 3  # the old order let all eight reach the handler
    assert sorted(r.status_code for r in replies) == [201] * 3 + [429] * 5
    assert after.status_code == 429  # the three are counted for the hour


def test_a_refused_registration_gives_its_places_back(ow):
    from app.oauth.server import RegistrationThrottle

    throttle = RegistrationThrottle(per_address_hour=2)
    server = build_oauth_routes(ORIGIN, ow.server.provider, throttle=throttle)
    c = TestClient(Starlette(routes=server.routes), base_url=ORIGIN, raise_server_exceptions=False)
    for _ in range(5):  # an http redirect URI is refused: no place is counted
        assert (
            c.post("/register", json={"redirect_uris": ["http://evil.test/cb"]}).status_code == 400
        )
    assert throttle._by_address.held("testclient") == 0 and throttle._all.held("all") == 0
    ok = {
        "redirect_uris": [CLAUDE_CALLBACK],
        "grant_types": ["authorization_code", "refresh_token"],
    }
    assert [c.post("/register", json=ok).status_code for _ in range(3)] == [201, 201, 429]


# --- 14. two first consents at once, the token's audience, iss on error redirects ------------------------------


def test_two_first_consents_decided_at_once_end_on_one_grant(ow):
    """Two tabs, two pending requests from one app, the user's FIRST grant for it: both decisions run in real,
    overlapping transactions. The second waits for the first, then updates the grant the first one made (it once
    hit the live-grant unique index and the route answered 500)."""
    import threading
    import time
    from uuid import UUID

    from db.session import connect

    redirect = "http://localhost:6000/callback"
    first = ow.consent_id(CLAUDE_CODE, redirect, _pkce()[1], scope="read steward")
    second = ow.consent_id(CLAUDE_CODE, redirect, _pkce()[1], scope="read")
    ow.db.commit()
    steward = ow.users["s"]
    one, two = connect(), connect()
    outcome: dict[str, object] = {}

    def decide(conn, consent_id: str) -> str:
        return store.decide_consent(
            conn,
            UUID(consent_id),
            user_id=steward,
            role="super_admin",
            decision="allow",
            issuer=ISSUER,
        )

    def later() -> None:
        try:
            outcome["url"] = decide(two, second)
            two.commit()
        except (
            Exception
        ) as exc:  # noqa: BLE001 - the test reports whatever the second decision raised
            two.rollback()
            outcome["error"] = exc

    try:
        assert "code=" in decide(one, first)  # the first decision's transaction stays open
        thread = threading.Thread(target=later)
        thread.start()
        deadline = time.monotonic() + 30
        waiting = False
        while thread.is_alive() and not waiting and time.monotonic() < deadline:
            with ow.db.cursor() as cur:
                cur.execute(
                    "SELECT wait_event_type FROM pg_stat_activity WHERE pid = %s",
                    (two.info.backend_pid,),
                )
                waiting = cur.fetchone()["wait_event_type"] == "Lock"
            ow.db.commit()
            if not waiting:
                time.sleep(0.01)
        assert waiting, outcome  # the second decision is held by the first one's uncommitted grant
        one.commit()
        thread.join(30)
    finally:
        one.close()
        two.close()
    assert "error" not in outcome, outcome
    assert "code=" in str(outcome["url"])
    with ow.db.cursor() as cur:
        cur.execute(
            "SELECT id, scopes FROM oauth_grant WHERE user_id = %s AND client_id = %s AND revoked_at IS NULL",
            (steward, CLAUDE_CODE),
        )
        grants = cur.fetchall()
        cur.execute("SELECT DISTINCT grant_id FROM oauth_code")
        code_grants = [r["grant_id"] for r in cur.fetchall()]
    assert len(grants) == 1 and _count(ow.db, "oauth_grant") == 1
    assert grants[0]["scopes"] == ["read"]  # the later decision's scopes, as for any second consent
    assert code_grants == [grants[0]["id"]] and _count(ow.db, "oauth_code") == 2


def test_a_second_consent_reuses_the_live_grant_and_a_revoked_one_is_replaced(ow):
    old = store.upsert_grant(ow.db, user_id=ow.users["a"], client_id=CLAUDE_CODE, scopes=["read"])
    assert (
        store.upsert_grant(ow.db, user_id=ow.users["a"], client_id=CLAUDE_CODE, scopes=["read"])
        == old
    )
    store.revoke_grant(ow.db, old)
    new = store.upsert_grant(ow.db, user_id=ow.users["a"], client_id=CLAUDE_CODE, scopes=["read"])
    assert new != old and store.get_grant(ow.db, new)["revoked_at"] is None
    assert store.get_grant(ow.db, old)["revoked_at"] is not None


def test_mcp_refuses_an_oauth_token_issued_for_another_resource(ow):
    token = ow.connect("a")["access_token"]
    me = ow.api("GET", "/auth/me", token).json()
    assert me["token"]["resource"] == MCP_URL
    assert "resource" not in ow.api("GET", "/auth/me", ow.pats["a"]).json()["token"]
    assert ow.mcp_status(token) == 200
    assert ow.mcp_status(ow.pats["a"]) == 200  # a personal token has no audience and still connects
    with ow.db.cursor() as cur:
        cur.execute(
            "UPDATE oauth_access_token SET resource = %s WHERE token_hash = %s",
            ("https://elsewhere.example/mcp", store.hash_secret(token)),
        )
    ow.db.commit()
    assert ow.api("GET", "/auth/me", token).json()["token"]["resource"] != MCP_URL
    assert ow.mcp_status(token) == 401
    assert ow.mcp_status(ow.pats["a"]) == 200


def test_me_verifier_passes_the_stored_resource_through_and_none_when_absent():
    from starlette.responses import JSONResponse

    from agent_tools.hosted import MeVerifier

    def api(token_info):
        async def fake_api(scope, receive, send):
            body = {"id": "u-1", "role": "user", "account_role": "user", "token": token_info}
            await JSONResponse(body)(scope, receive, send)

        return fake_api

    oauth = {"principal": "oauth", "client_id": "app-1", "scopes": ["read"]}
    other = "https://elsewhere.example/mcp"
    seen = asyncio.run(
        MeVerifier(api({**oauth, "resource": other}), resource=MCP_URL).verify_token("t")
    )
    assert seen.resource == other  # never replaced by this endpoint's own
    assert asyncio.run(MeVerifier(api(oauth), resource=MCP_URL).verify_token("t")).resource is None
    pat = {"principal": "token", "scopes": ["read"]}
    assert asyncio.run(MeVerifier(api(pat), resource=MCP_URL).verify_token("t")).resource == MCP_URL


def test_appending_iss_keeps_blank_and_repeated_parameters_in_order_and_the_fragment():
    """``iss`` is appended to the redirect's query as is: an empty ``state=``, a blank parameter from the client's
    registered redirect URI, a repeated key and the fragment all survive, in their order (the SDK's
    ``construct_redirect_uri`` re-parses with ``parse_qs`` and drops the blanks)."""
    from app.oauth.server import _Authorize

    authorize = _Authorize(lambda scope, receive, send: None, public_origin=ORIGIN)
    location = "https://client.example/cb?tenant=&a=1&error=access_denied&a=2&state=#frag"
    out = authorize._with_iss(location)
    parts = urlsplit(out)
    assert parts.fragment == "frag"
    assert (
        parts.query
        == "tenant=&a=1&error=access_denied&a=2&state=&iss=http%3A%2F%2F127.0.0.1%3A8000%2F"
    )
    assert parse_qs(parts.query, keep_blank_values=True)["iss"] == [ISSUER]
    # a bare redirect gets ``iss`` alone; one that already carries it, and our own consent page, are left as they are
    assert authorize._with_iss("https://client.example/cb") == (
        "https://client.example/cb?iss=http%3A%2F%2F127.0.0.1%3A8000%2F"
    )
    assert authorize._with_iss("https://client.example/cb?iss=x&state=") == (
        "https://client.example/cb?iss=x&state="
    )
    consent = f"{ORIGIN}/oauth/consent/abc?state="
    assert authorize._with_iss(consent) == consent


def test_an_error_redirect_from_authorize_carries_iss(ow, monkeypatch):
    """RFC 9207: the metadata advertises ``iss`` on authorization responses, and an error is one."""
    issuer = str(ow.server.metadata.issuer)
    assert ow.server.metadata.authorization_response_iss_parameter_supported is True

    def query(r) -> dict:
        assert r.status_code == 302, r.text
        return parse_qs(urlsplit(r.headers["location"]).query)

    bad_scope = query(_authorize_query(ow, scope="read bogus", state="keep me"))
    assert bad_scope["error"] == ["invalid_scope"] and bad_scope["state"] == ["keep me"]
    assert bad_scope["iss"] == [issuer] == [ISSUER]
    long_state = query(_authorize_query(ow, state="s" * 600))
    assert long_state["error"] == ["invalid_request"] and long_state["iss"] == [issuer]
    monkeypatch.setenv("ALPHADECK_OAUTH_AUTHORIZE_PER_ADDRESS_HOUR", "1")
    get_settings.cache_clear()
    stored = _authorize_query(ow)
    assert "/oauth/consent/" in stored.headers["location"]
    assert (
        "iss=" not in stored.headers["location"]
    )  # our own consent page is not a response to the app
    refused = query(_authorize_query(ow))
    assert refused["error"] == ["temporarily_unavailable"] and refused["iss"] == [issuer]
    # an unknown client or redirect URI is answered directly, never redirected
    unknown = ow.asx.get(
        "/authorize",
        params={"response_type": "code", "client_id": "nobody", "code_challenge": _pkce()[1]},
        follow_redirects=False,
    )
    assert unknown.status_code == 400 and "location" not in unknown.headers
