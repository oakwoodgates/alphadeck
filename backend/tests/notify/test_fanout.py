"""The per-user fan-out (docs/FEED_LOOP.md step 3): ``SlackNotifier(webhook_urls)``, ``notifier_for_workspace`` and
``post_text``.

No DB: the outbound ``httpx.post`` is patched and every call captured. Proven: N URLs -> N POSTs and ONE log
record; a failing first URL still posts to the second; ``SlackNotifier()`` posts to the env URL; the
``notifier_for_workspace`` matrix (urls / none + super admin + env / none + plain user / env unset); duplicates
collapse to one POST.
"""

from __future__ import annotations

import logging
from datetime import date
from uuid import uuid4

import httpx
import pytest

import notify
from domain.settings import get_settings
from notify import (
    LogNotifier,
    SlackNotifier,
    TransitionEvent,
    notifier_for_workspace,
    post_text,
)
from tests.notify.test_slack_notifier import _freeze

_ENV = "https://hooks.example.test/env-channel"
_U1 = "https://hooks.slack.com/services/TEST/U1/invented-for-tests"
_U2 = "https://hooks.slack.com/services/TEST/U2/invented-for-tests"
_U3 = "https://hooks.slack.com/services/TEST/U3/invented-for-tests"


@pytest.fixture(autouse=True)
def _clean_settings(monkeypatch):
    monkeypatch.delenv("SLACK_WEBHOOK_URL", raising=False)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _env(monkeypatch):
    monkeypatch.setenv("SLACK_WEBHOOK_URL", _ENV)
    get_settings.cache_clear()


def _capture(monkeypatch, *, failing=(), status=200):
    calls: list[str] = []

    def fake_post(url, **kw):
        calls.append(url)
        if url in failing:
            raise httpx.ConnectError(f"cannot reach {url}")
        return httpx.Response(status, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx, "post", fake_post)
    return calls


def _armed() -> TransitionEvent:
    return TransitionEvent(
        thesis_id=uuid4(),
        thesis_name="Synthetic card",
        asof=date(2026, 6, 5),
        from_state="warming",
        to_state="armed",
        from_verdict="watching",
        to_verdict="starter_entry",
    )


def test_n_urls_get_n_posts_and_one_log_record(monkeypatch, caplog):
    calls = _capture(monkeypatch)
    with caplog.at_level(logging.WARNING):
        SlackNotifier((_U1, _U2, _U3)).notify(_armed())
    assert calls == [_U1, _U2, _U3]
    assert sum("TRANSITION" in r.getMessage() for r in caplog.records) == 1


def test_a_failing_first_url_still_posts_to_the_second_and_never_logs_the_url(monkeypatch, caplog):
    calls = _capture(monkeypatch, failing={_U1})
    with caplog.at_level(logging.WARNING):
        SlackNotifier((_U1, _U2)).notify(_armed())  # never raises
    assert calls == [_U1, _U2]
    assert "destination 1 of 2" in caplog.text and _U1 not in caplog.text


def test_the_health_page_fans_out_too(monkeypatch):
    calls = _capture(monkeypatch, failing={_U1})
    SlackNotifier((_U1, _U2)).notify_health(_freeze())
    assert calls == [_U1, _U2]


def test_no_args_posts_to_the_env_url(monkeypatch):
    _env(monkeypatch)
    calls = _capture(monkeypatch)
    SlackNotifier().notify(_armed())
    assert calls == [_ENV]


def test_no_args_and_no_env_posts_nothing(monkeypatch):
    calls = _capture(monkeypatch)
    SlackNotifier().notify(_armed())
    assert calls == []


def test_given_urls_never_reach_the_env_url(monkeypatch):
    _env(monkeypatch)
    calls = _capture(monkeypatch)
    SlackNotifier((_U1,)).notify(_armed())
    assert calls == [_U1]


# --- notifier_for_workspace ------------------------------------------------------------------------------------


def test_urls_make_one_slack_notifier_over_all_of_them_deduplicated(monkeypatch):
    _env(monkeypatch)
    calls = _capture(monkeypatch)
    n = notifier_for_workspace([_U2, _U1, _U2], has_super_admin=True)
    assert isinstance(n, SlackNotifier)
    n.notify(_armed())
    assert calls == [_U1, _U2]  # sorted, each once; the env channel not added


def test_no_urls_a_super_admin_and_the_env_reach_the_env_channel(monkeypatch):
    _env(monkeypatch)
    calls = _capture(monkeypatch)
    n = notifier_for_workspace((), has_super_admin=True)
    assert isinstance(n, SlackNotifier)
    n.notify(_armed())
    assert calls == [_ENV]


