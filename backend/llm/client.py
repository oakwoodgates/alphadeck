"""A thin LLM client: the single facade the app uses to talk to a model API.

Mirrors the repo's ``EdgarClient`` idiom (``ingest/edgar/client.py``): live calls are explicit opt-in
(``allow_live``), and the vendor SDK is imported lazily inside the provider's live path, so the package imports
(and the whole test suite runs) with **no** SDK installed and **no** API key. With ``allow_live=False`` or no key,
every call raises ``LLMUnavailable`` (the offline gate), which every caller turns into fail-open.

The interface is deliberately generic: ``draft_structured(system, user, tool) -> dict`` (one forced tool call,
its validated args returned) plus ``research(system, user, max_searches) -> str`` (a web-search pass returning
free-text synthesis). The wire format lives in a provider (``llm/providers/``); this facade resolves the dials
from Settings and picks the provider. Prompts + schemas live with the feature module (``llm/flag_explanation.py``,
``llm/chain_decomposition.py``), never here (CLAUDE.md). Which seam runs on which dials: ``llm/seams.py``.
"""

from __future__ import annotations

from typing import Any

from domain.settings import get_settings
from llm.providers import DEFAULT_PROVIDER, build_provider, split_model_setting
from llm.providers.base import LLMConfigError, LLMProvider, LLMUnavailable, ToolSpec

__all__ = ["LLMClient", "LLMConfigError", "LLMUnavailable", "ToolSpec"]


class LLMClient:
    """Cache-less, fail-open facade over one provider (Anthropic unless the model setting names another).

    ``model`` may be written ``provider:model``; the prefix is read as a provider only when it is a registered
    name, so a bare model id containing a colon stays a model id. ``provider=`` names it explicitly; an
    unregistered name, or one that contradicts the model's prefix, raises ``LLMConfigError``."""

    def __init__(
        self,
        *,
        allow_live: bool = False,
        api_key: str | None = None,
        model: str | None = None,
        max_tokens: int | None = None,
        timeout_s: float | None = None,
        base_url: str | None = None,
        max_retries: int | None = None,
        provider: str | None = None,
    ) -> None:
        self.allow_live = allow_live
        # operational dials default from Settings (the env-overridable home), overridable per call. `is None`
        # (NOT `or`): an explicit 0 / 0.0 / "" override must be honored, never silently coalesced to the default.
        _s = get_settings()
        prefixed, bare_model = split_model_setting(model if model is not None else _s.llm_model)
        if provider is not None and prefixed is not None and provider != prefixed:
            raise LLMConfigError(
                f"LLM provider {provider!r} contradicts the model setting's prefix {prefixed!r}"
            )
        # an explicit provider is taken as given (even "": build_provider rejects it loud, never a silent default)
        self.provider = provider if provider is not None else (prefixed or DEFAULT_PROVIDER)
        self.model = bare_model
        self.max_tokens = max_tokens if max_tokens is not None else _s.llm_max_tokens
        self.timeout_s = timeout_s if timeout_s is not None else _s.llm_timeout_s
        # SDK auto-retry count. None => the SDK default. The RESEARCH seam passes 0 (an expensive web-search
        # one-shot must NEVER auto-repeat at the SDK layer). `is None` keeps an explicit 0 honored.
        self.max_retries = max_retries
        # Built now, so an unregistered provider fails at construction (a deploy bug, loud), and the provider's
        # late key read happens when the client is built, as it always has.
        self._provider: LLMProvider = build_provider(
            self.provider,
            api_key=api_key,
            timeout_s=self.timeout_s,
            base_url=base_url,
            max_retries=max_retries,
        )

    @property
    def api_key(self) -> str | None:
        """The resolved key (the argument, else the provider's late env read); ``None`` gates offline."""
        return self._provider.api_key

    @property
    def base_url(self) -> str | None:
        """The resolved base URL (the argument, else the provider's Settings default); ``None`` is the SDK's."""
        return self._provider.base_url

    def _require_live(self) -> None:
        if not self.allow_live:
            raise LLMUnavailable("live LLM calls disabled (allow_live=False)")

    def draft_structured(self, *, system: str, user: str, tool: ToolSpec) -> dict[str, Any] | None:
        """Force the model to call ``tool`` once and return its input dict (the provider is asked for the tool's schema; callers parse defensively).

        Raises ``LLMUnavailable`` when no live call is possible (offline gate / no key). Returns ``None`` if
        the model returned no tool call."""
        self._require_live()
        return self._provider.draft_structured(
            system=system, user=user, tool=tool, model=self.model, max_tokens=self.max_tokens
        )

    def research(self, *, system: str, user: str, max_searches: int) -> str | None:
        """Run a web-search RESEARCH pass (up to ``max_searches`` searches) and return the model's synthesized
        TEXT, or ``None`` if it produced none. The result is free text used as CONTEXT for a drafting step,
        never structured output and never a written fact (INVARIANT #3: the chain stays value-free by the
        decompose tool's schema, not by this text).

        Raises ``LLMUnavailable`` when no live call is possible (offline gate / no key); the caller fails open
        to the recall-only decompose.
        """
        self._require_live()
        return self._provider.research(
            system=system,
            user=user,
            max_searches=max_searches,
            model=self.model,
            max_tokens=self.max_tokens,
        )
