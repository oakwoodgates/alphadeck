"""The term-set producer: the operator's seeds are the only SIGNAL; keyword generation contributes
breadth.

An LLM-proposed term is BROAD (it only corroborates, never places a company alone) or dropped (the
``_DROP_TERMS`` denylist and short collision abbreviations), so no model output decides what is
discriminating. The denylist is data, the overridable default; ``authored_by`` carries the
operator's edits. The result is persisted on the thesis (``thesis_repo.set_term_set``); discovery
reads it."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Literal

from domain.enums import Authorship, TermTier
from domain.thesis import TermSetEntry
from llm.keyword_gen import generate_keywords

# Universal SEC filing and corporate/financial boilerplate — appears in virtually every public filing
# across every industry, carrying zero thematic discrimination. Kept as named constant data alongside
# domain-generic terms so the operator-edit UI can inspect or override defaults.
_SEC_BOILERPLATE_TERMS: frozenset[str] = frozenset(
    {
        "risk factors",
        "forward-looking statements",
        "forward looking statements",
        "material adverse effect",
        "going concern",
        "internal control",
        "internal controls",
        "corporate governance",
        "annual report",
        "quarterly report",
        "form 10-k",
        "form 10-q",
        "form 20-f",
        "form 8-k",
        "securities and exchange commission",
        "generally accepted accounting principles",
        "fair value",
        "critical accounting",
        "audit committee",
        "board of directors",
        "executive officers",
        "common stock",
        "preferred stock",
        "stockholders equity",
        "shareholders equity",
        "research and development",
        "intellectual property",
        "working capital",
        "operating expenses",
        "operating income",
        "net income",
        "net loss",
        "gross margin",
        "gross profit",
        "capital expenditures",
        "cash flow",
        "cash flows",
        "balance sheet",
        "income statement",
        "revenue growth",
        "market opportunity",
        "competitive advantage",
        "regulatory compliance",
        "shareholder value",
        "growth strategy",
        "business model",
        "strategic partnership",
        "strategic partnerships",
        "general and administrative",
        "selling general and administrative",
        "cost of revenue",
        "cost of goods sold",
        "cost of sales",
        "earnings per share",
        "diluted shares",
        "market capitalization",
        "debt financing",
        "equity financing",
        "private placement",
        "public offering",
        "initial public offering",
        "joint venture",
        "wholly owned subsidiary",
        "macroeconomic conditions",
        "economic conditions",
        "market conditions",
        "competitive landscape",
        "industry trends",
        "innovation",
        "solutions",
        "services",
        "platform",
        "ecosystem",
        "growth",
        "revenue",
        "profitability",
        "liquidity",
    }
)

# DROP — pure generic / regulatory / process terms + universal SEC/financial boilerplate. No theme signal
# and massive cross-industry collision volume, so LLM-proposed occurrences are removed ENTIRELY (operator
# seeds still bypass this guard).
_DROP_TERMS: frozenset[str] = (
    frozenset(
        {
            "clinical trial",
            "clinical trials",
            "fda approval",
            "fda",
            "ind",
            "nda",
            "drug development",
            "drug candidate",
            "therapeutic",
            "therapeutics",
            "therapy",
            "treatment",
            "mental health",
            "mental health treatment",
            "behavioral health",
            "pharmaceutical",
            "pharmaceuticals",
            "biotechnology",
            "biotech",
            "clinical",
            "regulatory approval",
            "phase 1",
            "phase 2",
            "phase 3",
            "phase i",
            "phase ii",
            "phase iii",
            "indication",
            "efficacy",
            "safety",
            "psychiatry",
            "clinical psychiatry",
            "neuropsychiatry",
            "psychiatric",
            "medicine",
            "healthcare",
            "drug",
            "therapeutic compound",
            "consciousness research",
        }
    )
    | _SEC_BOILERPLATE_TERMS
)

# A short single alphanumeric token (2-5 chars, any case) is a collision-prone abbreviation — MDMA / DMT / LSD,
# which are ALSO tickers / units / acronyms in unrelated filings. → DROP (not BROAD): as BROAD, two of them
# (e.g. LSD + MDMA in a mega-cap's filing) combine into a ≥2-distinct PLACEMENT — pure-noise junk (Goodyear,
# Northrop). Dropping them costs no recall: the operator seeds the real compounds (as SIGNAL, bypassing this
# guard), and compound-specific exposure rides the BROAD phrases ("MDMA-assisted therapy") via the ≥2 net.
# Hyphenated/longer specifics (5-MeO-DMT, 5-HT2A, psilocybin) don't match and stay BROAD.
_SHORT_ABBREV_RE = re.compile(r"^[A-Za-z0-9]{2,5}$")


def assign_tier(term: str) -> TermTier | None:
    """Tier one keyword-gen-proposed term; ``None`` means drop. Never SIGNAL: dropped when in the
    denylist or a short collision abbreviation, else BROAD."""
    raw = term.strip()
    norm = raw.lower()
    if not norm:
        return None
    if norm in _DROP_TERMS:  # generic / regulatory / process noise
        return None
    if _SHORT_ABBREV_RE.match(raw):  # a pure short collision abbreviation -> never count toward ≥2
        return None
    return TermTier.BROAD  # every surviving LLM proposal is breadth, never SIGNAL


TermRunReason = Literal["model_unavailable", "blank_narrative"]


@dataclass(frozen=True)
class TermRun:
    """What one term run did with the model-drafted tier (invariant #9: a failed re-roll is loud).
    ``redrafted`` is True when the ``system_drafted`` tier was re-rolled; otherwise ``kept`` counts
    the prior drafted entries carried over and ``reason`` says why the model produced nothing."""

    redrafted: bool
    kept: int = 0
    reason: TermRunReason | None = None


def produce_term_set(
    keyword_llm: Any,
    narrative: str,
    *,
    seeds: list[str] | None = None,
    operator_terms: list[TermSetEntry] | None = None,
    prior_drafted: list[TermSetEntry] | None = None,
) -> tuple[list[TermSetEntry], TermRun]:
    """Produce the thesis's tiered term set from three sources, first winning the case-insensitive
    dedup: ``operator_terms`` kept verbatim; new ``seeds`` as SIGNAL / ``OPERATOR_SET``; keyword-gen
    proposals tiered by ``assign_tier`` as ``system_drafted``. When keyword generation fails,
    ``prior_drafted`` is carried over verbatim instead. Pure. Returns the entries and a ``TermRun``.
    """
    out: list[TermSetEntry] = []
    seen: set[str] = set()

    # 1. preserved operator entries — verbatim (term/tier/authorship), win the dedup
    for e in operator_terms or []:
        norm = e.term.strip().lower()
        if not norm or norm in seen:
            continue
        seen.add(norm)
        out.append(e)

    # 2. new seeds -> SIGNAL / operator_set (a seed colliding with a preserved demotion is skipped: the
    #    operator's explicit BROAD wins — re-promoting is the edit endpoint's job, not a regenerate side effect)
    for s in seeds or []:
        norm = s.strip().lower()
        if not norm or norm in seen:
            continue
        seen.add(norm)
        out.append(
            TermSetEntry(
                term=s.strip(),
                tier=TermTier.SIGNAL,
                authored_by=Authorship.OPERATOR_SET,
                source="seed",
            )
        )

    # 3. keyword-gen proposals -> guard-tiered, system_drafted (the only re-rollable tier)
    kws = generate_keywords(keyword_llm, narrative)
    if kws is None:
        kept = 0
        for e in prior_drafted or []:
            norm = e.term.strip().lower()
            if not norm or norm in seen:
                continue
            seen.add(norm)
            out.append(e)
            kept += 1
        reason: TermRunReason = (
            "blank_narrative" if not (narrative or "").strip() else "model_unavailable"
        )
        return out, TermRun(redrafted=False, kept=kept, reason=reason)
    # the model answered: the drafted tier is RE-ROLLED (the prior drafted entries are replaced)
    signal, broad = kws
    for term in (*signal, *broad):
        norm = term.strip().lower()
        if not norm or norm in seen:
            continue
        seen.add(norm)
        tier = assign_tier(term)
        if tier is None:
            continue  # dropped by the guard
        out.append(
            TermSetEntry(
                term=term.strip(),
                tier=tier,
                authored_by=Authorship.SYSTEM_DRAFTED,
                source="keyword_gen",
            )
        )
    return out, TermRun(redrafted=True)


def stamp_edited_term_set(
    stored: list[TermSetEntry], edits: list[tuple[str, TermTier]]
) -> list[TermSetEntry]:
    """Stamp authorship on an operator's edited term set by diffing ``edits`` against ``stored``;
    the server assigns authorship, never the body. A new term is ``operator_set``; an unchanged tier
    keeps the stored authorship and source; a changed tier is ``operator_edited`` with the stored
    source; a removed term is not emitted. Keys match case-insensitively. ``ValueError`` on an empty
    or duplicate term. Pure."""
    by_key = {e.term.strip().lower(): e for e in stored}
    out: list[TermSetEntry] = []
    seen: set[str] = set()
    for term, tier in edits:
        clean = term.strip()
        key = clean.lower()
        if not key:
            raise ValueError("a term cannot be empty")
        if key in seen:
            raise ValueError(f"duplicate term: {term!r}")
        seen.add(key)
        prior = by_key.get(key)
        if prior is None:  # operator added
            authored, source = Authorship.OPERATOR_SET, "operator"
        elif prior.tier == tier:  # untouched -> carry verbatim (keeps system_drafted re-rollable)
            authored, source = prior.authored_by, prior.source
        else:  # re-tiered (promote/demote) -> operator_edited, keep origin provenance
            authored, source = Authorship.OPERATOR_EDITED, prior.source
        out.append(TermSetEntry(term=clean, tier=tier, authored_by=authored, source=source))
    return out
