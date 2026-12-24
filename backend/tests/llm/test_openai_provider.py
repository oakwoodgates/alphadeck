"""Pin the exact requests the app sends to an OpenAI-compatible endpoint, and the provider's read of the answers.

A fake ``httpx`` module stands in for the network (no key, no network): it records the timeout given to
``httpx.Client(...)`` and the URL, headers and JSON body given to ``client.post(...)``. Each structured case
builds its client through the app's real factory in ``app.deps`` with every seam's model setting written
``openai:pin-model``, so the other dials are the seam's own Settings defaults, and sends one forced
``draft_structured`` per tool constant in ``backend/llm``.

The expectations live in ``tests/fixtures/llm/openai_provider_payloads.json``. The bearer key is replaced there by
a placeholder after this test asserts it was sent; no real key is stored anywhere. A change to that file is a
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
from app.llm_routing import seam_client
from domain.settings import get_settings
from llm import LLMClient, LLMUnavailable
from llm.blueprint import BLUEPRINT_TOOL, FILING_GROUND_TOOL
from llm.chain_decomposition import DECOMPOSE_TOOL, NARRATE_TOOL, research_tail_sweep
from llm.flag_explanation import EXPLAIN_TOOL
from llm.keyword_gen import KEYWORD_TOOL
from llm.providers.base import LLMTruncated, ToolSpec
from llm.providers.openai_compat import API_KEY_ENV, OpenAICompatError, OpenAICompatProvider
from llm.purity_estimate import PURITY_TOOL
from llm.seams import client_for
from tests.llm.test_provider_payloads import _STRUCTURED_CASES as _ANTHROPIC_CASES

GOLDEN = Path(__file__).resolve().parents[1] / "fixtures" / "llm" / "openai_provider_payloads.json"

_FAKE_KEY = "test-openai-key-not-real"
_KEY_PLACEHOLDER = "<the key under test>"

_SEAM_MODEL_ENV = (
    "ALPHADECK_LLM_MODEL",
    "ALPHADECK_LLM_DECOMPOSE_MODEL",
    "ALPHADECK_LLM_RESEARCH_MODEL",
    "ALPHADECK_LLM_KEYWORD_MODEL",
    "ALPHADECK_LLM_PURITY_MODEL",
)
_DIAL_PREFIXES = ("ALPHADECK_LLM_", "ALPHADECK_RESEARCH_", "ALPHADECK_OPENAI_")

_TOOL = ToolSpec(
    name="echo_tool",
    description="test tool",
    schema={"type": "object", "properties": {"x": {"type": "string"}}, "required": ["x"]},
)


class _Resp:
    def __init__(self, payload: Any, status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code
        self.text = json.dumps(payload)

    def json(self) -> Any:
        return self._payload


def _tool_call_answer(name: str, arguments: str, finish_reason: str = "tool_calls") -> dict:
    return {
        "choices": [
            {
                "index": 0,
                "finish_reason": finish_reason,
                "message": {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "call_1",
                            "type": "function",
                            "function": {"name": name, "arguments": arguments},
                        }
                    ],
                },
            }
        ]
    }


def _fake_httpx(
    log: list[dict[str, Any]], answer: Any = None, status: int = 200
) -> types.ModuleType:
    """A stand-in ``httpx`` whose Client records each constructor and POST into ``log``. With no ``answer`` it
    echoes a forced function call whose arguments are ``{"echo": <tool name>}``."""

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
            name = json["tool_choice"]["function"]["name"]
            return _Resp(_tool_call_answer(name, _json.dumps({"echo": name})), status)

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
        monkeypatch.setenv(name, "openai:pin-model")
    for name, value in overrides.items():
        monkeypatch.setenv(name, value)
    get_settings.cache_clear()


@pytest.fixture(autouse=True)
def _fresh_settings():
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


# Every tool constant in backend/llm, each on the seam that sends it.


def _keyword_client() -> Any:
    """The keyword seam's client (no route serves it; ``llm.qualify`` reaches it)."""
    return seam_client("keyword")


_STRUCTURED_CASES = [
    ("flag/explain", deps.get_llm_client, EXPLAIN_TOOL),
    ("decompose/organize", deps.get_decompose_client, DECOMPOSE_TOOL),
    ("decompose/narrate", deps.get_decompose_client, NARRATE_TOOL),
    ("decompose/blueprint", deps.get_decompose_client, BLUEPRINT_TOOL),
    ("decompose/filing_ground", deps.get_decompose_client, FILING_GROUND_TOOL),
    ("keyword/keywords", _keyword_client, KEYWORD_TOOL),
    ("purity/estimate", deps.get_purity_client, PURITY_TOOL),
]


