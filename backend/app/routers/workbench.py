from __future__ import annotations

import logging
import math
from datetime import date, datetime
from typing import Annotated, Literal
from uuid import UUID, uuid4

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import ValidationError

from app import allowance, errors, workspace_caps
from app.auth import CurrentUser, require_super_admin, require_user
from app.deps import (
    body_at_most,
    get_conn,
    get_decompose_client,
    get_edgar_client,
    get_keyword_client,
    get_llm_client,
    get_purity_client,
    get_research_client,
    get_thesis_or_404,
    get_tier_rec_client,
    get_workspace,
)
from app.errors import (
    CATALYST_FORM_RETIRED,
    PLATFORM_VALUE_NOT_FOUND,
    PLATFORM_VALUE_SENTENCES,
    STEWARD_SETS_PLATFORM_VALUE,
    fail,
)
from app.routers.admin_onboarding import readout_out
from app.schemas_api import (
    BusinessTypeOut,
    ChainDraftOut,
    DraftChainIn,
    DraftCoverageOut,
    DraftJobRef,
    DraftJobStatus,
    DraftReportOut,
    EditTermsRequest,
    EtfHoldingOut,
    EtfHoldingsOut,
    ExtractedFactIn,
    FlagExplanationOut,
    IngestJobStatusOut,
    OnboardingReadoutOut,
    PriceIngestOut,
    ProduceTermsRequest,
    PromoteIngestRef,
    PromoteOnboardingRef,
    PromoteOut,
    PromoteThesisRequest,
    RatifiedFactOut,
    RatifyFactRequest,
    ResolveEtfRequest,
    SavedRunSummary,
    ScoredMemberOut,
    SecurityMatchOut,
    SetBusinessTypeRequest,
    TermRunOut,
    ThesisDetail,
    TierRecommendation,
    TriageSessionEnvelope,
    TriageSessionGet,
    TriageSessionPut,
    WorkbenchScored,
)
from db.session import connect_job, name_session
from db.write_lock import CompanyLockBusy, acquire_company_lock
from domain.enums import Authorship, InstrumentKind, TermTier
from domain.extraction import ExtractionResult
from domain.market_time import serve_view
from domain.scopes import DATA_TENANT_ID
from domain.settings import get_settings
from domain.text_types import STATE_MAX_BYTES, AsofDate, SearchQuery
from domain.thesis import (
    ETFS_LABEL,
    BasketMember,
    Thesis,
    context_role_conflicts,
    fund_conflicts,
    reserved_label,
    silent_conflicts,
    with_inherited_context_roles,
    with_silent_links,
)
from ingest.edgar import nport
from ingest.edgar.client import EdgarClient
from ingest.edgar.extract import (
    extract_purity_for_security,
    extract_with_annual_fallback,
    from_predecessor,
    lineage_filer,
)
from ingest.edgar.fulltext import DiscoveryDegraded, DiscoveryUnavailable
from ingest.prices import ingest_security as price_leg
from ingest.prices.eod_loader import latest_bar_date, recent_distinct_bar_counts
from ingest.prices.ingest_security import ingest_bars_for_security
from ingest.prices.resolve_symbol import resolve_price_symbol
from ingest.revenue_mix import ingest_revenue_mix
from llm.chain_decomposition import (
    DECOMPOSE_TRUNCATED,
    TailSweepStatus,
    decompose_narrative,
    narrate_placements,
    research_tail_sweep,
)
from llm.client import LLMClient
from llm.flag_explanation import explain_flag
from llm.purity_estimate import propose_purity
from llm.tier_recommendation import recommend_tiers
from pipeline import ingest_thesis as ingest_thesis_mod
from pipeline import onboarding
from platform_values import steward
from platform_values.stale import withhold_rows
from platform_values.steward import PlatformValueConflict, PlatformValueInvalid
from repositories import price_feed_repo, thesis_catalyst_repo, thesis_repo
from securities import cik_lineage, coherence, figi, fund_tickers, master
from securities.business_type import resolve_business_type
from securities.price_history_health import is_thin_history
from signals.base import PointInTimeData
from workbench import (
    discovery_issues,
    draft_jobs,
    etf_overlap,
    ingest_jobs,
    run_loader,
    triage_store,
)
from workbench.chain_draft import (
    PlacementStatus,
    proposed_from_decomposition,
    resolve_discovered_chain,
)
from workbench.discovery import (
    DiscoveryEmpty,
    DiscoveryNoSeeds,
    DiscoveryNoTerms,
    discovered_names,
    discovery_context,
    run_discovery,
)
from workbench.draft_jobs import (
    DraftCapReached,
    DraftError,
    DraftInFlight,
    DraftJob,
    get_job,
    start_draft_job,
)
from workbench.draft_run_log import write_draft_run_log
from workbench.enrichment import enrich_for_ciks, identities_for_ciks
from workbench.research_runner import run_research
from workbench.scoring import score_member, score_thesis, scored_bounds
from workbench.term_set import produce_term_set, stamp_edited_term_set

_log = logging.getLogger("alphadeck.workbench")

router = APIRouter(prefix="/workbench", tags=["workbench"])

# The fixed sentences a caught failure answers (security hardening PR 2, docs/SECURITY.md §Errors). ``app.errors.fail``
# adds a reference id and logs the exception under it; a steward also sees the underlying error.
ETF_RESOLVE_FAILED = "The fund could not be looked up. Try again."
FUND_FILE_UNREADABLE = "The SEC fund list could not be read. Try again."
NPORT_UNREADABLE = "The fund's holdings filing could not be read from SEC. Try again."
CUSIP_UNRESOLVED = "The fund's holdings could not be matched to tickers because OpenFIGI could not be reached. Try again."
SEC_FILINGS_UNREADABLE = "The company's filings could not be read from SEC. Try again."
PRICE_SOURCE_UNREACHABLE = "The price source could not be reached. Try again."
PRICES_NOT_SAVED = "The prices could not be saved. Try again."
COMPANY_BUSY = (
    "Another ingest is writing this company's facts right now. Try the pull again in a moment."
)
SAVED_RUN_INCOMPATIBLE = (
    "This saved run no longer matches the current format, so it cannot be loaded."
)
# The global background-job caps (security hardening PR 2, Settings.draft_jobs_max_running / ingest_jobs_max_running).
DRAFTS_AT_CAPACITY = "Too many chain drafts are running right now. Try again in a few minutes."
INGEST_AT_CAPACITY = "too many data loads are running right now, so their history loads outside the nightly window instead"
TRIAGE_SESSION_FAILED = {
    "read": "The saved triage session could not be read. Try again.",
    "write": "The triage session could not be saved. Try again.",
    "delete": "The saved triage session could not be deleted. Try again.",
}


@router.get("/theses/{thesis_id}/scored", response_model=WorkbenchScored)
def get_scored(
    asof: AsofDate = Query(..., description="as-of date; the scores use no data knowable after it"),
    conn: psycopg.Connection = Depends(get_conn),
    thesis: Thesis = Depends(get_thesis_or_404),
) -> WorkbenchScored:
    """Re-derive the per-name Workbench scores live at ``asof`` — a READ-ONLY path (Option B; nothing
    persists). Mirrors the call endpoint: load the thesis (404 + its tenant), thread ``thesis.tenant_id``
    into every scoring fact read so a production thesis scores off production's facts."""
    return read_scored(conn, thesis, asof, view=serve_view(asof))


def read_scored(
    conn: psycopg.Connection,
    thesis: Thesis,
    asof: date,
    *,
    view: tuple[datetime | None, Literal["record", "public"]],
) -> WorkbenchScored:
    """Canonical scored facts on one supplied clock; identity/feed metadata remains current."""
    # the resolved basket = the PIT's prefetch scope (one query per fact table); ``scored_bounds()`` is
    # the scorer's own declaration — every table unbounded (signals/horizons.py).
    # ``known_at`` + ``clock`` (#1, the PUBLIC clock): a scrubbed-back ``asof`` reads each fact as it was
    # public by that market day's end — the same view the call and display recomputes thread. A Workbench-
    # RATIFIED fact is public from its ratification (an operator decision counts from when it was made —
    # ``db.public_clock``), so one ratified after the as-of never scores a past view; a live ``asof``
    # threads ``(None, "record")`` (the unchanged live read).
    basket = {m.security_id for m in thesis.basket if m.security_id is not None}
    known_at, clock = view
    pit = PointInTimeData(
        conn,
        asof=asof,
        known_at=known_at,
        data_tenant=DATA_TENANT_ID,
        workspace=thesis.tenant_id,
        basket=basket,
        bounds=scored_bounds(),
        clock=clock,
    )
    # the master identity first: it carries the runway rule's answer per company (V2 C1, ``runway_applies``,
    # derived in ``identity_for``), which the scorer needs; a company with no master row keeps its runway
    ident_for = master.identity_for(conn, basket, tenant_id=DATA_TENANT_ID)
    runway_na = frozenset(
        sid for sid, ident in ident_for.items() if not ident.get("runway_applies", True)
    )
    # the share counts the steward withheld: one read for the basket, on a live view only (invariant 1)
    held = withhold_rows(conn, basket, live=clock == "record")
    scored = score_thesis(pit, thesis, runway_na=runway_na, withhold=held)
    sec_ids = {m.security_id for m in scored}
    cik_for = master.ciks_for(conn, sec_ids, tenant_id=DATA_TENANT_ID)
    ticker_for = master.tickers_for(conn, sec_ids, tenant_id=DATA_TENANT_ID)
    # #1 thin-history DATA-HEALTH flag (derive-on-read, structurally OUT of the call path): count each name's
    # stored EOD bar-dates in the trailing year at ``asof`` (a name with 0 bars is simply absent from the map
    # -> 0 -> thin, covering the resolver's blind spots). Display-only, never a call input.
    bar_counts = recent_distinct_bar_counts(conn, sec_ids, asof=asof, tenant_id=DATA_TENANT_ID)
    thin_for = {sid: is_thin_history(bar_counts.get(sid, 0)) for sid in sec_ids}
    # 0056 — the operator's KNOWN FEED LIMITATION marks (the vendor serves no history for the symbol): the
    # name panel's quiet data note beside the thin-history flag. Operational state read live (it describes
    # the feed, not a fact as-of anything); display-only, never a call input.
    limited_for = {
        sid: mark.reason
        for sid, mark in price_feed_repo.limited_history_marks(
            conn, sec_ids, tenant_id=DATA_TENANT_ID
        ).items()
    }
    return WorkbenchScored(
        thesis_id=thesis.id,
        asof=asof,
        segments=list(thesis.segments),
        members=[
            ScoredMemberOut.from_scored(m, cik_for, ticker_for, ident_for, thin_for, limited_for)
            for m in scored
        ],
    )


def read_scored_member(
    conn: psycopg.Connection,
    thesis: Thesis,
    member: BasketMember,
    asof: date,
    *,
    view: tuple[datetime | None, Literal["record", "public"]],
) -> ScoredMemberOut | None:
    """Single-member counterpart to ``read_scored`` — identical math, scoped to one ``security_id`` so a
    dashboard company overlay never scores the rest of a large basket."""
    sid = member.security_id
    if sid is None:
        return None
    known_at, clock = view
    pit = PointInTimeData(
        conn,
        asof=asof,
        known_at=known_at,
        data_tenant=DATA_TENANT_ID,
        workspace=thesis.tenant_id,
        basket={sid},
        bounds=scored_bounds(),
        clock=clock,
    )
    ident_for = master.identity_for(conn, {sid}, tenant_id=DATA_TENANT_ID)
    runway_applies = bool(ident_for.get(sid, {}).get("runway_applies", True))
    held = withhold_rows(conn, [sid], live=clock == "record").get(sid)
    scored = score_member(pit, member, runway_applies=runway_applies, withhold=held)
    sec_ids = {sid}
    cik_for = master.ciks_for(conn, sec_ids, tenant_id=DATA_TENANT_ID)
    ticker_for = master.tickers_for(conn, sec_ids, tenant_id=DATA_TENANT_ID)
    bar_counts = recent_distinct_bar_counts(conn, sec_ids, asof=asof, tenant_id=DATA_TENANT_ID)
    thin_for = {sid: is_thin_history(bar_counts.get(sid, 0))}
    limited_for = {
        k: mark.reason
        for k, mark in price_feed_repo.limited_history_marks(
            conn, sec_ids, tenant_id=DATA_TENANT_ID
        ).items()
    }
    return ScoredMemberOut.from_scored(
        scored, cik_for, ticker_for, ident_for, thin_for, limited_for
    )


@router.get("/securities", response_model=list[SecurityMatchOut])
def search_securities(
    q: Annotated[
        SearchQuery,
        Query(
            description="ticker or name fragment (at most 100 characters, matched literally); a discovery net "
            "over the master",
        ),
    ] = "",
    limit: int = Query(10, ge=1, le=50),
    conn: psycopg.Connection = Depends(get_conn),
    tenant_id: UUID = Depends(get_workspace),
) -> list[SecurityMatchOut]:
    """Search the current tenant's security master for names to PLACE into a basket (the authoring
    typeahead, Slice 4b). A DISCOVERY NET (INVARIANT #11): exact master rows for the operator to pick from
    — never a fuzzy decision, never an ingest (no ``allow_live``). No match -> ``[]``; the operator's pick
    carries the exact ``security_id``. Tenant from the deployment resolver (which universe to author in).
    """
    # a FORMER ticker matches too (the company-list refresh renames a row in place and keeps the old one):
    # typing the ticker the operator remembers still finds the company
    matches = master.search(
        conn, q, tenant_id=DATA_TENANT_ID, limit=limit, include_former=True, ranked=True
    )
    return [
        SecurityMatchOut(
            security_id=m.id,
            ticker=m.ticker,
            name=m.name,
            cik=m.cik,
            instrument_kind=m.instrument_kind,  # what the row IS: the FE files a picked fund into ETFs
        )
        for m in matches
    ]


