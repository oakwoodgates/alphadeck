"""Two structured LLM seams on ``LLMClient``: the web-grounded Thesis Blueprint and the
filing-grounded synthesis.

``draft_blueprint`` runs an optional bounded web search, then one forced tool call that proposes
links, terms, ETFs, non-counting draft catalysts and kill criteria. ``ground_candidates`` reads each
candidate's SEC evidence in batches and returns a number-free fit summary, an off-thesis
recommendation and, only when the segment excerpt grounds it, an unverified purity estimate. Every
prose field passes ``sanitize_no_numbers`` (invariant #3).
"""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Literal

from pydantic import Field

from domain.base import DomainModel
from domain.enums import TermTier
from domain.settings import get_settings
from llm.client import LLMUnavailable
from llm.issues import note_failure
from llm.prompt_loader import load_prompt
from llm.providers.base import LLMTruncated, ToolSpec, error_summary

_log = logging.getLogger("alphadeck.llm")

_BLUEPRINT_MAX_WEB_SEARCHES = 3
_GROUND_BATCH_SIZE = 10
_GROUND_MAX_WORKERS = 4
_FIT_SUMMARY_MAX_WORDS = 25
_UNREAD_CLIP = 60

# Deterministic number-leak guard (Invariant #3). Ordered broadest-unit-first so "$1.2B", "72%", "14.5x",
# "USD 500 million", and standalone digits are removed cleanly without leaving dangling unit suffixes.
_CURRENCY_NUM_RE = re.compile(
    r"(?:[$€£¥]|(?:USD|EUR|GBP|CAD|JPY)\s*)\s*\d[\d,]*(?:\.\d+)?\s*"
    r"(?:(?:billion|million|trillion|thousand)\b|[BMKTbmkt]\b)?",
    re.IGNORECASE,
)
_PERCENT_NUM_RE = re.compile(
    r"\b\d[\d,]*(?:\.\d+)?\s*(?:%|percent\b|pct\b|bps\b|basis\s+points?\b)",
    re.IGNORECASE,
)
_MULTIPLE_NUM_RE = re.compile(r"\b\d[\d,]*(?:\.\d+)?\s*[xX]\b")
_UNIT_NUM_RE = re.compile(
    r"\b\d[\d,]*(?:\.\d+)?\s*(?:billion|million|trillion|thousand|[BMKT])\b",
    re.IGNORECASE,
)
# Preserve digits embedded inside alphanumeric technical/chemical/filing codes (e.g. "5-MeO-DMT",
# "5-HT2A", "COMP360", "BPL-003", "H100", "10-K", "S-1", "5G") while stripping all standalone numbers,
# dates, and counts.
_BARE_NUM_RE = re.compile(
    r"(?<![A-Za-z0-9])(?<![A-Za-z]-)(?<!\d[.,])\d[\d,]*(?:\.\d+)?(?![A-Za-z0-9]|-[A-Za-z])"
)
_EMPTY_PARENS_RE = re.compile(r"\(\s*[,;:/\-–—]*\s*\)")
_SPACE_BEFORE_PUNCT_RE = re.compile(r"\s+([,.;:!?])")
_DUP_PUNCT_RE = re.compile(r"([,;:])(?:\s*[,;:])+")
_MULTI_SPACE_RE = re.compile(r"\s+")


def sanitize_no_numbers(text: str) -> str:
    """Deterministically strip numeric figures (prices, %, multiples, counts, dates) from prose fields.

    Guarantees Invariant #3 as a hard code boundary behind the prompt instruction: financial figures and
    standalone numbers are removed while alphanumeric technical/chemical codes (``5-MeO-DMT``, ``5-HT2A``,
    ``COMP360``, ``10-K``) remain legible.
    """
    if not text:
        return ""
    cleaned = _CURRENCY_NUM_RE.sub("", text)
    cleaned = _PERCENT_NUM_RE.sub("", cleaned)
    cleaned = _MULTIPLE_NUM_RE.sub("", cleaned)
    cleaned = _UNIT_NUM_RE.sub("", cleaned)
    cleaned = _BARE_NUM_RE.sub("", cleaned)
    cleaned = _EMPTY_PARENS_RE.sub("", cleaned)
    cleaned = _SPACE_BEFORE_PUNCT_RE.sub(r"\1", cleaned)
    cleaned = _DUP_PUNCT_RE.sub(r"\1", cleaned)
    cleaned = _MULTI_SPACE_RE.sub(" ", cleaned).strip()
    return cleaned.strip(" ,;:-–—")


