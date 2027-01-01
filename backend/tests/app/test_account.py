"""``/account`` — the Settings page's API (docs/AUTH.md §Settings page): profile edits and the user's own Slack webhook.

Every client here signs in through the REAL cookie flow (``POST /auth/login``) as a real ``app_user`` on its own
workspace (``tests.workspaces.new_workspace`` + ``auth.create_user``), without the suite's signed-in override, so
the route sees exactly the caller the gate resolves. Outbound Slack POSTs are captured by patching ``httpx.post``.
"""

from __future__ import annotations

from uuid import UUID

import httpx
import pytest
from fastapi.testclient import TestClient

import notify
from app import auth
from app.deps import get_conn
from app.main import app
from domain.settings import get_settings
from repositories import user_meta_repo
from tests.auth_fixtures import sign_out
from tests.db_reset import reset_users
from tests.workspaces import new_workspace

PASSWORD = "correct horse battery"
WRONG = "not the password at all"
EMAIL_NEEDS_PASSWORD = "changing your sign-in email needs your current password"
WEBHOOK = "/account/notifications/slack-webhook"
SLACK_URL = "https://hooks.slack.com/services/TEST0000/TEST0000/invented-for-tests"
OTHER_SLACK_URL = "https://hooks.slack.com/services/TEST1111/TEST1111/invented-for-tests"
_WS_PREFIX = "account-test "
# the webhook-status read with no webhook: every delivery field null (migration 0239)
UNSET = {
    "set": False,
    "updated_at": None,
    "last_attempt_at": None,
    "last_kind": None,
    "last_delivered": None,
    "last_detail": None,
    "last_success_at": None,
}


@pytest.fixture
def anon(db):
    """No signed-in override; the test's connection; clean auth tables before and after."""
    sign_out(app)
    app.dependency_overrides[get_conn] = lambda: db
    _wipe(db)
    auth.reset_throttle()
    get_settings.cache_clear()
    yield db
    app.dependency_overrides.clear()
    db.rollback()
    _wipe(db)
    auth.reset_throttle()
    get_settings.cache_clear()


def _wipe(db) -> None:
    reset_users(db)  # user_meta, sessions and tokens go with it
    with db.cursor() as cur:
        cur.execute("DELETE FROM tenant WHERE name LIKE %s", (_WS_PREFIX + "%",))
    db.commit()


def _user(db, email: str, name: str = "Test user") -> UUID:
    ws = new_workspace(db, _WS_PREFIX + email)
    uid = auth.create_user(db, email=email, display_name=name, password=PASSWORD, workspace_id=ws)
    db.commit()
    return uid


def _client(db, email: str, name: str = "Test user") -> TestClient:
    _user(db, email, name)
    c = TestClient(app, base_url="https://testserver", raise_server_exceptions=False)
    r = c.post("/auth/login", json={"email": email, "password": PASSWORD})
    assert r.status_code == 200, r.text
    return c


def _capture_post(monkeypatch, *, status: int = 200, raises: BaseException | None = None):
    calls: list[dict] = []

    def fake_post(url, **kw):
        calls.append({"url": url, "json": kw.get("json"), "timeout": kw.get("timeout")})
        if raises is not None:
            raise raises
        return httpx.Response(status, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx, "post", fake_post)
    return calls


# --- the profile ---------------------------------------------------------------------------------------------


def test_a_profile_update_round_trips_into_auth_me(anon):
    c = _client(anon, "ana@example.test", "Ana")
    r = c.put(
        "/account/profile",
        json={
            "display_name": "  Ana Reyes ",
            "email": " ana.r@example.test ",
            "current_password": PASSWORD,
        },
    )
    assert r.status_code == 200, r.text
    assert r.json()["display_name"] == "Ana Reyes" and r.json()["email"] == "ana.r@example.test"
    me = c.get("/auth/me").json()  # the same session keeps working after the email change
    assert me["display_name"] == "Ana Reyes" and me["email"] == "ana.r@example.test"
    # the new email is the login key now
    c2 = TestClient(app, base_url="https://testserver", raise_server_exceptions=False)
    assert (
        c2.post(
            "/auth/login", json={"email": "ANA.R@example.test", "password": PASSWORD}
        ).status_code
        == 200
    )


