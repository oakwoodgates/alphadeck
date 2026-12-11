"""The model-API providers behind ``LLMClient``, and the registry that names them.

Registered: ``anthropic`` (the default) and ``openai`` (any OpenAI-compatible Chat Completions endpoint). A new provider is one module here that satisfies ``LLMProvider`` plus one line
in ``PROVIDERS``; the feature modules and the seam table do not change.
"""

from __future__ import annotations

from collections.abc import Callable

from llm.providers.anthropic import AnthropicProvider
from llm.providers.base import LLMConfigError, LLMProvider, LLMUnavailable, ToolSpec
from llm.providers.openai_compat import OpenAICompatProvider

# name -> factory. A factory takes the connection dials as keywords: api_key, timeout_s, base_url, max_retries.
PROVIDERS: dict[str, Callable[..., LLMProvider]] = {
    "anthropic": AnthropicProvider,
    "openai": OpenAICompatProvider,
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


__all__ = [
    "DEFAULT_PROVIDER",
    "PROVIDERS",
    "AnthropicProvider",
    "LLMConfigError",
    "LLMProvider",
    "LLMUnavailable",
    "OpenAICompatProvider",
    "ToolSpec",
    "build_provider",
    "split_model_setting",
]