@router.post(
    "/securities/resolve-etf",
    response_model=SecurityMatchOut,
    dependencies=[Depends(require_super_admin)],
)
def resolve_etf(
    req: ResolveEtfRequest,
    conn: psycopg.Connection = Depends(get_conn),
    user: CurrentUser = Depends(require_user),
) -> SecurityMatchOut:
    """Surface an ETF ticker as a ``fund`` sleeve's master row (ETF Sleeve, Slice 1). STEWARD ONLY (403 for a
    plain user): the security master is shared DATA every workspace reads, so only the steward adds to it or
    re-marks a row in it (docs/AUTH.md). The steward TYPES a ticker (e.g. LIT); this resolves it to a
    ``security_master`` row marked
    ``instrument_kind='etf'`` — the row the FE then adds to the basket as the sleeve member (the ETF
    attaches UNDER a thesis, never free-floating — #2; ``instrument_kind`` is the sleeve's one marker).

    LOOKUP-OR-CREATE-AND-MARK, both branches recall-safe: a ticker ALREADY in the master (SPY/GLD — the few
    mega-ETFs present as equities) is MARKED ``etf`` in place (``mark_instrument_kind``); a thematic ETF ABSENT
    from SEC (LIT/URA/SMH — a fund-trust series, not an operating-company CIK, so ``cik`` resolves to ``None``,
    which ``resolve`` already handles) is CREATED via ``resolve(instrument_kind='etf', allow_live=True)`` —
    OpenFIGI names it, ``cik=None`` is fine for a price-only sleeve. ``allow_live`` mirrors the extract
    endpoint's live-on-an-operator-click precedent (the cost thread: surfacing is an explicit operator click,
    never ambient). WRITES the master row (an operational universe write — no thesis spine, no fact, no number,
    #3); the operator's promote stays the only spine writer.

    NO CALL-PATH TOUCH (#4/#6): the sleeve is an EXPRESSION. ``instrument_kind`` is identity, and the FE adds
    the fund into the card's fixed ETFs link — a silent link, so the fund never fires, warms, arms, grades,
    vetoes, leads a laggard or receives the theme broadcast (``domain.thesis.voting_thesis`` removes it at the
    call seam; a fund's own price breakout WOULD vote from any other link, which is why the promote refuses a
    fund anywhere but ETFs). NO LLM (#3): a deterministic resolve on a declared ticker.

    The ticker must be 1 to 12 letters, digits, dots or hyphens, starting with a letter or digit (422 otherwise),
    because it becomes an OpenFIGI request and a cache filename. A plain user adds a fund that is already in the
    company list through ``POST /radar/funds/attach`` or the Add-a-name search.
    """
    ticker = req.ticker  # already stripped, uppercased and held to securities.symbols (else 422)
    # the master is DATA (domain.scopes, docs/TENANT_SCOPES.md): looked up + written under the data tenant
    existing_id = master.ids_for_tickers(conn, [ticker], tenant_id=DATA_TENANT_ID).get(ticker)
    # END THE READ before calling out (security hardening PR 2): only reads ran on this transaction since the gate's
    # and the allowance's commits, so the rollback loses nothing, and no request sits idle in a transaction across
    # the network (the request connection's idle-in-transaction timeout, db.session.connect_request).
    conn.rollback()
    try:
        if existing_id is not None:
            # the HIT case (SPY/GLD already present as equity) — flip it in place, then re-read so the
            # response carries the stamped kind (resolve's early-return would return the pre-mark row)
            master.mark_instrument_kind(
                conn, existing_id, InstrumentKind.ETF, tenant_id=DATA_TENANT_ID
            )
            sec = master.get(conn, existing_id, tenant_id=DATA_TENANT_ID)
        else:
            # the CREATE case (a thematic ETF absent from SEC) — insert marked 'etf' from birth (cik=None)
            sec = master.resolve(
                conn,
                ticker,
                tenant_id=DATA_TENANT_ID,
                instrument_kind=InstrumentKind.ETF,
                allow_live=True,
                end_read_before_fetch=True,  # its own lookup is the only statement on this transaction
            )
        conn.commit()
    except HTTPException:
        raise
    except (
        Exception
    ) as exc:  # noqa: BLE001 — OpenFIGI/SEC unreachable -> a clear 502, never a silent 500
        conn.rollback()
        raise fail(502, ETF_RESOLVE_FAILED, exc, user=user) from exc
    if (
        sec is None
    ):  # defensive: the hit path re-reads the row it just stamped (should always be present)
        raise HTTPException(status_code=404, detail="security not found after resolve")
    return SecurityMatchOut(
        security_id=sec.id,
        ticker=sec.ticker,
        name=sec.name,
        cik=sec.cik,
        instrument_kind=sec.instrument_kind,
    )


# The fixed 404 a plain user's fetch answers for a company on none of their cards (security hardening PR 1b).
NOT_ON_YOUR_CARDS = "This company is not on any of your cards. Add it to a card first."


def _on_a_card(conn: psycopg.Connection, workspace: UUID, security_id: UUID) -> bool:
    """Is ``security_id`` a member of any thesis in ``workspace`` (one of the caller's own cards)?"""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT EXISTS (SELECT 1 FROM basket_member WHERE tenant_id = %s AND security_id = %s) AS on_card",
            (workspace, security_id),
        )
        return bool(cur.fetchone()["on_card"])


def _require_own_security(
    conn: psycopg.Connection, user: CurrentUser, workspace: UUID, security_id: UUID
) -> None:
    """OWN CARDS ONLY (security hardening PR 1b): a plain user's fetch names a company on one of their own cards,
    else 404 with ``NOT_ON_YOUR_CARDS`` before any fetch or count. A steward may fetch any company. Every Workbench
    screen that fetches (the scored rows, the facts panel, the section runner, the sleeve rail, the fund-launch
    attach) works on a SAVED card's members, so the stored basket is the whole check; the triage session's saved
    draft is not consulted (the user writes it, so it would prove nothing)."""
    if user.is_super_admin:
        return
    if not _on_a_card(conn, workspace, security_id):
        raise HTTPException(status_code=404, detail=NOT_ON_YOUR_CARDS)


def require_own_security(
    security_id: UUID,
    user: CurrentUser = Depends(require_user),
    conn: psycopg.Connection = Depends(get_conn),
    workspace: UUID = Depends(get_workspace),
) -> None:
    """The route dependency form of ``_require_own_security`` for a ``/securities/{security_id}/...`` route. It is
    listed BEFORE the allowance charge, so a refused request spends nothing."""
    _require_own_security(conn, user, workspace, security_id)


def _holding_out(
    h: nport.Holding, security_id: UUID | None = None, resolved_ticker: str | None = None
) -> EtfHoldingOut:
    return EtfHoldingOut(
        name=h.name,
        # a held/available holding matched on its EFFECTIVE ticker (the filing's own, else its CUSIP
        # resolved via OpenFIGI) — surface THAT so a ticker-less holding shows what it matched to
        # (NVIDIA's CUSIP 67066G104 -> NVDA), not a blank; unresolved passes None (it matched nothing).
        ticker=h.ticker or resolved_ticker,
        cusip=h.cusip,
        isin=h.isin,
        pct_val=h.pct_val,
        val_usd=h.val_usd,
        security_id=security_id,
    )


@router.get(
    "/securities/{security_id}/etf-holdings",
    response_model=EtfHoldingsOut,
    dependencies=[Depends(require_own_security), Depends(allowance.charge("holdings"))],
)
def etf_holdings(
    security_id: UUID,
    thesis_id: UUID | None = Query(
        None,
        description="overlap the holdings against THIS thesis's basket (held vs available); "
        "holdings-only when absent (every match lands 'available')",
    ),
    asof: AsofDate | None = Query(
        None,
        description="no-lookahead (#1): use the latest N-PORT FILED on or before this date; "
        "absent = the latest on file. The response labels the holdings' report-period vintage.",
    ),
    conn: psycopg.Connection = Depends(get_conn),
    tenant_id: UUID = Depends(get_workspace),
    user: CurrentUser = Depends(require_user),
) -> EtfHoldingsOut:
    """Pull a ``fund`` sleeve's N-PORT holdings and overlap them against the thesis basket (ETF Sleeve,
    Slice 2a) — the holdings-seed: *"the ETF holds these N names; here are the M you're missing."*

    DETERMINISTIC + EDGAR-NATIVE (#3, no LLM): sleeve ticker → the SEC fund file
    (``company_tickers_mf.json``: trust CIK + seriesId, resolved ON-THE-FLY — the trust CIK is never
    written to the master, where extraction would misread it) → the series-filtered browse-edgar lookup
    (one fetch) → the accession's ``primary_doc.xml`` (immutable-cached) → parsed positions, series
    VERIFIED against the requested seriesId. Holdings are quarter-end and ~60 days lagged — fine for a
    discovery seed; ``report_date`` labels the vintage and ``source_ref`` links the filing (#6). The
    fund INTERNALS (``net_assets`` = AUM + the ``total_assets``/``total_liabs`` composition) ride the
    same parsed doc — sleeve-dossier context, never a signal (#4/#6).

    THE OVERLAP MATCH is two exact identifier legs, both deterministic (#3): a holding's own N-PORT
    ``ticker`` identifier when the filer stamped one — else its CUSIP batch-resolved to a US ticker
    via OpenFIGI (``figi.map_cusip``, cache-first per CUSIP incl. negative answers, a few rate-limited
    POSTs on a first pull). The CUSIP leg is load-bearing: most filers stamp NO ticker on any equity
    holding (measured: SMH/URA/LIT all 0 — e.g. SMH's NVIDIA rides only CUSIP 67066G104), so without
    it the overlap is empty. Never the master ``cusip`` column (effectively always NULL — a silent
    nothing).

    RESPONSE-ONLY (#11): no fact, no basket write, nothing persisted — recomputed per click; the
    include-a-missing-name flow is Slice 2b, and the operator's promote stays the only spine writer.
    NO CALL-PATH TOUCH (#4/#6): holdings are discovery context; nothing here fires, arms, or vetoes.
    RECALL-SAFE (#9): the three buckets PARTITION every holding — ``unresolved`` (no ticker AND no
    CUSIP, or a CUSIP OpenFIGI can't place on a US line: foreign locals, cash/repo lines) is shown,
    never dropped. An explicit operator click (the drawer toggle — the cost thread), live SEC/OpenFIGI
    behind the cache seams; requires ``ALPHADECK_USER_AGENT``.

    BOUNDED (security hardening PR 1b): a plain user may pull holdings only for a fund on one of their own cards
    (else 404, "This company is not on any of your cards. Add it to a card first.") and within their daily
    holdings allowance (``Settings.allowance_holdings_per_day``, else 429 naming the reset); a steward is neither
    checked nor counted.
    """
    sec = master.get(conn, security_id, tenant_id=DATA_TENANT_ID)
    if sec is None:
        raise HTTPException(status_code=404, detail="unknown security for this tenant")
    if not sec.ticker:
        raise HTTPException(
            status_code=422, detail="no ticker on this security — there is no fund to resolve"
        )
    basket_sids: set[UUID] = set()
    if thesis_id is not None:
        thesis = thesis_repo.get(conn, thesis_id, workspace=tenant_id)
        if thesis is None:
            raise HTTPException(status_code=404, detail="thesis not found")
        basket_sids = {m.security_id for m in thesis.basket if m.security_id is not None}
    # END THE READ before calling out (security hardening PR 2): only reads ran on this transaction since the gate's
    # and the allowance's commits, so the rollback loses nothing, and no request sits idle in a transaction across
    # the network (the request connection's idle-in-transaction timeout, db.session.connect_request).
    conn.rollback()
    try:
        ident = fund_tickers.resolve(sec.ticker, allow_live=True)
    except Exception as exc:  # noqa: BLE001 — SEC unreachable / no UA -> a clear 502, never a 500
        raise fail(502, FUND_FILE_UNREADABLE, exc, user=user) from exc
    if ident is None:
        raise HTTPException(
            status_code=404,
            detail=f"{sec.ticker} is not in the SEC fund file — no N-PORT identity to pull",
        )
    client = EdgarClient(allow_live=True)
    try:
        ref = nport.latest_nport_accession(client, ident.series_id, asof=asof)
        if ref is None:
            raise HTTPException(
                status_code=404,
                detail=f"no N-PORT on file for series {ident.series_id}"
                + (f" as of {asof.isoformat()}" if asof else ""),
            )
        xml = nport.fetch_nport(client, ref.trust_cik, ref.accession)
        report = nport.parse_nport_holdings(xml)
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001 — SEC/parse trouble -> a clear 502, never a silent 500
        raise fail(502, NPORT_UNREADABLE, exc, user=user) from exc
    if report.series_id != ident.series_id:
        # the wrong (or unverifiable) series' holdings must never render under this sleeve's name —
        # fail VISIBLY (#6); both real filers stamp the seriesId, so a mismatch is a real wrong-doc
        raise HTTPException(
            status_code=502,
            detail=f"N-PORT series mismatch: wanted {ident.series_id}, "
            f"document carries {report.series_id}",
        )
    # the CUSIP→ticker leg: only holdings the filer left ticker-less need it (the filing's own ticker
    # wins where present); cache-first, so a re-click resolves offline
    cusips_to_map = [h.cusip for h in report.holdings if not h.ticker and h.cusip]
    try:
        cusip_tickers = figi.map_cusip(cusips_to_map, allow_live=True) if cusips_to_map else {}
    except (
        Exception
    ) as exc:  # noqa: BLE001 — OpenFIGI unreachable -> a clear 502, never a silently-empty overlap
        raise fail(502, CUSIP_UNRESOLVED, exc, user=user) from exc
    holding_tickers = [h.ticker for h in report.holdings if h.ticker] + list(cusip_tickers.values())
    master_ids = (
        master.ids_for_tickers(conn, holding_tickers, tenant_id=DATA_TENANT_ID)
        if holding_tickers
        else {}
    )
    res = etf_overlap.classify(
        report.holdings, master_ids, basket_sids, cusip_tickers=cusip_tickers
    )
    return EtfHoldingsOut(
        report_date=report.report_date,
        source_ref=ref.index_url,
        holdings_count=len(report.holdings),
        # the fund internals — AUM + its gross/liabilities composition, off the SAME parsed N-PORT
        # (no extra fetch); display context on the sleeve dossier, never a signal (#4/#6)
        net_assets=report.net_assets,
        total_assets=report.total_assets,
        total_liabs=report.total_liabs,
        held=[
            _holding_out(h, sid, etf_overlap.effective_ticker(h, cusip_tickers))
            for h, sid in res.held
        ],
        available=[
            _holding_out(h, sid, etf_overlap.effective_ticker(h, cusip_tickers))
            for h, sid in res.available
        ],
        unresolved=[_holding_out(h) for h in res.unresolved],
    )