def test_another_users_email_answers_409_case_insensitively(anon):
    _user(anon, "bo@example.test", "Bo")
    c = _client(anon, "cy@example.test", "Cy")
    r = c.put(
        "/account/profile",
        json={"display_name": "Cy", "email": "BO@Example.TEST", "current_password": PASSWORD},
    )
    assert r.status_code == 409 and r.json()["detail"] == "that email is already in use"
    assert c.get("/auth/me").json()["email"] == "cy@example.test"  # nothing changed


def test_changing_only_the_case_of_my_own_email_is_allowed_with_the_current_password(anon):
    """A change of letter case is a change of the sign-in email: allowed (no 409 against my own row), and it needs
    the current password like any other email change."""
    c = _client(anon, "dee@example.test", "Dee")
    body = {"display_name": "Dee", "email": "Dee@Example.test"}
    bare = c.put("/account/profile", json=body)
    assert bare.status_code == 400 and bare.json()["detail"] == EMAIL_NEEDS_PASSWORD
    assert c.get("/auth/me").json()["email"] == "dee@example.test"
    r = c.put("/account/profile", json={**body, "current_password": PASSWORD})
    assert r.status_code == 200 and r.json()["email"] == "Dee@Example.test"


def test_a_display_name_change_alone_needs_no_password(anon):
    c = _client(anon, "fay@example.test", "Fay")
    r = c.put("/account/profile", json={"display_name": "Fay Okoro", "email": " fay@example.test "})
    assert r.status_code == 200, r.text
    assert r.json()["display_name"] == "Fay Okoro" and r.json()["email"] == "fay@example.test"
    # a password sent with an unchanged email is ignored, never checked: a wrong one neither refuses nor counts
    limit = get_settings().login_max_failures
    for _ in range(limit + 1):
        r = c.put(
            "/account/profile",
            json={"display_name": "Fay O", "email": "fay@example.test", "current_password": WRONG},
        )
        assert r.status_code == 200


def test_an_email_change_without_the_current_password_changes_nothing(anon):
    c = _client(anon, "gus@example.test", "Gus")
    r = c.put("/account/profile", json={"display_name": "Renamed", "email": "thief@example.test"})
    assert r.status_code == 400 and r.json()["detail"] == EMAIL_NEEDS_PASSWORD
    me = c.get("/auth/me").json()
    assert (
        me["email"] == "gus@example.test" and me["display_name"] == "Gus"
    )  # the name did not move either
    assert auth.find_user_by_email(anon, "thief@example.test") is None
    # a missing password is not a guess: it never counts toward the pause
    for _ in range(get_settings().login_max_failures + 1):
        assert (
            c.put(
                "/account/profile", json={"display_name": "Gus", "email": "thief@example.test"}
            ).status_code
            == 400
        )
    ok = c.put(
        "/account/profile",
        json={"display_name": "Gus", "email": "gus2@example.test", "current_password": PASSWORD},
    )
    assert ok.status_code == 200


def test_an_email_change_with_a_wrong_current_password_changes_nothing_and_is_not_echoed(anon):
    c = _client(anon, "hal@example.test", "Hal")
    r = c.put(
        "/account/profile",
        json={"display_name": "Renamed", "email": "thief@example.test", "current_password": WRONG},
    )
    assert r.status_code == 400 and r.json()["detail"] == "the current password is wrong"
    assert WRONG not in r.text
    me = c.get("/auth/me").json()
    assert me["email"] == "hal@example.test" and me["display_name"] == "Hal"
    assert auth.find_user_by_email(anon, "thief@example.test") is None


