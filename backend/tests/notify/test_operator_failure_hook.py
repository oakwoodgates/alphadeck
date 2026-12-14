"""The operator channel's failure hook (``notify.FailureHook``): a post to the ENV Slack webhook that finally failed
reaches the steward's issue log (``db.ops_issue.operator_slack_failed``), and nothing else does.

No DB: ``httpx.post`` is patched and the autouse ``ops_issue_sink`` records reports in memory. Proven: the hook is
called once per finally failed post with one fixed phrase ("HTTP 404" or a class name), never with the URL, the
text or the event's label; it rides only on the env notifier (never a user's own webhook, never ``notify.page``);
a hook that raises costs no delivery; the editions jobs wire it.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import httpx
import pytest

from db import ops_issue
from domain.settings import get_settings
from notify import (
    Delivery,
    SlackNotifier,
    failure_phrase,
    get_notifier,
    notifier_for_workspace,
)
from tests.notify.test_fanout import _armed
from tests.notify.test_slack_notifier import _freeze

_BACKEND = Path(__file__).resolve().parents[2]
_ENV = "https://hooks.example.test/env-channel"
_U1 = "https://hooks.slack.com/services/T000/B000/XXXX"


@pytest.fixture(autouse=True)
def _env_webhook(monkeypatch):
    monkeypatch.setenv("SLACK_WEBHOOK_URL", _ENV)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _answer(monkeypatch, answer):
    calls: list[str] = []

    def fake_post(url, **kw):
        calls.append(url)
        if isinstance(answer, BaseException):
            raise answer
        return httpx.Response(answer, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx, "post", fake_post)
    return calls


@pytest.mark.parametrize(
    "outcome, phrase",
    [
        (Delivery(False, "Slack answered 404", "http_404"), "HTTP 404"),
        (Delivery(False, "Slack answered 503 (after one retry)", "http_503"), "HTTP 503"),
        (
            Delivery(
                False, "could not reach Slack (ConnectError)", "connection_failed", "ConnectError"
            ),
            "ConnectError",
        ),
        (Delivery(False, "x", "timeout"), "timeout"),
    ],
)
def test_the_phrase_is_a_status_or_a_class_name(outcome, phrase):
    assert failure_phrase(outcome) == phrase


@pytest.mark.parametrize(
    "answer, phrase",
    [
        (404, "HTTP 404"),
        (503, "HTTP 503"),
        (httpx.ConnectError(f"refused {_ENV}"), "ConnectError"),
        (httpx.ReadTimeout(f"slow {_ENV}"), "ReadTimeout"),
    ],
    ids=["404", "503-after-retry", "connect", "timeout"],
)
def test_a_failed_env_post_calls_the_hook_once_with_the_phrase_only(monkeypatch, answer, phrase):
    _answer(monkeypatch, answer)
    seen: list[tuple] = []
    get_notifier(on_failure=lambda *a, **k: seen.append((a, k))).notify(_armed())
    (call,) = seen
    args, kwargs = call
    assert kwargs == {} and len(args) == 1
    (received,) = args
    assert received == phrase
    # what the hook RECEIVED: never the URL's host, the text, the thesis name or the event label
    event = _armed()
    for leaked in ("example.test", "hooks", "http", event.thesis_name, event.label):
        assert leaked not in received, leaked


def test_a_delivered_post_calls_no_hook(monkeypatch):
    _answer(monkeypatch, 200)
    seen: list = []
    get_notifier(on_failure=seen.append).notify(_armed())
    get_notifier(on_failure=seen.append).notify_health(_freeze())
    assert seen == []


def test_the_issue_log_gets_one_operator_slack_failed_report(monkeypatch, ops_issue_sink):
    _answer(monkeypatch, 404)
    get_notifier(on_failure=ops_issue.operator_slack_failed).notify_health(_freeze())
    (rep,) = ops_issue_sink.reports
    assert (rep.kind, rep.subject, rep.message) == ("operator_slack_failed", None, "HTTP 404")
    assert rep.user_id is None and rep.security_id is None


def test_the_hook_never_rides_a_users_own_webhook(monkeypatch):
    _answer(monkeypatch, 404)
    seen: list = []
    SlackNotifier((_U1,), on_failure=seen.append).notify(_armed())
    notifier_for_workspace((_U1,), has_super_admin=True, on_failure=seen.append).notify(_armed())
    assert seen == []


def test_the_workspace_factory_wires_it_only_on_the_env_channel(monkeypatch):
    calls = _answer(monkeypatch, 404)
    seen: list = []
    notifier_for_workspace((), has_super_admin=True, on_failure=seen.append).notify(_armed())
    assert calls == [_ENV]  # a 404 is not retried
    assert seen == ["HTTP 404"]


def test_no_hook_by_default(monkeypatch, ops_issue_sink):
    _answer(monkeypatch, 404)
    get_notifier().notify(_armed())
    SlackNotifier().notify(_armed())
    assert ops_issue_sink.reports == []


def test_a_hook_that_raises_costs_no_delivery_and_never_raises(monkeypatch):
    calls = _answer(monkeypatch, 404)

    def boom(phrase):
        raise RuntimeError("the hook failed")

    n = get_notifier(on_failure=boom)
    n.notify(_armed())  # never raises
    n.notify_health(_freeze())
    assert calls == [_ENV, _ENV]


def test_the_page_cli_wires_no_hook_and_reports_nothing(monkeypatch, ops_issue_sink):
    """``notify.page`` (the crash alert) builds its notifier with no hook: a failed page reports nothing."""
    from notify import page

    _answer(monkeypatch, 404)
    page.send_page(None, "a reason")
    assert ops_issue_sink.reports == []
    src = (_BACKEND / "notify" / "page.py").read_text(encoding="utf-8")
    assert "on_failure" not in src and "ops_issue" not in src


def test_the_editions_jobs_wire_the_issue_log_hook():
    for rel in ("editions/cut.py", "editions/nightly.py"):
        src = (_BACKEND / rel).read_text(encoding="utf-8")
        assert "get_notifier(on_failure=ops_issue.operator_slack_failed)" in src, rel


def test_notify_still_imports_no_database_module():
    probe = (
        "import sys, notify\n"
        "bad = sorted(m for m in sys.modules if m == 'db' or m.startswith(('db.', 'psycopg')))\n"
        "print(bad)\n"
        "sys.exit(1 if bad else 0)\n"
    )
    r = subprocess.run(
        [sys.executable, "-c", probe], cwd=_BACKEND, capture_output=True, text=True, timeout=60
    )
    assert r.returncode == 0, r.stdout + r.stderr