@router.get(
    "/securities/{security_id}/extract",
    response_model=ExtractionResult,
    dependencies=[Depends(require_own_security), Depends(allowance.charge("extract"))],
)
def extract_scoring_facts(
    security_id: UUID,
    thesis_id: UUID | None = Query(
        None,
        description="if given, propose a GROUNDED purity % for this thesis (SURFACE 1b); purity-only",
    ),
    conn: psycopg.Connection = Depends(get_conn),
    tenant_id: UUID = Depends(get_workspace),
    purity_llm: LLMClient = Depends(get_purity_client),
    user: CurrentUser = Depends(require_user),
) -> ExtractionResult:
    """Auto-EXTRACT candidate scoring facts for a security from its latest SEC filings (Slice hybrid-1 +
    Retrieval Slices 1/A/A-2).

    WHO GETS WHAT (W7a, ``docs/PLATFORM_VALUES.md``): a share count and cash/burn are PLATFORM VALUES, decided by
    the steward; a plain user never sees an unverified extracted number. So a PLAIN USER gets the purity candidate
    ONLY (``extract_purity_for_security``): the request reads the submissions index, companyfacts and one 10-K
    (else 10-Q), never the values filing, an annual document or an exhibit; a company that files annual reports on
    Form 20-F or 40-F answers ``empty_reason="purity-not-covered"`` after the submissions read alone. The STEWARD
    gets the full extract described below (all three candidates, the annual path, the exhibit hunt).

    THE FULL EXTRACT (the steward's). A 10-Q/10-K filer gets the three-tier hybrid: AUTO pre-fills the clean
    facts, FLAG carries the raw value + a detected risk + the located passage (the operator ratifies the
    composition), HUMAN (purity) is LOCATED only and never auto-valued. An issuer with NO 10-K/10-Q (a
    foreign private issuer) reads its latest annual filing (20-F/40-F) ONCE and gets — ALWAYS tier FLAG —
    honest, current shares from the cover (Slice 1) PLUS cash + span-normalized burn from the financial
    statements (Slice A: the RUNWAY meter's inputs, with the located balance-sheet and cash-flow rows as
    passages; a cash-GENERATIVE name carries a cash-generative note, never a bogus runway). The statements
    are read from the main annual document when they live there, else from the filing's EX-99 statements
    EXHIBIT (Slice A-2: the 40-F/MJDS wrapper shape — a bounded, content-signature exhibit hunt; the
    passages then cite the exhibit). Purity stays uncovered for annual filers. ``empty_reason`` says WHICH
    nothing when there are no facts at all (``no-annual-filing`` vs ``cover-not-located``);
    ``runway_empty_reason`` is the runway leg's own state when an annual filing exists but no cash_burn
    candidate could be read: ``cash-generative`` (a state, not a gap) · ``financials-in-exhibit`` (a
    burning name whose statements were in neither the main document nor any exhibit read — deferred,
    never a companyfacts-only number) · ``exhibit-ambiguous`` (more than one exhibit reads as the
    statements — deferred, never guessed) · ``statements-not-located`` (unread, not empty). An EXPLICIT
    operator action (cache-first, live SEC), never fired on a render. The extractor never DECIDES — the
    operator confirms (hybrid-2). Requires ``ALPHADECK_USER_AGENT`` (SEC etiquette).

    PURITY ESTIMATE (SURFACE 1b): with ``thesis_id``, the grounded purity seam proposes an UNVERIFIED
    on-thesis % for the revenue_mix candidate — read ONLY from its located segment passage, with the thesis
    narrative selecting the segment. It attaches ``value`` + ``estimate_source="llm_proposed"`` (the passage
    stays on the candidate), never a fact until the operator ratifies. PURITY-ONLY: ``thesis_id`` touches no
    other candidate, and its absence (or a fail-open decline) leaves purity as today's HUMAN (located, no value).

    BOUNDED (security hardening PR 1b): a plain user may extract only a company on one of their own cards (else
    404, "This company is not on any of your cards. Add it to a card first.") and within their daily extract
    allowance (``Settings.allowance_extract_per_day``, else 429 naming the reset); a steward is neither checked nor
    counted.
    """
    # the optional thesis is the CALLER's (another workspace's id is "not found"), resolved before any SEC work
    thesis = (
        thesis_repo.get(conn, thesis_id, workspace=tenant_id) if thesis_id is not None else None
    )
    if thesis_id is not None and thesis is None:
        raise HTTPException(status_code=404, detail="thesis not found")
    cik = master.ciks_for(conn, {security_id}, tenant_id=DATA_TENANT_ID).get(security_id)
    if not cik:
        raise HTTPException(status_code=404, detail="no CIK for this security — resolve it first")
    # S31 PR 2: a successor issuer's lineage (its current CIK first); the extractor reads a predecessor's filings only
    # while the company has no periodic filing of its own, and then offers every value as a flag
    lineage = cik_lineage.lineage(
        cik, cik_lineage.predecessor_ciks(conn, [security_id]).get(security_id, ())
    )
    # END THE READ before calling out (security hardening PR 2): only reads ran on this transaction since the gate's
    # and the allowance's commits, so the rollback loses nothing, and no request sits idle in a transaction across
    # the network (the request connection's idle-in-transaction timeout, db.session.connect_request).
    conn.rollback()
    try:
        client = EdgarClient(allow_live=True)
        filer = lineage_filer(client, lineage)
        result = from_predecessor(
            (
                extract_with_annual_fallback(client, filer)
                if user.is_super_admin
                else extract_purity_for_security(client, filer)
            ),
            filer,
            int(cik),
        )
    except (
        Exception
    ) as exc:  # noqa: BLE001 — SEC unreachable / no UA / parse hiccup -> a clear 502, not a 500
        raise fail(502, SEC_FILINGS_UNREADABLE, exc, user=user) from exc

    # Thesis-aware purity ESTIMATE (a plain user's and the steward's alike) — the ONLY thesis-scoped branch (purity's on-thesis segment depends on the
    # narrative; shares/cash are thesis-independent). Fail-open: no thesis / no key / ungrounded -> purity stays
    # today's HUMAN. The proposal is UNVERIFIED and carries its passage; it becomes a fact only on the operator's
    # ratify (never here — this endpoint writes nothing).
    if thesis is not None:
        for c in result.facts:
            if c.fact_type != "revenue_mix":
                continue
            prop = propose_purity(purity_llm, thesis.narrative, c)
            if prop is not None:
                c.value = prop.pct
                c.estimate_source = "llm_proposed"
                c.note = (
                    f"LLM-PROPOSED purity (UNVERIFIED — confirm or override): {prop.reason} "
                    f"[on-thesis segment: {prop.segment}]. Model estimate from the located segment passage; not checked against the figures."
                )
    return result


class _Fetched:
    """A ``PriceSource`` over bars already fetched (the ingest-prices route fetches before it takes the lock): it
    returns them whatever it is asked, so ``ingest_bars_for_security`` runs exactly as with the live source.
    """

    def __init__(self, bars: list[dict]) -> None:
        self._bars = bars

    def get_bars(
        self, ticker: str, *, allow_live: bool = False, force_refresh: bool = False
    ) -> list[dict]:
        return self._bars


@router.post(
    "/securities/{security_id}/ingest-prices",
    response_model=PriceIngestOut,
    dependencies=[Depends(require_super_admin)],
)
def ingest_security_prices(
    security_id: UUID,
    conn: psycopg.Connection = Depends(get_conn),
    tenant_id: UUID = Depends(get_workspace),
    user: CurrentUser = Depends(require_user),
) -> PriceIngestOut:
    """Pull EOD price bars for ONE security — the price leg DECOUPLED from the back-half ingest, so the
    finalize screen can complete a name (a real market cap) BEFORE the operator promotes. This endpoint
    WRITES (``fact_price_eod``) — deliberately, per explicit click: price bars are FEED data (the same
    class as Form 4s), never operator-ratified facts; what they feed (the cap) stays display until the
    operator acts.

    Bounded + polite by construction: one name per call (the tightest bound — the section button fans out
    client-side over a section's members, never the draft); INCREMENTAL (only bars newer than the latest
    stored one append — a re-click adds zero rows); CACHE-FIRST (``force_refresh=False``: a first pull on
    a fresh name is a cache miss and fetches live; a same-day re-click serves from the cache — the daily
    cron, not this endpoint, owns force-refresh). No-lookahead: ``recorded_at`` = now, never backdated.
    Shares ONE implementation with ``pipeline.ingest_thesis`` (``ingest_bars_for_security``).

    STEWARD ONLY (V2 W7b): prices are platform data, so a plain user never pulls them on demand (the steward-only
    403); a company a user adds gets its prices from the promote's lane (``start_member_load``, which a fund or
    SPAC attach also starts), the staged onboarding job, or the nightly. Not counted against any allowance. The
    bars are FETCHED before the company write lock is taken, and the lock is held only for the compare-and-append,
    so a slow vendor never holds up the nightly. An unresolved OTC name has its vendor price symbol resolved first
    (a write to the SHARED master)."""
    # the master + the price tape are DATA (domain.scopes): read + written under the data tenant
    sec = master.get(conn, security_id, tenant_id=DATA_TENANT_ID)
    if sec is None:
        raise HTTPException(status_code=404, detail="unknown security for this tenant")
    if not sec.ticker:
        raise HTTPException(
            status_code=422, detail="no listed ticker — there is no price line to pull"
        )
    # #2 SELF-HEAL — resolve the OTC vendor price symbol at ADD-TIME, on the steward's finalize pull (never the
    # cron: the symbol is written to the SHARED master every workspace reads — security hardening PR 1b; the route
    # is steward-only since V2 W7b). Only an OTC name whose symbol is still unresolved (``price_symbol IS NULL``)
    # triggers it; on an AUTO the resolver writes the symbol, so THIS very pull fetches the fuller history.
    # FAIL-OPEN: any miss/error NEVER blocks the add — the member enters priced under its canonical ticker, and the
    # backfill sweep (Slice D) + the thin-history flag (Slice F) catch it.
    if sec.exchange == "OTC" and sec.price_symbol is None:
        conn.rollback()  # END THE READ before the resolver's live lookups (only the master read ran)
        try:
            proposal = resolve_price_symbol(sec, allow_live=True)
            if proposal.tier == "AUTO" and proposal.proposed_symbol:
                # a SERVER-SOURCED shared-master write (the symbol comes from the resolver, never the request), on a
                # steward-only route: tests/app/test_shared_master_writes.py checks it stays there
                master.set_price_symbol(
                    conn,
                    sec.id,
                    proposal.proposed_symbol,
                    basis=f"resolver:auto {proposal.why}",
                    tenant_id=DATA_TENANT_ID,
                )
                conn.commit()
                sec = (
                    master.get(conn, security_id, tenant_id=DATA_TENANT_ID) or sec
                )  # use the resolved symbol
        except (
            Exception
        ) as exc:  # noqa: BLE001 — fail-open: a resolution failure never blocks the pull
            conn.rollback()
            _log.warning("price-symbol resolve failed for %s (fail-open): %s", sec.ticker, exc)
    # FETCH FIRST, with the company FREE (security hardening PR 1b): the vendor round trip is the slow part, and
    # the nightly waits at most `Settings.ingest_lock_wait_s` for a company before it skips it, so a click
    # must never hold the lock across the network. Fetched exactly as `ingest_bars_for_security` would (the
    # effective symbol, live, cache-first) and handed to it below as its source, so the shared function and the
    # nightly's path are unchanged.
    # END THE READ before calling out (security hardening PR 2): only reads ran on this transaction since the gate's
    # commit, so the rollback loses nothing, and no request sits idle in a transaction across the network (the
    # request connection's idle-in-transaction timeout, db.session.connect_request).
    conn.rollback()
    try:
        fetched = price_leg.YahooPriceSource().get_bars(
            sec.price_symbol or sec.ticker, allow_live=True, force_refresh=False
        )
    except Exception as exc:  # noqa: BLE001 — source unreachable -> a clear 502, never a silent 500
        raise fail(502, PRICE_SOURCE_UNREACHABLE, exc, user=user) from exc
    # W1 — the per-company write lock (`db/write_lock.py`): the compare-and-append is a read-compare-append on the
    # same `fact_price_eod` rows the nightly pass and the on-promote ingest write, so it runs only while it holds
    # the company. A REQUEST must never hang behind a long writer: it waits at most
    # `Settings.ingest_lock_request_wait_s`, then answers 409 naming the holder (the holder is writing these
    # very bars — a re-click a moment later is a cheap incremental no-op or the remaining tail).
    try:
        lock = acquire_company_lock(conn, sec.id, wait_s=get_settings().ingest_lock_request_wait_s)
    except CompanyLockBusy as busy:
        # the holder (pid + session name) is shown to a steward only
        raise fail(409, COMPANY_BUSY, busy, user=user) from busy
    try:
        with lock:  # released only after the commit below — the commit must happen under the lock
            bars = ingest_bars_for_security(
                conn, sec, tenant_id=DATA_TENANT_ID, source=_Fetched(fetched)
            )
            conn.commit()
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001 — a write fault -> a clear 502, never a silent 500
        conn.rollback()
        raise fail(502, PRICES_NOT_SAVED, exc, user=user) from exc
    return PriceIngestOut(
        security_id=security_id,
        ticker=sec.ticker,
        bars_appended=bars.appended,
        bars_reversioned=bars.reversioned,
        latest_bar=latest_bar_date(conn, security_id, tenant_id=DATA_TENANT_ID),
    )


@router.post(
    "/securities/{security_id}/business-type",
    response_model=BusinessTypeOut,
    dependencies=[Depends(require_super_admin)],
)
def set_business_type(
    security_id: UUID,
    req: SetBusinessTypeRequest,
    conn: psycopg.Connection = Depends(get_conn),
    tenant_id: UUID = Depends(get_workspace),
) -> BusinessTypeOut:
    """Re-tag one security's BUSINESS TYPE (Business-Type M1) — the operator overruling the maps-derived
    classification for ONE name (#10: the maps recommend, the operator decides). ``business_type: null``
    CLEARS the re-tag — the visible revert back to derived (reversibility, WB #1). Durable, master-level
    identity (what a company DOES holds across theses), stored ONLY when it differs from the derived leaf
    (0033 store-on-diff — ``securities/master.set_business_type``). MONITOR display identity, never a fact,
    never a call input (#3/#4). The receipt is the security's business-type read AFTER the write."""
    if not master.exists(conn, security_id, tenant_id=DATA_TENANT_ID):
        raise HTTPException(status_code=404, detail="unknown security for this tenant")
    master.set_business_type(
        conn,
        security_id,
        req.business_type.value if req.business_type is not None else None,
        basis="operator:retag",
        tenant_id=DATA_TENANT_ID,
    )
    conn.commit()
    sec = master.get(conn, security_id, tenant_id=DATA_TENANT_ID)
    if sec is None:  # defensive: the row was just written under this tenant
        raise HTTPException(status_code=404, detail="security not found after re-tag")
    read = resolve_business_type(
        sector=sec.sector, name=sec.name, ticker=sec.ticker, override=sec.business_type
    )
    return BusinessTypeOut(
        security_id=security_id,
        business_type=read.business_type,
        business_supersector=read.supersector,
        business_type_override=sec.business_type,
        royalty=read.royalty,
    )