def _truncate_words(text: str, max_words: int) -> str:
    words = text.split()
    if len(words) <= max_words:
        return text
    return " ".join(words[:max_words]).rstrip(",;:-–—")


# ---------------------------------------------------------------------------------------------------------
# Blueprint models and tool schema
# ---------------------------------------------------------------------------------------------------------

LinkRole = Literal["direct", "bottleneck", "ecosystem"]
WebResearchStatus = Literal["ran", "truncated", "failed", "skipped"]


class ProposedTerm(DomainModel):
    """One recommended SEC filing search term inside a blueprint."""

    term: str
    recommended_tier: TermTier
    reason: str = ""


class ProposedLink(DomainModel):
    """One proposed value-chain link in capital-rotation order."""

    label: str
    descriptor: str = ""
    role: LinkRole = "direct"
    why_capital_rotates: str = ""
    suggested_terms: list[ProposedTerm] = Field(default_factory=list)


class SuggestedEtf(DomainModel):
    """One suggested thematic ETF for N-PORT overlap and monitoring."""

    ticker: str
    reason: str = ""


class DraftCatalyst(DomainModel):
    """One draft milestone to watch — always non-counting until operator confirms."""

    date_hint: str = ""
    description: str
    counting: bool = False


class BlueprintProposal(DomainModel):
    """Structured output of ``draft_blueprint`` before live EFTS probing."""

    links: list[ProposedLink] = Field(default_factory=list)
    umbrella_terms: list[ProposedTerm] = Field(default_factory=list)
    suggested_etfs: list[SuggestedEtf] = Field(default_factory=list)
    draft_catalysts: list[DraftCatalyst] = Field(default_factory=list)
    draft_kill_criteria: list[str] = Field(default_factory=list)
    web_research_status: WebResearchStatus = "skipped"
    # the structured draft was CUT OFF at the token limit: what arrived is kept, but links or terms may be missing
    truncated: bool = False
    # plain sentences naming anything the parser could not keep, so nothing is cut silently (#9)
    cut_notes: list[str] = Field(default_factory=list)


_TERM_ITEM_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "term": {
            "type": "string",
            "description": "Exact SEC filing search phrase (no company names or boilerplate).",
        },
        "recommended_tier": {
            "type": "string",
            "enum": ["signal", "broad"],
            "description": "signal = discriminating domain phrase; broad = on-theme but collision-prone.",
        },
        "reason": {
            "type": "string",
            "description": "At most 15 words explaining why this phrase surfaces relevant filers (NO numbers).",
        },
    },
    "required": ["term", "recommended_tier", "reason"],
}

