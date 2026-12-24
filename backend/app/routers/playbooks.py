"""Umbrella Playbooks REST API (`/playbooks`): lightweight, display-only many-to-many grouping of
sibling thesis cards in capital-rotation order (Invariant #4 — never feeds `calls/`).

Every route is mounted behind `require_user` in `app/main.py` and strictly scoped to the caller's
workspace (`get_workspace`); foreign workspace playbook IDs always answer 404.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from statistics import median
from typing import Annotated, Literal
from uuid import UUID

import psycopg
from annotated_types import MaxLen
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app.deps import get_conn, get_workspace
from app.routers.theses import read_call
from domain.enums import BusinessType, Grade, InstrumentKind, State, Verdict
from domain.market_time import market_clock, market_today, serve_view
from domain.scopes import DATA_TENANT_ID
from domain.text_types import AsofDate, Line, Narrative, Prose
from domain.thesis import ETFS_LABEL, Thesis, is_silent
from repositories import (
    calls_repo,
    candidate_repo,
    playbook_repo,
    thesis_catalyst_repo,
    thesis_repo,
)
from securities import master
from signals.base import PointInTimeData

router = APIRouter(prefix="/playbooks", tags=["playbooks"])

_BARS_1W = 5
_BARS_1M = 21
_PRICE_LOOKBACK_DAYS = 120


# ---------------------------------------------------------------------------------------------------------
# Request models (100% bounded via domain.text_types & MaxLen)
# ---------------------------------------------------------------------------------------------------------


class PlaybookCardIn(BaseModel):
    thesis_id: UUID
    position: int | None = Field(default=None, ge=0, le=500)
    role_note: Prose | None = None


class PlaybookCreateRequest(BaseModel):
    name: Line
    narrative: Narrative = ""
    cards: Annotated[list[PlaybookCardIn], MaxLen(100)] = Field(default_factory=list)


class PlaybookUpdateRequest(BaseModel):
    name: Line | None = None
    narrative: Narrative | None = None
    cards: Annotated[list[PlaybookCardIn], MaxLen(100)] | None = None


# ---------------------------------------------------------------------------------------------------------
# Response models
# ---------------------------------------------------------------------------------------------------------


class PlaybookCardSummaryOut(BaseModel):
    thesis_id: UUID
    name: str
    state: State = State.INCUBATING
    verdict: Verdict = Verdict.WATCHING
    grade: Grade | None = None
    position: int = 0
    role_note: str | None = None
    voting_count: int = 0
    silent_count: int = 0
    etf_count: int = 0
    # members matched to no company in the company list: in none of the counts above and in no return
    unmatched_count: int = 0
    inbox_count: int = 0
    inbox_unseen_count: int = 0
    return_1w: float | None = None
    return_1m: float | None = None
    # the voting members each median leaves out: no stored price now or that far back
    unpriced_1w_count: int = 0
    unpriced_1m_count: int = 0
    armed_count: int = 0
    archived: bool = False


class PlaybookListItemOut(BaseModel):
    id: UUID
    name: str
    narrative: str = ""
    archived: bool = False
    created_at: datetime
    updated_at: datetime
    total_inbox_count: int = 0
    total_unseen_inbox: int = 0
    cards: list[PlaybookCardSummaryOut] = Field(default_factory=list)


class PlaybookCompanyCardBadgeOut(BaseModel):
    thesis_id: UUID
    thesis_name: str
    segment: str | None = None
    silent: bool = False


class PlaybookUniverseCompanyOut(BaseModel):
    security_id: UUID
    ticker: str
    name: str = ""
    sector: str | None = None
    business_type: BusinessType | None = None
    instrument_kind: InstrumentKind | None = None
    latest_price: float | None = None
    return_1w: float | None = None
    return_1m: float | None = None
    confirmed_purity_pct: float | None = None
    cards: list[PlaybookCompanyCardBadgeOut] = Field(default_factory=list)


class PlaybookEtfSleeveOut(BaseModel):
    security_id: UUID
    ticker: str
    name: str = ""
    latest_price: float | None = None
    return_1w: float | None = None
    return_1m: float | None = None
    cards: list[PlaybookCompanyCardBadgeOut] = Field(default_factory=list)


class PlaybookCatalystOut(BaseModel):
    catalyst_id: UUID
    thesis_id: UUID
    thesis_name: str
    label: str
    kind: str
    when_date: date | None = None
    when_label: str | None = None
    counts: bool = False
    grade: Literal["core", "flip"] | None = None


class PlaybookLeftOutOut(BaseModel):
    """A card's member that is in neither the universe nor the ETF sleeves: it is matched to no company in
    the company list, so nothing can be read for it."""

    thesis_id: UUID
    thesis_name: str
    ticker: str


class PlaybookDetailOut(BaseModel):
    id: UUID
    name: str
    narrative: str = ""
    archived: bool = False
    asof: date
    created_at: datetime
    updated_at: datetime
    total_inbox_count: int = 0
    total_unseen_inbox: int = 0
    cards: list[PlaybookCardSummaryOut] = Field(default_factory=list)
    universe: list[PlaybookUniverseCompanyOut] = Field(default_factory=list)
    etf_sleeves: list[PlaybookEtfSleeveOut] = Field(default_factory=list)
    catalysts: list[PlaybookCatalystOut] = Field(default_factory=list)
    left_out: list[PlaybookLeftOutOut] = Field(default_factory=list)


# ---------------------------------------------------------------------------------------------------------
# Batched return & purity helpers (display-only)
# ---------------------------------------------------------------------------------------------------------


def _batch_trailing_returns(
    conn: psycopg.Connection, security_ids: Sequence[UUID], asof: date
) -> dict[UUID, dict[str, float | None]]:
    """Compute latest close, 1W (~5 trading bars), and 1M (~21 trading bars) % returns from shared DATA.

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

    out: dict[UUID, dict[str, float | None]] = {}
    for sid in ids:
        bars = [b for b in pit.price_history(sid) if b.get("close") is not None]
        if not bars:
            continue  # quiet: the row shows no price, and its card's unpriced counts include it
        closes = [float(b["close"]) for b in bars]
        c0 = closes[-1]
        c_1w = closes[-(_BARS_1W + 1)] if len(closes) >= _BARS_1W + 1 else None
        c_1m = closes[-(_BARS_1M + 1)] if len(closes) >= _BARS_1M + 1 else None
        ret_1w = round(((c0 / c_1w) - 1.0) * 100.0, 2) if (c0 and c_1w and c_1w > 0) else None
        ret_1m = round(((c0 / c_1m) - 1.0) * 100.0, 2) if (c0 and c_1m and c_1m > 0) else None
        out[sid] = {"latest_price": c0, "return_1w": ret_1w, "return_1m": ret_1m}
    return out