@router.post(
    "/facts/explain",
    response_model=FlagExplanationOut,
    dependencies=[Depends(require_super_admin)],
)
def explain_flag_candidate(
    candidate: ExtractedFactIn,
    llm: LLMClient = Depends(get_llm_client),
) -> FlagExplanationOut:
    """Draft a plain-English explanation of a FLAG candidate, grounded in its located passage — the one LLM
    seam (M4b). A DISPLAY aid shown ALONGSIDE the raw passage; it NEVER becomes a fact.

    The body is the candidate the extract endpoint returned, sent back as is, held to the request limits (at most
    10 passages of at most 4,000 characters, at most 20 flags; security hardening PR 3). STEWARD ONLY (W7a): a
    FLAG candidate is a share count or cash/burn, a platform value the steward decides; a plain user's extract
    carries purity only, so a user has no candidate to explain and gets the steward-only 403. No allowance (the
    steward is never counted).

    Note what is absent: no tenant, no fact write. The explanation rides a separate rail that
    dead-ends at the screen — the ratified number can only ever come from the operator's typed field on
    ``/facts`` (INVARIANT #3). The prompt asks the model not to state the final value; this missing
    connection is what guarantees it can't become one.

    Fail-open by contract: any LLM trouble (no ``ANTHROPIC_API_KEY``, timeout, SDK error, or the model
    declining to ground it) returns 200 with ``{explanation: "", grounded: false}`` — NEVER a 5xx. The facts
    panel renders identically to today. (FLAG-only: a non-FLAG candidate returns the same empty signal.)
    """
    explanation, grounded = explain_flag(llm, candidate)
    return FlagExplanationOut(explanation=explanation, grounded=grounded)


def _run_member_ingest(
    thesis_id: UUID,
    ids: frozenset[UUID],
    *,
    tenant_id: UUID | None = None,
) -> dict[str, int]:
    """The on-promote ingest job body: run the SAME per-thesis ingest unit the cron uses
    (``pipeline.ingest_thesis``), scoped to the given newly-added members, on the job's OWN connection
    (the job outlives the request — the request conn is closed once the promote returns). FACTS ONLY:
    the unit appends facts with ``recorded_at`` = now (never backdated, never UPDATE-in-place); no call
    record is written — ``record_if_changed`` stays the daily cron's. Cache-first (``force_refresh``
    defaults False): a brand-new name's cache MISSES and fetches live; recurring freshness stays the
    cron's job (the #72 split).

    X1 — THE FAST LANE's bookkeeping: every walked name that is queued for the staged onboarding job (a cold
    name — this promote queued it, or an earlier one did) is marked from this run's results
    (``pipeline.onboarding.mark_from_results``): a name whose history legs all landed is ``done``, so the
    nightly treats it as warm; one that failed (or another writer held) stays queued and the staged job
    resumes it outside the nightly window. A warm name has no queue row and is untouched. Keyed on the walked
    ids, not the kick's, so a promote whose ids MERGED into a queued follow-up job is marked too. Fail-open: a
    bookkeeping fault is logged and the rows stay queued (the job re-walks them incrementally — a wasted
    minute, never a lost name). ``tenant_id`` None (a pre-X1 caller) skips it.

    Returns the summary the poll serves. Raises ``IngestJobError`` (→ a VISIBLE failed job) when any
    name's legs errored — the per-name isolation inside ``ingest_thesis`` means what succeeded is
    already committed; the message says what landed and what failed."""
    own = connect_job()  # the job's own timeouts (Settings.job_*), never the request's idle limit
    # W1 — the per-company write lock: `ingest_thesis` takes each company's lock on THIS connection, so a
    # concurrent nightly (or another job) never interleaves with it on the same company; the name is what
    # such a writer reports as the holder while it waits
    name_session(own, "alphadeck-writer:workbench-ingest")
    try:
        results = ingest_thesis_mod.ingest_thesis(own, thesis_id, only_security_ids=ids)
        if tenant_id is not None:
            try:
                onboarding.mark_from_results(own, results, tenant_id=tenant_id, security_ids=ids)
            except Exception:  # noqa: BLE001 — bookkeeping never fails the fetch it records
                own.rollback()
                _log.warning(
                    "promote: could not mark the fast lane's onboarding rows for thesis %s — the staged "
                    "job will resume them",
                    thesis_id,
                    exc_info=True,
                )
    finally:
        own.close()
    summary = {
        # DISTINCT members: a name placed in N segments is N basket rows (same security_id), and the
        # unit walks each row (the later walks append 0 — incremental); the summary must not double-count
        "members": len({r.security_id for r in results}),
        "form4": sum(r.form4_appended for r in results),
        "price_bars": sum(r.price_bars_appended + r.price_bars_reversioned for r in results),
        "form8k": sum(r.form8k_appended + r.form8k_reversioned for r in results),
        "sched13": sum(r.sched13_appended + r.sched13_reversioned for r in results),
        "fund_shares": sum(r.fund_shares_appended + r.fund_shares_reversioned for r in results),
    }
    # the failure summary counts NAMES, not rows (dedup by security_id, mirroring `members` above)
    errored = list({r.security_id: r for r in results if r.error}.values())
    # W1 — names another writer (the nightly pass, another job) held past the bounded wait: this job did not
    # run their legs. Not an error of the name — the holder is writing those very facts — but the job did not
    # finish its scope, so it says so on the poll (a visible failed job), naming who held them.
    busy = list({r.security_id: r for r in results if r.lock_busy and not r.error}.values())
    if errored or busy:
        ok = summary["members"] - len(errored) - len(busy)
        parts = []
        raw: str | None = None
        if errored:
            # D10 (the error contract): a plain user sees each failed ticker with its legs in plain words; the raw
            # per-leg exception text is logged under a reference and shown to a steward only (``IngestJobError``)
            named = "; ".join(f"{r.ticker or r.security_id}: {_failed_legs(r)}" for r in errored)
            parts.append(f"{len(errored)} failed — {named}")
            raw = "; ".join(f"{r.ticker or r.security_id}: {r.error}" for r in errored)
        if busy:
            detail = "; ".join(f"{r.ticker or r.security_id}: {r.lock_busy}" for r in busy)
            parts.append(
                f"{len(busy)} not ingested here because another ingest was writing the same company "
                f"(it lands from there) — {detail}"
            )
        message = (
            f"ingested {ok} of {summary['members']} new names (+{summary['form4']} insider txns, "
            f"+{summary['price_bars']} price bars); " + "; ".join(parts)
        )
        # a reference follows the message when there is raw detail, so end the sentence first
        raise ingest_jobs.IngestJobError(message + "." if raw else message, detail=raw)
    return summary


# The plain name of each ingest leg (``NameResult.leg_errors``), for the partial-failure message a plain user sees.
_LEG_LABELS = {
    "form4": "insider filings",
    "form8k": "8-K filings",
    "schedule13": "13D/G filings",
    "price": "prices",
    "fund_shares": "fund shares",
    "master": "not in the company list",
}


def _failed_legs(result: ingest_thesis_mod.NameResult) -> str:
    """The legs that failed for one name, in plain words (``insider filings, prices``), never their error text."""
    legs = list(dict.fromkeys(_LEG_LABELS.get(leg, leg) for leg, _ in result.leg_errors))
    return ", ".join(legs) if legs else "the fetch"


def _kick_member_ingest(
    thesis_id: UUID,
    new_ids: set[UUID],
    *,
    tenant_id: UUID | None = None,
) -> ingest_jobs.IngestJob | None:
    """Kick (or queue — see ``ingest_jobs.start_ingest_job``) the background ingest for a promote's
    newly-added members. The kick must NEVER fail the promote — the spine write is already committed —
    so a (should-never-happen) registry/thread fault is logged LOUD and swallowed; the nightly cron
    remains the backstop that ingests everything regardless (since X1, a cold name's history through the
    staged onboarding job it was queued for)."""
    try:
        return ingest_jobs.start_ingest_job(
            thesis_id,
            new_ids,
            lambda ids: _run_member_ingest(thesis_id, ids, tenant_id=tenant_id),
        )
    except ingest_jobs.IngestCapReached:
        raise  # the caller sends the names to the onboarding queue
    except Exception:  # noqa: BLE001 — fail the kick, never the committed promote
        _log.exception(
            "promote: could not kick the new-member ingest for thesis %s (%d new members) — "
            "the nightly cron will pick them up",
            thesis_id,
            len(new_ids),
        )
        return None


def _fund_ids(conn: psycopg.Connection, thesis: Thesis) -> set[UUID]:
    """The basket's ``security_id``s whose master row is a fund (``instrument_kind='etf'``) — the lookup half
    of the "funds only in ETFs" promote rule, one batch read (``master.get_many``, under the data tenant: the
    master is DATA).
    """
    ids = {m.security_id for m in thesis.basket if m.security_id is not None}
    return {
        sid
        for sid, sec in master.get_many(conn, ids, tenant_id=DATA_TENANT_ID).items()
        if sec.instrument_kind == InstrumentKind.ETF
    }


# Why a plain user's fast lane went to the queue: today's allowance of new names loaded at once (the ``price_pull``
# key, ``Settings.allowance_price_pull_per_day``) could not cover them. Shown verbatim by the Workbench's
# OnboardingNote.
FAST_LANE_ALLOWANCE_SPENT = (
    "today's limit on loading new names at once is used up — their history loads outside the nightly "
    "window instead"
)


