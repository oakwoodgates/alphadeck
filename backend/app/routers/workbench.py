"""The ``/workbench`` routes that outlived the old Workbench screen: the scored read, the company search, the
purity extract, the steward's fact confirm and flag explanation, and a card's onboarding queue and member-load
poll. ``start_member_load`` is the data-load lane every basket writer that adds companies shares."""

from __future__ import annotations

import logging
import math
from datetime import date, datetime
from typing import Annotated, Literal
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Query

from app import allowance, errors
from app.auth import CurrentUser, require_super_admin, require_user
from app.deps import (
    get_conn,
    get_llm_client,
    get_purity_client,
    get_thesis_or_404,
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
    ExtractedFactIn,
    FlagExplanationOut,
    IngestJobStatusOut,
    OnboardingReadoutOut,
    PromoteIngestRef,
    PromoteOnboardingRef,
    RatifiedFactOut,
    RatifyFactRequest,
    ScoredMemberOut,
    SecurityMatchOut,
    WorkbenchScored,
)
from db import ops_issue
from db.session import connect_job, name_session
from db.write_lock import CompanyLockBusy
from domain.extraction import ExtractionResult
from domain.market_time import serve_view
from domain.scopes import DATA_TENANT_ID
from domain.text_types import AsofDate, SearchQuery
from domain.thesis import BasketMember, Thesis
from ingest.edgar.client import EdgarClient
from ingest.edgar.extract import (
    extract_purity_for_security,
    extract_with_annual_fallback,
    from_predecessor,
    lineage_filer,
)
from ingest.prices.eod_loader import recent_distinct_bar_counts
from ingest.revenue_mix import ingest_revenue_mix
from llm.client import LLMClient
from llm.flag_explanation import explain_flag
from llm.purity_estimate import propose_purity
from pipeline import ingest_thesis as ingest_thesis_mod
from pipeline import onboarding
from platform_values import steward
from platform_values.market_cap import price_flag_reasons
from platform_values.stale import withhold_rows
from platform_values.steward import PlatformValueConflict, PlatformValueInvalid
from repositories import price_feed_repo, thesis_repo
from securities import cik_lineage, master
from securities.price_history_health import is_thin_history
from signals.base import PointInTimeData
from skips.kinds import MEMBER_LOAD_NOT_STARTED
from workbench import ingest_jobs
from workbench.scoring import score_member, score_thesis, scored_bounds

_log = logging.getLogger("alphadeck.workbench")

router = APIRouter(prefix="/workbench", tags=["workbench"])

# The fixed sentences a caught failure answers (docs/SECURITY.md §Errors). ``app.errors.fail`` adds
# a reference id and logs the exception under it; a steward also sees the underlying error.
SEC_FILINGS_UNREADABLE = "The company's filings could not be read from SEC. Try again."
COMPANY_BUSY = (
    "Another ingest is writing this company's facts right now. Try the pull again in a moment."
)
# Why a fast lane went to the queue: ``Settings.ingest_jobs_max_running`` loads were already running.
INGEST_AT_CAPACITY = "too many data loads are running right now, so their history loads outside the nightly window instead"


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


def _price_flags(
    conn: psycopg.Connection,
    pit: PointInTimeData,
    security_ids: list[UUID],
    view: tuple[datetime | None, Literal["record", "public"]],
) -> dict[UUID, str]:
    """Why each company's price readings are flagged on the scored view (``price_flag_reasons``, reusing ``pit``'s
    price and split reads)."""
    known_at, clock = view
    return price_flag_reasons(conn, security_ids, pit.asof, known_at=known_at, clock=clock, pit=pit)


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
    # the dashboards' price-reaching data flags: they withhold the cap on screen, as on every dashboard
    flags = _price_flags(conn, pit, list(basket), view)
    scored = score_thesis(pit, thesis, runway_na=runway_na, withhold=held, price_flags=flags)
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
    flag = _price_flags(conn, pit, [sid], view).get(sid)
    scored = score_member(
        pit, member, runway_applies=runway_applies, withhold=held, price_flag=flag
    )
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


