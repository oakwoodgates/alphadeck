"""The fund launch radar's display API (docs/FUND_RADAR.md §"What you see"): the tape of fund
filings, one card's matching launches as of a night, and the reversible add-to-ETFs pair.

Every GET derives on read from stored facts: no SEC request, no LLM, no ``calls/`` import. Attach
and detach are the user's reversible click (invariant 10) under the fixed-link rules
(``fund_conflicts``), so a fund lands only in the silent ETFs link. Only a steward's attach may
create a security master row.
"""

from __future__ import annotations

import threading
from datetime import date, timedelta
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Query

from app import workspace_caps
from app.auth import CurrentUser, require_user
from app.deps import get_conn, get_thesis_or_404, get_workspace
from app.errors import fail
from app.routers.radar import clear_exclusion
from app.routers.workbench import start_member_load
from app.schemas_api import (
    FundAttachOut,
    FundAttachRequest,
    FundFilingOut,
    FundLaunchCountsOut,
    FundLaunchesOut,
    FundMatchOut,
    FundNameHitOut,
    FundOut,
    FundStageOut,
    FundTapeCountsOut,
    RadarFundsOut,
    SecurityMatchOut,
)
from domain.enums import Authorship, InstrumentKind
from domain.market_time import market_today
from domain.scopes import DATA_TENANT_ID
from domain.text_types import AsofDate
from domain.thesis import (
    ETFS_LABEL,
    BasketMember,
    Thesis,
    fund_conflicts,
    silent_conflicts,
    with_silent_links,
)
from radar import fund_match, fund_repo, fund_stage
from radar.fund_cards import card_inputs
from repositories import thesis_repo
from securities import master

router = APIRouter(tags=["radar"])

# The fixed sentence a steward's attach answers when the fund lookup fails (docs/SECURITY.md §Errors).
ETF_RESOLVE_FAILED = "The fund could not be looked up. Try again."


def _resolve_fund(conn: psycopg.Connection, ticker: str, user: CurrentUser) -> SecurityMatchOut:
    """The steward's lookup-or-create of a fund's master row, marked ``instrument_kind='etf'``.

    A ticker already in the master is re-marked in place; one absent from SEC is created with ``cik=None``,
    named by OpenFIGI. Writes the shared master only, never a fact (invariant 3). A plain user is refused
    (403) before anything is read; a lookup failure answers 502 with ``ETF_RESOLVE_FAILED``.
    """
    if not user.is_super_admin:
        raise HTTPException(status_code=403, detail="Only the steward may add to the company list.")
    existing_id = master.ids_for_tickers(conn, [ticker], tenant_id=DATA_TENANT_ID).get(ticker)
    # End the read before calling out: only reads ran on this transaction, so the rollback loses nothing.
    conn.rollback()
    try:
        if existing_id is not None:
            master.mark_instrument_kind(
                conn, existing_id, InstrumentKind.ETF, tenant_id=DATA_TENANT_ID
            )
            sec = master.get(conn, existing_id, tenant_id=DATA_TENANT_ID)
        else:
            sec = master.resolve(
                conn,
                ticker,
                tenant_id=DATA_TENANT_ID,
                instrument_kind=InstrumentKind.ETF,
                allow_live=True,
                end_read_before_fetch=True,
            )
        conn.commit()
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001 — OpenFIGI/SEC unreachable -> a clear 502, never a 500
        conn.rollback()
        raise fail(502, ETF_RESOLVE_FAILED, exc, user=user) from exc
    if sec is None:  # defensive: the re-mark re-reads the row it just stamped
        raise HTTPException(status_code=404, detail="security not found after resolve")
    return SecurityMatchOut(
        security_id=sec.id,
        ticker=sec.ticker,
        name=sec.name,
        cik=sec.cik,
        instrument_kind=sec.instrument_kind,
    )


def _fund_ids(conn: psycopg.Connection, thesis: Thesis) -> set[UUID]:
    """The basket's ``security_id``s whose master row is a fund (``instrument_kind='etf'``), one batch read."""
    ids = {m.security_id for m in thesis.basket if m.security_id is not None}
    return {
        sid
        for sid, sec in master.get_many(conn, ids, tenant_id=DATA_TENANT_ID).items()
        if sec.instrument_kind == InstrumentKind.ETF
    }


def _stage_out(st: fund_stage.FundStage) -> FundStageOut:
    return FundStageOut(
        filed=st.filed,
        effective=st.effective,
        ticker=st.ticker,
        listed=st.listed,
        current=st.current,  # type: ignore[arg-type]
    )


