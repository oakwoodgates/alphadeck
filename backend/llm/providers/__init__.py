"""The model-API providers behind ``LLMClient``, and the registry that names them.

Registered: ``anthropic`` (the default), ``openai`` (any OpenAI-compatible Chat Completions endpoint) and
``openai-responses`` (OpenAI's Responses API). A new provider is one module here that satisfies ``LLMProvider``
plus one line in ``PROVIDERS``; the feature modules and the seam table do not change. ``check_model`` asks a
provider whether it knows a model id (the Admin page's model check). A registered name never
contains a colon: ``split_model_setting`` splits at the first one.
"""

from __future__ import annotations

from collections.abc import Callable

from llm.providers.anthropic import AnthropicProvider
from llm.providers.base import (
    NO_CHECK,
    LLMConfigError,
    LLMProvider,
    LLMTruncated,
    LLMUnavailable,
    ModelCheck,
    ToolSpec,
)
from llm.providers.openai_compat import OpenAICompatProvider
from llm.providers.openai_responses import OpenAIResponsesProvider

# name -> factory. A factory takes the connection dials as keywords: api_key, timeout_s, base_url, max_retries.
PROVIDERS: dict[str, Callable[..., LLMProvider]] = {
    "anthropic": AnthropicProvider,
    "openai": OpenAICompatProvider,
    "openai-responses": OpenAIResponsesProvider,
}

DEFAULT_PROVIDER = "anthropic"


def split_model_setting(value: str) -> tuple[str | None, str]:
    """Split a model setting written ``provider:model`` into its two parts.

    The split happens only when the text before the FIRST colon is a registered provider name; anything else is
    a bare model id (model ids can contain colons) and comes back with ``None`` for the provider."""
    prefix, sep, rest = value.partition(":")
    if sep and prefix in PROVIDERS:
        return prefix, rest
    return None, value


def build_provider(name: str, **dials: object) -> LLMProvider:
    """Build the registered provider ``name`` with its connection dials. An unregistered name is a configuration
    error, raised loud (never ``LLMUnavailable``, which the seams turn into a silent fail-open)."""
    factory = PROVIDERS.get(name)
    if factory is None:
        raise LLMConfigError(
            f"unknown LLM provider {name!r}; registered: {', '.join(sorted(PROVIDERS))}"
        )
    return factory(**dials)


# The model check's wait: one GET of a models listing, never a model call.
CHECK_TIMEOUT_S = 5.0


def check_model(provider: str, model: str, *, timeout_s: float = CHECK_TIMEOUT_S) -> ModelCheck:
    """Whether the registered ``provider`` knows the model id ``model``: its ``check_model`` (one GET of its
    models listing, no model call, nothing billed), on its own late key read and base URL. Never raises: an
    unregistered provider, one that cannot be built, or one with no check answers ``unverified``."""
    try:
        p = build_provider(
            provider, api_key=None, timeout_s=timeout_s, base_url=None, max_retries=None
        )
    except Exception:  # noqa: BLE001 - a check never raises
        return ModelCheck(
            "unverified", "This provider is not registered or cannot be built."
        )  # quiet: the answer is unverified, with this reason shown
    check = getattr(p, "check_model", None)
    if not callable(check):
        return ModelCheck("unverified", NO_CHECK)
    try:
        result = check(model, timeout_s=timeout_s)
    except (
        Exception
    ):  # noqa: BLE001 - a provider's check should not raise; if it does, it is unverified
        return ModelCheck(
            "unverified", "The check failed before the provider answered."
        )  # quiet: the answer is unverified, with this reason shown
    if not isinstance(result, ModelCheck):
        return ModelCheck("unverified", NO_CHECK)
    return result


__all__ = [
    "CHECK_TIMEOUT_S",
    "DEFAULT_PROVIDER",
    "PROVIDERS",
    "AnthropicProvider",
    "LLMConfigError",
    "LLMProvider",
    "LLMTruncated",
    "LLMUnavailable",
    "ModelCheck",
    "OpenAICompatProvider",
    "OpenAIResponsesProvider",
    "ToolSpec",
    "build_provider",
    "check_model",
    "split_model_setting",
]
