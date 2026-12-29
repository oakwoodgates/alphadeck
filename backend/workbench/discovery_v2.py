"""Multi-net link discovery and single filing-grounded synthesis (Build Studio).

Five recall-sacred discovery nets (link-scoped EFTS, the local SEC business corpus, ETF N-PORT
holdings, SPAC and fund radar matches, identity enrichment with the cached tail-sweep), a
deterministic tier stratification that never drops a name (invariant #9), and one batched
filing-grounded LLM synthesis over Tier 1 and Tier 2. Nothing is auto-placed: every payload lands in
``state='inbox'``, or ``'unresolved'`` for an unbound name (invariant #11)."""

from __future__ import annotations

import contextlib
import importlib
import logging
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from datetime import date
from typing import Any, Literal
from uuid import UUID

import psycopg
from pydantic import Field

from corpus.embedder import watch_failures
from domain.base import DomainModel
from domain.enums import InstrumentKind, TermTier
from domain.market_time import market_today
from domain.scopes import DATA_TENANT_ID
from domain.security import Security, SecurityIdentity
from domain.settings import get_settings
from domain.thesis import TermSetEntry, Thesis, reserved_label
from ingest.edgar import fulltext, nport
from ingest.edgar.fulltext import DiscoveryCoverage, DiscoveryRun
from llm.blueprint import GroundingInput, GroundingOutput, ground_candidates
from llm.chain_decomposition import TailSweep, TailSweepStatus, research_tail_sweep
from radar import fund_repo, matcher
from radar.repo import BLANK_CHECKS
from securities import figi, fund_tickers, master
from securities.business_type import resolve_business_type
from securities.origin import resolve_origin
from skips.kinds import DISCOVERY_NO_ENTRY
from skips.tally import MissingCompany, Skip, SkipTally, listed_date
from workbench import etf_overlap
from workbench.enrichment import enrich_for_ciks, identities_for_ciks, overlay_identity
from workbench.research_runner import ResearchInFlight, run_research

_log = logging.getLogger("alphadeck.discovery")

_STALE_DAYS = 730  # > 24 months before market_today()
_DEFAULT_TAIL_SWEEP_CACHE_TTL_S = 21600.0  # 6 hours when Settings.llm_research_cache_ttl_s == 0
LARGE_CAP_CONTEXT_USD = 25_000_000_000.0  # >= $25B -> Tier 1B (Large-Cap / Context Proxies)
_MAX_ENRICH_CIKS = 200  # Bound live SEC submissions fetches per discovery run (< 60s target)
# the ``found_by`` words of a company left out for having no company-list entry
FOUND_BY_EFTS = "filing search"
FOUND_BY_SPAC = "SPAC radar"
FOUND_BY_FUND = "fund radar"
_MAX_GROUND_CANDIDATES = 250  # Bound LLM grounding batch per discovery run
_IPO_FORMS = frozenset({"S-1", "S-1/A", "F-1", "F-1/A"})
_ESTABLISHED_PERIODIC_FORMS = frozenset(
    {"10-K", "10-K/A", "20-F", "20-F/A", "40-F", "40-F/A", "10-Q", "10-Q/A"}
)
_SPAC_DA_FORMS = frozenset({"425", "S-4", "S-4/A", "DEFM14A", "PREM14A"})
_ETF_NAME_RE = re.compile(r"\bETF\b", re.IGNORECASE)
_GRANTOR_TRUST_NAME_RE = re.compile(r"\b(?:Trust|Fund)\s*$", re.IGNORECASE)
_COMMODITY_TRUST_SECTOR = "Commodity Contracts Brokers & Dealers"
_ACRONYM_TERM_RE = re.compile(r"^[A-Z][A-Z0-9]{1,9}$")
_JUNK_NAME_TOKEN_PAIRS: tuple[tuple[str, ...], ...] = (
    ("blackrock", "trust"),
    ("royce", "trust"),
)
# The tail-sweep's company lines (``prompts/tail_sweep.md`` states the format: ``- Name (TICKER) — role``, or
# ``(NO US TICKER)``). The parser stays TOLERANT as the backstop, and a bullet it still cannot read is never
# skipped: it becomes an unresolved name carrying its raw line, and the run report counts it (#9).
_TAIL_BULLET_RE = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s+(.*\S)\s*$")
_TAIL_PAREN_RE = re.compile(r"\(([^()]*)\)")
# A separator between name and role: an em or en dash (spaces optional), or a hyphen or colon followed by a space
# (a hyphen with spaces on both sides; a colon after the name). A hyphen INSIDE a name (``Bio-Techne``) is none.
_TAIL_SEP_RE = re.compile(r"\s*[—–]\s*|\s+-\s+|:\s+")
_TAIL_LEAD_SEP_RE = re.compile(r"^\s*(?:[—–:\-]\s*)+")
_TAIL_TICKER_RE = re.compile(r"^[A-Z0-9][A-Z0-9.\-]{0,9}$")
# "No US ticker" markers (case-insensitive): the name is kept, unresolved, with no ticker. Only forms that cannot
# be a listed US symbol on their own: several words, a slash, or a word longer than any US ticker. ``NA`` and
# ``NONE`` alone are left out on purpose (``NA`` is a listed symbol); the prompt's own marker is ``NO US TICKER``.
_TAIL_NO_TICKER_RE = re.compile(
    r"^(?:no\s+us\s+ticker|no\s+ticker|n/a|private|delisted|unlisted|foreign[\s-]+only)\b",
    re.IGNORECASE,
)
# Exchange labels that mean a US-tradeable symbol: only these bind by exact ticker against the
# master. A symbol under another exchange (``TSX: ABC``) is a different market's symbol: binding it
# to a US row of the same symbol would guess an identity (invariant #11), so it stays unresolved
# with its listing kept as evidence.
_US_EXCHANGES = frozenset(
    {
        "NASDAQ",
        "NASDAQGS",
        "NASDAQGM",
        "NASDAQCM",
        "NYSE",
        "NYSE AMERICAN",
        "NYSEAMERICAN",
        "NYSE MKT",
        "NYSE ARCA",
        "NYSEARCA",
        "AMEX",
        "ARCA",
        "CBOE",
        "BATS",
        "OTC",
        "OTCQX",
        "OTCQB",
        "OTC PINK",
        "PINK",
        "OTC MARKETS",
        "OTCMKTS",
        "ADR",
        "ADS",
        "US",
        "USA",
    }
)
# Security-type labels a line may carry BESIDE its ticker (``Acme (ACMB) (ADR)``). Alone, such a word binds as a
# symbol exactly as before (some are listed symbols); next to another ticker it is the label, never the ticker.
_TAIL_TYPE_LABELS = frozenset({"ADR", "ADS", "ETF", "SPAC", "OTC"})
_TAIL_RAW_CLIP = 200
_TAIL_NAME_CLIP = 120
_TAIL_UNPARSED_SAMPLE = 10
# Words a heading or a sentence puts in parentheses that would read as a symbol: a line with only these is not a
# company line that lost its bullet. A bullet line never consults this.
_TAIL_HEADING_WORDS = _TAIL_TYPE_LABELS | {
    "DBA",
    "IPO",
    "IPOS",
    "ADRS",
    "SPACS",
    "US",
    "USA",
    "SEC",
}
_TAIL_LOOSE_NAME_WORDS = 8  # a longer run of words before the parenthesis is a sentence, not a name

# What stands between one company's parenthesis and the next company's name on a line that names several.
_TAIL_JOIN_RE = re.compile(r"\s*(?:(?:[,;/+&]|and\b)\s*)+", re.IGNORECASE)
# Words that continue the company before them (``Acme (UK), Inc. (ACMB)``), so they never start another one. A
# single letter counts as one of these.
_TAIL_SUFFIX_WORDS = frozenset(
    "inc incorporated ltd limited corp corporation co company llc lp plc sa ag nv se ab asa spa gmbh class "
    "series common ordinary preferred share shares stock unit units warrant warrants adr ads otc".split()
)

SubTier = Literal["1a", "1b", "2a", "2b", "3a", "3b", "3c"]


def _savepoint(conn: Any) -> contextlib.AbstractContextManager[Any]:
    """Open a Postgres ``SAVEPOINT`` when ``conn`` supports ``transaction()``, else no-op.

    Fail-open DB reads isolate their SQL inside a savepoint so a missing table or query error
    rolls back cleanly without poisoning the caller's outer transaction (``InFailedSqlTransaction``).
    """
    tx = getattr(conn, "transaction", None)
    return tx() if callable(tx) else contextlib.nullcontext()


def _name_tokens(name: str) -> set[str]:
    return {tok for tok in re.split(r"[^a-z0-9]+", name.lower()) if tok}


def matches_junk_tell(
    *,
    matched_terms: Sequence[str],
    company_name: str,
) -> bool:
    """Mirror `frontend/src/workbench/junkTells.ts` predicates (AND-gated with `off_thesis`).

    Returns True for:
    - Sole match on an all-caps acronym term (e.g. ``CMC``, ``HBM``, ``DRAM``).
    - Closed-end trust/fund name-token pairs (``blackrock + trust``, ``royce + trust``).
    """
    clean_terms = [t.strip() for t in matched_terms if t and t.strip()]
    if len(clean_terms) == 1 and _ACRONYM_TERM_RE.match(clean_terms[0]):
        return True
    if company_name:
        tokens = _name_tokens(company_name)
        for pair in _JUNK_NAME_TOKEN_PAIRS:
            if all(tok in tokens for tok in pair):
                return True
    return False


def is_etf_or_etp(
    *,
    instrument_kind: InstrumentKind | str | None,
    company_name: str | None,
    sector: str | None,
    discovery_sources: Iterable[str],
) -> bool:
    """True for ETFs, spot crypto/commodity ETPs and commodity grantor trusts: ``instrument_kind``
    is ``etf``, ``fund_radar`` is the sole discovery source, the name matches ``ETF`` as a word, or
    the sector is ``Commodity Contracts Brokers & Dealers`` and the name ends with Trust or Fund."""
    kind_val = (
        instrument_kind.value if hasattr(instrument_kind, "value") else str(instrument_kind or "")
    )
    if str(kind_val).strip().lower() == "etf":
        return True
    sources = {str(s).lower() for s in discovery_sources}
    if "fund_radar" in sources and not (sources - {"fund_radar"}):
        return True
    name = (company_name or "").strip()
    if name and _ETF_NAME_RE.search(name):
        return True
    if (
        (sector or "").strip() == _COMMODITY_TRUST_SECTOR
        and name
        and _GRANTOR_TRUST_NAME_RE.search(name)
    ):
        return True
    return False


# ---------------------------------------------------------------------------------------------------------
# Deterministic Multi-Tier Decision Matrix (100% Recall-Sacred — NEVER drops a candidate)
# ---------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class CandidateSignals:
    """Pure input signals for deterministic triage stratification and 8-tier sub-classification."""

    discovery_sources: Sequence[str] | set[str] = ()
    corpus_sections: Sequence[str] | set[str] = ()
    matched_signal_terms: Sequence[str] = ()
    matched_broad_terms: Sequence[str] = ()
    operating_hits: int = 0
    non_operating_hits: int = 0
    forms: Sequence[str] | set[str] = ()
    latest_filing_date: date | str | None = None
    instrument_kind: str | None = None
    sector: str | None = None
    has_spac_da: bool = False
    asof: date | None = None
    listing_status: str | None = None
    ticker: str | None = None
    market_cap_usd: float | None = None
    off_thesis: bool = False
    company_name: str = ""


def _parse_iso_date(val: date | str | None) -> date | None:
    if isinstance(val, date):
        return val
    if isinstance(val, str) and val.strip():
        try:
            return date.fromisoformat(val.strip()[:10])
        except ValueError:  # quiet: an unread date is never stale, so it demotes nobody
            return None
    return None


