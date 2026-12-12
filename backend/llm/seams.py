"""The seam table: every LLM seam the app runs, and the Settings dials each one reads.

Each seam keeps its OWN dials so tuning one never disturbs another (the Opus research pass, the Sonnet decompose,
the Haiku flag, keyword, tier and purity drafters). ``client_for(seam)`` builds the live ``LLMClient`` for a seam;
the ``app.deps`` factories call it through ``app.llm_routing.seam_client`` (the steward's route in force, read
outside this package), and tests override those factories with fakes.

A model setting may be written ``provider:model`` (``llm.providers.split_model_setting``); a bare model id runs on
Anthropic, as every seam does today.
"""

from __future__ import annotations

from dataclasses import dataclass

from domain.settings import get_settings
from llm.client import LLMClient
from llm.providers.base import LLMConfigError


@dataclass(frozen=True)
class Seam:
    """One seam's dials: the Settings field names it reads, and its fixed SDK retry count."""

    name: str
    uses: str
    model: str
    max_tokens: str
    timeout_s: str
    # Not a Settings field: a fixed property of the seam. None => the SDK default.
    max_retries: int | None = None


SEAMS: dict[str, Seam] = {
    s.name: s
    for s in (
        Seam(
            "flag",
            "plain-English explanation of an extracted flag (llm/flag_explanation.py)",
            "llm_model",
            "llm_max_tokens",
            "llm_timeout_s",
        ),
        Seam(
            "decompose",
            "chain organizer and narrator (llm/chain_decomposition.py); blueprint draft and filing "
            "grounding (llm/blueprint.py)",
            "llm_decompose_model",
            "llm_decompose_max_tokens",
            "llm_decompose_timeout_s",
        ),
        Seam(
            "research",
            "web-search passes: the tail-sweep (llm/chain_decomposition.py) and the blueprint's research "
            "step (llm/blueprint.py)",
            "llm_research_model",
            "llm_research_max_tokens",
            "llm_research_timeout_s",
            # an expensive web-search one-shot must NEVER auto-repeat at the SDK layer (a retry re-runs the
            # whole search loop and re-spends)
            max_retries=0,
        ),
        Seam(
            "keyword",
            "thesis-to-keyword generator (llm/keyword_gen.py)",
            "llm_keyword_model",
            "llm_keyword_max_tokens",
            "llm_keyword_timeout_s",
        ),
        Seam(
            "tier_rec",
            "tier recommender (llm/tier_recommendation.py)",
            "llm_tier_rec_model",
            "llm_tier_rec_max_tokens",
            "llm_tier_rec_timeout_s",
        ),
        Seam(
            "purity",
            "purity-estimate drafter (llm/purity_estimate.py)",
            "llm_purity_model",
            "llm_purity_max_tokens",
            "llm_purity_timeout_s",
        ),
    )
}


def client_for(
    seam: str, *, model_setting: str | None = None, max_tokens: int | None = None
) -> LLMClient:
    """The live ``LLMClient`` for ``seam``, on that seam's dials. Fail-open by contract: with no API key every
    call raises ``LLMUnavailable``, which each feature turns into no draft. An unknown seam name is a code bug
    and raises ``LLMConfigError``.

    ``model_setting`` (``provider:model`` or a bare id) and ``max_tokens``, when given, replace the seam's
    Settings values: the steward's route in force (``app/llm_routing.py`` reads it; this package reads no
    database). ``None`` keeps the Settings value."""
    spec = SEAMS.get(seam)
    if spec is None:
        raise LLMConfigError(f"unknown LLM seam {seam!r}; known: {', '.join(SEAMS)}")
    s = get_settings()
    return LLMClient(
        allow_live=True,
        model=model_setting if model_setting is not None else getattr(s, spec.model),
        max_tokens=max_tokens if max_tokens is not None else getattr(s, spec.max_tokens),
        timeout_s=getattr(s, spec.timeout_s),
        max_retries=spec.max_retries,
    )
