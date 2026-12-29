"""Build Studio REST API (`/build`): Thesis Blueprint, durable Inbox & triage, multi-net discovery,
per-link & card-wide terms, atomic link operations, spin-out, ephemeral `~est` purity extraction,
and quiet Thesis Gardener checks.

Every route is mounted behind `require_user` in `app/main.py`. Every `{thesis_id}` route enforces
workspace ownership via `Depends(get_thesis_or_404)` before body validation or allowance charging.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Sequence
from datetime import date, datetime
from typing import Annotated, Any, Literal
from uuid import UUID, uuid4

import psycopg
from annotated_types import MaxLen
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field, ValidationError

from app import allowance, errors, workspace_caps
from app.auth import CurrentUser, require_user
from app.deps import (
    get_conn,
    get_decompose_client,
    get_edgar_client,
    get_purity_client,
    get_research_client,
    get_thesis_or_404,
    get_workspace,
)
from app.routers.theses import read_thesis_detail
from app.routers.workbench import SEC_FILINGS_UNREADABLE, read_scored, start_member_load
from app.schemas_api import (
    PromoteIngestRef,
    PromoteOnboardingRef,
    ScoredMemberOut,
    ThesisDetail,
)
from db import ops_issue
from db.bitemporal import as_of_many
from db.clock import db_now
from db.session import connect_job
from domain import ads
from domain.config import DEFAULT_CONFIG
from domain.enums import (
    Authorship,
    BusinessSupersector,
    BusinessType,
    ContextRole,
    InstrumentKind,
    TermTier,
)
from domain.extraction import ExtractionResult
from domain.links import HttpUrlOut, edgar_company_url, source_url
from domain.market_cap import cap_tier
from domain.market_time import market_today, serve_view
from domain.platform_values import pick_current
from domain.scopes import DATA_TENANT_ID
from domain.security import Security
from domain.settings import get_settings
from domain.splits import listed_from_row
from domain.text_types import (
    CATALYSTS_MAX,
    KILL_CRITERIA_MAX,
    SEGMENTS_MAX,
    TERMS_MAX,
    AsofDate,
    CatalystDate,
    CatalystLabel,
    Line,
    Narrative,
    Prose,
    Term,
    TickerIn,
    UrlText,
)
from domain.thesis import (
    ETFS_LABEL,
    SILENT_LABELS,
    BasketMember,
    Catalyst,
    KillCriterion,
    Segment,
    Thesis,
    is_silent,
    reserved_label,
    with_silent_links,
)
from ingest.edgar.client import EdgarClient
from ingest.edgar.extract import extract_purity_for_security, from_predecessor, lineage_filer
from ingest.edgar.fulltext import DiscoveryDegraded
from llm.blueprint import DraftCatalyst, LinkRole, SuggestedEtf, WebResearchStatus
from llm.client import LLMClient
from llm.purity_estimate import propose_purity
from pipeline import gardener as gardener_pipeline
from platform_values.market_cap import cap_of, cap_words, price_flag_reasons
from platform_values.stale import withhold_rows, withholds
from radar.repo import BLANK_CHECKS
from repositories import (
    candidate_repo,
    draft_job_repo,
    playbook_repo,
    term_repo,
    thesis_repo,
)
from repositories.candidate_repo import (
    CandidateNotFound,
    CandidateState,
    CandidateTransitionError,
    CandidateUpsert,
    ThesisCandidate,
)
from securities import cik_lineage, master
from signals.base import PointInTimeData
from signals.display import volume_regime
from skips.kinds import BLUEPRINT_LINK_NOT_SAVED, GARDENER_UNFINISHED, PURITY_EXHIBIT_UNREAD
from workbench import (
    discovery_issues,
    discovery_skip_log,
    discovery_v2,
    draft_run_log,
    run_loader,
)
from workbench.blueprint import (
    BlueprintLinkOut,
    ProbedTermOut,
    TermProbeOut,
    build_thesis_blueprint,
)
from workbench.scoring import dilution_read_status, market_cap_gap
from workbench.term_probe import probe_terms

_log = logging.getLogger("alphadeck.build_studio")

router = APIRouter(prefix="/build", tags=["build-studio"])

# The 429 while ``Settings.draft_jobs_max_running`` discovery jobs run across all cards.
DRAFTS_AT_CAPACITY = "Too many chain drafts are running right now. Try again in a few minutes."

# the five bands of ``domain.market_cap`` (display only, invariant 4)
CapTier = Literal["nano", "micro", "small", "mid", "large"]
_MONTHS_PER_QUARTER = 3.0
_PRICE_LOOKBACK_DAYS = 420
# the 20-day average dollar volume metric of ``signals.display.volume_regime``
_ADV_KEY = "adv_usd_20d"


def _default_discovery_executor(target: Callable[[], None]) -> None:
    t = threading.Thread(target=target, name="build-studio-discovery", daemon=True)
    t.start()


# Injectable executor hook so tests can execute background discovery jobs inline deterministically.
_DISCOVERY_EXECUTOR: Callable[[Callable[[], None]], None] = _default_discovery_executor


# ---------------------------------------------------------------------------------------------------------
# Request models (100% bounded via domain.text_types & MaxLen)
# ---------------------------------------------------------------------------------------------------------


class BlueprintRequest(BaseModel):
    name: Line = ""
    narrative: Narrative
    anchor_tickers: Annotated[list[TickerIn], MaxLen(30)] = Field(default_factory=list)
    anchor_etfs: Annotated[list[TickerIn], MaxLen(20)] = Field(default_factory=list)
    seed_terms: Annotated[list[Term], MaxLen(50)] = Field(default_factory=list)
    web_search: bool = True


class CommitBlueprintTermIn(BaseModel):
    term: Term
    tier: TermTier = TermTier.SIGNAL
    scope_segment: Line | None = None
    source: Line = "blueprint"
    probe_hits: int | None = Field(default=None, ge=0, le=1_000_000)
    probe_op_ratio: float | None = Field(default=None, ge=0.0, le=1.0, allow_inf_nan=False)
    probe_sample_tickers: Annotated[list[Line], MaxLen(20)] = Field(default_factory=list)


class CommitBlueprintLinkIn(BaseModel):
    label: Line
    descriptor: Prose = ""
    role: LinkRole = "direct"
    role_note: Prose | None = None
    terms: Annotated[list[CommitBlueprintTermIn], MaxLen(50)] = Field(default_factory=list)


class CommitBlueprintCatalystIn(BaseModel):
    label: CatalystLabel
    kind: Line = "macro"
    when_date: CatalystDate | None = None
    when_label: Line | None = None


class CommitBlueprintRequest(BaseModel):
    mode: Literal["single_card", "playbook"] = "single_card"
    name: Line
    narrative: Narrative
    playbook_name: Line | None = None
    links: Annotated[list[CommitBlueprintLinkIn], MaxLen(SEGMENTS_MAX)] = Field(
        default_factory=list
    )
    umbrella_terms: Annotated[list[CommitBlueprintTermIn], MaxLen(TERMS_MAX)] = Field(
        default_factory=list
    )
    anchor_tickers: Annotated[list[TickerIn], MaxLen(50)] = Field(default_factory=list)
    anchor_etfs: Annotated[list[TickerIn], MaxLen(30)] = Field(default_factory=list)
    draft_catalysts: Annotated[list[CommitBlueprintCatalystIn], MaxLen(CATALYSTS_MAX)] = Field(
        default_factory=list
    )
    draft_kill_criteria: Annotated[list[Prose], MaxLen(KILL_CRITERIA_MAX)] = Field(
        default_factory=list
    )
    existing_thesis_id: UUID | None = None


class TermWriteIn(BaseModel):
    term: Term
    tier: TermTier = TermTier.SIGNAL
    scope_segment: Line | None = None
    source: Line = "operator"


class ReplaceTermsRequest(BaseModel):
    terms: Annotated[list[TermWriteIn], MaxLen(TERMS_MAX)] = Field(default_factory=list)


class ProbeTermsRequest(BaseModel):
    terms: Annotated[list[Term], MaxLen(30)] = Field(default_factory=list)
    persist: bool = True


class DiscoverRequest(BaseModel):
    scope_segment: Line | None = None
    include_tail_sweep: bool = True
    force_fresh_sweep: bool = False


class CandidateTransitionRequest(BaseModel):
    target_state: CandidateState
    segments: Annotated[list[Line], MaxLen(SEGMENTS_MAX)] | None = None
    context_role: ContextRole | None = None
    conviction: int | None = Field(default=None, ge=1, le=5)
    thesis_fit: Prose | None = None
    signed_off: bool | None = None
    reason: Prose | None = None
    retired_source_ref: UrlText | None = None


class BulkTransitionRequest(BaseModel):
    candidate_ids: Annotated[list[UUID], MaxLen(200)] = Field(default_factory=list)
    target_state: CandidateState
    segments: Annotated[list[Line], MaxLen(SEGMENTS_MAX)] | None = None
    context_role: ContextRole | None = None
    reason: Prose | None = None
    route_etfs_to_etfs_rail: bool = False


class MarkSeenRequest(BaseModel):
    candidate_ids: Annotated[list[UUID], MaxLen(500)] | None = None


class AddManualCandidateRequest(BaseModel):
    security_id: UUID
    target_state: Literal["voting", "silent"] = "voting"
    segments: Annotated[list[Line], MaxLen(SEGMENTS_MAX)] | None = None
    context_role: ContextRole | None = None
    conviction: int | None = Field(default=None, ge=1, le=5)
    thesis_fit: Prose | None = None
    signed_off: bool = True


class LinkMutationRequest(BaseModel):
    action: Literal["add", "rename", "reorder", "remove"]
    label: Line | None = None
    new_label: Line | None = None
    descriptor: Prose | None = None
    order: Annotated[list[Line], MaxLen(SEGMENTS_MAX)] | None = None


class SpinOutRequest(BaseModel):
    segment_label: Line
    new_card_name: Line
    new_card_narrative: Narrative = ""
    playbook_id: UUID | None = None
    playbook_name: Line | None = None
    remove_from_source: bool = True


# ---------------------------------------------------------------------------------------------------------
# Response models (every URL field uses domain.links.HttpUrlOut)
# ---------------------------------------------------------------------------------------------------------


class WorkspaceOverlapCardOut(BaseModel):
    thesis_id: UUID
    thesis_name: str
    matched_tickers: list[str] = Field(default_factory=list)
    matched_terms: list[str] = Field(default_factory=list)


class BlueprintResponseOut(BaseModel):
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
    # plain sentences naming anything left out of the draft or left unprobed (#9)
    cut_notes: list[str] = Field(default_factory=list)
    workspace_overlaps: list[WorkspaceOverlapCardOut] = Field(default_factory=list)


class CommitBlueprintCardOut(BaseModel):
    thesis_id: UUID
    name: str
    terms_count: int = 0
    anchors_added: int = 0
    # typed anchor tickers and ETFs with no company in the company list: not on the card
    anchors_not_added: list[str] = Field(default_factory=list)
    ingest: PromoteIngestRef | None = None
    onboarding: PromoteOnboardingRef | None = None


class CommitBlueprintOut(BaseModel):
    mode: Literal["single_card", "playbook"]
    playbook_id: UUID | None = None
    playbook_name: str | None = None
    cards: list[CommitBlueprintCardOut] = Field(default_factory=list)


class InboxCountsOut(BaseModel):
    counts: dict[str, int] = Field(default_factory=dict)
    unseen_counts: dict[str, int] = Field(default_factory=dict)


class ThesisTermOut(BaseModel):
    id: UUID
    term: str
    tier: TermTier
    scope_segment: str | None = None
    authored_by: str
    source: str
    last_probe_hits: int | None = None
    last_probe_op_ratio: float | None = None
    last_probe_sample_tickers: list[str] = Field(default_factory=list)
    last_probe_at: datetime | None = None

    @classmethod
    def from_row(cls, row: term_repo.ThesisTerm) -> ThesisTermOut:
        return cls(
            id=row.id,
            term=row.term,
            tier=row.tier,
            scope_segment=row.scope_segment,
            authored_by=row.authored_by,
            source=row.source,
            last_probe_hits=row.last_probe_hits,
            last_probe_op_ratio=row.last_probe_op_ratio,
            last_probe_sample_tickers=list(row.last_probe_sample_tickers),
            last_probe_at=row.last_probe_at,
        )


class TermProbeItemOut(BaseModel):
    term: str
    probe: TermProbeOut


class ProbeTermsOut(BaseModel):
    results: list[TermProbeItemOut] = Field(default_factory=list)
    updated_terms: int = 0


class SampleFilingOut(BaseModel):
    form: str | None = None
    filed: str | None = None
    accession: str | None = None
    url: HttpUrlOut = None


class EtfWeightOut(BaseModel):
    etf_ticker: str
    pct_val: float | None = None
    report_date: str | None = None
    source_ref: HttpUrlOut = None


class LifecycleAlertOut(BaseModel):
    event_kind: str
    form: str | None = None
    accession: str | None = None
    filed: str | None = None
    detail: str | None = None
    source_ref: HttpUrlOut = None


class OtherCardRefOut(BaseModel):
    thesis_id: UUID
    thesis_name: str
    segment: str | None = None


class CandidateOut(BaseModel):
    id: UUID
    thesis_id: UUID
    security_id: UUID | None = None
    ticker: str | None = None
    company_name: str = ""
    state: CandidateState
    triage_tier: int
    sub_tier: discovery_v2.SubTier | None = None
    proposed_segments: list[str] = Field(default_factory=list)
    discovery_sources: list[str] = Field(default_factory=list)
    matched_terms: list[str] = Field(default_factory=list)
    matched_signal_terms: list[str] = Field(default_factory=list)
    matched_broad_terms: list[str] = Field(default_factory=list)
    grounded: bool = False
    filing_hit_count: int = 0
    operating_hits: int = 0
    non_operating_hits: int = 0
    latest_filing_date: date | None = None
    latest_form: str | None = None
    sample_filings: list[SampleFilingOut] = Field(default_factory=list)
    quote: str | None = None
    badges: list[str] = Field(default_factory=list)
    etf_weights: list[EtfWeightOut] = Field(default_factory=list)
    gardener_badge: str | None = None
    mention_drop: dict[str, Any] | None = None
    fit_summary: str = ""
    off_thesis: bool = False
    off_thesis_reason: str = ""
    # Ephemeral unconfirmed ~est purity (strictly separated from confirmed fact_revenue_mix).
    est_purity_pct: float | None = None
    est_purity_segment: str | None = None
    est_purity_source_url: HttpUrlOut = None
    est_purity_basis: str | None = None
    decision_reason: str | None = None
    retired_source_url: HttpUrlOut = None
    lifecycle_alert: LifecycleAlertOut | None = None
    seen_by_user: bool = False
    first_seen_at: datetime
    updated_at: datetime
    # Basket member fields (populated for voting/silent rows).
    segments: list[str] = Field(default_factory=list)
    context_role: ContextRole | None = None
    conviction: int | None = None
    signed_off: bool = False
    authored_by: Authorship | None = None
    # Batched DATA enrichment (populated for both basket members and Inbox candidates).
    cik: str | None = None
    edgar_url: HttpUrlOut = None
    sector: str | None = None
    exchange: str | None = None
    origin: str | None = None
    foreign_filer_form: str | None = None
    business_type: BusinessType | None = None
    business_supersector: BusinessSupersector | None = None
    instrument_kind: InstrumentKind | None = None
    price_symbol: str | None = None
    listing_status: str | None = None
    latest_price: float | None = None
    latest_price_date: date | None = None
    adv_20d_usd: float | None = None
    # why there is no 20-day average dollar volume (``signals.display.volume_regime``), e.g. too few volume bars
    adv_20d_note: str | None = None
    shares_outstanding: float | None = None
    # the approximate cap as ``platform_values.market_cap.cap_of`` states it; None when unknown or withheld
    market_cap_usd: float | None = None
    cap_tier: CapTier | None = None
    # why ``market_cap_usd`` is blank: the owner's ``Gap`` key (``flagged``, ``withheld``, ``ads_unread``,
    # ``basis_unsettled``, ``no_cap``, ``no_price``, ``no_shares``) and its reason in plain words
    market_cap_gap: str | None = None
    market_cap_note: str | None = None
    cash_usd: float | None = None
    quarterly_burn_usd: float | None = None
    runway_months: float | None = None
    runway_pips: int | None = None
    cash_generative: bool = False
    dilution_overhang_pct: float | None = None
    dilution_pips: int | None = None
    # why no overhang is shown (``dilution_clock.OverhangStatus``): ``no_data`` is unknown, never "no overhang"
    dilution_read: Literal["no_data", "none_live", "unmeasured"] | None = None
    # Confirmed workspace purity (fact_revenue_mix ONLY — never populated from ~est).
    confirmed_purity_pct: float | None = None
    confirmed_purity_segment: str | None = None
    confirmed_purity_pips: int | None = None
    confirmed_purity_source_url: HttpUrlOut = None
    other_cards: list[OtherCardRefOut] = Field(default_factory=list)


class CandidateCountsOut(BaseModel):
    inbox: int = 0
    inbox_unseen: int = 0
    tier1: int = 0
    tier2: int = 0
    tier3: int = 0
    voting: int = 0
    silent: int = 0
    excluded: int = 0
    retired: int = 0
    unresolved: int = 0
    lifecycle_alerts: int = 0


class CardReadinessOut(BaseModel):
    voting_count: int = 0
    silent_count: int = 0
    etf_count: int = 0
    priced_count: int = 0
    values_count: int = 0
    purity_confirmed_count: int = 0
    purity_estimated_count: int = 0
    catalysts_count: int = 0
    kill_criteria_count: int = 0
    onboarding_pending_count: int = 0


class PlaybookSummaryOut(BaseModel):
    id: UUID
    name: str
    narrative: str = ""
    card_count: int = 0
    position: int | None = None
    role_note: str | None = None
    archived: bool = False


class DraftJobOut(BaseModel):
    job_id: str
    thesis_id: UUID
    job_kind: str
    status: str
    stage: str
    progress_json: dict[str, Any] = Field(default_factory=dict)
    result_json: dict[str, Any] | None = None
    error: str | None = None
    created_at: datetime
    updated_at: datetime
    finished_at: datetime | None = None

    @classmethod
    def from_record(cls, job: draft_job_repo.DraftJobRecord, *, user: CurrentUser) -> DraftJobOut:
        err = job.error
        if err is not None and job.error_ref is not None:
            err = errors.message(
                err, job.error_ref, job.error_detail or "", steward=user.is_super_admin
            )
        return cls(
            job_id=job.job_id,
            thesis_id=job.thesis_id,
            job_kind=job.job_kind,
            status=job.status,
            stage=job.stage,
            progress_json=dict(job.progress_json),
            result_json=dict(job.result_json) if job.result_json is not None else None,
            error=err,
            created_at=job.created_at,
            updated_at=job.updated_at,
            finished_at=job.finished_at,
        )


class BuildStudioOut(BaseModel):
    asof: date
    thesis: ThesisDetail
    terms: list[ThesisTermOut] = Field(default_factory=list)
    candidates: list[CandidateOut] = Field(default_factory=list)
    counts: CandidateCountsOut
    readiness: CardReadinessOut
    playbooks: list[PlaybookSummaryOut] = Field(default_factory=list)
    active_job: DraftJobOut | None = None
    latest_job: DraftJobOut | None = None


class CandidateTransitionOut(BaseModel):
    candidate: CandidateOut
    ingest: PromoteIngestRef | None = None
    onboarding: PromoteOnboardingRef | None = None


class BulkTransitionOut(BaseModel):
    updated: list[CandidateOut] = Field(default_factory=list)
    skipped: list[UUID] = Field(default_factory=list)
    ingest: PromoteIngestRef | None = None
    onboarding: PromoteOnboardingRef | None = None


class MarkSeenOut(BaseModel):
    updated_count: int = 0


class CandidatePurityExtractOut(BaseModel):
    candidate: CandidateOut
    extraction: ExtractionResult


class SpinOutResponseOut(BaseModel):
    source_thesis: ThesisDetail
    new_thesis: ThesisDetail
    playbook_id: UUID
    playbook_name: str
    moved_security_ids: list[UUID] = Field(default_factory=list)
    moved_terms: int = 0


class GardenerCheckOut(BaseModel):
    theses_scanned: int = 0
    lifecycle_events_detected: int = 0
    lifecycle_alerts_written: int = 0
    mention_drops_detected: int = 0
    mention_drops_written: int = 0
    entrants_detected: int = 0
    entrants_written: int = 0
    radar_matches_detected: int = 0
    radar_matches_written: int = 0
    skipped_cache_miss: int = 0
    # false when a read or a save failed, or a stored filing list was missing: a zero above may not mean none
    finished: bool
    # plain sentences naming what the check left out, members with no SEC number included
    not_checked: list[str]
    summary: str = ""


BuildRunFormat = Literal["v1", "v2"]
# a listed file may also be one that could not be read: it cannot be opened or loaded
BuildListedRunFormat = Literal["v1", "v2", "unreadable"]
LoadRunMode = Literal["replace_inbox", "merge"]


class BuildSavedRunOut(BaseModel):
    run_id: str
    written_at: str | None = None
    job_id: str | None = None
    format: BuildListedRunFormat
    candidate_count: int
    term_count: int
    scope_segment: str | None = None


class BuildRunTermOut(BaseModel):
    term: str
    tier: str
    scope_segment: str | None = None
    authored_by: str | None = None
    source: str | None = None


class BuildRunCandidateOut(BaseModel):
    """One row of a saved Build Studio run as recorded; the Inbox may have moved it since. ``sub_tier`` and
    ``cik`` are ``None`` on an unresolved row (``cik`` also on older runs); ``quote`` only on a business-text
    hit; ``tail_sweep_line`` only for a tail-sweep line that was unread, had no bullet or joined another row.
    """

    security_id: UUID | None = None
    cik: str | None = None
    ticker: str | None = None
    company_name: str
    state: str
    triage_tier: int
    sub_tier: str | None = None
    proposed_segments: list[str] = Field(default_factory=list)
    discovery_sources: list[str] = Field(default_factory=list)
    matched_terms: list[str] = Field(default_factory=list)
    matched_signal_terms: list[str] = Field(default_factory=list)
    matched_broad_terms: list[str] = Field(default_factory=list)
    grounded: bool = False
    badges: list[str] = Field(default_factory=list)
    filing_hit_count: int = 0
    operating_hits: int = 0
    non_operating_hits: int = 0
    latest_filing_date: date | None = None
    latest_form: str | None = None
    sample_filings: list[SampleFilingOut] = Field(default_factory=list)
    quote: str | None = None
    fit_summary: str | None = None
    off_thesis: bool = False
    off_thesis_reason: str | None = None
    est_purity_pct: float | None = None
    est_purity_segment: str | None = None
    est_purity_source_url: HttpUrlOut = None
    est_purity_basis: str | None = None
    tail_sweep_role: str | None = None
    tail_sweep_listing: str | None = None
    tail_sweep_line: str | None = None


class BuildSavedRunDetailOut(BaseModel):
    """One saved Build Studio (`v2`) discovery run: its terms and hit caps at run time, its report and every
    row it found."""

    run_id: str
    written_at: str | None = None
    job_id: str | None = None
    scope_segment: str | None = None
    signal_hit_cap: int | None = None
    broad_hit_cap: int | None = None
    term_set: list[BuildRunTermOut] = Field(default_factory=list)
    report: discovery_v2.MultiNetRunReport
    candidates: list[BuildRunCandidateOut] = Field(default_factory=list)


class LoadSavedRunRequest(BaseModel):
    mode: LoadRunMode = "replace_inbox"


class SavedRunLeftOutOut(BaseModel):
    """The rows of a saved run a load left out, each counted once under the first reason that applies:
    ``damaged`` (the row or its company id could not be read), ``unresolved`` (the run never matched the name
    to a company), ``not_listed`` (not in the shared company list), ``repeated`` (an earlier row named the
    company)."""

    damaged: int = 0
    unresolved: int = 0
    not_listed: int = 0
    repeated: int = 0


class LoadSavedRunOut(BaseModel):
    """What a load did with every row of the file: ``row_count`` is ``loaded_count`` plus
    ``skipped_decided_count`` (names the user already decided, kept as they are) plus the ``left_out`` counts.
    """

    run_id: str
    format: BuildRunFormat
    mode: LoadRunMode
    row_count: int
    loaded_count: int
    cleared_inbox_count: int
    skipped_decided_count: int
    left_out: SavedRunLeftOutOut


# ---------------------------------------------------------------------------------------------------------
# Batched enrichment helpers (DATA reads + workspace overlap — zero N+1 queries)
# ---------------------------------------------------------------------------------------------------------


def _bucket_pips(value: float, cutoffs: tuple[float, ...]) -> int:
    return sum(1 for c in cutoffs if value >= c)


def _batch_price_and_adv(
    conn: psycopg.Connection, security_ids: Sequence[UUID], asof: date
) -> dict[UUID, dict[str, Any]]:
    """Latest close, price date, the 20-day average dollar volume (``volume_regime.compute``: none under 20
    volume bars, ``adv_20d_note`` says why) and the split list per security from shared DATA.

    Reads bars through ``PointInTimeData.price_history`` with ``serve_view(asof)`` so stock splits
    (``domain.splits.on_view_scale``) and NYSE holiday carries are handled identically to the dashboards.
    """
    ids = list(dict.fromkeys(security_ids))
    if not ids:
        return {}
    known_at, clock = serve_view(asof)
    pit = PointInTimeData(
        conn,
        asof=asof,
        known_at=known_at,
        clock=clock,
        workspace=DATA_TENANT_ID,
        basket=ids,
        bounds={"fact_price_eod": _PRICE_LOOKBACK_DAYS},
    )
    out: dict[UUID, dict[str, Any]] = {}
    for sid in ids:
        bars = pit.price_history(sid)
        if not bars:
            continue  # quiet: the candidate says "no price on file"
        latest = bars[-1]
        volume = volume_regime.compute(bars, asof)
        adv = next((m for m in (volume.metrics if volume else ()) if m.key == _ADV_KEY), None)
        listed_splits = [listed_from_row(r) for r in pit.split_events(sid)]
        out[sid] = {
            "latest_price": float(latest["close"]) if latest.get("close") is not None else None,
            "latest_price_date": latest["d"],
            "adv_20d_usd": adv.value if adv is not None else None,
            "adv_20d_note": (
                (adv.note if adv is not None else "no volume on file")
                if adv is None or adv.value is None
                else None
            ),
            "splits": listed_splits,
        }
    return out


def _batch_shares(
    conn: psycopg.Connection, security_ids: Sequence[UUID], asof: date
) -> dict[UUID, dict[str, Any]]:
    """Current platform share count row per security (DATA scope, as-of and set-aside filtered). On
    a live view a count the steward withheld as stale is left out, read as no count; a past as-of
    never applies a decision made today (invariant 1)."""
    return _batch_shares_read(conn, security_ids, asof)[0]


def _batch_shares_read(
    conn: psycopg.Connection, security_ids: Sequence[UUID], asof: date
) -> tuple[dict[UUID, dict[str, Any]], set[UUID]]:
    """``_batch_shares`` and the ids whose picked count the steward withheld (the cap says so)."""
    ids = list(dict.fromkeys(security_ids))
    if not ids:
        return {}, set()
    known_at, clock = serve_view(asof)
    batch = as_of_many(
        conn,
        "fact_shares_outstanding",
        security_ids=ids,
        asof=asof,
        known_at=known_at or db_now(conn),
        tenant_id=DATA_TENANT_ID,
        clock=clock,
    )
    held = withhold_rows(conn, ids, live=clock == "record")
    out: dict[UUID, dict[str, Any]] = {}
    withheld: set[UUID] = set()
    for sid, rows in batch.items():
        picked = pick_current(rows, not_after=asof)
        if picked is None:
            continue  # quiet: no share count is in effect yet, so the count and cap stay blank
        if withholds(held.get(sid), picked):
            withheld.add(sid)
        else:
            out[sid] = dict(picked)
    return out, withheld


def _batch_cash_burn(
    conn: psycopg.Connection, security_ids: Sequence[UUID], asof: date
) -> dict[UUID, dict[str, Any]]:
    """Current platform cash/burn row per security (DATA scope, as-of & set-aside filtered)."""
    ids = list(dict.fromkeys(security_ids))
    if not ids:
        return {}
    known_at, clock = serve_view(asof)
    batch = as_of_many(
        conn,
        "fact_cash_burn",
        security_ids=ids,
        asof=asof,
        known_at=known_at or db_now(conn),
        tenant_id=DATA_TENANT_ID,
        clock=clock,
    )
    out: dict[UUID, dict[str, Any]] = {}
    for sid, rows in batch.items():
        picked = pick_current(rows, not_after=asof)
        if picked is not None:
            out[sid] = dict(picked)
    return out


def _batch_confirmed_purity(
    conn: psycopg.Connection, workspace: UUID, security_ids: Sequence[UUID], asof: date
) -> dict[UUID, dict[str, Any]]:
    """Confirmed workspace purity per security from ``fact_revenue_mix`` (never reads ``~est``)."""
    ids = list(dict.fromkeys(security_ids))
    if not ids:
        return {}
    known_at, clock = serve_view(asof)
    batch = as_of_many(
        conn,
        "fact_revenue_mix",
        security_ids=ids,
        asof=asof,
        known_at=known_at or db_now(conn),
        tenant_id=workspace,
        clock=clock,
    )
    best: dict[UUID, dict[str, Any]] = {}
    for sid, rows in batch.items():
        if not rows:
            continue  # quiet: a company with no confirmed purity shows none
        best_row = max(rows, key=lambda r: float(r["mix_pct"]))
        best[sid] = {
            "mix_pct": float(best_row["mix_pct"]),
            "segment_label": best_row["segment_label"],
            "source_ref": best_row["source_ref"],
        }
    return best


def _batch_other_cards(
    conn: psycopg.Connection, workspace: UUID, exclude_thesis_id: UUID, security_ids: Sequence[UUID]
) -> dict[UUID, list[OtherCardRefOut]]:
    """Other live cards in the caller's workspace holding each security."""
    ids = list(dict.fromkeys(security_ids))
    if not ids:
        return {}
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT DISTINCT ON (bm.security_id, t.id)
                   bm.security_id, t.id AS thesis_id, t.name AS thesis_name, bm.segment
            FROM basket_member bm
            JOIN thesis t ON t.id = bm.thesis_id
            WHERE t.tenant_id = %s
              AND t.archived_at IS NULL
              AND t.id <> %s
              AND bm.security_id = ANY(%s)
            ORDER BY bm.security_id, t.id, bm.ordinal ASC
            """,
            (workspace, exclude_thesis_id, ids),
        )
        out: dict[UUID, list[OtherCardRefOut]] = {}
        for r in cur.fetchall():
            out.setdefault(r["security_id"], []).append(
                OtherCardRefOut(
                    thesis_id=r["thesis_id"],
                    thesis_name=r["thesis_name"],
                    segment=r["segment"],
                )
            )
        return out


def _pending_onboarding_count(conn: psycopg.Connection, security_ids: Sequence[UUID]) -> int:
    ids = list(dict.fromkeys(security_ids))
    if not ids:
        return 0
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT count(DISTINCT security_id) AS n
            FROM security_onboarding
            WHERE tenant_id = %s
              AND security_id = ANY(%s)
              AND status IN ('queued', 'in_progress')
            """,
            (DATA_TENANT_ID, ids),
        )
        row = cur.fetchone()
    return int(row["n"]) if row is not None else 0