def stratify_tier(candidate_signals: CandidateSignals | Mapping[str, Any]) -> int:
    """Stratify one candidate into Tier 1 (core business: corpus Item 1 / segment, two or more
    operating SIGNAL hits, or ETF holdings), Tier 2 (an operating mention or a new entrant) or Tier
    3 (peripheral, collapsed: ETFs, shells without a DA, stale EFTS-only mentions, non-operating
    forms). Never drops."""
    if isinstance(candidate_signals, Mapping):
        sig = CandidateSignals(
            discovery_sources=candidate_signals.get("discovery_sources", ()),
            corpus_sections=candidate_signals.get("corpus_sections", ()),
            matched_signal_terms=candidate_signals.get("matched_signal_terms", ()),
            matched_broad_terms=candidate_signals.get("matched_broad_terms", ()),
            operating_hits=int(candidate_signals.get("operating_hits", 0) or 0),
            non_operating_hits=int(candidate_signals.get("non_operating_hits", 0) or 0),
            forms=candidate_signals.get("forms", ()),
            latest_filing_date=candidate_signals.get("latest_filing_date"),
            instrument_kind=candidate_signals.get("instrument_kind"),
            sector=candidate_signals.get("sector"),
            has_spac_da=bool(candidate_signals.get("has_spac_da", False)),
            asof=candidate_signals.get("asof"),
            company_name=str(candidate_signals.get("company_name") or ""),
        )
    else:
        sig = candidate_signals

    sources = {str(s).lower() for s in sig.discovery_sources}
    sections = {str(s).lower() for s in sig.corpus_sections}
    forms_upper = {" ".join(str(f).split()).upper() for f in sig.forms if f}
    today = sig.asof or market_today()
    latest_dt = _parse_iso_date(sig.latest_filing_date)
    is_stale = latest_dt is not None and (today - latest_dt).days > _STALE_DAYS

    # --- Tier 3 structural noise gates (collapsed visibly, NEVER dropped) ---
    # 1. Funds / ETFs / spot commodity & crypto grantor trusts route to ETFs rail (and skip grounding).
    if is_etf_or_etp(
        instrument_kind=sig.instrument_kind,
        company_name=sig.company_name,
        sector=sig.sector,
        discovery_sources=sources,
    ):
        return 3

    # 2. Blank-check shells without an announced DA belong in Tier 3; shells WITH a DA go to Tier 2.
    has_da = sig.has_spac_da or ("spac_radar" in sources) or bool(forms_upper & _SPAC_DA_FORMS)
    if (sig.sector or "").strip() == BLANK_CHECKS and not has_da:
        return 3

    # 3. Non-operating-only EFTS mentions with no corpus / ETF / SPAC / tail-sweep corroboration.
    has_non_efts_evidence = bool(
        sources & {"corpus_fts", "corpus_semantic", "etf_holdings", "spac_radar", "tail_sweep"}
    )
    if not has_non_efts_evidence and sig.operating_hits == 0 and sig.non_operating_hits > 0:
        return 3

    # 4. Stale EFTS-only mention (> 24 months old) without current corpus / ETF / SPAC / tail-sweep support.
    if is_stale and not has_non_efts_evidence:
        return 3

    # --- Tier 1: Core Business ---
    has_corpus_core = (
        bool(sources & {"corpus_fts", "corpus_semantic"})
        and (not sections or bool(sections & {"item1", "segment"}))
    ) or (
        "gardener" in sources
        and not has_da
        and "spac_radar" not in sources
        and len(sig.matched_signal_terms) >= 1
    )
    if has_corpus_core:
        return 1
    if "etf_holdings" in sources:
        return 1
    if sig.operating_hits >= 2 and len(sig.matched_signal_terms) >= 1:
        return 1

    # --- Tier 2: Operating Mention / New Entrant ---
    if sig.operating_hits >= 1:
        return 2
    if has_da or "tail_sweep" in sources or bool(forms_upper & _IPO_FORMS):
        return 2
    # Recall-safe fallback when an EFTS hit carried no form metadata (e.g. minimal fixtures):
    if len(sig.matched_signal_terms) >= 1 and sig.non_operating_hits == 0:
        return 2

    # --- Tier 3: Peripheral / Noise ---
    return 3


def classify_inbox_sub_tier(candidate_signals: CandidateSignals) -> SubTier:
    """Classify one Inbox candidate into the deterministic 8-tier matrix (``1a``..``3c``); the full
    specification is ``docs/BUILD_STUDIO.md``, "Inbox decision matrix"."""
    sig = candidate_signals
    sources = {str(s).lower() for s in sig.discovery_sources}
    sections = {str(s).lower() for s in sig.corpus_sections}
    forms_upper = {" ".join(str(f).split()).upper() for f in sig.forms if f}
    today = sig.asof or market_today()
    latest_dt = _parse_iso_date(sig.latest_filing_date)
    is_stale = latest_dt is not None and (today - latest_dt).days > _STALE_DAYS

    # 3a — ETFs, Funds & Spot Commodity/Crypto Grantor Trusts
    if is_etf_or_etp(
        instrument_kind=sig.instrument_kind,
        company_name=sig.company_name,
        sector=sig.sector,
        discovery_sources=sources,
    ):
        return "3a"

    # 3b — Shells (no DA), inactive listings, ticker-less filers, stale (>24m) EFTS-only mentions
    is_blank_check = (sig.sector or "").strip() == BLANK_CHECKS
    has_da = sig.has_spac_da or ("spac_radar" in sources) or bool(forms_upper & _SPAC_DA_FORMS)
    has_non_efts_evidence = bool(
        sources & {"corpus_fts", "corpus_semantic", "etf_holdings", "spac_radar", "tail_sweep"}
    )
    if is_blank_check and not has_da:
        return "3b"
    if (sig.listing_status or "").strip().lower() == "inactive":
        return "3b"
    if sig.ticker is not None and not sig.ticker.strip():
        return "3b"
    if is_stale and not has_non_efts_evidence:
        return "3b"

    # 3c — Non-operating-only EFTS boilerplate (424B2 / 497 / 13F / DEF 14A)
    if not has_non_efts_evidence and sig.operating_hits == 0 and sig.non_operating_hits > 0:
        return "3c"

    has_corpus_core = (
        bool(sources & {"corpus_fts", "corpus_semantic"})
        and (not sections or bool(sections & {"item1", "segment"}))
    ) or (
        "gardener" in sources
        and not has_da
        and "spac_radar" not in sources
        and len(sig.matched_signal_terms) >= 1
    )
    has_etf = "etf_holdings" in sources
    has_signal = len(sig.matched_signal_terms) >= 1
    has_multi_broad = len(sig.matched_broad_terms) >= 2 and sig.operating_hits >= 1
    independent_nets = sum(
        [
            bool(sources & {"efts"}) and sig.operating_hits >= 1,
            has_corpus_core,
            has_etf,
            bool(sources & {"spac_radar", "tail_sweep"}),
        ]
    )
    all_matched = list(dict.fromkeys([*sig.matched_signal_terms, *sig.matched_broad_terms]))
    is_junk_tell = matches_junk_tell(matched_terms=all_matched, company_name=sig.company_name)

    # Off-thesis split: Conflict (2b) vs. Noise & Collisions (3c)
    if sig.off_thesis:
        has_strong_signal = (
            has_corpus_core
            or has_etf
            or (has_signal and (sig.operating_hits >= 1 or sig.non_operating_hits == 0))
            or has_multi_broad
        )
        if has_strong_signal and not is_junk_tell:
            return "2b"
        return "3c"

    # LLM agrees (off_thesis=False): Core (1a/1b) vs. Verify (2a).
    # Blank Checks SPACs with an announced DA always stay in Verify (2a), never auto-promoted to 1a/1b.
    is_core = not (is_blank_check and has_da) and (
        has_corpus_core or (sig.operating_hits >= 2 and has_signal) or independent_nets >= 2
    )
    if is_core:
        if sig.market_cap_usd is not None and sig.market_cap_usd >= LARGE_CAP_CONTEXT_USD:
            return "1b"
        return "1a"

    if (
        sig.operating_hits >= 1
        or has_etf
        or has_da
        or "tail_sweep" in sources
        or bool(forms_upper & _IPO_FORMS)
        or (has_signal and sig.non_operating_hits == 0)
    ):
        return "2a"

    return "3c"


def sub_tier_to_coarse(sub_tier: SubTier) -> int:
    """Map an 8-tier sub-bucket (``1a``..``3c``) to its coarse integer ``triage_tier`` (1, 2, or 3)."""
    if sub_tier in ("1a", "1b"):
        return 1
    if sub_tier in ("2a", "2b"):
        return 2
    return 3


# ---------------------------------------------------------------------------------------------------------
# Discovery payloads & run report
# ---------------------------------------------------------------------------------------------------------


class CandidatePayload(DomainModel):
    """Structured candidate upsert payload ready for ``thesis_candidate`` persistence."""

    security_id: UUID | None = None
    # the bound company's SEC CIK, 10 digits; ``None`` on an unresolved row. Not stored on ``thesis_candidate``: the
    # saved run carries it so a recall re-score can match companies at CIK level (invariant #9)
    cik: str | None = None
    ticker: str | None = None
    name: str
    state: Literal["inbox", "unresolved"] = "inbox"
    triage_tier: int = 2
    proposed_segments: list[str] = Field(default_factory=list)
    discovery_sources: list[str] = Field(default_factory=list)
    matched_terms: list[str] = Field(default_factory=list)
    filing_hit_count: int = 0
    operating_hits: int = 0
    non_operating_hits: int = 0
    latest_filing_date: date | None = None
    latest_form: str | None = None
    evidence_json: dict[str, Any] = Field(default_factory=dict)
    fit_summary: str | None = None
    off_thesis: bool = False
    off_thesis_reason: str | None = None
    est_purity_pct: float | None = None
    est_purity_segment: str | None = None
    est_purity_source_ref: str | None = None
    est_purity_basis: str | None = None


class MultiNetRunReport(DomainModel):
    """Honesty report for one multi-net discovery run."""

    tier1_count: int = 0
    tier2_count: int = 0
    tier3_count: int = 0
    unresolved_count: int = 0
    efts_pages_ok: int = 0
    efts_pages_attempted: int = 0
    efts_failed_terms: list[str] = Field(default_factory=list)
    capped_terms: list[str] = Field(default_factory=list)
    empty_terms: list[str] = Field(default_factory=list)
    corpus_hits: int = 0
    etf_hits: int = 0
    spac_hits: int = 0
    fund_hits: int = 0
    # found by a net but with no company-master row: dropped, never guessed (invariant #11), and counted (#9);
    # the companies are ``MultiNetDiscoveryResult.missing_companies``
    efts_unbound_count: int = 0  # full-text-search filers
    spac_unbound_count: int = 0  # SPAC radar matches
    fund_unbound_count: int = 0  # fund radar tickers
    fund_no_symbol_count: int = 0  # fund radar launches that match the terms and have no symbol yet
    corpus_no_id_count: int = 0  # business-text hits that carried no company id
    etf_nameless_count: int = 0  # unresolved fund holdings with no name to show
    # attached ETFs whose holdings were not read, or were read from a filing that may not be the latest,
    # one "TICKER: reason" line each
    etf_unread: list[str] = Field(default_factory=list)
    # attached ETFs whose CUSIP-to-ticker lookup failed, one "TICKER: reason" line each, with the number of
    # holdings left unanswered: those stay unresolved, and the holdings that were answered bind as usual
    etf_lookup_failed: list[str] = Field(default_factory=list)
    # searches that failed in this run, in fixed plain words: the names they would have found are missing
    failed_nets: list[str] = Field(default_factory=list)
    tail_sweep_status: TailSweepStatus = "skipped"
    # bullet lines of the tail-sweep that did not parse: each still surfaced as an unresolved name (#9)
    tail_unparsed_count: int = 0
    tail_unparsed_lines: list[str] = Field(default_factory=list)  # up to ten, clipped
    # lines of the tail-sweep that name a company outside the list format (no bullet); each one made a row or more
    tail_unbulleted_count: int = 0
    tail_unbulleted_lines: list[str] = Field(default_factory=list)  # up to ten, clipped
    # read from saved runs only, never written: there, such a line made no row
    tail_left_out_count: int = 0
    tail_left_out_lines: list[str] = Field(default_factory=list)
    enriched_count: int = 0  # names whose SEC company details were stored (a steward's run) or read
    # Tier 1 and 2 names whose SEC company details the run asked for (at most ``_MAX_ENRICH_CIKS``) and read
    enrich_attempted: int = 0
    enrich_fetched: int = 0
    # the names asked for and not read, and the Tier 1 and 2 names never asked for ("NAME: reason"): each keeps
    # its place in the run, on the identity already stored
    enrich_unread: list[str] = Field(default_factory=list)
    enrich_skipped: list[str] = Field(default_factory=list)
    enrich_skipped_count: int = 0
    grounded_count: int = 0
    # names sent to the grounding model (at most ``_MAX_GROUND_CANDIDATES``): fewer grounded than attempted means a
    # batch failed or a row was skipped, and those names carry ``grounded: false`` (never shown as screened, #9)
    grounding_attempted: int = 0
    # names that qualified for the grounding model and fell past its limit: kept in their tier, never screened
    grounding_skipped_count: int = 0
    # names screened without their stored business text, because the read of it failed: the model saw only what
    # the search quoted, and no purity could be estimated
    business_text_unread: int = 0
    # the run's own file could not be written, so it is in no past-runs list. Set after the write: always
    # ``False`` in a saved file
    run_not_saved: bool = False


