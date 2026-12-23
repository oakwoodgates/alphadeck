"""The Anthropic provider: the one place the app talks to the Anthropic Messages API.

Mirrors the repo's ``EdgarClient`` idiom (``ingest/edgar/client.py``): the SDK is imported lazily inside the live
path, so the package imports (and the whole test suite runs) with no ``anthropic`` installed and no API key. With
no key, every call raises ``LLMUnavailable`` (the offline gate), which every caller turns into fail-open.
"""

from __future__ import annotations

import logging
import os
from typing import Any

from domain.settings import get_settings
from llm.providers.base import (
    NO_KEY,
    UNREACHABLE,
    LLMTruncated,
    LLMUnavailable,
    ModelCheck,
    ToolSpec,
    answered,
    found_words,
    no_answer,
    not_found_words,
)

# Scoped to the LLM seams; WARNINGs propagate to uvicorn's root handler so a truncated structured call is VISIBLE
# in `docker compose logs` (the #9 discipline: a degraded result must be loud, never a silent empty).
_log = logging.getLogger("alphadeck.llm")

# The stop reasons that mean the reply did not finish. `pause_turn` (a long server-tool turn the API paused) would
# need a continuation loop, which is not built: it is treated as cut off, never as a complete answer.
# `model_context_window_exceeded` (the reply ran into the context window) did not finish either. The other stop
# reasons in the SDK's `StopReason` (end_turn, stop_sequence, tool_use) are complete; `refusal` is not cut off and
# is left to each caller (no tool call -> None; research -> whatever text arrived).
_CUT_OFF = frozenset({"max_tokens", "pause_turn", "model_context_window_exceeded"})


def anthropic_tool(tool: ToolSpec) -> dict[str, Any]:
    """A ``ToolSpec`` in Anthropic's tool shape (the JSON Schema goes under ``input_schema``)."""
    return {"name": tool.name, "description": tool.description, "input_schema": tool.schema}


def anthropic_web_search_tool(max_searches: int) -> dict[str, Any]:
    """The server-side web_search tool, allowed ``max_searches`` searches (its ``max_uses``).

    The tool VERSION (``Settings.research_web_search_tool``) is a CODE-COUPLED capability field, read here so it
    is single-source, NOT so it is a free env flip: web_search_20260209 needs the code-execution tool wired in
    alongside it (see ``domain/settings.py``)."""
    return {
        "type": get_settings().research_web_search_tool,
        "name": "web_search",
        "max_uses": max_searches,
    }