@router.post("/theses", response_model=PromoteOut)
def promote(
    req: PromoteThesisRequest,
    conn: psycopg.Connection = Depends(get_conn),
    tenant_id: UUID = Depends(get_workspace),
    user: CurrentUser = Depends(require_user),
) -> PromoteOut:
    """Promote a structured thesis to the Board (Incubating) — the app's FIRST mutation. Create (``id``
    null) or update (``id`` set); the value-chain structure (segments + placements + authorship) persists
    via ``thesis_repo.upsert`` (the existing operational save path). The tenant comes from the deployment
    resolver, NOT the body. Scores are never sent and never persist — they re-derive on read.

    Write-side guards (INVARIANT #11): ``authored_by`` is HONORED from the body for the two live member
    values — ``system_drafted`` (the description is the model's draft) or ``operator_edited`` (the operator
    edited it — "your words") — so a drafted description stays honestly drafted until the operator actually
    changes it. The RETIRED ``operator_set`` (pre-S1 accept/hand-add) is legacy-TRANSLATED, never stored:
    ``signed_off=true`` + ``authored_by='system_drafted'`` (the 0035 reset rule applied at the wire — old
    accept meant ENDORSED, and the text stays the model's). ``signed_off`` itself round-trips as a marker:
    it never gates promotion and never feeds the call (#4). Every
    placed ``security_id`` must be an EXACT member of this tenant's master (fail-closed — a caller-supplied
    id is never trusted), the single point where invariant #11 is enforced now that the S5 drafter returns a draft
    and writes nothing itself. And the id is CANONICALIZED: a multi-sibling CIK's non-primary row (a foreign
    ordinary / warrant / dual-class sibling the draft happened to surface) is re-pointed to the CIK's primary
    instrument before the spine write (``master.canonicalize_ids`` — the same pick as ``ids_for_ciks``), so
    the basket stores the instrument the operator actually trades; the response carries the canonical
    ticker.

    THE THREE FIXED LINKS (Context, ETFs and Bench): every saved thesis carries all three as its LAST three
    links, whatever the payload sent. The write drops any segment named "Context", "ETFs" or "Bench" in any
    case (a missing, mid-list, lowercased or wrongly described one is replaced, never a 422) and appends the
    three with their fixed descriptors; a member placed in one is canonicalized to the exact spelling. A
    company is EITHER silent (Context, ETFs or Bench) OR in the chain, never both: a company holding a silent
    row and any other row (a real link, Discovered, none, or another silent link) is refused with a 422 naming
    it, after the canonicalize and identity passes (sibling listings of one company merge there) and before
    anything is written — a row is never dropped silently. A silent name stays on the card but never counts
    toward the call (``domain.thesis.voting_thesis``).

    FUNDS ONLY IN ETFs, AND EVERY FUND IN ETFs: a fund (a member whose master row is ``instrument_kind='etf'``)
    in any other link or in none, a company that is not a fund in ETFs, and an ETFs row with no
    ``security_id`` (nothing shows it is a fund) are each refused with a 422 naming them, after the same
    passes and before anything is written — a row is never moved or dropped to make the rule hold.

    THE CONTEXT ROLE (``context_role``, one of six, NULL = unset) is per company per card: it rides EVERY row
    of a company, identical. A company whose rows carry two DIFFERENT roles (sibling listings of one company
    count as one) is refused with a 422 naming it and the roles it was sent, before anything is written; a
    NULL row beside a set role INHERITS that role, so a hand-add or re-draft that puts an existing company in
    a second link succeeds; clearing is NULL on every row of the company. Operator-authored display metadata:
    it never feeds the call (#4) and no model path writes it (#3).

    ON-PROMOTE INGEST (PR-4): a promote that ADDS members (present in the incoming basket, absent from
    the pre-upsert spine — diffed by ``security_id``) kicks their back-half ingest as a BACKGROUND job
    after the commit, so a fresh starter basket needn't wait for the nightly cron; the additive
    ``ingest`` field on the response names the job. Deliberately scoped to the genuinely-new members
    (the cost thread: every editor Save promotes, so a whole-basket ingest per Save would be ambient
    cost); a brand-new thesis is all-new (the full starter-basket ingest); no new members → no job and
    ``ingest`` null. The job never blocks or fails the promote.

    For a plain user that fast-lane ingest spends one unit of the daily allowance of new names loaded at once per
    new name (``Settings.allowance_price_pull_per_day``, security hardening PR 1b); when today's allowance cannot
    cover them all, no job is kicked and ``onboarding`` says the names load outside the nightly window instead (the
    staged onboarding job, then the nightly). A steward is not counted. The lane is ``start_member_load``, shared
    with the fund and SPAC attaches (V2 W7b).

    WORKSPACE CAPS (V2 W7c, ``app.workspace_caps``): a new card that would raise the workspace's live cards past its
    cap, or a basket that would raise the distinct companies on its live cards past its cap, is refused whole with a
    409 whose sentence names the count and the limit; nothing is written and no name is dropped. A save that keeps
    or shrinks the count is never refused, even on a workspace already over a cap."""
    # THE FIXED LINKS, normalized BEFORE the Thesis is built (so the validator sees the final chain): the
    # payload's own Context / ETFs / Bench segments (any case, any position, any descriptor) are replaced by
    # the three fixed ones appended last, and a member naming one in any case is respelled to the canonical
    # label — a hand-typed "context" is the link, never a 422 for case. Discovered and the real links pass
    # untouched.
    # the request copies (``SegmentIn`` / ``BasketMemberIn``, held to the request limits) become the domain models
    # here; from this line on the promote works on exactly what any stored card is made of
    segments = with_silent_links([s.to_domain() for s in req.segments])
    members = [
        (
            m.model_copy(update={"segment": canon})
            if (canon := reserved_label(m.segment)) is not None and canon != m.segment
            else m
        )
        for m in (row.to_domain() for row in req.basket)
    ]
    try:
        thesis = Thesis(  # the Slice-1 segment-consistency validator runs here
            id=req.id or uuid4(),
            tenant_id=tenant_id,
            name=req.name,
            narrative=req.narrative,
            ticker=req.ticker,
            # `authored_by` is honored, not coerced: Pydantic has already validated each value against the
            # `Authorship` enum (an out-of-enum value is a 422 at parse time), so the field IS the authorship
            # seam. INVARIANT #3 is held by the membership check below + the LLM never writing — never by
            # flattening authorship here.
            basket=members,
            segments=segments,
        )
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    # THE LEGACY-AUTHORSHIP TRANSLATION (Discovery cleanup S1): `operator_set` is RETIRED for basket
    # members — authorship is the DESCRIPTION's ("model draft" until the operator edits → operator_edited),
    # and the old accept's system_drafted→operator_set flip claimed words the operator never wrote. A
    # pre-change payload can still carry it (an autosaved triage-session blob restored after the cutover —
    # the session-blob resurrection path), so it is translated here, never stored: the old accept/hand-add
    # meant ENDORSED → signed_off=True, and the text stays the model's → authored_by='system_drafted'
    # (the 0035 reset rule, applied at the wire so Save can't write the retired value back). TERM-SET
    # authorship is untouched — `operator_set` remains the load-bearing "seed" marker there.
    for i, m in enumerate(thesis.basket):
        if m.authored_by is Authorship.OPERATOR_SET:
            thesis.basket[i] = m.model_copy(
                update={"authored_by": Authorship.SYSTEM_DRAFTED, "signed_off": True}
            )
    # Invariant #11, fail-closed: a placed security must be an EXACT member of this tenant's master (mirrors the
    # ratify write-side check). The id is caller-supplied — the operator's pick or an S5 draft's resolved
    # placement — so a foreign / hallucinated id must NEVER reach the spine. A null id (unplaced name) is OK.
    for m in thesis.basket:
        if m.security_id is not None and not master.exists(
            conn, m.security_id, tenant_id=DATA_TENANT_ID
        ):
            raise HTTPException(
                status_code=404,
                detail=f"basket member {m.ticker!r} references a security not in this tenant's master",
            )
    # The guard's second half — CANONICALIZE (the operator-ratified coerce-all rule): the spine stores each
    # CIK's PRIMARY instrument regardless of which sibling the draft surfaced. ``exists`` proves the id is *a*
    # master row; this makes it the RIGHT one (ASML never ASMLF, KTTA never KTTAW) — everything downstream
    # (shown ticker, the price cache, the position MONITOR tracks) anchors to security_id, so a non-primary
    # sibling here would be a stably-wrong instrument a real trade rides on. Same pick as ``ids_for_ciks``,
    # so draft-time and promote-time resolution can never disagree. Visible, never silent: each coercion is
    # logged and the response (the FE re-snapshot) carries the canonical ticker. Accepted consequence
    # (gate-1): a DELIBERATE non-primary line (e.g. intentionally trading the foreign ordinary) is
    # unrepresentable in v1.
    canon = master.canonicalize_ids(
        conn, [m.security_id for m in thesis.basket if m.security_id], tenant_id=DATA_TENANT_ID
    )
    if canon:
        for i, m in enumerate(thesis.basket):
            hit = canon.get(m.security_id) if m.security_id else None
            if hit is None:
                continue
            primary_id, primary_ticker = hit
            _log.info(
                "promote: canonicalized %s -> %s for thesis %s (non-primary sibling re-pointed)",
                m.ticker,
                primary_ticker,
                thesis.id,
            )
            thesis.basket[i] = m.model_copy(
                update={"security_id": primary_id, "ticker": primary_ticker}
            )
    # The IDENTITY-COHERENCE guard (the misbind class, fail-closed): after canonicalize, a member whose
    # shown ticker STILL disagrees with its bound master row is either another company's label riding the id
    # (cross-company — how KLAC's label rode LRCX's security_id) or a label no current row carries
    # (label-drift). Persisting that pair silently would corrupt every downstream read (facts pull by the
    # bound id; the operator reads the label), and choosing a side is not promote's judgment to make (#11) —
    # so it 422s NAMING BOTH IDENTITIES, unless the operator explicitly listed the member's security_id in
    # ``identity_overrides`` (per-member, logged — the gate idiom: friction + a record, never a silent
    # pass). A SIBLING disagreement (same CIK, another line's label) is ALIGNED instead, mirroring the
    # canonicalize coerce-all rule the operator already ratified — same company, the spine's label follows
    # the bound instrument. So is a RENAMED one: the label is the bound row's FORMER ticker (the company-list
    # refresh renamed that very row in place), so the spine's label follows the row's current ticker.
    findings = coherence.classify_members(
        conn, [(m.ticker, m.security_id) for m in thesis.basket], tenant_id=DATA_TENANT_ID
    )
    overrides = set(req.identity_overrides)
    blocked: list[str] = []
    for i, (m, f) in enumerate(zip(thesis.basket, findings)):
        if f.kind in (coherence.CoherenceKind.SIBLING, coherence.CoherenceKind.RENAMED):
            _log.info(
                "promote: %s label %s aligned to bound %s for thesis %s",
                f.kind,
                m.ticker,
                f.bound_ticker,
                thesis.id,
            )
            thesis.basket[i] = m.model_copy(update={"ticker": f.bound_ticker})
        elif f.kind in (
            coherence.CoherenceKind.CROSS_COMPANY,
            coherence.CoherenceKind.LABEL_DRIFT,
        ):
            if m.security_id in overrides:
                _log.warning(
                    "promote: identity override ACCEPTED for thesis %s: shown %r stays bound to "
                    "%s (%s, CIK %s) — %s",
                    thesis.id,
                    m.ticker,
                    f.bound_ticker,
                    f.bound_name,
                    f.bound_cik,
                    f.kind,
                )
            else:
                blocked.append(
                    f"{m.ticker!r} is bound to {f.bound_ticker} ({f.bound_name}, CIK {f.bound_cik})"
                    f" — {f.detail}"
                )
    if blocked:
        raise HTTPException(
            status_code=422,
            detail=(
                "identity mismatch: "
                + "; ".join(blocked)
                + ". Re-pick the security for each member, or resend listing the member's "
                "security_id in identity_overrides to bind it deliberately (the override is logged)."
            ),
        )
    # "SILENT OR VOTING, NEVER BOTH": a company in Context / ETFs / Bench has exactly ONE row. Checked here —
    # after canonicalize and the coherence pass, where sibling listings of one company have merged into one
    # security_id — so the same company under two tickers cannot slip past as two. The operator's own
    # placement is never quietly rewritten (WB#1: no action strands or deletes); a conflict is refused whole
    # and NOTHING is written, naming each company so the fix is one move.
    conflicts = silent_conflicts(thesis.basket)
    if conflicts:
        raise HTTPException(
            status_code=422,
            detail=(
                "; ".join(conflicts)
                + " — a company is either in Context, ETFs or Bench, or in the chain, never both. "
                + ("Move it to one." if len(conflicts) == 1 else "Move each to one.")
            ),
        )
    # FUNDS ONLY IN ETFs, AND EVERY FUND IN ETFs — keyed on the same final ids. A fund is a member whose
    # master row is instrument_kind='etf' (the one marker every fund surface keys on); the master lookup
    # happens HERE and the rule stays pure (``fund_conflicts``). Refused whole, NOTHING written, never a row
    # moved for the operator (WB#1) — the fix is the operator's own move, named per company.
    misplaced = fund_conflicts(thesis.basket, _fund_ids(conn, thesis))
    if misplaced:
        raise HTTPException(
            status_code=422,
            detail=(
                "; ".join(misplaced)
                + f" — {ETFS_LABEL} holds funds only, and every fund goes in {ETFS_LABEL}. "
                + ("Move it." if len(misplaced) == 1 else "Move each.")
            ),
        )
    # ONE CONTEXT ROLE PER COMPANY PER CARD: keyed on security_id like the check above, so it also runs
    # AFTER canonicalize + the coherence pass (two sibling listings of one company are one company). Two
    # different roles on one company is refused whole — NOTHING is written, and no row is quietly picked
    # (the operator's words are never rewritten, WB#1). Otherwise a NULL row beside a set role INHERITS it,
    # which is what lets a re-draft or hand-add that puts an existing company into a second link (the new
    # row arrives with no role) succeed instead of splitting the company's role. Clearing is NULL on every
    # row, so all-NULL stays all-NULL. Display metadata: nothing on the call path reads this.
    role_conflicts = context_role_conflicts(thesis.basket)
    if role_conflicts:
        raise HTTPException(
            status_code=422,
            detail=(
                "; ".join(role_conflicts)
                + " — a company has one context role per card. "
                + ("Keep one." if len(role_conflicts) == 1 else "Keep one for each.")
            ),
        )
    thesis.basket = with_inherited_context_roles(thesis.basket)
    # THE FREEZE PASS (Re-scope S1): ``surfaced_terms`` is frozen-at-entry PROVENANCE, so for a member
    # ALREADY in the stored basket the STORED value wins over the incoming payload — a re-draft's fresh
    # matched terms (or a client echoing stale ones) can never rewrite the record of why a name entered.
    # A NEW member (or one with no security_id to key by) keeps the payload — its promote IS the entry
    # event. Runs AFTER canonicalize (ids match what the spine stores); the backfill CLI's --overwrite
    # is the only correction path. "Frozen at entry" is a server property, not a client courtesy.
    stored = thesis_repo.get(conn, thesis.id, workspace=tenant_id)
    if stored is not None:
        frozen = {m.security_id: m.surfaced_terms for m in stored.basket if m.security_id}
        for i, m in enumerate(thesis.basket):
            if m.security_id in frozen:
                thesis.basket[i] = m.model_copy(update={"surfaced_terms": frozen[m.security_id]})
    # THE NEW-MEMBER DIFF (on-promote ingest, PR-4): the resolved ids this promote ADDS to the spine —
    # incoming minus pre-upsert stored, by security_id (post-canonicalize, so the diff keys match what
    # the spine stores). A brand-new thesis (no stored row) is all-new — the starter-basket case.
    prior_ids = {m.security_id for m in stored.basket if m.security_id} if stored else set()
    new_ids = {m.security_id for m in thesis.basket if m.security_id} - prior_ids
    # WORKSPACE CAPS (V2 W7c): a new card counts toward the live cards, and the final basket's companies toward the
    # distinct companies on live cards. Refused whole (409, nothing written, no name dropped) only when a count
    # would rise past its cap, so a save that keeps or shrinks an over-cap card always passes. The check takes the
    # workspace's caps lock, held through this transaction's commit below.
    workspace_caps.check(
        conn,
        tenant_id,
        thesis_id=thesis.id,
        adding=workspace_caps.Adding.SAVE,
        live_after=True if stored is None else None,
        company_ids_after={m.security_id for m in thesis.basket if m.security_id},
    )
    try:
        thesis_repo.upsert(conn, thesis)
    except thesis_repo.ThesisNotInWorkspace:
        # another workspace's thesis id: "not found", never "forbidden" (its existence is not revealed)
        conn.rollback()
        raise HTTPException(status_code=404, detail="thesis not found") from None
    conn.commit()
    # Kick the new members' back-half ingest AFTER the commit (the job's own connection must see the
    # spine rows) — background, never blocking or failing the promote. No new members → no job at all
    # (the cost thread: a plain Save/triage promote pays nothing).
    ingest_ref, onboarding_ref = start_member_load(conn, user, thesis.id, new_ids)
    out = PromoteOut.from_thesis(thesis, thesis_catalyst_repo.current(conn, thesis.id))
    # the payload never carries the meta index switch and ``upsert`` never writes it, so the response echoes
    # the STORED flag (read before the upsert, which leaves it untouched) — never the payload's default
    out.meta_index = stored.meta_index if stored is not None else False
    out.ingest = ingest_ref
    out.onboarding = onboarding_ref
    return out


def start_member_load(
    conn: psycopg.Connection,
    user: CurrentUser,
    thesis_id: UUID,
    new_ids: set[UUID],
) -> tuple[PromoteIngestRef | None, PromoteOnboardingRef | None]:
    """Start the data load for the companies a write just ADDED to a card (``new_ids``), AFTER that write is
    committed: the ONE lane every basket writer that adds companies uses (the promote, ``POST /radar/funds/attach``
    and ``POST /radar/spac/attach``, V2 W7b). Returns the fast-lane job (``ingest``) or the onboarding queue
    (``onboarding``), never both; ``(None, None)`` when nothing was added or the kick itself failed open.

    In order: plan the lane (cold names are queued for the staged onboarding job; a few, outside the nightly
    window, take the fast lane), the global ingest cap, the plain user's allowance (one ``price_pull`` unit per new
    name: "new names loaded at once"; a steward is not counted), then the kick. Never raises over the load: the
    card is already saved, and the onboarding job and the nightly are the backstop.
    """
    ingest_ref: PromoteIngestRef | None = None
    onboarding_ref: PromoteOnboardingRef | None = None
    if not new_ids:
        return ingest_ref, onboarding_ref
    # X1 — THE LANE: the new names no other live basket holds are COLD (their history was never loaded) and
    # are queued for the staged onboarding job; at most `Settings.onboard_fast_lane_max` of them, outside
    # the nightly window, still ingest at once in the background (the fast lane — a 3-name promote stays
    # instant). Fail-open toward the pre-X1 kick: a queue fault never costs the write or its names.
    plan = _plan_lane(conn, thesis_id, DATA_TENANT_ID, new_ids)
    # THE GLOBAL INGEST CAP (security hardening PR 2): with `Settings.ingest_jobs_max_running` ingests running
    # across all theses, no new one starts (each holds a connection); the names wait for the staged onboarding
    # job and the nightly, the same fallback as a spent allowance. Checked before the allowance is spent.
    if plan.fast and not ingest_jobs.has_room(thesis_id):
        plan = onboarding.PromotePlan(plan.cold, False, INGEST_AT_CAPACITY)
    # BOUNDED (security hardening PR 1b): a plain user's fast lane loads every new name at once, so it spends one
    # `price_pull` unit per name; when today's allowance cannot cover them all, it takes none and the names wait
    # for the staged onboarding job (cold ones are already queued by the plan) and the nightly. The write itself
    # never fails over the allowance. A steward is not counted.
    if plan.fast and not (
        allowance.exempt(user) or allowance.consume(conn, user.id, "price_pull", n=len(new_ids))
    ):
        plan = onboarding.PromotePlan(plan.cold, False, FAST_LANE_ALLOWANCE_SPENT)
    if plan.fast:
        try:
            job = _kick_member_ingest(thesis_id, new_ids, tenant_id=DATA_TENANT_ID)
        except ingest_jobs.IngestCapReached:  # the last slot went between the check and the kick
            job = None
            plan = onboarding.PromotePlan(plan.cold, False, INGEST_AT_CAPACITY)
        if job is not None:
            ingest_ref = PromoteIngestRef(job_id=job.job_id, new_members=len(new_ids))
    if not plan.fast:
        onboarding_ref = PromoteOnboardingRef(
            queued=len(plan.cold), new_members=len(new_ids), reason=plan.reason or ""
        )
    return ingest_ref, onboarding_ref


