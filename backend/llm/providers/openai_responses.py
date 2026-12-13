"""The OpenAI Responses API provider: ``POST {base_url}/responses``.

Registered as ``openai-responses``; a seam runs here when its model setting is written
``openai-responses:<model>``. OpenAI's newest models refuse function tools with a reasoning effort on Chat
Completions (the ``openai`` provider) and point to this API. The key (``ALPHADECK_LLM_OPENAI_API_KEY``, read
late), the base URL (``Settings.openai_base_url``), the error class and the one POST are shared with the ``openai``
provider (``openai_common.py``). Sent with httpx, imported lazily, so the suite runs with no key.

What it relies on, from OpenAI's docs (read 2026-12-11; the function-calling, web search, reasoning and migration
guides and the ``POST /v1/responses`` reference):

- The system text goes in ``instructions`` and the user text in ``input`` (a string).
- A function tool is flat: ``{"type": "function", "name", "description", "parameters", "strict"}``. Omitting
  ``strict`` here ATTEMPTS strict mode (unlike Chat Completions, where functions are non-strict by default), and
  strict mode needs ``additionalProperties: false`` and every property required, which our schemas are not
  written for. So ``strict: false`` is sent explicitly, the same non-strict behavior the ``openai`` provider gets.
- ``tool_choice: {"type": "function", "name": ...}`` forces that one function.
- The call comes back as an ``output[]`` item of type ``function_call`` with ``name`` and ``arguments``, a JSON
  STRING the model generated, so it can fail to parse; that returns ``None``, the same as no call.
- The ceiling is ``max_output_tokens`` (it counts reasoning tokens too). A response cut off by it has
  ``status: "incomplete"`` and ``incomplete_details.reason: "max_output_tokens"``.
- The reasoning effort is ``reasoning: {"effort": ...}``, sent only when ``Settings.openai_reasoning_effort`` is
  set (the one setting both OpenAI providers read).
- Web search is the built-in tool ``{"type": "web_search"}``. ``max_tool_calls`` is "the maximum number of total
  calls to built-in tools that can be processed in a response", and all built-in tools share it; web search is
  the only one offered here, so ``max_searches`` is sent as ``max_tool_calls``. A web search call may be a
  ``search``, ``open_page`` or ``find_in_page`` action; each counts as one call. The text is in ``output[]``
  items of type ``message``, content parts of type ``output_text`` (``output_text`` on the response object is an
  SDK-only convenience, not in the HTTP body). Those parts carry ``url_citation`` annotations, which are not read.

Not streamed and no retries, as on the ``openai`` provider: the seam's timeout bounds the wait, and a paid call is
never silently re-sent. ``store: false`` is always sent: the API stores responses by default, and the input
carries a user's private thesis text.
"""

from __future__ import annotations

import json
import logging
import os
from typing import Any

from domain.settings import get_settings
from llm.providers.base import LLMTruncated, ModelCheck, ToolSpec
from llm.providers.openai_common import API_KEY_ENV, DEFAULT_BASE_URL, check_model, post_json

# The same logger as the other providers: a truncated structured call must be loud (#9).
_log = logging.getLogger("alphadeck.llm")


def responses_tool(tool: ToolSpec) -> dict[str, Any]:
    """A ``ToolSpec`` in the Responses API function-tool shape (flat; strict mode explicitly off)."""
    return {
        "type": "function",
        "name": tool.name,
        "description": tool.description,
        "parameters": tool.schema,
        "strict": False,
    }


def _truncated(data: dict[str, Any]) -> bool:
    details = data.get("incomplete_details")
    return (
        data.get("status") == "incomplete"
        and isinstance(details, dict)
        and details.get("reason") == "max_output_tokens"
    )


def _parse_args(raw: Any) -> dict[str, Any] | None:
    """A function call's arguments as a dict, or ``None`` when they are not a JSON object."""
    try:
        args = json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        return None
    return args if isinstance(args, dict) else None


def _items(data: dict[str, Any], kind: str) -> list[dict[str, Any]]:
    return [i for i in (data.get("output") or []) if isinstance(i, dict) and i.get("type") == kind]