BLUEPRINT_TOOL = ToolSpec(
    name="propose_thesis_blueprint",
    description=(
        "Return a structured value-chain blueprint for an investment narrative: 3-6 links with link-scoped "
        "SEC filing terms, 2-5 card-wide umbrella terms, suggested thematic ETFs, non-counting draft catalysts, "
        "and qualitative kill criteria. Never include numbers in prose fields."
    ),
    schema={
        "type": "object",
        "properties": {
            "links": {
                "type": "array",
                "minItems": 3,
                "maxItems": 6,
                "items": {
                    "type": "object",
                    "properties": {
                        "label": {
                            "type": "string",
                            "description": "Concise value-chain link name.",
                        },
                        "descriptor": {
                            "type": "string",
                            "description": "One-phrase description of this link (NO numbers).",
                        },
                        "role": {
                            "type": "string",
                            "enum": ["direct", "bottleneck", "ecosystem"],
                        },
                        "why_capital_rotates": {
                            "type": "string",
                            "description": "One sentence on why capital rotates through this link (NO numbers).",
                        },
                        "suggested_terms": {
                            "type": "array",
                            "items": _TERM_ITEM_SCHEMA,
                        },
                    },
                    "required": [
                        "label",
                        "descriptor",
                        "role",
                        "why_capital_rotates",
                        "suggested_terms",
                    ],
                },
            },
            "umbrella_terms": {
                "type": "array",
                "minItems": 2,
                "maxItems": 6,
                "items": _TERM_ITEM_SCHEMA,
            },
            "suggested_etfs": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "ticker": {
                            "type": "string",
                            "description": "US-listed thematic ETF ticker.",
                        },
                        "reason": {
                            "type": "string",
                            "description": "Brief rationale (NO numbers).",
                        },
                    },
                    "required": ["ticker", "reason"],
                },
            },
            "draft_catalysts": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "date_hint": {
                            "type": "string",
                            "description": "Qualitative timing window.",
                        },
                        "description": {
                            "type": "string",
                            "description": "Event or milestone description (NO numbers).",
                        },
                    },
                    "required": ["date_hint", "description"],
                },
            },
            "draft_kill_criteria": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Qualitative thesis invalidation criteria (NO numbers).",
            },
        },
        "required": [
            "links",
            "umbrella_terms",
            "suggested_etfs",
            "draft_catalysts",
            "draft_kill_criteria",
        ],
    },
)

_BLUEPRINT_RESEARCH_SYSTEM = (
    "You are an equity value-chain researcher preparing concise qualitative research notes for an investment "
    "thesis blueprint. Focus on current industry value-chain bottlenecks, hidden picks-and-shovels suppliers, "
    "regulatory or technical chokepoints, distinctive SEC filing terminology, and active US-listed thematic "
    "ETFs. Do NOT include prices, valuations, percentages, or numeric market sizing — qualitative structure "
    "and exact technical/regulatory terminology only. Use American English."
)


def _blueprint_max_searches() -> int:
    """The blueprint's web-search budget: the research dial, at least 1 and at most
    ``_BLUEPRINT_MAX_WEB_SEARCHES`` (the tail-sweep passes the dial through unclamped)."""
    s = get_settings()
    return min(_BLUEPRINT_MAX_WEB_SEARCHES, max(1, s.llm_research_max_searches))


def _parse_tier(raw: Any) -> TermTier:
    if isinstance(raw, TermTier):
        return raw
    if str(raw or "").strip().lower() == "signal":
        return TermTier.SIGNAL
    return TermTier.BROAD


def _parse_role(raw: Any) -> LinkRole:
    val = str(raw or "").strip().lower()
    if val in ("direct", "bottleneck", "ecosystem"):
        return val  # type: ignore[return-value]
    if "bottleneck" in val or "shovel" in val:
        return "bottleneck"
    if "ecosystem" in val or "context" in val:
        return "ecosystem"
    return "direct"


def _unread_text(raw: Any) -> str:
    """What the model wrote where an entry was expected, short and number-free, for a cut note."""
    text = sanitize_no_numbers(" ".join(str(raw).split()))
    return text if len(text) <= _UNREAD_CLIP else text[: _UNREAD_CLIP - 1] + "…"


def _entries(raw: Any, what: str, unread: list[str]) -> list[dict[str, Any]]:
    """The entries of one list of the model's answer. Anything there that is not an entry goes on ``unread``
    as ``what`` and the text that arrived; an absent or empty list is nothing lost."""
    if not isinstance(raw, list):
        if raw:
            unread.append(f"{what} list {_unread_text(raw)!r}")
        return []
    unread.extend(f"{what} {_unread_text(item)!r}" for item in raw if not isinstance(item, dict))
    return [item for item in raw if isinstance(item, dict)]