class MultiNetDiscoveryResult(DomainModel):
    """Complete output of ``run_multinet_discovery``. ``missing_companies`` are the companies a net found
    that have no company-list entry, for the caller to record (``workbench/discovery_skip_log.py``).
    """

    candidates: list[CandidatePayload] = Field(default_factory=list)
    report: MultiNetRunReport = Field(default_factory=MultiNetRunReport)
    missing_companies: list[MissingCompany] = Field(default_factory=list)


@dataclass
class _NormalizedTerm:
    term: str
    tier: TermTier
    scope_segment: str | None = None


def _normalize_terms(terms: Sequence[Any], scope_segment: str | None) -> list[_NormalizedTerm]:
    """Normalize ``TermSetEntry``, ``ThesisTerm``, or dict inputs, optionally scoped to one link."""
    all_norm: list[_NormalizedTerm] = []
    for raw in terms:
        if isinstance(raw, Mapping):
            t_str = str(raw.get("term") or "").strip()
            t_tier = raw.get("tier")
            t_seg = raw.get("scope_segment")
        else:
            t_str = str(getattr(raw, "term", "") or "").strip()
            t_tier = getattr(raw, "tier", TermTier.BROAD)
            t_seg = getattr(raw, "scope_segment", None)
        if not t_str:
            continue  # quiet: a blank term has nothing to search for
        tier = (
            t_tier
            if isinstance(t_tier, TermTier)
            else (TermTier.SIGNAL if str(t_tier).lower() == "signal" else TermTier.BROAD)
        )
        seg = str(t_seg).strip() if isinstance(t_seg, str) and t_seg.strip() else None
        all_norm.append(_NormalizedTerm(term=t_str, tier=tier, scope_segment=seg))

    if scope_segment is None:
        return all_norm
    scoped = [t for t in all_norm if t.scope_segment == scope_segment]
    if scoped:
        return scoped
    # Fall back to card-wide umbrella terms if the link has no link-specific terms yet.
    return [t for t in all_norm if t.scope_segment is None] or all_norm


@dataclass
class _CandidateAccum:
    security_id: UUID
    cik: str | None = None
    name: str = ""
    ticker: str | None = None
    discovery_sources: set[str] = field(default_factory=set)
    corpus_sections: set[str] = field(default_factory=set)
    proposed_segments: list[str] = field(default_factory=list)
    matched_terms: set[str] = field(default_factory=set)
    matched_signal_terms: set[str] = field(default_factory=set)
    matched_broad_terms: set[str] = field(default_factory=set)
    filing_hit_count: int = 0
    operating_hits: int = 0
    non_operating_hits: int = 0
    forms: set[str] = field(default_factory=set)
    latest_filing_date: str | None = None
    latest_form: str | None = None
    sample_filings: list[dict[str, str]] = field(default_factory=list)
    corpus_snippet: str | None = None
    etf_weights: list[dict[str, Any]] = field(default_factory=list)
    has_spac_da: bool = False
    spac_source_ref: str | None = None
    fund_source_ref: str | None = None
    tail_role: str | None = None
    tail_line: str | None = None

    def add_segment(self, seg: str | None) -> None:
        if seg and seg not in self.proposed_segments:
            self.proposed_segments.append(seg)


def _merge_efts_into_accum(
    accums: dict[UUID, _CandidateAccum],
    run: DiscoveryRun,
    cik_to_sid: Mapping[str, UUID],
    *,
    signal_set: set[str],
    broad_set: set[str],
    term_to_segments: Mapping[str, set[str]],
    tally: SkipTally[MissingCompany],
) -> int:
    """Bind each EFTS filer by exact CIK; a filer with no master row is dropped (invariant #11) and reported
    to ``tally``. Returns how many were."""
    unbound = 0
    for cik, filer in run.filers.items():
        sid = cik_to_sid.get(cik)
        if sid is None:
            unbound += 1
            sample = filer.sample_filings[0] if filer.sample_filings else {}
            tally.add(
                MissingCompany(
                    DISCOVERY_NO_ENTRY,
                    FOUND_BY_EFTS,
                    cik=cik,
                    ticker=filer.ticker,
                    name=filer.name or None,
                    form=sample.get("form") or filer.latest_form,
                    filed=listed_date(sample.get("file_date") or filer.latest_filing_date),
                    accession=sample.get("accession") or None,
                )
            )
            continue
        acc = accums.get(sid)
        if acc is None:
            acc = _CandidateAccum(security_id=sid, cik=cik, name=filer.name, ticker=filer.ticker)
            accums[sid] = acc
        elif not acc.cik:
            acc.cik = cik
        acc.discovery_sources.add("efts")
        acc.matched_terms.update(filer.keywords)
        acc.matched_signal_terms.update(filer.keywords & signal_set)
        acc.matched_broad_terms.update(filer.keywords & broad_set)
        acc.filing_hit_count += filer.hit_count
        acc.operating_hits += filer.operating_hits
        acc.non_operating_hits += filer.non_operating_hits
        acc.forms.update(filer.forms)
        if filer.latest_filing_date and (
            acc.latest_filing_date is None or filer.latest_filing_date > acc.latest_filing_date
        ):
            acc.latest_filing_date = filer.latest_filing_date
            acc.latest_form = filer.latest_form
        elif acc.latest_form is None and filer.latest_form:
            acc.latest_form = filer.latest_form
        for sf in filer.sample_filings:
            if sf not in acc.sample_filings and len(acc.sample_filings) < 3:
                acc.sample_filings.append(sf)
        for kw in sorted(filer.keywords):
            for seg in sorted(term_to_segments.get(kw.casefold(), ())):
                acc.add_segment(seg)
    return unbound


def _run_corpus_net(
    conn: psycopg.Connection,
    thesis: Thesis,
    active_terms: Sequence[_NormalizedTerm],
    *,
    scope_segment: str | None,
    data_tenant_id: UUID,
    accums: dict[UUID, _CandidateAccum],
    report: MultiNetRunReport | None = None,
) -> int:
    """Net 2: Local SEC business corpus hybrid search. Fail-open: a failed or missing search, or one whose
    by-meaning half got no vector, is named in ``report.failed_nets``, and a hit with no company id is
    counted (#9)."""
    try:
        search_mod = importlib.import_module("corpus.search")
        hybrid_search = getattr(search_mod, "hybrid_search", None)
    except Exception:  # noqa: BLE001  # quiet: named in failed_nets just below
        hybrid_search = None
    if not callable(hybrid_search):
        if report is not None:
            report.failed_nets.append("business-text search (not available)")
        return 0

    # Build one query per target link (or one narrative query when the card has no links yet).
    queries: list[tuple[str | None, str]] = []
    segs = [s for s in (thesis.segments or []) if scope_segment is None or s.label == scope_segment]
    terms_by_seg: dict[str | None, list[str]] = {}
    for t in active_terms:
        terms_by_seg.setdefault(t.scope_segment, []).append(t.term)

    if segs:
        for seg in segs:
            parts = [seg.label]
            if seg.descriptor:
                parts.append(seg.descriptor)
            parts.extend(terms_by_seg.get(seg.label, []))
            queries.append((seg.label, " ".join(parts)))
    else:
        queries.append(
            (
                scope_segment,
                f"{thesis.narrative} {' '.join(t.term for t in active_terms[:10])}".strip(),
            )
        )

    hits_count = 0
    run_queries = [(seg, q) for seg, q in queries if q.strip()]
    failed_queries = 0
    no_id = 0
    words_only: set[str] = set()  # the queries the embedding provider gave no vector for

    def _search(query: str, **kw: Any) -> Any:
        with watch_failures() as failed:
            found = hybrid_search(conn, query, **kw)
        if failed:
            words_only.add(query)
        return found

    for seg_label, query_text in run_queries:
        try:
            with _savepoint(conn):
                hits = _search(query_text, tenant_id=data_tenant_id)
        except TypeError:  # quiet: tried again without the tenant; a second failure is counted
            try:
                with _savepoint(conn):
                    hits = _search(query_text)
            except Exception as exc:  # noqa: BLE001
                _log.warning("discovery_v2: corpus search failed (fail-open): %s", exc)
                failed_queries += 1
                continue
        except Exception as exc:  # noqa: BLE001
            _log.warning("discovery_v2: corpus search failed (fail-open): %s", exc)
            failed_queries += 1
            continue

        for h in hits or []:
            sid = (
                h.get("security_id") if isinstance(h, Mapping) else getattr(h, "security_id", None)
            )
            if not isinstance(sid, UUID):
                no_id += 1
                continue
            hits_count += 1
            acc = accums.setdefault(sid, _CandidateAccum(security_id=sid))
            source_kind = h.get("source") if isinstance(h, Mapping) else getattr(h, "source", None)
            fts_rank = h.get("fts_rank") if isinstance(h, Mapping) else getattr(h, "fts_rank", None)
            sem_rank = (
                h.get("semantic_rank")
                if isinstance(h, Mapping)
                else getattr(h, "semantic_rank", None)
            )
            fts_score = (
                h.get("fts_score") if isinstance(h, Mapping) else getattr(h, "fts_score", None)
            )
            sem_score = (
                h.get("semantic_score")
                if isinstance(h, Mapping)
                else getattr(h, "semantic_score", None)
            )
            has_fts = fts_rank is not None or bool(fts_score)
            has_sem = sem_rank is not None or bool(sem_score)
            if source_kind in ("corpus_fts", "corpus_semantic"):
                acc.discovery_sources.add(str(source_kind))
            else:
                if has_fts:
                    acc.discovery_sources.add("corpus_fts")
                if has_sem:
                    acc.discovery_sources.add("corpus_semantic")
                if not has_fts and not has_sem:
                    acc.discovery_sources.add("corpus_fts")
            section = (
                h.get("matched_section") or h.get("section")
                if isinstance(h, Mapping)
                else (getattr(h, "matched_section", None) or getattr(h, "section", None))
            )
            if section:
                acc.corpus_sections.add(str(section).lower())
            snippet = (
                h.get("matched_excerpt") or h.get("snippet") or h.get("chunk_text")
                if isinstance(h, Mapping)
                else (
                    getattr(h, "matched_excerpt", None)
                    or getattr(h, "snippet", None)
                    or getattr(h, "chunk_text", None)
                )
            )
            if isinstance(snippet, str) and snippet.strip() and not acc.corpus_snippet:
                acc.corpus_snippet = snippet.strip()[:400]
            acc.add_segment(seg_label)
    if report is not None:
        report.corpus_no_id_count += no_id
        if failed_queries:
            report.failed_nets.append(
                f"business-text search ({failed_queries} of {len(run_queries)} queries)"
            )
        if words_only:
            report.failed_nets.append(
                f"business-text search by meaning ({len(words_only)} of {len(run_queries)} queries)"
            )
    return hits_count


