"""The provider contract: what ``LLMClient`` asks of a model API, in terms no vendor owns.

``draft_structured`` is one forced tool call (a ``ToolSpec``) whose arguments come back as a dict.
``research`` lets the model run up to ``max_searches`` of the provider's own web searches and
returns text. An optional ``check_model`` asks whether a model id exists. Model and output ceiling
are per call; key, timeout, base URL and retries are fixed at build. No key raises
``LLMUnavailable``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, Protocol


class LLMUnavailable(RuntimeError):
    """Raised when a live LLM call can't be made (live disabled, or no API key). Callers treat it as fail-open:
    the feature degrades to no draft, never an error to the user."""


class LLMTruncated(RuntimeError):
    """The model's reply was cut off: the output ceiling was reached, or Anthropic paused the turn.

    ``partial`` carries what arrived (the tool's argument dict or the research text), else ``None``;
    a caller that keeps it must mark what it shows as truncated (invariant #9). Not an
    ``LLMUnavailable``: the call ran and its answer is incomplete.
    """

    def __init__(self, message: str, *, partial: Any = None) -> None:
        super().__init__(message)
        self.partial = partial


def error_summary(exc: BaseException) -> str:
    """What a feature module may log about a provider exception: its class and, when it has one, the HTTP status.
    Never ``str(exc)``: an SDK error's message carries the response body (``Error code: 400 - {...}``), which can
    echo the request (a user's thesis) or the start of a key."""
    status = getattr(exc, "status_code", None)
    return type(exc).__name__ + (f" HTTP {status}" if isinstance(status, int) else "")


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


ModelCheckStatus = Literal["found", "not_found", "unverified"]

# The detail sentences every provider shares (the Admin page shows them as written).
NO_KEY = "No key set for this provider."
NO_CHECK = "This provider has no model check."


def no_answer(timeout_s: float) -> str:
    return f"The provider did not answer in {timeout_s:g} s."


UNREACHABLE = "The provider could not be reached."


def answered(status: int) -> str:
    return f"The provider answered HTTP {status}."


def found_words(provider: str, model: str) -> str:
    return f"{provider} has {model}."


def not_found_words(provider: str, model: str) -> str:
    return f"{provider} has no model named {model}."


@dataclass(frozen=True)
class ModelCheck:
    """Whether a provider knows a model id, asked of its models listing (one GET, never a model
    call).

    ``not_found`` is the only status that means the id is wrong; ``unverified`` means the check
    could not be completed. ``detail`` is one plain sentence that never holds the key or a response
    body.
    """

    status: ModelCheckStatus
    detail: str


class LLMProvider(Protocol):
    """One model API. ``api_key`` and ``base_url`` are the resolved connection settings (``None`` when unset),
    exposed so the client can report them. ``seam`` is set by the client: the seam an unreadable answer is counted
    under in the issue log."""

    name: str
    seam: str | None
    api_key: str | None
    base_url: str | None

    def draft_structured(
        self, *, system: str, user: str, tool: ToolSpec, model: str, max_tokens: int
    ) -> dict[str, Any] | None:
        """Force one call of ``tool`` and return its arguments, or ``None`` when the model made no such call or its
        arguments could not be read (then counted in the issue log).
        Raises ``LLMUnavailable`` when no live call is possible, ``LLMTruncated`` when the reply was cut off.
        """
        ...

    def research(
        self, *, system: str, user: str, max_searches: int, model: str, max_tokens: int
    ) -> str | None:
        """Let the model run up to ``max_searches`` web searches and return its text, or ``None`` when it wrote
        none. Raises ``LLMUnavailable`` when no live call is possible, ``LLMTruncated`` when the reply was cut
        off."""
        ...