def _parse_terms(raw_list: Any, unread: list[str]) -> list[ProposedTerm]:
    out: list[ProposedTerm] = []
    seen: set[str] = set()
    for item in _entries(raw_list, "a term", unread):
        term = str(item.get("term") or "").strip()
        key = term.casefold()
        if not key or key in seen:
            continue  # quiet: blank, or already in the list
        seen.add(key)
        reason = sanitize_no_numbers(str(item.get("reason") or ""))
        out.append(
            ProposedTerm(
                term=term,
                recommended_tier=_parse_tier(item.get("recommended_tier")),
                reason=reason,
            )
        )
    return out


def _build_blueprint_user_prompt(
    narrative: str,
    *,
    anchor_tickers: Sequence[str],
    anchor_etfs: Sequence[str],
    seed_terms: Sequence[str],
    web_notes: str | None,
) -> str:
    parts = [f"Thesis narrative:\n{narrative.strip()}"]
    anchors = [t.strip().upper() for t in anchor_tickers if t and t.strip()]
    if anchors:
        parts.append(
            "Known anchor tickers (examples the trader already knows): " + ", ".join(anchors)
        )
    etfs = [t.strip().upper() for t in anchor_etfs if t and t.strip()]
    if etfs:
        parts.append("Known anchor ETFs: " + ", ".join(etfs))
    seeds = [s.strip() for s in seed_terms if s and s.strip()]
    if seeds:
        parts.append("Trader seed terms: " + ", ".join(seeds))
    if web_notes and web_notes.strip():
        parts.append(
            "Current web research context (use for bottlenecks, terminology, and active ETFs — "
            "never copy numbers into prose):\n" + web_notes.strip()
        )
    return "\n\n".join(parts)


