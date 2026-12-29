"""The SPAC Radar API (the nightly leg: docs/FEED_LOOP.md): the pull-only tape read +
the two reversible act-on writes. Read-time state derive (radar/state.py) — the DB stores facts
only. No LLM anywhere on this surface (#3); no ``calls/`` import (the radar is structurally
outside the call path)."""

from __future__ import annotations

from typing import Literal
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Query
from psycopg.types.json import Json

from app import workspace_caps
from app.auth import CurrentUser, require_user
from app.deps import get_conn, get_workspace
from app.routers.workbench import start_member_load
from app.schemas_api import (
    IpoEventOut,
    IpoMatchOut,
    IpoTapeCountsOut,
    RadarInboxOut,
    RadarInboxRequest,
    RadarIposOut,
    RadarLifecycleAlertOut,
    RadarLifecycleOut,
    RadarSpacOut,
    SpacAttachOut,
    SpacAttachRequest,
    SpacEventOut,
    SpacMatchOut,
)
from domain.enums import Authorship
from domain.links import source_url
from domain.scopes import DATA_TENANT_ID
from domain.thesis import BasketMember, Thesis
from radar import ipos as ipos_radar
from radar import lifecycle as lifecycle_radar
from radar import repo
from radar.state import StateEvent, deal_state
from repositories import candidate_repo, thesis_repo
from repositories.candidate_repo import CandidateUpsert
from securities import master

router = APIRouter(prefix="/radar", tags=["radar"])

_INBOX_SPEC: dict[str, tuple[int, Literal["2A", "2B", "3A"], str, str]] = {
    "spac": (2, "2A", "SPAC DA", "spac_radar"),
    "ipo": (2, "2B", "New IPO", "ipo_radar"),
    "fund": (3, "3A", "Fund Launch", "fund_radar"),
}


_RADAR_DISCOVERY_SOURCES: frozenset[str] = frozenset(spec[3] for spec in _INBOX_SPEC.values())


def _inbox_map_for_workspace(
    conn: psycopg.Connection, workspace: UUID, *, discovery_source: str | None = None
) -> tuple[dict[UUID, list[UUID]], dict[str, list[UUID]]]:
    """Return ``(by_security_id, by_lower_company_name)`` mapping to thesis_ids currently holding
    a candidate in ``state IN ('inbox', 'unresolved')`` in ``workspace``.

    When ``discovery_source`` is supplied (e.g. ``'spac_radar'`` or ``'ipo_radar'``), only rows
    carrying that Radar source in ``discovery_sources`` are returned so Discovery/Gardener-only
    candidates are never mislabeled as queued from that Radar tab. ``by_lower_company_name``
    indexes unresolved (``security_id IS NULL``) rows so pre-master candidates still match."""
    with conn.cursor() as cur:
        if discovery_source is not None:
            cur.execute(
                """
                SELECT thesis_id, security_id, company_name
                FROM thesis_candidate
                WHERE tenant_id = %s
                  AND state IN ('inbox', 'unresolved')
                  AND %s = ANY(discovery_sources)
                """,
                (workspace, discovery_source),
            )
        else:
            cur.execute(
                """
                SELECT thesis_id, security_id, company_name
                FROM thesis_candidate
                WHERE tenant_id = %s
                  AND state IN ('inbox', 'unresolved')
                """,
                (workspace,),
            )
        by_sid: dict[UUID, list[UUID]] = {}
        by_name: dict[str, list[UUID]] = {}
        for row in cur.fetchall():
            tid = row["thesis_id"]
            sid = row["security_id"]
            if sid is not None:
                lst = by_sid.setdefault(sid, [])
                if tid not in lst:
                    lst.append(tid)
            else:
                cname = (row.get("company_name") or "").strip().lower()
                if cname:
                    nlst = by_name.setdefault(cname, [])
                    if tid not in nlst:
                        nlst.append(tid)
    return by_sid, by_name