def _enrich_candidates(
    conn: psycopg.Connection,
    thesis: Thesis,
    candidates: Sequence[ThesisCandidate],
    *,
    asof: date,
    scored_by_sid: dict[UUID, ScoredMemberOut] | None = None,
) -> list[CandidateOut]:
    """Hydrate `CandidateOut` rows with batched DATA facts, confirmed purity, and workspace overlap."""
    if not candidates:
        return []
    assert thesis.tenant_id is not None
    workspace = thesis.tenant_id
    all_sids = list(dict.fromkeys(c.security_id for c in candidates if c.security_id is not None))

    ident_for = master.identity_for(conn, all_sids, tenant_id=DATA_TENANT_ID) if all_sids else {}
    secs_for = master.get_many(conn, all_sids, tenant_id=DATA_TENANT_ID) if all_sids else {}
    price_map = _batch_price_and_adv(conn, all_sids, asof)
    shares_map, shares_withheld = _batch_shares_read(conn, all_sids, asof)
    # the dashboards' price-reaching data flags: they withhold a cap on screen (``platform_values.market_cap``)
    known_at, clock = serve_view(asof)
    # a scored member's cap carries its own verdict; only the other rows need the flags read
    scored_sids = set(scored_by_sid or {})
    flag_for = price_flag_reasons(
        conn,
        [sid for sid in all_sids if sid not in scored_sids],
        asof,
        known_at=known_at,
        clock=clock,
    )
    cash_map = _batch_cash_burn(conn, all_sids, asof)
    purity_map = _batch_confirmed_purity(conn, workspace, all_sids, asof)
    other_cards_map = _batch_other_cards(conn, workspace, thesis.id, all_sids)

    # Index basket_member rows by security_id and thesis term tiers for live sub-tier classification.
    members_by_sid: dict[UUID, list[BasketMember]] = {}
    for m in thesis.basket:
        if m.security_id is not None:
            members_by_sid.setdefault(m.security_id, []).append(m)
    term_tier_by_key: dict[str, TermTier] = {
        e.term.strip().casefold(): e.tier for e in thesis.term_set if e.term.strip()
    }

    scored_map = scored_by_sid or {}
    out: list[CandidateOut] = []

    for c in candidates:
        sid = c.security_id
        sec = secs_for.get(sid) if sid is not None else None
        ident = ident_for.get(sid, {}) if sid is not None else {}
        scored = scored_map.get(sid) if sid is not None else None
        m_rows = members_by_sid.get(sid, []) if sid is not None else []
        first_m = m_rows[0] if m_rows else None
        cik = sec.cik if sec is not None else None

        ev = c.evidence_json or {}
        sample_filings: list[SampleFilingOut] = []
        for sf in ev.get("sample_filings") or []:
            if isinstance(sf, dict):
                raw_url = sf.get("url") or source_url(sf.get("accession"), cik)
                sample_filings.append(
                    SampleFilingOut(
                        form=sf.get("form"),
                        filed=sf.get("filed"),
                        accession=sf.get("accession"),
                        url=raw_url,
                    )
                )

        etf_weights: list[EtfWeightOut] = []
        for ew in ev.get("etf_weights") or []:
            if isinstance(ew, dict) and ew.get("etf_ticker"):
                etf_weights.append(
                    EtfWeightOut(
                        etf_ticker=str(ew["etf_ticker"]),
                        pct_val=float(ew["pct_val"]) if ew.get("pct_val") is not None else None,
                        report_date=ew.get("report_date"),
                        source_ref=ew.get("source_ref"),
                    )
                )

        ev_alert = (
            ev.get("lifecycle_alert") if isinstance(ev.get("lifecycle_alert"), dict) else None
        )
        raw_alert = c.lifecycle_alert_json or (
            ev_alert if (ev_alert is not None and not ev_alert.get("dismissed")) else None
        )
        lifecycle_alert = None
        if isinstance(raw_alert, dict) and raw_alert.get("event_kind"):
            lifecycle_alert = LifecycleAlertOut(
                event_kind=str(raw_alert["event_kind"]),
                form=raw_alert.get("form"),
                accession=raw_alert.get("accession"),
                filed=raw_alert.get("filed"),
                detail=raw_alert.get("detail"),
                source_ref=source_url(raw_alert.get("source_ref"), cik),
            )

        # a tail-sweep line that was unread or had no bullet shows as written, so a person can see it (#9)
        quote = ev.get("quote") or ev.get("excerpt") or ev.get("tail_sweep_line")
        badges = [str(b) for b in (ev.get("badges") or []) if b]
        gardener_badge = str(ev["gardener_badge"]) if ev.get("gardener_badge") else None
        mention_drop = ev.get("mention_drop") if isinstance(ev.get("mention_drop"), dict) else None

        # Price / ADV
        pm = price_map.get(sid, {}) if sid is not None else {}
        latest_price: float | None = pm.get("latest_price")
        latest_price_date: date | None = pm.get("latest_price_date")
        adv_20d_usd: float | None = pm.get("adv_20d_usd")
        adv_20d_note: str | None = pm.get("adv_20d_note") if pm else "no price on file"

        # Shares & market cap: the owner's cap (``cap_of``); a basket member's is the Workbench score's, so it
        # matches the Cockpit. A withheld cap is None everywhere, the Inbox sub-tier included; its gap says why.
        sh_row = shares_map.get(sid) if sid is not None else None
        shares_val: float | None = float(sh_row["shares"]) if sh_row is not None else None
        cap_gap: tuple[str, str | None] | None
        if scored is not None:
            stated_cap = scored.market_cap.value
            cap_gap = market_cap_gap(scored.market_cap)
        else:
            close = (
                (latest_price_date, latest_price)
                if latest_price is not None and latest_price_date is not None
                else None
            )
            cell = cap_of(
                shares_withheld=sid in shares_withheld,
                close=close,
                shares={k: sh_row.get(k) for k in ads.SHARE_KEYS} if sh_row is not None else None,
                splits=tuple(pm.get("splits") or ()),
            )
            stated_cap = cell.value
            flag = flag_for.get(sid) if sid is not None else None
            if flag is not None and (sh_row is not None or close is not None):
                cap_gap = ("flagged", cap_words("flagged", flag))
            elif cell.gap == "withheld" or (
                cell.gap is not None and (sh_row is not None or close is not None)
            ):
                cap_gap = (cell.gap, cap_words(cell.gap, cell.note))
            else:
                cap_gap = None
        market_cap_usd = stated_cap if cap_gap is None else None
        band = cap_tier(market_cap_usd)

        # Cash / burn / runway
        cb_row = cash_map.get(sid) if sid is not None else None
        cash_usd: float | None = float(cb_row["cash_usd"]) if cb_row is not None else None
        quarterly_burn_usd: float | None = (
            float(cb_row["quarterly_burn_usd"]) if cb_row is not None else None
        )
        runway_applies = bool(ident.get("runway_applies", True))
        cash_generative = bool(
            runway_applies and quarterly_burn_usd is not None and quarterly_burn_usd <= 0
        )
        runway_months: float | None = None
        runway_pips: int | None = None
        if scored is not None:
            runway_months = scored.runway.value
            runway_pips = scored.runway.pips
        elif runway_applies and cash_usd is not None and quarterly_burn_usd is not None:
            if quarterly_burn_usd <= 0:
                runway_months = None
                runway_pips = len(DEFAULT_CONFIG.runway_pip_months)
            else:
                months = cash_usd / (quarterly_burn_usd / _MONTHS_PER_QUARTER)
                runway_months = round(months, 1)
                runway_pips = _bucket_pips(months, DEFAULT_CONFIG.runway_pip_months)

        # Dilution (from read_scored when available)
        dilution_overhang_pct = scored.dilution.value if scored is not None else None
        dilution_pips = scored.dilution.pips if scored is not None else None
        dilution_read = dilution_read_status(scored.dilution) if scored is not None else None

        # Confirmed purity (fact_revenue_mix ONLY — never ~est!)
        pur = purity_map.get(sid) if sid is not None else None
        confirmed_purity_pct: float | None = pur["mix_pct"] if pur is not None else None
        confirmed_purity_segment: str | None = pur["segment_label"] if pur is not None else None
        confirmed_purity_source_url = (
            source_url(pur["source_ref"], cik) if pur is not None else None
        )
        confirmed_purity_pips: int | None = (
            scored.purity.pips
            if scored is not None and scored.purity.pips is not None
            else (
                _bucket_pips(confirmed_purity_pct, DEFAULT_CONFIG.purity_pip_pct)
                if confirmed_purity_pct is not None
                else None
            )
        )

        def _s(key: str) -> str | None:
            v = ident.get(key)
            return v if isinstance(v, str) else None

        ticker_val = sec.ticker if sec and sec.ticker else c.ticker
        company_name_val = sec.name if sec and sec.name else c.company_name
        listing_status_val = (
            (sec.status.value if hasattr(sec.status, "value") else str(sec.status))
            if sec is not None and sec.status is not None
            else None
        )

        raw_sig_terms = ev.get("matched_signal_terms")
        raw_broad_terms = ev.get("matched_broad_terms")
        if isinstance(raw_sig_terms, list) or isinstance(raw_broad_terms, list):
            matched_signal_terms = [str(t) for t in (raw_sig_terms or []) if str(t).strip()]
            matched_broad_terms = [str(t) for t in (raw_broad_terms or []) if str(t).strip()]
        else:
            # Backfill split from the thesis's current term_set for candidates discovered pre-upgrade.
            matched_signal_terms = [
                t
                for t in c.matched_terms
                if term_tier_by_key.get(t.strip().casefold()) is TermTier.SIGNAL
            ]
            matched_broad_terms = [
                t
                for t in c.matched_terms
                if term_tier_by_key.get(t.strip().casefold()) is not TermTier.SIGNAL
            ]

        grounded_flag = bool(ev.get("grounded")) or bool(c.fit_summary.strip()) or c.off_thesis
        forms_for_sub = [sf.form for sf in sample_filings if sf.form] + (
            [c.latest_form] if c.latest_form else []
        )
        forms_upper_cand = {" ".join(f.split()).upper() for f in forms_for_sub if f}
        if (
            (_s("sector") or "").strip() == BLANK_CHECKS
            and bool(forms_upper_cand & discovery_v2._SPAC_DA_FORMS)
            and "SPAC DA" not in badges
        ):
            badges.append("SPAC DA")

        sub_tier_val: discovery_v2.SubTier | None = None
        if c.state == "inbox":
            sub_tier_val = discovery_v2.classify_inbox_sub_tier(
                discovery_v2.CandidateSignals(
                    discovery_sources=c.discovery_sources,
                    matched_signal_terms=matched_signal_terms,
                    matched_broad_terms=matched_broad_terms,
                    operating_hits=c.operating_hits,
                    non_operating_hits=c.non_operating_hits,
                    forms=forms_for_sub,
                    latest_filing_date=c.latest_filing_date,
                    instrument_kind=sec.instrument_kind if sec is not None else None,
                    sector=_s("sector"),
                    has_spac_da=("SPAC DA" in badges) or (gardener_badge == "SPAC DA"),
                    asof=asof,
                    listing_status=listing_status_val,
                    ticker=(ticker_val or ""),
                    market_cap_usd=market_cap_usd,
                    off_thesis=c.off_thesis,
                    company_name=company_name_val,
                )
            )

        out.append(
            CandidateOut(
                id=c.id,
                thesis_id=c.thesis_id,
                security_id=sid,
                ticker=ticker_val,
                company_name=company_name_val,
                state=c.state,
                triage_tier=c.triage_tier,
                sub_tier=sub_tier_val,
                proposed_segments=list(c.proposed_segments),
                discovery_sources=list(c.discovery_sources),
                matched_terms=list(c.matched_terms),
                matched_signal_terms=matched_signal_terms,
                matched_broad_terms=matched_broad_terms,
                grounded=grounded_flag,
                filing_hit_count=c.filing_hit_count,
                operating_hits=c.operating_hits,
                non_operating_hits=c.non_operating_hits,
                latest_filing_date=c.latest_filing_date,
                latest_form=c.latest_form,
                sample_filings=sample_filings,
                quote=str(quote) if isinstance(quote, str) and quote.strip() else None,
                badges=badges,
                etf_weights=etf_weights,
                gardener_badge=gardener_badge,
                mention_drop=mention_drop,
                fit_summary=c.fit_summary,
                off_thesis=c.off_thesis,
                off_thesis_reason=c.off_thesis_reason,
                est_purity_pct=c.est_purity_pct,
                est_purity_segment=c.est_purity_segment,
                est_purity_source_url=source_url(c.est_purity_source_ref, cik),
                est_purity_basis=c.est_purity_basis,
                decision_reason=c.decision_reason,
                retired_source_url=source_url(c.retired_source_ref, cik),
                lifecycle_alert=lifecycle_alert,
                seen_by_user=c.seen_by_user,
                first_seen_at=c.first_seen_at,
                updated_at=c.updated_at,
                segments=list(dict.fromkeys(m.segment for m in m_rows if m.segment is not None)),
                context_role=first_m.context_role if first_m is not None else None,
                conviction=first_m.conviction if first_m is not None else None,
                signed_off=any(m.signed_off for m in m_rows),
                authored_by=first_m.authored_by if first_m is not None else None,
                cik=cik,
                edgar_url=edgar_company_url(cik),
                sector=_s("sector"),
                exchange=_s("exchange"),
                origin=_s("origin"),
                foreign_filer_form=_s("foreign_filer_form"),
                business_type=ident.get("business_type"),  # type: ignore[arg-type]
                business_supersector=ident.get("business_supersector"),  # type: ignore[arg-type]
                instrument_kind=sec.instrument_kind if sec is not None else None,
                price_symbol=_s("price_symbol"),
                listing_status=(
                    (sec.status.value if hasattr(sec.status, "value") else str(sec.status))
                    if sec is not None and sec.status is not None
                    else None
                ),
                latest_price=latest_price,
                latest_price_date=latest_price_date,
                adv_20d_usd=adv_20d_usd,
                adv_20d_note=adv_20d_note,
                shares_outstanding=shares_val,
                market_cap_usd=market_cap_usd,
                cap_tier=band.value if band is not None else None,
                market_cap_gap=cap_gap[0] if cap_gap is not None else None,
                market_cap_note=cap_gap[1] if cap_gap is not None else None,
                cash_usd=cash_usd,
                quarterly_burn_usd=quarterly_burn_usd,
                runway_months=runway_months,
                runway_pips=runway_pips,
                cash_generative=cash_generative,
                dilution_overhang_pct=dilution_overhang_pct,
                dilution_pips=dilution_pips,
                dilution_read=dilution_read,
                confirmed_purity_pct=confirmed_purity_pct,
                confirmed_purity_segment=confirmed_purity_segment,
                confirmed_purity_pips=confirmed_purity_pips,
                confirmed_purity_source_url=confirmed_purity_source_url,
                other_cards=other_cards_map.get(sid, []) if sid is not None else [],
            )
        )
    return out