def _run_etf_net(
    conn: psycopg.Connection,
    edgar: Any,
    etf_ids: Sequence[UUID],
    *,
    data_tenant_id: UUID,
    accums: dict[UUID, _CandidateAccum],
    report: MultiNetRunReport | None = None,
) -> tuple[int, list[CandidatePayload]]:
    """Net 3: ETF N-PORT holdings overlap for attached thematic ETFs (fail-open per ETF).

    An ETF not read, or read from a filing maybe not its latest, is named in ``report.etf_unread``,
    a failed CUSIP lookup in ``report.etf_lookup_failed``; a nameless unresolved holding is counted (#9).
    Unresolved holdings merge on the Inbox's own key for an unbound row, keeping every fund's weight.
    """
    if not etf_ids or edgar is None:
        return 0, []
    allow_live = bool(getattr(edgar, "allow_live", False))
    etf_secs = master.get_many(conn, etf_ids, tenant_id=data_tenant_id)
    hits_count = 0
    unresolved_by_key: dict[tuple[str, str], CandidatePayload] = {}
    unread: list[str] = []
    lookup_failed: list[str] = []
    nameless = 0

    for etf_sid in dict.fromkeys(etf_ids):
        sec = etf_secs.get(etf_sid)
        if sec is None:
            unread.append("an attached ETF: not in the company master")
            continue
        if not sec.ticker:
            unread.append(f"{sec.name or 'an attached ETF'}: no ticker")
            continue
        try:
            ident = fund_tickers.resolve(sec.ticker, allow_live=allow_live)
            if ident is None:
                unread.append(f"{sec.ticker}: no fund series found for the ticker")
                continue
            undated: SkipTally[Skip] = SkipTally()
            dropped: list[str] = []  # listed filings with no accession or trust link
            passed_over: list[str] = []  # listed filings read and not usable
            found = nport.latest_nport_holdings(
                edgar,
                ident.series_id,
                skips=undated.reporter(security_id=etf_sid, ticker=sec.ticker),
                dropped=dropped,
                passed_over=passed_over,
            )
            no_link = (
                f"{len(dropped)} listed N-PORT filing{'' if len(dropped) == 1 else 's'} had no "
                "accession number or trust link"
            )
            if found is None and passed_over:
                unread.append(
                    f"{sec.ticker}: no N-PORT holdings filing could be used "
                    f"({', '.join(passed_over)})"
                )
                continue
            if found is None:
                unread.append(
                    f"{sec.ticker}: no N-PORT holdings filing "
                    + ("with a readable date" if len(undated) else "found")
                    + (f" ({no_link})" if dropped else "")
                )
                continue
            ref, holdings_report = found
            cusips = [h.cusip for h in holdings_report.holdings if not h.ticker and h.cusip]
            cusip_tickers: dict[str, str] = {}
            if cusips:
                try:
                    cusip_tickers = figi.map_cusip(cusips, allow_live=allow_live)
                except (
                    Exception
                ) as exc:  # noqa: BLE001 — keep ticker-bearing holdings on FIGI fault
                    _log.warning(
                        "discovery_v2: OpenFIGI CUSIP map failed for %s: %s", sec.ticker, exc
                    )
                    left = len(cusips)
                    if isinstance(exc, figi.CusipLookupIncomplete):  # use the answers it did get
                        cusip_tickers = exc.mapped
                        left = sum(1 for c in cusips if c.strip().upper() in exc.unanswered)
                    lookup_failed.append(
                        f"{sec.ticker}: the ticker lookup failed for {left} "
                        f"holding{'' if left == 1 else 's'}"
                    )
            tickers = [h.ticker for h in holdings_report.holdings if h.ticker] + list(
                cusip_tickers.values()
            )
            if tickers:
                with _savepoint(conn):
                    master_ids = master.ids_for_tickers(conn, tickers, tenant_id=data_tenant_id)
            else:
                master_ids = {}
            overlap = etf_overlap.classify(
                holdings_report.holdings, master_ids, set(), cusip_tickers=cusip_tickers
            )
        except Exception as exc:  # noqa: BLE001 — fail-open per ETF
            _log.warning(
                "discovery_v2: ETF N-PORT net failed for %s (%s): %s", sec.ticker, etf_sid, exc
            )
            unread.append(f"{sec.ticker}: the holdings could not be read")
            continue
        doubts: list[str] = []  # one line per fund: the report counts the lines as funds
        if len(undated):
            accs = ", ".join(s.accession for s in undated)
            doubts.append(f"the filing date of N-PORT {accs} could not be read")
        if dropped:
            doubts.append(no_link)
        doubts += passed_over
        if doubts:
            unread.append(
                f"{sec.ticker}: {' and '.join(doubts)}, so the holdings "
                f"filed {ref.filed.isoformat()} were used and may be older"
            )

        for holding, sid in (*overlap.held, *overlap.available):
            hits_count += 1
            acc = accums.setdefault(sid, _CandidateAccum(security_id=sid))
            acc.discovery_sources.add("etf_holdings")
            acc.etf_weights.append(
                {
                    "etf_ticker": sec.ticker,
                    "pct_val": holding.pct_val,
                    "report_date": (
                        holdings_report.report_date.isoformat()
                        if holdings_report.report_date
                        else None
                    ),
                    "source_ref": ref.index_url,
                }
            )
        for holding in overlap.unresolved:
            h_name = (holding.name or "").strip()
            if not h_name:
                nameless += 1
                continue
            weight = {
                "etf_ticker": sec.ticker,
                "pct_val": holding.pct_val,
                "cusip": holding.cusip,
                "isin": holding.isin,
                "source_ref": ref.index_url,
            }
            ukey = ((holding.ticker or "").strip().upper(), h_name.casefold())
            existing = unresolved_by_key.get(ukey)
            if existing is not None:
                existing.evidence_json["etf_weights"].append(weight)
                continue  # quiet: merged into the row that already holds this name
            unresolved_by_key[ukey] = CandidatePayload(
                security_id=None,
                ticker=holding.ticker,
                name=h_name,
                state="unresolved",
                triage_tier=2,
                discovery_sources=["etf_holdings"],
                evidence_json={"etf_weights": [weight]},
            )
    if report is not None:
        report.etf_unread.extend(unread)
        report.etf_lookup_failed.extend(lookup_failed)
        report.etf_nameless_count += nameless
    return hits_count, list(unresolved_by_key.values())


def _run_radar_nets(
    conn: psycopg.Connection,
    thesis: Thesis,
    active_terms: Sequence[_NormalizedTerm],
    *,
    data_tenant_id: UUID,
    workspace_tenant_id: UUID,
    accums: dict[UUID, _CandidateAccum],
    report: MultiNetRunReport | None = None,
    tally: SkipTally[MissingCompany] | None = None,
) -> tuple[int, int]:
    """Net 4: SPAC Radar DA matches and Fund Radar launches (DB-only, fail-open). A match with no
    master row is counted and reported to ``tally``, and a failed read is named in
    ``report.failed_nets`` (#9)."""
    spac_hits = 0
    fund_hits = 0

    # --- SPAC Radar matches persisted for this thesis ---
    try:
        with _savepoint(conn):
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT DISTINCT ON (m.accession) m.cik, m.accession, m.matched_signal, m.matched_broad, "
                    "m.source_ref, m.valid_from, "
                    "(SELECT e.company_name FROM fact_spac_event e WHERE e.tenant_id = %s AND e.cik = m.cik "
                    " ORDER BY e.recorded_at DESC, e.id LIMIT 1) AS company_name "
                    "FROM fact_spac_match m "
                    "WHERE m.tenant_id = %s AND m.thesis_id = %s "
                    "ORDER BY m.accession, m.recorded_at DESC",
                    (data_tenant_id, workspace_tenant_id, thesis.id),
                )
                spac_rows = list(cur.fetchall())
            cik_ids = (
                master.ids_for_ciks(
                    conn,
                    [r["cik"] for r in spac_rows if r.get("cik")],
                    tenant_id=data_tenant_id,
                )
                if spac_rows
                else {}
            )
        if spac_rows:
            for r in spac_rows:
                cik = r.get("cik")
                sid = cik_ids.get(cik) if cik else None
                if sid is None:
                    if tally is not None:
                        tally.add(
                            MissingCompany(
                                DISCOVERY_NO_ENTRY,
                                FOUND_BY_SPAC,
                                cik=cik,
                                name=r.get("company_name"),
                                filed=r.get("valid_from"),
                                accession=r.get("accession"),
                            )
                        )
                    if report is not None:
                        report.spac_unbound_count += 1
                    continue
                spac_hits += 1
                acc = accums.setdefault(sid, _CandidateAccum(security_id=sid, cik=cik))
                acc.discovery_sources.add("spac_radar")
                acc.has_spac_da = True
                acc.spac_source_ref = r.get("source_ref") or acc.spac_source_ref
                for t in r.get("matched_signal") or []:
                    acc.matched_terms.add(t)
                    acc.matched_signal_terms.add(t)
                for t in r.get("matched_broad") or []:
                    acc.matched_terms.add(t)
                    acc.matched_broad_terms.add(t)
                vf = r.get("valid_from")
                if isinstance(vf, date):
                    ds = vf.isoformat()
                    if acc.latest_filing_date is None or ds > acc.latest_filing_date:
                        acc.latest_filing_date = ds
    except Exception as exc:  # noqa: BLE001 — fail-open
        _log.warning("discovery_v2: SPAC radar net skipped (%s: %s)", type(exc).__name__, exc)
        if report is not None:
            report.failed_nets.append("SPAC radar")

    # --- Fund Radar launches matching the card's active terms ---
    try:
        term_entries = [TermSetEntry(term=t.term, tier=t.tier) for t in active_terms]
        if term_entries:
            with _savepoint(conn):
                views = fund_repo.series_views(conn, tenant_id=data_tenant_id, launches_only=True)
                symbols = fund_repo.symbol_rows(conn, tenant_id=data_tenant_id)
                sym_by_series: dict[str, list[str]] = {}
                for sr in symbols:
                    if sr.series_id and sr.symbol:
                        sym_by_series.setdefault(sr.series_id, []).append(sr.symbol.upper())

                matched_tickers: dict[str, tuple[list[str], list[str], str]] = {}
                view_by_ticker: dict[str, fund_repo.SeriesView] = {}
                no_symbol: set[str] = set()  # by series: one launch can be in several filings
                for v in views:
                    if v.private_to_public:
                        continue  # quiet: an old fund going public, not a launch
                    sig_hit, brd_hit = matcher.match_term_set(v.series_name, term_entries)
                    if not sig_hit and not brd_hit:
                        continue  # quiet: the fund's name matches none of the card's terms
                    tkrs = sym_by_series.get(v.series_id or "", [])
                    if not tkrs:
                        no_symbol.add(v.series_key)
                    for tkr in tkrs:
                        matched_tickers.setdefault(
                            tkr, (list(sig_hit), list(brd_hit), v.source_ref)
                        )
                        view_by_ticker.setdefault(tkr, v)
                tkr_ids = (
                    master.ids_for_tickers(conn, matched_tickers.keys(), tenant_id=data_tenant_id)
                    if matched_tickers
                    else {}
                )
            unbound_funds = [t for t in matched_tickers if t not in tkr_ids]
            if tally is not None:
                for t in unbound_funds:
                    v = view_by_ticker[t]
                    tally.add(
                        MissingCompany(
                            DISCOVERY_NO_ENTRY,
                            FOUND_BY_FUND,
                            ticker=t,
                            name=v.series_name,
                            form=v.form,
                            filed=v.public_date,
                            accession=v.accession,
                        )
                    )
            if report is not None:
                report.fund_unbound_count += len(unbound_funds)
                report.fund_no_symbol_count += len(no_symbol)
            for tkr, sid in tkr_ids.items():
                sig_hit, brd_hit, sref = matched_tickers[tkr]
                fund_hits += 1
                acc = accums.setdefault(sid, _CandidateAccum(security_id=sid, ticker=tkr))
                acc.discovery_sources.add("fund_radar")
                acc.fund_source_ref = sref
                acc.matched_terms.update(sig_hit)
                acc.matched_terms.update(brd_hit)
                acc.matched_signal_terms.update(sig_hit)
                acc.matched_broad_terms.update(brd_hit)
    except Exception as exc:  # noqa: BLE001 — fail-open
        _log.warning("discovery_v2: Fund radar net skipped (%s: %s)", type(exc).__name__, exc)
        if report is not None:
            report.failed_nets.append("fund radar")

    return spac_hits, fund_hits


@dataclass(frozen=True)
class _TailEntry:
    """One company line of the tail-sweep. ``ticker`` binds by exact match against the master
    (invariant #11); ``listing`` is a no-ticker marker or a non-US listing kept as evidence; ``raw``
    is the line as written (clipped), set when it did not parse (``unread``) or had no bullet; ``line``
    is always the line."""

    name: str
    ticker: str | None
    role: str | None
    listing: str | None = None
    raw: str | None = None
    unread: bool = False
    line: str = ""


def _join_text(joiner: str, *parts: str | None) -> str | None:
    """The distinct non-empty parts, in order; ``None`` when there are none."""
    pieces = [piece for part in parts if part for piece in part.split(joiner)]
    return joiner.join(dict.fromkeys(pieces)) or None


def _merge_entries(first: _TailEntry, again: _TailEntry) -> _TailEntry:
    """Two entries for one ticker, or one name with none -> one, keeping both roles, listings and lines."""
    return replace(
        first,
        role=_join_text("; ", first.role, again.role),
        listing=_join_text("; ", first.listing, again.listing),
        raw=again.raw if again.unread and not first.unread else first.raw or again.raw,
        unread=first.unread or again.unread,
        line=_join_text(" / ", first.line, again.line) or "",
    )


