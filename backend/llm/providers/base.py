"""The provider contract: what ``LLMClient`` asks of a model API, in terms no vendor owns.

A provider turns two calls into one vendor's wire format and back:

- ``draft_structured``: one FORCED tool call whose arguments come back as a dict (the structured-output path of
  every drafting seam). The tool is a ``ToolSpec``, a name, a description and a plain JSON Schema; each provider
  translates it into its own tool shape.
- ``research``: a pass in which the model MAY run up to ``max_searches`` web searches and returns its synthesized
  text. The search tool is the provider's own (a server-side tool on Anthropic), so the caller names only the
  budget, never a vendor's tool dict.

A provider may also offer ``check_model(model, *, timeout_s) -> ModelCheck``: one GET of its models listing that
asks whether a model id exists there. It is no model call and costs nothing; it never raises. It is optional and
not part of the protocol: ``llm.providers.check_model`` treats a provider without it as ``unverified``.

Model and output ceiling are per call (one provider instance could serve several models); the connection dials
(key, timeout, base URL, retries) are fixed when the provider is built, as they are on an SDK client. The offline
gate is split the same way: ``LLMClient`` refuses when live calls are disabled, the provider refuses when it has
no key. Both raise ``LLMUnavailable``, which every caller turns into fail-open.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, Protocol


class LLMUnavailable(RuntimeError):
    """Raised when a live LLM call can't be made (live disabled, or no API key). Callers treat it as fail-open:
    the feature degrades to no draft, never an error to the user."""


class LLMTruncated(RuntimeError):
    """The model's reply was cut off before it finished: the output ceiling was reached (Anthropic
    ``max_tokens``, Responses ``incomplete`` for ``max_output_tokens``, Chat Completions ``finish_reason`` =
    ``length``), or Anthropic paused the turn (``pause_turn``; there is no continuation loop, so a paused turn is
    treated as cut off).

    ``partial`` carries what did arrive, when there is any: the tool's argument dict for ``draft_structured``,
    the text for ``research``; ``None`` otherwise. A partial is never complete, so a caller that keeps it must
    mark what it shows as truncated (#9); every caller catches this BEFORE its broad fail-open ``except``.
    Deliberately NOT an ``LLMUnavailable``: that one means "no call was possible", this one means "the call ran
    and its answer is incomplete"."""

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
    """Whether a provider knows a model id, asked of its models listing (one GET, never a model call).

    ``found``: the provider answered that the id exists. ``not_found``: the provider answered, with its documented
    not-found answer, that it does not: the only status that means the id is wrong. ``unverified``: the check could
    not be completed (no key, a timeout, a transport error, an auth error, an endpoint with no models route, any
    other answer). ``detail`` is one short plain sentence a person reads; it never holds the key or a provider's
    response body."""

    status: ModelCheckStatus
    detail: str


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