def _plan_lane(
    conn: psycopg.Connection, thesis_id: UUID, tenant_id: UUID, new_ids: set[UUID]
) -> onboarding.PromotePlan:
    """X1 — ``pipeline.onboarding.plan_promote``, committed; FAIL-OPEN toward the fast lane (the pre-X1 kick of
    every new name): the spine is already committed and a promote never fails over its data fetch.
    """
    try:
        plan = onboarding.plan_promote(conn, new_ids, tenant_id=tenant_id, thesis_id=thesis_id)
        conn.commit()
        return plan
    except Exception:  # noqa: BLE001 — the queue is bookkeeping; the promote stands
        conn.rollback()
        _log.exception(
            "promote: the onboarding queue could not be written for thesis %s — kicking the pre-X1 "
            "on-promote ingest for all %d new names",
            thesis_id,
            len(new_ids),
        )
        return onboarding.PromotePlan(frozenset(), True)


@router.get("/theses/{thesis_id}/onboarding", response_model=OnboardingReadoutOut)
def get_thesis_onboarding(
    conn: psycopg.Connection = Depends(get_conn),
    thesis: Thesis = Depends(get_thesis_or_404),
) -> OnboardingReadoutOut:
    """X1 — the staged onboarding queue SCOPED to this thesis's members: what the Workbench polls after a
    promote whose cold names were queued (``PromoteOut.onboarding``) — counts per status, the pending names,
    the latest done ones, the nightly window the job yields to. Read-only. A member with no queue row (its
    history was already loaded), or one loaded long ago for ANOTHER thesis, is absent — the counts describe
    the names this thesis is still waiting on and the ones its own promotes queued."""
    ids = {m.security_id for m in thesis.basket if m.security_id}
    return readout_out(
        onboarding.readout(conn, tenant_id=DATA_TENANT_ID, security_ids=ids, thesis_id=thesis.id)
    )


@router.get("/theses/{thesis_id}/ingest/jobs/{job_id}", response_model=IngestJobStatusOut)
def get_member_ingest_job(
    job_id: str,
    thesis: Thesis = Depends(get_thesis_or_404),
    user: CurrentUser = Depends(require_user),
) -> IngestJobStatusOut:
    """POLL an on-promote new-member ingest job (kicked by ``POST /workbench/theses`` when a promote
    added members). ``queued`` = waiting behind this thesis's running ingest; ``done`` → the summary of
    what landed; ``failed`` → an operator-facing ``error`` (VISIBLE, never silent — the nightly cron
    remains the backstop that ingests everything regardless). An unexpected fault reads as a fixed sentence
    and a reference, and a partial failure names each failed ticker and its legs plus a reference; a steward
    also sees the underlying error (docs/SECURITY.md §Errors). **404** if the job is unknown / expired,
    or the registry was wiped by a restart — the FE shows a visible "lost from view" line (never an
    infinite spinner). The thesis must be the caller's (else 404) and the job_id must belong to it.
    """
    job = ingest_jobs.get_job(job_id)
    if job is None or job.thesis_id != str(thesis.id):
        raise HTTPException(
            status_code=404,
            detail="ingest job not found (it may have expired or the server restarted)",
        )
    return IngestJobStatusOut(
        job_id=job.job_id, status=job.status, result=job.result, error=_job_error(job, user)
    )


def _job_error(job: ingest_jobs.IngestJob | DraftJob, user: CurrentUser) -> str | None:
    """The ``error`` a job's poll answers: as stored, or (when the job logged a failure under a reference) the
    error contract's text for this caller: the sentence and the reference, plus the detail for a steward.
    """
    if job.error is None or job.error_ref is None:
        return job.error
    return errors.message(
        job.error, job.error_ref, job.error_detail or "", steward=user.is_super_admin
    )


@router.post(
    "/theses/{thesis_id}/terms",
    response_model=ThesisDetail,
    dependencies=[Depends(allowance.charge("term_run"))],
)
def produce_terms(
    req: ProduceTermsRequest | None = None,
    conn: psycopg.Connection = Depends(get_conn),
    keyword_llm: LLMClient = Depends(get_keyword_client),
    thesis: Thesis = Depends(get_thesis_or_404),
) -> ThesisDetail:
    """Produce + PERSIST the thesis's tiered discovery term set — the SIGNAL/BROAD keywords the EDGAR precision
    filter reads. Two sources, two authorities: the operator's ``seeds`` (canonical compounds) are anchored as
    ``operator_set`` SIGNAL — the RECALL guarantor against keyword-gen's non-determinism — and keyword-gen
    PROPOSES the rest, which a DETERMINISTIC guard tiers (``system_drafted``; the "is this discriminating?"
    decision is OFF the LLM, ``workbench.term_set``). This is the WRITER seam: the LLM lives HERE, never in
    ``promote`` (the pure structured writer).

    REGENERABLE + CONVERGENT: a re-POST PRESERVES every operator-authored entry — ``operator_set`` seeds AND
    ``operator_edited`` promotions/demotions (from the edit-UI), each VERBATIM (term + tier + authorship) — while
    RE-ROLLING only the ``system_drafted`` LLM-proposed terms. So the inspect-and-tune loop re-rolls the
    augmentation without ever dropping an operator decision (a demoted SIGNAL→BROAD term comes back BROAD, not
    re-promoted). New ``req.seeds`` are added as fresh SIGNAL. Returns the thesis so the operator can INSPECT the
    stored SIGNAL/BROAD split. Fail-open: when the model drafts nothing (no key, a timeout, an error, a cut-off
    reply, a blank narrative) the stored ``system_drafted`` terms are KEPT verbatim, never deleted, and the reply's
    ``term_run`` says so (``redrafted`` false, ``kept``, ``reason``); with nothing to keep and no seeds an empty set
    is stored (the draft then 503s "term set is empty" — surfaced, never a silent recall fallback). It sources NO number (#3) — terms
    only — and writes ONLY ``term_set`` (the narrow ``set_term_set``). Workspace caps (V2 W7c): when the operator's
    own terms and the seeds alone would raise the card past its term cap, 409 before the model runs; when the
    generated set would, 409 and nothing is stored (the ``term_run`` unit stays spent either way).
    """
    operator_terms = [
        e for e in thesis.term_set if e.authored_by is not Authorship.SYSTEM_DRAFTED
    ]  # operator_set ∪ operator_edited — preserved verbatim; only system_drafted re-rolls
    seeds = req.seeds if req else []
    # WORKSPACE CAPS (V2 W7c), before the model runs: the operator's own terms and the new seeds always survive a
    # re-roll, so when they alone would raise the card past its term cap, refuse now (the ``term_run`` unit stays
    # spent, as for any fetch that then fails). The rollback below releases the caps lock.
    floor = {e.term.strip().lower() for e in operator_terms} | {
        s.strip().lower() for s in seeds if s.strip()
    }
    floor.discard("")
    workspace_caps.check(
        conn,
        thesis.tenant_id,
        thesis_id=thesis.id,
        adding=workspace_caps.Adding.TERMS,
        terms_after=len(floor),
        at_least=True,
    )
    # END THE READ before calling out (security hardening PR 2): only reads ran on this transaction since the gate's
    # and the allowance's commits, so the rollback loses nothing, and no request sits idle in a transaction across
    # the network (the request connection's idle-in-transaction timeout, db.session.connect_request).
    conn.rollback()
    prior_drafted = [e for e in thesis.term_set if e.authored_by is Authorship.SYSTEM_DRAFTED]
    entries, run = produce_term_set(
        keyword_llm,
        thesis.narrative,
        seeds=seeds,
        operator_terms=operator_terms,
        prior_drafted=prior_drafted,
    )
    # and after it: the whole generated set is refused (nothing stored) when it would raise the card past its cap
    workspace_caps.check(
        conn,
        thesis.tenant_id,
        thesis_id=thesis.id,
        adding=workspace_caps.Adding.TERMS,
        terms_after=len(entries),
    )
    thesis_repo.set_term_set(conn, thesis.id, entries)
    conn.commit()
    detail = ThesisDetail.from_thesis(
        thesis.model_copy(update={"term_set": entries}),
        thesis_catalyst_repo.current(conn, thesis.id),
    )
    detail.term_run = TermRunOut(redrafted=run.redrafted, kept=run.kept, reason=run.reason)
    return detail


@router.put("/theses/{thesis_id}/terms/edit", response_model=ThesisDetail)
def edit_terms(
    req: EditTermsRequest,
    conn: psycopg.Connection = Depends(get_conn),
    thesis: Thesis = Depends(get_thesis_or_404),
) -> ThesisDetail:
    """SAVE the operator's manually-edited term set DIRECTLY — NO LLM (the LLM lives only in ``POST .../terms``;
    this mirrors LLM-out-of-promote, a structural boundary, not a convention). The operator adds a seed
    (→ ``operator_set`` SIGNAL), removes a term, promotes BROAD→SIGNAL or demotes SIGNAL→BROAD
    (→ ``operator_edited``); an UNTOUCHED ``system_drafted`` BROAD term keeps its authorship so a later
    regenerate can re-roll it. Authorship is STAMPED server-side by diffing the stored set
    (``stamp_edited_term_set``), never trusted from the body. A full-set replace via the narrow
    ``set_term_set`` (the SOLE writer; ``upsert`` never names ``term_set`` — the structural wipe-guard stays
    intact). Sources NO number (#3) — structure/config only. 422 on an empty term or a case-insensitive
    duplicate. An empty ``terms`` clears the set (a visible operator choice; the draft then 503s "term set is
    empty"). 409 (nothing saved) when the set would raise the card past its workspace's term cap (V2 W7c); a save
    that keeps or shrinks the count always passes."""
    try:
        entries = stamp_edited_term_set(thesis.term_set, [(t.term, t.tier) for t in req.terms])
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    # WORKSPACE CAPS (V2 W7c): refused whole only when the saved set would raise the card past its term cap
    workspace_caps.check(
        conn,
        thesis.tenant_id,
        thesis_id=thesis.id,
        adding=workspace_caps.Adding.TERMS,
        terms_after=len(entries),
    )
    thesis_repo.set_term_set(conn, thesis.id, entries)
    conn.commit()
    return ThesisDetail.from_thesis(
        thesis.model_copy(update={"term_set": entries}),
        thesis_catalyst_repo.current(conn, thesis.id),
    )


@router.post(
    "/theses/{thesis_id}/recommend-tiers",
    response_model=list[TierRecommendation],
    dependencies=[Depends(allowance.charge("term_run"))],
)
def recommend_tiers_endpoint(
    tier_rec_llm: LLMClient = Depends(get_tier_rec_client),
    thesis: Thesis = Depends(get_thesis_or_404),
    conn: psycopg.Connection = Depends(get_conn),
) -> list[TierRecommendation]:
    """Recommend a tier (signal/broad) + a one-line reason per term in the thesis's term set — the LLM
    RECOMMENDS, the operator DECIDES (INVARIANT #10). DISPLAY-ONLY + RESPONSE-ONLY: no writer is called
    (``set_term_set`` / ``upsert`` never appear), so a recommendation can NEVER become a persisted tier — it
    rides on its OWN wire type (``list[TierRecommendation]``), never on ``ThesisDetail.term_set``, and the
    operator confirms it via the EXISTING tier toggle (``PUT .../terms/edit``), where ``stamp_edited_term_set``
    stamps ``operator_edited`` (never an LLM-authored SIGNAL). The model judges each term INDEPENDENTLY of its
    current tier; the FE does the agree/disagree compare. OFF ``produce_term_set``'s determinism path (advisory
    metadata, never a tier the producer applies — recall stays sacred, #9). Fail-open: no key / model trouble ->
    ``[]`` (the chips render with no recommendation). Sources NO number (#3) — a tier label + a reason string.
    """
    # END THE READ before calling out (security hardening PR 2): only reads ran on this transaction since the gate's
    # and the allowance's commits, so the rollback loses nothing, and no request sits idle in a transaction across
    # the network (the request connection's idle-in-transaction timeout, db.session.connect_request).
    conn.rollback()
    recs = recommend_tiers(tier_rec_llm, thesis.narrative, [e.term for e in thesis.term_set])
    by_key = {r["term"].strip().lower(): r for r in recs}
    out: list[TierRecommendation] = []
    for (
        e
    ) in (
        thesis.term_set
    ):  # align to the stored set, preserving its order; only terms the model returned
        r = by_key.get(e.term.strip().lower())
        if r is not None:
            out.append(
                TierRecommendation(
                    term=e.term, recommended_tier=TermTier(r["tier"]), reason=r["reason"]
                )
            )
    return out