def _match_out(
    card: fund_match.CardInput,
    cm: fund_match.CardMatch,
    *,
    in_etfs: bool = False,
    in_inbox: bool = False,
) -> FundMatchOut:
    th = cm.theme
    return FundMatchOut(
        thesis_id=UUID(card.thesis_id),
        thesis_name=card.name,
        tier=th.tier if th is not None else None,  # type: ignore[arg-type]
        signal_terms=list(th.signal) if th is not None else [],
        broad_terms=list(th.broad) if th is not None else [],
        name_hits=[
            FundNameHitOut(ticker=h.ticker, link=h.link, token=h.token, via=h.via)  # type: ignore[arg-type]
            for h in cm.names
        ],
        in_etfs=in_etfs,
        in_inbox=in_inbox,
    )


def _match_rank(m: FundMatchOut) -> tuple[int, str]:
    """A signal-tier theme match first, then broad, then name-only; ties by card name."""
    return ({"signal": 0, "broad": 1}.get(m.tier or "", 2), m.thesis_name)


def _filings(
    launches: list[fund_stage.FundLaunch],
    matches: dict[str, list[FundMatchOut]],
    *,
    in_etfs: set[str] | None = None,
    only_matched_funds: bool = False,
    activity: dict[str, date] | None = None,
) -> list[FundFilingOut]:
    """Group launches by the filing that first announced them (newest first). ``only_matched_funds`` keeps just
    the funds with a match (the per-card route). ``activity`` (fund key -> its newest in-window stage date) orders
    the filings by their newest activity instead of their filing date (the per-card route)."""
    by_acc: dict[str, list[fund_stage.FundLaunch]] = {}
    for lc in launches:
        by_acc.setdefault(lc.accession, []).append(lc)
    out: list[FundFilingOut] = []
    for acc, lcs in by_acc.items():
        funds = [
            FundOut(
                key=lc.key,
                series_id=lc.series_id,
                name=lc.name,
                stage=_stage_out(lc.stage),
                symbols=list(lc.symbols),
                matches=sorted(matches.get(lc.key, []), key=_match_rank),
                in_etfs=bool(in_etfs and any(s in in_etfs for s in lc.symbols)),
            )
            for lc in lcs
            if not only_matched_funds or matches.get(lc.key)
        ]
        if not funds:
            continue  # quiet: this card's list shows only filings with a matching fund
        first = lcs[0]
        out.append(
            FundFilingOut(
                accession=acc,
                form=first.form,
                trust=first.trust,
                public_date=first.public_date,
                url=first.source_ref,
                private_to_public=first.private_to_public,
                funds=funds,
            )
        )
    if activity is None:
        out.sort(key=lambda f: (f.public_date, f.accession), reverse=True)
        return out
    newest = {f.accession: max(activity.get(x.key, f.public_date) for x in f.funds) for f in out}
    out.sort(key=lambda f: (newest[f.accession], f.accession), reverse=True)
    return out


# --- the in-process cache -----------------------------------------------------------------------------
# Matching every card against every fund in the window is slow, so two small caches, both cleared by
# "something new happened", never by a clock: the loaded fund facts (keyed on the three fund tables'
# newest `recorded_at`) and the computed tape (keyed on those plus the cards' change marker: how
# many cards, the newest `updated_at`, the newest roster snapshot). A new market day changes the
# window, so it rides in the tape key. Single worker app (`assert_single_worker`), so in-process is
# the whole cache.

_CACHE_LOCK = threading.Lock()
_FACTS: dict[str, object] = {}
_TAPES: dict[tuple, tuple[object, tuple[list[FundFilingOut], FundTapeCountsOut]]] = {}
_MAX_TAPES = 16


def clear_cache() -> None:
    with _CACHE_LOCK:
        _FACTS.clear()
        _TAPES.clear()


def _facts_token(conn: psycopg.Connection) -> tuple:
    with conn.cursor() as cur:
        cur.execute("""SELECT (SELECT max(recorded_at) FROM fact_fund_filing) AS a,
                      (SELECT max(recorded_at) FROM fact_fund_series) AS b,
                      (SELECT max(recorded_at) FROM fact_fund_symbol) AS c""")
        r = cur.fetchone()
    return (r["a"], r["b"], r["c"])