def _parse_ticker_spec(content: str) -> tuple[str | None, str | None] | None:
    """Read one parenthetical as a ticker spec, ``(ticker, listing)``, or ``None`` when it is not
    one. A bare or US-exchange ticker binds; a no-ticker marker gives ``(None, marker)``; a non-US
    exchange symbol gives ``(None, "TSX: ABC")``. Of several specs, the first US-bindable one wins.
    """
    text = content.strip()
    if not text:
        return None
    if _TAIL_NO_TICKER_RE.match(text):
        return None, text
    splitter = (
        r";|\s/\s|," if text.count(":") > 1 else r";|\s/\s"
    )  # "NASDAQ: X, TSX: Y" splits on commas
    parts = [p.strip() for p in re.split(splitter, text) if p.strip()]
    if len(parts) > 1:
        specs = [_parse_ticker_spec(p) for p in parts]
        found = [sp for sp in specs if sp is not None]
        for sp in found:
            if sp[0] is not None:
                return sp
        return found[0] if found else None
    m = re.match(r"^([A-Za-z][A-Za-z .]{0,24}?)\s*:\s*(\S+)$", text)  # EXCHANGE: TICKER
    if m is None:
        m2 = re.match(r"^(\S+)\s*,\s*([A-Za-z][A-Za-z .]{0,24})$", text)  # TICKER, EXCHANGE
        if m2 is not None:
            exchange, sym = m2.group(2), m2.group(1)
        else:
            # every short upper-case word may be a listed symbol (USA, IPO, NA are), so none is refused here;
            # a label like ``(ADR)`` beside the real ticker loses to the LAST parenthetical (the line parser)
            if _TAIL_TICKER_RE.match(text):
                return text, None
            return None
    else:
        exchange, sym = m.group(1), m.group(2)
    sym = sym.strip().upper()
    if not _TAIL_TICKER_RE.match(sym):
        return None
    if " ".join(exchange.upper().split()) in _US_EXCHANGES:
        return sym, None
    return None, f"{' '.join(exchange.split())}: {sym}"


def _clean_tail_name(text: str) -> str:
    return " ".join(text.replace("**", "").replace("__", "").strip(" *_-—–:").split())


def _masked(text: str) -> str:
    """``text`` with every parenthetical blanked, positions kept, so a separator inside one is not found."""
    return _TAIL_PAREN_RE.sub(lambda m: "\0" * len(m.group(0)), text)


def _symbol_parens(text: str) -> list[re.Match[str]]:
    """The parentheticals that read as a ticker, a listing or a no-ticker marker, type labels left out."""
    return [
        m
        for m in _TAIL_PAREN_RE.finditer(text)
        if m.group(1).strip().upper() not in _TAIL_TYPE_LABELS and _parse_ticker_spec(m.group(1))
    ]


def _starts_company(text: str) -> bool:
    """Whether the text after a role's semicolon is another company line: a short name, its own ticker or
    listing, then its own separator. A lower-case start is a clause of the role."""
    sep = _TAIL_SEP_RE.search(_masked(text))
    if sep is None:
        return False
    head = text[: sep.start()]
    symbols = [m for m in _symbol_parens(head) if not _TAIL_NO_TICKER_RE.match(m.group(1).strip())]
    if not symbols or _TAIL_PAREN_RE.sub("", head[symbols[-1].end() :]).strip():
        return False
    words = _TAIL_PAREN_RE.sub(" ", head[: symbols[0].start()]).split()
    return 0 < len(words) <= _TAIL_LOOSE_NAME_WORDS and bool(re.search(r"[A-Z0-9]", words[0]))


def _split_head(text: str) -> list[str]:
    """``A (X), B (Y) and C (Z) — role`` -> one ``Name (TICKER) — role`` per company. Every piece holds a
    symbol of its own, and the last piece holds the one the unsplit line reads as its ticker."""
    sep = _TAIL_SEP_RE.search(_masked(text))
    head, tail = (text[: sep.start()], text[sep.start() :]) if sep else (text, "")
    symbols = _symbol_parens(head)
    pieces: list[str] = []
    start = 0
    for m in _TAIL_PAREN_RE.finditer(head):
        join = _TAIL_JOIN_RE.match(head, m.end())
        following = next((x for x in symbols if join and x.start() >= join.end()), None)
        if join is None or following is None:
            continue  # quiet: no other company starts here; the text stays in this piece
        words = re.findall(r"[^\W_]+", head[join.end() : following.start()].lower())
        named = any(len(w) > 1 and w not in _TAIL_SUFFIX_WORDS for w in words)
        if named and any(start <= x.start() < m.end() for x in symbols):
            pieces.append(head[start : m.end()] + tail)
            start = join.end()
    return [*pieces, head[start:] + tail]


def _split_companies(body: str) -> list[str]:
    """One line's body -> a body per company it names with a symbol; the line itself when it names one. A
    company named inside a role stays there, except after a semicolon as a full ``Name (TICKER) — role``.
    """
    masked = _masked(body)
    sep = _TAIL_SEP_RE.search(masked)
    out: list[str] = []
    start = 0
    for semi in re.finditer(";", masked):
        if sep is None or semi.start() < sep.end():
            continue  # quiet: before the role, a semicolon joins names (_split_head)
        join = _TAIL_JOIN_RE.match(body, semi.start())
        after = join.end() if join else semi.end()
        if _starts_company(body[after:]):
            out += _split_head(body[start : semi.start()])
            start = after
    return out + _split_head(body[start:])


def _parse_tail_line(body: str, raw: str) -> _TailEntry:
    """One bullet's body -> an entry. The role separator is the first dash or colon outside
    parentheses; the last recognized parenthetical before it is the ticker (a security-type label
    beside another ticker never binds, invariant #11). With none before it, only a no-ticker marker
    after it reads; anything else is unread: a cleaned name, no ticker, the raw line kept."""
    parens = list(_TAIL_PAREN_RE.finditer(body))
    sep = _TAIL_SEP_RE.search(_masked(body))
    cut = sep.start() if sep else len(body)
    role_text = body[sep.end() :] if sep else ""
    before = [(m, sp) for m in parens if m.end() <= cut if (sp := _parse_ticker_spec(m.group(1)))]
    if before:
        # a type label beside a real ticker is not the ticker: ``Acme (ACMB) (ADR)`` reads ACMB
        labels = [
            m
            for m, _ in before
            if m.group(1).strip().upper() in _TAIL_TYPE_LABELS and len(before) > 1
        ]
        real = [(m, sp) for m, sp in before if m not in labels]
        if not real:  # only labels: the last one stands as the symbol, the others stay in the name
            real, labels = [before[-1]], []
        m, (ticker, listing) = real[-1]
        head = body[:cut]
        for gone in sorted([m, *labels], key=lambda x: x.start(), reverse=True):
            head = head[: gone.start()] + " " + head[gone.end() :]
        name = _clean_tail_name(head) or (ticker or "")
        if name:
            return _TailEntry(
                name=name[:_TAIL_NAME_CLIP],
                ticker=ticker,
                role=_clean_tail_name(role_text) or None,
                listing=listing,
            )
    after = [(m, sp) for m in parens if m.start() >= cut if (sp := _parse_ticker_spec(m.group(1)))]
    if after and all(sp[0] is None for _, sp in after):
        m, (_, listing) = after[0]
        name = _clean_tail_name(body[:cut])
        role = _clean_tail_name(_TAIL_PAREN_RE.sub(" ", role_text))
        if name:
            return _TailEntry(
                name=name[:_TAIL_NAME_CLIP], ticker=None, role=role or None, listing=listing
            )
    first_paren = parens[0].start() if parens else len(body)
    name = _clean_tail_name(body[: min(cut, first_paren)]) or _clean_tail_name(body)
    role = _clean_tail_name(role_text.split("(", 1)[0]) if sep else ""
    return _TailEntry(
        name=name[:_TAIL_NAME_CLIP], ticker=None, role=role or None, raw=raw, unread=True
    )


def _parse_tail_sweep_lines(synthesis: str | None) -> tuple[list[_TailEntry], list[str]]:
    """The companies of a tail-sweep's bullets, and the raw lines of the entries that did not parse. An
    unparsed bullet becomes an entry with a cleaned name, no ticker and its raw line (invariant #9). A line
    that names several companies gives one entry each. Entries merge by ticker, else by name, in any case.
    """
    if not synthesis or not synthesis.strip():
        return [], []
    out: list[_TailEntry] = []
    at: dict[tuple[bool, str], int] = {}
    for line in synthesis.splitlines():
        b = _TAIL_BULLET_RE.match(line)
        if not b:
            continue  # quiet: a company line with no bullet is read by _parse_unbulleted_lines
        body = b.group(1).replace("**", "").replace("__", "")
        if not re.search(r"[A-Za-z0-9]", body):
            continue  # quiet: a bare rule or a stray marker: nothing to show
        raw = line.strip()[:_TAIL_RAW_CLIP]
        for part in _split_companies(body):
            entry = replace(_parse_tail_line(part, raw), line=raw)
            key = (entry.ticker is not None, (entry.ticker or entry.name).casefold())
            if key not in at:
                at[key] = len(out)
                out.append(entry)
            else:  # the same company again: one entry, with both texts
                out[at[key]] = _merge_entries(out[at[key]], entry)
    return out, [e.raw for e in out if e.unread and e.raw]


def _table_cells(line: str) -> list[str] | None:
    """The cells of a table row, or ``None`` when the line is not one."""
    text = line.replace("**", "").replace("__", "").strip()
    return [c.strip() for c in text.strip("|").split("|")] if text.startswith("|") else None


def _ticker_column(cells: list[str]) -> int | None:
    """The column a table's header row calls its ticker, or ``None`` when the row is not a header."""
    return next((i for i, c in enumerate(cells) if c.casefold() in {"ticker", "symbol"}), None)


def _parse_table_row(cells: list[str], ticker_col: int | None, raw: str) -> _TailEntry | None:
    """A table row -> an entry, ``None`` when no cell holds a symbol or a no-ticker marker. The header's ticker
    column decides the symbol. Without it, two cells that both look like symbols are unread: choosing one
    would guess an identity (invariant #11). The cells before the symbol are the name."""
    specs: dict[int, tuple[str | None, str | None]] = {}
    headed = unread = False
    if ticker_col is not None and ticker_col < len(cells):
        if (sp := _parse_ticker_spec(cells[ticker_col])) is not None:
            specs, headed = {ticker_col: sp}, True
    if not headed:
        for i, cell in enumerate(cells[1:], start=1):
            if cell not in _TAIL_HEADING_WORDS and (sp := _parse_ticker_spec(cell)) is not None:
                specs[i] = sp
        # a no-ticker word beside a symbol is part of the role, as it is after a bullet's separator
        symbols = {
            i: sp for i, sp in specs.items() if sp[0] or not _TAIL_NO_TICKER_RE.match(sp[1] or "")
        }
        # a symbol outside the header's own ticker column is not the ticker
        unread = len(set(symbols.values())) > 1 or (bool(symbols) and ticker_col is not None)
        specs = symbols or dict(list(specs.items())[:1])
    if not specs:
        return None
    at = max(specs) if unread else min(specs)
    ticker, listing = (None, None) if unread else specs[at]
    before = [i for i in range(at + unread) if re.search(r"[A-Za-z]", cells[i])]
    after = [i for i in range(at + 1, len(cells)) if re.search(r"[A-Za-z]", cells[i])]
    named = before or after[:1]
    name = " · ".join(filter(None, (_clean_tail_name(cells[i]) for i in named))) or ticker
    if not name:
        return None
    role = "; ".join(cells[i] for i in after if i not in named)
    return _TailEntry(
        name=name[:_TAIL_NAME_CLIP],
        ticker=ticker,
        role=role or None,
        listing=listing,
        raw=raw,
        unread=unread,
    )