def execute_draft(
    conn: psycopg.Connection,
    research_llm: LLMClient,
    decompose_llm: LLMClient,
    edgar: EdgarClient,
    thesis: Thesis,
    *,
    scope: Literal["full", "seeds_only"] = "full",
    steward: bool = False,
) -> ChainDraftOut:
    """The narrative→chain draft PIPELINE — the SECOND LLM seam (S5), EDGAR-FIRST. Unchanged by the async-job
    move; it runs inside a background job now (``start_draft_chain`` → ``workbench.draft_jobs``), not held open.

    Discovery is OFF the model: (1) the thesis's PERSISTED term set (SIGNAL seeds + BROAD terms, produced
    out-of-band by ``POST .../terms``) is read — no keyword-gen on the draft path; (2) the deterministic EDGAR
    full-text enumerator finds the US-listed universe by CIK and ``classify`` splits PLACED (>=1 SIGNAL seed) vs
    the lower-confidence VERIFY tier (``run_discovery``); (3) a directed web-search TAIL-SWEEP
    (``research_tail_sweep``, Opus) adds only the foreign / brand-new names EFTS structurally can't see, given
    the already-found list. Their combined synthesis is threaded as CONTEXT into the DECOMPOSE call (Sonnet
    ORGANIZES the stable name set into segments — structure + assignment only, no per-name prose; it never
    enumerates). Then ``resolve_discovered_chain`` reconciles the organizer's layout against the discovered
    universe PER CIK: a matched name is PLACED / VERIFY by its CIK's exact membership (the cleanest INVARIANT
    #11), an off-universe name falls to the master resolver, and every discovered CIK the organizer dropped is
    appended to a 'Discovered' bucket — completeness is the deterministic layer's, never the organizer's to
    lose. A final fail-open narration step then authors ALL thesis-fit prose (the prose reroute: organizer-placed
    and reconciler-appended names alike arrive prose-less, so EVERY placed/verify name gets its reasoning from
    the batched, truncation-immune narrate step); each name also carries its matched discovery term(s) as
    provenance. Both are display strings — no number (#3), nothing persisted.

    Only the expensive Opus TAIL-SWEEP runs behind the cost-safety wrapper (``workbench.research_runner``): its
    TTL cache keyed by thesis + narrative-hash (``llm_research_cache_ttl_s``; 0 = always fresh) makes a re-draft
    free. Its amplifiers stay closed: the SDK research client runs ``max_retries=0``. EFTS is free + deterministic
    (no guard needed). (The in-flight 409 guard now lives at the JOB layer — one running draft per thesis —
    ``start_draft_chain``; ``run_research``'s own guard is harmless defense-in-depth and owns the TTL cache.)

    RESPONSE-ONLY for the THESIS SPINE: it returns a draft and persists no basket member / fact / number — the
    operator's promote is the only spine writer (INVARIANT #11/#3). For a STEWARD's draft (``steward=True``) it
    DOES enrich the discovered names' MASTER identity columns (sector / exchange / status, machine-parsed from
    submissions with an enrichment basis, Slice 2) — an operational universe write that touches no spine, no
    fact, and no number, and lets the chain reconciler's status-gate read a fresh listing status. A plain user's
    draft (the default, ``steward=False``) reads the SAME submissions and lays the parsed identity over the master
    rows for this response only (``identities_for_ciks`` -> ``resolve_discovered_chain(identity=...)``), so its
    placements and status gate read exactly as an enriched draft's would while the shared master is untouched
    (security hardening PR 1b). DISCOVERY IS COMPLETENESS-OR-FAIL: every not-ready /
    can't-enumerate state
    RAISES (``DiscoveryNoTerms`` / the ``DiscoveryUnavailable`` base = Degraded/Empty) — the JOB RUNNER maps these
    to a VISIBLE failed job (never a silent recall draft, #9). The tail-sweep still fails-open to None (an
    additive corner), and a failed DECOMPOSE yields an EMPTY draft (a done-but-empty job, today's benign note).

    THE SCOPE (the fast lane): ``scope="seeds_only"`` narrows discovery's INPUT to the term set's SIGNAL
    seeds — the operator's own ratified anchors — and SKIPS the Opus tail-sweep outright (never invoked, not
    called-and-ignored; the report reads ``tail_sweep="skipped"``). The filter lives HERE at the orchestration
    layer (``run_discovery``/``discover``/``classify`` are untouched), and zero SIGNAL entries is guarded
    BEFORE any EFTS traffic (``DiscoveryNoSeeds`` → a visible failed job naming both ways out). Everything
    downstream (narration, organize, reconcile, enrichment) runs unchanged over the smaller universe;
    ``scope="full"`` (the default) is byte-identical to the pre-scope pipeline.
    """
    term_set = list(thesis.term_set)
    if scope == "seeds_only":
        term_set = [e for e in term_set if e.tier is TermTier.SIGNAL]
        if not term_set:
            # the pre-flight guard: the fast lane has nothing to enumerate — fail BEFORE discovery (zero
            # EFTS fetches), with the verbatim operator-facing message (never the generic wrapper).
            raise DiscoveryNoSeeds()
    universe = run_discovery(conn, edgar, term_set, tenant_id=DATA_TENANT_ID)
    # Lazy IDENTITY enrichment (Slice 2): sector / exchange / status for the discovered names from their
    # submissions, BEFORE resolution — so the chain reconciler's status-gate reads a fresh listing status.
    # Per-CIK fail-visible (a miss leaves a row un-enriched → abstains); the network stays OUT of the pure
    # resolver. A STEWARD's draft stores it on the master's identity columns (machine-parsed, an enrichment basis
    # — no thesis spine, no fact, no number, #3). A plain user's draft never writes the SHARED master (security
    # hardening PR 1b): the same identity rides this response only, laid over the master rows at resolution.
    discovered = {**universe.placed, **universe.verify}
    identity = None
    if steward:
        enrich_for_ciks(conn, edgar, discovered, tenant_id=DATA_TENANT_ID)
    else:
        identity = identities_for_ciks(edgar, discovered)
    # The sweep's OUTCOME rides the draft report (the tri-state — a lost foreign/ADR tail is no longer
    # indistinguishable from "no foreign names exist"). run_research's Callable contract stays str|None (its
    # cache-only-non-None property is load-bearing), so the status travels via a cell the thunk writes; a TTL
    # cache HIT never runs the thunk but IS a prior successful run -> "ran".
    # None until the thunk runs: a cache HIT never runs it (and the cache only holds a whole prior sweep)
    sweep_status: list[TailSweepStatus | None] = [None]

    if scope == "seeds_only":
        # the fast lane SKIPS the tail-sweep OUTRIGHT — neither ``run_research`` nor
        # ``research_tail_sweep`` is invoked (no Opus spend, no TTL-cache touch), and the report
        # honestly reads "skipped": the operator's own scope choice, not a fault.
        sweep = None
    else:

        def _sweep() -> str | None:
            ts = research_tail_sweep(research_llm, thesis.narrative, discovered_names(universe))
            sweep_status[0] = ts.status
            return ts.synthesis

        sweep = run_research(  # fail-open -> None; TTL cache; the job layer owns the in-flight 409 guard
            thesis.id,
            thesis.narrative,
            ttl_s=get_settings().llm_research_cache_ttl_s,
            run=_sweep,
            should_cache=lambda: sweep_status[0]
            == "ran",  # a truncated sweep is used, never cached
        )
    tail_status: TailSweepStatus = (
        sweep_status[0]
        if sweep_status[0] is not None
        else ("ran" if sweep is not None else "skipped")
    )
    context = discovery_context(universe, sweep)
    decomposition = decompose_narrative(decompose_llm, thesis.narrative, research_context=context)
    organize_truncated = bool(decomposition and decomposition.get(DECOMPOSE_TRUNCATED))
    segments = proposed_from_decomposition(decomposition)
    chain = resolve_discovered_chain(
        conn, segments, universe, tenant_id=DATA_TENANT_ID, identity=identity
    )

    # Fill thesis-fit prose for every empty-prose PLACED + VERIFY name — since the prose reroute that is ALL of
    # them: the organizer emits structure + assignment only (no per-name prose — it scaled the organize output
    # with the universe and truncated large drafts to 0 segments), and the deterministic reconciler appends
    # dropped CIKs with prose="" (it owns completeness, not prose). Both tiers are PROMOTABLE (a verify name the
    # operator adds becomes a basket member, and promote — the structured writer, no LLM — carries whatever prose
    # it had at draft time), so both must carry reasoning or the gap just moves one tier down onto the names
    # acted on by hand. AMBIGUOUS/ABSENT are left alone (accepted: they render without a fit sentence — the
    # "Couldn't resolve" drawer is identity triage, not thesis-fit). narrate_placements BATCHES (a large universe
    # would truncate one call to nothing) and logs any batch failure (#9 — visible, never a silent empty).
    # FAIL-OPEN: a narration miss leaves prose empty, never drops a name; a DISPLAY string only — no number (#3),
    # nothing persisted (response-only).
    def _needs_prose(p) -> bool:
        return (
            p.status in (PlacementStatus.PLACED, PlacementStatus.VERIFY)
            and bool(p.name)
            and not p.prose.strip()
        )

    needs = [
        {"name": p.name, "ticker": p.ticker, "segment": p.segment}
        for p in chain.placements
        if _needs_prose(p)
    ]
    placements = chain.placements
    narration_filled = 0
    if needs:
        # narrate_placements returns {name: {"prose", "off_thesis"}} — the display prose AND the narrator's
        # on/off-thesis opinion (a display recommendation, #10; the flagged name stays placed). This merge is the
        # ONE seam narration lands on placements: off_thesis is set here (not at resolution) and defaults False
        # everywhere else — and since the prose reroute it reaches EVERY placed/verify name (organizer-placed
        # included), not just the reconciler-appended. Fail-open: a narration miss leaves prose empty +
        # off_thesis False (never flag on a miss).
        narrated = narrate_placements(decompose_llm, thesis.narrative, needs)
        if narrated:
            placements = [
                (
                    p.model_copy(
                        update={
                            "prose": narrated[p.name].get("prose", ""),
                            "off_thesis": bool(narrated[p.name].get("off_thesis")),
                        }
                    )
                    if (_needs_prose(p) and p.name in narrated)
                    else p
                )
                for p in chain.placements
            ]
        # The fill count (M of N) rides the report — a partial narration was a log line only (#9 rule 2).
        narration_filled = sum(
            1 for n in needs if (narrated.get(n["name"], {}).get("prose") or "").strip()
        )

    # The run's honesty report: every formerly-silent recall-loss mode, named (#9 rules 2/3). Display-only RUN
    # state riding the response — value-free (#3), never persisted (response-only stays intact).
    cov = universe.coverage
    report = DraftReportOut(
        coverage=DraftCoverageOut(
            pages_ok=cov.pages_ok if cov else 0,
            pages_attempted=cov.pages_attempted if cov else 0,
            failed_terms=list(cov.failed_terms) if cov else [],
        ),
        capped_terms=list(universe.capped_terms),
        empty_terms=list(universe.empty_terms),
        tail_sweep=tail_status,
        narration_needed=len(needs),
        narration_filled=narration_filled,
        scope=scope,
        organize_truncated=organize_truncated,
    )
    return ChainDraftOut(
        thesis_id=thesis.id, segments=chain.segments, placements=placements, report=report
    )


def require_draft_room() -> None:
    """429 with ``DRAFTS_AT_CAPACITY`` while ``Settings.draft_jobs_max_running`` drafts run across all theses. A
    route dependency listed BEFORE the allowance charge, so a refused kick-off spends nothing."""
    if not draft_jobs.has_room():
        raise HTTPException(status_code=429, detail=DRAFTS_AT_CAPACITY)


@router.post(
    "/theses/{thesis_id}/draft-chain",
    status_code=202,
    response_model=DraftJobRef,
    dependencies=[Depends(require_draft_room), Depends(allowance.charge("chain_draft"))],
)
def start_draft_chain(
    body: DraftChainIn | None = None,
    research_llm: LLMClient = Depends(get_research_client),
    decompose_llm: LLMClient = Depends(get_decompose_client),
    edgar: EdgarClient = Depends(get_edgar_client),
    thesis: Thesis = Depends(get_thesis_or_404),
    user: CurrentUser = Depends(require_user),
) -> DraftJobRef:
    """KICK OFF the narrative→chain draft as a background JOB and return immediately (**202** + ``job_id``); the
    FE polls ``GET .../draft-chain/jobs/{job_id}`` for the result. The draft takes minutes (EDGAR discovery + the
    Opus tail-sweep + decompose + narrate); held open as one request it blew past nginx's 300s proxy timeout —
    the browser 504'd while the backend kept billing. Only the DELIVERY changed; ``execute_draft`` is unchanged.

    The IN-FLIGHT 409 guard lives HERE now (one running draft per thesis — ``DraftInFlight`` → HTTP 409, so a
    double-click / stray retry can never launch a parallel Opus pass). The job runs in a daemon thread that opens
    its OWN DB connection (it OUTLIVES this request — the ``get_thesis_or_404`` conn is closed once the 202 is
    sent). Discovery-not-ready / unexpected faults become a VISIBLE *failed* job on the poll (never a silent empty
    draft, #9); a benign fail-open (no key / the model declined) is a *done* job with an empty draft. RESPONSE-ONLY
    (the job writes only its in-memory result — no fact, no promote). A completed job additionally dumps a
    WRITE-ONLY run-of-record artifact (``data/draft_runs/`` — the DISCOVER stage's ``calls``-log analogue:
    the term set as used, the dials, the full draft); only the run loader reads it back, when
    ``run_loader_enabled`` is on (off by default), and a failed write is logged + swallowed, never a failed draft.

    The OPTIONAL body carries the draft SCOPE (``DraftChainIn``): absent body (the FE today) or absent field
    = ``full`` — byte-identical to the pre-scope draft; ``seeds_only`` is the fast lane (SIGNAL-seeds-only
    discovery, no tail-sweep — see ``execute_draft``). The report + the run-of-record name which scope ran.

    BOUNDED (security hardening PR 1b): a plain user's kick-off counts against their daily chain-draft allowance
    (``Settings.allowance_chain_draft_per_day``, else 429 naming the reset), and their draft never writes the shared
    security master (``execute_draft(steward=False)``: the identity is computed for the response only). A steward
    is not counted, and a steward's draft still stores the identity.
    """
    scope: Literal["full", "seeds_only"] = body.scope if body is not None else "full"
    steward = user.is_super_admin

    def _run() -> ChainDraftOut:
        # the job outlives the request (the request-scoped conn is already closed); a job connection carries a lock
        # timeout and a longer statement ceiling (Settings.job_*)
        own = connect_job()
        try:
            return execute_draft(
                own, research_llm, decompose_llm, edgar, thesis, scope=scope, steward=steward
            )
        except DiscoveryNoSeeds as exc:  # the seeds-only pre-flight — the message travels VERBATIM
            raise DraftError(str(exc)) from exc
        except DiscoveryNoTerms as exc:  # SPECIFIC first (it subclasses DiscoveryUnavailable)
            raise DraftError(
                "term set is empty — produce or seed it first (POST .../terms or the edit UI)"
            ) from exc
        except DiscoveryEmpty as exc:
            # Full scope keeps today's message BYTE-IDENTICAL; a seeds-only empty additionally points at
            # the wider lane (a narrow seed set is the likeliest cause there, not a broken EFTS).
            msg = f"discovery unavailable — {exc}; please retry"
            if scope == "seeds_only":
                msg += " — the seed set may be narrow; try a full draft"
            raise DraftError(msg) from exc
        except DiscoveryUnavailable as exc:  # Degraded / enumerate fault
            # The exception's own message carries the COUNTS (DiscoveryDegraded: "N/M EFTS pages failed
            # (X%) after retries") — the operator-facing error names the numbers, never just
            # "unavailable" (#9 rule 3: degradation is loud AND specific).
            if isinstance(
                exc, DiscoveryDegraded
            ):  # the steward's issue log: the user and the counts only
                discovery_issues.report_failed(discovery_issues.CHAIN_DRAFT, user.id, exc)
            raise DraftError(f"discovery unavailable — {exc}; please retry") from exc
        finally:
            own.close()

    def _record_run(job: DraftJob, result: ChainDraftOut) -> None:
        # The run's final state is stored (the job reads done): a run with any gap on its report is one event in
        # the steward's issue log, by the user's id and the gaps' counts; never the card, a term or a name.
        discovery_issues.report_degraded(
            discovery_issues.CHAIN_DRAFT, user.id, discovery_issues.chain_draft_gaps(result.report)
        )
        # The DISCOVER run-of-record: dump the completed draft + its inputs (write-only, fail-open — see
        # workbench/draft_run_log.py). The thesis captured here is the SAME object execute_draft read, so
        # the artifact's term set is the thesis's full stored set (scope + tiers make the used subset
        # unambiguous); ``scope`` rides the dials so the run's mode is readable at a glance.
        write_draft_run_log(
            thesis,
            result,
            job_id=job.job_id,
            scope=scope,
            research_llm=research_llm,
            decompose_llm=decompose_llm,
        )

    try:
        job_id = start_draft_job(thesis.id, _run, on_success=_record_run)
    except DraftInFlight as exc:
        raise HTTPException(
            status_code=409, detail="a draft is already running for this thesis"
        ) from exc
    except (
        DraftCapReached
    ) as exc:  # another card's draft took the last slot since the dependency checked
        raise HTTPException(status_code=429, detail=DRAFTS_AT_CAPACITY) from exc
    return DraftJobRef(job_id=job_id, status="running")