def draft_blueprint(
    research_llm: Any,
    decompose_llm: Any,
    narrative: str,
    *,
    anchor_tickers: Sequence[str] = (),
    anchor_etfs: Sequence[str] = (),
    seed_terms: Sequence[str] = (),
    web_search: bool = True,
) -> BlueprintProposal | None:
    """Draft a web-grounded Thesis Blueprint (value-chain links, link + umbrella terms, ETFs, catalysts,
    and kill criteria). Fail-open: returns ``None`` if narrative is blank or ``decompose_llm`` is unavailable
    or fails."""
    if not narrative or not narrative.strip():
        return None
    # Fail-loud on missing prompt file before entering fail-open try blocks.
    system = load_prompt("thesis_blueprint")

    web_notes: str | None = None
    web_status: WebResearchStatus = "skipped"
    if web_search and research_llm is not None:
        research_user = _build_blueprint_user_prompt(
            narrative,
            anchor_tickers=anchor_tickers,
            anchor_etfs=anchor_etfs,
            seed_terms=seed_terms,
            web_notes=None,
        )
        try:
            web_notes = research_llm.research(
                system=_BLUEPRINT_RESEARCH_SYSTEM,
                user=research_user,
                max_searches=_blueprint_max_searches(),
            )
            web_status = "ran"
        except LLMUnavailable:
            web_status = "skipped"  # quiet: the blueprint shows its web research as skipped
        except LLMTruncated as exc:  # keep the text that arrived as context, on the record (#9)
            note_failure("research", exc)
            _log.warning(
                "blueprint web search was cut off at the token limit (keeping the partial text)"
            )
            web_notes = exc.partial if isinstance(exc.partial, str) else None
            web_status = "truncated"
        except (
            Exception
        ) as exc:  # noqa: BLE001 — web search is fail-open; structured call still runs
            note_failure("research", exc)
            _log.warning("blueprint web search failed (fail-open): %s", error_summary(exc))
            web_status = "failed"

    if decompose_llm is None:
        return None
    user = _build_blueprint_user_prompt(
        narrative,
        anchor_tickers=anchor_tickers,
        anchor_etfs=anchor_etfs,
        seed_terms=seed_terms,
        web_notes=web_notes,
    )
    truncated = False
    try:
        raw = decompose_llm.draft_structured(system=system, user=user, tool=BLUEPRINT_TOOL)
    except LLMUnavailable:
        return None  # quiet: no model available, which the blueprint page shows as no draft
    except LLMTruncated as exc:
        note_failure("decompose", exc)
        # KEEP the partial blueprint and MARK it: the user sees it was cut off and may be missing links (#9)
        _log.warning(
            "blueprint structured draft was cut off at the token limit (keeping the partial)"
        )
        raw = exc.partial if isinstance(exc.partial, dict) else {}
        truncated = True
    except Exception as exc:  # noqa: BLE001 — fail-open
        note_failure("decompose", exc)
        _log.warning("blueprint structured draft failed: %s", error_summary(exc))
        return None

    if not isinstance(raw, dict):
        return None

    # Recall wins (#9): no link and no term is cut by count. A link past the prompt's six is kept; a link whose label
    # repeats an earlier one has its terms MERGED into that first link; anything still lost (a link with no usable
    # label, an entry that is not in the form asked for) is named in ``cut_notes``, which the user sees on the
    # blueprint.
    links: list[ProposedLink] = []
    by_label: dict[str, ProposedLink] = {}
    cut_notes: list[str] = []
    unread: list[str] = []
    for item in _entries(raw.get("links"), "a link", unread):
        label = sanitize_no_numbers(str(item.get("label") or "")).strip()
        terms = _parse_terms(item.get("suggested_terms"), unread)
        if not label:
            if terms:
                cut_notes.append(
                    "A proposed link had no usable name and was left out; its terms: "
                    + ", ".join(t.term for t in terms)
                    + "."
                )
            continue  # quiet: its terms, if it had any, are named in cut_notes above
        first = by_label.get(label.casefold())
        if first is not None:  # duplicate label: merge its terms into the first link of that label
            have = {t.term.casefold() for t in first.suggested_terms}
            first.suggested_terms.extend(t for t in terms if t.term.casefold() not in have)
            continue  # quiet: a repeated label: its terms were merged into the first link
        link = ProposedLink(
            label=label,
            descriptor=sanitize_no_numbers(str(item.get("descriptor") or "")),
            role=_parse_role(item.get("role")),
            why_capital_rotates=sanitize_no_numbers(str(item.get("why_capital_rotates") or "")),
            suggested_terms=terms,
        )
        by_label[label.casefold()] = link
        links.append(link)

    umbrella_terms = _parse_terms(raw.get("umbrella_terms"), unread)

    suggested_etfs: list[SuggestedEtf] = []
    seen_etfs: set[str] = set()
    for item in _entries(raw.get("suggested_etfs"), "an ETF", unread):
        ticker = str(item.get("ticker") or "").strip().upper()
        if not re.fullmatch(r"[A-Z0-9.\-]{1,10}", ticker):
            said = _unread_text(ticker or item.get("reason") or "")
            unread.append(f"an ETF with no usable ticker {said!r}" if said else "an empty ETF")
            continue
        if ticker in seen_etfs:
            continue  # quiet: the same ETF again, already listed
        seen_etfs.add(ticker)
        suggested_etfs.append(
            SuggestedEtf(ticker=ticker, reason=sanitize_no_numbers(str(item.get("reason") or "")))
        )

    draft_catalysts: list[DraftCatalyst] = []
    for item in _entries(raw.get("draft_catalysts"), "a catalyst", unread):
        desc = sanitize_no_numbers(str(item.get("description") or ""))
        if not desc:
            continue  # quiet: no description, so there is nothing to show
        hint = str(item.get("date_hint") or "").strip()
        draft_catalysts.append(DraftCatalyst(date_hint=hint, description=desc, counting=False))

    kill_criteria: list[str] = []
    for item in (
        raw.get("draft_kill_criteria") if isinstance(raw.get("draft_kill_criteria"), list) else []
    ):
        clean = sanitize_no_numbers(str(item or ""))
        if clean:
            kill_criteria.append(clean)

    if unread:
        cut_notes.append(
            f"{len(unread)} item(s) of the model's draft could not be read and were left out: "
            + "; ".join(unread)
            + "."
        )

    if not links and not umbrella_terms and not truncated:
        return (
            None  # a cut-off draft with nothing usable still returns, marked, so the user sees why
        )

    return BlueprintProposal(
        links=links,
        umbrella_terms=umbrella_terms,
        suggested_etfs=suggested_etfs,
        draft_catalysts=draft_catalysts,
        draft_kill_criteria=kill_criteria,
        web_research_status=web_status,
        truncated=truncated,
        cut_notes=cut_notes,
    )