@router.get("/spac", response_model=RadarSpacOut)
def spac_tape(
    days: int = Query(90, ge=1, le=365, description="tape window (filed within the last N days)"),
    limit: int = Query(200, ge=1, le=1000),
    conn: psycopg.Connection = Depends(get_conn),
    workspace: UUID = Depends(get_workspace),
) -> RadarSpacOut:
    """The SPAC Radar tape: blank-check transition filings (latest version per accession) newest
    first, each with its CIK's read-time deal state (derived over the FULL stored history, not just
    the window), the canonical master join (ticker), per-thesis term-set matches (#10
    recommendations), and which theses already hold the name (the reversible added-toggle)."""
    rows = repo.list_events(conn, days=days, limit=limit)
    ciks = sorted({r["cik"] for r in rows})
    history = repo.events_for_ciks(conn, ciks)
    by_cik: dict[str, list[StateEvent]] = {}
    for h in history:
        by_cik.setdefault(h["cik"], []).append(
            StateEvent(
                filed=h["filed"],
                form=h["form"],
                items=tuple(h["items"]) if h["items"] else None,
                accession=h["accession"],
            )
        )
    state_by_cik = {c: deal_state(evs) for c, evs in by_cik.items()}

    match_rows = repo.latest_matches(conn, [r["accession"] for r in rows], tenant_id=workspace)
    theses = thesis_repo.list_all(conn, workspace=workspace)
    thesis_name = {t.id: t.name for t in theses}
    holders_by_sid: dict[UUID, list[UUID]] = {}
    for t in theses:
        for m in t.basket:
            if m.security_id is not None:
                holders_by_sid.setdefault(m.security_id, []).append(t.id)
    matches_by_accession: dict[str, list[SpacMatchOut]] = {}
    for mr in match_rows:
        name = thesis_name.get(mr["thesis_id"])
        if name is None:  # archived/deleted thesis — a stale match never renders a ghost badge
            continue  # quiet: a match to an archived or deleted card gets no badge
        matches_by_accession.setdefault(mr["accession"], []).append(
            SpacMatchOut(
                thesis_id=mr["thesis_id"],
                thesis_name=name,
                signal_terms=mr["matched_signal"] or [],
                broad_terms=mr["matched_broad"] or [],
                truncated=mr["truncated"],
            )
        )
    missing_ciks = sorted({r["cik"] for r in rows if r["security_id"] is None and r.get("cik")})
    resolved_sid_by_cik = (
        master.ids_for_ciks(conn, missing_ciks, tenant_id=DATA_TENANT_ID) if missing_ciks else {}
    )
    resolved_sids = [r["security_id"] or resolved_sid_by_cik.get(r["cik"]) for r in rows]
    ticker_by_sid = repo.tickers_for(conn, [sid for sid in resolved_sids if sid is not None])
    inbox_by_sid, inbox_by_name = _inbox_map_for_workspace(
        conn, workspace, discovery_source="spac_radar"
    )

    events = [
        SpacEventOut(
            cik=r["cik"],
            ticker=ticker_by_sid.get(sid) if sid else None,
            company_name=r["company_name"],
            security_id=sid,
            form=r["form"],
            items=r["items"],
            filed=r["filed"],
            accession=r["accession"],
            url=r["source_ref"],
            deal_state=state_by_cik.get(r["cik"], "searching"),
            in_basket_of=holders_by_sid.get(sid, []) if sid else [],
            in_inbox_of=list(
                dict.fromkeys(
                    [
                        *(inbox_by_sid.get(sid, []) if sid else []),
                        *inbox_by_name.get((r["company_name"] or "").strip().lower(), []),
                    ]
                )
            ),
            matches=sorted(
                matches_by_accession.get(r["accession"], []),
                key=lambda m: (-len(m.signal_terms), -len(m.broad_terms), m.thesis_name),
            ),
        )
        for r, sid in zip(rows, resolved_sids, strict=True)
    ]
    return RadarSpacOut(
        events=events,
        window_days=days,
        shells_known=len(repo.known_shell_ciks(conn)),
    )