@router.get("/theses/{thesis_id}/draft-chain/jobs/{job_id}", response_model=DraftJobStatus)
def get_draft_chain_job(
    job_id: str,
    thesis: Thesis = Depends(get_thesis_or_404),
    user: CurrentUser = Depends(require_user),
) -> DraftJobStatus:
    """POLL a kicked-off draft job. ``done`` → the ``result`` (a ChainDraftOut); ``failed`` → an operator-facing
    ``error`` (discovery-not-ready, a timeout, or an unexpected fault — VISIBLE, #9). An unexpected fault reads as a
    fixed sentence and a reference; a steward also sees the underlying error (docs/SECURITY.md §Errors). **404** if the job is
    unknown / expired, or the registry was wiped by a restart — the FE shows a visible "draft was lost" (never an
    infinite spinner). The thesis must be the caller's (else 404) and the job_id must belong to it.
    """
    job = get_job(job_id)
    if job is None or job.thesis_id != str(thesis.id):
        raise HTTPException(
            status_code=404,
            detail="draft job not found (it may have expired or the server restarted)",
        )
    return DraftJobStatus(
        job_id=job.job_id, status=job.status, result=job.result, error=_job_error(job, user)
    )


# --- Run loader: seed the editable workbench from a saved draft run (the DISCOVER-stage cost-saver) ---
# Two READ-ONLY, NON-SPINE endpoints, both GATED behind ``ALPHADECK_RUN_LOADER_ENABLED`` (the single flag → 404
# when off, so the FE picker self-hides). They read the write-only run-of-record (``data/draft_runs/``) back so
# a saved run can be LOADED into the editor instead of paying for a fresh Opus draft. Loading seeds FE state
# only — the operator's promote stays the ONLY spine writer (``test_draft_endpoint_writes_nothing`` intact);
# ``get_thesis_or_404`` enforces tenant ownership (the runs dir is keyed by thesis_id alone). See
# ``workbench/draft_run_log.py`` (writer) + ``workbench/run_loader.py`` (reader).


@router.get("/theses/{thesis_id}/runs", response_model=list[SavedRunSummary])
def list_saved_runs(thesis: Thesis = Depends(get_thesis_or_404)) -> list[SavedRunSummary]:
    """List this thesis's saved draft-run artifacts, newest-first — the run-loader picker's source. Pure file
    read (no compute, no EDGAR). **404** when the run loader is disabled (so the FE picker is absent).
    """
    if not get_settings().run_loader_enabled:
        raise HTTPException(status_code=404, detail="run loader is disabled")
    return [SavedRunSummary(**r) for r in run_loader.list_runs(thesis.id)]


@router.get("/theses/{thesis_id}/runs/{run_id}", response_model=ChainDraftOut)
def get_saved_run(
    run_id: str, request: Request, thesis: Thesis = Depends(get_thesis_or_404)
) -> ChainDraftOut:
    """Load one saved run's inner draft as a ``ChainDraftOut`` — the SAME shape the draft endpoint returns, so
    the FE hands it straight to the editor's ``applyDraft`` (no re-draft, no refetch). **404** when the loader
    is disabled, or for an unknown / traversal ``run_id``; **422** if a stale artifact no longer validates
    against the current schema."""
    if not get_settings().run_loader_enabled:
        raise HTTPException(status_code=404, detail="run loader is disabled")
    draft = run_loader.read_run(thesis.id, run_id)
    if draft is None:
        raise HTTPException(status_code=404, detail="saved run not found")
    try:
        return ChainDraftOut.model_validate(draft)
    except ValidationError as exc:
        raise fail(422, SAVED_RUN_INCOMPATIBLE, exc, request=request) from exc


# --- Triage session: the resumable prune (one MUTABLE opaque blob per thesis; NOT the spine) ---
# Three tenant-guarded endpoints over ``workbench/triage_store.py`` (a dumb blob store — no DB conn, no repo).
# The operator's prune work (a large drafted universe → a shortlist) is browser state today; a refresh wipes it
# or forces a fresh Opus re-draft. These let the FE autosave its whole working state and rehydrate on open.
# STRUCTURAL zero-spine-write (a session is not a fact): the store cannot write ``basket_member`` / ``fact_*``
# regardless of payload — the promote stays the ONLY writer (``test_session_put_writes_no_spine_rows``).
# ``get_thesis_or_404`` enforces tenant ownership (the sessions dir is keyed by thesis_id alone).


@router.get("/theses/{thesis_id}/triage-session", response_model=TriageSessionGet)
def get_triage_session(
    request: Request, thesis: Thesis = Depends(get_thesis_or_404)
) -> TriageSessionGet:
    """Restore this thesis's saved prune session. ``session`` is the stored envelope, or ``null`` for
    GENUINELY-ABSENT (no prune saved yet → the FE seeds fresh from the thesis). A read FAULT raises **500**, NOT
    a null session — so the FE never mistakes a transient error for "no session" and silently discards a real
    prune. Pure file read (no compute, no DB write)."""
    try:
        env = triage_store.read_session(thesis.id)
    except OSError as exc:
        raise fail(500, TRIAGE_SESSION_FAILED["read"], exc, request=request) from exc
    return TriageSessionGet(session=TriageSessionEnvelope(**env) if env is not None else None)


@router.put(
    "/theses/{thesis_id}/triage-session",
    response_model=TriageSessionEnvelope,
    dependencies=[Depends(body_at_most(STATE_MAX_BYTES, "saved session"))],
)
def put_triage_session(
    body: TriageSessionPut, request: Request, thesis: Thesis = Depends(get_thesis_or_404)
) -> TriageSessionEnvelope:
    """Autosave this thesis's prune session — overwrite the single ``latest.json`` with the FE's opaque working
    state. Returns the stored envelope (server-stamped ``updated_at``). FAIL-LOUD: a write fault raises **500**
    so the operator's "Not saved" indicator is honest (the deliberate contrast with the fail-open draft-run
    log). Writes ZERO spine rows regardless of payload — the blob is bytes to a file, never a fact. The blob stays
    opaque (its strings are never inspected) but is bounded: a request body over 25 MB is refused (413) and a state
    nested deeper than 32 levels is a 422 (security hardening PR 3).
    """
    try:
        env = triage_store.write_session(thesis.id, body.schema_version, body.state)
    except OSError as exc:
        raise fail(500, TRIAGE_SESSION_FAILED["write"], exc, request=request) from exc
    return TriageSessionEnvelope(**env)


@router.delete("/theses/{thesis_id}/triage-session", status_code=204)
def delete_triage_session(request: Request, thesis: Thesis = Depends(get_thesis_or_404)) -> None:
    """Discard this thesis's saved prune session (the operator's explicit "start over" — the ONLY remove; a
    promote KEEPS the session so the operator can keep pruning the remainder). Idempotent: deleting an absent
    session is a no-op. Returns **204**."""
    try:
        triage_store.delete_session(thesis.id)
    except OSError as exc:
        raise fail(500, TRIAGE_SESSION_FAILED["delete"], exc, request=request) from exc


def _vouched(estimate: float | None, value: float) -> str | None:
    """The confirm/override PROVENANCE for a ratify: did the operator accept the shown estimate as-is, or change
    it? ``'confirmed'`` (ratified value == the estimate), ``'overridden'`` (differs), or ``None`` (no estimate
    was shown — a manual/legacy ratify). PROVENANCE only — the scoring read never branches on it; a NULL-vouched
    fact scores identically to a fresh confirm."""
    if estimate is None:
        return None
    return (
        "confirmed" if math.isclose(estimate, value, rel_tol=1e-9, abs_tol=1e-9) else "overridden"
    )


@router.post("/facts", response_model=RatifiedFactOut)
def ratify_fact(
    req: RatifyFactRequest,
    conn: psycopg.Connection = Depends(get_conn),
    tenant_id: UUID = Depends(get_workspace),
    user: CurrentUser = Depends(require_user),
) -> RatifiedFactOut:
    """Ratify an extracted candidate -> write the scoring fact (hybrid-2a) — the app's first fact-WRITE. The
    operator confirms/edits a candidate (AUTO as-is, FLAG the composition, HUMAN purity the value); this
    persists it via the existing ``ingest_*`` so the meter re-derives on the next scored read.

    WRITE-SIDE TENANT DISCIPLINE: the security must be in the CURRENT tenant's master (fail-closed) — the
    tenant is the deployment resolver's, but the ``security_id`` is caller-supplied, so a foreign/unknown id
    must not write a junk fact. ``source`` is preserved (the candidate's basis, e.g. ``10-k-segment``);
    ``ratified_by`` is stamped with the signed-in user's email; the write is append-only (a re-ratify is a new
    row, latest-wins).

    THE TWO SCOPES (V2, docs/TENANT_SCOPES.md): **purity** (``revenue_mix``) is the caller's own judgment — any
    signed-in user may write it, and it lands in the caller's WORKSPACE. A **share count** or **cash/burn** value
    is platform data — it lands in the DATA tenant, read by every workspace — so only a STEWARD may set one by
    hand: a plain user gets **403** and nothing is written. A **company catalyst** answers **409**: the form is
    retired on the v2 branch (company catalysts move to the thesis's catalyst list).

    ``vouched`` records whether the operator confirmed the shown ``estimate`` as-is or overrode it — PROVENANCE
    for the drift-cron + the agree/disagree signal, NEVER a scoring input (all vouched states score identically).

    THE STEWARD'S CONFIRM (V2 W2c, approved decision D4 (a)): a share count or cash/burn value goes through the
    steward's ``correct`` write (``platform_values.steward``): the company write lock, the correction rule, and a
    ``correct`` decision beside the fact (so ``/admin/platform-values`` can undo it). A value that would not be
    shown is refused with the date that blocks it: **409** dated before the value shown (or the company is busy),
    **422** dated after today, an ADS ratio without the status ``known``, or a ``note`` missing or under 20
    characters (the steward's reason, stored on the decision). The candidate's basis (``source``) is kept.
    """
    if req.fact_type == "catalyst":  # V2: retired on this branch, before any read or write
        raise HTTPException(status_code=409, detail=CATALYST_FORM_RETIRED)
    if req.fact_type in ("shares_outstanding", "cash_burn") and not user.is_super_admin:
        # the steward rule (``app.auth.require_super_admin``), checked here because the route also serves purity
        raise HTTPException(status_code=403, detail=STEWARD_SETS_PLATFORM_VALUE)
    if not master.exists(conn, req.security_id, tenant_id=DATA_TENANT_ID):
        raise HTTPException(status_code=404, detail="security not in this tenant's master")
    if req.fact_type == "revenue_mix":
        fid = ingest_revenue_mix(
            conn,
            req.security_id,
            segment_label=req.segment_label,
            mix_pct=req.mix_pct,
            vouched=_vouched(req.estimate, req.mix_pct),
            tenant_id=tenant_id,  # purity: the caller's workspace
            source=req.source,
            source_ref=req.source_ref,
            event_date=req.event_date,
            note=req.note,
            ratified_by=user.email,  # the human ratify path — the signed-in user, never taken from the body
        )
        conn.commit()
        return RatifiedFactOut(fact_id=fid, fact_type=req.fact_type)
    if req.fact_type == "shares_outstanding":
        values: dict = {
            "shares": req.shares,
            # ADS-ratio derivation metadata from the annual-cover candidate (spec §10) — None/None on every 10-Q /
            # hand-authored confirm, so the scorer's 1:1 path is byte-identical for them.
            "ads_ratio": req.ads_ratio,
            "ads_ratio_status": req.ads_ratio_status,
            "ads_ratio_changes_on": req.ads_ratio_changes_on,
            "ads_ratio_read_on": req.ads_ratio_read_on,
            "count_basis_date": req.count_basis_date,
        }
        vouched = _vouched(req.estimate, req.shares)
    else:  # cash_burn
        values = {
            "cash_usd": req.cash_usd,
            "quarterly_burn_usd": req.quarterly_burn_usd,
            "currency": req.currency,  # the statement's ISO code (0208); None = not recorded
            "investments_usd": req.investments_usd,
            # the candidate's year-to-date pace (0209); None = not recorded
            "ytd_quarterly_burn_usd": req.ytd_quarterly_burn_usd,
            "ytd_burn_days": req.ytd_burn_days,
        }
        vouched = _vouched(req.estimate, req.quarterly_burn_usd)
    # END THE READ: the steward write owns its transaction and starts it after the company lock (only the master
    # read above ran on this one)
    conn.commit()
    try:
        out = steward.correct(
            conn,
            req.security_id,
            req.fact_type,
            values,
            source_ref=req.source_ref,
            event_date=req.event_date,
            note=req.note,
            source=req.source,  # the candidate's basis, preserved
            vouched=vouched,
            by=user.email,  # the signed-in steward, never taken from the body
        )
    except LookupError as exc:
        raise fail(404, PLATFORM_VALUE_NOT_FOUND, exc, user=user) from exc
    except PlatformValueConflict as exc:
        raise fail(409, PLATFORM_VALUE_SENTENCES[exc.kind], exc, user=user) from exc
    except PlatformValueInvalid as exc:
        raise fail(422, PLATFORM_VALUE_SENTENCES[exc.kind], exc, user=user) from exc
    except CompanyLockBusy as exc:
        raise fail(409, COMPANY_BUSY, exc, user=user) from exc
    assert out.fact_id is not None  # a correct always writes its fact
    return RatifiedFactOut(fact_id=out.fact_id, fact_type=req.fact_type)
