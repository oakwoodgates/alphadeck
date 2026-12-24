"""Pin the exact requests the app sends to OpenAI's Responses API, and the provider's read of the answers.

Built the same way as ``test_openai_provider.py`` (whose helpers it reuses): a fake ``httpx`` records the timeout
given to ``httpx.Client(...)`` and the URL, headers and JSON body given to ``client.post(...)``. Each structured
case builds its client through the app's real factory in ``app.deps`` with every seam's model setting written
``openai-responses:pin-model`` and sends one forced ``draft_structured`` per tool constant in ``backend/llm``; the
research case runs the real tail-sweep on the research seam.

The expectations live in ``tests/fixtures/llm/openai_responses_payloads.json``. The bearer key is replaced there
by a placeholder after this test asserts it was sent; no real key is stored anywhere. A change to that file is a
change to what the app sends to the model API: make it on purpose, never to get this test to pass.
"""

from __future__ import annotations

import json
import logging
import os
import sys
import types
from pathlib import Path
from typing import Any

import pytest

from app import deps
from domain.settings import get_settings
from llm import LLMClient, LLMUnavailable
from llm.chain_decomposition import research_tail_sweep
from llm.flag_explanation import EXPLAIN_TOOL
from llm.providers.base import LLMTruncated
from llm.providers.openai_common import API_KEY_ENV, OpenAICompatError
from llm.providers.openai_responses import OpenAIResponsesProvider
from llm.seams import client_for
from tests.llm.test_openai_provider import (
    _DIAL_PREFIXES,
    _FAKE_KEY,
    _KEY_PLACEHOLDER,
    _SEAM_MODEL_ENV,
    _STRUCTURED_CASES,
    _TOOL,
    _Resp,
    _serialize,
    _structured,
)

GOLDEN = Path(__file__).resolve().parents[1] / "fixtures" / "llm" / "openai_responses_payloads.json"

_RESEARCH_TEXT = "Gamma Inc (GMMA): a supplier the found list misses."


def _function_call_answer(
    name: str, arguments: str, *, incomplete: bool = False, extra: list[dict] | None = None
) -> dict:
    return {
        "object": "response",
        "status": "incomplete" if incomplete else "completed",
        "incomplete_details": {"reason": "max_output_tokens"} if incomplete else None,
        "output": [
            *(extra or []),
            {
                "type": "function_call",
                "id": "fc_1",
                "call_id": "call_1",
                "name": name,
                "arguments": arguments,
                "status": "incomplete" if incomplete else "completed",
            },
        ],
    }


def _message(*texts: str) -> dict:
    return {
        "type": "message",
        "role": "assistant",
        "status": "completed",
        "content": [{"type": "output_text", "text": t, "annotations": []} for t in texts],
    }


def _research_answer(*items: dict) -> dict:
    return {"object": "response", "status": "completed", "output": list(items)}


def _fake_httpx(
    log: list[dict[str, Any]], answer: Any = None, status: int = 200
) -> types.ModuleType:
    """A stand-in ``httpx`` whose Client records each constructor and POST into ``log``. With no ``answer`` it
    echoes a forced function call whose arguments are ``{"echo": <tool name>}``, or, for a request that forces
    no function (research), a web search call and a message holding ``_RESEARCH_TEXT``."""

    class Client:
        def __init__(self, **kw: Any) -> None:
            log.append({"client": json.loads(json.dumps(kw))})

        def __enter__(self) -> Client:
            return self

        def __exit__(self, *_a: Any) -> bool:
            return False

        def post(self, url: str, *, headers: dict[str, str], json: Any) -> _Resp:  # noqa: A002
            import json as _json

            log[-1]["post"] = {
                "url": url,
                "headers": dict(headers),
                "json": _json.loads(_json.dumps(json)),
            }
            if answer is not None:
                return _Resp(answer, status)
            choice = json.get("tool_choice")
            if isinstance(choice, dict):
                name = choice["name"]
                return _Resp(_function_call_answer(name, _json.dumps({"echo": name})), status)
            search = {"type": "web_search_call", "id": "ws_1", "status": "completed"}
            return _Resp(_research_answer(search, _message(_RESEARCH_TEXT)), status)

    mod = types.ModuleType("httpx")
    mod.Client = Client  # type: ignore[attr-defined]
    return mod