def _batch_workspace_purity(
    conn: psycopg.Connection, workspace: UUID, security_ids: Sequence[UUID], asof: date
) -> dict[UUID, float]:
    """Read confirmed workspace purity % per security as-of ``asof``, gated by ``serve_view(asof)``."""
    ids = list(dict.fromkeys(security_ids))
    if not ids:
        return {}
    known_at, clock = serve_view(asof)
    pit = PointInTimeData(
        conn,
        asof=asof,
        known_at=known_at,
        clock=clock,
        workspace=workspace,
        basket=ids,
    )
    best: dict[UUID, float] = {}
    for sid in ids:
        facts = pit.revenue_mix_facts(sid)
        if facts:
            best[sid] = max(float(f["mix_pct"]) for f in facts)
    return best


def _median_return(
    sids: Sequence[UUID], returns_map: dict[UUID, dict[str, float | None]], key: str
) -> float | None:
    vals = [
        returns_map[sid][key]
        for sid in dict.fromkeys(sids)
        if sid in returns_map and returns_map[sid].get(key) is not None
    ]
    if not vals:
        return None
    return round(float(median(vals)), 2)


def _unpriced_count(
    sids: Sequence[UUID], returns_map: dict[UUID, dict[str, float | None]], key: str
) -> int:
    """How many of ``sids`` ``_median_return`` leaves out for ``key``."""
    return sum(1 for sid in dict.fromkeys(sids) if returns_map.get(sid, {}).get(key) is None)


