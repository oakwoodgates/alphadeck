"""The LLMClient truncation guard — a forced tool call cut off at max_tokens must warn LOUD (#9), never return a
silently-empty tool input as if the model produced nothing. Stubs the SDK response (no key / network).
"""

from __future__ import annotations

import logging

import pytest

from llm.client import LLMClient, ToolSpec
from llm.providers.base import LLMTruncated

_TOOL = ToolSpec(name="draft_value_chain", description="", schema={})


class _Block:
    def __init__(
        self,
        *,
        type: str,
        name: str | None = None,
        input: dict | None = None,
        text: str | None = None,
    ) -> None:
        self.type = type
        self.name = name
        self.input = input
        self.text = text


class _Resp:
    def __init__(self, stop_reason: str, content: list[_Block]) -> None:
        self.stop_reason = stop_reason
        self.content = content


class _FakeStream:
    """Mimics the SDK's messages.stream(...) context manager — draft_structured STREAMS now (long generations
    get server-dropped non-streaming); get_final_message() returns the accumulated Message."""

    def __init__(self, resp: _Resp) -> None:
        self._resp = resp

    def __enter__(self):
        return self

    def __exit__(self, *_a):
        return False

    def get_final_message(self):
        return self._resp


class _FakeMessages:
    def __init__(self, resp: _Resp) -> None:
        self._resp = resp

    def stream(self, **_kw):
        return _FakeStream(self._resp)


class _FakeAnthropic:
    def __init__(self, resp: _Resp) -> None:
        self.messages = _FakeMessages(resp)


def _client_returning(resp: _Resp) -> LLMClient:
    c = LLMClient(allow_live=True, api_key="x")
    c._provider._live_client = lambda: _FakeAnthropic(resp)  # bypass the real SDK (no key/network)
    return c


def test_draft_structured_raises_truncated_on_max_tokens(caplog):
    # the real failure: a truncated forced tool call returns an EMPTY input {}. It used to come back as if complete;
    # now it is a typed signal (LLMTruncated) the caller must decide on, and still LOUD in the log (#9)
    resp = _Resp("max_tokens", [_Block(type="tool_use", name="draft_value_chain", input={})])
    with caplog.at_level(logging.WARNING, logger="alphadeck.llm"):
        with pytest.raises(LLMTruncated) as ei:
            _client_returning(resp).draft_structured(system="s", user="u", tool=_TOOL)
    assert ei.value.partial is None  # an empty input is no partial
    assert any(
        "hit max_tokens" in r.getMessage() and "draft_value_chain" in r.getMessage()
        for r in caplog.records
    )


def test_draft_structured_truncation_carries_the_partial_input():
    resp = _Resp(
        "max_tokens", [_Block(type="tool_use", name="draft_value_chain", input={"segments": [1]})]
    )
    with pytest.raises(LLMTruncated) as ei:
        _client_returning(resp).draft_structured(system="s", user="u", tool=_TOOL)
    assert ei.value.partial == {"segments": [1]}


def test_a_context_window_stop_is_treated_as_truncated(caplog):
    resp = _Resp(
        "model_context_window_exceeded",
        [_Block(type="tool_use", name="draft_value_chain", input={"a": 1})],
    )
    with caplog.at_level(logging.WARNING, logger="alphadeck.llm"):
        with pytest.raises(LLMTruncated) as ei:
            _client_returning(resp).draft_structured(system="s", user="u", tool=_TOOL)
    assert ei.value.partial == {"a": 1}
    assert any("model_context_window_exceeded" in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize("stop", ["end_turn", "tool_use", "stop_sequence"])
def test_complete_stop_reasons_return_the_input(stop):
    resp = _Resp(stop, [_Block(type="tool_use", name="draft_value_chain", input={"a": 1})])
    assert _client_returning(resp).draft_structured(system="s", user="u", tool=_TOOL) == {"a": 1}


def test_pause_turn_is_treated_as_truncated(caplog):
    """No continuation loop is built: a paused turn is a cut-off answer, never a complete one."""
    resp = _Resp("pause_turn", [_Block(type="tool_use", name="draft_value_chain", input={"a": 1})])
    with caplog.at_level(logging.WARNING, logger="alphadeck.llm"):
        with pytest.raises(LLMTruncated) as ei:
            _client_returning(resp).draft_structured(system="s", user="u", tool=_TOOL)
    assert ei.value.partial == {"a": 1}
    assert any("pause_turn" in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize("stop", ["max_tokens", "pause_turn", "model_context_window_exceeded"])
def test_research_raises_truncated_with_the_text_so_far(stop):
    resp = _Resp(stop, [_Block(type="text", text="- Acme Bio (ACMB) — x")])
    with pytest.raises(LLMTruncated) as ei:
        _client_returning(resp).research(system="s", user="u", max_searches=1)
    assert ei.value.partial == "- Acme Bio (ACMB) — x"


def test_research_returns_text_on_end_turn():
    resp = _Resp("end_turn", [_Block(type="text", text="done")])
    assert _client_returning(resp).research(system="s", user="u", max_searches=1) == "done"


def test_draft_structured_no_warn_on_clean_tool_use(caplog):
    resp = _Resp(
        "tool_use", [_Block(type="tool_use", name="draft_value_chain", input={"segments": [1]})]
    )
    with caplog.at_level(logging.WARNING, logger="alphadeck.llm"):
        out = _client_returning(resp).draft_structured(system="s", user="u", tool=_TOOL)
    assert out == {"segments": [1]}
    assert not any("max_tokens" in r.getMessage() for r in caplog.records)
