"""Thesis Blueprint orchestrator (Build Studio): one editable ``BlueprintOut`` from three stages.

A web-grounded LLM blueprint proposal (``llm.blueprint.draft_blueprint``); zero-network reverse
seeding from anchor companies' stored ``security_business_profile.item1_text`` (fail-open); and live
EFTS probing (``workbench.term_probe.probe_terms``) of every term, so the trader sees hit counts and
cap flags before discovery."""

from __future__ import annotations

import contextlib
import logging
import re
from collections import Counter
from collections.abc import Sequence
from typing import Any
from uuid import UUID

import psycopg
from pydantic import Field

from domain.base import DomainModel
from domain.enums import TermTier
from domain.scopes import DATA_TENANT_ID
from llm.blueprint import (
    DraftCatalyst,
    LinkRole,
    SuggestedEtf,
    WebResearchStatus,
    draft_blueprint,
)
from securities import master
from workbench.term_probe import TermProbeResult, probe_terms
from workbench.term_set import _DROP_TERMS, _SHORT_ABBREV_RE, assign_tier

_log = logging.getLogger("alphadeck.workbench")

# Measured live-EFTS precision threshold: LLM-proposed Blueprint terms hitting >300 SEC filings
# (or flagging cap) auto-demote from SIGNAL to BROAD; bare 2-5 char acronyms never default to SIGNAL.
BLUEPRINT_SIGNAL_MAX_HITS = 300
# A BACKSTOP on how many of one link's suggested terms are probed against EDGAR (each probe is a live page-0 fetch,
# all for one allowance unit). Twice the prompt's upper bound of six, so a normal run never reaches it; a term past
# it is KEPT on the blueprint, unprobed, and named in ``cut_notes`` (never silently removed, #9).
MAX_PROBED_TERMS_PER_LINK = 12
_REVERSE_SEED_CAP = 6
_TOKEN_RE = re.compile(r"[A-Za-z][A-Za-z0-9\-]{2,}")
_STOPWORDS: frozenset[str] = frozenset(
    {
        "the",
        "and",
        "for",
        "that",
        "with",
        "from",
        "this",
        "are",
        "our",
        "their",
        "have",
        "has",
        "been",
        "were",
        "will",
        "which",
        "also",
        "such",
        "including",
        "other",
        "into",
        "over",
        "under",
        "more",
        "than",
        "through",
        "during",
        "between",
        "within",
        "about",
        "these",
        "those",
        "certain",
        "various",
        "based",
        "used",
        "well",
        "company",
        "companies",
        "business",
        "businesses",
        "products",
        "product",
        "services",
        "service",
        "customers",
        "customer",
        "markets",
        "market",
        "operations",
        "operating",
        "financial",
        "results",
        "fiscal",
        "year",
        "years",
        "ended",
        "december",
        "january",
        "march",
        "june",
        "september",
        "item",
        "part",
        "form",
        "report",
        "annual",
        "united",
        "states",
        "corporation",
        "incorporated",
        "holdings",
        "limited",
        "group",
        "primarily",
        "currently",
        "believe",
        "expect",
        "continue",
        "provide",
        "provides",
        "providing",
        "develop",
        "developing",
        "development",
        "include",
        "includes",
        "related",
        "across",
        "global",
        "worldwide",
        "industry",
        "sales",
        "revenue",
        "revenues",
        "costs",
        "expenses",
        "capital",
        "management",
        "employees",
        "segment",
        "segments",
        "table",
        "contents",
    }
)


class TermProbeOut(DomainModel):
    """Serializable pre-flight EFTS metrics attached to a blueprint term."""

    total_hits: int
    in_master_count: int
    operating_hits: int
    non_operating_hits: int
    operating_ratio: float | None = None
    will_cap_signal: bool = False
    will_cap_broad: bool = False
    sample_tickers: list[str] = Field(default_factory=list)
    error: str | None = None

    @classmethod
    def from_result(cls, res: TermProbeResult) -> TermProbeOut:
        return cls(
            total_hits=res.total_hits,
            in_master_count=res.in_master_count,
            operating_hits=res.operating_hits,
            non_operating_hits=res.non_operating_hits,
            operating_ratio=res.operating_ratio,
            will_cap_signal=res.will_cap_signal,
            will_cap_broad=res.will_cap_broad,
            sample_tickers=list(res.sample_tickers),
            error=res.error,
        )


