"""The failure hook (``notify.FailureHook``): a message due on Slack that did not go reaches the steward's issue
log (``db.ops_issue``), named by its kind and a reason.

No DB: ``httpx.post`` is patched and the autouse ``ops_issue_sink`` records reports in memory. Proven: the hook is
called once per finally failed post, unwritable text or unreadable webhook, never with the URL, the text or the
event's label; it rides on the env channel and on users' own webhooks; ``notify.page`` keeps its own; a hook that
raises costs no delivery; the editions jobs wire it.
"""

from __future__ import annotations

import subprocess
import sys
from dataclasses import replace
from datetime import date
from pathlib import Path
from uuid import uuid4

import httpx
import pytest

import notify
from db import ops_issue
from domain.settings import get_settings
from notify import (
    ARMED_PUSH,
    CRASH_PAGE,
    DIGEST,
    EDITION_LINE,
    HEALTH_PAGE,
    MESSAGES,
    SPAC_PAGE,
    ArmedName,
    Delivery,
    DigestEvent,
    DigestThesis,
    EditionCutEvent,
    SlackNotifier,
    SpacStatusEvent,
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


def _into(seen: list):
    return lambda message, reason: seen.append((message, reason))


class _Silent:
    """A log sink that writes nothing, so a broken formatter fails only the Slack text."""

    def __getattr__(self, name):
        return lambda event: None


def _spac() -> SpacStatusEvent:
    return SpacStatusEvent(
        cik="0000000001",
        company_name="Example Acquisition Corp",
        ticker=None,
        accession="0000000001-26-000001",
        filed=date(2026, 6, 10),
        matches=(),
        url=None,
    )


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
    assert kwargs == {} and args == (ARMED_PUSH, phrase)
    received = " ".join(args)
    # what the hook RECEIVED: never the URL's host, the text, the thesis name or the event label
    event = _armed()
    for leaked in ("example.test", "hooks", "https:", event.thesis_name, event.label):
        assert leaked not in received, leaked


def test_a_delivered_post_calls_no_hook(monkeypatch):
    _answer(monkeypatch, 200)
    seen: list = []
    hook = _into(seen)
    get_notifier(on_failure=hook).notify(_armed())
    get_notifier(on_failure=hook).notify_health(_freeze())
    assert seen == []


def test_the_issue_log_gets_one_operator_slack_failed_report(monkeypatch, ops_issue_sink):
    _answer(monkeypatch, 404)
    get_notifier(on_failure=ops_issue.operator_slack_failed).notify_health(_freeze())
    (rep,) = ops_issue_sink.reports
    assert (rep.kind, rep.subject, rep.message) == (
        "operator_slack_failed",
        HEALTH_PAGE,
        "HTTP 404",
    )
    assert rep.user_id is None and rep.security_id is None


@pytest.mark.parametrize("urls, posted", [((_U1,), _U1), ((), _ENV)], ids=["users", "env"])
def test_the_workspace_factory_wires_it_on_both_channels(monkeypatch, urls, posted):
    calls = _answer(monkeypatch, 404)
    seen: list = []
    notifier_for_workspace(urls, has_super_admin=True, on_failure=_into(seen)).notify(_armed())
    assert calls == [posted]  # a 404 is not retried
    assert seen == [(ARMED_PUSH, "HTTP 404")]


def test_every_failed_destination_is_counted_and_the_good_one_is_not(monkeypatch, ops_issue_sink):
    good = f"{_U1}-good"

    def fake_post(url, **kw):
        return httpx.Response(200 if url == good else 404, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx, "post", fake_post)
    SlackNotifier((_U1, good, f"{_U1}-b"), on_failure=ops_issue.message_not_sent).notify(_armed())
    reps = ops_issue_sink.reports
    assert [(r.kind, r.subject, r.message) for r in reps] == [
        ("message_not_sent", ARMED_PUSH, "HTTP 404")
    ] * 2
    assert len({r.dedupe_key for r in reps}) == 1


_DIGEST = DigestEvent(
    asof=date(2026, 6, 10),
    theses=(DigestThesis(uuid4(), "Secret card", (ArmedName("DEVCO"),)),),
)


@pytest.mark.parametrize(
    "formatter, send, message",
    [
        ("_format", lambda n: n.notify(_armed()), ARMED_PUSH),
        ("_format_digest", lambda n: n.notify_digest(_DIGEST), DIGEST),
        ("_format_spac", lambda n: n.notify_spac_status(_spac()), SPAC_PAGE),
    ],
    ids=["armed", "digest", "spac"],
)
def test_a_message_whose_text_cannot_be_built_is_recorded_and_not_posted(
    monkeypatch, formatter, send, message
):
    calls = _answer(monkeypatch, 200)

    def boom(event):
        raise KeyError("Secret card")

    monkeypatch.setattr(SlackNotifier, formatter, staticmethod(boom))
    seen: list = []
    send(SlackNotifier(on_failure=_into(seen)))
    assert calls == []
    assert seen == [(message, "could not be written (KeyError)")]


@pytest.mark.parametrize(
    "send, message",
    [
        (lambda n: n.notify_health(_freeze()), HEALTH_PAGE),
        (lambda n: n.notify_health(replace(_freeze(), crashed="RuntimeError: x")), CRASH_PAGE),
        (lambda n: n.notify_edition(EditionCutEvent(2, 1, "E2", 3)), EDITION_LINE),
    ],
    ids=["health", "crash", "edition"],
)
def test_a_page_whose_text_cannot_be_built_is_recorded(monkeypatch, send, message):
    calls = _answer(monkeypatch, 200)
    seen: list = []
    n = SlackNotifier(on_failure=_into(seen))
    monkeypatch.setattr(n, "_log_sink", _Silent())

    def boom(*a, **k):
        raise ValueError("bad text")

    monkeypatch.setattr(notify, "one_line", boom)
    send(n)
    assert calls == []
    assert seen == [(message, "could not be written (ValueError)")]


def test_an_unreadable_webhook_setting_is_recorded(monkeypatch):
    seen: list = []
    n = SlackNotifier(on_failure=_into(seen))

    def boom():
        raise ValueError("settings")

    monkeypatch.setattr(n, "_urls", boom)
    n.notify(_armed())
    assert seen == [(ARMED_PUSH, "no webhook could be read (ValueError)")]


@pytest.mark.parametrize(
    "answer, reason",
    [(200, "went out without its company names (OperationalError)"), (404, "HTTP 404")],
    ids=["sent-without-names", "not-sent"],
)
def test_a_push_without_its_names_is_recorded_only_when_it_went(monkeypatch, answer, reason):
    _answer(monkeypatch, answer)
    seen: list = []
    event = replace(_armed(), armed=(), names_fault="OperationalError")
    SlackNotifier(on_failure=_into(seen)).notify(event)
    assert seen == [(ARMED_PUSH, reason)]


def test_the_issue_log_knows_every_message_and_keeps_no_other_subject(ops_issue_sink):
    assert ops_issue.MESSAGES == MESSAGES
    ops_issue.message_not_sent("Secret card", "HTTP 404")
    (rep,) = ops_issue_sink.reports
    assert rep.subject is None


def test_no_hook_by_default(monkeypatch, ops_issue_sink):
    _answer(monkeypatch, 404)
    get_notifier().notify(_armed())
    SlackNotifier().notify(_armed())
    assert ops_issue_sink.reports == []


def test_a_hook_that_raises_costs_no_delivery_and_never_raises(monkeypatch):
    calls = _answer(monkeypatch, 404)

    def boom(message, reason):
        raise RuntimeError("the hook failed")

    n = get_notifier(on_failure=boom)
    n.notify(_armed())  # never raises
    n.notify_health(_freeze())
    assert calls == [_ENV, _ENV]


def test_the_page_cli_reports_nothing_to_the_issue_log(monkeypatch, ops_issue_sink):
    """``notify.page`` needs no database: its record is its exit code (``test_page``)."""
    from notify import page

    _answer(monkeypatch, 404)
    page.send_page(None, "a reason")
    assert ops_issue_sink.reports == []
    src = (_BACKEND / "notify" / "page.py").read_text(encoding="utf-8")
    assert "ops_issue" not in src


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