def test_wrong_current_passwords_on_an_email_change_share_the_change_password_pause(anon):
    """A wrong current password here is a password guess: it goes through the counter ``/auth/change-password``
    uses (per user and address), so the two routes together give no more guesses than the limit."""
    limit = get_settings().login_max_failures
    c = _client(anon, "ivy@example.test", "Ivy")
    body = {"display_name": "Ivy", "email": "ivy2@example.test"}
    for _ in range(limit - 1):
        r = c.put("/account/profile", json={**body, "current_password": WRONG})
        assert r.status_code == 400
    r = c.post("/auth/change-password", json={"current": WRONG, "new": "a brand new passphrase"})
    assert r.status_code == 400  # the last guess of the window, spent on the other route
    paused = c.put(
        "/account/profile", json={**body, "current_password": PASSWORD}
    )  # even the RIGHT one
    assert paused.status_code == 429
    assert paused.json()["detail"] == (
        "Too many current-password attempts from your network. Try again in a minute."
    )
    assert c.get("/auth/me").json()["email"] == "ivy@example.test"
    # the pause is on the email change alone: the name still saves
    assert (
        c.put(
            "/account/profile", json={"display_name": "Ivy B", "email": "ivy@example.test"}
        ).status_code
        == 200
    )


def _set_email_once(db, uid: UUID, email: str):
    """A hook that, the first time it runs, commits a change of ``uid``'s email: the owner's own change landing
    after the gate read the user and before the route writes (the gate's read is committed, so the request's
    transaction sees it)."""
    done: list[bool] = []

    def change() -> None:
        if not done:
            done.append(True)
            with db.cursor() as cur:
                cur.execute("UPDATE app_user SET email = %s WHERE id = %s", (email, uid))
            db.commit()

    return change


def test_an_email_changed_after_the_gate_is_not_written_back_without_a_password(anon, monkeypatch):
    """The race: a session-only request carries the OLD email while the owner's email change commits between the
    gate and the write. "Unchanged" is decided on the current row, so the old email is a change and needs the
    password; the new email stays."""
    c = _client(anon, "kit@example.test", "Kit")
    uid = auth.find_user_by_email(anon, "kit@example.test")["id"]
    change = _set_email_once(anon, uid, "kit.new@example.test")
    real_check = auth.check_email

    def check_then_race(email: str) -> str:
        change()
        return real_check(email)

    monkeypatch.setattr(auth, "check_email", check_then_race)
    r = c.put("/account/profile", json={"display_name": "Kit", "email": "kit@example.test"})
    assert r.status_code == 400 and r.json()["detail"] == EMAIL_NEEDS_PASSWORD
    assert auth.find_user_by_email(anon, "kit.new@example.test")["id"] == uid
    assert auth.find_user_by_email(anon, "kit@example.test") is None


def test_the_current_password_is_checked_on_the_current_row_after_an_email_change(
    anon, monkeypatch
):
    """``/auth/change-password`` reads the password by id: an email change committed between the gate and the
    check does not turn the right current password into a wrong one."""
    c = _client(anon, "lee@example.test", "Lee")
    uid = auth.find_user_by_email(anon, "lee@example.test")["id"]
    change = _set_email_once(anon, uid, "lee.new@example.test")
    real_key = auth.password_change_key

    def key_then_race(user_id, address):
        change()
        return real_key(user_id, address)

    monkeypatch.setattr(auth, "password_change_key", key_then_race)
    r = c.post("/auth/change-password", json={"current": PASSWORD, "new": "a brand new passphrase"})
    assert r.status_code == 204, r.text


def test_an_email_change_waits_for_a_password_check_slot(anon, monkeypatch):
    monkeypatch.setenv("ALPHADECK_PASSWORD_CHECK_CONCURRENCY", "1")
    monkeypatch.setenv("ALPHADECK_PASSWORD_CHECK_WAIT_S", "0.1")
    c = _client(anon, "jo@example.test", "Jo")
    get_settings.cache_clear()
    body = {"display_name": "Jo", "email": "jo2@example.test", "current_password": PASSWORD}
    with auth.password_check_slot():
        for _ in range(
            get_settings().login_max_failures + 1
        ):  # a busy answer is never a counted guess
            r = c.put("/account/profile", json=body)
            assert r.status_code == 503
            assert r.json()["detail"] == "Sign-in is busy. Try again in a moment."
            assert r.headers.get("retry-after")
    assert c.get("/auth/me").json()["email"] == "jo@example.test"
    assert c.put("/account/profile", json=body).status_code == 200