class ProbedTermOut(DomainModel):
    """One editable term chip inside a Thesis Blueprint, carrying live EFTS probe telemetry."""

    term: str
    recommended_tier: TermTier
    reason: str = ""
    source: str = "blueprint"
    probe: TermProbeOut | None = None


class BlueprintLinkOut(DomainModel):
    """One editable value-chain link in a Thesis Blueprint."""

    label: str
    descriptor: str = ""
    role: LinkRole = "direct"
    why_capital_rotates: str = ""
    terms: list[ProbedTermOut] = Field(default_factory=list)


class BlueprintOut(DomainModel):
    """Complete interactive Thesis Blueprint returned to Build Studio before discovery runs."""

    narrative: str
    links: list[BlueprintLinkOut] = Field(default_factory=list)
    umbrella_terms: list[ProbedTermOut] = Field(default_factory=list)
    reverse_seeded_terms: list[ProbedTermOut] = Field(default_factory=list)
    suggested_etfs: list[SuggestedEtf] = Field(default_factory=list)
    draft_catalysts: list[DraftCatalyst] = Field(default_factory=list)
    draft_kill_criteria: list[str] = Field(default_factory=list)
    web_research_status: WebResearchStatus = "skipped"
    llm_available: bool = False
    # the model's draft was cut off at the token limit: links or terms may be missing (#9)
    truncated: bool = False
    # plain sentences naming anything left out or left unprobed, so nothing is cut silently (#9)
    cut_notes: list[str] = Field(default_factory=list)


def _savepoint(conn: Any) -> contextlib.AbstractContextManager[Any]:
    """Open a Postgres ``SAVEPOINT`` when ``conn`` supports ``transaction()``, else no-op."""
    tx = getattr(conn, "transaction", None)
    return tx() if callable(tx) else contextlib.nullcontext()


def _load_anchor_item1_texts(
    conn: psycopg.Connection | None,
    anchor_tickers: Sequence[str],
    *,
    tenant_id: UUID,
) -> list[str] | None:
    """Read stored Item 1 / Item 4 texts for ``anchor_tickers`` from Postgres (zero network, fail-open).
    ``None`` when the read failed, which is not the same as no text stored."""
    clean = [t.strip().upper() for t in anchor_tickers if t and t.strip()]
    if conn is None or not clean:
        return []
    try:
        with _savepoint(conn):
            ticker_ids = master.ids_for_tickers(conn, clean, tenant_id=tenant_id)
    except Exception as exc:  # noqa: BLE001  # quiet: the caller adds a note
        _log.warning("blueprint: anchor Item 1 lookup skipped (%s: %s)", type(exc).__name__, exc)
        return None
    sids = list(ticker_ids.values())
    if not sids:
        return []

    # Check table existence via to_regclass first so a pre-migration database never aborts the transaction.
    try:
        with _savepoint(conn):
            with conn.cursor() as cur:
                cur.execute("SELECT to_regclass('security_business_profile') AS tbl")
                row = cur.fetchone()
                tbl = row["tbl"] if isinstance(row, dict) else (row[0] if row else None)
                if not tbl:
                    return []
                cur.execute(
                    "SELECT DISTINCT ON (security_id) item1_text "
                    "FROM security_business_profile "
                    "WHERE tenant_id = %s AND security_id = ANY(%s) "
                    "  AND item1_text IS NOT NULL AND length(trim(item1_text)) > 0 "
                    "ORDER BY security_id, filing_date DESC NULLS LAST, extracted_at DESC",
                    (tenant_id, sids),
                )
                rows = cur.fetchall()
    except Exception as exc:  # noqa: BLE001  # quiet: the caller adds a note
        _log.warning("blueprint: anchor Item 1 lookup skipped (%s: %s)", type(exc).__name__, exc)
        return None

    out: list[str] = []
    for r in rows:
        txt = r["item1_text"] if isinstance(r, dict) else r[0]
        if isinstance(txt, str) and txt.strip():
            out.append(txt)
    return out