# ---------------------------------------------------------------------------------------------------------
# Single batched filing-grounded synthesis
# ---------------------------------------------------------------------------------------------------------


class GroundingInput(DomainModel):
    """Real SEC & master evidence fed into ``ground_candidates`` for one candidate."""

    key: str
    name: str
    ticker: str | None = None
    segment: str | None = None
    sector: str | None = None
    business_type: str | None = None
    origin: str | None = None
    category: str | None = None
    matched_terms: list[str] = Field(default_factory=list)
    operating_hits: int = 0
    latest_form: str | None = None
    latest_filing_date: str | None = None
    item1_excerpt: str | None = None
    segment_excerpt: str | None = None


class GroundingOutput(DomainModel):
    """Filing-grounded synthesis for one candidate (ephemeral display/triage metadata only)."""

    fit_summary: str
    off_thesis: bool = False
    off_thesis_reason: str | None = None
    proposed_segment: str | None = None
    est_purity_pct: float | None = None
    est_purity_segment: str | None = None
    est_purity_reason: str | None = None


FILING_GROUND_TOOL = ToolSpec(
    name="ground_candidates",
    description=(
        "Return filing-grounded thesis-fit summaries, best-fit value-chain link proposals, off-thesis "
        "recommendations, and (strictly when supported by explicit segment and total revenue figures in "
        "the provided segment excerpt) unverified purity estimates for each numbered candidate."
    ),
    schema={
        "type": "object",
        "properties": {
            "candidates": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "ref": {
                            "type": "integer",
                            "description": "1-based index of the candidate in the prompt list.",
                        },
                        "fit_summary": {
                            "type": "string",
                            "description": (
                                "At most 25 words grounded in the provided filing evidence. ZERO financial numbers."
                            ),
                        },
                        "proposed_segment": {
                            "type": "string",
                            "description": (
                                "Exact label of the single best-fit link from Available value-chain links, "
                                "or empty string if off_thesis or none clearly fits."
                            ),
                        },
                        "off_thesis": {
                            "type": "boolean",
                            "description": "True only when evidence clearly shows no operational thesis fit.",
                        },
                        "off_thesis_reason": {
                            "type": "string",
                            "description": "Short qualitative reason when off_thesis is true (ZERO financial numbers).",
                        },
                        "purity_grounded": {
                            "type": "boolean",
                            "description": (
                                "True ONLY when the provided segment excerpt contains both the on-thesis "
                                "segment revenue and total revenue figures."
                            ),
                        },
                        "est_purity_pct": {
                            "type": "number",
                            "description": "Computed 0-100 percentage from the segment excerpt alone.",
                        },
                        "est_purity_segment": {
                            "type": "string",
                            "description": "Exact on-thesis segment name printed in the segment excerpt.",
                        },
                        "est_purity_reason": {
                            "type": "string",
                            "description": "One sentence citing the segment and total figures from the excerpt.",
                        },
                    },
                    "required": ["ref", "fit_summary", "off_thesis", "purity_grounded"],
                },
            }
        },
        "required": ["candidates"],
    },
)