def _resolve_attach_target(
    conn: psycopg.Connection, req: SpacAttachRequest, *, workspace: UUID
) -> tuple[Thesis, UUID, str]:
    """Shared attach/detach resolution: the thesis (404), the canonical master id (422 when the
    CIK has no master row), and its ticker (422 when unlisted — not directly investable here)."""
    thesis = thesis_repo.get(conn, req.thesis_id, workspace=workspace)
    if thesis is None:
        raise HTTPException(status_code=404, detail="thesis not found")
    cik10 = req.cik.zfill(10)
    sid = master.ids_for_ciks(conn, [cik10]).get(cik10)
    if sid is None:
        raise HTTPException(
            status_code=422,
            detail="CIK has no security-master row — add it via the Workbench name search",
        )
    ticker = repo.tickers_for(conn, [sid]).get(sid)
    if not ticker:
        raise HTTPException(
            status_code=422,
            detail="no listed ticker on the master row — not directly investable from the radar",
        )
    return thesis, sid, ticker


def clear_exclusion(
    conn: psycopg.Connection, thesis: Thesis, security_id: UUID, *, workspace: UUID
) -> None:
    """Drop a name's exclusion from the card a radar attach adds it to; every other exclusion stays. Writes nothing
    when it has none. The caller owns the transaction."""
    kept = [e for e in thesis.exclusions if e.security_id != security_id]
    if len(kept) != len(thesis.exclusions):
        thesis_repo.set_exclusions(conn, thesis.id, kept, tenant_id=workspace)


@router.post("/spac/attach", response_model=SpacAttachOut)
def spac_attach(
    req: SpacAttachRequest,
    conn: psycopg.Connection = Depends(get_conn),
    workspace: UUID = Depends(get_workspace),
    user: CurrentUser = Depends(require_user),
) -> SpacAttachOut:
    """Add a radar name to a thesis basket — the operator's click, so ``operator_set`` (#10: the
    radar recommended, the operator decided). The member lands uncharacterized (role "—", no
    segment — the finalize rail characterizes it, item F), with ``surfaced_terms`` frozen from
    the stored term matches (factual provenance, never client-supplied). An exclusion of the name on this
    card is cleared, as Build Studio's accept does. Idempotent:
    already-in-basket returns ``already`` and writes nothing. A company it ADDS has its data load started after
    the commit exactly as any basket write's new name does (``start_member_load``): the fast-lane job or the
    onboarding queue, carried in ``ingest`` / ``onboarding``. Reversible via detach (#1). A company that would
    raise the distinct companies on the workspace's live cards past its cap answers 409 with a sentence naming the
    count and the limit, and adds nothing (V2 W7c)."""
    thesis, sid, ticker = _resolve_attach_target(conn, req, workspace=workspace)
    if any(m.security_id == sid for m in thesis.basket):
        return SpacAttachOut(thesis_id=thesis.id, security_id=sid, ticker=ticker, already=True)
    surfaced = repo.matched_terms_for(
        conn, req.cik.zfill(10), thesis.id, tenant_id=thesis.tenant_id
    )
    member = BasketMember(
        ticker=ticker,
        role="—",
        security_id=sid,
        surfaced_terms=surfaced,
        authored_by=Authorship.OPERATOR_SET,
    )
    updated = thesis.model_copy(update={"basket": [*thesis.basket, member]})
    workspace_caps.check(
        conn,
        workspace,
        thesis_id=thesis.id,
        adding=workspace_caps.Adding.COMPANY,
        company_ids_after={m.security_id for m in updated.basket if m.security_id},
    )
    thesis_repo.upsert(conn, updated)
    clear_exclusion(conn, thesis, sid, workspace=workspace)
    # Keep Build Studio's durable thesis_candidate table in sync with Radar attach clicks.
    sec = master.get_many(conn, [sid], tenant_id=DATA_TENANT_ID).get(sid)
    candidate_repo.upsert_candidates(
        conn,
        thesis.id,
        workspace,
        [
            CandidateUpsert(
                security_id=sid,
                ticker=ticker,
                company_name=(sec.name if sec is not None and sec.name else ticker),
                state="voting",
                triage_tier=2,
                discovery_sources=["spac_radar"],
                matched_terms=surfaced,
                evidence_json={"badges": ["SPAC DA"]},
                seen_by_user=True,
            )
        ],
    )
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE thesis_candidate
            SET state = 'voting', seen_by_user = true, updated_at = now()
            WHERE thesis_id = %s AND tenant_id = %s AND security_id = %s AND state <> 'voting'
            """,
            (thesis.id, workspace, sid),
        )
    conn.commit()
    ingest, onboarding = start_member_load(conn, user, thesis.id, {sid})
    return SpacAttachOut(
        thesis_id=thesis.id,
        security_id=sid,
        ticker=ticker,
        added=True,
        ingest=ingest,
        onboarding=onboarding,
    )


@router.post("/spac/detach", response_model=SpacAttachOut)
def spac_detach(
    req: SpacAttachRequest,
    conn: psycopg.Connection = Depends(get_conn),
    workspace: UUID = Depends(get_workspace),
) -> SpacAttachOut:
    """The attach inverse (#1 reversibility): remove the name from the basket, returning to the
    prior state — facts/prices stay bitemporal, a re-attach re-binds the same id. Not-in-basket
    is the idempotent no-op (``removed=False``)."""
    thesis, sid, ticker = _resolve_attach_target(conn, req, workspace=workspace)
    kept = [m for m in thesis.basket if m.security_id != sid]
    if len(kept) == len(thesis.basket):
        return SpacAttachOut(thesis_id=thesis.id, security_id=sid, ticker=ticker, removed=False)
    thesis_repo.upsert(conn, thesis.model_copy(update={"basket": kept}))
    # Mirror detach onto Build Studio's durable candidate row (reversible: back to Inbox).
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE thesis_candidate
            SET state = 'inbox', seen_by_user = true, updated_at = now()
            WHERE thesis_id = %s
              AND tenant_id = %s
              AND security_id = %s
              AND state IN ('voting', 'silent')
            """,
            (thesis.id, workspace, sid),
        )
    conn.commit()
    return SpacAttachOut(thesis_id=thesis.id, security_id=sid, ticker=ticker, removed=True)


