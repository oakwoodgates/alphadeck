"""The OpenAI-compatible provider (``openai``): any endpoint that speaks Chat Completions.

One request shape, ``POST {base_url}/chat/completions``, sent with lazily imported httpx, no
streaming and no retries, so a paid call is never re-sent. Functions are sent non-strict, because
strict mode needs schemas ours are not written for. Arguments that fail to parse return ``None``.
The ceiling field is ``Settings.openai_max_tokens_field``. ``research`` raises ``LLMUnavailable``:
this API family has no standard web search.
"""

from __future__ import annotations

import json
import logging
import os
from typing import Any

from domain.settings import get_settings
from llm.providers.base import LLMTruncated, LLMUnavailable, ModelCheck, ToolSpec
from llm.providers.openai_common import (
    API_KEY_ENV,
    DEFAULT_BASE_URL,
    OpenAICompatError,
    check_model,
    note_unreadable_answer,
    post_json,
)

# The same logger as the Anthropic provider: a truncated structured call must be loud (#9).
_log = logging.getLogger("alphadeck.llm")

# Re-exported: callers and tests import these from this module.
__all__ = ["API_KEY_ENV", "DEFAULT_BASE_URL", "OpenAICompatError", "OpenAICompatProvider"]


def openai_tool(tool: ToolSpec) -> dict[str, Any]:
    """A ``ToolSpec`` in the Chat Completions function-tool shape (the JSON Schema goes under ``parameters``)."""
    return {
        "type": "function",
        "function": {
            "name": tool.name,
            "description": tool.description,
            "parameters": tool.schema,
        },
    }


class OpenAICompatProvider:
    """Cache-less wrapper over an OpenAI-compatible Chat Completions endpoint (a forced function call for
    structured output)."""

    name = "openai"
    seam: str | None = None
    # Whether ``research`` runs a web-search pass here; the Admin model routing reads it (app/llm_routing.py).
    supports_research = False

    def __init__(
        self,
        *,
        api_key: str | None = None,
        timeout_s: float,
        base_url: str | None = None,
        max_retries: int | None = None,
        max_tokens_field: str | None = None,
        reasoning_effort: str | None = None,
    ) -> None:
        # A LATE read of the key, as the Anthropic provider reads its own: the env is the off switch, so a
        # test that deletes the variable after import still gates offline. `or`: ""/unset -> env.
        self.api_key = api_key or os.environ.get(API_KEY_ENV)
        self.timeout_s = timeout_s
        s = get_settings()
        # `is None` (NOT `or`): an explicit "" is kept as given; it is falsy, so the default URL applies at call time.
        self.base_url = base_url if base_url is not None else s.openai_base_url
        self.max_tokens_field = (
            max_tokens_field if max_tokens_field is not None else s.openai_max_tokens_field
        )
        # None or "" = the field is not sent (the request is byte-identical to one without this setting).
        self.reasoning_effort = (
            reasoning_effort if reasoning_effort is not None else s.openai_reasoning_effort
        )
        # Kept for the common dials only. There is no retry layer here to configure: nothing re-sends a call.
        self.max_retries = max_retries

    def _url(self) -> str:
        return (self.base_url or DEFAULT_BASE_URL).rstrip("/") + "/chat/completions"

    def _post(self, body: dict[str, Any]) -> dict[str, Any]:
        """The key gate plus one POST (``openai_common.post_json``). Raises ``LLMUnavailable`` with no key."""
        return post_json(
            base_url=self.base_url,
            path="chat/completions",
            api_key=self.api_key,
            timeout_s=self.timeout_s,
            body=body,
        )

    def check_model(self, model: str, *, timeout_s: float = 5.0) -> ModelCheck:
        """Whether this endpoint knows ``model`` (``openai_common.check_model``: one GET, no model call)."""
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
        ``LLMTruncated`` when ``finish_reason`` is ``length`` (the output ceiling cut the arguments off).
        """
        body: dict[str, Any] = {
            "model": model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "tools": [openai_tool(tool)],
            "tool_choice": {"type": "function", "function": {"name": tool.name}},
            self.max_tokens_field: max_tokens,
        }
        if self.reasoning_effort:
            body["reasoning_effort"] = self.reasoning_effort
        data = self._post(body)
        choices = data.get("choices") or []
        choice = choices[0] if choices and isinstance(choices[0], dict) else {}
        message = choice.get("message") or {}
        found = False
        args: dict[str, Any] | None = None
        for call in message.get("tool_calls") or []:
            fn = call.get("function") if isinstance(call, dict) else None
            if not isinstance(fn, dict) or fn.get("name") != tool.name:
                continue  # quiet: a call to some other tool, not the one asked for
            found = True
            raw = fn.get("arguments")
            try:
                parsed = json.loads(raw) if isinstance(raw, str) else raw
            except ValueError:
                parsed = None  # quiet: reported below, as a cut-off or an unreadable answer
            args = parsed if isinstance(parsed, dict) else None
            break
        # TRUNCATION is a typed signal (#9), as on the other providers: warn ("hit max_tokens", which `qualify`
        # scans for) and raise ``LLMTruncated`` with whatever arguments still parse (usually none: cut-off JSON).
        if choice.get("finish_reason") == "length":
            _log.warning(
                "LLM tool call '%s' hit max_tokens=%d (output truncated — the tool JSON may be empty/partial); "
                "raise the caller's max_tokens dial if this recurs.",
                tool.name,
                max_tokens,
            )
            raise LLMTruncated(f"tool call '{tool.name}' was cut off", partial=args or None)
        if found and args is None:
            note_unreadable_answer(tool.name, self.seam)
        return args

    def research(
        self, *, system: str, user: str, max_searches: int, model: str, max_tokens: int
    ) -> str | None:
        """Not offered: Chat Completions has no standard server-side web search. Raises ``LLMUnavailable``, which
        every research caller turns into fail-open (the draft runs without research context)."""
        raise LLMUnavailable(
            "the openai provider has no web search; run the research seam on anthropic"
        )
