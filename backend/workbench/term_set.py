"""The tiering rule for model-proposed terms: an LLM-proposed term is BROAD (it only corroborates,
never places a company alone) or dropped (the ``_DROP_TERMS`` denylist and short collision
abbreviations), so no model output decides what is discriminating. The operator's own terms are
SIGNAL and bypass it. The denylist is data, the overridable default. ``workbench/blueprint.py``
reads it."""

from __future__ import annotations

import re

from domain.enums import TermTier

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