def _resolve_inbox_security(
    conn: psycopg.Connection, req: RadarInboxRequest
) -> tuple[UUID | None, str | None, str]:
    """Read-only lookup of the canonical master row for a Radar -> Build Studio inbox write.

    Never creates or mutates ``security_master`` (shared DATA scope). A filing with no ticker yet
    resolves to ``security_id=None`` and lands as ``state='unresolved'`` in Build Studio until bound
    (invariant 11)."""
    company = req.company_name.strip()
    if not company:
        raise HTTPException(status_code=422, detail="company_name must not be blank")
    sid: UUID | None = None
    if req.security_id is not None:
        sec = master.get(conn, req.security_id, tenant_id=DATA_TENANT_ID)
        if sec is None:
            raise HTTPException(status_code=422, detail="security_id not found in security master")
        sid = sec.id
        return sid, sec.ticker or req.ticker, sec.name or company
    if req.cik:
        cik10 = req.cik.zfill(10)
        sid = master.ids_for_ciks(conn, [cik10], tenant_id=DATA_TENANT_ID).get(cik10)
    if sid is None and req.ticker:
        sid = master.ids_for_tickers(conn, [req.ticker], tenant_id=DATA_TENANT_ID).get(req.ticker)
    if sid is not None:
        sec = master.get(conn, sid, tenant_id=DATA_TENANT_ID)
        if sec is not None:
            return sid, sec.ticker or req.ticker, sec.name or company
    return None, req.ticker, company


def _find_existing_inbox_candidate(
    conn: psycopg.Connection,
    thesis_id: UUID,
    workspace: UUID,
    sid: UUID | None,
    ticker: str | None,
    company_name: str,
) -> dict | None:
    with conn.cursor() as cur:
        if sid is not None:
            cur.execute(
                """
                SELECT id, security_id, state, triage_tier, discovery_sources, evidence_json
                FROM thesis_candidate
                WHERE thesis_id = %s AND tenant_id = %s AND security_id = %s
                LIMIT 1
                """,
                (thesis_id, workspace, sid),
            )
        else:
            cur.execute(
                """
                SELECT id, security_id, state, triage_tier, discovery_sources, evidence_json
                FROM thesis_candidate
                WHERE thesis_id = %s
                  AND tenant_id = %s
                  AND security_id IS NULL
                  AND lower(coalesce(ticker, '')) = lower(%s)
                  AND lower(company_name) = lower(%s)
                ORDER BY first_seen_at ASC
                LIMIT 1
                """,
                (thesis_id, workspace, ticker or "", company_name.strip()),
            )
        return cur.fetchone()