def _compute_workspace_overlaps(
    conn: psycopg.Connection,
    workspace: UUID,
    *,
    tickers: Sequence[str],
    terms: Sequence[str],
) -> list[WorkspaceOverlapCardOut]:
    """Find caller's existing live cards overlapping on supplied tickers or proposed terms."""
    want_tickers = {t.strip().upper() for t in tickers if t and t.strip()}
    want_terms = {t.strip().lower() for t in terms if t and t.strip()}
    if not want_tickers and not want_terms:
        return []
    existing = thesis_repo.list_all(conn, workspace=workspace, include_archived=False)
    overlaps: list[WorkspaceOverlapCardOut] = []
    for card in existing:
        card_tickers = {m.ticker.strip().upper() for m in card.basket if m.ticker}
        card_terms = {
            e.term.strip().lower(): e.term.strip() for e in card.term_set if e.term.strip()
        }
        matched_t = sorted(want_tickers & card_tickers)
        matched_k = sorted(card_terms[k] for k in (want_terms & set(card_terms)))
        if matched_t or matched_k:
            overlaps.append(
                WorkspaceOverlapCardOut(
                    thesis_id=card.id,
                    thesis_name=card.name,
                    matched_tickers=matched_t,
                    matched_terms=matched_k,
                )
            )
    overlaps.sort(
        key=lambda o: (-(len(o.matched_tickers) + len(o.matched_terms)), o.thesis_name.lower())
    )
    return overlaps