@dataclass(frozen=True)
class _MemberCounts:
    """One card's members, each company once; ``unmatched`` is the tickers bound to no company."""

    voting: list[UUID]
    silent: int
    etfs: int
    unmatched: list[str]


def _card_member_counts(thesis: Thesis) -> _MemberCounts:
    unmatched: dict[str, None] = {}
    voting_sids: list[UUID] = []
    silent_sids: set[UUID] = set()
    etf_sids: set[UUID] = set()
    for m in thesis.basket:
        if m.security_id is None:
            unmatched[m.ticker] = None
            continue  # quiet: counted in ``unmatched``
        if is_silent(m):
            silent_sids.add(m.security_id)
            if m.segment == ETFS_LABEL:
                etf_sids.add(m.security_id)
        else:
            if m.security_id not in voting_sids:
                voting_sids.append(m.security_id)
    return _MemberCounts(voting_sids, len(silent_sids), len(etf_sids), list(unmatched))


def _build_playbook_detail(
    conn: psycopg.Connection,
    workspace: UUID,
    pb: playbook_repo.Playbook,
    *,
    asof: date,
) -> PlaybookDetailOut:
    tids = [pc.thesis_id for pc in pb.cards]
    theses_map = {
        t.id: t
        for t in thesis_repo.list_all(conn, workspace=workspace, include_archived=True)
        if t.id in set(tids)
    }
    inbox_total = candidate_repo.inbox_counts_for_workspace(conn, workspace, unseen_only=False)
    inbox_unseen = candidate_repo.inbox_counts_for_workspace(conn, workspace, unseen_only=True)

    all_sids: list[UUID] = []
    for tid in tids:
        t = theses_map.get(tid)
        if t is None:
            continue  # quiet: deleting a card removes its playbook row, so every card is found
        for m in t.basket:
            if m.security_id is not None and m.security_id not in all_sids:
                all_sids.append(m.security_id)

    returns_map = _batch_trailing_returns(conn, all_sids, asof)
    purity_map = _batch_workspace_purity(conn, workspace, all_sids, asof)
    ident_map = master.identity_for(conn, all_sids, tenant_id=DATA_TENANT_ID) if all_sids else {}
    secs_map = master.get_many(conn, all_sids, tenant_id=DATA_TENANT_ID) if all_sids else {}

    mclock = market_clock()
    cards_out: list[PlaybookCardSummaryOut] = []
    company_badges: dict[UUID, list[PlaybookCompanyCardBadgeOut]] = {}
    etf_badges: dict[UUID, list[PlaybookCompanyCardBadgeOut]] = {}
    catalysts_out: list[PlaybookCatalystOut] = []
    left_out: list[PlaybookLeftOutOut] = []
    total_inbox = 0
    total_unseen = 0

    for pc in pb.cards:
        t = theses_map.get(pc.thesis_id)
        if t is None:
            continue  # quiet: a playbook only holds this workspace's cards, all loaded above
        live_call = read_call(conn, t, asof, mclock=mclock)
        members = _card_member_counts(t)
        left_out.extend(
            PlaybookLeftOutOut(thesis_id=t.id, thesis_name=t.name, ticker=ticker)
            for ticker in members.unmatched
        )
        card_inbox = inbox_total.get(t.id, 0)
        card_unseen = inbox_unseen.get(t.id, 0)
        total_inbox += card_inbox
        total_unseen += card_unseen

        cards_out.append(
            PlaybookCardSummaryOut(
                thesis_id=t.id,
                name=t.name,
                state=live_call.state,
                verdict=live_call.verdict,
                grade=live_call.entry_grade or live_call.conviction_grade,
                position=pc.position,
                role_note=pc.role_note,
                voting_count=len(members.voting),
                silent_count=members.silent,
                etf_count=members.etfs,
                unmatched_count=len(members.unmatched),
                inbox_count=card_inbox,
                inbox_unseen_count=card_unseen,
                return_1w=_median_return(members.voting, returns_map, "return_1w"),
                return_1m=_median_return(members.voting, returns_map, "return_1m"),
                unpriced_1w_count=_unpriced_count(members.voting, returns_map, "return_1w"),
                unpriced_1m_count=_unpriced_count(members.voting, returns_map, "return_1m"),
                armed_count=len(live_call.armed_members),
                archived=t.archived_at is not None,
            )
        )

        # Gather deduped companies and ETF sleeves across sibling cards.
        seen_in_card: set[tuple[UUID, str | None]] = set()
        for m in t.basket:
            sid = m.security_id
            if sid is None:
                continue  # quiet: named in ``left_out``
            key = (sid, m.segment)
            if key in seen_in_card:
                continue  # quiet: the same company in the same link already has its badge
            seen_in_card.add(key)
            sec = secs_map.get(sid)
            badge = PlaybookCompanyCardBadgeOut(
                thesis_id=t.id,
                thesis_name=t.name,
                segment=m.segment,
                silent=is_silent(m),
            )
            if m.segment == ETFS_LABEL or (
                sec is not None and sec.instrument_kind is InstrumentKind.ETF
            ):
                etf_badges.setdefault(sid, []).append(badge)
            else:
                company_badges.setdefault(sid, []).append(badge)

        # Combined Catalyst Calendar
        counting_by_entry = {r["entry_id"]: r for r in thesis_catalyst_repo.current(conn, t.id)}
        for cat in t.catalysts:
            crow = counting_by_entry.get(cat.id)
            catalysts_out.append(
                PlaybookCatalystOut(
                    catalyst_id=cat.id,
                    thesis_id=t.id,
                    thesis_name=t.name,
                    label=cat.label,
                    kind=cat.kind,
                    when_date=cat.when_date,
                    when_label=cat.when_label,
                    counts=bool(crow["counts"]) if crow is not None else False,
                    grade=crow["grade"] if crow is not None else None,
                )
            )

    universe: list[PlaybookUniverseCompanyOut] = []
    for sid, badges in company_badges.items():
        sec = secs_map.get(sid)
        ident = ident_map.get(sid, {})
        rm = returns_map.get(sid, {})
        universe.append(
            PlaybookUniverseCompanyOut(
                security_id=sid,
                ticker=(sec.ticker if sec and sec.ticker else ""),
                name=(sec.name if sec and sec.name else ""),
                sector=ident.get("sector") if isinstance(ident.get("sector"), str) else None,
                business_type=ident.get("business_type"),  # type: ignore[arg-type]
                instrument_kind=sec.instrument_kind if sec is not None else None,
                latest_price=rm.get("latest_price"),
                return_1w=rm.get("return_1w"),
                return_1m=rm.get("return_1m"),
                confirmed_purity_pct=purity_map.get(sid),
                cards=badges,
            )
        )
    universe.sort(key=lambda u: (-len(u.cards), u.ticker))

    etf_sleeves: list[PlaybookEtfSleeveOut] = []
    for sid, badges in etf_badges.items():
        sec = secs_map.get(sid)
        rm = returns_map.get(sid, {})
        etf_sleeves.append(
            PlaybookEtfSleeveOut(
                security_id=sid,
                ticker=(sec.ticker if sec and sec.ticker else ""),
                name=(sec.name if sec and sec.name else ""),
                latest_price=rm.get("latest_price"),
                return_1w=rm.get("return_1w"),
                return_1m=rm.get("return_1m"),
                cards=badges,
            )
        )
    etf_sleeves.sort(key=lambda e: (-len(e.cards), e.ticker))

    catalysts_out.sort(
        key=lambda c: (c.when_date is None, c.when_date or date.max, c.thesis_name.lower(), c.label)
    )

    return PlaybookDetailOut(
        id=pb.id,
        name=pb.name,
        narrative=pb.narrative,
        archived=pb.archived_at is not None,
        asof=asof,
        created_at=pb.created_at,
        updated_at=pb.updated_at,
        total_inbox_count=total_inbox,
        total_unseen_inbox=total_unseen,
        cards=cards_out,
        universe=universe,
        etf_sleeves=etf_sleeves,
        catalysts=catalysts_out,
        left_out=left_out,
    )


