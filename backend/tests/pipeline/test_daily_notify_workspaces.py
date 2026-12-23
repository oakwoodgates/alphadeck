"""Notify per USER of a workspace (docs/FEED_LOOP.md step 3): each thesis's pushes go to every enabled user of ITS
workspace who set a webhook (``user_meta.slack_webhook_url``, migration 0079).

A workspace with no user webhook reaches the env ``SLACK_WEBHOOK_URL`` only when it holds an enabled super admin;
every other workspace gets the log notifier (the record, no push). The real SlackNotifier runs here with
``httpx.post`` captured, so what is asserted is what would have been POSTed.
"""

from __future__ import annotations

import uuid
from datetime import date

import httpx
import pytest

from db import ops_issue
from domain.settings import get_settings
from notify import ArmedName, DigestEvent, DigestThesis, LogNotifier, SlackNotifier
from pipeline import daily
from repositories import user_meta_repo
from tests.notify.test_fanout import _armed
from tests.pipeline.test_daily import _armed_card, _no_network
from tests.workspaces import new_workspace

_ASOF = date(2026, 6, 10)
_ENV_URL = "https://hooks.example.test/env-channel"
_URL_A1 = "https://hooks.slack.com/services/TEST/A1/invented-for-tests"
_URL_A2 = "https://hooks.slack.com/services/TEST/A2/invented-for-tests"
_URL_OFF = "https://hooks.slack.com/services/TEST/OFF/invented-for-tests"


@pytest.fixture(autouse=True)
def _fake_lock(monkeypatch):
    class _L:
        def release(self):
            pass

    monkeypatch.setattr(daily, "acquire_pass_lock", lambda **kw: _L())


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    monkeypatch.delenv("SLACK_WEBHOOK_URL", raising=False)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _thesis_in(db, workspace, name, security_id):
    tid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO thesis (id, tenant_id, name, narrative) VALUES (%s, %s, %s, 'n')",
            (tid, workspace, name),
        )
        cur.execute(
            "INSERT INTO basket_member (id, tenant_id, thesis_id, ordinal, ticker, role, security_id) "
            "VALUES (%s, %s, %s, 0, 'DEVCO', '-', %s)",
            (uuid.uuid4(), workspace, tid, security_id),
        )
    db.commit()
    return tid


def _user_in(db, workspace, role="user", *, url=None, disabled=False):
    uid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO app_user (id, email, display_name, password_hash, role, workspace_id, disabled_at) "
            "VALUES (%s, %s, 'owner', 'x', %s, %s, CASE WHEN %s THEN now() END)",
            (uid, f"{uid.hex}@example.test", role, workspace, disabled),
        )
    if url is not None:
        user_meta_repo.set_slack_webhook(db, uid, url)
    db.commit()
    return uid


def _capture(monkeypatch, *, failing=()):
    posts: list[tuple[str, str]] = []

    def fake_post(url, **kw):
        posts.append((url, kw["json"]["text"]))
        if url in failing:
            raise httpx.ConnectError("refused")
        return httpx.Response(200, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx, "post", fake_post)
    return posts


def test_a_three_workspace_pass_delivers_each_transition_to_its_own_users(
    db, security_id, monkeypatch
):
    monkeypatch.setenv("SLACK_WEBHOOK_URL", _ENV_URL)
    get_settings.cache_clear()
    _no_network(monkeypatch)
    ws_a = new_workspace(db, "ws a")
    ws_b = new_workspace(db, "ws b")
    ws_c = new_workspace(db, "ws c")
    _user_in(db, ws_a, url=_URL_A1)
    _user_in(db, ws_a, url=_URL_A2)
    _user_in(db, ws_a, url=_URL_OFF, disabled=True)  # a disabled user's URL is never posted to
    _user_in(db, ws_a)  # no user_meta row: adds nothing
    _user_in(db, ws_b, "user")  # no webhook, not a super admin: log only
    _user_in(db, ws_c, "super_admin")  # no webhook, a super admin: the env channel
    _thesis_in(db, ws_a, "Synthetic card A", security_id)
    _thesis_in(db, ws_b, "Synthetic card B", security_id)
    _thesis_in(db, ws_c, "Synthetic card C", security_id)

    daily.run_daily(db, asof=date(2026, 6, 5), allow_live=True)  # day 1: incubating, the prior
    monkeypatch.setattr(
        daily, "call_for_thesis", lambda conn, thid, asof, **k: _armed_card(thid, security_id, asof)
    )
    posts = _capture(monkeypatch)
    daily.run_daily(db, asof=_ASOF, allow_live=True)  # day 2: all three arm
    by_url: dict[str, list[str]] = {}
    for u, t in posts:
        by_url.setdefault(u, []).append(t)
    assert set(by_url) == {_URL_A1, _URL_A2, _ENV_URL}  # B's transition went nowhere but the log
    for url in (_URL_A1, _URL_A2):
        assert len(by_url[url]) == 1 and "Synthetic card A" in by_url[url][0]
        assert "Synthetic card B" not in by_url[url][0]
    assert (
        "Synthetic card C" in by_url[_ENV_URL][0] and "Synthetic card A" not in by_url[_ENV_URL][0]
    )
    assert len(posts) == 3