def _running_discovery_jobs_count(
    conn: psycopg.Connection, *, running_ttl_s: float | None = None
) -> int:
    ttl = get_settings().draft_job_running_ttl_s if running_ttl_s is None else running_ttl_s
    with conn.cursor() as cur:
        if ttl > 0:
            cur.execute(
                """
                SELECT count(*) AS n
                FROM draft_job
                WHERE status = 'running'
                  AND updated_at >= now() - (%s * interval '1 second')
                """,
                (float(ttl),),
            )
        else:
            cur.execute("SELECT count(*) AS n FROM draft_job WHERE status = 'running'")
        row = cur.fetchone()
    return int(row["n"]) if row is not None else 0


# ---------------------------------------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------------------------------------


@router.post(
    "/blueprint",
    response_model=BlueprintResponseOut,
    dependencies=[Depends(allowance.charge("term_run"))],
)
def generate_blueprint(
    req: BlueprintRequest,
    conn: psycopg.Connection = Depends(get_conn),
    workspace: UUID = Depends(get_workspace),
    research_llm: LLMClient = Depends(get_research_client),
    decompose_llm: LLMClient = Depends(get_decompose_client),
    edgar: EdgarClient = Depends(get_edgar_client),
) -> BlueprintResponseOut:
    """Draft a web-grounded Thesis Blueprint + live EFTS pre-flight probes + workspace overlap check."""
    if not req.narrative.strip():
        raise HTTPException(status_code=422, detail="narrative cannot be blank")

    # End any read transaction before outbound LLM/EDGAR requests.
    conn.rollback()
    bp = build_thesis_blueprint(
        conn,
        research_llm,
        decompose_llm,
        edgar,
        narrative=req.narrative,
        anchor_tickers=req.anchor_tickers,
        anchor_etfs=req.anchor_etfs,
        seed_terms=req.seed_terms,
        web_search=req.web_search,
        tenant_id=DATA_TENANT_ID,
    )

    all_proposed_terms: list[str] = [t.term for t in bp.umbrella_terms]
    for link in bp.links:
        all_proposed_terms.extend(t.term for t in link.terms)
    all_proposed_tickers = [
        *req.anchor_tickers,
        *req.anchor_etfs,
        *(e.ticker for e in bp.suggested_etfs),
    ]
    overlaps = _compute_workspace_overlaps(
        conn,
        workspace,
        tickers=all_proposed_tickers,
        terms=all_proposed_terms,
    )
    return BlueprintResponseOut(
        narrative=bp.narrative,
        links=bp.links,
        umbrella_terms=bp.umbrella_terms,
        reverse_seeded_terms=bp.reverse_seeded_terms,
        suggested_etfs=bp.suggested_etfs,
        draft_catalysts=bp.draft_catalysts,
        draft_kill_criteria=bp.draft_kill_criteria,
        web_research_status=bp.web_research_status,
        llm_available=bp.llm_available,
        truncated=bp.truncated,
        cut_notes=bp.cut_notes,
        workspace_overlaps=overlaps,
    )


def _commit_single_card(
    conn: psycopg.Connection,
    workspace: UUID,
    *,
    existing_thesis: Thesis | None,
    name: str,
    narrative: str,
    links: Sequence[CommitBlueprintLinkIn],
    terms: Sequence[term_repo.TermInput],
    anchor_tickers: Sequence[str],
    anchor_etfs: Sequence[str],
    draft_catalysts: Sequence[CommitBlueprintCatalystIn],
    draft_kill_criteria: Sequence[str],
    user: CurrentUser,
) -> tuple[Thesis, list[UUID], int, list[str]]:
    """Write one card (or upgrade an existing card), its terms, anchors, catalysts, and kill criteria. The last
    item is the typed anchors with no company in the company list, which are not on the card (invariant #11).
    """
    # Resolve supplied anchors/ETFs strictly against existing DATA security_master (zero master writes).
    lookup_tickers = list(dict.fromkeys([*anchor_tickers, *anchor_etfs]))
    sid_by_ticker = (
        master.ids_for_tickers(conn, lookup_tickers, tenant_id=DATA_TENANT_ID)
        if lookup_tickers
        else {}
    )
    secs_by_sid = (
        master.get_many(conn, sid_by_ticker.values(), tenant_id=DATA_TENANT_ID)
        if sid_by_ticker
        else {}
    )

    non_silent_links: list[Segment] = []
    seen_labels: set[str] = set()
    if existing_thesis is not None:
        for seg in existing_thesis.segments:
            if reserved_label(seg.label) is None and seg.label not in seen_labels:
                seen_labels.add(seg.label)
                non_silent_links.append(seg)
    for lk in links:
        lbl = lk.label.strip()
        if not lbl or reserved_label(lbl) is not None or lbl in seen_labels:
            continue  # quiet: blank, already on the card, or a built-in label commit_blueprint reports
        seen_labels.add(lbl)
        non_silent_links.append(Segment(label=lbl, descriptor=lk.descriptor.strip() or None))

    default_voting_seg = non_silent_links[0].label if non_silent_links else None
    basket: list[BasketMember] = list(existing_thesis.basket) if existing_thesis is not None else []
    existing_sids = {m.security_id for m in basket if m.security_id is not None}
    added_sids: list[UUID] = []
    missing_anchors: dict[str, None] = {}  # in typed order, once each

    etf_ticker_set = {t.strip().upper() for t in anchor_etfs if t and t.strip()}
    for tkr in lookup_tickers:
        t_up = tkr.strip().upper()
        sid = sid_by_ticker.get(t_up)
        if sid is None:
            missing_anchors[t_up] = None
            continue  # quiet: named in the reply (``anchors_not_added``)
        if sid in existing_sids:
            continue  # quiet: already on the card
        sec = secs_by_sid.get(sid)
        is_etf = (sec is not None and sec.instrument_kind is InstrumentKind.ETF) or (
            t_up in etf_ticker_set
        )
        # Never put an equity into ETFs unless master says etf, and always route master ETFs to ETFs.
        if sec is not None and sec.instrument_kind is InstrumentKind.ETF:
            seg = ETFS_LABEL
        elif is_etf:
            # Non-ETF security in master cannot sit in ETFs (fund_conflicts rule); route to default voting link.
            seg = default_voting_seg
        else:
            seg = default_voting_seg
        basket.append(
            BasketMember(
                ticker=sec.ticker if sec and sec.ticker else t_up,
                role=(sec.name if sec and sec.name else t_up),
                security_id=sid,
                segment=seg,
                authored_by=Authorship.OPERATOR_SET,
                signed_off=True,
            )
        )
        existing_sids.add(sid)
        added_sids.append(sid)

    thesis_id = existing_thesis.id if existing_thesis is not None else uuid4()
    dedup_term_keys = {t.term.strip().lower() for t in terms if t.term.strip()}
    workspace_caps.check(
        conn,
        workspace,
        thesis_id=thesis_id,
        adding=workspace_caps.Adding.SAVE,
        live_after=True if existing_thesis is None else None,
        company_ids_after={m.security_id for m in basket if m.security_id is not None},
        terms_after=len(dedup_term_keys),
    )

    added_sid_set = set(added_sids)
    kept_exclusions = (
        [e for e in existing_thesis.exclusions if e.security_id not in added_sid_set]
        if existing_thesis is not None
        else []
    )
    thesis_obj = (
        existing_thesis.model_copy(
            update={
                "name": name,
                "narrative": narrative,
                "segments": with_silent_links(non_silent_links),
                "basket": basket,
                "exclusions": kept_exclusions,
            }
        )
        if existing_thesis is not None
        else Thesis(
            id=thesis_id,
            tenant_id=workspace,
            name=name,
            narrative=narrative,
            segments=with_silent_links(non_silent_links),
            basket=basket,
        )
    )
    thesis_repo.upsert(conn, thesis_obj)
    if existing_thesis is not None and len(kept_exclusions) != len(existing_thesis.exclusions):
        thesis_repo.set_exclusions(conn, thesis_obj.id, kept_exclusions, tenant_id=workspace)

    stored_terms = term_repo.replace_terms(conn, thesis_obj.id, workspace, terms)

    # Mirror newly added anchor members into thesis_candidate atomically.
    if added_sids:
        cand_rows: list[CandidateUpsert] = []
        target_by_sid: dict[UUID, tuple[CandidateState, list[str]]] = {}
        for sid in added_sids:
            m = next(bm for bm in basket if bm.security_id == sid)
            sec = secs_by_sid.get(sid)
            target_state: CandidateState = "silent" if is_silent(m) else "voting"
            target_segs = [m.segment] if m.segment else []
            target_by_sid[sid] = (target_state, target_segs)
            cand_rows.append(
                CandidateUpsert(
                    security_id=sid,
                    ticker=m.ticker,
                    company_name=(sec.name if sec and sec.name else m.role),
                    state=target_state,
                    triage_tier=1,
                    proposed_segments=target_segs,
                    discovery_sources=["manual"],
                    seen_by_user=True,
                )
            )
        upserted_cands = candidate_repo.upsert_candidates(conn, thesis_obj.id, workspace, cand_rows)
        with conn.cursor() as cur:
            for cand in upserted_cands:
                if cand.security_id is None:
                    continue  # quiet: every row written here came from a company id
                target_state, target_segs = target_by_sid[cand.security_id]
                if cand.state != target_state:
                    cur.execute(
                        """
                        UPDATE thesis_candidate
                        SET state = %s,
                            proposed_segments = %s,
                            decision_reason = NULL,
                            retired_source_ref = NULL,
                            seen_by_user = true,
                            updated_at = now()
                        WHERE id = %s AND tenant_id = %s
                        """,
                        (target_state, target_segs, cand.id, workspace),
                    )

    # Draft catalysts (always counting=False via thesis_repo.set_catalysts — NEVER thesis_catalyst_repo!).
    if draft_catalysts:
        existing_cats = list(existing_thesis.catalysts) if existing_thesis is not None else []
        existing_labels = {c.label.strip().lower() for c in existing_cats}
        new_cats = list(existing_cats)
        for dc in draft_catalysts:
            lbl = dc.label.strip()
            if not lbl or lbl.lower() in existing_labels:
                continue  # quiet: blank, or the card keeps its own catalyst of that label
            existing_labels.add(lbl.lower())
            new_cats.append(
                Catalyst(
                    id=uuid4(),
                    label=lbl,
                    kind=dc.kind.strip() or "macro",
                    when_date=dc.when_date,
                    when_label=dc.when_label.strip() if dc.when_label else None,
                )
            )
        thesis_repo.set_catalysts(
            conn, thesis_obj.id, new_cats, tenant_id=workspace, user_id=user.id
        )

    if draft_kill_criteria:
        existing_kills = list(existing_thesis.kill_criteria) if existing_thesis is not None else []
        existing_ktext = {k.text.strip().lower() for k in existing_kills}
        new_kills = list(existing_kills)
        for txt in draft_kill_criteria:
            clean = txt.strip()
            if not clean or clean.lower() in existing_ktext:
                continue  # quiet: blank, or already on the card word for word
            existing_ktext.add(clean.lower())
            new_kills.append(KillCriterion(id=uuid4(), text=clean))
        thesis_repo.set_kill_criteria(conn, thesis_obj.id, new_kills, tenant_id=workspace)

    return thesis_obj, added_sids, len(stored_terms), list(missing_anchors)


def _report_reserved_links(links: Sequence[CommitBlueprintLinkIn]) -> None:
    """Count a saved blueprint's links left out, with their terms, for carrying a built-in link's label. The
    wizard refuses such a label, so this sees other callers. Never says whose, or what was typed."""
    left_out = [lk for lk in links if reserved_label(lk.label) is not None]
    if left_out:
        n_terms = sum(len(lk.terms) for lk in left_out)
        ops_issue.report(
            BLUEPRINT_LINK_NOT_SAVED,
            message=f"links left out: {len(left_out)}, with search terms: {n_terms}",
        )