def test_a_full_token_still_reaches_the_profile_under_the_same_password_rule(anon):
    """The CLI's full token reached this route before the password rule and still does: the rule is the same."""
    uid = _user(anon, "kit@example.test", "Kit")
    _tid, token = auth.create_api_token(anon, uid, "script")  # scopes NULL: a full token
    anon.commit()
    c = TestClient(app, base_url="https://testserver", raise_server_exceptions=False)
    h = {"Authorization": f"Bearer {token}"}
    named = c.put(
        "/account/profile", headers=h, json={"display_name": "Kit T", "email": "kit@example.test"}
    )
    assert named.status_code == 200 and named.json()["display_name"] == "Kit T"
    body = {"display_name": "Kit T", "email": "kit2@example.test"}
    assert c.put("/account/profile", headers=h, json=body).status_code == 400
    ok = c.put("/account/profile", headers=h, json={**body, "current_password": PASSWORD})
    assert ok.status_code == 200 and ok.json()["email"] == "kit2@example.test"


@pytest.mark.parametrize(
    "body, detail",
    [
        ({"display_name": "   ", "email": "eve@example.test"}, "a display name is required"),
        ({"display_name": "Eve", "email": "not-an-email"}, "an email address is required"),
        ({"display_name": "Eve", "email": "  "}, "an email address is required"),
    ],
)
def test_the_validation_rules_answer_400(anon, body, detail):
    c = _client(anon, "eve@example.test", "Eve")
    r = c.put("/account/profile", json=body)
    assert r.status_code == 400 and r.json()["detail"] == detail
    assert c.get("/auth/me").json()["display_name"] == "Eve"


# --- the Slack webhook ---------------------------------------------------------------------------------------


def test_the_webhook_is_unset_by_default_and_never_returned(anon):
    c = _client(anon, "fay@example.test")
    assert c.get(WEBHOOK).json() == UNSET
    assert c.put(WEBHOOK, json={"url": SLACK_URL}).status_code == 204
    got = c.get(WEBHOOK)
    assert got.json()["set"] is True and got.json()["updated_at"] is not None
    assert SLACK_URL not in got.text and "hooks.slack.com" not in got.text
    assert "hooks.slack.com" not in c.get("/auth/me").text


@pytest.mark.parametrize(
    "url",
    [
        "http://hooks.slack.com/services/TEST/TEST/x",  # not https
        "https://hooks.example.test/services/TEST/TEST/x",  # not Slack's host
        "https://hooks.slack.com.example.test/services/x",  # a look-alike host
        "https://hooks.slack.com/",  # the prefix alone
        "junk",
        "",
    ],
)
def test_put_refuses_anything_but_a_slack_webhook(anon, url):
    c = _client(anon, "gus@example.test")
    r = c.put(WEBHOOK, json={"url": url})
    assert r.status_code == 400
    assert c.get(WEBHOOK).json()["set"] is False


def test_put_replaces_and_stamps_updated_at(anon):
    c = _client(anon, "hal@example.test")
    uid = auth.find_user_by_email(anon, "hal@example.test")["id"]
    c.put(WEBHOOK, json={"url": SLACK_URL})
    first = user_meta_repo.get(anon, uid)
    c.put(WEBHOOK, json={"url": OTHER_SLACK_URL})
    second = user_meta_repo.get(anon, uid)
    anon.commit()
    assert first.slack_webhook_url == SLACK_URL and second.slack_webhook_url == OTHER_SLACK_URL
    assert second.updated_at >= first.updated_at


def test_delete_clears_keeps_the_row_and_is_a_noop_when_unset(anon):
    c = _client(anon, "ivy@example.test")
    uid = auth.find_user_by_email(anon, "ivy@example.test")["id"]
    assert c.delete(WEBHOOK).status_code == 204  # nothing set: a no-op
    assert user_meta_repo.get(anon, uid) is None
    c.put(WEBHOOK, json={"url": SLACK_URL})
    assert c.delete(WEBHOOK).status_code == 204
    assert c.get(WEBHOOK).json() == UNSET
    row = user_meta_repo.get(anon, uid)
    anon.commit()
    assert row is not None and row.slack_webhook_url is None  # the row stays