def _tickers_not_in_master(
    conn: psycopg.Connection | None,
    tickers: Sequence[str],
    *,
    tenant_id: UUID,
) -> list[str] | None:
    """The typed tickers with no exact ``security_master`` row, in input order (never guessed, invariant #11);
    ``None`` when there is no connection or the lookup failed (fail-open)."""
    clean = list(dict.fromkeys(t.strip().upper() for t in tickers if t and t.strip()))
    if conn is None:
        return None
    if not clean:
        return []
    try:
        with _savepoint(conn):
            found = master.ids_for_tickers(conn, clean, tenant_id=tenant_id)
    except Exception as exc:  # noqa: BLE001  # quiet: the caller adds a note
        _log.warning("blueprint: anchor master lookup skipped (%s: %s)", type(exc).__name__, exc)
        return None
    known = {k.upper() for k in found}
    return [t for t in clean if t not in known]


def extract_anchor_phrases(
    texts: Sequence[str],
    *,
    exclude: set[str] | None = None,
    limit: int = _REVERSE_SEED_CAP,
) -> list[str]:
    """Extract distinctive two-word domain phrases from anchor Item 1 texts (deterministic, zero network).

    When 2+ anchor texts are supplied, phrases shared across multiple anchors rank first; with 1 anchor,
    repeated technical bigrams rank by frequency. Filters out stopwords and ``term_set`` drop terms.
    """
    if not texts:
        return []
    skip = {s.casefold() for s in (exclude or set())}
    doc_freq: Counter[str] = Counter()
    term_freq: Counter[str] = Counter()

    for raw in texts:
        tokens = [m.group(0).lower() for m in _TOKEN_RE.finditer(raw[:20_000])]
        seen_in_doc: set[str] = set()
        for a, b in zip(tokens, tokens[1:], strict=False):
            if a == b or a in _STOPWORDS or b in _STOPWORDS:
                continue  # quiet: a repeated or common word makes no phrase
            if len(a) < 3 or len(b) < 3:
                continue  # quiet: too short a word to make a phrase
            phrase = f"{a} {b}"
            if phrase in skip or assign_tier(phrase) is None:
                continue  # quiet: already proposed, or generic filing language
            term_freq[phrase] += 1
            if phrase not in seen_in_doc:
                seen_in_doc.add(phrase)
                doc_freq[phrase] += 1

    min_docs = 2 if len(texts) >= 2 else 1
    candidates = [
        phrase
        for phrase, df in doc_freq.items()
        if df >= min_docs and term_freq[phrase] >= (2 if min_docs == 1 else 2)
    ]
    if not candidates and len(texts) >= 2:
        candidates = [phrase for phrase, tf in term_freq.items() if tf >= 2]
    candidates.sort(key=lambda p: (-doc_freq[p], -term_freq[p], p))
    return candidates[:limit]


def _gate_blueprint_term(
    term: str,
    proposed_tier: TermTier,
    probe: TermProbeOut | None,
) -> TermTier | None:
    """Deterministic Blueprint term gate: ``None`` drops boilerplate (``_DROP_TERMS``); a bare short
    acronym (``_SHORT_ABBREV_RE``) never defaults to SIGNAL; a successful probe over
    ``BLUEPRINT_SIGNAL_MAX_HITS`` or with a cap flag demotes SIGNAL to BROAD."""
    raw = term.strip()
    if not raw or raw.lower() in _DROP_TERMS:
        return None
    tier = proposed_tier
    if tier is TermTier.SIGNAL and _SHORT_ABBREV_RE.match(raw):
        tier = TermTier.BROAD
    if probe is not None and probe.error is None and tier is TermTier.SIGNAL:
        if (
            probe.will_cap_signal
            or probe.will_cap_broad
            or probe.total_hits > BLUEPRINT_SIGNAL_MAX_HITS
        ):
            tier = TermTier.BROAD
    return tier