def _cards_token(conn: psycopg.Connection, workspace: UUID) -> tuple:
    with conn.cursor() as cur:
        cur.execute(
            """SELECT (SELECT count(*) FROM thesis WHERE tenant_id = %s) AS n,
                      (SELECT max(updated_at) FROM thesis WHERE tenant_id = %s) AS u,
                      (SELECT max(taken_at) FROM basket_snapshot WHERE tenant_id = %s) AS s,
                      (SELECT count(*) FROM thesis_candidate WHERE tenant_id = %s) AS cn,
                      (SELECT max(updated_at) FROM thesis_candidate WHERE tenant_id = %s) AS cu""",
            (workspace, workspace, workspace, workspace, workspace),
        )
        r = cur.fetchone()
    return (r["n"], r["u"], r["s"], r["cn"], r["cu"])


def _inbox_index_for_workspace(
    conn: psycopg.Connection, workspace: UUID
) -> dict[UUID, tuple[set[str], set[str]]]:
    """Per-thesis ``(upper_tickers, lower_company_names)`` currently queued in Build Studio Inbox
    from Fund Launch Radar (``state IN ('inbox', 'unresolved')`` and ``'fund_radar'`` in
    ``discovery_sources``) so each matched fund row reflects live toggle state."""
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT thesis_id, ticker, company_name
            FROM thesis_candidate
            WHERE tenant_id = %s
              AND state IN ('inbox', 'unresolved')
              AND 'fund_radar' = ANY(discovery_sources)
            """,
            (workspace,),
        )
        out: dict[UUID, tuple[set[str], set[str]]] = {}
        for row in cur.fetchall():
            tickers, names = out.setdefault(row["thesis_id"], (set(), set()))
            t = (row.get("ticker") or "").strip().upper()
            if t:
                tickers.add(t)
            n = (row.get("company_name") or "").strip().lower()
            if n:
                names.add(n)
    return out


def _fund_is_in_inbox(
    launch: fund_stage.FundLaunch,
    inbox_entry: tuple[set[str], set[str]] | None,
) -> bool:
    if inbox_entry is None:
        return False
    tickers, names = inbox_entry
    if any(s.strip().upper() in tickers for s in launch.symbols):
        return True
    return launch.name.strip().lower() in names


def _facts(
    conn: psycopg.Connection,
) -> tuple[list[fund_repo.SeriesView], list[fund_repo.SymbolRow]]:
    """The stored fund facts (launch series only), from the cache while the fund tables are unchanged."""
    token = _facts_token(conn)
    with _CACHE_LOCK:
        if _FACTS.get("token") == token:
            return _FACTS["views"], _FACTS["symbols"]  # type: ignore[return-value]
    views = fund_repo.series_views(conn, launches_only=True)
    symbols = fund_repo.symbol_rows(conn)
    with _CACHE_LOCK:
        _FACTS.update(token=token, views=views, symbols=symbols)
    return views, symbols


def _tape(
    conn: psycopg.Connection, days: int, include_private: bool, *, workspace: UUID
) -> tuple[list[FundFilingOut], FundTapeCountsOut]:
    """The whole-window tape (every filing, matched or not) and its counts; the route trims to matched_only."""
    today = market_today()
    key = (workspace, today, days, include_private)
    token = (_facts_token(conn), _cards_token(conn, workspace))
    with _CACHE_LOCK:
        hit = _TAPES.get(key)
        if hit is not None and hit[0] == token:
            return hit[1]
    cutoff = today - timedelta(days=days)
    views, symbols = _facts(conn)
    launches = fund_stage.derive_launches(views, symbols)
    window = [lc for lc in launches if lc.public_date >= cutoff]
    held = [lc for lc in window if lc.private_to_public]
    shown = window if include_private else [lc for lc in window if not lc.private_to_public]

    theses = thesis_repo.list_all(conn, workspace=workspace)
    etfs_by_tid = {t.id: _etfs_symbols(conn, t) for t in theses}
    inbox_by_tid = _inbox_index_for_workspace(conn, workspace)

    matches: dict[str, list[FundMatchOut]] = {}
    for card in card_inputs(conn, theses):
        tid = UUID(card.thesis_id)
        card_etfs = etfs_by_tid.get(tid, set())
        card_inbox = inbox_by_tid.get(tid)
        for cm in fund_match.match_launches(shown, card, include_private=include_private):
            in_etfs = bool(
                card_etfs and any(s.strip().upper() in card_etfs for s in cm.launch.symbols)
            )
            in_inbox = _fund_is_in_inbox(cm.launch, card_inbox)
            matches.setdefault(cm.launch.key, []).append(
                _match_out(card, cm, in_etfs=in_etfs, in_inbox=in_inbox)
            )

    filings = _filings(shown, matches)
    matched_funds = sum(1 for lc in shown if matches.get(lc.key))
    counts = FundTapeCountsOut(
        filings=len(filings),
        funds=len(shown),
        matched_funds=matched_funds,
        unmatched_funds=len(shown) - matched_funds,
        private_held_back_funds=0 if include_private else len(held),
        private_held_back_filings=0 if include_private else len({lc.accession for lc in held}),
    )
    with _CACHE_LOCK:
        if len(_TAPES) >= _MAX_TAPES:
            _TAPES.pop(next(iter(_TAPES)))
        _TAPES[key] = (token, (filings, counts))
    return filings, counts


@router.get("/radar/funds", response_model=RadarFundsOut)
def fund_tape(
    days: int = Query(90, ge=1, le=730, description="window: public within the last N days"),
    include_private: bool = Query(
        False, description="also show old confidential filings SEC released (held back by default)"
    ),
    matched_only: bool = Query(
        True, description="keep only filings with a fund that fits a live card (counts stay whole)"
    ),
    conn: psycopg.Connection = Depends(get_conn),
    workspace: UUID = Depends(get_workspace),
) -> RadarFundsOut:
    """The fund launch tape: one row per FILING, newest first by public date, each with its funds (stage dates,
    symbols) and every live card each fund fits (theme read with its tier, name read with its token). The counts
    always cover the WHOLE window, so the UI can say "N more" (keep-it-visible); ``matched_only`` only trims the
    rows. Old confidential filings SEC released are held back (counted) unless ``include_private``. Display
    only: reads stored facts, derives on read, makes no request."""
    filings, counts = _tape(conn, days, include_private, workspace=workspace)
    if matched_only:
        filings = [f for f in filings if any(fund.matches for fund in f.funds)]
    return RadarFundsOut(
        filings=filings,
        counts=counts,
        window_days=days,
        include_private=include_private,
        matched_only=matched_only,
    )


def _etfs_symbols(conn: psycopg.Connection, thesis: Thesis) -> set[str]:
    """The upper-cased symbols of the card's ETFs-link rows (by the row's ticker and by its master ticker)."""
    rows = [m for m in thesis.basket if m.segment == ETFS_LABEL]
    syms = {m.ticker.strip().upper() for m in rows if m.ticker}
    sids = [m.security_id for m in rows if m.security_id]
    for t in master.tickers_for(conn, sids).values():
        if t:
            syms.add(t.strip().upper())
    return syms


@router.get("/theses/{thesis_id}/fund-launches", response_model=FundLaunchesOut)
def fund_launches(
    asof: AsofDate | None = Query(None, description="the night to read as of (default: today)"),
    days: int = Query(90, ge=1, le=730),
    thesis: Thesis = Depends(get_thesis_or_404),
    conn: psycopg.Connection = Depends(get_conn),
) -> FundLaunchesOut:
    """This card's matching fund launches as of a night (invariant #1, the public clock). A fund is in the window
    ``asof - days``..``asof`` when ANY of its stage dates (filed, effective, ticker, listed) falls inside it, each
    derived ONLY from facts public by ``asof`` (a later 485BPOS, or a symbol first seen after ``asof``, never
    shows). A ticker or listing counts as activity only when it is STRICTLY LATER than the night the fund's new-fund
    row was first stored (we never saw a symbol arrive for a fund we had only just learned about; recorded_at is used
    only to judge an observed arrival, never as a history gate). Filings are ordered by their newest in-window activity. Counted
    by FILING and by SPONSOR (not by fund), split by tier, plus name hits. ``in_etfs`` reads the card's basket as
    it stands now.
    Old confidential filings SEC released are left out. Display only: it never feeds the call."""
    return read_fund_launches(conn, thesis, asof or market_today(), days)


def read_fund_launches(
    conn: psycopg.Connection, thesis: Thesis, asof: date, days: int = 90
) -> FundLaunchesOut:
    """The pure reader behind ``GET /theses/{id}/fund-launches``. See the route for the rules."""
    views, symbols = fund_stage.visible_as_of(*_facts(conn), asof)
    cutoff = asof - timedelta(days=days)
    starts = fund_stage.symbol_starts(symbols)
    # a fund is in the window when ANY of its stage dates falls inside it (it gets its ticker months after its
    # filing); a ticker or listing is activity only if strictly later than the night the new-fund row was first stored
    activity: dict[str, date] = {}
    window: list[fund_stage.FundLaunch] = []
    for lc in fund_stage.derive_launches(views, symbols):
        if lc.private_to_public:
            continue  # quiet: an old confidential filing SEC released is not a launch
        inside = [
            d for d in fund_stage.activity_dates(lc.stage, lc.first_stored) if cutoff <= d <= asof
        ]
        if inside:
            activity[lc.key] = max(inside)
            window.append(lc)
    card = card_inputs(conn, [thesis])[0]
    card_etfs = _etfs_symbols(conn, thesis)
    card_inbox = (
        _inbox_index_for_workspace(conn, thesis.tenant_id).get(thesis.id)
        if thesis.tenant_id is not None
        else None
    )
    matches: dict[str, list[FundMatchOut]] = {}
    for cm in fund_match.match_launches(window, card):
        in_etfs_m = bool(
            card_etfs and any(s.strip().upper() in card_etfs for s in cm.launch.symbols)
        )
        in_inbox_m = _fund_is_in_inbox(cm.launch, card_inbox)
        matches.setdefault(cm.launch.key, []).append(
            _match_out(card, cm, in_etfs=in_etfs_m, in_inbox=in_inbox_m)
        )

    filings = _filings(
        window,
        matches,
        in_etfs=card_etfs,
        only_matched_funds=True,
        activity=activity,
    )

    def best_tier(f: FundFilingOut) -> str | None:
        tiers = {m.tier for fund in f.funds for m in fund.matches}
        return "signal" if "signal" in tiers else ("broad" if "broad" in tiers else None)

    counts = FundLaunchCountsOut(
        filings=len(filings),
        sponsors=len({f.trust for f in filings}),
        funds=sum(len(f.funds) for f in filings),
        signal_filings=sum(1 for f in filings if best_tier(f) == "signal"),
        broad_filings=sum(1 for f in filings if best_tier(f) == "broad"),
        name_filings=sum(
            1 for f in filings if any(m.name_hits for fund in f.funds for m in fund.matches)
        ),
    )
    return FundLaunchesOut(
        thesis_id=thesis.id,
        asof=asof,
        window_days=days,
        counts=counts,
        filings=filings,
        symbol_history_since=min(starts.values()) if starts else None,
    )


# The fixed answer when a plain user's attach names no fund in the company list (no symbol echoed back).
FUND_NOT_IN_MASTER = "This fund is not in the company list yet. A steward can add it."


def _listed_fund(conn: psycopg.Connection, symbol: str) -> SecurityMatchOut:
    """The data tenant's master row for ``symbol`` when it is already a fund, else 404 (a READ only: nothing is
    created and no row is re-marked; an equity row under that ticker is left exactly as it is)."""
    sid = master.ids_for_tickers(conn, [symbol], tenant_id=DATA_TENANT_ID).get(symbol)
    sec = master.get(conn, sid, tenant_id=DATA_TENANT_ID) if sid is not None else None
    if sec is None or sec.instrument_kind != InstrumentKind.ETF:
        raise HTTPException(status_code=404, detail=FUND_NOT_IN_MASTER)
    return SecurityMatchOut(
        security_id=sec.id,
        ticker=sec.ticker,
        name=sec.name,
        cik=sec.cik,
        instrument_kind=sec.instrument_kind,
    )


@router.post("/radar/funds/attach", response_model=FundAttachOut)
def fund_attach(
    req: FundAttachRequest,
    conn: psycopg.Connection = Depends(get_conn),
    workspace: UUID = Depends(get_workspace),
    user: CurrentUser = Depends(require_user),
) -> FundAttachOut:
    """Add a fund to a card's ETFs link — the operator's click (#10). For a plain user the symbol must already
    be a fund in the shared company list (a master row with ``instrument_kind='etf'``): anything else (an
    unknown symbol, or a row that is not a fund) answers 404 with a fixed message and writes nothing, because
    the security master is shared data only the steward adds to or alters. A steward's attach looks the symbol
    up or creates it, marked ``instrument_kind='etf'``. The symbol must be 1 to 12 letters, digits, dots or
    hyphens, starting with a letter or digit (422 otherwise). The member is built with role "ETF sleeve", segment
    ETFs, a model draft, signed off and no conviction, and the card is re-written whole from the stored copy, so
    nothing it carries (context roles, catalysts, kill criteria...) is wiped. The write goes through the card's
    fixed-link rules (``silent_conflicts`` / ``fund_conflicts``), so a fund can never land outside ETFs.
    An exclusion of the fund on this card is cleared.
    Idempotent: already in ETFs returns ``already`` and writes nothing, and starts nothing. A fund it ADDS has its
    data load started after the commit like any new name (``start_member_load``, V2 W7b): the fast-lane job
    (``ingest``) or the onboarding queue (``onboarding``), bounded by the global ingest cap and, for a plain user,
    one unit of today's ``price_pull`` allowance. The screen pulls no prices itself. Reversible via detach (#1).
    A fund that would raise the distinct companies on the workspace's live cards past its cap answers 409 with a
    sentence naming the count and the limit, and adds nothing (V2 W7c).
    """
    thesis = thesis_repo.get(conn, req.thesis_id, workspace=workspace)
    if thesis is None:
        raise HTTPException(status_code=404, detail="thesis not found")
    if user.is_super_admin:
        # the steward may add to the shared master: the lookup-or-create
        sec = _resolve_fund(conn, req.symbol, user)
    else:
        sec = _listed_fund(conn, req.symbol)
    if any(m.security_id == sec.security_id and m.segment == ETFS_LABEL for m in thesis.basket):
        return FundAttachOut(
            thesis_id=thesis.id, security_id=sec.security_id, ticker=sec.ticker, already=True
        )
    member = BasketMember(
        ticker=sec.ticker,
        role="ETF sleeve",
        security_id=sec.security_id,
        segment=ETFS_LABEL,
        conviction=None,
        authored_by=Authorship.SYSTEM_DRAFTED,
        signed_off=True,
    )
    updated = thesis.model_copy(
        update={
            "basket": [*thesis.basket, member],
            "segments": with_silent_links(thesis.segments),
        }
    )
    problems = [
        *silent_conflicts(updated.basket),
        *fund_conflicts(updated.basket, _fund_ids(conn, updated)),
    ]
    if problems:
        raise HTTPException(
            status_code=422,
            detail="; ".join(problems)
            + f" — {ETFS_LABEL} holds funds only, and every fund goes there.",
        )
    workspace_caps.check(
        conn,
        workspace,
        thesis_id=thesis.id,
        adding=workspace_caps.Adding.FUND,
        company_ids_after={m.security_id for m in updated.basket if m.security_id},
    )
    thesis_repo.upsert(conn, updated)
    clear_exclusion(conn, thesis, sec.security_id, workspace=workspace)
    conn.commit()
    ingest, onboarding = start_member_load(conn, user, thesis.id, {sec.security_id})
    return FundAttachOut(
        thesis_id=thesis.id,
        security_id=sec.security_id,
        ticker=sec.ticker,
        added=True,
        ingest=ingest,
        onboarding=onboarding,
    )


@router.post("/radar/funds/detach", response_model=FundAttachOut)
def fund_detach(
    req: FundAttachRequest,
    conn: psycopg.Connection = Depends(get_conn),
    workspace: UUID = Depends(get_workspace),
) -> FundAttachOut:
    """The attach inverse (#1): remove ONLY that fund's row from the card's ETFs link, returning to the prior
    state (prices and facts stay; a re-attach re-binds the same id). Not there is the idempotent no-op
    (``removed=False``)."""
    thesis = thesis_repo.get(conn, req.thesis_id, workspace=workspace)
    if thesis is None:
        raise HTTPException(status_code=404, detail="thesis not found")
    sym = req.symbol  # already stripped, uppercased and held to securities.symbols (else 422)
    sid = master.ids_for_tickers(conn, [sym], tenant_id=DATA_TENANT_ID).get(sym)
    if sid is None:
        return FundAttachOut(thesis_id=thesis.id, ticker=sym, removed=False)
    kept = [m for m in thesis.basket if not (m.security_id == sid and m.segment == ETFS_LABEL)]
    if len(kept) == len(thesis.basket):
        return FundAttachOut(thesis_id=thesis.id, security_id=sid, ticker=sym, removed=False)
    thesis_repo.upsert(conn, thesis.model_copy(update={"basket": kept}))
    conn.commit()
    return FundAttachOut(thesis_id=thesis.id, security_id=sid, ticker=sym, removed=True)


__all__ = ["router"]