@router.post("/commit-blueprint", response_model=CommitBlueprintOut)
def commit_blueprint(
    req: CommitBlueprintRequest,
    conn: psycopg.Connection = Depends(get_conn),
    workspace: UUID = Depends(get_workspace),
    user: CurrentUser = Depends(require_user),
) -> CommitBlueprintOut:
    """Atomically commit a Blueprint as either 1 card (`single_card`) or a Playbook + N sibling cards (`playbook`)."""
    clean_name = req.name.strip()
    if not clean_name:
        raise HTTPException(status_code=422, detail="name cannot be blank")
    if not req.narrative.strip():
        raise HTTPException(status_code=422, detail="narrative cannot be blank")

    if req.mode == "single_card":
        existing_thesis: Thesis | None = None
        if req.existing_thesis_id is not None:
            existing_thesis = thesis_repo.get(conn, req.existing_thesis_id, workspace=workspace)
            if existing_thesis is None:
                raise HTTPException(status_code=404, detail="thesis not found")

        term_inputs: list[term_repo.TermInput] = []
        if existing_thesis is not None:
            for existing_t in term_repo.list_terms(conn, existing_thesis.id, workspace):
                term_inputs.append(
                    term_repo.TermInput(
                        term=existing_t.term,
                        tier=existing_t.tier,
                        scope_segment=existing_t.scope_segment,
                        authored_by=existing_t.authored_by,
                        source=existing_t.source,
                    )
                )
        for ut in req.umbrella_terms:
            term_inputs.append(
                term_repo.TermInput(
                    term=ut.term,
                    tier=ut.tier,
                    scope_segment=None,
                    authored_by=Authorship.OPERATOR_SET.value,
                    source=ut.source,
                )
            )
        for lk in req.links:
            lbl = lk.label.strip()
            if not lbl or reserved_label(lbl) is not None:
                continue  # quiet: blank, or a built-in label ``_report_reserved_links`` counts
            for lt in lk.terms:
                term_inputs.append(
                    term_repo.TermInput(
                        term=lt.term,
                        tier=lt.tier,
                        scope_segment=lbl,
                        authored_by=Authorship.OPERATOR_SET.value,
                        source=lt.source,
                    )
                )

        try:
            thesis_obj, added_sids, terms_count, not_added = _commit_single_card(
                conn,
                workspace,
                existing_thesis=existing_thesis,
                name=clean_name,
                narrative=req.narrative.strip(),
                links=req.links,
                terms=term_inputs,
                anchor_tickers=req.anchor_tickers,
                anchor_etfs=req.anchor_etfs,
                draft_catalysts=req.draft_catalysts,
                draft_kill_criteria=req.draft_kill_criteria,
                user=user,
            )
            probe_stats = [
                term_repo.TermProbeStat(
                    term=t.term,
                    match_all_scopes=True,
                    hits=t.probe_hits,
                    op_ratio=t.probe_op_ratio,
                    sample_tickers=list(t.probe_sample_tickers),
                )
                for t in [*req.umbrella_terms, *(lt for lk in req.links for lt in lk.terms)]
                if t.probe_hits is not None
            ]
            if probe_stats:
                term_repo.update_probe_stats(conn, thesis_obj.id, workspace, probe_stats)
            conn.commit()
        except HTTPException:
            conn.rollback()
            raise
        _report_reserved_links(req.links)
        ingest_ref, onboarding_ref = start_member_load(conn, user, thesis_obj.id, set(added_sids))
        return CommitBlueprintOut(
            mode="single_card",
            cards=[
                CommitBlueprintCardOut(
                    thesis_id=thesis_obj.id,
                    name=thesis_obj.name,
                    terms_count=terms_count,
                    anchors_added=len(added_sids),
                    anchors_not_added=not_added,
                    ingest=ingest_ref,
                    onboarding=onboarding_ref,
                )
            ],
        )

    # mode == "playbook": create Playbook + N sibling cards (one per non-silent link).
    valid_links = [
        lk for lk in req.links if lk.label.strip() and reserved_label(lk.label.strip()) is None
    ]
    if not valid_links:
        raise HTTPException(
            status_code=422, detail="playbook mode requires at least one value-chain link"
        )

    created_cards: list[tuple[Thesis, list[UUID], int, list[str], str | None]] = []
    try:
        for idx, lk in enumerate(valid_links):
            card_name = f"{clean_name}: {lk.label.strip()}"
            card_terms: list[term_repo.TermInput] = [
                term_repo.TermInput(
                    term=lt.term,
                    tier=lt.tier,
                    scope_segment=lk.label.strip(),
                    authored_by=Authorship.OPERATOR_SET.value,
                    source=lt.source,
                )
                for lt in lk.terms
            ]
            # Attach umbrella terms to every sibling card as card-wide terms so recall stays intact.
            for ut in req.umbrella_terms:
                card_terms.append(
                    term_repo.TermInput(
                        term=ut.term,
                        tier=ut.tier,
                        scope_segment=None,
                        authored_by=Authorship.OPERATOR_SET.value,
                        source=ut.source,
                    )
                )
            thesis_obj, added_sids, terms_count, not_added = _commit_single_card(
                conn,
                workspace,
                existing_thesis=None,
                name=card_name,
                narrative=req.narrative.strip(),
                links=[lk],
                terms=card_terms,
                anchor_tickers=req.anchor_tickers if idx == 0 else [],
                anchor_etfs=req.anchor_etfs if idx == 0 else [],
                draft_catalysts=req.draft_catalysts if idx == 0 else [],
                draft_kill_criteria=req.draft_kill_criteria,
                user=user,
            )
            card_probe_stats = [
                term_repo.TermProbeStat(
                    term=t.term,
                    match_all_scopes=True,
                    hits=t.probe_hits,
                    op_ratio=t.probe_op_ratio,
                    sample_tickers=list(t.probe_sample_tickers),
                )
                for t in [*req.umbrella_terms, *lk.terms]
                if t.probe_hits is not None
            ]
            if card_probe_stats:
                term_repo.update_probe_stats(conn, thesis_obj.id, workspace, card_probe_stats)
            created_cards.append(
                (thesis_obj, added_sids, terms_count, not_added, lk.role_note or lk.label.strip())
            )

        pb_name = (req.playbook_name or clean_name).strip()
        pb = playbook_repo.create_playbook(
            conn,
            workspace,
            name=pb_name,
            narrative=req.narrative.strip(),
            cards=[
                playbook_repo.PlaybookCardInput(thesis_id=t.id, position=i, role_note=rnote)
                for i, (t, _, _, _, rnote) in enumerate(created_cards)
            ],
        )
        conn.commit()
    except HTTPException:
        conn.rollback()
        raise

    _report_reserved_links(req.links)
    card_outs: list[CommitBlueprintCardOut] = []
    for t, added_sids, terms_count, not_added, _ in created_cards:
        ingest_ref, onboarding_ref = start_member_load(conn, user, t.id, set(added_sids))
        card_outs.append(
            CommitBlueprintCardOut(
                thesis_id=t.id,
                name=t.name,
                terms_count=terms_count,
                anchors_added=len(added_sids),
                anchors_not_added=not_added,
                ingest=ingest_ref,
                onboarding=onboarding_ref,
            )
        )
    return CommitBlueprintOut(
        mode="playbook",
        playbook_id=pb.id,
        playbook_name=pb.name,
        cards=card_outs,
    )


@router.get("/inbox-counts", response_model=InboxCountsOut)
def get_inbox_counts(
    conn: psycopg.Connection = Depends(get_conn),
    workspace: UUID = Depends(get_workspace),
) -> InboxCountsOut:
    """Return total and unseen Inbox counts per thesis_id across the caller's workspace."""
    total = candidate_repo.inbox_counts_for_workspace(conn, workspace, unseen_only=False)
    unseen = candidate_repo.inbox_counts_for_workspace(conn, workspace, unseen_only=True)
    return InboxCountsOut(
        counts={str(k): v for k, v in total.items()},
        unseen_counts={str(k): v for k, v in unseen.items()},
    )


@router.get(
    "/theses/{thesis_id}/studio",
    response_model=BuildStudioOut,
    dependencies=[Depends(get_thesis_or_404)],
)
def get_build_studio(
    asof: AsofDate | None = Query(
        None, description="as-of date for scored/DATA facts (defaults to current market date)"
    ),
    conn: psycopg.Connection = Depends(get_conn),
    thesis: Thesis = Depends(get_thesis_or_404),
    user: CurrentUser = Depends(require_user),
) -> BuildStudioOut:
    """Consolidated Build Studio read: thesis detail, scoped terms, batched enriched candidates,
    funnel counts, card readiness strip, attached playbooks, and active discovery job."""
    assert thesis.tenant_id is not None
    workspace = thesis.tenant_id
    effective_asof = asof or market_today()

    detail = read_thesis_detail(conn, thesis, today=market_today())
    term_rows = term_repo.list_terms(conn, thesis.id, workspace)
    cand_rows = candidate_repo.list_candidates(conn, thesis.id, workspace)

    scored = read_scored(conn, thesis, effective_asof, view=serve_view(effective_asof))
    scored_by_sid = {m.security_id: m for m in scored.members}

    enriched = _enrich_candidates(
        conn, thesis, cand_rows, asof=effective_asof, scored_by_sid=scored_by_sid
    )

    # Counts
    inbox_cands = [c for c in enriched if c.state == "inbox"]
    counts = CandidateCountsOut(
        inbox=len(inbox_cands),
        inbox_unseen=sum(1 for c in inbox_cands if not c.seen_by_user),
        tier1=sum(1 for c in inbox_cands if c.triage_tier == 1),
        tier2=sum(1 for c in inbox_cands if c.triage_tier == 2),
        tier3=sum(1 for c in inbox_cands if c.triage_tier == 3),
        voting=sum(1 for c in enriched if c.state == "voting"),
        silent=sum(1 for c in enriched if c.state == "silent"),
        excluded=sum(1 for c in enriched if c.state == "excluded"),
        retired=sum(1 for c in enriched if c.state == "retired"),
        unresolved=sum(1 for c in enriched if c.state == "unresolved"),
        lifecycle_alerts=sum(1 for c in enriched if c.lifecycle_alert is not None),
    )

    # Readiness strip (over active voting + silent basket members)
    voting_cands = [c for c in enriched if c.state == "voting"]
    silent_cands = [c for c in enriched if c.state == "silent"]
    active_sids = [
        c.security_id for c in (*voting_cands, *silent_cands) if c.security_id is not None
    ]
    etf_count = sum(
        1
        for c in silent_cands
        if ETFS_LABEL in c.segments or c.instrument_kind is InstrumentKind.ETF
    )
    readiness = CardReadinessOut(
        voting_count=len(voting_cands),
        silent_count=len(silent_cands),
        etf_count=etf_count,
        priced_count=sum(1 for c in voting_cands if c.latest_price is not None),
        values_count=sum(
            1 for c in voting_cands if c.shares_outstanding is not None or c.cash_usd is not None
        ),
        purity_confirmed_count=sum(1 for c in voting_cands if c.confirmed_purity_pct is not None),
        purity_estimated_count=sum(
            1
            for c in voting_cands
            if c.confirmed_purity_pct is None and c.est_purity_pct is not None
        ),
        catalysts_count=len(detail.catalysts),
        kill_criteria_count=len(detail.kill_criteria),
        onboarding_pending_count=_pending_onboarding_count(conn, active_sids),
    )

    pbs = playbook_repo.playbooks_for_thesis(conn, thesis.id, workspace)
    pb_summaries: list[PlaybookSummaryOut] = []
    for pb in pbs:
        card_entry = next((pc for pc in pb.cards if pc.thesis_id == thesis.id), None)
        pb_summaries.append(
            PlaybookSummaryOut(
                id=pb.id,
                name=pb.name,
                narrative=pb.narrative,
                card_count=len(pb.cards),
                position=card_entry.position if card_entry is not None else None,
                role_note=card_entry.role_note if card_entry is not None else None,
                archived=pb.archived_at is not None,
            )
        )

    active = draft_job_repo.active_job_for_thesis(
        conn,
        thesis.id,
        workspace=workspace,
        running_ttl_s=get_settings().draft_job_running_ttl_s,
    )
    latest = draft_job_repo.latest_completed_job_for_thesis(
        conn,
        thesis.id,
        workspace=workspace,
        job_kind="discovery",
    )
    return BuildStudioOut(
        asof=effective_asof,
        thesis=detail,
        terms=[ThesisTermOut.from_row(t) for t in term_rows],
        candidates=enriched,
        counts=counts,
        readiness=readiness,
        playbooks=pb_summaries,
        active_job=DraftJobOut.from_record(active, user=user) if active is not None else None,
        latest_job=DraftJobOut.from_record(latest, user=user) if latest is not None else None,
    )


@router.get(
    "/theses/{thesis_id}/terms",
    response_model=list[ThesisTermOut],
    dependencies=[Depends(get_thesis_or_404)],
)
def get_terms(
    conn: psycopg.Connection = Depends(get_conn),
    thesis: Thesis = Depends(get_thesis_or_404),
) -> list[ThesisTermOut]:
    assert thesis.tenant_id is not None
    rows = term_repo.list_terms(conn, thesis.id, thesis.tenant_id)
    return [ThesisTermOut.from_row(r) for r in rows]


@router.put(
    "/theses/{thesis_id}/terms",
    response_model=list[ThesisTermOut],
    dependencies=[Depends(get_thesis_or_404)],
)
def replace_terms(
    req: ReplaceTermsRequest,
    conn: psycopg.Connection = Depends(get_conn),
    thesis: Thesis = Depends(get_thesis_or_404),
) -> list[ThesisTermOut]:
    """Replace card-wide & per-link terms (dual-written to `thesis.term_set`), enforcing workspace caps."""
    assert thesis.tenant_id is not None
    distinct_terms = {t.term.strip().lower() for t in req.terms if t.term.strip()}
    workspace_caps.check(
        conn,
        thesis.tenant_id,
        thesis_id=thesis.id,
        adding=workspace_caps.Adding.TERMS,
        terms_after=len(distinct_terms),
    )
    entries = [
        term_repo.TermInput(
            term=t.term,
            tier=t.tier,
            scope_segment=t.scope_segment,
            authored_by=Authorship.OPERATOR_SET.value,
            source=t.source,
        )
        for t in req.terms
        if t.term.strip()
    ]
    stored = term_repo.replace_terms(conn, thesis.id, thesis.tenant_id, entries)
    conn.commit()
    return [ThesisTermOut.from_row(r) for r in stored]


@router.post(
    "/theses/{thesis_id}/terms/probe",
    response_model=ProbeTermsOut,
    dependencies=[Depends(get_thesis_or_404)],
)
def probe_thesis_terms(
    req: ProbeTermsRequest,
    conn: psycopg.Connection = Depends(get_conn),
    thesis: Thesis = Depends(get_thesis_or_404),
    edgar: EdgarClient = Depends(get_edgar_client),
) -> ProbeTermsOut:
    """Uncounted cache-first page-0 EFTS pre-flight probe (bounded max 30 terms per call)."""
    assert thesis.tenant_id is not None
    target_terms = [t.strip() for t in req.terms if t.strip()]
    if not target_terms:
        stored = term_repo.list_terms(conn, thesis.id, thesis.tenant_id)
        target_terms = list(dict.fromkeys(t.term for t in stored))[:30]

    # Release read transaction before outbound EFTS reads.
    conn.rollback()
    results = probe_terms(conn, edgar, target_terms, tenant_id=DATA_TENANT_ID)

    updated = 0
    if req.persist and results:
        stats = [
            term_repo.TermProbeStat(
                term=r.term,
                match_all_scopes=True,
                hits=r.total_hits,
                op_ratio=r.operating_ratio,
                sample_tickers=list(r.sample_tickers),
            )
            for r in results
            if r.error is None
        ]
        if stats:
            updated = term_repo.update_probe_stats(conn, thesis.id, thesis.tenant_id, stats)
            conn.commit()

    return ProbeTermsOut(
        results=[TermProbeItemOut(term=r.term, probe=TermProbeOut.from_result(r)) for r in results],
        updated_terms=updated,
    )