# ---------------------------------------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------------------------------------


@router.get("", response_model=list[PlaybookListItemOut])
def list_playbooks(
    include_archived: bool = Query(False, description="include archived playbooks"),
    asof: AsofDate | None = Query(
        None,
        description="as-of date for card call state and 1M return (defaults to current market date)",
    ),
    conn: psycopg.Connection = Depends(get_conn),
    workspace: UUID = Depends(get_workspace),
) -> list[PlaybookListItemOut]:
    """List workspace playbooks with sibling card summaries."""
    effective_asof = asof or market_today()
    pbs = playbook_repo.list_playbooks(conn, workspace, include_archived=include_archived)
    if not pbs:
        return []

    all_tids = list(dict.fromkeys(pc.thesis_id for pb in pbs for pc in pb.cards))
    theses_map = {
        t.id: t
        for t in thesis_repo.list_all(conn, workspace=workspace, include_archived=True)
        if t.id in set(all_tids)
    }
    recorded = calls_repo.in_effect_for(conn, all_tids, effective_asof) if all_tids else {}
    inbox_total = candidate_repo.inbox_counts_for_workspace(conn, workspace, unseen_only=False)
    inbox_unseen = candidate_repo.inbox_counts_for_workspace(conn, workspace, unseen_only=True)

    all_voting_sids: list[UUID] = []
    card_stats: dict[UUID, _MemberCounts] = {}
    for tid, t in theses_map.items():
        stats = _card_member_counts(t)
        card_stats[tid] = stats
        all_voting_sids.extend(stats.voting)

    returns_map = _batch_trailing_returns(conn, all_voting_sids, effective_asof)

    out: list[PlaybookListItemOut] = []
    for pb in pbs:
        cards_out: list[PlaybookCardSummaryOut] = []
        tot_inbox = 0
        tot_unseen = 0
        for pc in pb.cards:
            t = theses_map.get(pc.thesis_id)
            if t is None:
                continue  # quiet: the list loads archived cards too, so every playbook card is found
            rec = recorded.get(t.id)
            members = card_stats[t.id]
            c_inbox = inbox_total.get(t.id, 0)
            c_unseen = inbox_unseen.get(t.id, 0)
            tot_inbox += c_inbox
            tot_unseen += c_unseen
            cards_out.append(
                PlaybookCardSummaryOut(
                    thesis_id=t.id,
                    name=t.name,
                    state=rec.card.state if rec is not None else State.INCUBATING,
                    verdict=rec.card.verdict if rec is not None else Verdict.WATCHING,
                    grade=(
                        (rec.card.entry_grade or rec.card.conviction_grade)
                        if rec is not None
                        else None
                    ),
                    position=pc.position,
                    role_note=pc.role_note,
                    voting_count=len(members.voting),
                    silent_count=members.silent,
                    etf_count=members.etfs,
                    unmatched_count=len(members.unmatched),
                    inbox_count=c_inbox,
                    inbox_unseen_count=c_unseen,
                    return_1w=_median_return(members.voting, returns_map, "return_1w"),
                    return_1m=_median_return(members.voting, returns_map, "return_1m"),
                    unpriced_1w_count=_unpriced_count(members.voting, returns_map, "return_1w"),
                    unpriced_1m_count=_unpriced_count(members.voting, returns_map, "return_1m"),
                    armed_count=len(rec.card.armed_members) if rec is not None else 0,
                    archived=t.archived_at is not None,
                )
            )
        out.append(
            PlaybookListItemOut(
                id=pb.id,
                name=pb.name,
                narrative=pb.narrative,
                archived=pb.archived_at is not None,
                created_at=pb.created_at,
                updated_at=pb.updated_at,
                total_inbox_count=tot_inbox,
                total_unseen_inbox=tot_unseen,
                cards=cards_out,
            )
        )
    return out