def _parse_loose_line(line: str, raw: str) -> _TailEntry | None:
    """A short ``Name (TICKER)`` that ends there or goes on after a separator or comma -> an entry; ``None`` for
    a heading or a sentence. The ticker is kept to bind only when a role follows: without one the line may be a
    heading whose abbreviation is some company's symbol, so the symbol is evidence only (invariant #11).
    """
    text = line.replace("**", "").replace("__", "").strip()
    for m in _TAIL_PAREN_RE.finditer(text):
        inner = m.group(1)
        spec = _parse_ticker_spec(inner)
        if spec is None or inner.upper() in _TAIL_HEADING_WORDS:
            continue  # quiet: no symbol here, or a heading's word
        rest = _TAIL_PAREN_RE.sub("", text[m.end() :])
        ends = not rest.strip(" .:")
        if not (ends or rest.lstrip().startswith(",") or _TAIL_SEP_RE.match(rest)):
            continue  # quiet: the parenthesis sits in a sentence
        ticker, listing = spec
        if ends and ticker is None:
            # A marker alone cannot be told from a heading ("Mentioned for completeness (private):"). An
            # exchange with a symbol can; the reader upper-cases the symbol, so check it was written so.
            symbol = (listing or "").rsplit(": ", 1)[-1]
            if _TAIL_NO_TICKER_RE.match(listing or "") or symbol not in inner:
                continue  # quiet: may be a heading: a known limit (docs/BUILD_STUDIO.md)
        if ticker is not None and not re.search(r"\w", rest):
            ticker, listing = None, ticker
        name = _clean_tail_name(text[: m.start()])
        if name and len(name.split()) <= _TAIL_LOOSE_NAME_WORDS:
            return _TailEntry(
                name=name[:_TAIL_NAME_CLIP],
                ticker=ticker,
                role=_clean_tail_name(rest.lstrip(" ,")) or None,
                listing=listing,
                raw=raw,
            )
    return None


def _parse_loose_companies(line: str, raw: str) -> list[_TailEntry]:
    """Every company of a line with no bullet, each read by ``_parse_loose_line``. The ticker the unsplit line
    binds always stays bound; where no role follows, the others are evidence only (invariant #11).
    """
    text = line.replace("**", "").replace("__", "").strip()
    whole = _parse_loose_line(text, raw)
    parts = _split_companies(text)
    if len(parts) == 1:
        return [whole] if whole else []
    found = [e for part in parts if (e := _parse_loose_line(part, raw)) is not None]
    if whole is None or any(e.ticker == whole.ticker and e.listing == whole.listing for e in found):
        return found
    symbol = whole.ticker or whole.listing
    return [whole, *(e for e in found if symbol not in (e.ticker, e.listing))]


def _parse_several_in_a_cell(cells: list[str], raw: str) -> list[_TailEntry]:
    """The companies of the first table cell that names several (``A (X), B (Y)``); the cells after it are the
    role. Empty when no cell does."""
    for i, cell in enumerate(cells):
        if len(_split_companies(cell)) > 1:
            role = "; ".join(c for c in cells[i + 1 :] if re.search(r"[A-Za-z]", c))
            return _parse_loose_companies(f"{cell} — {role}" if role else cell, raw)
    return []


def _parse_unbulleted_lines(synthesis: str | None, known: Iterable[str]) -> list[_TailEntry]:
    """The companies named outside the bullet format, once each, unless ``known`` (the tickers already in the
    run) has them. Every entry carries its raw line: the shape match is looser than a bullet."""
    seen = {k.casefold() for k in known}
    at: dict[tuple[bool, str], int] = {}
    out: list[_TailEntry] = []
    ticker_col: int | None = None  # of the table being read
    for line in (synthesis or "").splitlines():
        cells = _table_cells(line)
        if cells is None:
            ticker_col = None
        elif (col := _ticker_column(cells)) is not None:
            ticker_col = col
            continue  # quiet: a table's header row names no company
        if _TAIL_BULLET_RE.match(line):
            continue  # quiet: a bullet is _parse_tail_sweep_lines' own
        raw = line.strip()[:_TAIL_RAW_CLIP]
        if cells is None:
            entries = _parse_loose_companies(line, raw)
        elif (row := _parse_table_row(cells, ticker_col, raw)) is not None:
            entries = [row]
        else:
            entries = _parse_several_in_a_cell(cells, raw)
        for entry in entries:  # none for a heading, a sentence or a rule
            symbol = (entry.ticker or entry.listing or "").casefold()
            key = (entry.ticker is not None, (entry.ticker or entry.name).casefold())
            entry = replace(entry, line=raw)
            if key in at:
                out[at[key]] = _merge_entries(out[at[key]], entry)
            elif symbol not in seen:  # else the run already has this symbol
                at[key] = len(out)
                out.append(entry)
                # a symbol kept as evidence is not added: a later line may bind it
                if entry.ticker is not None:
                    seen.add(symbol)
    return out


def _parse_tail_sweep_entries(synthesis: str | None) -> list[tuple[str, str | None, str | None]]:
    """``(name, ticker_or_none, role_note_or_none)`` for every company line (``_parse_tail_sweep_lines``)."""
    return [(e.name, e.ticker, e.role) for e in _parse_tail_sweep_lines(synthesis)[0]]


def _listed_symbols(listing: str | None) -> set[str]:
    """The symbols a listing holds, each with its exchange when one was written; a no-ticker marker is none."""
    parts = {p.strip().upper() for p in (listing or "").split("; ")}
    return {p for p in parts if p and not _TAIL_NO_TICKER_RE.match(p)}


def _other_symbols(entry: _TailEntry) -> set[str]:
    """Every symbol an entry with no ticker carries: its listing's, or those an unread line shows."""
    symbols = _listed_symbols(entry.listing)
    if entry.unread:
        for m in _symbol_parens(entry.line):
            ticker, listing = _parse_ticker_spec(m.group(1)) or (None, None)
            symbols |= {ticker} if ticker else _listed_symbols(listing)
    return symbols


@dataclass
class _SweepRow:
    """An unresolved row the tail-sweep made or added to, with the entries placed on it."""

    payload: CandidatePayload
    made: bool  # False: a fund holding's row, which the sweep never removes
    entries: list[_TailEntry] = field(default_factory=list)


class _SweepRows:
    """Places the tail-sweep names that bind to nothing beside the unresolved rows already in the run.

    A row is told by name and ticker, as the stored Inbox tells it. An entry with no ticker of its own
    joins a row of its exact name; nothing here binds a company (invariant #11).
    """

    def __init__(self, unresolved: Sequence[CandidatePayload]) -> None:
        self.rows = [_SweepRow(payload=u, made=False) for u in unresolved]

    def _row_for(self, entry: _TailEntry) -> _SweepRow | None:
        same = [r for r in self.rows if r.payload.name.casefold() == entry.name.casefold()]
        tickers = [(r.payload.ticker or "").strip().upper() for r in same]
        if entry.ticker is not None:
            return next((r for r, t in zip(same, tickers) if t == entry.ticker), None)
        plain = next((r for r, t in zip(same, tickers) if not t), None)
        if plain is not None:
            return plain
        symbols = {s.rsplit(": ", 1)[-1] for s in _other_symbols(entry)}
        return next((r for r, t in zip(same, tickers) if not symbols or symbols == {t}), None)

    def place(self, entry: _TailEntry) -> None:
        """Put one entry on its row, a new one when no row is its own."""
        row = self._row_for(entry)
        made = row is None
        if row is None:
            row = _SweepRow(
                CandidatePayload(
                    ticker=entry.ticker, name=entry.name, state="unresolved", triage_tier=2
                ),
                made=True,
            )
            self.rows.append(row)
        row.entries.append(entry)
        payload, evidence = row.payload, row.payload.evidence_json
        if "tail_sweep" not in payload.discovery_sources:
            payload.discovery_sources.append("tail_sweep")
        for key, joiner, text in (
            ("tail_sweep_role", "; ", entry.role),
            ("tail_sweep_listing", "; ", entry.listing),
            ("tail_sweep_line", " / ", None if made and not entry.raw else entry.line),
        ):
            if joined := _join_text(joiner, evidence.get(key), text):
                evidence[key] = joined

    def fold_into(self, acc: _CandidateAccum, bound: _TailEntry) -> None:
        """Move the text of a sweep-made row with ``bound``'s exact name onto its bound company and drop the
        row. A row that shows any other symbol may be another company, so it stays."""
        kept: list[_SweepRow] = []
        for row in self.rows:
            symbols = set().union(*(_other_symbols(e) for e in row.entries))
            if (
                row.made
                and not row.payload.ticker
                and row.payload.name.casefold() == bound.name.casefold()
                and symbols <= {bound.ticker}
            ):
                roles = [e.role for e in row.entries]
                acc.tail_role = _join_text("; ", acc.tail_role or bound.role, *roles)
                acc.tail_line = _join_text(" / ", acc.tail_line, *(e.line for e in row.entries))
            else:
                kept.append(row)
        self.rows = kept


def _place_tail_sweep(
    synthesis: str,
    accums: dict[UUID, _CandidateAccum],
    unresolved: Sequence[CandidatePayload],
    ids_for: Callable[[list[str]], Mapping[str, UUID]],
    report: MultiNetRunReport,
) -> list[CandidatePayload]:
    """Bind the sweep's companies by exact ticker (invariant #11: ``ids_for`` is the master's allowlist) and
    return the unresolved rows, the given ones included. The report counts the lines behind the rows (#9).
    """
    bullets, _ = _parse_tail_sweep_lines(synthesis)
    in_run = [e.ticker for e in bullets if e.ticker]
    in_run += [acc.ticker for acc in accums.values() if acc.ticker]
    unbulleted = _parse_unbulleted_lines(synthesis, in_run)
    # every ticker line, those of companies already in the run included: each can settle a twin below
    named = [e for e in [*bullets, *_parse_unbulleted_lines(synthesis, ())] if e.ticker]
    ids = ids_for([e.ticker for e in named if e.ticker]) if named else {}
    rows = _SweepRows(unresolved)
    bound_lines: list[str] = []  # the lines with no bullet that made a bound row

    for te in bullets:
        sid = ids.get(te.ticker) if te.ticker else None
        if sid is None:
            rows.place(te)
            continue  # quiet: kept as an unresolved row
        acc = accums.setdefault(
            sid, _CandidateAccum(security_id=sid, name=te.name, ticker=te.ticker)
        )
        acc.discovery_sources.add("tail_sweep")
        if te.role and not acc.tail_role:
            acc.tail_role = te.role

    # a line with no bullet binds the same way, after every bullet
    for te in unbulleted:
        sid = ids.get(te.ticker) if te.ticker else None
        if sid is None:
            rows.place(te)
        elif sid not in accums:  # else the run already has the company, under another ticker
            accums[sid] = _CandidateAccum(
                security_id=sid,
                name=te.name,
                ticker=te.ticker,
                discovery_sources={"tail_sweep"},
                tail_role=te.role,
            )
            bound_lines.append(te.line)

    for te in named:
        acc_or_none = accums.get(ids[te.ticker]) if te.ticker in ids else None
        if acc_or_none is not None:
            rows.fold_into(acc_or_none, te)

    placed = [r for r in rows.rows if r.entries]
    loose = {id(e) for e in unbulleted}
    row_lines = [r.entries[0].line for r in placed if r.made and id(r.entries[0]) in loose]
    wanted = {*bound_lines, *row_lines}
    lines = [ln for ln in dict.fromkeys(e.line for e in unbulleted) if ln in wanted]
    report.tail_unbulleted_count = len(lines)
    report.tail_unbulleted_lines = lines[:_TAIL_UNPARSED_SAMPLE]
    # one per row that carries an unread line (a duplicate name is one row, counted once)
    carried = [next((e.raw for e in r.entries if e.unread and e.raw), None) for r in placed]
    unread = [raw for raw in carried if raw]
    report.tail_unparsed_count = len(unread)
    report.tail_unparsed_lines = unread[:_TAIL_UNPARSED_SAMPLE]
    if unread:
        _log.warning(
            "discovery_v2: %d tail-sweep line(s) could not be read; kept as unresolved names",
            len(unread),
        )
    return [r.payload for r in rows.rows]