def test_two_users_on_one_url_get_one_post(db, monkeypatch):
    ws = new_workspace(db, "ws shared")
    _user_in(db, ws, url=_URL_A1)
    _user_in(db, ws, url=_URL_A1)
    dest = user_meta_repo.webhooks_by_workspace(db)[ws]
    assert dest.urls == (_URL_A1,) and dest.has_super_admin is False
    notifiers = daily._WorkspaceNotifiers(db)
    posts = _capture(monkeypatch)
    notifiers.for_workspace(ws).notify_digest(_digest())
    assert [u for u, _ in posts] == [_URL_A1]


def test_the_repo_read_skips_disabled_users_and_lists_an_empty_workspace(db):
    ws = new_workspace(db, "ws mixed")
    empty = new_workspace(db, "ws empty")
    _user_in(db, ws, url=_URL_A2)
    _user_in(db, ws, url=_URL_A1)
    _user_in(db, ws, "super_admin", url=_URL_OFF, disabled=True)
    _user_in(db, ws)
    got = user_meta_repo.webhooks_by_workspace(db)
    assert got[ws].urls == (_URL_A1, _URL_A2)  # sorted, the disabled user's URL excluded
    assert got[ws].has_super_admin is False  # a DISABLED super admin is no super admin
    assert got[empty].urls == () and got[empty].has_super_admin is False


def _digest() -> DigestEvent:
    return DigestEvent(
        asof=_ASOF,
        theses=(
            DigestThesis(
                thesis_id=uuid.uuid4(),
                thesis_name="Synthetic card D",
                names=(ArmedName("DEVCO", ("insider",)),),
            ),
        ),
    )


def test_the_digest_for_a_workspace_reaches_every_url_and_logs_once(db, monkeypatch, caplog):
    ws = new_workspace(db, "ws digest")
    _user_in(db, ws, url=_URL_A1)
    _user_in(db, ws, url=_URL_A2)
    notifiers = daily._WorkspaceNotifiers(db)
    posts = _capture(monkeypatch)
    with caplog.at_level("INFO"):
        notifiers.for_workspace(ws).notify_digest(_digest())
    assert sorted(u for u, _ in posts) == [_URL_A1, _URL_A2]
    assert all("Synthetic card D" in t for _, t in posts)
    records = [r for r in caplog.records if r.getMessage().startswith("DIGEST")]
    assert len(records) == 1  # ONE record however many URLs


class _CountingConn:
    """A proxy over the test connection that counts every ``execute``."""

    def __init__(self, conn):
        self._conn = conn
        self.executes = 0

    def cursor(self, *a, **k):
        outer = self
        cur = self._conn.cursor(*a, **k)

        class _Cur:
            def __enter__(self):
                cur.__enter__()
                return self

            def __exit__(self, *exc):
                return cur.__exit__(*exc)

            def execute(self, *ea, **ek):
                outer.executes += 1
                return cur.execute(*ea, **ek)

            def __getattr__(self, name):
                return getattr(cur, name)

        return _Cur()

    def __getattr__(self, name):
        return getattr(self._conn, name)


def test_the_pass_start_read_is_one_query_then_a_pure_lookup(db):
    ws = new_workspace(db, "ws count")
    _user_in(db, ws, url=_URL_A1)
    counting = _CountingConn(db)
    notifiers = daily._WorkspaceNotifiers(counting)
    assert counting.executes == 1
    assert isinstance(notifiers.for_workspace(ws), SlackNotifier)
    assert isinstance(
        notifiers.for_workspace(uuid.uuid4()), LogNotifier
    )  # created mid-pass: log only
    assert counting.executes == 1


