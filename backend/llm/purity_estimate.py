"""The purity-estimate drafter: a grounded proposal of what share of revenue is on-thesis.

For a purity candidate, the model may propose a percentage only from segment revenue figures in the
located passage, never from memory (invariant #3). It is an unverified estimate on the extract
response, never a fact; only a person's ratify writes one (invariant #10). Every failure returns
``None``, and the candidate stays for a person to type.
"""

from __future__ import annotations

from typing import Any

from domain.base import DomainModel
from domain.extraction import ExtractedFact
from llm.issues import note_failure
from llm.prompt_loader import load_prompt
from llm.providers.base import LLMTruncated, ToolSpec


class PurityProposal(DomainModel):
    """A grounded, UNVERIFIED purity proposal: the on-thesis segment + its % of total revenue + a one-line
    reason citing the passage figures. The operator confirms/overrides — never a fact until they ratify.
    """

    segment: str
    pct: float
    reason: str


# The structured-output contract — the model MUST call this tool; we read back its validated input.
PURITY_TOOL = ToolSpec(
    name="purity_estimate",
    description=(
        "Propose what % of the company's revenue is ON-THESIS, grounded ONLY in the provided segment "
        "passage. Decline (grounded=false) if the passage lacks the segment revenue figures."
    ),
    schema={
        "type": "object",
        "properties": {
            "segment": {
                "type": "string",
                "description": "the on-thesis segment name, exactly as it appears in the passage",
            },
            "pct": {
                "type": "number",
                "description": (
                    "that segment's revenue as a % of total revenue (0-100), computed ONLY from the "
                    "segment $ and total $ shown in the passage — never recalled from memory"
                ),
            },
            "reason": {
                "type": "string",
                "description": (
                    "one sentence naming the segment $ and total $ from the passage that yield the %. "
                    "Use no number that is not in the passage."
                ),
            },
            "grounded": {
                "type": "boolean",
                "description": "true only if the passage contains the segment + total revenue figures; false to decline.",
            },
        },
        "required": ["segment", "pct", "reason", "grounded"],
    },
)


def _build_user(narrative: str, candidate: ExtractedFact) -> str:
    passages = "\n".join(
        f"- [{p.kind} · {p.anchor}] {p.excerpt}" for p in candidate.located_passages
    )
    return (
        f"Thesis narrative (what counts as ON-THESIS):\n{narrative}\n\n"
        f"Filing passage(s) — the ONLY source for any number:\n{passages}"
    )


def propose_purity(client: Any, narrative: str, candidate: ExtractedFact) -> PurityProposal | None:
    """Draft a grounded purity proposal for a revenue_mix candidate, or ``None`` (fail-open / declined).

    Purity-only (any other fact type returns ``None`` without consulting the model). Grounded ONLY in the
    candidate's located passage(s); the narrative selects WHICH segment is on-thesis. ``client`` only needs a
    ``draft_structured(system, user, tool)`` method (the real ``LLMClient`` or a test fake)."""
    if candidate.fact_type != "revenue_mix" or not candidate.located_passages:
        return None  # only purity; nothing to ground a proposal in
    # fail-loud: a missing prompt file is a deploy bug, raised HERE (outside the fail-open try) so it surfaces.
    system = load_prompt("purity_estimate")
    try:
        out = client.draft_structured(
            system=system, user=_build_user(narrative, candidate), tool=PURITY_TOOL
        )
    except (
        LLMTruncated
    ) as exc:  # a cut-off proposal is no proposal: stay HUMAN (never a partial number)
        note_failure("purity", exc)
        return None
    except (
        Exception
    ) as exc:  # noqa: BLE001 — no key / live disabled / timeout / SDK error -> fail-open
        note_failure("purity", exc)
        return None
    if not out or not bool(out.get("grounded", False)):
        return None  # declined (or empty) -> stay HUMAN; no fabricated number
    try:
        pct = float(out["pct"])
    except (KeyError, TypeError, ValueError):
        return None  # quiet: no usable figure is no proposal; purity stays for a person to fill
    if not 0.0 <= pct <= 100.0:
        return None  # a % outside [0,100] isn't a grounded revenue share
    segment = str(out.get("segment", "")).strip()
    reason = str(out.get("reason", "")).strip()
    if not segment:
        return None  # a proposal with no segment isn't actionable
    return PurityProposal(segment=segment, pct=pct, reason=reason)