def _format_grounding_item(ref: int, item: GroundingInput) -> str:
    header = f"{ref}. {item.name.strip()}"
    if item.ticker:
        header += f" ({item.ticker.strip().upper()})"
    meta: list[str] = []
    if item.segment:
        meta.append(f"proposed_segment={item.segment}")
    if item.sector:
        meta.append(f"sector={item.sector}")
    if item.business_type:
        meta.append(f"business_type={item.business_type}")
    if item.origin:
        meta.append(f"origin={item.origin}")
    if item.category:
        meta.append(f"category={item.category}")
    if item.matched_terms:
        meta.append("matched_terms=" + ", ".join(item.matched_terms[:8]))
    meta.append(f"operating_hits={item.operating_hits}")
    if item.latest_form or item.latest_filing_date:
        meta.append(f"latest={item.latest_form or '?'} ({item.latest_filing_date or '?'})")
    lines = [header, "   Metadata: " + " | ".join(meta)]
    if item.item1_excerpt and item.item1_excerpt.strip():
        excerpt = re.sub(r"\s+", " ", item.item1_excerpt.strip())[:1400]
        lines.append(f"   Item 1 / Business excerpt: {excerpt}")
    if item.segment_excerpt and item.segment_excerpt.strip():
        seg_ex = re.sub(r"\s+", " ", item.segment_excerpt.strip())[:1400]
        lines.append(f"   Segment Footnote excerpt: {seg_ex}")
    return "\n".join(lines)


def _ground_one_batch(
    llm: Any,
    system: str,
    narrative: str,
    batch: list[GroundingInput],
    start: int,
    total: int,
    available_segments: Sequence[str] = (),
) -> dict[str, GroundingOutput]:
    blocks = [_format_grounding_item(i, item) for i, item in enumerate(batch, start=1)]
    seg_lookup = {s.strip().casefold(): s.strip() for s in available_segments if s and s.strip()}
    seg_line = (
        f"Available value-chain links (pick exact label for `proposed_segment` when on-thesis): "
        f"{', '.join(seg_lookup.values())}\n\n"
        if seg_lookup
        else ""
    )
    user = (
        f"Thesis narrative:\n{narrative.strip()}\n\n"
        f"{seg_line}"
        "Candidates (return one structured entry per `ref`; ZERO financial numbers in `fit_summary` or "
        "`off_thesis_reason`; set `purity_grounded=true` ONLY if the candidate's Segment Footnote excerpt "
        "prints explicit segment and total revenue figures):\n\n" + "\n\n".join(blocks)
    )
    try:
        out = llm.draft_structured(system=system, user=user, tool=FILING_GROUND_TOOL)
    except LLMUnavailable:
        return {}  # quiet: the batch's names stay marked not grounded, and the run counts them
    except LLMTruncated as exc:
        note_failure("decompose", exc)
        # a cut-off batch is a FAILED batch: its rows stay unscreened (``grounded`` false), never half-screened
        _log.warning(
            "ground_candidates: batch %d-%d of %d was cut off at the token limit (rows left unscreened)",
            start,
            start + len(batch),
            total,
        )
        return {}
    except Exception as exc:  # noqa: BLE001 — fail-open per batch, loud in logs (#9)
        note_failure("decompose", exc)
        _log.warning(
            "ground_candidates: batch %d-%d of %d failed (%s)",
            start,
            start + len(batch),
            total,
            error_summary(exc),
        )
        return {}
    if not isinstance(out, dict):
        return {}

    res: dict[str, GroundingOutput] = {}
    for row in out.get("candidates") if isinstance(out.get("candidates"), list) else []:
        if not isinstance(row, dict):
            continue  # quiet: the name it was for stays marked not grounded, and the run counts it
        ref = row.get("ref")
        if not isinstance(ref, int) or isinstance(ref, bool) or not (1 <= ref <= len(batch)):
            continue  # quiet: no such candidate; a name left without a row stays marked not grounded
        src_item = batch[ref - 1]
        raw_fit = str(row.get("fit_summary") or "")
        fit_summary = _truncate_words(sanitize_no_numbers(raw_fit), _FIT_SUMMARY_MAX_WORDS)
        off_thesis = bool(row.get("off_thesis"))
        raw_off_reason = str(row.get("off_thesis_reason") or "").strip()
        off_reason = (
            sanitize_no_numbers(raw_off_reason) if (off_thesis and raw_off_reason) else None
        )

        # Structural Invariant #3 gate: an unverified purity estimate is accepted ONLY when a real
        # segment_excerpt was supplied, the model explicitly marked purity_grounded=True, the pct is
        # within [0, 100], and the segment name is non-empty.
        est_pct: float | None = None
        est_seg: str | None = None
        est_reason: str | None = None
        has_segment_evidence = bool(src_item.segment_excerpt and src_item.segment_excerpt.strip())
        if has_segment_evidence and bool(row.get("purity_grounded")):
            raw_pct = row.get("est_purity_pct")
            raw_seg = str(row.get("est_purity_segment") or "").strip()
            raw_reason = str(row.get("est_purity_reason") or "").strip()
            try:
                pct_val = (
                    float(raw_pct)
                    if raw_pct is not None and not isinstance(raw_pct, bool)
                    else None
                )
            except (TypeError, ValueError):
                pct_val = None  # quiet: not a number, so the row shows no purity estimate
            if pct_val is not None and 0.0 <= pct_val <= 100.0 and raw_seg:
                est_pct = round(pct_val, 2)
                est_seg = raw_seg
                est_reason = raw_reason or None

        raw_seg_prop = str(row.get("proposed_segment") or "").strip()
        proposed_segment = (
            seg_lookup.get(raw_seg_prop.casefold()) if (not off_thesis and raw_seg_prop) else None
        )

        res[src_item.key] = GroundingOutput(
            fit_summary=fit_summary,
            off_thesis=off_thesis,
            off_thesis_reason=off_reason,
            proposed_segment=proposed_segment,
            est_purity_pct=est_pct,
            est_purity_segment=est_seg,
            est_purity_reason=est_reason,
        )
    return res