def test_a_failed_pass_start_read_leaves_every_workspace_log_only(db, monkeypatch, ops_issue_sink):
    monkeypatch.setenv("SLACK_WEBHOOK_URL", _ENV_URL)
    get_settings.cache_clear()
    ws = new_workspace(db, "ws fail")
    _user_in(db, ws, "super_admin", url=_URL_A1)

    def boom(conn):
        raise RuntimeError("the read failed")

    monkeypatch.setattr(user_meta_repo, "webhooks_by_workspace", boom)
    notifiers = daily._WorkspaceNotifiers(db)  # never raises
    assert isinstance(notifiers.for_workspace(ws), LogNotifier)
    assert notifiers.failure_hook(ws) is None  # the one report below covers its messages
    (rep,) = ops_issue_sink.reports
    assert (rep.kind, rep.subject) == ("message_not_sent", "Every workspace's Slack messages")
    assert "(RuntimeError)" in rep.message and "the read failed" not in rep.message


def test_each_workspace_records_an_unsent_message_by_its_own_channel(db, monkeypatch):
    monkeypatch.setenv("SLACK_WEBHOOK_URL", _ENV_URL)
    get_settings.cache_clear()
    own, env, none = (new_workspace(db, f"ws hook {n}") for n in ("own", "env", "none"))
    _user_in(db, own, url=_URL_A1)
    _user_in(db, env, "super_admin")
    _user_in(db, none)
    notifiers = daily._WorkspaceNotifiers(db)
    assert notifiers.failure_hook(own) is ops_issue.message_not_sent
    assert notifiers.failure_hook(env) is ops_issue.operator_slack_failed
    assert notifiers.failure_hook(none) is None  # nothing was due on Slack


def test_a_lost_armed_push_stays_on_record_after_the_digest_is_delivered(
    db, monkeypatch, ops_issue_sink
):
    """The user's last-delivery record keeps only the newest message; the issue log keeps the lost one, even
    when that record cannot be written."""
    ws = new_workspace(db, "ws lost push")
    uid = _user_in(db, ws, url=_URL_A1)
    notifier = daily._WorkspaceNotifiers(db).for_workspace(ws)
    _capture(monkeypatch, failing=(_URL_A1,))
    with monkeypatch.context() as m:
        m.setattr(user_meta_repo, "record_slack_delivery", lambda *a, **k: 1 / 0)
        notifier.notify(_armed())
    _capture(monkeypatch)
    notifier.notify_digest(_digest())
    assert _delivery(db, uid)["slack_last_delivered"] is True
    (rep,) = ops_issue_sink.reports
    assert (rep.kind, rep.subject, rep.message) == (
        "message_not_sent",
        "Armed push",
        "ConnectError",
    )


def test_a_push_the_notifier_could_not_take_is_recorded_only_where_one_was_due(ops_issue_sink):
    class _Broken(SlackNotifier):
        def notify(self, event):
            raise RuntimeError("Synthetic card")

    class _BrokenLog(LogNotifier):
        def notify(self, event):
            raise RuntimeError("Synthetic card")

    daily._send_transition(_BrokenLog(), _armed())
    assert ops_issue_sink.reports == []
    daily._send_transition(_Broken((_URL_A1,)), _armed())
    (rep,) = ops_issue_sink.reports
    assert (rep.subject, rep.message) == ("Armed push", "was not sent (RuntimeError)")


def test_an_explicit_override_answers_for_every_workspace(db):
    ws = new_workspace(db, "ws override")
    _user_in(db, ws, url=_URL_A1)
    sentinel = LogNotifier()
    notifiers = daily._WorkspaceNotifiers(db, sentinel)
    assert notifiers.for_workspace(ws) is sentinel
    assert notifiers.for_workspace(uuid.uuid4()) is sentinel


def test_a_failing_first_url_still_posts_to_the_second(db, monkeypatch):
    ws = new_workspace(db, "ws failing")
    _user_in(db, ws, url=_URL_A1)
    _user_in(db, ws, url=_URL_A2)
    notifiers = daily._WorkspaceNotifiers(db)
    posts = _capture(monkeypatch, failing={_URL_A1})
    notifiers.for_workspace(ws).notify_digest(_digest())  # never raises
    assert [u for u, _ in posts] == [_URL_A1, _URL_A2]


# --- the last-delivery record (migration 0239, docs/AUTH.md §Settings page) -------------------------------------


def _delivery(db, uid):
    with db.cursor() as cur:
        cur.execute(
            "SELECT slack_last_kind, slack_last_delivered, slack_last_detail, slack_last_attempt_at, "
            "slack_last_success_at FROM user_meta WHERE user_id = %s",
            (uid,),
        )
        row = cur.fetchone()
    db.commit()
    return None if row is None else dict(row)


def _meta_rows(db) -> int:
    with db.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM user_meta")
        n = cur.fetchone()["n"]
    db.commit()
    return n