def _set_env(monkeypatch: pytest.MonkeyPatch, overrides: dict[str, str]) -> None:
    # the key shares the ALPHADECK_LLM_ prefix with the dials; it is set by the caller and must survive this reset
    for name in [
        n for n in os.environ if n.upper().startswith(_DIAL_PREFIXES) and n != API_KEY_ENV
    ]:
        monkeypatch.delenv(name, raising=False)
    for name in _SEAM_MODEL_ENV:
        monkeypatch.setenv(name, "openai-responses:pin-model")
    for name, value in overrides.items():
        monkeypatch.setenv(name, value)
    get_settings.cache_clear()


@pytest.fixture(autouse=True)
def _fresh_settings():
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _sweep() -> Any:
    sweep = research_tail_sweep(deps.get_research_client(), "A narrative.", ["Acme", "Beta Corp"])
    return {"status": sweep.status, "synthesis": sweep.synthesis}


def _collect(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> list[dict]:
    log: list[dict[str, Any]] = []
    monkeypatch.setitem(sys.modules, "httpx", _fake_httpx(log))
    monkeypatch.setenv(API_KEY_ENV, _FAKE_KEY)
    caplog.set_level(logging.DEBUG)

    cases: list[tuple[str, dict[str, str], Any]] = [
        (name, {}, lambda f=factory, t=tool: _structured(f, t))
        for name, factory, tool in _STRUCTURED_CASES
    ]
    cases += [
        (
            "flag/explain with a base_url (trailing slash)",
            {"ALPHADECK_OPENAI_BASE_URL": "http://llm-proxy.test/v1/"},
            lambda: _structured(deps.get_llm_client, EXPLAIN_TOOL),
        ),
        (
            "flag/explain with reasoning effort high",
            {"ALPHADECK_OPENAI_REASONING_EFFORT": "high"},
            lambda: _structured(deps.get_llm_client, EXPLAIN_TOOL),
        ),
        ("research/tail_sweep", {}, _sweep),
        (
            "research/tail_sweep with reasoning effort low",
            {"ALPHADECK_OPENAI_REASONING_EFFORT": "low"},
            _sweep,
        ),
    ]

    recorded: list[dict[str, Any]] = []
    for name, env, call in cases:
        _set_env(monkeypatch, env)
        before = len(log)
        result = call()
        assert len(log) == before + 1, f"{name}: expected exactly one client and one request"
        entry = log[-1]
        post = entry["post"]
        assert post["headers"]["Authorization"] == f"Bearer {_FAKE_KEY}", name
        post["headers"]["Authorization"] = f"Bearer {_KEY_PLACEHOLDER}"
        recorded.append({"case": name, "client": entry["client"], "post": post, "returned": result})

    for rec in caplog.records:
        assert _FAKE_KEY not in rec.getMessage(), "the key reached a log line"
    return recorded


def test_requests_to_the_responses_api_match_the_golden(monkeypatch, caplog):
    recorded = _collect(monkeypatch, caplog)
    text = _serialize(recorded)
    assert _FAKE_KEY not in text
    assert text == GOLDEN.read_text(encoding="utf-8")


def _provider(**kw: Any) -> OpenAIResponsesProvider:
    return OpenAIResponsesProvider(api_key=_FAKE_KEY, timeout_s=5.0, **kw)


def _draft(p: OpenAIResponsesProvider) -> Any:
    return p.draft_structured(system="s", user="u", tool=_TOOL, model="m", max_tokens=10)


def _research(p: OpenAIResponsesProvider) -> Any:
    return p.research(system="s", user="u", max_searches=3, model="m", max_tokens=10)


def test_no_key_is_the_offline_gate_and_nothing_is_sent(monkeypatch):
    log: list[dict[str, Any]] = []
    monkeypatch.setitem(sys.modules, "httpx", _fake_httpx(log))
    monkeypatch.delenv(API_KEY_ENV, raising=False)
    client = LLMClient(allow_live=True, model="openai-responses:some-model")
    assert client.provider == "openai-responses" and client.api_key is None
    with pytest.raises(LLMUnavailable, match=API_KEY_ENV):
        client.draft_structured(system="s", user="u", tool=_TOOL)
    with pytest.raises(LLMUnavailable, match=API_KEY_ENV):
        client.research(system="s", user="u", max_searches=3)
    assert log == []


def test_live_disabled_gates_before_the_provider(monkeypatch):
    log: list[dict[str, Any]] = []
    monkeypatch.setitem(sys.modules, "httpx", _fake_httpx(log))
    client = LLMClient(allow_live=False, model="openai-responses:some-model", api_key=_FAKE_KEY)
    with pytest.raises(LLMUnavailable, match="allow_live"):
        client.draft_structured(system="s", user="u", tool=_TOOL)
    with pytest.raises(LLMUnavailable, match="allow_live"):
        client.research(system="s", user="u", max_searches=3)
    assert log == []


def test_the_parsed_arguments_come_back_as_a_dict(monkeypatch):
    log: list[dict[str, Any]] = []
    # a reasoning item ahead of the call, as a reasoning model returns
    answer = _function_call_answer("echo_tool", '{"x": "hello"}', extra=[{"type": "reasoning"}])
    monkeypatch.setitem(sys.modules, "httpx", _fake_httpx(log, answer))
    assert _draft(_provider()) == {"x": "hello"}


@pytest.mark.parametrize(
    "answer",
    [
        # no call at all: the model answered in text
        _research_answer(_message("hi")),
        # a call to some other function
        _function_call_answer("other_tool", '{"x": "y"}'),
        # arguments that are not JSON
        _function_call_answer("echo_tool", '{"x": "unterminated'),
        # JSON that is not an object
        _function_call_answer("echo_tool", '["x"]'),
        # no output
        {"status": "completed", "output": []},
        {"status": "completed"},
    ],
    ids=[
        "text-only",
        "other-function",
        "unparseable",
        "not-an-object",
        "empty-output",
        "no-output",
    ],
)
def test_no_usable_function_call_returns_none(monkeypatch, answer):
    log: list[dict[str, Any]] = []
    monkeypatch.setitem(sys.modules, "httpx", _fake_httpx(log, answer))
    assert _draft(_provider()) is None


@pytest.mark.parametrize("arguments", ['{"x": "SECRET unterminated', '["SECRET"]'])
def test_an_unreadable_answer_is_counted_under_its_seam_never_quoted(
    monkeypatch, ops_issue_sink, arguments
):
    answer = _function_call_answer("echo_tool", arguments)
    monkeypatch.setitem(sys.modules, "httpx", _fake_httpx([], answer))
    monkeypatch.setenv(API_KEY_ENV, "sk-test")
    client = client_for("purity", model_setting="openai-responses:gpt-x")
    assert client.draft_structured(system="s", user="u", tool=_TOOL) is None
    (rep,) = ops_issue_sink.reports
    assert (rep.kind, rep.subject, rep.message) == (
        "model_answer_unreadable",
        "purity",
        "the answer was not in the form asked for",
    )


def test_a_cut_off_output_raises_truncated_and_logs_the_warning(monkeypatch, caplog):
    log: list[dict[str, Any]] = []
    answer = _function_call_answer("echo_tool", '{"x": "trunc', incomplete=True)
    monkeypatch.setitem(sys.modules, "httpx", _fake_httpx(log, answer))
    with caplog.at_level(logging.WARNING, logger="alphadeck.llm"):
        with pytest.raises(LLMTruncated) as ei:
            _draft(_provider())
    assert ei.value.partial is None  # cut-off JSON does not parse: no partial
    hits = [
        r
        for r in caplog.records
        if r.name == "alphadeck.llm" and "hit max_tokens=10" in r.getMessage()
    ]
    assert len(hits) == 1 and "echo_tool" in hits[0].getMessage()


@pytest.mark.parametrize(
    "answer",
    [
        _function_call_answer("echo_tool", '{"x": "a"}'),
        # incomplete for another reason is not the token ceiling
        {
            "status": "incomplete",
            "incomplete_details": {"reason": "content_filter"},
            "output": [],
        },
    ],
    ids=["completed", "incomplete-other-reason"],
)
def test_no_truncation_warning_unless_the_ceiling_cut_it(monkeypatch, caplog, answer):
    log: list[dict[str, Any]] = []
    monkeypatch.setitem(sys.modules, "httpx", _fake_httpx(log, answer))
    with caplog.at_level(logging.WARNING, logger="alphadeck.llm"):
        _draft(_provider())
    assert not [r for r in caplog.records if "max_tokens" in r.getMessage()]


@pytest.mark.parametrize("call", [_draft, _research], ids=["draft", "research"])
def test_an_error_status_raises_once_without_the_key(monkeypatch, call):
    log: list[dict[str, Any]] = []
    answer = {"error": {"message": "Unsupported parameter"}}
    monkeypatch.setitem(sys.modules, "httpx", _fake_httpx(log, answer, status=400))
    with pytest.raises(OpenAICompatError, match="responses answered HTTP 400") as exc:
        call(_provider())
    assert _FAKE_KEY not in str(exc.value)
    assert len(log) == 1  # one request, no retry


def test_research_joins_the_output_text_parts_of_every_message(monkeypatch):
    log: list[dict[str, Any]] = []
    answer = _research_answer(
        {"type": "web_search_call", "id": "ws_1", "status": "completed"},
        _message("First part.", ""),
        {"type": "web_search_call", "id": "ws_2", "status": "completed"},
        {
            "type": "message",
            "content": [
                {"type": "refusal", "refusal": "not text"},
                {
                    "type": "output_text",
                    "text": "Second part.",
                    "annotations": [{"type": "url_citation", "url": "https://example.test/a"}],
                },
            ],
        },
    )
    monkeypatch.setitem(sys.modules, "httpx", _fake_httpx(log, answer))
    assert _research(_provider()) == "First part.\nSecond part."
    body = log[-1]["post"]["json"]
    assert body["tools"] == [{"type": "web_search"}] and body["max_tool_calls"] == 3


@pytest.mark.parametrize(
    "answer",
    [
        _research_answer({"type": "web_search_call", "id": "ws_1", "status": "completed"}),
        _research_answer(_message("   ")),
        {"status": "completed"},
    ],
    ids=["searches-only", "blank-text", "no-output"],
)
def test_research_with_no_text_returns_none(monkeypatch, answer):
    log: list[dict[str, Any]] = []
    monkeypatch.setitem(sys.modules, "httpx", _fake_httpx(log, answer))
    assert _research(_provider()) is None


@pytest.mark.parametrize("value", ["", "   "])
def test_an_empty_reasoning_effort_sends_no_field(monkeypatch, value):
    log: list[dict[str, Any]] = []
    monkeypatch.setitem(sys.modules, "httpx", _fake_httpx(log))
    monkeypatch.setenv("ALPHADECK_OPENAI_REASONING_EFFORT", value)
    get_settings.cache_clear()
    _draft(_provider())
    _research(_provider())
    assert all("reasoning" not in e["post"]["json"] for e in log)


def test_the_connection_dials_default_from_settings(monkeypatch):
    for name in ("ALPHADECK_OPENAI_BASE_URL", "ALPHADECK_OPENAI_REASONING_EFFORT"):
        monkeypatch.delenv(name, raising=False)
    get_settings.cache_clear()
    p = OpenAIResponsesProvider(timeout_s=1.0)
    assert p.base_url == "https://api.openai.com/v1"
    assert p.reasoning_effort is None
    assert p._url() == "https://api.openai.com/v1/responses"
    # an explicit "" is kept as given and falls back to the default URL at call time
    assert OpenAIResponsesProvider(timeout_s=1.0, base_url="")._url() == (
        "https://api.openai.com/v1/responses"
    )