def _load_corpus_profiles(
    conn: psycopg.Connection,
    security_ids: Iterable[UUID],
    *,
    tenant_id: UUID,
) -> dict[UUID, dict[str, Any]] | None:
    """Load latest stored ``item1_text``, ``segment_text``, and ``source_url`` from Postgres (fail-open).
    ``None`` when the read failed, which is not the same as no text stored."""
    ids = list(dict.fromkeys(security_ids))
    if not ids:
        return {}
    # Prefer repositories.corpus_repo if available; fall back to direct read guarded by to_regclass.
    try:
        corpus_repo = importlib.import_module("repositories.corpus_repo")
        getter = (
            getattr(corpus_repo, "latest_profiles_for_securities", None)
            or getattr(corpus_repo, "get_profiles_for_securities", None)
            or getattr(corpus_repo, "profiles_for", None)
        )
        if callable(getter):
            with _savepoint(conn):
                raw = getter(conn, ids, tenant_id=tenant_id)
            if isinstance(raw, Mapping):
                out: dict[UUID, dict[str, Any]] = {}
                for sid, prof in raw.items():
                    if isinstance(prof, Mapping):
                        out[sid] = dict(prof)
                    else:
                        out[sid] = {
                            "item1_text": getattr(prof, "item1_text", None),
                            "segment_text": getattr(prof, "segment_text", None),
                            "source_url": getattr(prof, "source_url", None),
                            "form": getattr(prof, "form", None),
                        }
                return out
    except Exception:  # noqa: BLE001  # quiet: the direct read below is tried instead
        pass

    try:
        with _savepoint(conn):
            with conn.cursor() as cur:
                cur.execute("SELECT to_regclass('security_business_profile') AS tbl")
                row = cur.fetchone()
                tbl = row["tbl"] if isinstance(row, dict) else (row[0] if row else None)
                if not tbl:
                    return {}
                cur.execute(
                    "SELECT DISTINCT ON (security_id) security_id, item1_text, segment_text, source_url, form "
                    "FROM security_business_profile "
                    "WHERE tenant_id = %s AND security_id = ANY(%s) "
                    "ORDER BY security_id, filing_date DESC NULLS LAST, extracted_at DESC",
                    (tenant_id, ids),
                )
                rows = cur.fetchall()
        return {
            r["security_id"]: {
                "item1_text": r.get("item1_text"),
                "segment_text": r.get("segment_text"),
                "source_url": r.get("source_url"),
                "form": r.get("form"),
            }
            for r in rows
        }
    except Exception as exc:  # noqa: BLE001  # quiet: counted in ``business_text_unread``
        _log.warning(
            "discovery_v2: corpus profile lookup skipped (%s: %s)", type(exc).__name__, exc
        )
        return None


