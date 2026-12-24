"""A thin LLM client: the single facade the app uses to talk to a model API.

Live calls are explicit opt-in (``allow_live``) and the vendor SDK is imported lazily, so the
package imports with no SDK and no key. Offline or keyless, every call raises ``LLMUnavailable``,
which every caller turns into fail-open. The interface is ``draft_structured`` (one forced tool
call) and ``research`` (free text). The wire format lives in ``llm/providers/``; prompts and schemas
live with each feature module.
"""

from __future__ import annotations

from typing import Any

from domain.settings import get_settings
from llm.providers import DEFAULT_PROVIDER, build_provider, split_model_setting
from llm.providers.base import LLMConfigError, LLMProvider, LLMUnavailable, ToolSpec

__all__ = ["LLMClient", "LLMConfigError", "LLMUnavailable", "ToolSpec"]


class LLMClient:
    """Cache-less, fail-open facade over one provider (Anthropic unless the model setting names another).

    ``model`` may be ``provider:model``; the prefix counts only when registered, so a bare id may hold a colon.
    ``provider=`` names it explicitly; an unregistered or contradicting name raises ``LLMConfigError``. ``seam`` is
    the name an unreadable answer is counted under."""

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
        seam: str | None = None,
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
        self._provider.seam = seam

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
        """Run a web-search research pass and return the model's text, or ``None`` if it produced
        none.

        The text is context for a drafting step, never a written fact. Raises ``LLMUnavailable``
        when no live call is possible.
        """
        self._require_live()
        return self._provider.research(
            system=system,
            user=user,
            max_searches=max_searches,
            model=self.model,
            max_tokens=self.max_tokens,
        )