def _require_discovery_slot(
    conn: psycopg.Connection = Depends(get_conn),
    thesis: Thesis = Depends(get_thesis_or_404),
) -> None:
    """Reject duplicate or at-capacity discovery starts before charging the user's daily allowance."""
    assert thesis.tenant_id is not None
    settings = get_settings()
    running_ttl_s = settings.draft_job_running_ttl_s
    if draft_job_repo.reap_stale_jobs(conn, running_ttl_s=running_ttl_s):
        conn.commit()
    active = draft_job_repo.active_job_for_thesis(
        conn,
        thesis.id,
        workspace=thesis.tenant_id,
        job_kind="discovery",
        running_ttl_s=running_ttl_s,
    )
    if active is not None:
        raise HTTPException(
            status_code=409, detail="a discovery job is already running for this thesis"
        )
    max_running = settings.draft_jobs_max_running
    if (
        max_running > 0
        and _running_discovery_jobs_count(conn, running_ttl_s=running_ttl_s) >= max_running
    ):
        raise HTTPException(status_code=429, detail=DRAFTS_AT_CAPACITY)


@router.post(
    "/theses/{thesis_id}/discover",
    status_code=202,
    response_model=DraftJobOut,
    dependencies=[
        Depends(get_thesis_or_404),
        Depends(_require_discovery_slot),
        Depends(allowance.charge("chain_draft")),
    ],
)
def start_discovery(
    req: DiscoverRequest | None = None,
    conn: psycopg.Connection = Depends(get_conn),
    thesis: Thesis = Depends(get_thesis_or_404),
    user: CurrentUser = Depends(require_user),
    edgar: EdgarClient = Depends(get_edgar_client),
    research_llm: LLMClient = Depends(get_research_client),
    decompose_llm: LLMClient = Depends(get_decompose_client),
) -> DraftJobOut:
    """Start a durable Postgres-backed multi-net discovery job (202) feeding `thesis_candidate` Inbox."""
    assert thesis.tenant_id is not None
    workspace = thesis.tenant_id
    body = req or DiscoverRequest()

    scoped_terms = term_repo.list_terms(conn, thesis.id, workspace)
    active_terms: Sequence[Any] = scoped_terms if scoped_terms else list(thesis.term_set)
    etf_ids = [
        m.security_id
        for m in thesis.basket
        if m.security_id is not None and m.segment == ETFS_LABEL
    ]

    settings = get_settings()
    running_ttl_s = settings.draft_job_running_ttl_s
    max_running = settings.draft_jobs_max_running
    with conn.cursor() as cur:
        cur.execute(
            "SELECT 1 FROM thesis WHERE id = %s AND tenant_id = %s FOR UPDATE",
            (thesis.id, workspace),
        )
    active = draft_job_repo.active_job_for_thesis(
        conn,
        thesis.id,
        workspace=workspace,
        job_kind="discovery",
        running_ttl_s=running_ttl_s,
    )
    if active is not None:
        conn.rollback()
        raise HTTPException(
            status_code=409, detail="a discovery job is already running for this thesis"
        )
    if (
        max_running > 0
        and _running_discovery_jobs_count(conn, running_ttl_s=running_ttl_s) >= max_running
    ):
        conn.rollback()
        raise HTTPException(status_code=429, detail=DRAFTS_AT_CAPACITY)

    job = draft_job_repo.create_job(
        conn,
        thesis_id=thesis.id,
        workspace=workspace,
        job_kind="discovery",
        stage="queued",
        progress_json={
            "scope_segment": body.scope_segment,
            "terms_count": len(active_terms),
        },
    )
    conn.commit()

    steward = user.is_super_admin
    user_id = user.id
    job_id = job.job_id

    def _run() -> None:
        own = connect_job()
        try:

            def _on_progress(stage: str, detail: dict[str, Any]) -> None:
                draft_job_repo.update_progress(
                    own, job_id, stage=stage, progress_json=detail, workspace=workspace
                )
                own.commit()

            res = discovery_v2.run_multinet_discovery(
                own,
                edgar=edgar,
                research_llm=research_llm,
                decompose_llm=decompose_llm,
                thesis=thesis,
                terms=active_terms,
                scope_segment=body.scope_segment,
                etf_ids=etf_ids,
                include_tail_sweep=body.include_tail_sweep,
                steward=steward,
                on_progress=_on_progress,
                force_fresh_sweep=body.force_fresh_sweep,
                data_tenant_id=DATA_TENANT_ID,
                workspace_tenant_id=workspace,
            )
            upserts = [
                CandidateUpsert(
                    security_id=cp.security_id,
                    ticker=cp.ticker,
                    company_name=cp.name,
                    state=cp.state,
                    triage_tier=cp.triage_tier,
                    proposed_segments=list(cp.proposed_segments),
                    discovery_sources=list(cp.discovery_sources),
                    matched_terms=list(cp.matched_terms),
                    filing_hit_count=cp.filing_hit_count,
                    operating_hits=cp.operating_hits,
                    non_operating_hits=cp.non_operating_hits,
                    latest_filing_date=cp.latest_filing_date,
                    latest_form=cp.latest_form,
                    evidence_json=dict(cp.evidence_json),
                    fit_summary=cp.fit_summary or "",
                    off_thesis=cp.off_thesis,
                    off_thesis_reason=cp.off_thesis_reason or "",
                    est_purity_pct=cp.est_purity_pct,
                    est_purity_segment=cp.est_purity_segment,
                    est_purity_source_ref=cp.est_purity_source_ref,
                    est_purity_basis=cp.est_purity_basis,
                    seen_by_user=False,
                )
                for cp in res.candidates
            ]
            if upserts:
                candidate_repo.upsert_candidates(own, thesis.id, workspace, upserts)
            run_file = draft_run_log.write_build_discovery_run_log(
                thesis,
                job_id=job_id,
                terms=active_terms,
                # the stored rows plus each one's CIK, which ``thesis_candidate`` does not hold
                candidates=[
                    {**u.model_dump(mode="json"), "cik": cp.cik}
                    for u, cp in zip(upserts, res.candidates, strict=True)
                ],
                report=res.report,
                scope_segment=body.scope_segment,
                research_llm=research_llm,
                decompose_llm=decompose_llm,
                include_tail_sweep=body.include_tail_sweep,
            )
            res.report.run_not_saved = run_file is None
            draft_job_repo.complete_job(
                own,
                job_id,
                result_json=res.report.model_dump(mode="json"),
                stage="done",
                workspace=workspace,
            )
            own.commit()
            # the run's final state is stored: a run with any gap is one event in the steward's issue log, by the
            # user's id and the gaps' counts; never the card, a term or a name (workbench/discovery_issues.py).
            # The companies with no company-list entry go to Admin's list, without the card or the user.
            saved = discovery_skip_log.write_missing(res.missing_companies)
            discovery_issues.report_degraded(
                discovery_issues.BUILD_STUDIO,
                user_id,
                res.report,
                missing_list_saved=saved,
            )
        except Exception as exc:  # noqa: BLE001 — capture visible job failure
            own.rollback()  # quiet: the job is marked failed, with a reference the user sees
            if isinstance(
                exc, DiscoveryDegraded
            ):  # failed on too many search pages: the counts only
                discovery_issues.report_failed(discovery_issues.BUILD_STUDIO, user_id, exc)
            ref = uuid4().hex[:10]
            _log.exception("build_studio discovery job %s failed (ref %s)", job_id, ref)
            try:
                draft_job_repo.fail_job(
                    own,
                    job_id,
                    error="Discovery could not complete. Try again.",
                    error_ref=ref,
                    error_detail=f"{type(exc).__name__}: {exc}",
                    stage="failed",
                    workspace=workspace,
                )
                own.commit()
            except Exception:  # noqa: BLE001
                own.rollback()  # quiet: the stale-job sweep marks a job left running as failed
        finally:
            own.close()

    try:
        _DISCOVERY_EXECUTOR(_run)
    except Exception as exc:
        ref = uuid4().hex[:10]
        _log.exception("build_studio discovery job %s failed to dispatch (ref %s)", job_id, ref)
        try:
            conn.rollback()
            draft_job_repo.fail_job(
                conn,
                job_id,
                error="Discovery could not start. Try again.",
                error_ref=ref,
                error_detail=f"{type(exc).__name__}: {exc}",
                stage="failed",
                workspace=workspace,
            )
            conn.commit()
        except Exception:  # noqa: BLE001  # quiet: the raise below still fails the request
            conn.rollback()
        raise
    refreshed = draft_job_repo.get_job(conn, job_id, workspace=workspace) or job
    return DraftJobOut.from_record(refreshed, user=user)


@router.get(
    "/theses/{thesis_id}/jobs/active",
    response_model=DraftJobOut | None,
    dependencies=[Depends(get_thesis_or_404)],
)
def get_active_job(
    conn: psycopg.Connection = Depends(get_conn),
    thesis: Thesis = Depends(get_thesis_or_404),
    user: CurrentUser = Depends(require_user),
) -> DraftJobOut | None:
    assert thesis.tenant_id is not None
    job = draft_job_repo.active_job_for_thesis(
        conn,
        thesis.id,
        workspace=thesis.tenant_id,
        running_ttl_s=get_settings().draft_job_running_ttl_s,
    )
    return DraftJobOut.from_record(job, user=user) if job is not None else None


@router.get(
    "/theses/{thesis_id}/jobs/{job_id}",
    response_model=DraftJobOut,
    dependencies=[Depends(get_thesis_or_404)],
)
def get_discovery_job(
    job_id: str,
    conn: psycopg.Connection = Depends(get_conn),
    thesis: Thesis = Depends(get_thesis_or_404),
    user: CurrentUser = Depends(require_user),
) -> DraftJobOut:
    assert thesis.tenant_id is not None
    job = draft_job_repo.get_job(conn, job_id, workspace=thesis.tenant_id)
    if job is None or job.thesis_id != thesis.id:
        raise HTTPException(status_code=404, detail="job not found")
    return DraftJobOut.from_record(job, user=user)


@router.post(
    "/theses/{thesis_id}/candidates/{candidate_id}/transition",
    response_model=CandidateTransitionOut,
    dependencies=[Depends(get_thesis_or_404)],
)
def transition_one_candidate(
    candidate_id: UUID,
    req: CandidateTransitionRequest,
    conn: psycopg.Connection = Depends(get_conn),
    thesis: Thesis = Depends(get_thesis_or_404),
    user: CurrentUser = Depends(require_user),
) -> CandidateTransitionOut:
    """Atomically transition one candidate and sync `basket_member`, `basket_snapshot`, and `thesis_exclusion`."""
    try:
        res = candidate_repo.transition_candidate(
            conn,
            thesis,
            candidate_id,
            target_state=req.target_state,
            segments=req.segments,
            context_role=(
                req.context_role if "context_role" in req.model_fields_set else candidate_repo.UNSET
            ),
            conviction=(
                req.conviction if "conviction" in req.model_fields_set else candidate_repo.UNSET
            ),
            thesis_fit=req.thesis_fit,
            signed_off=req.signed_off,
            reason=req.reason,
            retired_source_ref=req.retired_source_ref,
        )
    except CandidateNotFound as exc:
        conn.rollback()
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (CandidateTransitionError, ValueError) as exc:
        conn.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except HTTPException:
        conn.rollback()
        raise
    conn.commit()

    ingest_ref, onboarding_ref = start_member_load(
        conn, user, thesis.id, set(res.added_security_ids)
    )
    enriched = _enrich_candidates(conn, res.thesis, [res.candidate], asof=market_today())[0]
    return CandidateTransitionOut(
        candidate=enriched,
        ingest=ingest_ref,
        onboarding=onboarding_ref,
    )


@router.post(
    "/theses/{thesis_id}/candidates/bulk-transition",
    response_model=BulkTransitionOut,
    dependencies=[Depends(get_thesis_or_404)],
)
def bulk_transition_candidates(
    req: BulkTransitionRequest,
    conn: psycopg.Connection = Depends(get_conn),
    thesis: Thesis = Depends(get_thesis_or_404),
    user: CurrentUser = Depends(require_user),
) -> BulkTransitionOut:
    """Bulk transition up to 200 candidates atomically (Accept Tier 1, Exclude Tier 3, Route funds to ETFs, Move links)."""
    assert thesis.tenant_id is not None
    if not req.candidate_ids:
        return BulkTransitionOut()

    ids = list(dict.fromkeys(req.candidate_ids))
    # Preload master instrument kinds when routing ETFs automatically.
    etf_sids: set[UUID] = set()
    if req.route_etfs_to_etfs_rail:
        all_cands = {
            c.id: c
            for c in candidate_repo.list_candidates(conn, thesis.id, thesis.tenant_id)
            if c.id in set(ids)
        }
        sids = [c.security_id for c in all_cands.values() if c.security_id is not None]
        if sids:
            secs = master.get_many(conn, sids, tenant_id=DATA_TENANT_ID)
            etf_sids = {
                sid for sid, sec in secs.items() if sec.instrument_kind is InstrumentKind.ETF
            }

    current_thesis = thesis
    updated_rows: list[ThesisCandidate] = []
    skipped: list[UUID] = []
    all_added: set[UUID] = set()

    try:
        for cid in ids:
            cand = candidate_repo.get_candidate(conn, thesis.id, cid, thesis.tenant_id)
            if cand is None or cand.security_id is None:
                skipped.append(cid)
                continue
            t_state = req.target_state
            t_segs = req.segments
            if req.route_etfs_to_etfs_rail and cand.security_id in etf_sids:
                t_state = "silent"
                t_segs = [ETFS_LABEL]
            try:
                res = candidate_repo.transition_candidate(
                    conn,
                    current_thesis,
                    cid,
                    target_state=t_state,
                    segments=t_segs,
                    context_role=(
                        req.context_role
                        if "context_role" in req.model_fields_set
                        else candidate_repo.UNSET
                    ),
                    reason=req.reason,
                )
                current_thesis = res.thesis
                updated_rows.append(res.candidate)
                all_added.update(res.added_security_ids)
            except CandidateTransitionError:
                skipped.append(cid)
    except ValueError as exc:
        conn.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except HTTPException:
        conn.rollback()
        raise

    conn.commit()
    ingest_ref, onboarding_ref = start_member_load(conn, user, thesis.id, all_added)
    enriched = _enrich_candidates(conn, current_thesis, updated_rows, asof=market_today())
    return BulkTransitionOut(
        updated=enriched,
        skipped=skipped,
        ingest=ingest_ref,
        onboarding=onboarding_ref,
    )


@router.post(
    "/theses/{thesis_id}/candidates/mark-seen",
    response_model=MarkSeenOut,
    dependencies=[Depends(get_thesis_or_404)],
)
def mark_candidates_seen(
    req: MarkSeenRequest | None = None,
    conn: psycopg.Connection = Depends(get_conn),
    thesis: Thesis = Depends(get_thesis_or_404),
) -> MarkSeenOut:
    assert thesis.tenant_id is not None
    cids = req.candidate_ids if req is not None else None
    n = candidate_repo.mark_seen(conn, thesis.id, thesis.tenant_id, candidate_ids=cids)
    conn.commit()
    return MarkSeenOut(updated_count=n)


