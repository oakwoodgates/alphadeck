"""A password change ends the user's API tokens and connected apps (``app/auth.py::set_password``,
docs/AUTH.md): through ``POST /auth/change-password`` and through ``pipeline.users reset-password``.

Real users, sessions, tokens and OAuth sign-ins on the ``ow`` fixture's three workspaces. The tests of requests
in progress use real second connections and wait until Postgres reports the block, so nothing depends on timing.
"""

from __future__ import annotations

import io
import threading
import time
from urllib.parse import parse_qs, urlsplit

import pytest

pytest.importorskip("mcp")

from fastapi.testclient import TestClient  # noqa: E402

from app import auth  # noqa: E402
from app.deps import get_conn  # noqa: E402
from app.main import app  # noqa: E402
from db.session import connect  # noqa: E402
from pipeline import users as users_cli  # noqa: E402
from tests.app.test_oauth import (  # noqa: E402
    CLAUDE,
    CLAUDE_CALLBACK,
    CLAUDE_CODE,
    MCP_URL,
    PASSWORD,
    _pkce,
    ow,  # noqa: F401 - the fixture
)

NEW = "a brand new passphrase"


class Access:
    """Every kind of bearer one user can hold: a full and a read-only token, an app's access and refresh
    tokens, and a second app's unused code."""

    def __init__(self, world, who: str) -> None:
        self.world = world
        self.full = world.pats[who]
        scopes = auth.scopes_for_role("super_admin" if who == "s" else "user")
        _, self.read_only = auth.create_api_token(
            world.db, world.users[who], "reader", scopes=scopes
        )
        world.db.commit()
        self.app = world.connect(who)
        self.verifier, challenge = _pkce()
        consent = world.consent_id(CLAUDE, CLAUDE_CALLBACK, challenge)
        reply = world.decide(who, consent)
        assert reply.status_code == 200, reply.text
        self.code = parse_qs(urlsplit(reply.json()["redirect_to"]).query)["code"][0]

    def bearer_statuses(self) -> list[int]:
        bearers = (self.full, self.read_only, self.app["access_token"])
        return [self.world.api("GET", "/auth/me", b).status_code for b in bearers]

    def refresh(self):
        return self.world.token(
            grant_type="refresh_token",
            refresh_token=self.app["refresh_token"],
            client_id=CLAUDE_CODE,
            resource=MCP_URL,
        )

    def exchange(self):
        return self.world.token(
            grant_type="authorization_code",
            code=self.code,
            code_verifier=self.verifier,
            client_id=CLAUDE,
            redirect_uri=CLAUDE_CALLBACK,
            resource=MCP_URL,
        )

    def assert_ended(self) -> None:
        assert self.bearer_statuses() == [401, 401, 401]
        for reply in (self.refresh(), self.exchange()):
            assert reply.status_code == 400 and reply.json()["error"] == "invalid_grant"

    def assert_live(self) -> None:
        assert self.bearer_statuses() == [200, 200, 200]
        for reply in (self.refresh(), self.exchange()):
            assert reply.status_code == 200, reply.text


def _change(client: TestClient, current: str = PASSWORD, **kw):
    return client.post("/auth/change-password", json={"current": current, "new": NEW}, **kw)


def _second_session(who: str) -> TestClient:
    c = TestClient(app, base_url="https://testserver", raise_server_exceptions=False)
    r = c.post("/auth/login", json={"email": f"{who}@oauth.test", "password": PASSWORD})
    assert r.status_code == 200, r.text
    return c


@pytest.mark.parametrize("who", ["a", "s"])
def test_the_route_ends_every_token_and_app_and_keeps_this_session(ow, who):  # noqa: F811
    mine, theirs = Access(ow, who), Access(ow, "b")
    other_session = _second_session(who)
    assert mine.bearer_statuses() == [200, 200, 200]

    assert _change(ow.session(who)).status_code == 204

    mine.assert_ended()
    assert ow.session(who).get("/auth/me").status_code == 200
    assert other_session.get("/auth/me").status_code == 401
    # the lists still show them, ended (hidden or gray on the page, never deleted)
    tokens = ow.session(who).get("/account/tokens").json()["tokens"]
    apps = ow.session(who).get("/account/connections").json()["connections"]
    assert len(tokens) == 2 and all(t["revoked_at"] for t in tokens)
    assert len(apps) == 2 and all(c["revoked_at"] for c in apps)
    # another user, in another workspace, keeps everything
    theirs.assert_live()
    assert ow.session("b").get("/auth/me").status_code == 200


@pytest.mark.parametrize("who", ["a", "s"])
def test_the_cli_reset_ends_every_token_app_and_session_and_says_so(ow, who):  # noqa: F811
    mine, theirs = Access(ow, who), Access(ow, "b")
    out: list[str] = []
    args = ["reset-password", "--email", f"{who}@oauth.test", "--password-stdin"]
    assert users_cli.run(args, ow.db, emit=out.append, stdin=io.StringIO(f"{NEW}\n")) == 0
    assert out == [
        "password reset; every session of the user is signed out",
        "API tokens and connected apps end with a password change and must be made again: "
        "ended 2 API tokens and 2 connected apps",
    ]
    mine.assert_ended()
    assert ow.session(who).get("/auth/me").status_code == 401
    theirs.assert_live()