@router.post("/send-to-inbox", response_model=RadarInboxOut)
def radar_send_to_inbox(
    req: RadarInboxRequest,
    conn: psycopg.Connection = Depends(get_conn),
    workspace: UUID = Depends(get_workspace),
) -> RadarInboxOut:
    """Queue a matched Radar row (SPAC DA, Fund Launch, or New IPO) into a card's Build Studio Inbox
    without mutating the live basket (Invariant #10: operator-clicked; WB#1: reversible via
    ``POST /radar/remove-from-inbox``). Foreign workspace ``thesis_id`` answers 404."""
    thesis = thesis_repo.get(conn, req.thesis_id, workspace=workspace)
    if thesis is None:
        raise HTTPException(status_code=404, detail="thesis not found")

    triage_tier, tier_label, badge, discovery_source = _INBOX_SPEC[req.source]
    sid, resolved_ticker, resolved_name = _resolve_inbox_security(conn, req)
    existing = _find_existing_inbox_candidate(
        conn, thesis.id, workspace, sid, resolved_ticker, resolved_name
    )

    sig_terms = sorted({t.strip() for t in req.signal_terms if t.strip()})
    brd_terms = sorted({t.strip() for t in req.broad_terms if t.strip()})
    all_terms = sorted(set([*sig_terms, *brd_terms]))

    # If the row already exists and is already in inbox/unresolved from this source, or already in a
    # human-decided state (voting/silent/excluded/retired), never clobber human decisions.
    if existing is not None:
        existing_sources = set(existing.get("discovery_sources") or [])
        if existing["state"] in candidate_repo.HUMAN_STATES or (
            existing["state"] in ("inbox", "unresolved") and discovery_source in existing_sources
        ):
            return RadarInboxOut(
                thesis_id=thesis.id,
                candidate_id=existing["id"],
                security_id=existing["security_id"],
                state=existing["state"],
                tier=tier_label,
                badge=badge,
                added=False,
                already=True,
                removed=False,
            )

    sample_filings: list[dict[str, str | None]] = []
    if req.accession or req.url:
        sample_filings.append(
            {
                "form": req.form,
                "filed": req.filed.isoformat() if req.filed is not None else None,
                "accession": req.accession,
                "url": req.url,
            }
        )

    existing_badges: list[str] = []
    existing_sample_filings: list[dict[str, str | None]] = []
    if existing is not None and isinstance(existing.get("evidence_json"), dict):
        raw_badges = existing["evidence_json"].get("badges")
        if isinstance(raw_badges, list):
            existing_badges = [b for b in raw_badges if isinstance(b, str)]
        raw_sf = existing["evidence_json"].get("sample_filings")
        if isinstance(raw_sf, list):
            existing_sample_filings = [sf for sf in raw_sf if isinstance(sf, dict)]
    merged_badges = list(dict.fromkeys([*existing_badges, badge]))
    merged_sample_filings: list[dict[str, str | None]] = list(existing_sample_filings)
    seen_sf = {(sf.get("accession"), sf.get("url")) for sf in merged_sample_filings}
    for sf in sample_filings:
        key = (sf.get("accession"), sf.get("url"))
        if key not in seen_sf:
            seen_sf.add(key)
            merged_sample_filings.append(sf)
    effective_tier = (
        min(int(existing["triage_tier"]), triage_tier)
        if existing is not None and existing.get("triage_tier") is not None
        else triage_tier
    )

    evidence: dict = {
        "badges": merged_badges,
        "radar_tier": tier_label,
        "matched_signal_terms": sig_terms,
        "matched_broad_terms": brd_terms,
    }
    if merged_sample_filings:
        evidence["sample_filings"] = merged_sample_filings
    if req.url:
        evidence["source_ref"] = req.url
    if req.accession:
        evidence["accession"] = req.accession

    (cand,) = candidate_repo.upsert_candidates(
        conn,
        thesis.id,
        workspace,
        [
            CandidateUpsert(
                security_id=sid,
                ticker=resolved_ticker,
                company_name=resolved_name,
                state="inbox",
                triage_tier=effective_tier,
                discovery_sources=[discovery_source],
                matched_terms=all_terms,
                latest_filing_date=req.filed,
                latest_form=req.form,
                evidence_json=evidence,
                seen_by_user=False,
            )
        ],
    )
    conn.commit()
    return RadarInboxOut(
        thesis_id=thesis.id,
        candidate_id=cand.id,
        security_id=cand.security_id,
        state=cand.state,
        tier=tier_label,
        badge=badge,
        added=True,
        already=False,
        removed=False,
    )


