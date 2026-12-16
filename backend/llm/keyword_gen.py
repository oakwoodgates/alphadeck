"""The thesis-to-keyword generator: EDGAR full-text search keywords for a narrative.

Keywords come in two tiers: signal terms (a single hit places a company) and broad terms
(collision-prone, counting only toward the overlap rule). The model only proposes; the
deterministic enumerator, the precision filter and exact CIK membership decide the universe
(invariant #11). It sources no number (invariant #3). Any failure returns ``None``.
"""

from __future__ import annotations

from typing import Any

from llm.issues import note_failure
from llm.prompt_loader import load_prompt
from llm.providers.base import LLMTruncated, ToolSpec

# Structured-output contract — the model MUST call this tool; we read back its validated input. Keyword TERMS
# only: no company, ticker, or number anywhere in the schema (INVARIANT #3).
KEYWORD_TOOL = ToolSpec(
    name="thesis_keywords",
    description=(
        "Return the EDGAR full-text search keywords for an investment thesis, split into SIGNAL (specific / "
        "discriminating — a single hit places a company) and BROAD (collision-prone — counts only toward the "
        ">=2-keyword rule, a single BROAD-only match is surfaced to verify). Keyword TERMS only — never a "
        "company name, ticker, or number."
    ),
    schema={
        "type": "object",
        "properties": {
            "signal": {
                "type": "array",
                "items": {"type": "string"},
                "description": (
                    "Specific discriminating terms (drug / compound / mechanism names + adjacent-mechanism "
                    "terms); a single hit PLACES a company."
                ),
            },
            "broad": {
                "type": "array",
                "items": {"type": "string"},
                "description": (
                    "Collision-prone on-theme terms that ADD recall; count only toward the >=2-keyword rule, "
                    "never place alone (a single BROAD-only match goes to the verify tier)."
                ),
            },
        },
        "required": ["signal"],
    },
)


def _clean(terms: Any) -> list[str]:
    """A tier's terms -> a deduped (case-insensitive), stripped, non-empty string list. Defensive: a non-list
    or stray non-string is dropped, never raised."""
    if not isinstance(terms, list):
        return []
    seen: set[str] = set()
    out: list[str] = []
    for t in terms:
        if isinstance(t, str) and t.strip() and t.strip().lower() not in seen:
            seen.add(t.strip().lower())
            out.append(t.strip())
    return out


def generate_keywords(client: Any, narrative: str) -> tuple[list[str], list[str]] | None:
    """The ``(signal, broad)`` keyword tiers for a narrative, or ``None`` on any failure.

    ``client`` needs only a ``draft_structured(system, user, tool)`` method. The schema has no
    number field.
    """
    if not narrative or not narrative.strip():
        return None
    # fail-loud on a missing prompt (a deploy bug), OUTSIDE the fail-open try.
    system = load_prompt("keyword_gen")
    try:
        out = client.draft_structured(
            system=system, user=f"Narrative:\n{narrative.strip()}", tool=KEYWORD_TOOL
        )
    except LLMTruncated as exc:
        note_failure("keyword", exc)
        # a cut-off keyword list is not the model's list: treat it as a failure, so a re-roll KEEPS the stored
        # drafted terms (``workbench.term_set``) instead of storing a partial set (#9)
        return None
    except (
        Exception
    ) as exc:  # noqa: BLE001 — no key / live disabled / timeout / SDK error -> fail-open
        note_failure("keyword", exc)
        return None
    if not isinstance(out, dict):
        return None
    signal = _clean(out.get("signal"))
    broad = _clean(out.get("broad"))
    if not signal and not broad:
        return None
    return signal, broad