def test_the_pass_records_each_users_armed_call_and_never_the_env_channel(
    db, security_id, monkeypatch
):
    monkeypatch.setenv("SLACK_WEBHOOK_URL", _ENV_URL)
    get_settings.cache_clear()
    _no_network(monkeypatch)
    ws_a = new_workspace(db, "ws rec a")
    ws_c = new_workspace(db, "ws rec c")
    a1 = _user_in(db, ws_a, url=_URL_A1)
    a2 = _user_in(db, ws_a, url=_URL_A2)
    off = _user_in(db, ws_a, url=_URL_OFF, disabled=True)
    admin = _user_in(db, ws_c, "super_admin")
    user_meta_repo.set_slack_webhook(
        db, admin, None
    )  # a row with no webhook: the env channel answers
    db.commit()
    _thesis_in(db, ws_a, "Synthetic card A", security_id)
    _thesis_in(db, ws_c, "Synthetic card C", security_id)
    daily.run_daily(db, asof=date(2026, 6, 5), allow_live=True)  # day 1: the prior
    monkeypatch.setattr(
        daily, "call_for_thesis", lambda conn, thid, asof, **k: _armed_card(thid, security_id, asof)
    )
    posts = _capture(monkeypatch, failing={_URL_A2})
    rows_before = _meta_rows(db)
    daily.run_daily(db, asof=_ASOF, allow_live=True)  # day 2: both arm
    assert {u for u, _ in posts} == {_URL_A1, _URL_A2, _ENV_URL}
    got_a1 = _delivery(db, a1)
    assert got_a1["slack_last_kind"] == "armed_call" and got_a1["slack_last_delivered"] is True
    assert got_a1["slack_last_detail"] == "http_200" and got_a1["slack_last_success_at"] is not None
    got_a2 = _delivery(db, a2)
    assert got_a2["slack_last_delivered"] is False
    assert got_a2["slack_last_detail"] == "connection_failed"
    assert got_a2["slack_last_success_at"] is None
    assert _delivery(db, off)["slack_last_kind"] is None  # a disabled user is never posted to
    assert _delivery(db, admin)["slack_last_kind"] is None  # the env channel is not their webhook
    assert _meta_rows(db) == rows_before  # updated in place: no row appended


def test_the_digest_is_recorded_as_the_digest(db, monkeypatch):
    ws = new_workspace(db, "ws rec digest")
    uid = _user_in(db, ws, url=_URL_A1)
    notifiers = daily._WorkspaceNotifiers(db)
    _capture(monkeypatch)
    notifiers.for_workspace(ws).notify_digest(_digest())
    got = _delivery(db, uid)
    assert got["slack_last_kind"] == "digest" and got["slack_last_delivered"] is True


def test_a_record_write_that_raises_costs_no_delivery_and_no_pass(db, security_id, monkeypatch):
    _no_network(monkeypatch)
    ws = new_workspace(db, "ws rec boom")
    uid = _user_in(db, ws, url=_URL_A1)
    _user_in(db, ws, url=_URL_A2)
    _thesis_in(db, ws, "Synthetic card R", security_id)
    daily.run_daily(db, asof=date(2026, 6, 5), allow_live=True)
    monkeypatch.setattr(
        daily, "call_for_thesis", lambda conn, thid, asof, **k: _armed_card(thid, security_id, asof)
    )

    def boom(*a, **k):
        raise RuntimeError("the record failed")

    monkeypatch.setattr(user_meta_repo, "record_slack_delivery", boom)
    posts = _capture(monkeypatch)
    out = daily.run_daily(db, asof=_ASOF, allow_live=True)  # never raises
    assert sorted(u for u, _ in posts) == [_URL_A1, _URL_A2]  # both still delivered
    assert all(r.error is None for r in out) and any(r.recorded for r in out)
    assert _delivery(db, uid)["slack_last_kind"] is None


def test_a_send_inside_an_open_transaction_is_left_unrecorded(db, monkeypatch):
    ws = new_workspace(db, "ws rec mid")
    uid = _user_in(db, ws, url=_URL_A1)
    notifiers = daily._WorkspaceNotifiers(db)
    posts = _capture(monkeypatch)
    with db.cursor() as cur:
        cur.execute("SELECT 1")  # a transaction is open (a thesis's record, say)
    notifiers.for_workspace(ws).notify_digest(_digest())
    assert [u for u, _ in posts] == [_URL_A1]  # delivered regardless
    assert db.info.transaction_status != 0  # nothing committed the caller's transaction
    db.rollback()
    assert _delivery(db, uid)["slack_last_kind"] is None
