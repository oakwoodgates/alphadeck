"""The provider contract: what ``LLMClient`` asks of a model API, in terms no vendor owns.

A provider turns two calls into one vendor's wire format and back:

- ``draft_structured``: one FORCED tool call whose arguments come back as a dict (the structured-output path of
  every drafting seam). The tool is a ``ToolSpec``, a name, a description and a plain JSON Schema; each provider
  translates it into its own tool shape.
- ``research``: a pass in which the model MAY run up to ``max_searches`` web searches and returns its synthesized
  text. The search tool is the provider's own (a server-side tool on Anthropic), so the caller names only the
  budget, never a vendor's tool dict.

Model and output ceiling are per call (one provider instance could serve several models); the connection dials
(key, timeout, base URL, retries) are fixed when the provider is built, as they are on an SDK client. The offline
gate is split the same way: ``LLMClient`` refuses when live calls are disabled, the provider refuses when it has
no key. Both raise ``LLMUnavailable``, which every caller turns into fail-open.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol


class LLMUnavailable(RuntimeError):
    """Raised when a live LLM call can't be made (live disabled, or no API key). Callers treat it as fail-open:
    the feature degrades to no draft, never an error to the user."""


class LLMConfigError(ValueError):
    """A deploy or code bug in how an LLM client is configured (for example a provider name nothing registered).

    Deliberately NOT an ``LLMUnavailable``: the seams catch that one and fail open, and a misconfiguration must
    fail loud instead of looking like a missing key."""


@dataclass(frozen=True)
class ToolSpec:
    """A forced tool for ``draft_structured``: its name, what it returns, and the JSON Schema of its arguments.

    Provider-neutral. The schema is plain JSON Schema; a provider maps the three fields into its own tool shape
    (Anthropic's ``input_schema``, for example)."""

    name: str
    description: str
    schema: dict[str, Any] = field(hash=False)


class LLMProvider(Protocol):
    """One model API. ``api_key`` and ``base_url`` are the resolved connection settings (``None`` when unset),
    exposed so the client can report them."""

    name: str
    api_key: str | None
    base_url: str | None

    def draft_structured(
        self, *, system: str, user: str, tool: ToolSpec, model: str, max_tokens: int
    ) -> dict[str, Any] | None:
        """Force one call of ``tool`` and return its arguments, or ``None`` when the model made no such call.
        Raises ``LLMUnavailable`` when no live call is possible."""
        ...

    def research(
        self, *, system: str, user: str, max_searches: int, model: str, max_tokens: int
    ) -> str | None:
        """Let the model run up to ``max_searches`` web searches and return its text, or ``None`` when it wrote
        none. Raises ``LLMUnavailable`` when no live call is possible."""
        ...