def test_one_users_webhook_never_touches_another_users(anon):
    a = _client(anon, "jo@example.test")
    b = _client(anon, "kit@example.test")
    assert a.put(WEBHOOK, json={"url": SLACK_URL}).status_code == 204
    assert b.get(WEBHOOK).json() == UNSET
    uid_b = auth.find_user_by_email(anon, "kit@example.test")["id"]
    assert user_meta_repo.get(anon, uid_b) is None
    b.put(WEBHOOK, json={"url": OTHER_SLACK_URL})
    b.delete(WEBHOOK)
    uid_a = auth.find_user_by_email(anon, "jo@example.test")["id"]
    assert user_meta_repo.get(anon, uid_a).slack_webhook_url == SLACK_URL
    anon.commit()


# --- the test message ----------------------------------------------------------------------------------------


def test_the_test_message_answers_404_when_no_webhook_is_saved(anon, monkeypatch):
    calls = _capture_post(monkeypatch)
    c = _client(anon, "lu@example.test")
    assert c.post(WEBHOOK + "/test").status_code == 404
    c.put(WEBHOOK, json={"url": SLACK_URL})
    c.delete(WEBHOOK)
    assert c.post(WEBHOOK + "/test").status_code == 404
    assert calls == []


def test_the_test_message_posts_one_plain_line_to_my_url(anon, monkeypatch):
    calls = _capture_post(monkeypatch)
    c = _client(anon, "mo@example.test", "Mo Test")
    c.put(WEBHOOK, json={"url": SLACK_URL})
    r = c.post(WEBHOOK + "/test")
    assert r.status_code == 200 and r.json()["delivered"] is True
    assert SLACK_URL not in r.text
    assert calls == [
        {
            "url": SLACK_URL,
            "json": {"text": "Alpha Deck test message for Mo Test"},
            "timeout": 10.0,
        }
    ]


def test_the_test_message_carries_a_hostile_display_name_inert(anon, monkeypatch):
    """Security PR 4a: the display name is user-authored, so Slack markup in it arrives escaped and a newline in
    it cannot start a line of its own."""
    calls = _capture_post(monkeypatch)
    c = _client(anon, "hx@example.test", "<!channel> <https://evil.example|click> & co\nFORGED")
    c.put(WEBHOOK, json={"url": SLACK_URL})
    assert c.post(WEBHOOK + "/test").status_code == 200
    assert [call["json"]["text"] for call in calls] == [
        "Alpha Deck test message for "
        "&lt;!channel&gt; &lt;https://evil.example|click&gt; &amp; co FORGED"
    ]


def test_a_5xx_is_not_delivered(anon, monkeypatch):
    calls = _capture_post(monkeypatch, status=500)
    monkeypatch.setattr(notify, "_sleep", lambda s: None)  # the one retry's wait, not slept here
    c = _client(anon, "ned@example.test")
    c.put(WEBHOOK, json={"url": SLACK_URL})
    r = c.post(WEBHOOK + "/test")
    assert r.status_code == 200
    assert r.json() == {"delivered": False, "detail": "Slack answered 500 (after one retry)"}
    assert len(calls) == 2  # the one retry a 5xx gets


def test_a_network_error_is_not_delivered_and_never_leaks_the_url(anon, monkeypatch):
    _capture_post(monkeypatch, raises=httpx.ConnectError(f"cannot connect to {SLACK_URL}"))
    c = _client(anon, "oz@example.test")
    c.put(WEBHOOK, json={"url": SLACK_URL})
    r = c.post(WEBHOOK + "/test")
    assert r.status_code == 200
    assert r.json() == {"delivered": False, "detail": "could not reach Slack (ConnectError)"}
    assert "hooks.slack.com" not in r.text


# --- the last delivery (migration 0239) ----------------------------------------------------------------------