def ground_candidates(
    llm: Any,
    narrative: str,
    items: list[GroundingInput],
    *,
    available_segments: Sequence[str] = (),
) -> dict[str, GroundingOutput]:
    """Run a single batched, bounded-parallel filing-grounded synthesis pass over ``items``.

    Batch size = 10, max workers = 4, fail-open per batch. Returns ``{item.key: GroundingOutput}``.
    """
    if llm is None or not narrative or not narrative.strip() or not items:
        return {}
    system = load_prompt("filing_ground")
    clean = [it for it in items if it.key and it.name.strip()]
    if not clean:
        return {}

    segs = tuple(s.strip() for s in available_segments if s and s.strip())
    batches = [clean[i : i + _GROUND_BATCH_SIZE] for i in range(0, len(clean), _GROUND_BATCH_SIZE)]
    result: dict[str, GroundingOutput] = {}
    if len(batches) == 1:
        result.update(_ground_one_batch(llm, system, narrative, batches[0], 0, len(clean), segs))
    else:
        workers = min(_GROUND_MAX_WORKERS, len(batches))
        with ThreadPoolExecutor(max_workers=workers) as ex:
            for partial in ex.map(
                lambda idx_batch: _ground_one_batch(
                    llm,
                    system,
                    narrative,
                    idx_batch[1],
                    idx_batch[0] * _GROUND_BATCH_SIZE,
                    len(clean),
                    segs,
                ),
                list(enumerate(batches)),
            ):
                result.update(partial)
    if len(result) < len(clean):  # VISIBLE partial/total miss, as narrate_placements logs it (#9)
        _log.warning(
            "ground_candidates: grounded %d of %d names (the rest stay unscreened — see batch warnings)",
            len(result),
            len(clean),
        )
    return result


__all__ = [
    "BLUEPRINT_TOOL",
    "BlueprintProposal",
    "DraftCatalyst",
    "FILING_GROUND_TOOL",
    "GroundingInput",
    "GroundingOutput",
    "LinkRole",
    "ProposedLink",
    "ProposedTerm",
    "SuggestedEtf",
    "WebResearchStatus",
    "draft_blueprint",
    "ground_candidates",
    "sanitize_no_numbers",
]
