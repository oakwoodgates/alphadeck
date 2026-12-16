"""The tier recommender: the model recommends a tier per term, a person decides (invariant #10).

Given a narrative and its term set, recommend ``signal`` or ``broad`` per term with a one-line
reason. The recommendation is display-only and pending: never persisted, never applied by
``produce_term_set``, and it never changes ``authored_by``. A person confirms through the tier
toggle. It sources no number (invariant #3). Any failure returns ``[]``.
"""

from __future__ import annotations

from typing import Any

from llm.issues import note_failure
from llm.keyword_gen import _clean
from llm.prompt_loader import load_prompt
from llm.providers.base import ToolSpec

# Structured-output contract — the model MUST call this tool; we read back its validated input. A tier label +
# a SHORT reason per term: no number, no company/ticker anywhere in the schema (INVARIANT #3). The reason is
# the feature's value — DEMAND a specific WHY (what makes the term collision-prone vs discriminating), never a
# bare tier restatement.
TIER_REC_TOOL = ToolSpec(
    name="tier_recommendations",
    description=(
        "For each EDGAR full-text discovery keyword, recommend whether it is a SIGNAL term (specific / "
        "discriminating — a single hit should PLACE a company) or a BROAD term (collision-prone — counts only "
        "toward corroboration, never places alone), with a SHORT, SPECIFIC reason. Judge each term on its own "
        "discriminating power for the thesis, independent of any current tiering. NO numbers, NO company or "
        "ticker names — a tier label + a brief WHY only."
    ),
    schema={
        "type": "object",
        "properties": {
            "recommendations": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "term": {
                            "type": "string",
                            "description": "The keyword, echoed back VERBATIM (so it can be matched).",
                        },
                        "tier": {"type": "string", "enum": ["signal", "broad"]},
                        "reason": {
                            "type": "string",
                            "description": (
                                "At most ~15 words: the SPECIFIC reason this term is discriminating or "
                                "collision-prone (e.g. 'a named reactor design' / 'common across unrelated "
                                "energy filings'), NOT a bare tier restatement. NO number, NO company/ticker."
                            ),
                        },
                    },
                    "required": ["term", "tier", "reason"],
                },
            }
        },
        "required": ["recommendations"],
    },
)


def recommend_tiers(client: Any, narrative: str, terms: list[str]) -> list[dict[str, str]]:
    """Recommend ``{term, tier, reason}`` per term, or ``[]`` on any failure.

    Each term is judged independently of its current tier. Malformed, duplicate or out-of-enum rows
    are dropped. ``client`` needs only a ``draft_structured(system, user, tool)`` method.
    """
    clean = _clean(terms)
    if not narrative or not narrative.strip() or not clean:
        return []
    # fail-loud on a missing prompt (a deploy bug), OUTSIDE the fail-open try.
    system = load_prompt("tier_recommend")
    user = f"Narrative:\n{narrative.strip()}\n\nTerms:\n" + "\n".join(f"- {t}" for t in clean)
    try:
        out = client.draft_structured(system=system, user=user, tool=TIER_REC_TOOL)
    except (
        Exception
    ) as exc:  # noqa: BLE001 — no key / live disabled / timeout / SDK error -> fail-open
        note_failure("tier_rec", exc)
        return []
    if not isinstance(out, dict):
        return []
    recs: list[dict[str, str]] = []
    seen: set[str] = set()
    for r in out.get("recommendations", []) or []:
        if not isinstance(r, dict):
            continue
        term = str(r.get("term", "")).strip()
        tier = str(r.get("tier", "")).strip().lower()
        key = term.lower()
        if not term or tier not in ("signal", "broad") or key in seen:
            continue  # drop malformed / out-of-enum / duplicate defensively, never raise
        seen.add(key)
        recs.append({"term": term, "tier": tier, "reason": str(r.get("reason", "")).strip()})
    return recs