_DELIVERY = ("last_attempt_at", "last_kind", "last_delivered", "last_detail", "last_success_at")
FAKE_URL = "https://hooks.slack.com/services/T000/B000/XXXX"


def _uid(db, email: str) -> UUID:
    return auth.find_user_by_email(db, email)["id"]


def _raw_delivery(db, uid: UUID) -> dict:
    with db.cursor() as cur:
        cur.execute(
            "SELECT slack_last_attempt_at, slack_last_kind, slack_last_delivered, slack_last_detail, "
            "slack_last_success_at FROM user_meta WHERE user_id = %s",
            (uid,),
        )
        row = cur.fetchone()
    db.commit()
    return dict(row)


def _count_meta(db) -> int:
    with db.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM user_meta")
        n = cur.fetchone()["n"]
    db.commit()
    return n


def test_a_set_webhook_with_nothing_sent_reads_all_null(anon):
    c = _client(anon, "pa@example.test")
    c.put(WEBHOOK, json={"url": FAKE_URL})
    got = c.get(WEBHOOK).json()
    assert got["set"] is True and all(got[k] is None for k in _DELIVERY)


def test_a_delivered_test_message_is_the_last_delivery(anon, monkeypatch):
    _capture_post(monkeypatch)
    c = _client(anon, "pb@example.test")
    c.put(WEBHOOK, json={"url": FAKE_URL})
    rows_before = _count_meta(anon)
    assert c.post(WEBHOOK + "/test").json()["delivered"] is True
    got = c.get(WEBHOOK).json()
    assert got["last_kind"] == "test" and got["last_delivered"] is True
    assert got["last_detail"] == "http_200"
    assert got["last_attempt_at"] is not None and got["last_success_at"] == got["last_attempt_at"]
    assert _count_meta(anon) == rows_before  # updated in place: no row appended


def test_a_failed_test_message_keeps_the_last_success(anon, monkeypatch):
    _capture_post(monkeypatch)
    c = _client(anon, "pc@example.test")
    c.put(WEBHOOK, json={"url": FAKE_URL})
    c.post(WEBHOOK + "/test")
    success = c.get(WEBHOOK).json()["last_success_at"]
    _capture_post(monkeypatch, status=404)
    r = c.post(WEBHOOK + "/test")
    assert r.json() == {"delivered": False, "detail": "Slack answered 404"}
    got = c.get(WEBHOOK).json()
    assert got["last_kind"] == "test" and got["last_delivered"] is False
    assert got["last_detail"] == "http_404" and got["last_success_at"] == success
    assert FAKE_URL not in c.get(WEBHOOK).text


def test_the_stored_detail_never_holds_the_url(anon, monkeypatch):
    _capture_post(monkeypatch, raises=httpx.ConnectError(f"cannot connect to {FAKE_URL}"))
    c = _client(anon, "pd@example.test")
    c.put(WEBHOOK, json={"url": FAKE_URL})
    c.post(WEBHOOK + "/test")
    row = _raw_delivery(anon, _uid(anon, "pd@example.test"))
    assert row["slack_last_detail"] == "connection_failed"
    assert all("hooks.slack.com" not in str(v) for v in row.values())


def test_the_record_refuses_anything_but_a_status_class(anon):
    _client(anon, "pe@example.test")
    uid = _uid(anon, "pe@example.test")
    user_meta_repo.set_slack_webhook(anon, uid, FAKE_URL)
    anon.commit()
    for detail in (FAKE_URL, "Slack answered 404", "invalid_token"):
        with pytest.raises(ValueError):
            user_meta_repo.record_slack_delivery(
                anon, [uid], FAKE_URL, kind="test", delivered=False, detail=detail
            )
    with pytest.raises(ValueError):
        user_meta_repo.record_slack_delivery(
            anon, [uid], FAKE_URL, kind="health", delivered=True, detail="http_200"
        )
    with pytest.raises(ValueError):  # a trailing newline is not a status class either
        user_meta_repo.record_slack_delivery(
            anon, [uid], FAKE_URL, kind="test", delivered=False, detail="timeout\n"
        )
    anon.rollback()