def _structured(factory: Any, tool: ToolSpec) -> Any:
    return factory().draft_structured(system="SYSTEM TEXT", user="USER TEXT", tool=tool)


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
            "flag/explain with the max_tokens field",
            {"ALPHADECK_OPENAI_MAX_TOKENS_FIELD": "max_tokens"},
            lambda: _structured(deps.get_llm_client, EXPLAIN_TOOL),
        ),
        (
            "flag/explain with reasoning_effort none",
            {"ALPHADECK_OPENAI_REASONING_EFFORT": "none"},
            lambda: _structured(deps.get_llm_client, EXPLAIN_TOOL),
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

    # the research seam on this provider sends nothing and fails open
    _set_env(monkeypatch, {})
    before = len(log)
    sweep = research_tail_sweep(deps.get_research_client(), "A narrative.", ["Acme"])
    assert len(log) == before, "research must not reach the endpoint"
    recorded.append(
        {"case": "research/tail_sweep", "sent": False, "returned": {"status": sweep.status}}
    )

    for rec in caplog.records:
        assert _FAKE_KEY not in rec.getMessage(), "the key reached a log line"
    return recorded


def _serialize(recorded: list[dict[str, Any]]) -> str:
    return json.dumps(recorded, indent=2, ensure_ascii=False) + "\n"


def test_requests_to_an_openai_compatible_endpoint_match_the_golden(monkeypatch, caplog):
    recorded = _collect(monkeypatch, caplog)
    text = _serialize(recorded)
    assert _FAKE_KEY not in text
    assert text == GOLDEN.read_text(encoding="utf-8")


def test_the_openai_golden_covers_every_tool_constant():
    """The Anthropic pin's own guard proves its case list holds every ``*_TOOL`` constant; this one matches it."""
    assert {t.name for *_x, t in _STRUCTURED_CASES} == {
        t["name"] if isinstance(t, dict) else t.name for *_x, t in _ANTHROPIC_CASES
    }


def _provider(**kw: Any) -> OpenAICompatProvider:
    return OpenAICompatProvider(api_key=_FAKE_KEY, timeout_s=5.0, **kw)


def _draft(p: OpenAICompatProvider) -> Any:
    return p.draft_structured(system="s", user="u", tool=_TOOL, model="m", max_tokens=10)


def test_no_key_is_the_offline_gate_and_nothing_is_sent(monkeypatch):
    log: list[dict[str, Any]] = []
    monkeypatch.setitem(sys.modules, "httpx", _fake_httpx(log))
    monkeypatch.delenv(API_KEY_ENV, raising=False)
    client = LLMClient(allow_live=True, model="openai:some-model")
    assert client.provider == "openai" and client.api_key is None
    with pytest.raises(LLMUnavailable, match=API_KEY_ENV):
        client.draft_structured(system="s", user="u", tool=_TOOL)
    assert log == []


def test_live_disabled_gates_before_the_provider(monkeypatch):
    log: list[dict[str, Any]] = []
    monkeypatch.setitem(sys.modules, "httpx", _fake_httpx(log))
    client = LLMClient(allow_live=False, model="openai:some-model", api_key=_FAKE_KEY)
    with pytest.raises(LLMUnavailable, match="allow_live"):
        client.draft_structured(system="s", user="u", tool=_TOOL)
    assert log == []


def test_the_parsed_arguments_come_back_as_a_dict(monkeypatch):
    log: list[dict[str, Any]] = []
    answer = _tool_call_answer("echo_tool", '{"x": "hello"}')
    monkeypatch.setitem(sys.modules, "httpx", _fake_httpx(log, answer))
    assert _draft(_provider()) == {"x": "hello"}


@pytest.mark.parametrize(
    "answer",
    [
        # no tool call at all: the model answered in text
        {"choices": [{"finish_reason": "stop", "message": {"content": "hi", "tool_calls": None}}]},
        # a call to some other function
        _tool_call_answer("other_tool", '{"x": "y"}'),
        # arguments that are not JSON
        _tool_call_answer("echo_tool", '{"x": "unterminated'),
        # JSON that is not an object
        _tool_call_answer("echo_tool", '["x"]'),
        # no choices
        {"choices": []},
    ],
    ids=["text-only", "other-function", "unparseable", "not-an-object", "no-choices"],
)
def test_no_usable_tool_call_returns_none(monkeypatch, answer):
    log: list[dict[str, Any]] = []
    monkeypatch.setitem(sys.modules, "httpx", _fake_httpx(log, answer))
    assert _draft(_provider()) is None


@pytest.mark.parametrize("arguments", ['{"x": "SECRET unterminated', '["SECRET"]'])
def test_an_unreadable_answer_is_counted_under_its_seam_never_quoted(
    monkeypatch, ops_issue_sink, arguments
):
    answer = _tool_call_answer("echo_tool", arguments)
    monkeypatch.setitem(sys.modules, "httpx", _fake_httpx([], answer))
    monkeypatch.setenv(API_KEY_ENV, "sk-test")
    client = client_for("purity", model_setting="openai:gpt-x")
    assert client.draft_structured(system="s", user="u", tool=_TOOL) is None
    (rep,) = ops_issue_sink.reports
    assert (rep.kind, rep.subject, rep.message) == (
        "model_answer_unreadable",
        "purity",
        "the answer was not in the form asked for",
    )


def test_a_cut_off_output_raises_truncated_and_logs_the_warning(monkeypatch, caplog):
    log: list[dict[str, Any]] = []
    answer = _tool_call_answer("echo_tool", '{"x": "trunc', finish_reason="length")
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


def test_no_truncation_warning_on_a_normal_finish(monkeypatch, caplog):
    log: list[dict[str, Any]] = []
    monkeypatch.setitem(
        sys.modules, "httpx", _fake_httpx(log, _tool_call_answer("echo_tool", '{"x": "a"}'))
    )
    with caplog.at_level(logging.WARNING, logger="alphadeck.llm"):
        _draft(_provider())
    assert not [r for r in caplog.records if "max_tokens" in r.getMessage()]


def test_an_error_status_raises_without_the_key(monkeypatch):
    log: list[dict[str, Any]] = []
    answer = {"error": {"message": "Unsupported parameter: 'max_completion_tokens'"}}
    monkeypatch.setitem(sys.modules, "httpx", _fake_httpx(log, answer, status=400))
    with pytest.raises(OpenAICompatError, match="HTTP 400") as exc:
        _draft(_provider())
    assert _FAKE_KEY not in str(exc.value)
    assert len(log) == 1  # one request, no retry


def test_an_error_message_never_quotes_the_body(monkeypatch):
    """The seams log this message verbatim: it keeps the status and the error's type and code, never the body,
    which can echo the request (a user's thesis) or the start of the key."""
    log: list[dict[str, Any]] = []
    answer = {
        "error": {
            "message": "Incorrect API key provided: sk-abc123***. Narrative: a private thesis",
            "type": "invalid_request_error",
            "code": "invalid_api_key",
        }
    }
    monkeypatch.setitem(sys.modules, "httpx", _fake_httpx(log, answer, status=401))
    with pytest.raises(OpenAICompatError) as exc:
        _draft(_provider())
    msg = str(exc.value)
    assert (
        msg
        == "chat/completions answered HTTP 401 (type invalid_request_error, code invalid_api_key)"
    )
    assert "sk-abc" not in msg and "private thesis" not in msg


def test_an_error_type_that_is_not_an_identifier_is_dropped(monkeypatch):
    log: list[dict[str, Any]] = []
    answer = {"error": {"type": "echo of the request text", "code": None}}
    monkeypatch.setitem(sys.modules, "httpx", _fake_httpx(log, answer, status=400))
    with pytest.raises(OpenAICompatError) as exc:
        _draft(_provider())
    assert str(exc.value) == "chat/completions answered HTTP 400"


@pytest.mark.parametrize("value", ["", "   "])
def test_an_empty_reasoning_effort_sends_no_field(monkeypatch, value):
    """Compose passes "" when .env leaves it unset: that must read as not sent, never as an empty field."""
    log: list[dict[str, Any]] = []
    monkeypatch.setitem(sys.modules, "httpx", _fake_httpx(log))
    monkeypatch.setenv("ALPHADECK_OPENAI_REASONING_EFFORT", value)
    get_settings.cache_clear()
    _draft(_provider())
    assert "reasoning_effort" not in log[-1]["post"]["json"]


def test_a_set_reasoning_effort_is_sent_as_given(monkeypatch):
    log: list[dict[str, Any]] = []
    monkeypatch.setitem(sys.modules, "httpx", _fake_httpx(log))
    monkeypatch.setenv("ALPHADECK_OPENAI_REASONING_EFFORT", "low")
    get_settings.cache_clear()
    _draft(_provider())
    assert log[-1]["post"]["json"]["reasoning_effort"] == "low"


def test_research_raises_llm_unavailable_and_sends_nothing(monkeypatch):
    log: list[dict[str, Any]] = []
    monkeypatch.setitem(sys.modules, "httpx", _fake_httpx(log))
    with pytest.raises(LLMUnavailable, match="no web search"):
        _provider().research(system="s", user="u", max_searches=3, model="m", max_tokens=10)
    assert log == []


def test_the_connection_dials_default_from_settings(monkeypatch):
    for name in (
        "ALPHADECK_OPENAI_BASE_URL",
        "ALPHADECK_OPENAI_MAX_TOKENS_FIELD",
        "ALPHADECK_OPENAI_REASONING_EFFORT",
    ):
        monkeypatch.delenv(name, raising=False)
    get_settings.cache_clear()
    p = OpenAICompatProvider(timeout_s=1.0)
    assert p.base_url == "https://api.openai.com/v1"
    assert p.max_tokens_field == "max_completion_tokens"
    assert p.reasoning_effort is None
    # an explicit "" is kept as given and falls back to the default URL at call time
    assert OpenAICompatProvider(timeout_s=1.0, base_url="")._url() == (
        "https://api.openai.com/v1/chat/completions"
    )