class AnthropicProvider:
    """Cache-less wrapper over the Anthropic Messages API (tool use for structured output)."""

    name = "anthropic"
    seam: str | None = None
    # Whether ``research`` runs a web-search pass here; the Admin model routing reads it (app/llm_routing.py).
    supports_research = True

    def __init__(
        self,
        *,
        api_key: str | None = None,
        timeout_s: float,
        base_url: str | None = None,
        max_retries: int | None = None,
    ) -> None:
        # read the key inside the client, exactly as EdgarClient reads ALPHADECK_USER_AGENT: a LATE read of
        # ANTHROPIC_API_KEY (Settings declares it for the inventory, but this env read is the off-switch, so a
        # test that delenv's the key after import still gates offline). `or` is deliberate: ""/unset -> env.
        self.api_key = api_key or os.environ.get("ANTHROPIC_API_KEY")
        self.timeout_s = timeout_s
        # `is None` (NOT `or`): an explicit "" override is kept as given (and is still falsy, so the SDK default
        # applies at call time).
        self.base_url = base_url if base_url is not None else get_settings().anthropic_base_url
        # SDK auto-retry count. None => the SDK default (2). The RESEARCH seam passes 0 (an expensive web-search
        # one-shot must NEVER auto-repeat at the SDK layer: a retry re-runs the whole search loop and re-spends;
        # see workbench cost-safety). `is None` keeps an explicit 0 honored, never coalesced.
        self.max_retries = max_retries

    def _live_client(self) -> Any:
        """The key gate + the lazily-imported Anthropic client, shared by ``draft_structured`` and ``research``.
        Raises ``LLMUnavailable`` with no key; the SDK is imported HERE so the module (and the whole suite) stays
        import-clean without it."""
        if not self.api_key:
            raise LLMUnavailable("ANTHROPIC_API_KEY not set")

        import anthropic  # lazy, like httpx in EdgarClient._fetch

        # base_url only when truthy: None/"" means the SDK default (api.anthropic.com); base_url="" is broken.
        kwargs: dict[str, Any] = {"api_key": self.api_key, "timeout": self.timeout_s}
        if self.base_url:
            kwargs["base_url"] = self.base_url
        if self.max_retries is not None:  # else the SDK default; 0 disables retries (research)
            kwargs["max_retries"] = self.max_retries
        return anthropic.Anthropic(**kwargs)

    def check_model(self, model: str, *, timeout_s: float = 5.0) -> ModelCheck:
        """Ask the Models API whether ``model`` exists (one request, SDK retries off). Never raises.

        ``not_found`` only on HTTP 404 with error type ``not_found_error``; any other failure,
        including a 404 without it, is ``unverified``. The detail holds no key and no response body.
        """
        if not self.api_key:
            return ModelCheck("unverified", NO_KEY)
        try:
            import anthropic  # lazy, as in _live_client
        except ImportError:  # quiet: the answer is unverified, with this reason shown
            return ModelCheck("unverified", "The Anthropic SDK is not installed.")
        kwargs: dict[str, Any] = {"api_key": self.api_key, "timeout": timeout_s, "max_retries": 0}
        if self.base_url:
            kwargs["base_url"] = self.base_url
        try:
            anthropic.Anthropic(**kwargs).models.retrieve(model)
        except anthropic.APITimeoutError:  # quiet: the answer says the provider timed out
            return ModelCheck("unverified", no_answer(timeout_s))
        except anthropic.APIConnectionError:  # quiet: the answer says the provider was unreachable
            return ModelCheck("unverified", UNREACHABLE)
        except anthropic.APIStatusError as e:
            status = getattr(e, "status_code", None)  # quiet: every branch below answers
            if status == 404 and getattr(e, "type", None) == "not_found_error":
                return ModelCheck("not_found", not_found_words(self.name, model))
            if isinstance(status, int):
                return ModelCheck("unverified", answered(status))
            return ModelCheck("unverified", UNREACHABLE)
        except (
            Exception
        ) as e:  # noqa: BLE001 - a check never raises; only the error's class is logged
            _log.warning(
                "Anthropic model check failed: %s", type(e).__name__
            )  # quiet: the answer below is unverified, with its reason shown
            return ModelCheck("unverified", "The check failed before the provider answered.")
        return ModelCheck("found", found_words(self.name, model))

    def draft_structured(
        self, *, system: str, user: str, tool: ToolSpec, model: str, max_tokens: int
    ) -> dict[str, Any] | None:
        """Force the model to call ``tool`` once and return its input dict unvalidated, or ``None``
        with no tool call.

        Raises ``LLMUnavailable`` with no key, and ``LLMTruncated`` (carrying the partial input)
        when the reply was cut off at ``max_tokens`` or paused.
        """
        client = self._live_client()
        # STREAM (not create): a large structured call is a LONG generation (the decompose organizer runs
        # ~70-80s / ~4k tokens on a broad thesis), and a non-streaming request that long is dropped server-side
        # ("Server disconnected without sending a response") REGARDLESS of the client timeout. Streaming keeps the
        # connection alive incrementally, so the long organize completes instead of failing open to all-Discovered.
        # `get_final_message()` returns the same accumulated Message (content / stop_reason / usage) `create` did,
        # so everything below is unchanged. Harmless for the small Haiku seams (flag / purity / tier-rec).
        with client.messages.stream(
            model=model,
            max_tokens=max_tokens,
            system=system,
            messages=[{"role": "user", "content": user}],
            tools=[anthropic_tool(tool)],
            tool_choice={"type": "tool", "name": tool.name},  # must call our tool
        ) as stream:
            resp = stream.get_final_message()
        args: dict[str, Any] | None = None
        for block in resp.content:
            if getattr(block, "type", None) == "tool_use" and block.name == tool.name:
                args = dict(block.input)
                break
        # TRUNCATION is a typed signal (#9): a forced tool call that hits max_tokens has its JSON cut off, often to
        # an EMPTY input `{}`, which a caller used to read as a complete answer (that is how a rich decompose once
        # collapsed silently to an empty chain). Warn (with the dial to raise; `qualify` scans for "hit
        # max_tokens") and RAISE, carrying the partial, so each caller decides what a cut-off answer means.
        stop = getattr(resp, "stop_reason", None)
        if stop == "max_tokens":
            _log.warning(
                "LLM tool call '%s' hit max_tokens=%d (output truncated — the tool JSON may be empty/partial); "
                "raise the caller's max_tokens dial if this recurs.",
                tool.name,
                max_tokens,
            )
        elif stop in _CUT_OFF:
            _log.warning(
                "LLM %s '%s' stopped before it finished (%s); treated as truncated (no continuation).",
                "tool call",
                tool.name,
                stop,
            )
        if stop in _CUT_OFF:
            raise LLMTruncated(
                f"tool call '{tool.name}' was cut off ({stop})", partial=args or None
            )
        return args

    def research(
        self, *, system: str, user: str, max_searches: int, model: str, max_tokens: int
    ) -> str | None:
        """Run a web-search research pass and return the model's text blocks joined, or ``None`` if
        it produced none.

        The web_search tool is offered with ``max_searches`` uses and the model may use it. Raises
        ``LLMUnavailable`` with no key, and ``LLMTruncated`` (carrying the text so far) when the
        reply was cut off or paused.
        """
        client = self._live_client()
        # STREAM (not create): the web-search pass is also a LONG Opus generation (multiple searches + synthesis),
        # the same server-disconnect risk as the decompose seam above; streaming keeps it alive to completion.
        with client.messages.stream(
            model=model,
            max_tokens=max_tokens,
            system=system,
            messages=[{"role": "user", "content": user}],
            tools=[anthropic_web_search_tool(max_searches)],
            tool_choice={
                "type": "auto"
            },  # the model MAY search (vs draft_structured's forced tool)
        ) as stream:
            resp = stream.get_final_message()
        parts = [getattr(b, "text", "") for b in resp.content if getattr(b, "type", None) == "text"]
        text = "\n".join(p for p in parts if p).strip()
        stop = getattr(resp, "stop_reason", None)
        if stop == "max_tokens":
            _log.warning(
                "LLM research pass hit max_tokens=%d (output truncated — the text may be partial); "
                "raise the caller's max_tokens dial if this recurs.",
                max_tokens,
            )
        elif stop in _CUT_OFF:
            _log.warning(
                "LLM %s '%s' stopped before it finished (%s); treated as truncated (no continuation).",
                "research pass",
                "web_search",
                stop,
            )
        if stop in _CUT_OFF:
            raise LLMTruncated(f"research pass was cut off ({stop})", partial=text or None)
        return text or None