@router.post("/remove-from-inbox", response_model=RadarInboxOut)
def radar_remove_from_inbox(
    req: RadarInboxRequest,
    conn: psycopg.Connection = Depends(get_conn),
    workspace: UUID = Depends(get_workspace),
) -> RadarInboxOut:
    """Reversible inverse of ``POST /radar/send-to-inbox`` (WB#1): removes ONLY this Radar source's
    provenance when the candidate still sits in ``inbox`` or ``unresolved``. Never touches live
    basket or human-decided states, never deletes a candidate that did not originate from this Radar
    source, and strips only this source/badge (keeping the row alive) when other sources (such as
    ``discovery_v2`` or ``gardener``) remain."""
    thesis = thesis_repo.get(conn, req.thesis_id, workspace=workspace)
    if thesis is None:
        raise HTTPException(status_code=404, detail="thesis not found")

    _, tier_label, badge, discovery_source = _INBOX_SPEC[req.source]
    sid, resolved_ticker, resolved_name = _resolve_inbox_security(conn, req)
    existing = _find_existing_inbox_candidate(
        conn, thesis.id, workspace, sid, resolved_ticker, resolved_name
    )
    if existing is None and sid is not None:
        # Fallback for a candidate queued before security_master gained a row (security_id IS NULL):
        # matches the unresolved inbox entry that spac_tape's by_name lookup still surfaces.
        existing = _find_existing_inbox_candidate(
            conn, thesis.id, workspace, None, req.ticker, req.company_name
        ) or _find_existing_inbox_candidate(
            conn, thesis.id, workspace, None, None, req.company_name
        )
    existing_sources = list(existing.get("discovery_sources") or []) if existing else []
    if (
        existing is None
        or existing["state"] not in ("inbox", "unresolved")
        or discovery_source not in existing_sources
    ):
        return RadarInboxOut(
            thesis_id=thesis.id,
            candidate_id=existing["id"] if existing else None,
            security_id=existing["security_id"] if existing else sid,
            state=existing["state"] if existing else None,
            tier=tier_label,
            badge=badge,
            added=False,
            already=False,
            removed=False,
        )

    remaining_sources = [s for s in existing_sources if s != discovery_source]
    if not remaining_sources:
        with conn.cursor() as cur:
            cur.execute(
                """
                DELETE FROM thesis_candidate
                WHERE id = %s
                  AND thesis_id = %s
                  AND tenant_id = %s
                  AND state IN ('inbox', 'unresolved')
                """,
                (existing["id"], thesis.id, workspace),
            )
    else:
        ev = dict(existing.get("evidence_json") or {})
        raw_badges = ev.get("badges")
        if isinstance(raw_badges, list):
            kept_badges = [b for b in raw_badges if b != badge]
            if kept_badges:
                ev["badges"] = kept_badges
            else:
                ev.pop("badges", None)
        if not any(s in _RADAR_DISCOVERY_SOURCES for s in remaining_sources):
            ev.pop("radar_tier", None)
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE thesis_candidate
                SET discovery_sources = %s,
                    evidence_json = %s,
                    updated_at = now()
                WHERE id = %s
                  AND thesis_id = %s
                  AND tenant_id = %s
                  AND state IN ('inbox', 'unresolved')
                """,
                (remaining_sources, Json(ev), existing["id"], thesis.id, workspace),
            )
    conn.commit()
    return RadarInboxOut(
        thesis_id=thesis.id,
        candidate_id=existing["id"],
        security_id=existing["security_id"],
        state=existing["state"],
        tier=tier_label,
        badge=badge,
        added=False,
        already=False,
        removed=True,
    )


@router.get("/ipos", response_model=RadarIposOut)
def ipo_tape(
    days: int = Query(90, ge=1, le=365, description="tape window (filed within the last N days)"),
    matched_only: bool = Query(
        True, description="keep only IPOs matching at least one live card (counts stay whole)"
    ),
    limit: int = Query(200, ge=1, le=1000),
    conn: psycopg.Connection = Depends(get_conn),
    workspace: UUID = Depends(get_workspace),
) -> RadarIposOut:
    """New IPOs tape: stored S-1 / S-1/A / F-1 / F-1/A filings in the window with secondary-offering
    suppression (excludes issuers with a prior 10-K / 20-F / 10-Q) and blank-check/ETF exclusion,
    matched deterministically against the caller workspace's live cards. ZERO live SEC calls."""
    theses = thesis_repo.list_all(conn, workspace=workspace)
    holders_by_sid: dict[UUID, list[UUID]] = {}
    for t in theses:
        for m in t.basket:
            if m.security_id is not None:
                lst = holders_by_sid.setdefault(m.security_id, [])
                if t.id not in lst:
                    lst.append(t.id)

    inbox_by_sid, _ = _inbox_map_for_workspace(conn, workspace, discovery_source="ipo_radar")
    res = ipos_radar.read_new_ipos(conn, theses, days=days, matched_only=matched_only, limit=limit)
    rows = res.rows

    events = [
        IpoEventOut(
            security_id=r.security_id,
            cik=r.cik,
            ticker=r.ticker,
            company_name=r.company_name,
            sector=r.sector,
            form=r.form,
            filed=r.filed,
            accession=r.accession,
            url=source_url(r.source_ref, r.cik),
            snippet=r.snippet,
            in_basket_of=holders_by_sid.get(r.security_id, []),
            in_inbox_of=inbox_by_sid.get(r.security_id, []),
            matches=[
                IpoMatchOut(
                    thesis_id=m.thesis_id,
                    thesis_name=m.thesis_name,
                    signal_terms=list(m.signal_terms),
                    broad_terms=list(m.broad_terms),
                )
                for m in r.matches
            ],
        )
        for r in rows
    ]
    return RadarIposOut(
        events=events,
        counts=IpoTapeCountsOut(
            total=res.total,
            matched=res.matched,
            signal_matched=res.signal_matched,
            unmatched=res.unmatched,
        ),
        window_days=days,
        matched_only=matched_only,
    )