@router.post(
    "/theses/{thesis_id}/candidates/add-manual",
    response_model=CandidateTransitionOut,
    dependencies=[Depends(get_thesis_or_404)],
)
def add_manual_candidate(
    req: AddManualCandidateRequest,
    conn: psycopg.Connection = Depends(get_conn),
    thesis: Thesis = Depends(get_thesis_or_404),
    user: CurrentUser = Depends(require_user),
) -> CandidateTransitionOut:
    """Add a security from master search directly to `voting` or `silent` (auto-routing ETFs to `ETFs`)."""
    assert thesis.tenant_id is not None
    workspace = thesis.tenant_id
    sec = master.get(conn, req.security_id, tenant_id=DATA_TENANT_ID)
    if sec is None:
        raise HTTPException(status_code=404, detail="security not found")

    target_state: CandidateState = req.target_state
    target_segments = list(req.segments) if req.segments is not None else None
    if sec.instrument_kind is InstrumentKind.ETF:
        target_state = "silent"
        target_segments = [ETFS_LABEL]

    try:
        upserted = candidate_repo.upsert_candidates(
            conn,
            thesis.id,
            workspace,
            [
                CandidateUpsert(
                    security_id=sec.id,
                    ticker=sec.ticker,
                    company_name=sec.name or sec.ticker,
                    state="inbox",
                    triage_tier=1,
                    proposed_segments=target_segments or [],
                    discovery_sources=["manual"],
                    fit_summary=req.thesis_fit or "",
                    seen_by_user=True,
                )
            ],
        )[0]

        res = candidate_repo.transition_candidate(
            conn,
            thesis,
            upserted.id,
            target_state=target_state,
            segments=target_segments,
            context_role=req.context_role,
            conviction=req.conviction,
            thesis_fit=req.thesis_fit,
            signed_off=req.signed_off,
        )
    except (CandidateTransitionError, ValueError) as exc:
        conn.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except HTTPException:
        conn.rollback()
        raise
    conn.commit()

    ingest_ref, onboarding_ref = start_member_load(
        conn, user, thesis.id, set(res.added_security_ids)
    )
    enriched = _enrich_candidates(conn, res.thesis, [res.candidate], asof=market_today())[0]
    return CandidateTransitionOut(
        candidate=enriched,
        ingest=ingest_ref,
        onboarding=onboarding_ref,
    )


@router.post(
    "/theses/{thesis_id}/links",
    response_model=ThesisDetail,
    dependencies=[Depends(get_thesis_or_404)],
)
def mutate_links(
    req: LinkMutationRequest,
    conn: psycopg.Connection = Depends(get_conn),
    thesis: Thesis = Depends(get_thesis_or_404),
) -> ThesisDetail:
    """Atomic link operations (`add`, `rename`, `reorder`, `remove`) cascading across `basket_member`,
    `thesis_term.scope_segment`, and `thesis_candidate.proposed_segments`."""
    assert thesis.tenant_id is not None
    workspace = thesis.tenant_id
    non_silent = [s for s in thesis.segments if reserved_label(s.label) is None]
    basket = list(thesis.basket)

    if req.action == "add":
        lbl = (req.label or "").strip()
        if not lbl:
            raise HTTPException(status_code=422, detail="label is required for add")
        if reserved_label(lbl) is not None:
            raise HTTPException(status_code=422, detail=f"{lbl!r} is a reserved silent link")
        if any(s.label == lbl for s in non_silent):
            raise HTTPException(status_code=409, detail=f"link {lbl!r} already exists")
        if len(non_silent) >= SEGMENTS_MAX:
            raise HTTPException(status_code=422, detail="maximum number of links reached")
        non_silent.append(
            Segment(label=lbl, descriptor=(req.descriptor.strip() if req.descriptor else None))
        )
        updated = thesis.model_copy(update={"segments": with_silent_links(non_silent)})
        thesis_repo.upsert(conn, updated)
    elif req.action == "rename":
        old_lbl = (req.label or "").strip()
        new_lbl = (req.new_label or "").strip()
        if not old_lbl or not new_lbl:
            raise HTTPException(
                status_code=422, detail="label and new_label are required for rename"
            )
        if reserved_label(old_lbl) is not None or reserved_label(new_lbl) is not None:
            raise HTTPException(status_code=422, detail="silent links cannot be renamed")
        if not any(s.label == old_lbl for s in non_silent):
            raise HTTPException(status_code=404, detail=f"link {old_lbl!r} not found")
        if new_lbl != old_lbl and any(s.label == new_lbl for s in non_silent):
            raise HTTPException(status_code=409, detail=f"link {new_lbl!r} already exists")

        new_non_silent = [
            Segment(
                label=new_lbl if s.label == old_lbl else s.label,
                descriptor=(
                    (req.descriptor.strip() or None)
                    if (s.label == old_lbl and req.descriptor is not None)
                    else s.descriptor
                ),
            )
            for s in non_silent
        ]
        new_basket = [
            m.model_copy(update={"segment": new_lbl}) if m.segment == old_lbl else m for m in basket
        ]
        updated = thesis.model_copy(
            update={"segments": with_silent_links(new_non_silent), "basket": new_basket}
        )
        thesis_repo.upsert(conn, updated)
        if new_lbl != old_lbl:
            with conn.cursor() as cur:
                # Merge-safe rename on thesis_term: drop duplicates where target already carries same term.
                cur.execute(
                    """
                    DELETE FROM thesis_term t_old
                    WHERE t_old.thesis_id = %s
                      AND t_old.tenant_id = %s
                      AND t_old.scope_segment = %s
                      AND EXISTS (
                          SELECT 1 FROM thesis_term t_new
                          WHERE t_new.thesis_id = t_old.thesis_id
                            AND t_new.tenant_id = t_old.tenant_id
                            AND lower(t_new.term) = lower(t_old.term)
                            AND t_new.scope_segment = %s
                      )
                    """,
                    (thesis.id, workspace, old_lbl, new_lbl),
                )
                cur.execute(
                    """
                    UPDATE thesis_term
                    SET scope_segment = %s, updated_at = now()
                    WHERE thesis_id = %s AND tenant_id = %s AND scope_segment = %s
                    """,
                    (new_lbl, thesis.id, workspace, old_lbl),
                )
                cur.execute(
                    """
                    UPDATE thesis_candidate
                    SET proposed_segments = array_replace(proposed_segments, %s, %s),
                        updated_at = now()
                    WHERE thesis_id = %s AND tenant_id = %s AND %s = ANY(proposed_segments)
                    """,
                    (old_lbl, new_lbl, thesis.id, workspace, old_lbl),
                )
    elif req.action == "reorder":
        if not req.order:
            raise HTTPException(status_code=422, detail="order is required for reorder")
        by_label = {s.label: s for s in non_silent}
        reordered: list[Segment] = []
        seen: set[str] = set()
        for raw_lbl in req.order:
            lbl = raw_lbl.strip()
            if lbl in by_label and lbl not in seen:
                seen.add(lbl)
                reordered.append(by_label[lbl])
        for s in non_silent:
            if s.label not in seen:
                reordered.append(s)
        updated = thesis.model_copy(update={"segments": with_silent_links(reordered)})
        thesis_repo.upsert(conn, updated)
    elif req.action == "remove":
        lbl = (req.label or "").strip()
        if not lbl:
            raise HTTPException(status_code=422, detail="label is required for remove")
        if reserved_label(lbl) is not None or lbl in SILENT_LABELS:
            raise HTTPException(status_code=422, detail="silent links cannot be removed")
        if not any(s.label == lbl for s in non_silent):
            raise HTTPException(status_code=404, detail=f"link {lbl!r} not found")

        kept_segs = [s for s in non_silent if s.label != lbl]
        # Recall is sacred: keep members that were ONLY in this link as unsegmented (segment=None);
        # drop redundant duplicate rows for members already placed in another link.
        other_link_sids = {
            m.security_id for m in basket if m.security_id is not None and m.segment != lbl
        }
        new_basket: list[BasketMember] = []
        for m in basket:
            if m.segment != lbl:
                new_basket.append(m)
            elif m.security_id is None or m.security_id not in other_link_sids:
                new_basket.append(m.model_copy(update={"segment": None}))
        updated = thesis.model_copy(
            update={"segments": with_silent_links(kept_segs), "basket": new_basket}
        )
        thesis_repo.upsert(conn, updated)
        # Re-home link-scoped terms to card-wide (NULL) without losing any term, then sync term_set.
        current_terms = term_repo.list_terms(conn, thesis.id, workspace)
        term_repo.replace_terms(
            conn,
            thesis.id,
            workspace,
            [
                term_repo.TermInput(
                    term=t.term,
                    tier=t.tier,
                    scope_segment=None if t.scope_segment == lbl else t.scope_segment,
                    authored_by=t.authored_by,
                    source=t.source,
                )
                for t in current_terms
            ],
        )
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE thesis_candidate
                SET proposed_segments = array_remove(proposed_segments, %s),
                    updated_at = now()
                WHERE thesis_id = %s AND tenant_id = %s AND %s = ANY(proposed_segments)
                """,
                (lbl, thesis.id, workspace, lbl),
            )

    conn.commit()
    reloaded = thesis_repo.get(conn, thesis.id, workspace=workspace) or thesis
    return read_thesis_detail(conn, reloaded, today=market_today())


@router.post(
    "/theses/{thesis_id}/spin-out",
    response_model=SpinOutResponseOut,
    dependencies=[Depends(get_thesis_or_404)],
)
def spin_out_link(
    req: SpinOutRequest,
    conn: psycopg.Connection = Depends(get_conn),
    thesis: Thesis = Depends(get_thesis_or_404),
) -> SpinOutResponseOut:
    """Spin a growing value-chain link into a focused sibling card attached to a Playbook."""
    assert thesis.tenant_id is not None
    try:
        res = playbook_repo.spin_out_link_to_card(
            conn,
            thesis.id,
            thesis.tenant_id,
            segment_label=req.segment_label,
            new_card_name=req.new_card_name,
            new_card_narrative=req.new_card_narrative,
            playbook_id=req.playbook_id,
            playbook_name=req.playbook_name,
            remove_from_source=req.remove_from_source,
        )
    except LookupError as exc:
        conn.rollback()
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        conn.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except HTTPException:
        conn.rollback()
        raise
    conn.commit()
    today = market_today()
    return SpinOutResponseOut(
        source_thesis=read_thesis_detail(conn, res.source_thesis, today=today),
        new_thesis=read_thesis_detail(conn, res.new_thesis, today=today),
        playbook_id=res.playbook.id,
        playbook_name=res.playbook.name,
        moved_security_ids=res.moved_security_ids,
        moved_terms=res.moved_terms,
    )


@router.post(
    "/theses/{thesis_id}/candidates/{candidate_id}/extract-purity",
    response_model=CandidatePurityExtractOut,
    dependencies=[Depends(get_thesis_or_404), Depends(allowance.charge("extract"))],
)
def extract_candidate_purity(
    candidate_id: UUID,
    conn: psycopg.Connection = Depends(get_conn),
    thesis: Thesis = Depends(get_thesis_or_404),
    user: CurrentUser = Depends(require_user),
    edgar: EdgarClient = Depends(get_edgar_client),
    purity_llm: LLMClient = Depends(get_purity_client),
) -> CandidatePurityExtractOut:
    """Run filing-grounded purity locator (including 20-F/40-F annual filers) + grounded LLM proposal,
    saving ephemeral `~est` purity ONLY onto `thesis_candidate` (NEVER writes `fact_revenue_mix`).
    """
    assert thesis.tenant_id is not None
    workspace = thesis.tenant_id
    cand = candidate_repo.get_candidate(conn, thesis.id, candidate_id, workspace)
    if cand is None:
        raise HTTPException(status_code=404, detail="candidate not found")
    if cand.security_id is None:
        raise HTTPException(
            status_code=422, detail="unresolved candidate has no linked security to extract"
        )
    cik = master.ciks_for(conn, {cand.security_id}, tenant_id=DATA_TENANT_ID).get(cand.security_id)
    if not cik:
        raise HTTPException(status_code=404, detail="no CIK for this security")
    # a successor issuer's lineage; its predecessor's annual or periodic text is read only while it
    # has no periodic filing of its own (``ingest.edgar.extract.lineage_filer``)
    lineage = cik_lineage.lineage(
        cik, cik_lineage.predecessor_ciks(conn, [cand.security_id]).get(cand.security_id, ())
    )

    # End the read transaction before outbound SEC / LLM network requests.
    conn.rollback()
    dropped: list[str] = []
    try:
        filer = lineage_filer(edgar, lineage)
        extraction = from_predecessor(
            extract_purity_for_security(edgar, filer, include_annual=True, dropped=dropped),
            filer,
            int(cik),
        )
    except Exception as exc:  # noqa: BLE001 — fail loudly with error contract
        raise errors.fail(502, SEC_FILINGS_UNREADABLE, exc, user=user) from exc
    if dropped:  # a user's request: never says whose, or which company
        ops_issue.report(PURITY_EXHIBIT_UNREAD, message=dropped[0])

    est_pct: float | None = None
    est_seg: str | None = None
    est_ref: str | None = None
    est_basis: str | None = None

    for fact in extraction.facts:
        if fact.fact_type != "revenue_mix":
            continue  # quiet: the model estimates purity only
        prop = propose_purity(purity_llm, thesis.narrative, fact)
        if prop is not None:
            fact.value = prop.pct
            fact.estimate_source = "llm_proposed"
            fact.note = (
                f"LLM-PROPOSED purity (UNVERIFIED — confirm or override): {prop.reason} "
                f"[on-thesis segment: {prop.segment}]. Model estimate from the located segment passage; not checked against the figures."
            )
            est_pct = round(float(prop.pct), 2)
            est_seg = prop.segment
            est_ref = fact.source_ref
            est_basis = prop.reason
            break

    if est_pct is not None:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE thesis_candidate
                SET est_purity_pct = %s,
                    est_purity_segment = %s,
                    est_purity_source_ref = %s,
                    est_purity_basis = %s,
                    updated_at = now()
                WHERE id = %s AND thesis_id = %s AND tenant_id = %s
                """,
                (est_pct, est_seg, est_ref, est_basis, cand.id, thesis.id, workspace),
            )
        conn.commit()

    refreshed = candidate_repo.get_candidate(conn, thesis.id, candidate_id, workspace) or cand
    enriched = _enrich_candidates(conn, thesis, [refreshed], asof=market_today())[0]
    return CandidatePurityExtractOut(candidate=enriched, extraction=extraction)


@router.post(
    "/theses/{thesis_id}/gardener-check",
    response_model=GardenerCheckOut,
    dependencies=[Depends(get_thesis_or_404)],
)
def run_gardener_check(
    conn: psycopg.Connection = Depends(get_conn),
    thesis: Thesis = Depends(get_thesis_or_404),
) -> GardenerCheckOut:
    """Run deterministic, cache-first Thesis Gardener checks for this card (zero LLM, zero Slack push)."""
    res = gardener_pipeline.run_gardener(
        conn,
        apply=True,
        allow_live=False,
        thesis_id=thesis.id,
    )
    if res.skips.failed_parts:
        ops_issue.report(
            GARDENER_UNFINISHED, message=f"failed in: {', '.join(res.skips.failed_parts)}"
        )
    return GardenerCheckOut(
        theses_scanned=res.theses_scanned,
        lifecycle_events_detected=res.lifecycle_events_detected,
        lifecycle_alerts_written=res.lifecycle_alerts_written,
        mention_drops_detected=res.mention_drops_detected,
        mention_drops_written=res.mention_drops_written,
        entrants_detected=res.entrants_detected,
        entrants_written=res.entrants_written,
        radar_matches_detected=res.radar_matches_detected,
        radar_matches_written=res.radar_matches_written,
        skipped_cache_miss=res.skipped_cache_miss,
        finished=res.skips.finished,
        not_checked=res.skips.sentences(),
        summary=res.summary,
    )


