"""The model check (``check_model`` on each provider and ``llm.providers.check_model``): one GET of a provider's models
listing, never a model call, and never a raise.

No key, no network. The Anthropic cases run the REAL installed SDK (``client.models.retrieve``) over a mock transport
(``httpx2.MockTransport``, the SDK's own HTTP client), so the request path and the SDK's error classes are the real
ones. The OpenAI cases replace ``httpx`` with a stand-in that records the GET and answers what each case needs.
``not_found`` is the only status that means the id is wrong; everything the check cannot settle is ``unverified``.
"""

from __future__ import annotations

import json
import sys
import types
from typing import Any

import pytest

from domain.settings import get_settings
from llm.providers import PROVIDERS, check_model
from llm.providers.anthropic import AnthropicProvider
from llm.providers.base import ModelCheck
from llm.providers.openai_common import API_KEY_ENV
from llm.providers.openai_compat import OpenAICompatProvider
from llm.providers.openai_responses import OpenAIResponsesProvider

_KEY = "sk-check-test-not-a-real-key"


@pytest.fixture(autouse=True)
def _fresh_settings(monkeypatch):
    monkeypatch.delenv("ALPHADECK_ANTHROPIC_BASE_URL", raising=False)
    monkeypatch.delenv("ALPHADECK_OPENAI_BASE_URL", raising=False)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


# --- Anthropic: the real SDK over a mock transport -----------------------------------------------------------------


def _anthropic_answering(monkeypatch, handler) -> list[dict[str, Any]]:
    """Route every ``anthropic.Anthropic(...)`` the provider builds through a mock transport running ``handler``;
    record each constructor's keywords and each request."""
    import anthropic
    import httpx2

    log: list[dict[str, Any]] = []
    real = anthropic._client.Anthropic  # the SDK class itself, even after an earlier patch

    def recording(req):
        log.append({"method": req.method, "url": str(req.url), "headers": dict(req.headers)})
        return handler(req)

    def build(**kw: Any):
        log.append({"client": {k: v for k, v in kw.items() if k != "api_key"}})
        return real(**kw, http_client=httpx2.Client(transport=httpx2.MockTransport(recording)))

    monkeypatch.setattr(anthropic, "Anthropic", build)
    return log


def _err(status: int, kind: str) -> Any:
    import httpx2

    return lambda _req: httpx2.Response(
        status, json={"type": "error", "error": {"type": kind, "message": "x"}}
    )


def test_anthropic_found_is_one_get_with_no_retry(monkeypatch):
    import httpx2

    log = _anthropic_answering(
        monkeypatch,
        lambda _r: httpx2.Response(
            200, json={"type": "model", "id": "claude-x", "display_name": "X"}
        ),
    )
    got = AnthropicProvider(api_key=_KEY, timeout_s=60).check_model("claude-x")
    assert got == ModelCheck("found", "anthropic has claude-x.")
    assert log[0]["client"] == {"timeout": 5.0, "max_retries": 0}
    requests = [e for e in log if "method" in e]
    assert len(requests) == 1
    assert requests[0]["method"] == "GET"
    assert requests[0]["url"] == "https://api.anthropic.com/v1/models/claude-x"


def test_anthropic_unknown_id_is_not_found(monkeypatch):
    log = _anthropic_answering(monkeypatch, _err(404, "not_found_error"))
    got = AnthropicProvider(api_key=_KEY, timeout_s=60).check_model("gpt-6.3-astra")
    assert got == ModelCheck("not_found", "anthropic has no model named gpt-6.3-astra.")
    assert len([e for e in log if "method" in e]) == 1  # a 404 is never retried


@pytest.mark.parametrize(
    ("status", "kind", "detail"),
    [
        (401, "authentication_error", "The provider answered HTTP 401."),
        (403, "permission_error", "The provider answered HTTP 403."),
        (500, "api_error", "The provider answered HTTP 500."),
        (529, "overloaded_error", "The provider answered HTTP 529."),
        # a 404 that is not the API's not-found answer (a proxy with no models route) settles nothing
        (404, "something_else", "The provider answered HTTP 404."),
    ],
)
def test_anthropic_other_answers_are_unverified(monkeypatch, status, kind, detail):
    log = _anthropic_answering(monkeypatch, _err(status, kind))
    got = AnthropicProvider(api_key=_KEY, timeout_s=60).check_model("claude-x")
    assert got == ModelCheck("unverified", detail)
    assert len([e for e in log if "method" in e]) == 1