# The fixed 404 a plain user's fetch answers for a company on none of their cards.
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
    """Own cards only: a plain user's fetch names a company on one of their own saved cards, else
    404 with ``NOT_ON_YOUR_CARDS`` before any fetch or count. A steward may fetch any company."""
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
    # a successor issuer's lineage (its current CIK first); the extractor reads a predecessor's
    # filings only while the company has no periodic filing of its own, and then offers every value
    # as a flag
    lineage = cik_lineage.lineage(
        cik, cik_lineage.predecessor_ciks(conn, [security_id]).get(security_id, ())
    )
    # End the read before calling out: only reads ran on this transaction since the gate's and the
    # allowance's commits, so the rollback loses nothing, and no request sits idle in a transaction
    # across the network.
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
                continue  # quiet: only purity gets a model estimate; the other facts stay as read
            prop = propose_purity(purity_llm, thesis.narrative, c)
            if prop is not None:
                c.value = prop.pct
                c.estimate_source = "llm_proposed"
                c.note = (
                    f"LLM-PROPOSED purity (UNVERIFIED — confirm or override): {prop.reason} "
                    f"[on-thesis segment: {prop.segment}]. Model estimate from the located segment passage; not checked against the figures."
                )
    return result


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
    """The member-load job: the cron's per-thesis ingest unit, scoped to the new members, on
    the job's own connection. Facts only, no call record. With ``tenant_id``, marks the onboarding
    queue (fail-open).

    Returns the summary the poll serves. Raises ``IngestJobError`` when any name errored or was held
    by another writer; what succeeded is already committed."""
    own = connect_job()  # the job's own timeouts (Settings.job_*), never the request's idle limit
    # the per-company write lock: `ingest_thesis` takes each company's lock on THIS connection, so a
    # concurrent nightly (or another job) never interleaves with it on the same company; the name is what
    # such a writer reports as the holder while it waits
    name_session(own, "alphadeck-writer:workbench-ingest")
    try:
        results = ingest_thesis_mod.ingest_thesis(own, thesis_id, only_security_ids=ids)
        ingest_thesis_mod.print_skips(results)
        ops_issue.report_filings(s for r in results for s in r.ingest_skips)
        if tenant_id is not None:
            try:
                onboarding.mark_from_results(own, results, tenant_id=tenant_id, security_ids=ids)
            except Exception:  # noqa: BLE001 — bookkeeping never fails the fetch it records
                own.rollback()  # quiet: the names stay queued, and the staged job loads them
                _log.warning(
                    "member load: could not mark the fast lane's onboarding rows for thesis %s — the staged "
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
    # names another writer (the nightly pass, another job) held past the bounded wait: this job did
    # not run their legs. Not an error of the name — the holder is writing those very facts — but
    # the job did not finish its scope, so it says so on the poll (a visible failed job), naming who
    # held them.
    busy = list({r.security_id: r for r in results if r.lock_busy and not r.error}.values())
    if errored or busy:
        ok = summary["members"] - len(errored) - len(busy)
        parts = []
        raw: str | None = None
        if errored:
            # the error contract: a plain user sees each failed ticker with its legs in plain words;
            # the raw per-leg exception text is logged under a reference and shown to a steward only
            # (``IngestJobError``)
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
    """Kick (or queue, see ``ingest_jobs.start_ingest_job``) the background ingest for a write's
    newly added members. The kick never fails the committed write: a fault is logged and
    reported, ``None`` comes back, and the nightly remains the backstop. ``IngestCapReached`` is re-raised for the
    caller."""
    try:
        return ingest_jobs.start_ingest_job(
            thesis_id,
            new_ids,
            lambda ids: _run_member_ingest(thesis_id, ids, tenant_id=tenant_id),
        )
    except ingest_jobs.IngestCapReached:
        raise  # the caller sends the names to the onboarding queue
    except Exception as exc:  # noqa: BLE001 — fail the kick, never the committed write
        _log.exception(
            "member load: could not kick the new-member ingest for thesis %s (%d new members) — "
            "the nightly cron will pick them up",
            thesis_id,
            len(new_ids),
        )
        ops_issue.report(MEMBER_LOAD_NOT_STARTED, message=type(exc).__name__)
        return None


# Why a plain user's fast lane went to the queue: today's allowance of new names loaded at once (the ``price_pull``
# key, ``Settings.allowance_price_pull_per_day``) could not cover them. The ``reason`` of the write's onboarding ref.
FAST_LANE_ALLOWANCE_SPENT = (
    "today's limit on loading new names at once is used up — their history loads outside the nightly "
    "window instead"
)

# The load was due at once and could not be started (``PromoteOnboardingRef.not_started``).
LOAD_NOT_STARTED = (
    "the load of their prices and filings could not be started; they load in the background or with the "
    "next nightly run"
)


def start_member_load(
    conn: psycopg.Connection,
    user: CurrentUser,
    thesis_id: UUID,
    new_ids: set[UUID],
) -> tuple[PromoteIngestRef | None, PromoteOnboardingRef | None]:
    """Start the data load for the companies a committed write just added to a card: the one lane
    every basket writer that adds companies uses. Returns the fast-lane job or the onboarding queue,
    never both; ``(None, None)`` when nothing was added. A load that could not be started is the
    onboarding ref with ``not_started``. Never raises over the load.
    """
    ingest_ref: PromoteIngestRef | None = None
    onboarding_ref: PromoteOnboardingRef | None = None
    if not new_ids:
        return ingest_ref, onboarding_ref
    # The lane: new names no other live basket holds are cold and are queued for the staged
    # onboarding job; at most `Settings.onboard_fast_lane_max` of them, outside the nightly window,
    # ingest at once in the background (the fast lane). A queue fault never costs the write or its
    # names.
    plan = _plan_lane(conn, thesis_id, DATA_TENANT_ID, new_ids)
    # The global ingest cap: with `Settings.ingest_jobs_max_running` ingests running, no new one
    # starts (each holds a connection); the names wait for the onboarding job and the nightly.
    # Checked before the allowance.
    if plan.fast and not ingest_jobs.has_room(thesis_id):
        plan = onboarding.PromotePlan(plan.cold, False, INGEST_AT_CAPACITY)
    # Bounded: a plain user's fast lane loads every new name at once, so it spends one
    # `price_pull` unit per name; when today's allowance cannot cover them all, it takes none and the names wait
    # for the staged onboarding job (cold ones are already queued by the plan) and the nightly. The write itself
    # never fails over the allowance. A steward is not counted.
    if plan.fast and not (
        allowance.exempt(user) or allowance.consume(conn, user.id, "price_pull", n=len(new_ids))
    ):
        plan = onboarding.PromotePlan(plan.cold, False, FAST_LANE_ALLOWANCE_SPENT)
    not_started = False
    if plan.fast:
        try:
            job = _kick_member_ingest(thesis_id, new_ids, tenant_id=DATA_TENANT_ID)
        except ingest_jobs.IngestCapReached:  # quiet: the reply says the names wait, and why
            job = None
            plan = onboarding.PromotePlan(plan.cold, False, INGEST_AT_CAPACITY)
        if job is not None:
            ingest_ref = PromoteIngestRef(job_id=job.job_id, new_members=len(new_ids))
        elif plan.fast:
            not_started = True
            plan = onboarding.PromotePlan(plan.cold, False, LOAD_NOT_STARTED)
    if not plan.fast:
        onboarding_ref = PromoteOnboardingRef(
            queued=len(plan.cold),
            new_members=len(new_ids),
            reason=plan.reason or "",
            not_started=not_started,
        )
    return ingest_ref, onboarding_ref


def _plan_lane(
    conn: psycopg.Connection, thesis_id: UUID, tenant_id: UUID, new_ids: set[UUID]
) -> onboarding.PromotePlan:
    """X1 — ``pipeline.onboarding.plan_promote``, committed; FAIL-OPEN toward the fast lane (the pre-X1 kick of
    every new name): the spine is already committed and a write never fails over its data fetch.
    """
    try:
        plan = onboarding.plan_promote(conn, new_ids, tenant_id=tenant_id, thesis_id=thesis_id)
        conn.commit()
        return plan
    except Exception:  # noqa: BLE001  # quiet: every new name is loaded now instead of queued
        conn.rollback()
        _log.exception(
            "member load: the onboarding queue could not be written for thesis %s — kicking the "
            "fast-lane ingest for all %d new names",
            thesis_id,
            len(new_ids),
        )
        return onboarding.PromotePlan(frozenset(), True)


@router.get("/theses/{thesis_id}/onboarding", response_model=OnboardingReadoutOut)
def get_thesis_onboarding(
    conn: psycopg.Connection = Depends(get_conn),
    thesis: Thesis = Depends(get_thesis_or_404),
) -> OnboardingReadoutOut:
    """The staged onboarding queue SCOPED to this thesis's members: after a write whose cold names were queued
    (its ``onboarding`` ref), counts per status, the pending names, the latest done ones, the nightly window the
    job yields to. Read-only. A member with no queue row (its history was already loaded), or one loaded long ago
    for ANOTHER thesis, is absent — the counts describe the names this thesis is still waiting on and the ones its
    own writes queued."""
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
    """POLL a new-member ingest job (``start_member_load``, kicked when a write added members; its ``ingest``
    ref names the job). ``queued`` = waiting behind this thesis's running ingest; ``done`` → the summary of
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


def _job_error(job: ingest_jobs.IngestJob, user: CurrentUser) -> str | None:
    """The ``error`` a job's poll answers: as stored, or (when the job logged a failure under a reference) the
    error contract's text for this caller: the sentence and the reference, plus the detail for a steward.
    """
    if job.error is None or job.error_ref is None:
        return job.error
    return errors.message(
        job.error, job.error_ref, job.error_detail or "", steward=user.is_super_admin
    )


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