@router.post("", response_model=PlaybookDetailOut)
def create_playbook(
    req: PlaybookCreateRequest,
    conn: psycopg.Connection = Depends(get_conn),
    workspace: UUID = Depends(get_workspace),
) -> PlaybookDetailOut:
    """Create a new Umbrella Playbook in the caller's workspace."""
    try:
        pb = playbook_repo.create_playbook(
            conn,
            workspace,
            name=req.name,
            narrative=req.narrative,
            cards=[
                playbook_repo.PlaybookCardInput(
                    thesis_id=c.thesis_id,
                    position=c.position,
                    role_note=c.role_note,
                )
                for c in req.cards
            ],
        )
    except LookupError as exc:
        conn.rollback()
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        conn.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    conn.commit()
    return _build_playbook_detail(conn, workspace, pb, asof=market_today())


@router.get("/{playbook_id}", response_model=PlaybookDetailOut)
def get_playbook_detail(
    playbook_id: UUID,
    asof: AsofDate | None = Query(
        None, description="as-of date for live calls and returns (defaults to current market date)"
    ),
    conn: psycopg.Connection = Depends(get_conn),
    workspace: UUID = Depends(get_workspace),
) -> PlaybookDetailOut:
    """Full Roll-Up View for one Umbrella Playbook (404 across workspaces)."""
    pb = playbook_repo.get_playbook(conn, playbook_id, workspace)
    if pb is None:
        raise HTTPException(status_code=404, detail="playbook not found")
    return _build_playbook_detail(conn, workspace, pb, asof=asof or market_today())