class OpenAIResponsesProvider:
    """Cache-less wrapper over the OpenAI Responses API (a forced function call for structured output, the
    built-in web search tool for research)."""

    name = "openai-responses"
    # Whether ``research`` runs a web-search pass here; the Admin model routing reads it (app/llm_routing.py).
    supports_research = True

    def __init__(
        self,
        *,
        api_key: str | None = None,
        timeout_s: float,
        base_url: str | None = None,
        max_retries: int | None = None,
        reasoning_effort: str | None = None,
    ) -> None:
        # A LATE read of the key, as the other providers read theirs: the env is the off switch. `or`: ""/unset -> env.
        self.api_key = api_key or os.environ.get(API_KEY_ENV)
        self.timeout_s = timeout_s
        s = get_settings()
        # `is None` (NOT `or`): an explicit "" is kept as given; it is falsy, so the default URL applies at call time.
        self.base_url = base_url if base_url is not None else s.openai_base_url
        # None or "" = the field is not sent.
        self.reasoning_effort = (
            reasoning_effort if reasoning_effort is not None else s.openai_reasoning_effort
        )
        # Kept for the common dials only. There is no retry layer here to configure: nothing re-sends a call.
        self.max_retries = max_retries

    def _url(self) -> str:
        return (self.base_url or DEFAULT_BASE_URL).rstrip("/") + "/responses"

    def _post(self, body: dict[str, Any]) -> dict[str, Any]:
        # Responses are stored at the provider by default; a narrative is a user's private thesis, so never store.
        body["store"] = False
        if self.reasoning_effort:
            body["reasoning"] = {"effort": self.reasoning_effort}
        return post_json(
            base_url=self.base_url,
            path="responses",
            api_key=self.api_key,
            timeout_s=self.timeout_s,
            body=body,
        )

    def check_model(self, model: str, *, timeout_s: float = 5.0) -> ModelCheck:
        """Whether OpenAI knows ``model`` (``openai_common.check_model``: one GET, no model call)."""
        return check_model(
            provider=self.name,
            base_url=self.base_url,
            api_key=self.api_key,
            model=model,
            timeout_s=timeout_s,
        )

    def draft_structured(
        self, *, system: str, user: str, tool: ToolSpec, model: str, max_tokens: int
    ) -> dict[str, Any] | None:
        """Force one call of ``tool`` and return its arguments as a dict, or ``None`` when the model made no such
        call or its arguments do not parse as a JSON object. Raises ``LLMUnavailable`` with no key, and
        ``LLMTruncated`` when the response is ``incomplete`` for ``max_output_tokens``.
        """
        data = self._post(
            {
                "model": model,
                "instructions": system,
                "input": user,
                "tools": [responses_tool(tool)],
                "tool_choice": {"type": "function", "name": tool.name},
                "max_output_tokens": max_tokens,
            }
        )
        # TRUNCATION is a typed signal (#9), as on the other providers: warn ("hit max_tokens", which `qualify`
        # scans for) and raise ``LLMTruncated`` with whatever arguments still parse (usually none: cut-off JSON).
        if _truncated(data):
            _log.warning(
                "LLM tool call '%s' hit max_tokens=%d (output truncated — the tool JSON may be empty/partial); "
                "raise the caller's max_tokens dial if this recurs.",
                tool.name,
                max_tokens,
            )
            partial = None
            for call in _items(data, "function_call"):
                if call.get("name") == tool.name:
                    partial = _parse_args(call.get("arguments"))
                    break
            raise LLMTruncated(f"tool call '{tool.name}' was cut off", partial=partial or None)
        for call in _items(data, "function_call"):
            if call.get("name") != tool.name:
                continue
            args = _parse_args(call.get("arguments"))
            if args is None:
                _log.warning("LLM tool call '%s' returned arguments that are not JSON", tool.name)
            return args
        return None

    def research(
        self, *, system: str, user: str, max_searches: int, model: str, max_tokens: int
    ) -> str | None:
        """A web-search pass: the model MAY run the built-in web search tool, up to ``max_searches`` built-in tool
        calls (``max_tool_calls``), and its text comes back (the ``output_text`` parts of its message items,
        joined), or ``None`` when it wrote none. Raises ``LLMUnavailable`` with no key, and ``LLMTruncated``
        (carrying the text so far) when the response is ``incomplete`` for ``max_output_tokens``."""
        data = self._post(
            {
                "model": model,
                "instructions": system,
                "input": user,
                "tools": [{"type": "web_search"}],
                "tool_choice": "auto",  # the model MAY search (vs draft_structured's forced function)
                "max_tool_calls": max_searches,
                "max_output_tokens": max_tokens,
            }
        )
        parts = [
            part.get("text")
            for msg in _items(data, "message")
            for part in (msg.get("content") or [])
            if isinstance(part, dict) and part.get("type") == "output_text"
        ]
        text = "\n".join(p for p in parts if isinstance(p, str) and p).strip()
        if _truncated(data):
            _log.warning(
                "LLM research pass hit max_tokens=%d (output truncated — the text may be partial); "
                "raise the caller's max_tokens dial if this recurs.",
                max_tokens,
            )
            raise LLMTruncated("research pass was cut off", partial=text or None)
        return text or None