_V1_SOURCE_MAP: dict[str, list[str]] = {
    "edgar": ["efts"],
    "web": ["tail_sweep"],
    "both": ["efts", "tail_sweep"],
    "etf": ["etf_holdings"],
}


def _parse_uuid(val: Any) -> UUID | None:
    if isinstance(val, UUID):
        return val
    if isinstance(val, str) and val.strip():
        try:
            return UUID(val.strip())
        except ValueError:
            return None  # quiet: _saved_rows_to_load counts the row as damaged
    return None


@router.get(
    "/theses/{thesis_id}/runs",
    response_model=list[BuildSavedRunOut],
    dependencies=[Depends(get_thesis_or_404)],
)
def list_saved_runs(
    include_unreadable: bool = Query(
        False, description="also list the saved files that could not be read, as `unreadable`"
    ),
    thesis: Thesis = Depends(get_thesis_or_404),
) -> list[BuildSavedRunOut]:
    """List saved Build Studio (`v2`) and legacy Workbench (`v1`) discovery runs for this thesis."""
    runs = run_loader.list_build_runs(thesis.id, include_unreadable=include_unreadable)
    return [BuildSavedRunOut(**item) for item in runs]


SAVED_RUN_UNREADABLE = "This saved run could not be read in the current format."


def _text_or_none(value: Any) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


def _run_candidate(raw: dict[str, Any]) -> BuildRunCandidateOut:
    """A stored run row (a ``CandidateUpsert`` dump plus ``cik``) as the wire row: the evidence keys a reviewer
    reads are lifted to fields, and an empty stored text is ``None``."""
    ev = raw.get("evidence_json") if isinstance(raw.get("evidence_json"), dict) else {}
    cik = raw.get("cik") if isinstance(raw.get("cik"), str) else None
    filings = [
        SampleFilingOut(
            form=sf.get("form"),
            filed=sf.get("filed"),
            accession=sf.get("accession"),
            url=sf.get("url") or source_url(sf.get("accession"), cik),
        )
        for sf in ev.get("sample_filings") or []
        if isinstance(sf, dict)
    ]
    sub_tier = ev.get("sub_tier")
    return BuildRunCandidateOut(
        security_id=raw.get("security_id"),
        cik=cik,
        ticker=raw.get("ticker"),
        company_name=str(raw.get("company_name") or ""),
        state=str(raw.get("state") or "inbox"),
        triage_tier=raw.get("triage_tier") if isinstance(raw.get("triage_tier"), int) else 2,
        sub_tier=sub_tier if isinstance(sub_tier, str) else None,
        proposed_segments=list(raw.get("proposed_segments") or []),
        discovery_sources=list(raw.get("discovery_sources") or []),
        matched_terms=list(raw.get("matched_terms") or []),
        matched_signal_terms=list(ev.get("matched_signal_terms") or []),
        matched_broad_terms=list(ev.get("matched_broad_terms") or []),
        grounded=bool(ev.get("grounded")),
        badges=list(ev.get("badges") or []),
        filing_hit_count=raw.get("filing_hit_count") or 0,
        operating_hits=raw.get("operating_hits") or 0,
        non_operating_hits=raw.get("non_operating_hits") or 0,
        latest_filing_date=raw.get("latest_filing_date"),
        latest_form=raw.get("latest_form"),
        sample_filings=filings,
        quote=_text_or_none(ev.get("quote")),
        fit_summary=_text_or_none(raw.get("fit_summary")),
        off_thesis=bool(raw.get("off_thesis")),
        off_thesis_reason=_text_or_none(raw.get("off_thesis_reason")),
        est_purity_pct=raw.get("est_purity_pct"),
        est_purity_segment=raw.get("est_purity_segment"),
        est_purity_source_url=source_url(raw.get("est_purity_source_ref"), cik),
        est_purity_basis=raw.get("est_purity_basis"),
        tail_sweep_role=_text_or_none(ev.get("tail_sweep_role")),
        tail_sweep_listing=_text_or_none(ev.get("tail_sweep_listing")),
        tail_sweep_line=_text_or_none(ev.get("tail_sweep_line")),
    )


@router.get(
    "/theses/{thesis_id}/runs/{run_id}",
    response_model=BuildSavedRunDetailOut,
    dependencies=[Depends(get_thesis_or_404)],
)
def get_saved_run(
    run_id: str,
    request: Request,
    thesis: Thesis = Depends(get_thesis_or_404),
) -> BuildSavedRunDetailOut:
    """Read one saved Build Studio (`v2`) discovery run: every row it found, its report and its terms.

    **404** for an unknown run id or a legacy Workbench (`v1`) run; **422** when the stored run no longer reads
    in the current format.
    """
    payload = run_loader.read_build_run(thesis.id, run_id)
    if payload is None or payload.get("format") != "v2":
        raise HTTPException(status_code=404, detail="saved Build Studio run not found")
    try:
        report_raw = payload.get("report") if isinstance(payload.get("report"), dict) else {}
        known = discovery_v2.MultiNetRunReport.model_fields
        dials = payload.get("dials") if isinstance(payload.get("dials"), dict) else {}
        return BuildSavedRunDetailOut(
            run_id=run_id,
            written_at=payload.get("written_at"),
            job_id=payload.get("job_id"),
            scope_segment=payload.get("scope_segment"),
            signal_hit_cap=dials.get("discovery_hit_cap"),
            broad_hit_cap=dials.get("discovery_broad_hit_cap"),
            term_set=[
                BuildRunTermOut.model_validate(t)
                for t in payload.get("term_set") or []
                if isinstance(t, dict)
            ],
            report=discovery_v2.MultiNetRunReport.model_validate(
                {k: v for k, v in report_raw.items() if k in known}
            ),
            candidates=[
                _run_candidate(c) for c in payload.get("candidates") or [] if isinstance(c, dict)
            ],
        )
    except ValidationError as exc:
        raise errors.fail(422, SAVED_RUN_UNREADABLE, exc, request=request) from exc


def _saved_rows_to_load(
    conn: psycopg.Connection, rows: Sequence[Any], fmt: BuildRunFormat, decided: set[UUID]
) -> tuple[list[tuple[dict[str, Any], Security]], int, SavedRunLeftOutOut]:
    """The rows of a saved run that load, each with its company, in file order; how many were kept back
    because the user already decided the name; and the rest, counted by reason. No row leaves uncounted.
    """
    left_out = SavedRunLeftOutOut()
    with_id: list[tuple[dict[str, Any], UUID]] = []
    for row in rows:
        if not isinstance(row, dict):
            left_out.damaged += 1
            continue
        raw_id = row.get("security_id")
        no_id = raw_id is None or (isinstance(raw_id, str) and not raw_id.strip())
        if no_id or (fmt == "v2" and row.get("state") == "unresolved"):
            left_out.unresolved += 1
            continue
        sid = _parse_uuid(raw_id)
        if sid is None:
            left_out.damaged += 1
            continue
        with_id.append((row, sid))

    listed = master.get_many(conn, [sid for _, sid in with_id], tenant_id=DATA_TENANT_ID)
    to_load: list[tuple[dict[str, Any], Security]] = []
    decided_count = 0
    seen: set[UUID] = set()
    for row, sid in with_id:
        if sid not in listed:
            left_out.not_listed += 1
            continue
        if sid in seen:
            left_out.repeated += 1
            continue
        seen.add(sid)
        if sid in decided:
            decided_count += 1
            continue
        to_load.append((row, listed[sid]))
    return to_load, decided_count, left_out


@router.post(
    "/theses/{thesis_id}/runs/{run_id}/load",
    response_model=LoadSavedRunOut,
    dependencies=[Depends(get_thesis_or_404)],
)
def load_saved_run(
    run_id: str,
    req: LoadSavedRunRequest | None = None,
    conn: psycopg.Connection = Depends(get_conn),
    thesis: Thesis = Depends(get_thesis_or_404),
) -> LoadSavedRunOut:
    """Load a saved Build Studio (`v2`) or legacy Workbench (`v1`) discovery run into Inbox.

    Human-decided states (`voting`, `silent`, `excluded`, `retired`) are NEVER overwritten or cleared.
    Every row of the file is counted in the reply: loaded, kept as decided, or left out by reason.
    """
    assert thesis.tenant_id is not None
    workspace = thesis.tenant_id
    mode: LoadRunMode = req.mode if req is not None else "replace_inbox"

    payload = run_loader.read_build_run(thesis.id, run_id)
    if payload is None:
        raise HTTPException(status_code=404, detail="saved run not found")

    fmt: BuildRunFormat = "v2" if payload.get("format") == "v2" else "v1"
    existing_cands = candidate_repo.list_candidates(conn, thesis.id, workspace)
    decided_sids: set[UUID] = {
        c.security_id
        for c in existing_cands
        if c.security_id is not None and c.state in candidate_repo.HUMAN_STATES
    }

    file_rows = payload.get("candidates") if fmt == "v2" else payload["draft"]["placements"]
    raw_rows: list[Any] = file_rows if isinstance(file_rows, list) else []
    to_load, decided_count, left_out = _saved_rows_to_load(conn, raw_rows, fmt, decided_sids)

    upserts: list[CandidateUpsert] = []
    today = market_today()

    if fmt == "v2":
        for rc, sec in to_load:
            raw_tier = rc.get("triage_tier")
            tier = int(raw_tier) if isinstance(raw_tier, int) and raw_tier in (1, 2, 3) else 2
            ev = dict(rc.get("evidence_json") or {})
            ev["loaded_from_run"] = run_id
            upserts.append(
                CandidateUpsert(
                    security_id=sec.id,
                    ticker=str(rc.get("ticker") or sec.ticker or "").strip() or None,
                    company_name=str(rc.get("company_name") or rc.get("name") or sec.name or ""),
                    state="inbox",
                    triage_tier=tier,
                    proposed_segments=[
                        str(s) for s in (rc.get("proposed_segments") or []) if str(s).strip()
                    ],
                    discovery_sources=[
                        str(s) for s in (rc.get("discovery_sources") or []) if str(s).strip()
                    ],
                    matched_terms=[
                        str(t) for t in (rc.get("matched_terms") or []) if str(t).strip()
                    ],
                    filing_hit_count=int(rc.get("filing_hit_count") or 0),
                    operating_hits=int(rc.get("operating_hits") or 0),
                    non_operating_hits=int(rc.get("non_operating_hits") or 0),
                    latest_filing_date=discovery_v2._parse_iso_date(rc.get("latest_filing_date")),
                    latest_form=str(rc["latest_form"]) if rc.get("latest_form") else None,
                    evidence_json=ev,
                    fit_summary=str(rc.get("fit_summary") or ""),
                    off_thesis=bool(rc.get("off_thesis")),
                    off_thesis_reason=str(rc.get("off_thesis_reason") or ""),
                    est_purity_pct=(
                        float(rc["est_purity_pct"])
                        if rc.get("est_purity_pct") is not None
                        else None
                    ),
                    est_purity_segment=(
                        str(rc["est_purity_segment"]) if rc.get("est_purity_segment") else None
                    ),
                    est_purity_source_ref=(
                        str(rc["est_purity_source_ref"])
                        if rc.get("est_purity_source_ref")
                        else None
                    ),
                    est_purity_basis=(
                        str(rc["est_purity_basis"]) if rc.get("est_purity_basis") else None
                    ),
                    seen_by_user=False,
                )
            )
    else:
        # Build term -> tier lookup from run artifact's term_set, falling back to current thesis.term_set.
        term_tier_map: dict[str, TermTier] = {
            e.term.strip().lower(): e.tier for e in thesis.term_set if e.term.strip()
        }
        for entry in payload.get("term_set") or []:
            if isinstance(entry, dict):
                t_str = str(entry.get("term") or "").strip().lower()
                t_tier = str(entry.get("tier") or "").strip().lower()
                if t_str:
                    term_tier_map[t_str] = TermTier.SIGNAL if t_tier == "signal" else TermTier.BROAD

        for p, sec in to_load:
            matched_terms = [
                str(t).strip() for t in (p.get("matched_terms") or []) if str(t).strip()
            ]
            matched_signal_terms = [
                t for t in matched_terms if term_tier_map.get(t.lower()) is TermTier.SIGNAL
            ]
            matched_broad_terms = [
                t for t in matched_terms if term_tier_map.get(t.lower()) is not TermTier.SIGNAL
            ]
            raw_src = str(p.get("discovery_source") or "").strip().lower()
            sources = list(_V1_SOURCE_MAP.get(raw_src, ["efts"]))

            if "efts" in sources and matched_terms:
                operating_hits = (
                    max(2, len(matched_terms))
                    if matched_signal_terms
                    else max(1, len(matched_terms))
                )
            else:
                operating_hits = 0

            raw_seg = str(p.get("segment") or "").strip()
            proposed_segs = (
                [raw_seg]
                if raw_seg
                and reserved_label(raw_seg) is None
                and raw_seg.casefold() != "discovered"
                else []
            )
            fit_summary = str(p.get("prose") or "").strip()
            off_thesis = bool(p.get("off_thesis"))
            ticker_val = (sec.ticker or str(p.get("ticker") or "")).strip() or None
            company_name_val = sec.name or str(p.get("name") or "") or (ticker_val or "")
            listing_status = (
                (sec.status.value if hasattr(sec.status, "value") else str(sec.status))
                if sec.status is not None
                else None
            )

            sub_tier = discovery_v2.classify_inbox_sub_tier(
                discovery_v2.CandidateSignals(
                    discovery_sources=sources,
                    matched_signal_terms=matched_signal_terms,
                    matched_broad_terms=matched_broad_terms,
                    operating_hits=operating_hits,
                    non_operating_hits=0,
                    instrument_kind=sec.instrument_kind,
                    sector=sec.sector,
                    asof=today,
                    listing_status=listing_status,
                    ticker=(ticker_val or ""),
                    off_thesis=off_thesis,
                    company_name=company_name_val,
                )
            )
            triage_tier = discovery_v2.sub_tier_to_coarse(sub_tier)
            evidence_json: dict[str, Any] = {
                "matched_signal_terms": matched_signal_terms,
                "matched_broad_terms": matched_broad_terms,
                # a v1 row's prose and off-thesis verdict were written by the model alone
                "grounded": bool(fit_summary) or off_thesis,
                "loaded_from_run": run_id,
                "sub_tier": sub_tier,
            }
            upserts.append(
                CandidateUpsert(
                    security_id=sec.id,
                    ticker=ticker_val,
                    company_name=company_name_val,
                    state="inbox",
                    triage_tier=triage_tier,
                    proposed_segments=proposed_segs,
                    discovery_sources=sources,
                    matched_terms=matched_terms,
                    filing_hit_count=operating_hits,
                    operating_hits=operating_hits,
                    non_operating_hits=0,
                    evidence_json=evidence_json,
                    fit_summary=fit_summary,
                    off_thesis=off_thesis,
                    seen_by_user=False,
                )
            )

    cleared = (
        candidate_repo.delete_inbox_candidates(conn, thesis.id, workspace)
        if mode == "replace_inbox"
        else 0
    )
    if upserts:
        candidate_repo.upsert_candidates(conn, thesis.id, workspace, upserts)
    conn.commit()

    return LoadSavedRunOut(
        run_id=run_id,
        format=fmt,
        mode=mode,
        row_count=len(raw_rows),
        loaded_count=len(upserts),
        cleared_inbox_count=cleared,
        skipped_decided_count=decided_count,
        left_out=left_out,
    )