@router.put("/{playbook_id}", response_model=PlaybookDetailOut)
def update_playbook(
    playbook_id: UUID,
    req: PlaybookUpdateRequest,
    conn: psycopg.Connection = Depends(get_conn),
    workspace: UUID = Depends(get_workspace),
) -> PlaybookDetailOut:
    """Update a playbook's name, narrative, and/or ordered sibling cards."""
    try:
        pb = playbook_repo.update_playbook(
            conn,
            playbook_id,
            workspace,
            name=req.name,
            narrative=req.narrative,
        )
        if pb is None:
            raise HTTPException(status_code=404, detail="playbook not found")
        if req.cards is not None:
            pb = playbook_repo.set_playbook_cards(
                conn,
                playbook_id,
                workspace,
                [
                    playbook_repo.PlaybookCardInput(
                        thesis_id=c.thesis_id,
                        position=c.position,
                        role_note=c.role_note,
                    )
                    for c in req.cards
                ],
            )
    except HTTPException:
        conn.rollback()
        raise
    except LookupError as exc:
        conn.rollback()
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        conn.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    conn.commit()
    return _build_playbook_detail(conn, workspace, pb, asof=market_today())


@router.post("/{playbook_id}/archive", response_model=PlaybookDetailOut)
def archive_playbook(
    playbook_id: UUID,
    conn: psycopg.Connection = Depends(get_conn),
    workspace: UUID = Depends(get_workspace),
) -> PlaybookDetailOut:
    pb = playbook_repo.archive_playbook(conn, playbook_id, workspace, archived=True)
    if pb is None:
        raise HTTPException(status_code=404, detail="playbook not found")
    conn.commit()
    return _build_playbook_detail(conn, workspace, pb, asof=market_today())


@router.post("/{playbook_id}/unarchive", response_model=PlaybookDetailOut)
def unarchive_playbook(
    playbook_id: UUID,
    conn: psycopg.Connection = Depends(get_conn),
    workspace: UUID = Depends(get_workspace),
) -> PlaybookDetailOut:
    pb = playbook_repo.archive_playbook(conn, playbook_id, workspace, archived=False)
    if pb is None:
        raise HTTPException(status_code=404, detail="playbook not found")
    conn.commit()
    return _build_playbook_detail(conn, workspace, pb, asof=market_today())