def run_multinet_discovery(
    conn: psycopg.Connection,
    *,
    edgar: Any,
    research_llm: Any,
    decompose_llm: Any,
    thesis: Thesis,
    terms: Sequence[Any],
    scope_segment: str | None = None,
    etf_ids: Sequence[UUID] = (),
    include_tail_sweep: bool = True,
    steward: bool = False,
    on_progress: Callable[[str, dict[str, Any]], None] | None = None,
    force_fresh_sweep: bool = False,
    data_tenant_id: UUID = DATA_TENANT_ID,
    workspace_tenant_id: UUID | None = None,
) -> MultiNetDiscoveryResult:
    """Run all five discovery nets, stratify into Tier 1/2/3 (zero drops), and ground Tier 1 & Tier 2."""

    def _emit(stage: str, detail: dict[str, Any]) -> None:
        if on_progress is None:
            return
        try:
            on_progress(stage, detail)
        except Exception:  # noqa: BLE001  # quiet: only the progress line is lost; the run goes on
            _log.debug(
                "discovery_v2: on_progress callback raised for stage=%s", stage, exc_info=True
            )

    ws_tenant = workspace_tenant_id or thesis.tenant_id or DATA_TENANT_ID
    active_terms = _normalize_terms(terms, scope_segment)
    signal_terms = list(dict.fromkeys(t.term for t in active_terms if t.tier is TermTier.SIGNAL))
    broad_terms = list(dict.fromkeys(t.term for t in active_terms if t.tier is TermTier.BROAD))
    signal_set = set(signal_terms)
    broad_set = set(broad_terms)
    shallow_broad = broad_set - signal_set

    term_to_segments: dict[str, set[str]] = {}
    for t in active_terms:
        if t.scope_segment:
            term_to_segments.setdefault(t.term.casefold(), set()).add(t.scope_segment)

    accums: dict[UUID, _CandidateAccum] = {}
    unresolved: list[CandidatePayload] = []
    report = MultiNetRunReport()
    missing: SkipTally[MissingCompany] = SkipTally()
    settings = get_settings()

    # ------------------------------------------------------------------
    # Net 1: Link-Scoped EFTS
    # ------------------------------------------------------------------
    _emit(
        "efts",
        {
            "terms": len(signal_terms) + len(broad_terms),
            "signal": len(signal_terms),
            "broad": len(broad_terms),
            "scope_segment": scope_segment,
        },
    )
    if edgar is not None and (signal_terms or broad_terms):
        efts_run = fulltext.discover(
            edgar,
            [*signal_terms, *broad_terms],
            hit_cap=settings.discovery_hit_cap,
            broad=shallow_broad,
            broad_hit_cap=settings.discovery_broad_hit_cap,
            max_workers=settings.discovery_max_workers,
            degraded_ratio=settings.discovery_degraded_ratio,
        )
        cov: DiscoveryCoverage = efts_run.coverage
        report.efts_pages_ok = cov.pages_ok
        report.efts_pages_attempted = cov.pages_attempted
        report.efts_failed_terms = list(cov.failed_terms)
        report.capped_terms = list(efts_run.capped_terms)
        report.empty_terms = list(efts_run.empty_terms)

        cik_to_sid = master.ids_for_ciks(conn, efts_run.filers.keys(), tenant_id=data_tenant_id)
        report.efts_unbound_count = _merge_efts_into_accum(
            accums,
            efts_run,
            cik_to_sid,
            signal_set=signal_set,
            broad_set=broad_set,
            term_to_segments=term_to_segments,
            tally=missing,
        )

    # ------------------------------------------------------------------
    # Net 2: Local SEC Business Corpus Hybrid Search (fail-open)
    # ------------------------------------------------------------------
    _emit("corpus", {"scope_segment": scope_segment})
    report.corpus_hits = _run_corpus_net(
        conn,
        thesis,
        active_terms,
        scope_segment=scope_segment,
        data_tenant_id=data_tenant_id,
        accums=accums,
        report=report,
    )

    # ------------------------------------------------------------------
    # Net 3: ETF N-PORT Holdings Overlap (if ETFs attached)
    # ------------------------------------------------------------------
    if etf_ids:
        _emit("etf_holdings", {"etf_count": len(etf_ids)})
        etf_hits, etf_unresolved = _run_etf_net(
            conn, edgar, etf_ids, data_tenant_id=data_tenant_id, accums=accums, report=report
        )
        report.etf_hits = etf_hits
        unresolved.extend(etf_unresolved)

    # ------------------------------------------------------------------
    # Net 4: SPAC & Fund Radar Matches (DB-only, fail-open)
    # ------------------------------------------------------------------
    _emit("radars", {})
    spac_hits, fund_hits = _run_radar_nets(
        conn,
        thesis,
        active_terms,
        data_tenant_id=data_tenant_id,
        workspace_tenant_id=ws_tenant,
        accums=accums,
        report=report,
        tally=missing,
    )
    report.spac_hits = spac_hits
    report.fund_hits = fund_hits

    # ------------------------------------------------------------------
    # Net 5: Pre-Stratify + Bounded Parallel Identity Enrichment + Cached Tail-Sweep
    # Pre-stratifying before SEC submissions fetches avoids spending minutes enriching hundreds of
    # obvious Tier 3 boilerplate/stale/ETF rows when a broad term runs wide.
    # ------------------------------------------------------------------
    today = market_today()
    existing_secs: dict[UUID, Security] = (
        master.get_many(conn, accums.keys(), tenant_id=data_tenant_id) if accums else {}
    )
    pre_ranked: list[tuple[int, int, int, UUID, _CandidateAccum]] = []
    found_names: list[str] = []
    for sid, acc in accums.items():
        sec = existing_secs.get(sid)
        if sec is not None:
            if sec.name:
                acc.name = sec.name
                found_names.append(sec.name)
            if sec.ticker:
                acc.ticker = sec.ticker
            if sec.cik and not acc.cik:
                acc.cik = sec.cik
        elif acc.name:
            found_names.append(acc.name)
        pre_tier = stratify_tier(
            CandidateSignals(
                discovery_sources=acc.discovery_sources,
                corpus_sections=acc.corpus_sections,
                matched_signal_terms=sorted(acc.matched_signal_terms),
                matched_broad_terms=sorted(acc.matched_broad_terms),
                operating_hits=acc.operating_hits,
                non_operating_hits=acc.non_operating_hits,
                forms=acc.forms,
                latest_filing_date=acc.latest_filing_date,
                instrument_kind=sec.instrument_kind if sec is not None else None,
                sector=sec.sector if sec is not None else None,
                has_spac_da=acc.has_spac_da,
                asof=today,
                company_name=acc.name or (sec.name if sec and sec.name else ""),
            )
        )
        pre_ranked.append((pre_tier, -acc.operating_hits, -len(acc.matched_signal_terms), sid, acc))

    pre_ranked.sort(key=lambda r: (r[0], r[1], r[2], (r[4].ticker or r[4].name or "").upper()))
    cik_for_enrich: dict[str, UUID] = {}
    for pre_tier, _, _, sid, acc in pre_ranked:
        if pre_tier not in (1, 2):
            continue  # quiet: a Tier 3 row spends no SEC fetch by design
        label = acc.ticker or acc.name or str(sid)
        if not acc.cik:
            report.enrich_skipped.append(f"{label}: no SEC number")
            continue
        # one company, two lines: the read lands on one of them (the later, while there is room)
        sibling = cik_for_enrich.get(acc.cik)
        other = accums[sibling].ticker or accums[sibling].name if sibling is not None else None
        if len(cik_for_enrich) >= _MAX_ENRICH_CIKS:
            why = (
                f"past the {_MAX_ENRICH_CIKS}-name limit"
                if sibling is None
                else f"read for {other}, the same company"
            )
            report.enrich_skipped.append(f"{label}: {why}")
            continue
        if sibling is not None:
            report.enrich_skipped.append(f"{other}: read for {label}, the same company")
        cik_for_enrich[acc.cik] = sid

    _emit(
        "enrich_and_sweep",
        {
            "candidate_count": len(accums),
            "ciks_to_enrich": len(cik_for_enrich),
            "include_tail_sweep": include_tail_sweep,
        },
    )

    # Both legs are strictly DB-free inside the worker pool (psycopg connections are never shared).
    def _run_enrich_leg() -> dict[UUID, SecurityIdentity]:
        if edgar is None or not cik_for_enrich:
            return {}
        return identities_for_ciks(edgar, cik_for_enrich)

    def _run_sweep_leg() -> TailSweep:
        if not include_tail_sweep or research_llm is None:
            return TailSweep(None, "skipped")
        ttl_s = (
            0.0
            if force_fresh_sweep
            else (
                settings.llm_research_cache_ttl_s
                if settings.llm_research_cache_ttl_s > 0
                else _DEFAULT_TAIL_SWEEP_CACHE_TTL_S
            )
        )
        holder: dict[str, TailSweep] = {}

        def _invoke() -> str | None:
            ts = research_tail_sweep(research_llm, thesis.narrative, found_names)
            holder["result"] = ts
            return ts.synthesis

        try:
            cached_or_fresh = run_research(
                thesis.id,
                thesis.narrative,
                ttl_s=ttl_s,
                run=_invoke,
                should_cache=lambda: holder["result"].status
                == "ran",  # never cache a truncated sweep
            )
        except ResearchInFlight:  # quiet: the status "busy" goes on the run report
            # another discovery for this card is sweeping right now: this run has NO sweep. Not the user's
            # configuration (that is "skipped"), so it is its own loud state (#9)
            _log.warning(
                "discovery_v2: tail-sweep not run — another sweep for this card was in flight"
            )
            return TailSweep(None, "busy")
        if "result" in holder:
            return holder["result"]
        return TailSweep(cached_or_fresh, "ran")

    with ThreadPoolExecutor(max_workers=2) as pool:
        f_enrich = pool.submit(_run_enrich_leg)
        f_sweep = pool.submit(_run_sweep_leg)
        fetched_identities = f_enrich.result()
        tail_sweep = f_sweep.result()

    report.tail_sweep_status = tail_sweep.status
    report.enrich_attempted = len(cik_for_enrich)
    report.enrich_skipped_count = len(report.enrich_skipped)
    for sid in cik_for_enrich.values():
        if sid in fetched_identities:
            report.enrich_fetched += 1
        else:
            report.enrich_unread.append(accums[sid].ticker or accums[sid].name or str(sid))

    # Persist enriched identities sequentially on the caller thread when steward=True (via the single
    # allowlisted enrichment writer so plain-user paths never touch shared security_master).
    if steward and fetched_identities:
        res_enrich = enrich_for_ciks(
            conn,
            edgar,
            cik_for_enrich,
            tenant_id=data_tenant_id,
            precomputed=fetched_identities,
        )
        report.enriched_count = res_enrich["enriched"]
    else:
        report.enriched_count = len(fetched_identities)

    # Resolve tail-sweep names strictly via exact ticker allowlist (invariant #11: never fuzzy
    # bind).
    if tail_sweep.synthesis:
        unresolved = _place_tail_sweep(
            tail_sweep.synthesis,
            accums,
            unresolved,
            lambda tickers: master.ids_for_tickers(conn, tickers, tenant_id=data_tenant_id),
            report,
        )

    # Refresh master map for any newly bound tail-sweep security_ids and apply identity overlays.
    all_secs = master.get_many(conn, accums.keys(), tenant_id=data_tenant_id) if accums else {}
    effective_secs: dict[UUID, Security] = {
        sid: (overlay_identity(sec, fetched_identities[sid]) if sid in fetched_identities else sec)
        for sid, sec in all_secs.items()
    }

    # ------------------------------------------------------------------
    # Deterministic Pre-Grounding Stratification (Zero Drops)
    # ------------------------------------------------------------------
    tiered: list[tuple[int, _CandidateAccum, Security | None]] = []
    for sid, acc in accums.items():
        sec = effective_secs.get(sid)
        if sec is not None:
            if sec.name:
                acc.name = sec.name
            if sec.ticker:
                acc.ticker = sec.ticker
        tier = stratify_tier(
            CandidateSignals(
                discovery_sources=acc.discovery_sources,
                corpus_sections=acc.corpus_sections,
                matched_signal_terms=sorted(acc.matched_signal_terms),
                matched_broad_terms=sorted(acc.matched_broad_terms),
                operating_hits=acc.operating_hits,
                non_operating_hits=acc.non_operating_hits,
                forms=acc.forms,
                latest_filing_date=acc.latest_filing_date,
                instrument_kind=sec.instrument_kind if sec is not None else None,
                sector=sec.sector if sec is not None else None,
                has_spac_da=acc.has_spac_da,
                asof=today,
                company_name=acc.name or (sec.name if sec and sec.name else ""),
            )
        )
        tiered.append((tier, acc, sec))

    # ------------------------------------------------------------------
    # Single Batched Filing-Grounded LLM Pass (Bounded top Tier 1 & Tier 2)
    # Prioritize SIGNAL / corpus / ETF hits first, then BROAD-only operating hits by hit count.
    # ------------------------------------------------------------------
    ground_candidates_pool = [
        (tier, acc, sec)
        for tier, acc, sec in tiered
        if tier in (1, 2) and (sec is None or (str(sec.status or "").lower() != "inactive"))
    ]
    ground_candidates_pool.sort(
        key=lambda item: (
            item[0],
            (
                0
                if (
                    item[1].matched_signal_terms
                    or (
                        item[1].discovery_sources
                        & {"corpus_fts", "corpus_semantic", "etf_holdings"}
                    )
                )
                else 1
            ),
            -item[1].operating_hits,
            (item[1].ticker or item[1].name or "").upper(),
        )
    )
    to_ground = ground_candidates_pool[:_MAX_GROUND_CANDIDATES]
    report.grounding_skipped_count = len(ground_candidates_pool) - len(to_ground)
    to_ground_sids = [acc.security_id for _, acc, _ in to_ground]
    report.tier1_count = sum(1 for tier, _, _ in tiered if tier == 1)
    report.tier2_count = sum(1 for tier, _, _ in tiered if tier == 2)
    report.tier3_count = sum(1 for tier, _, _ in tiered if tier == 3)
    report.unresolved_count = len(unresolved)

    _emit(
        "grounding",
        {
            "tier1": report.tier1_count,
            "tier2": report.tier2_count,
            "tier3": report.tier3_count,
            "grounding_count": len(to_ground_sids),
        },
    )
    profiles = _load_corpus_profiles(conn, to_ground_sids, tenant_id=data_tenant_id)
    if profiles is None:
        report.business_text_unread = len(to_ground_sids)
        profiles = {}
    available_segments = [
        s.label
        for s in thesis.segments
        if s.label
        and reserved_label(s.label) is None
        and s.label.strip().casefold() != "discovered"
    ]
    ground_inputs: list[GroundingInput] = []
    for _, acc, sec in to_ground:
        prof = profiles.get(acc.security_id) or {}
        origin_val: str | None = None
        btype_val: str | None = None
        if sec is not None:
            origin_val = resolve_origin(
                business_country=sec.business_country,
                business_city=sec.business_city,
                incorporation=sec.incorporation,
            )
            bt = resolve_business_type(
                sector=sec.sector,
                name=sec.name,
                ticker=sec.ticker,
                override=sec.business_type,
            )
            btype_val = bt.business_type.value if bt.business_type is not None else None
        ground_inputs.append(
            GroundingInput(
                key=str(acc.security_id),
                name=acc.name
                or (sec.name if sec and sec.name else (acc.ticker or str(acc.security_id))),
                ticker=acc.ticker,
                segment=acc.proposed_segments[0] if acc.proposed_segments else scope_segment,
                sector=sec.sector if sec is not None else None,
                business_type=btype_val,
                origin=origin_val,
                category=sec.category if sec is not None else None,
                matched_terms=sorted(acc.matched_terms),
                operating_hits=acc.operating_hits,
                latest_form=acc.latest_form,
                latest_filing_date=acc.latest_filing_date,
                item1_excerpt=prof.get("item1_text") or acc.corpus_snippet,
                segment_excerpt=prof.get("segment_text"),
            )
        )

    grounded_map: dict[str, GroundingOutput] = (
        ground_candidates(
            decompose_llm,
            thesis.narrative,
            ground_inputs,
            available_segments=available_segments,
        )
        if ground_inputs
        else {}
    )
    report.grounded_count = len(grounded_map)
    report.grounding_attempted = len(ground_inputs)

    # ------------------------------------------------------------------
    # Assemble CandidatePayloads using the 8-Tier Decision Matrix (1a..3c -> coarse 1/2/3)
    # ------------------------------------------------------------------
    classified: list[tuple[int, SubTier, _CandidateAccum, Security | None]] = []
    for _, acc, sec in tiered:
        g = grounded_map.get(str(acc.security_id))
        listing_status = (
            (sec.status.value if hasattr(sec.status, "value") else str(sec.status))
            if sec is not None and sec.status is not None
            else None
        )
        sub_tier = classify_inbox_sub_tier(
            CandidateSignals(
                discovery_sources=acc.discovery_sources,
                corpus_sections=acc.corpus_sections,
                matched_signal_terms=sorted(acc.matched_signal_terms),
                matched_broad_terms=sorted(acc.matched_broad_terms),
                operating_hits=acc.operating_hits,
                non_operating_hits=acc.non_operating_hits,
                forms=acc.forms,
                latest_filing_date=acc.latest_filing_date,
                instrument_kind=sec.instrument_kind if sec is not None else None,
                sector=sec.sector if sec is not None else None,
                has_spac_da=acc.has_spac_da,
                asof=today,
                listing_status=listing_status,
                ticker=(acc.ticker or ""),
                off_thesis=bool(g.off_thesis) if g is not None else False,
                company_name=acc.name or (sec.name if sec and sec.name else ""),
            )
        )
        classified.append((sub_tier_to_coarse(sub_tier), sub_tier, acc, sec))

    report.tier1_count = sum(1 for t, _, _, _ in classified if t == 1)
    report.tier2_count = sum(1 for t, _, _, _ in classified if t == 2)
    report.tier3_count = sum(1 for t, _, _, _ in classified if t == 3)

    candidates: list[CandidatePayload] = []
    classified.sort(
        key=lambda item: (
            item[0],
            item[1],
            -item[2].operating_hits,
            -len(item[2].matched_signal_terms),
            (item[2].ticker or item[2].name or "").upper(),
        )
    )
    for tier, sub_tier, acc, sec in classified:
        g = grounded_map.get(str(acc.security_id))
        prof = profiles.get(acc.security_id) or {}
        badges: list[str] = []
        forms_upper = {" ".join(f.split()).upper() for f in acc.forms}
        # Only tag "New IPO" when an S-1/F-1 filer has no established periodic reports (10-K/20-F/10-Q);
        # small biotechs routinely file S-1/F-1 resale/secondary shelves years after IPO.
        if (forms_upper & _IPO_FORMS) and not (forms_upper & _ESTABLISHED_PERIODIC_FORMS):
            badges.append("New IPO")
        if acc.has_spac_da or (
            sec is not None
            and (sec.sector or "").strip() == BLANK_CHECKS
            and bool(forms_upper & _SPAC_DA_FORMS)
        ):
            badges.append("SPAC DA")
        if sec is not None and sec.instrument_kind == InstrumentKind.ETF:
            badges.append("ETF")

        # Auto-assign best-fit value-chain link proposed by grounding when no link-scoped term matched.
        proposed_segs = list(acc.proposed_segments)
        if not proposed_segs and g is not None and g.proposed_segment:
            proposed_segs = [g.proposed_segment]

        # Always write `badges` (even empty) so re-discovery clears stale badges from earlier runs.
        evidence: dict[str, Any] = {
            "badges": badges,
            "sub_tier": sub_tier,
            "matched_signal_terms": sorted(acc.matched_signal_terms),
            "matched_broad_terms": sorted(acc.matched_broad_terms),
            "grounded": g is not None,
        }
        if acc.sample_filings:
            evidence["sample_filings"] = acc.sample_filings[:3]
        if acc.corpus_snippet:
            evidence["quote"] = acc.corpus_snippet
        if acc.etf_weights:
            evidence["etf_weights"] = acc.etf_weights[:5]
        if acc.spac_source_ref:
            evidence["spac_source_ref"] = acc.spac_source_ref
        if acc.fund_source_ref:
            evidence["fund_source_ref"] = acc.fund_source_ref
        if acc.tail_role:
            evidence["tail_sweep_role"] = acc.tail_role
        if acc.tail_line:
            evidence["tail_sweep_line"] = acc.tail_line

        est_purity_source_ref: str | None = None
        est_purity_basis: str | None = None
        if g is not None and g.est_purity_pct is not None:
            est_purity_source_ref = prof.get("source_url") or (
                acc.sample_filings[0].get("url") if acc.sample_filings else None
            )
            est_purity_basis = g.est_purity_reason

        candidates.append(
            CandidatePayload(
                security_id=acc.security_id,
                cik=acc.cik or (sec.cik if sec is not None else None),
                ticker=acc.ticker,
                name=acc.name or (acc.ticker or str(acc.security_id)),
                state="inbox",
                triage_tier=tier,
                proposed_segments=proposed_segs,
                discovery_sources=sorted(acc.discovery_sources),
                matched_terms=sorted(acc.matched_terms),
                filing_hit_count=acc.filing_hit_count,
                operating_hits=acc.operating_hits,
                non_operating_hits=acc.non_operating_hits,
                latest_filing_date=_parse_iso_date(acc.latest_filing_date),
                latest_form=acc.latest_form,
                evidence_json=evidence,
                fit_summary=g.fit_summary if g is not None else None,
                off_thesis=g.off_thesis if g is not None else False,
                off_thesis_reason=g.off_thesis_reason if g is not None else None,
                est_purity_pct=g.est_purity_pct if g is not None else None,
                est_purity_segment=g.est_purity_segment if g is not None else None,
                est_purity_source_ref=est_purity_source_ref,
                est_purity_basis=est_purity_basis,
            )
        )

    candidates.extend(unresolved)
    _emit(
        "done",
        {
            "tier1": report.tier1_count,
            "tier2": report.tier2_count,
            "tier3": report.tier3_count,
            "unresolved": report.unresolved_count,
            "grounded": report.grounded_count,
        },
    )
    return MultiNetDiscoveryResult(
        candidates=candidates, report=report, missing_companies=list(missing.rows())
    )


__all__ = [
    "LARGE_CAP_CONTEXT_USD",
    "CandidatePayload",
    "CandidateSignals",
    "MultiNetDiscoveryResult",
    "MultiNetRunReport",
    "SubTier",
    "classify_inbox_sub_tier",
    "is_etf_or_etp",
    "matches_junk_tell",
    "run_multinet_discovery",
    "stratify_tier",
    "sub_tier_to_coarse",
]