@router.get("/lifecycle", response_model=RadarLifecycleOut)
def lifecycle_alerts(
    days: int = Query(90, ge=1, le=730, description="alert lookback window in days"),
    conn: psycopg.Connection = Depends(get_conn),
    workspace: UUID = Depends(get_workspace),
) -> RadarLifecycleOut:
    """Cross-card roll-up of Thesis Gardener lifecycle alerts (Form 25 delisting, 8-K bankruptcy /
    merger close, Form 15 deregistration, 10-K mention drops) across all live cards in the caller's
    workspace. Display-only, ZERO live SEC calls."""
    theses = thesis_repo.list_all(conn, workspace=workspace)
    rollup = lifecycle_radar.read_lifecycle_alerts(conn, theses, workspace=workspace, days=days)
    alerts = [
        RadarLifecycleAlertOut(
            thesis_id=a.thesis_id,
            thesis_name=a.thesis_name,
            security_id=a.security_id,
            ticker=a.ticker,
            company_name=a.company_name,
            segment=a.segment,
            event_kind=a.event_kind,
            severity=a.severity,
            form=a.form,
            accession=a.accession,
            detected_date=a.detected_date,
            summary=a.summary,
            url=source_url(a.source_ref, a.cik) if a.source_ref else None,
            build_path=f"/thesis/{a.thesis_id}?tab=build",
        )
        for a in rollup.alerts
    ]
    return RadarLifecycleOut(
        alerts=alerts,
        counts_by_kind=rollup.counts_by_kind,
        total=len(alerts),
        window_days=days,
    )