def test_a_wrong_current_password_ends_nothing(ow):  # noqa: F811
    mine = Access(ow, "a")
    other_session = _second_session("a")
    assert _change(ow.session("a"), "not the password at all").status_code == 400
    mine.assert_live()
    assert other_session.get("/auth/me").status_code == 200


def test_a_refused_new_password_on_the_cli_ends_nothing(ow):  # noqa: F811
    mine = Access(ow, "a")
    args = ["reset-password", "--email", "a@oauth.test", "--password-stdin"]
    assert users_cli.run(args, ow.db, emit=lambda _: None, stdin=io.StringIO("short\n")) == 1
    mine.assert_live()
    assert ow.session("a").get("/auth/me").status_code == 200


def test_a_full_token_that_changes_the_password_ends_too(ow):  # noqa: F811
    c = TestClient(app, base_url="https://testserver", raise_server_exceptions=False)
    headers = {"authorization": f"Bearer {ow.pats['a']}"}
    assert _change(c, headers=headers).status_code == 204
    assert c.get("/auth/me", headers=headers).status_code == 401


def test_new_tokens_and_apps_work_after_the_change(ow):  # noqa: F811
    Access(ow, "a")
    assert _change(ow.session("a")).status_code == 204
    made = ow.session("a").post("/account/tokens", json={"name": "again"})
    assert made.status_code == 201, made.text
    assert ow.api("GET", "/auth/me", made.json()["token"]).status_code == 200
    again = ow.connect("a")
    assert ow.api("GET", "/auth/me", again["access_token"]).status_code == 200


# --- a request in progress -----------------------------------------------------------------------------------------


@pytest.fixture
def connections(ow):  # noqa: F811
    """Opens real connections beside the test's own, and gives every request one of its own."""
    opened = []

    def open_one():
        conn = connect()
        opened.append(conn)
        return conn

    def per_request():
        conn = connect()
        try:
            yield conn
        finally:
            conn.close()

    ow.session("a")  # signed in before the requests get their own connections
    ow.db.commit()
    app.dependency_overrides[get_conn] = per_request
    yield open_one
    for conn in opened:
        conn.close()


def _in_thread(fn) -> tuple[threading.Thread, list]:
    got: list = []
    t = threading.Thread(target=lambda: got.append(fn()), daemon=True)
    t.start()
    return t, got


def _wait_until_blocked(conn, thread: threading.Thread) -> None:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT count(*) AS n FROM pg_stat_activity "
                "WHERE datname = current_database() AND wait_event_type = 'Lock'"
            )
            blocked = cur.fetchone()["n"]
        conn.rollback()
        if blocked:
            return
        assert thread.is_alive(), "it finished without waiting for the lock"
        time.sleep(0.01)
    raise AssertionError("nothing waited for the lock")


def _join(thread: threading.Thread, got: list):
    thread.join(30)
    assert not thread.is_alive() and got
    return got[0]


def _live(ow, table: str) -> int:  # noqa: F811
    with ow.db.cursor() as cur:
        cur.execute(
            f"SELECT count(*) AS n FROM {table} WHERE user_id = %s AND revoked_at IS NULL",
            (ow.users["a"],),
        )
        n = cur.fetchone()["n"]
    ow.db.commit()
    return n


def test_a_token_written_first_is_ended_by_the_change_that_waited(ow, connections):  # noqa: F811
    minting, changing = connections(), connections()
    auth.create_api_token(minting, ow.users["a"], "in progress")

    def change():
        ended = auth.set_password(changing, ow.users["a"], NEW)
        changing.commit()
        return ended

    thread, got = _in_thread(change)
    _wait_until_blocked(ow.db, thread)
    minting.commit()
    assert _join(thread, got).api_tokens == 2  # the fixture's token and the one in progress
    assert _live(ow, "api_token") == 0


def _pending(ow, what: str):  # noqa: F811
    """A request by user A that gives out a lasting credential, ready to send, and its success status."""
    session = ow.session("a")
    if what == "token":
        return lambda: session.post("/account/tokens", json={"name": "late"}), 201
    _, challenge = _pkce()
    path = f"/oauth/consent/{ow.consent_id(CLAUDE, CLAUDE_CALLBACK, challenge)}"
    ow.db.commit()
    return lambda: session.post(path, json={"decision": "allow"}), 200


@pytest.mark.parametrize("what,table", [("token", "api_token"), ("consent", "oauth_grant")])
@pytest.mark.parametrize("same_session", [False, True])
def test_a_request_that_waited_for_the_change_is_checked_again(
    ow, connections, what, table, same_session  # noqa: F811
):
    """A session the change ended gets 401 and leaves nothing behind; the session that made it goes on."""
    send, success = _pending(ow, what)
    cookie = ow.session("a").cookies.get(auth.SESSION_COOKIE)
    changing = connections()
    auth.set_password(changing, ow.users["a"], NEW)
    auth.revoke_other_sessions(changing, ow.users["a"], cookie if same_session else None)

    thread, got = _in_thread(send)
    _wait_until_blocked(ow.db, thread)
    changing.commit()

    reply = _join(thread, got)
    assert reply.status_code == (success if same_session else 401), reply.text
    assert _live(ow, table) == (1 if same_session else 0)