def test_no_urls_and_a_plain_user_log_only(monkeypatch):
    _env(monkeypatch)
    assert isinstance(notifier_for_workspace((), has_super_admin=False), LogNotifier)


def test_no_urls_a_super_admin_and_no_env_log_only():
    assert isinstance(notifier_for_workspace((), has_super_admin=True), LogNotifier)


# --- post_text -------------------------------------------------------------------------------------------------


def test_post_text_reports_delivery_and_never_raises(monkeypatch):
    _capture(monkeypatch)
    assert post_text(_U1, "hi", timeout=1.0) == (True, "Slack answered 200")
    _capture(monkeypatch, status=404)
    assert post_text(_U1, "hi") == (False, "Slack answered 404")
    _capture(monkeypatch, failing={_U1})
    delivered, detail = post_text(_U1, "hi")
    assert delivered is False and detail == "could not reach Slack (ConnectError)"


# --- the one retry: a 429 or a 5xx, after Retry-After (capped) -------------------------------------------------


def _answers(monkeypatch, *responses):
    """``httpx.post`` answers each call with the next ``(status, headers)`` (or raises an exception given instead);
    returns the list of calls made."""
    calls: list[str] = []
    queue = list(responses)

    def fake_post(url, **kw):
        calls.append(url)
        nxt = queue.pop(0)
        if isinstance(nxt, BaseException):
            raise nxt
        status, headers = nxt
        return httpx.Response(status, headers=headers, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx, "post", fake_post)
    return calls


def _waits():
    waits: list[float] = []
    return waits, waits.append


def test_a_429_is_retried_once_after_retry_after(monkeypatch):
    calls = _answers(monkeypatch, (429, {"Retry-After": "3"}), (200, {}))
    waits, sleep = _waits()
    assert post_text(_U1, "hi", sleep=sleep) == (True, "Slack answered 200 (after one retry)")
    assert len(calls) == 2 and waits == [3.0]


@pytest.mark.parametrize("status", [500, 502, 503])
def test_a_5xx_is_retried_once_after_the_short_default(monkeypatch, status):
    calls = _answers(monkeypatch, (status, {}), (status, {}))
    waits, sleep = _waits()
    assert post_text(_U1, "hi", sleep=sleep) == (
        False,
        f"Slack answered {status} (after one retry)",
    )
    assert len(calls) == 2  # exactly one retry, never a second
    assert waits == [notify.RETRY_DEFAULT_WAIT_S]


def test_a_retry_after_past_the_cap_is_honored_by_not_retrying(monkeypatch):
    calls = _answers(monkeypatch, (429, {"Retry-After": "60"}))
    waits, sleep = _waits()
    assert post_text(_U1, "hi", sleep=sleep) == (False, "Slack answered 429")
    assert len(calls) == 1 and waits == []


def test_a_retry_after_that_is_not_a_number_waits_the_default(monkeypatch):
    _answers(monkeypatch, (429, {"Retry-After": "Wed, 21 Oct 2026 07:28:00 GMT"}), (200, {}))
    waits, sleep = _waits()
    assert post_text(_U1, "hi", sleep=sleep)[0] is True
    assert waits == [notify.RETRY_DEFAULT_WAIT_S]


@pytest.mark.parametrize("status", [400, 403, 404, 410])
def test_another_4xx_is_not_retried(monkeypatch, status):
    calls = _answers(monkeypatch, (status, {}))
    waits, sleep = _waits()
    assert post_text(_U1, "hi", sleep=sleep) == (False, f"Slack answered {status}")
    assert len(calls) == 1 and waits == []


@pytest.mark.parametrize(
    "exc", [httpx.ReadTimeout("slow"), httpx.ConnectError("refused")], ids=["timeout", "connect"]
)
def test_a_timeout_or_connect_failure_is_not_retried(monkeypatch, exc):
    calls = _answers(monkeypatch, exc)
    waits, sleep = _waits()
    delivered, detail = post_text(_U1, "hi", sleep=sleep)
    assert delivered is False and detail == f"could not reach Slack ({type(exc).__name__})"
    assert len(calls) == 1 and waits == []


def test_a_failed_retry_never_raises(monkeypatch):
    _answers(monkeypatch, (503, {}), httpx.ConnectError("refused"))
    waits, sleep = _waits()
    assert post_text(_U1, "hi", sleep=sleep) == (False, "could not reach Slack (ConnectError)")


def test_the_cap_bounds_the_wait():
    assert (
        notify.RETRY_AFTER_CAP_S <= 5.0 and notify.RETRY_DEFAULT_WAIT_S <= notify.RETRY_AFTER_CAP_S
    )
