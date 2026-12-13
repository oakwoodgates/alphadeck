"""The last-delivery seam (docs/AUTH.md §Settings page, migration 0239): ``deliver``'s machine-safe ``code`` and the
``SlackNotifier`` recorder.

No DB: the outbound ``httpx.post`` is patched. Proven: each outcome's code is a fixed class (``http_<status>``,
``timeout``, ``connection_failed``, ``error``) that never holds the URL; the recorder fires once per user URL for an
armed call and the digest, never for the SPAC page, the health page, the editions line or the env channel; a
recorder that raises costs no delivery.
"""

from __future__ import annotations

from datetime import date
from uuid import uuid4

import httpx
import pytest

from domain.settings import get_settings
from notify import (
    ArmedName,
    DigestEvent,
    DigestThesis,
    EditionCutEvent,
    SlackNotifier,
    deliver,
    notifier_for_workspace,
)
from tests.notify.test_fanout import _armed
from tests.notify.test_slack_notifier import _freeze

_ENV = "https://hooks.example.test/env-channel"
_U1 = "https://hooks.slack.com/services/T000/B000/XXXX"
_U2 = "https://hooks.slack.com/services/T000/B001/XXXX"


@pytest.fixture(autouse=True)
def _clean_settings(monkeypatch):
    monkeypatch.delenv("SLACK_WEBHOOK_URL", raising=False)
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
    "answer, delivered, code",
    [
        (200, True, "http_200"),
        (404, False, "http_404"),
        (403, False, "http_403"),
        (410, False, "http_410"),
        (429, False, "http_429"),
        (503, False, "http_503"),
        (httpx.ReadTimeout(f"slow {_U1}"), False, "timeout"),
        (httpx.ConnectError(f"refused {_U1}"), False, "connection_failed"),
        (RuntimeError(f"odd {_U1}"), False, "error"),
    ],
    ids=["200", "404", "403", "410", "429", "503", "timeout", "connect", "other"],
)
def test_deliver_codes_are_a_fixed_class_never_the_url(monkeypatch, answer, delivered, code):
    _answer(monkeypatch, answer)
    out = deliver(_U1, "hi", sleep=lambda s: None)
    assert out.delivered is delivered and out.code == code
    assert "hooks.slack.com" not in out.code and "hooks.slack.com" not in out.detail


def _recording(urls=(_U1, _U2), recorder=None):
    seen: list[tuple[str, str, bool, str]] = []

    def rec(url, kind, outcome):
        seen.append((url, kind, outcome.delivered, outcome.code))

    n = notifier_for_workspace(urls, has_super_admin=False, recorder=recorder or rec)
    return n, seen


def _digest() -> DigestEvent:
    return DigestEvent(
        asof=date(2026, 6, 5),
        theses=(
            DigestThesis(
                thesis_id=uuid4(),
                thesis_name="Synthetic card",
                names=(ArmedName("DEVCO", ("insider",)),),
            ),
        ),
    )


def test_an_armed_call_and_the_digest_are_recorded_once_per_url(monkeypatch):
    _answer(monkeypatch, 200)
    n, seen = _recording()
    n.notify(_armed())
    n.notify_digest(_digest())
    assert seen == [
        (_U1, "armed_call", True, "http_200"),
        (_U2, "armed_call", True, "http_200"),
        (_U1, "digest", True, "http_200"),
        (_U2, "digest", True, "http_200"),
    ]


def test_the_health_page_and_the_editions_line_are_never_recorded(monkeypatch):
    calls = _answer(monkeypatch, 200)
    n, seen = _recording()
    n.notify_health(_freeze())
    n.notify_edition(
        EditionCutEvent(number=2, previous=1, edition_label="E2", company_nights_changed=3)
    )
    assert len(calls) == 4 and seen == []


def test_the_env_channel_is_never_recorded(monkeypatch):
    monkeypatch.setenv("SLACK_WEBHOOK_URL", _ENV)
    get_settings.cache_clear()
    calls = _answer(monkeypatch, 200)
    seen: list = []
    n = notifier_for_workspace((), has_super_admin=True, recorder=lambda *a: seen.append(a))
    n.notify(_armed())
    assert calls == [_ENV] and seen == []
    SlackNotifier(recorder=lambda *a: seen.append(a)).notify(
        _armed()
    )  # the env notifier: no recorder
    assert seen == []


def test_a_recorder_that_raises_costs_no_delivery(monkeypatch):
    calls = _answer(monkeypatch, 200)

    def boom(url, kind, outcome):
        raise RuntimeError("the record failed")

    n, _ = _recording(recorder=boom)
    n.notify(_armed())  # never raises
    assert calls == [_U1, _U2]


def test_a_failed_post_is_recorded_with_its_class(monkeypatch):
    _answer(monkeypatch, 404)
    n, seen = _recording(urls=(_U1,))
    n.notify(_armed())
    assert seen == [(_U1, "armed_call", False, "http_404")]