def build_thesis_blueprint(
    conn: psycopg.Connection | None,
    research_llm: Any,
    decompose_llm: Any,
    edgar: Any,
    *,
    narrative: str,
    anchor_tickers: Sequence[str] = (),
    anchor_etfs: Sequence[str] = (),
    seed_terms: Sequence[str] = (),
    web_search: bool = True,
    tenant_id: UUID = DATA_TENANT_ID,
) -> BlueprintOut:
    """Orchestrate web-grounded blueprint drafting, anchor Item 1 reverse seeding, and live EFTS probing."""
    clean_narrative = (narrative or "").strip()
    proposal = draft_blueprint(
        research_llm,
        decompose_llm,
        clean_narrative,
        anchor_tickers=anchor_tickers,
        anchor_etfs=anchor_etfs,
        seed_terms=seed_terms,
        web_search=web_search,
    )

    existing_keys: set[str] = set()
    clean_seeds: list[str] = []
    for s in seed_terms:
        st = s.strip()
        if st and st.casefold() not in existing_keys:
            existing_keys.add(st.casefold())
            clean_seeds.append(st)

    if proposal is not None:
        for ut in proposal.umbrella_terms:
            existing_keys.add(ut.term.casefold())
        for link in proposal.links:
            for lt in link.suggested_terms:
                existing_keys.add(lt.term.casefold())

    anchor_texts = _load_anchor_item1_texts(conn, anchor_tickers, tenant_id=tenant_id)
    reverse_phrases = extract_anchor_phrases(anchor_texts or [], exclude=existing_keys)

    # Collect every unique term to probe in ONE batched EFTS page-0 pass.
    all_terms: list[str] = []
    seen_probe: set[str] = set()

    def _queue(term: str) -> None:
        k = term.casefold()
        if k and k not in seen_probe:
            seen_probe.add(k)
            all_terms.append(term)

    for s in clean_seeds:
        _queue(s)
    cut_notes: list[str] = list(proposal.cut_notes) if proposal is not None else []
    if anchor_texts is None:
        cut_notes.append(
            "The anchor companies' business descriptions could not be read, so no terms were suggested "
            "from them."
        )
    if proposal is not None:
        for ut in proposal.umbrella_terms:
            _queue(ut.term)
        for link in proposal.links:
            for lt in link.suggested_terms[:MAX_PROBED_TERMS_PER_LINK]:
                _queue(lt.term)
            unprobed = link.suggested_terms[MAX_PROBED_TERMS_PER_LINK:]
            if unprobed:
                cut_notes.append(
                    f"{link.label}: {len(unprobed)} term(s) past the {MAX_PROBED_TERMS_PER_LINK}-term probe "
                    "limit were kept but not probed against SEC filings: "
                    + ", ".join(t.term for t in unprobed)
                    + "."
                )
    for rp in reverse_phrases:
        _queue(rp)

    missing_anchors = _tickers_not_in_master(
        conn, [*anchor_tickers, *anchor_etfs], tenant_id=tenant_id
    )
    if missing_anchors:
        cut_notes.append(
            f"{len(missing_anchors)} anchor ticker(s) are not in the company master, so their filings are "
            "not read for terms and the commit will not add them to the card: "
            + ", ".join(missing_anchors)
            + "."
        )
    elif missing_anchors is None and conn is not None:
        cut_notes.append(
            "The anchor tickers could not be checked against the company master; one not found there "
            "will not be added to the card."
        )

    probe_by_key: dict[str, TermProbeOut] = {}
    if all_terms and edgar is not None:
        for res in probe_terms(conn, edgar, all_terms, tenant_id=tenant_id):
            probe_by_key[res.term.casefold()] = TermProbeOut.from_result(res)

    boilerplate: list[str] = []  # model-proposed terms the gate dropped, named in cut_notes (#9)
    umbrella_out: list[ProbedTermOut] = []
    seen_umbrella: set[str] = set()
    for s in clean_seeds:
        seen_umbrella.add(s.casefold())
        umbrella_out.append(
            ProbedTermOut(
                term=s,
                recommended_tier=TermTier.SIGNAL,
                reason="Operator seed term",
                source="seed",
                probe=probe_by_key.get(s.casefold()),
            )
        )
    if proposal is not None:
        for ut in proposal.umbrella_terms:
            k = ut.term.casefold()
            if k in seen_umbrella:
                continue  # quiet: already listed as a seed or an earlier term
            probe = probe_by_key.get(k)
            gated_tier = _gate_blueprint_term(ut.term, ut.recommended_tier, probe)
            if gated_tier is None:
                boilerplate.append(ut.term)
                continue  # quiet: kept in ``boilerplate``, which a cut note names
            seen_umbrella.add(k)
            umbrella_out.append(
                ProbedTermOut(
                    term=ut.term,
                    recommended_tier=gated_tier,
                    reason=ut.reason,
                    source="blueprint",
                    probe=probe,
                )
            )

    links_out: list[BlueprintLinkOut] = []
    if proposal is not None:
        for link in proposal.links:
            link_terms: list[ProbedTermOut] = []
            for lt in link.suggested_terms:
                probe = probe_by_key.get(lt.term.casefold())
                gated_tier = _gate_blueprint_term(lt.term, lt.recommended_tier, probe)
                if gated_tier is None:
                    boilerplate.append(lt.term)
                    continue  # quiet: kept in ``boilerplate``, which a cut note names
                link_terms.append(
                    ProbedTermOut(
                        term=lt.term,
                        recommended_tier=gated_tier,
                        reason=lt.reason,
                        source="blueprint",
                        probe=probe,
                    )
                )
            links_out.append(
                BlueprintLinkOut(
                    label=link.label,
                    descriptor=link.descriptor,
                    role=link.role,
                    why_capital_rotates=link.why_capital_rotates,
                    terms=link_terms,
                )
            )

    dropped = [t for t in dict.fromkeys(b.strip() for b in boilerplate) if t]
    if dropped:
        cut_notes.append(
            f"{len(dropped)} model-proposed term(s) left out as generic filing boilerplate: "
            + ", ".join(dropped)
            + "."
        )

    reverse_out = [
        ProbedTermOut(
            term=rp,
            recommended_tier=TermTier.BROAD,
            reason="Distinctive phrase from anchor company Item 1 filings",
            source="anchor_item1",
            probe=probe_by_key.get(rp.casefold()),
        )
        for rp in reverse_phrases
    ]

    # Merge any user-supplied anchor ETFs into suggested_etfs without duplicating.
    etfs_out: list[SuggestedEtf] = list(proposal.suggested_etfs) if proposal is not None else []
    seen_etfs = {e.ticker.upper() for e in etfs_out}
    for etf in anchor_etfs:
        tkr = etf.strip().upper()
        if tkr and tkr not in seen_etfs:
            seen_etfs.add(tkr)
            etfs_out.insert(0, SuggestedEtf(ticker=tkr, reason="Anchor ETF supplied by operator"))

    return BlueprintOut(
        narrative=clean_narrative,
        links=links_out,
        umbrella_terms=umbrella_out,
        reverse_seeded_terms=reverse_out,
        suggested_etfs=etfs_out,
        draft_catalysts=list(proposal.draft_catalysts) if proposal is not None else [],
        draft_kill_criteria=list(proposal.draft_kill_criteria) if proposal is not None else [],
        web_research_status=proposal.web_research_status if proposal is not None else "skipped",
        llm_available=proposal is not None,
        truncated=proposal.truncated if proposal is not None else False,
        cut_notes=cut_notes,
    )


__all__ = [
    "BLUEPRINT_SIGNAL_MAX_HITS",
    "BlueprintLinkOut",
    "BlueprintOut",
    "ProbedTermOut",
    "TermProbeOut",
    "build_thesis_blueprint",
    "extract_anchor_phrases",
]