def test_anthropic_timeout_and_transport_errors_are_unverified(monkeypatch):
    import httpx2

    def slow(req):
        raise httpx2.ReadTimeout("slow", request=req)

    _anthropic_answering(monkeypatch, slow)
    got = AnthropicProvider(api_key=_KEY, timeout_s=60).check_model("claude-x", timeout_s=2.5)
    assert got == ModelCheck("unverified", "The provider did not answer in 2.5 s.")

    def down(req):
        raise httpx2.ConnectError("refused", request=req)

    _anthropic_answering(monkeypatch, down)
    got = AnthropicProvider(api_key=_KEY, timeout_s=60).check_model("claude-x")
    assert got == ModelCheck("unverified", "The provider could not be reached.")


def test_anthropic_with_no_key_sends_nothing(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    log = _anthropic_answering(monkeypatch, _err(500, "api_error"))
    assert AnthropicProvider(timeout_s=60).check_model("claude-x") == ModelCheck(
        "unverified", "No key set for this provider."
    )
    assert log == []


def test_anthropic_respects_the_base_url(monkeypatch):
    import httpx2

    monkeypatch.setenv("ALPHADECK_ANTHROPIC_BASE_URL", "http://anthropic-proxy.test")
    get_settings.cache_clear()
    log = _anthropic_answering(monkeypatch, lambda _r: httpx2.Response(200, json={"id": "m"}))
    AnthropicProvider(api_key=_KEY, timeout_s=60).check_model("m")
    assert [e["url"] for e in log if "url" in e] == ["http://anthropic-proxy.test/v1/models/m"]


# --- OpenAI (both providers share one implementation) --------------------------------------------------------------


class _Resp:
    def __init__(self, status: int, payload: Any) -> None:
        self.status_code = status
        self._payload = payload
        self.text = payload if isinstance(payload, str) else json.dumps(payload)

    def json(self) -> Any:
        if isinstance(self._payload, str):
            raise ValueError("not JSON")
        return self._payload


def _fake_httpx(log: list[dict[str, Any]], answer: Any) -> types.ModuleType:
    """A stand-in ``httpx``: records each client and GET; ``answer`` is a ``_Resp`` or an exception to raise."""

    class HTTPError(Exception):
        pass

    class TimeoutException(HTTPError):
        pass

    class ConnectError(HTTPError):
        pass

    class Client:
        def __init__(self, **kw: Any) -> None:
            log.append({"client": kw})

        def __enter__(self) -> Client:
            return self

        def __exit__(self, *_a: Any) -> bool:
            return False

        def get(self, url: str, *, headers: dict[str, str]) -> _Resp:
            log[-1]["get"] = {"url": url, "headers": dict(headers)}
            a = answer(mod) if callable(answer) else answer
            if isinstance(a, BaseException):
                raise a
            return a

        def post(self, *_a: Any, **_k: Any) -> Any:
            raise AssertionError("the model check never POSTs (no model call)")

    mod = types.ModuleType("httpx")
    mod.Client = Client  # type: ignore[attr-defined]
    mod.HTTPError = HTTPError  # type: ignore[attr-defined]
    mod.TimeoutException = TimeoutException  # type: ignore[attr-defined]
    mod.ConnectError = ConnectError  # type: ignore[attr-defined]
    return mod


_OPENAI = [OpenAICompatProvider, OpenAIResponsesProvider]


def _openai(monkeypatch, answer: Any) -> list[dict[str, Any]]:
    log: list[dict[str, Any]] = []
    monkeypatch.setitem(sys.modules, "httpx", _fake_httpx(log, answer))
    return log


@pytest.mark.parametrize("cls", _OPENAI)
def test_openai_found_is_one_get(monkeypatch, cls):
    log = _openai(monkeypatch, _Resp(200, {"id": "gpt-x", "object": "model", "owned_by": "openai"}))
    got = cls(api_key=_KEY, timeout_s=60).check_model("gpt-x")
    assert got == ModelCheck("found", f"{cls.name} has gpt-x.")
    assert len(log) == 1
    assert log[0]["client"] == {"timeout": 5.0}
    assert log[0]["get"]["url"] == "https://api.openai.com/v1/models/gpt-x"
    assert log[0]["get"]["headers"] == {"Authorization": f"Bearer {_KEY}"}


@pytest.mark.parametrize("cls", _OPENAI)
def test_openai_model_not_found_is_not_found(monkeypatch, cls):
    body = {"error": {"message": "The model `nope` does not exist", "code": "model_not_found"}}
    _openai(monkeypatch, _Resp(404, body))
    got = cls(api_key=_KEY, timeout_s=60).check_model("nope")
    assert got == ModelCheck("not_found", f"{cls.name} has no model named nope.")


@pytest.mark.parametrize(
    ("answer", "detail"),
    [
        # an OpenAI-compatible server with no models route: a 404 that names no missing model settles nothing
        (_Resp(404, "404 page not found"), "This endpoint offers no model lookup (HTTP 404)."),
        (
            _Resp(404, {"error": {"code": "not_found"}}),
            "This endpoint offers no model lookup (HTTP 404).",
        ),
        # an auth error body can quote the key's start: it is never passed on
        (
            _Resp(401, {"error": {"message": f"Incorrect API key provided: {_KEY[:8]}***"}}),
            "The provider answered HTTP 401.",
        ),
        (_Resp(500, {"error": {"message": "boom"}}), "The provider answered HTTP 500."),
        (lambda m: m.TimeoutException("slow"), "The provider did not answer in 5 s."),
        (lambda m: m.ConnectError("refused"), "The provider could not be reached."),
        (lambda m: RuntimeError("odd"), "The check failed before the provider answered."),
    ],
)
def test_openai_other_answers_are_unverified(monkeypatch, answer, detail):
    log = _openai(monkeypatch, answer)
    got = OpenAICompatProvider(api_key=_KEY, timeout_s=60).check_model("gpt-x")
    assert got == ModelCheck("unverified", detail)
    assert _KEY[:8] not in got.detail
    assert len(log) == 1  # one request, no retry


def test_openai_with_no_key_sends_nothing(monkeypatch):
    monkeypatch.delenv(API_KEY_ENV, raising=False)
    log = _openai(monkeypatch, _Resp(200, {}))
    for cls in _OPENAI:
        assert cls(timeout_s=60).check_model("gpt-x") == ModelCheck(
            "unverified", "No key set for this provider."
        )
    assert log == []


def test_openai_respects_the_base_url_and_quotes_the_id(monkeypatch):
    monkeypatch.setenv("ALPHADECK_OPENAI_BASE_URL", "http://llm-proxy.test/v1/")
    get_settings.cache_clear()
    log = _openai(monkeypatch, _Resp(200, {}))
    OpenAICompatProvider(api_key=_KEY, timeout_s=60).check_model("org/model:ft x")
    assert log[0]["get"]["url"] == "http://llm-proxy.test/v1/models/org%2Fmodel:ft%20x"


# --- the registry-level check --------------------------------------------------------------------------------------


def test_the_registry_check_builds_the_provider_on_its_late_key(monkeypatch):
    monkeypatch.setenv(API_KEY_ENV, _KEY)
    log = _openai(monkeypatch, _Resp(200, {}))
    assert check_model("openai-responses", "gpt-x").status == "found"
    assert log[0]["get"]["headers"]["Authorization"] == f"Bearer {_KEY}"


def test_a_provider_without_a_check_is_unverified(monkeypatch):
    class Plain:
        name = "plain"

        def __init__(self, **_dials: Any) -> None:
            self.api_key = "k"

    monkeypatch.setitem(PROVIDERS, "plain", Plain)
    assert check_model("plain", "m") == ModelCheck(
        "unverified", "This provider has no model check."
    )


def test_a_check_that_raises_or_an_unknown_provider_is_unverified(monkeypatch):
    class Raising:
        name = "raising"

        def __init__(self, **_dials: Any) -> None:
            self.api_key = "k"

        def check_model(self, model: str, *, timeout_s: float) -> ModelCheck:
            raise RuntimeError("bug")

    monkeypatch.setitem(PROVIDERS, "raising", Raising)
    assert check_model("raising", "m").status == "unverified"
    assert check_model("never-registered", "m").status == "unverified"