def test_a_delivery_to_a_webhook_since_replaced_is_not_recorded(anon):
    """A post still in flight to the OLD webhook when the user saves a new one (the nightly posting while
    Settings is open) must not write onto the new webhook's record: the attempt was not to it."""
    _client(anon, "pr@example.test")
    uid = _uid(anon, "pr@example.test")
    user_meta_repo.set_slack_webhook(anon, uid, FAKE_URL)
    user_meta_repo.set_slack_webhook(anon, uid, OTHER_SLACK_URL)
    anon.commit()
    before = _raw_delivery(anon, uid)
    n = user_meta_repo.record_slack_delivery(
        anon, [uid], FAKE_URL, kind="digest", delivered=False, detail="http_404"
    )
    anon.commit()
    assert n == 0
    assert _raw_delivery(anon, uid) == before
    assert before["slack_last_attempt_at"] is None


def test_replacing_or_removing_the_webhook_clears_the_record(anon, monkeypatch):
    _capture_post(monkeypatch)
    c = _client(anon, "pf@example.test")
    c.put(WEBHOOK, json={"url": FAKE_URL})
    c.post(WEBHOOK + "/test")
    c.put(WEBHOOK, json={"url": FAKE_URL})  # the same webhook saved again: the record stays
    assert c.get(WEBHOOK).json()["last_kind"] == "test"
    c.put(WEBHOOK, json={"url": OTHER_SLACK_URL})  # a new webhook: nothing sent to it yet
    got = c.get(WEBHOOK).json()
    assert got["set"] is True and all(got[k] is None for k in _DELIVERY)
    c.post(WEBHOOK + "/test")
    c.delete(WEBHOOK)
    assert all(v is None for v in _raw_delivery(anon, _uid(anon, "pf@example.test")).values())
    c.put(WEBHOOK, json={"url": OTHER_SLACK_URL})  # set again after a removal: still nothing sent
    assert all(c.get(WEBHOOK).json()[k] is None for k in _DELIVERY)


def test_a_record_that_fails_never_changes_the_test_answer(anon, monkeypatch):
    calls = _capture_post(monkeypatch)

    def boom(*a, **k):
        raise RuntimeError("the record failed")

    monkeypatch.setattr(user_meta_repo, "record_slack_delivery", boom)
    c = _client(anon, "pg@example.test")
    c.put(WEBHOOK, json={"url": FAKE_URL})
    r = c.post(WEBHOOK + "/test")
    assert r.status_code == 200 and r.json()["delivered"] is True and len(calls) == 1
    assert c.get(WEBHOOK).json()["last_kind"] is None


def test_another_users_delivery_is_never_readable(anon, monkeypatch):
    _capture_post(monkeypatch, status=404)
    a = _client(anon, "ph@example.test")
    b = _client(anon, "pi@example.test")
    a.put(WEBHOOK, json={"url": FAKE_URL})
    b.put(WEBHOOK, json={"url": FAKE_URL})  # the same URL: the record is still per user
    a.post(WEBHOOK + "/test")
    assert a.get(WEBHOOK).json()["last_detail"] == "http_404"
    got_b = b.get(WEBHOOK).json()
    assert got_b["set"] is True and all(got_b[k] is None for k in _DELIVERY)


# --- the system principal ------------------------------------------------------------------------------------


def test_the_system_token_cannot_reach_the_account_routes(anon, monkeypatch):
    monkeypatch.setenv("ALPHADECK_SYSTEM_TOKEN", "sys-token-for-tests")
    get_settings.cache_clear()
    c = TestClient(app, base_url="https://testserver", raise_server_exceptions=False)
    h = {"Authorization": "Bearer sys-token-for-tests"}
    assert c.get(WEBHOOK, headers=h).status_code == 403
    assert (
        c.put(
            "/account/profile", headers=h, json={"display_name": "x", "email": "x@example.test"}
        ).status_code
        == 403
    )
    assert c.put(WEBHOOK, headers=h, json={"url": SLACK_URL}).status_code == 403
