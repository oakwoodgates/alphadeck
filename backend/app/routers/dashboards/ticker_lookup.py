"""The Ticker Lookup dashboard's API (``docs/dashboards/ticker-lookup.md``): what the platform holds about ONE company
at the as-of. Two GETs: ``/resolve?t=`` turns a typed ticker into a ``security_id`` (the master's exact ticker, else
a former ticker on request), and ``/{security_id}?asof=`` returns the whole page. It READS the master identity, the
counted cards with their rosters as of the as-of (``dashboards/baskets.py``), the ``calls`` log rows of the cards the
company sits on, the company's readings through the same point-in-time view the Cockpit builds
(``baskets.per_company``: the request's one ``serve_view(asof)`` pair is threaded into every read), its filings
(the shared reader, ``dashboards/filings.py``) and the operator's decision log, then hands them to the pure compute
in ``dashboards/ticker_lookup.py``. The page is computed once per (company, clock, as-of) in the shared dashboard
cache (``dashboards/cache.py``, ``docs/DASHBOARDS.md`` rule 7); the filings window toggle is the page's. Its wire
models live here, not in ``app/schemas_api.py`` (rule 8). Display only: SELECTs and point-in-time reads, no write,
no LLM, no ``call_for_thesis``.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Mapping
from dataclasses import asdict, dataclass, replace
from datetime import date, datetime, timedelta
from typing import Annotated, Any, Literal
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Query
from psycopg.types.json import Json
from pydantic import BaseModel, ConfigDict, ValidationError

from app.auth import CurrentUser, require_user
from app.deps import get_conn, get_workspace
from app.routers.platform_values import UserCompanyValuesOut, company_out
from app.schemas_api import (
    ActivistStakeOut,
    CorporateEventOut,
    InsiderBuyOut,
    InsiderSellOut,
    PriceBar,
    ScoredMemberOut,
)
from dashboards.baskets import cards_as_of, per_company, price_flags
from dashboards.baskets import with_live_entries as cards_with_live_entries
from dashboards.cache import cached
from dashboards.filings import FilingKind, FoldGroup, read_filing_rows
from dashboards.market_cap import workbench_shares
from dashboards.ticker_lookup import (
    READ_DAYS,
    SLUG,
    TRIGGER_DAYS,
    CardCatalyst,
    CardMeta,
    DecisionRaw,
    DecisionRow,
    Excluded,
    IdentityInputs,
    Lookup,
    RecordedNight,
    cap_of,
    card_catalysts,
    cards_section,
    decision_rows,
    excluded_of,
    identity_of,
    in_effect,
    lookup,
    sits_on,
    tape_of,
    trigger_log,
    with_live_entries,
)
from db.clock import db_now
from domain import insider_history_flag as insider_history
from domain.call import CallCard
from domain.config import DEFAULT_CONFIG
from domain.links import HttpUrlOut
from domain.market_time import (
    action_day,
    countdown_origin,
    market_clock,
    market_tz,
    serve_decisions_asof,
    serve_view,
)
from domain.scopes import DATA_TENANT_ID
from domain.splits import ListedSplit, listed_from_row, tape_scale
from domain.text_types import (
    INDICATOR_POINTS_MAX,
    INDICATOR_SPECS_MAX,
    AsofDate,
    IndicatorSpecIn,
)
from domain.thesis import BasketMember, Thesis
from indicators.catalog import BoundSpec, SpecError, parse_spec
from indicators.catalog import describe as describe_catalog
from indicators.resample import week_start
from indicators.serve import SCALE_NOTE, TIMEFRAMES
from indicators.serve import serve as serve_indicators
from ingest.prices.eod_loader import recent_distinct_bar_counts
from pipeline.backfill import thesis_existed_on
from platform_values import user_view
from platform_values.stale import withhold_rows
from repositories import insider_history_data_flag_repo, price_feed_repo, thesis_repo
from scoreboard.overlays import (
    SMA_WARMUP_DAYS,
    annotate_sma,
    episode_activist_stakes,
    episode_corporate_events,
    episode_insider_overlays,
    episode_insider_rows,
)
from securities import master
from securities.price_history_health import is_thin_history
from signals import catalyst_conviction
from signals.base import PointInTimeData
from signals.common import entry_signal_is_live
from signals.display import etf_flow, price_path, registered_display_members
from signals.display.base import DisplaySignal
from signals.horizons import MARGIN_DAYS
from workbench.scoring import score_member, scored_bounds

router = APIRouter(prefix="/ticker-lookup")
_log = logging.getLogger(__name__)

PRICE_WINDOW_DAYS = 730  # 2-year loaded horizon so 3M / 6M / 1Y / ALL spans have full history

# The indicator read (``/{security_id}/indicators``). Its price bound is counted in BARS (the points drawn plus the
# largest warm-up window L among the specs) and turned into calendar days with a conservative factor: a year holds
# about 252 sessions in 365 days (1.45 days a session, holidays included), rounded UP to 1.5; a weekly bar is 7 days.
# ``MARGIN_DAYS`` (the display read's own slack) is added on top, and the floor moves back to a Monday so the first
# weekly bar holds a whole week.
INDICATOR_POINTS_DEFAULT = 252  # one year of daily bars
DAYS_PER_SESSION = 1.5
DAYS_PER_WEEK = 7


# --- the reads (SELECT only) -------------------------------------------------------------------------------

# The calls log reads: plain SELECTs scoped to the cards the company sits on. A night's winning row is its
# highest ``seq``; "in effect" before the window is the greatest (asof, seq) with an earlier asof (the log appends
# only on change, so that row stood through the window's first nights).
_NIGHTS_SQL = (
    "SELECT DISTINCT ON (thesis_id, asof) thesis_id, asof, seq, reconstructed, card FROM calls "
    "WHERE thesis_id = ANY(%s) AND asof >= %s AND asof <= %s ORDER BY thesis_id, asof, seq DESC"
)
_PRIOR_SQL = (
    "SELECT DISTINCT ON (thesis_id) thesis_id, asof, seq, reconstructed, card FROM calls "
    "WHERE thesis_id = ANY(%s) AND asof < %s ORDER BY thesis_id, asof DESC, seq DESC"
)
# the operator's decision log: the rows naming the company, plus every void row (a void names the row it strikes,
# and may carry no security of its own). A past view counts a row only once it was logged by that view's instant
# (``serve_view``: the position stays as of the same instant); a live view (``known_at`` None) reads them all.
_DECISIONS_SQL = (
    "SELECT id, seq, thesis_id, security_id, action, decision_date, shares, price, reason, voids "
    "FROM operator_decision WHERE thesis_id = ANY(%s) AND (security_id = %s OR action = 'void') "
    "AND decision_date <= %s AND (%s::timestamptz IS NULL OR recorded_at <= %s) ORDER BY thesis_id, seq"
)


def _night(r: dict[str, Any]) -> RecordedNight | None:
    try:
        card = CallCard.model_validate(r["card"])
    except ValidationError as exc:
        _log.warning(
            "ticker_lookup: skipping unreadable calls row thesis_id=%s asof=%s seq=%s: %s",
            r["thesis_id"],
            r["asof"],
            r["seq"],
            exc,
        )
        return None
    return RecordedNight(
        thesis_id=r["thesis_id"],
        asof=r["asof"],
        seq=r["seq"],
        reconstructed=r["reconstructed"],
        card=card,
    )


def read_nights(
    conn: psycopg.Connection, ids: list[UUID], start: date, asof: date
) -> tuple[dict[UUID, list[RecordedNight]], dict[UUID, RecordedNight]]:
    """``(nights, prior)``: each card's winning row per night dated in [``start``, ``asof``], and the row in
    effect the night before ``start``."""
    if not ids:
        return {}, {}
    nights: dict[UUID, list[RecordedNight]] = {}
    prior: dict[UUID, RecordedNight] = {}
    with conn.cursor() as cur:
        cur.execute(_NIGHTS_SQL, (ids, start, asof))
        for r in cur.fetchall():
            row = _night(r)
            if row is not None:
                nights.setdefault(r["thesis_id"], []).append(row)
        cur.execute(_PRIOR_SQL, (ids, start))
        for r in cur.fetchall():
            row = _night(r)
            if row is not None:
                prior[r["thesis_id"]] = row
    return nights, prior


def read_decisions(
    conn: psycopg.Connection,
    ids: list[UUID],
    sid: UUID,
    asof: date,
    known_at: datetime | None,
) -> list[DecisionRaw]:
    if not ids:
        return []
    with conn.cursor() as cur:
        cur.execute(_DECISIONS_SQL, (ids, sid, asof, known_at, known_at))
        return [
            DecisionRaw(
                id=r["id"],
                seq=r["seq"],
                thesis_id=r["thesis_id"],
                security_id=r["security_id"],
                action=r["action"],
                decision_date=r["decision_date"],
                shares=float(r["shares"]) if r["shares"] is not None else None,
                price=float(r["price"]) if r["price"] is not None else None,
                reason=r["reason"],
                voids=r["voids"],
            )
            for r in cur.fetchall()
        ]


def read_archived(
    conn: psycopg.Connection, sid: UUID, asof: date, known_at: datetime | None, *, workspace: UUID
) -> list[Thesis]:
    """The archived cards that existed by the as-of AND hold the company in their roster then (the counted cards'
    rule: ``get_asof``, today's roster standing in before the first snapshot). The SQL only NARROWS which archived
    cards are loaded (an archived card whose live roster and every roster snapshot lack the company cannot hold it);
    ``sits_on`` on the roster as of the as-of is the page's rule."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT t.id FROM thesis t WHERE t.archived_at IS NOT NULL AND t.tenant_id = %(ws)s AND ("
            " EXISTS (SELECT 1 FROM basket_member b WHERE b.thesis_id = t.id AND b.security_id = %(sid)s)"
            " OR EXISTS (SELECT 1 FROM basket_snapshot s WHERE s.thesis_id = t.id"
            " AND s.members @> %(probe)s::jsonb)) ORDER BY t.name",
            {"sid": sid, "probe": Json([{"security_id": str(sid)}]), "ws": workspace},
        )
        ids = [r["id"] for r in cur.fetchall()]
    born = thesis_repo.created_at_for(conn, ids, workspace=workspace)
    tz = market_tz()
    out: list[Thesis] = []
    for tid in ids:
        # a missing created_at keeps the card (the counted cards' recall-first rule)
        if tid in born and not thesis_existed_on(born[tid], asof, tz):
            continue
        card = thesis_repo.get_asof(conn, tid, known_at, workspace=workspace)
        if card is not None:
            out.append(card)
    return out


def read_former_tickers(conn: psycopg.Connection, sid: UUID) -> tuple[str, ...]:
    """The company's former tickers (``security_ticker_history``), oldest first."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT old_ticker FROM security_ticker_history WHERE tenant_id = %s AND security_id = %s "
            "ORDER BY seen_at, id",
            (DATA_TENANT_ID, sid),
        )
        return tuple(dict.fromkeys(r["old_ticker"] for r in cur.fetchall()))


def read_identity(conn: psycopg.Connection, sid: UUID) -> IdentityInputs | None:
    """The master's row for the company (``None`` = no such company)."""
    sec = master.get(conn, sid)
    if sec is None:
        return None
    ident = master.identity_for(conn, {sid}).get(sid, {})

    def text(key: str) -> str | None:
        v = ident.get(key)
        return str(v) if v else None

    return IdentityInputs(
        security_id=sid,
        ticker=sec.ticker,
        name=sec.name,
        cik=sec.cik,
        exchange=text("exchange"),
        business_type=text("business_type"),
        supersector=text("business_supersector"),
        royalty=bool(ident.get("royalty")),
        origin=text("origin"),
        instrument_kind=text("instrument_kind") or "equity",
        price_symbol=text("price_symbol"),
        former_tickers=read_former_tickers(conn, sid),
    )


@dataclass(frozen=True)
class CompanyRead:
    """What the point-in-time view gave for the company: the display members' readings (``asked`` = the member
    names that were read, in order), its bars, the latest close and shares fact and the split list the cap needs,
    and IWM's bars for the sparkline."""

    signals: dict[str, DisplaySignal | None]
    asked: list[str]
    bars: list[dict[str, Any]]
    iwm_bars: list[dict[str, Any]]
    close: tuple[date, float] | None
    shares: dict[str, Any] | None
    splits: tuple[ListedSplit, ...]
    shares_withheld: bool = False  # the steward withheld the count (``shares`` is then None)


def read_company(
    pit: PointInTimeData,
    sid: UUID,
    asof: date,
    is_etf: bool,
    withhold: Mapping[str, Any] | None = None,
) -> CompanyRead:
    """The company's readings from the point-in-time view: every registered display member (the ETF flow member
    only for an ETF), the bars, and the cap's inputs (the latest close, the latest shares fact, the split list).
    ``withhold`` = the company's standing withhold row (``platform_values.stale.withhold_rows``; None on a history
    view): a share count the steward withheld is read as none (``shares_withheld``).
    """
    signals: dict[str, DisplaySignal | None] = {}
    asked: list[str] = []
    for member in registered_display_members():
        if member.name == etf_flow.MEMBER_NAME and not is_etf:
            continue
        asked.append(member.name)
        signals[member.name] = member(pit, sid, asof)
    bars = [b for b in pit.price_history(sid) if b.get("close") is not None]
    close = (bars[-1]["d"], float(bars[-1]["close"])) if bars else None
    # THE one pick (``pick_current``) and the one withhold rule, in ``workbench_shares``
    shares, withheld = workbench_shares(pit.shares_outstanding_facts(sid), withhold)
    return CompanyRead(
        signals=signals,
        asked=asked,
        bars=bars,
        iwm_bars=pit.benchmark_prices("IWM", lookback_days=price_path.LOOKBACK_DAYS),
        close=close,
        shares=shares,
        # the split list only matters to the cap (a count and a close both on file)
        splits=(
            tuple(listed_from_row(r) for r in pit.split_events(sid))
            if shares is not None and close is not None
            else ()
        ),
        shares_withheld=withheld,
    )


def read_lookup(
    conn: psycopg.Connection,
    security_id: UUID,
    asof: date,
    known_at: datetime | None,
    clock: Literal["record", "public"],
    *,
    workspace: UUID,
) -> Lookup:
    """The heavy read the cache holds. ``known_at`` + ``clock`` are the request's ``serve_view(asof)`` pair,
    threaded into the counted cards' rosters, the price flags, the point-in-time view and the filings alike.
    The cards that exclude the company, the cards' catalysts and the decision log are NOT in it: they are
    written without moving the cache's generation (no roster snapshot), so ``read_live_entries`` reads them on
    every request and ``with_live_entries`` lays them in (operator decision 2026-11-04). They ride empty here.
    """
    me = read_identity(conn, security_id)
    if me is None:
        raise HTTPException(status_code=404, detail="no company with this id")
    flags = price_flags(
        conn, [security_id], asof, known_at=known_at, clock=clock, workspace=workspace
    )
    flag = flags.get(security_id)

    # the counted cards and their rosters are the same for every company at one as-of and clock: one cached read
    # (the page below is the per-company one), so only the first lookup after a run or a basket edit loads them
    counted = cached(
        conn,
        SLUG,
        ("cards", clock),
        asof,
        lambda: cards_as_of(conn, asof, known_at, workspace=workspace),
        workspace=workspace,
    ).value
    mine = [t for t in counted.cards if sits_on(t, security_id)]
    ids = [t.id for t in mine]
    window_start = asof - timedelta(days=TRIGGER_DAYS)
    nights, prior = read_nights(conn, ids, window_start, asof)
    effect = {tid: in_effect(nights.get(tid, ()), prior.get(tid)) for tid in ids}
    cards = replace(
        cards_section(
            security_id,
            counted.cards,
            effect,
            read_archived(conn, security_id, asof, known_at, workspace=workspace),
            live_cards=counted.live_count,
            not_yet_created=counted.not_yet_created,
            roster_fallback=counted.roster_fallback,
        ),
        excluded=(),  # read live (see the docstring)
    )
    metas = [
        CardMeta(
            t.id,
            t.name,
            next(m.ticker for m in t.basket if m.security_id == security_id),
        )
        for t in mine
    ]
    history = insider_history_data_flag_repo.standing_for(conn, [security_id]).get(security_id)
    triggers = trigger_log(
        security_id,
        metas,
        nights,
        prior,
        window_start=window_start,
        cik=me.cik,
        history=history,
    )

    # a share count the steward withheld: one read, on a live view only (invariant 1)
    held = withhold_rows(conn, [security_id], live=clock == "record").get(security_id)
    read = per_company(
        conn,
        [security_id],
        asof,
        known_at,
        clock,
        lambda pit, sid: read_company(pit, sid, asof, me.instrument_kind == "etf", held),
        workspace=workspace,
    )[security_id]
    tape = tape_of(read.signals, read.asked, bars=read.bars, iwm_bars=read.iwm_bars)
    cap = cap_of(flag, read.close, read.shares, read.splits, withheld=read.shares_withheld)

    filing_rows = read_filing_rows(
        conn,
        [security_id],
        asof,
        known_at,
        clock,
        days=READ_DAYS,
        tickers={security_id: me.ticker} if me.ticker else None,
        workspace=workspace,
    ).get(security_id, ())
    return lookup(
        identity_of(me, cap, tape, flag),
        cards,
        triggers,
        tape,
        filing_rows,
        (),
        (),
        insider_history=history,
    )


def read_live_entries(
    conn: psycopg.Connection,
    security_id: UUID,
    asof: date,
    known_at: datetime | None,
    clock: Literal["record", "public"],
    origin: date | None,
    *,
    workspace: UUID,
    decisions_asof: date | None = None,
) -> tuple[list[Excluded], tuple[CardCatalyst, ...], list[DecisionRow]]:
    """What is read live on every request: the counted cards that exclude the company, the catalysts of the cards
    it counts on and the operator's decisions on it. The counted cards (names, rosters) come from the shared
    cached read (a roster edit moves its generation); their entries and the decision log are read now.
    ``known_at`` gates the decisions exactly as before (a fill logged after a past view's instant is not there),
    and ``origin`` is where the catalysts' "passed" counts from (F2); the as-of when none."""
    counted = cached(
        conn,
        SLUG,
        ("cards", clock),
        asof,
        lambda: cards_as_of(conn, asof, known_at, workspace=workspace),
        workspace=workspace,
    ).value
    cards = cards_with_live_entries(conn, counted.cards)
    d_asof = decisions_asof or asof
    decisions = decision_rows(
        read_decisions(conn, [t.id for t in cards], security_id, d_asof, known_at),
        security_id,
        d_asof,
        {t.id: t.name for t in cards},
    )
    return (
        excluded_of(cards, security_id),
        card_catalysts(cards, security_id, origin or asof),
        decisions,
    )


def read_company_extras(
    conn: psycopg.Connection,
    security_id: UUID,
    asof: date,
    known_at: datetime | None,
    clock: Literal["record", "public"],
    *,
    workspace: UUID,
    user_id: UUID,
) -> tuple[ScoredMemberOut | None, UserCompanyValuesOut | None, set[tuple[date, str]]]:
    """Single-company Workbench scoring meters (runway, dilution overhang, catalyst density, purity,
    market-cap provenance), shared platform values (shares + cash/burn status with provenance), and
    the ``(valid_from, headline)`` keys of currently LIVE company catalysts at ``asof``. Read live
    so a recent ratify, steward verification, or value flag shows immediately.
    """
    sec = master.get(conn, security_id)
    if sec is None:
        return None, None, set()
    pit = PointInTimeData(
        conn,
        asof=asof,
        known_at=known_at,
        data_tenant=DATA_TENANT_ID,
        workspace=workspace,
        basket={security_id},
        bounds=scored_bounds(),
        clock=clock,
    )
    sec_ids = {security_id}
    ident_for = master.identity_for(conn, sec_ids, tenant_id=DATA_TENANT_ID)
    applies = bool(ident_for.get(security_id, {}).get("runway_applies", True))
    member = BasketMember(ticker=sec.ticker or "", role="", security_id=security_id)
    held = withhold_rows(conn, [security_id], live=clock == "record").get(security_id)
    scored = score_member(pit, member, DEFAULT_CONFIG, runway_applies=applies, withhold=held)
    cik_for = master.ciks_for(conn, sec_ids, tenant_id=DATA_TENANT_ID)
    ticker_for = master.tickers_for(conn, sec_ids, tenant_id=DATA_TENANT_ID)
    bar_counts = recent_distinct_bar_counts(conn, sec_ids, asof=asof, tenant_id=DATA_TENANT_ID)
    thin_for = {security_id: is_thin_history(bar_counts.get(security_id, 0))}
    limited_for = {
        k: mark.reason
        for k, mark in price_feed_repo.limited_history_marks(
            conn, sec_ids, tenant_id=DATA_TENANT_ID
        ).items()
    }
    scored_out = ScoredMemberOut.from_scored(
        scored, cik_for, ticker_for, ident_for, thin_for, limited_for
    )
    cv = user_view.values_for(conn, [security_id], user_id=user_id).get(security_id)
    shared_values = company_out(cv) if cv is not None else None
    live_catalysts: set[tuple[date, str]] = set()
    for f in pit.catalyst_facts(security_id):
        vf = f.get("valid_from")
        if vf is None:
            continue
        if entry_signal_is_live(vf, catalyst_conviction.liveness(f, DEFAULT_CONFIG), asof):
            ctype = str(f.get("catalyst_type") or "catalyst").replace("_", " ")
            headline = f"{ctype}: {f.get('label') or 'no label stated'}"
            live_catalysts.add((vf, headline))
    return scored_out, shared_values, live_catalysts


def indicator_floor(asof: date, points: int, window: int, timeframe: str) -> date:
    """The first day the indicator read holds: ``points + window`` bars of ``timeframe`` back from ``asof``, in
    calendar days (``DAYS_PER_SESSION`` or ``DAYS_PER_WEEK`` a bar, rounded up), plus ``MARGIN_DAYS``, moved back to
    that week's Monday so the first weekly bar is a whole week."""
    per_bar = DAYS_PER_SESSION if timeframe == "daily" else DAYS_PER_WEEK
    span = math.ceil((points + window) * per_bar) + MARGIN_DAYS
    return week_start(asof - timedelta(days=span))


def last_week_complete(last_bar: date | None, asof: date) -> bool | None:
    """Is the week of the last bar finished at ``asof``? Yes when the last bar is its week's final session (the
    next session, ``action_day`` on the session calendar with NYSE closures, falls in a later week: a week whose
    Friday is a market holiday ends on its Thursday), or when the as-of itself is in a later week than the last
    bar. Otherwise partial: a Friday as-of whose own bar is not stored yet leaves its week unfinished. ``None``
    with no bar."""
    if last_bar is None:
        return None
    week = week_start(last_bar)
    return week_start(action_day(last_bar)) > week or week_start(asof) > week


@dataclass(frozen=True)
class IndicatorRead:
    """One indicator read: the kernel's result, the company's price flag at the as-of, and the read's floor."""

    result: Any  # indicators.serve.ServeResult
    flag: str | None
    read_from: date


def read_indicators(
    conn: psycopg.Connection,
    security_id: UUID,
    asof: date,
    known_at: datetime | None,
    clock: Literal["record", "public"],
    specs: list[BoundSpec],
    *,
    timeframe: str,
    points: int,
    workspace: UUID,
) -> IndicatorRead:
    """The bars the display members read, for ONE company: one ``PointInTimeData`` on the request's
    ``serve_view(asof)`` pair (the DATA tenant's prices, the caller's workspace), its price bound widened to this
    read's floor (``indicator_floor``), so a past as-of reads each bar as it was public then, on that view's split
    scale. The kernel then computes on every bar held and draws the last ``points``. The price flag is the page's
    own read (``baskets.price_flags``). SELECTs only."""
    read_from = indicator_floor(asof, points, max(s.window for s in specs), timeframe)
    pit = PointInTimeData(
        conn,
        asof=asof,
        known_at=known_at,
        data_tenant=DATA_TENANT_ID,
        workspace=workspace,
        basket={security_id},
        bounds={"fact_price_eod": (asof - read_from).days},
        clock=clock,
    )
    bars = pit.price_history(security_id)
    complete = (
        last_week_complete(bars[-1]["d"] if bars else None, asof) if timeframe == "weekly" else None
    )
    result = serve_indicators(
        bars,
        specs,
        timeframe=timeframe,
        points=points,
        asof=asof,
        last_week_complete=complete,
    )
    flag = price_flags(
        conn, [security_id], asof, known_at=known_at, clock=clock, workspace=workspace
    ).get(security_id)
    return IndicatorRead(result, flag, read_from)


# --- the wire ----------------------------------------------------------------------------------------------


class _Wire(BaseModel):
    # read straight off the compute's frozen dataclasses
    model_config = ConfigDict(from_attributes=True)


Unit = Literal["pct", "usd", "price", "count", "ratio"]


class TickerLookupResolveOut(_Wire):
    """A typed ticker resolved to its company. ``matched``: ``ticker`` (the master's current ticker) or
    ``former`` (a former ticker the company was renamed from; only when asked for)."""

    security_id: UUID
    ticker: str
    name: str | None
    matched: Literal["ticker", "former"]


class TickerLookupCapOut(_Wire):
    """The approximate market cap (latest close times the latest shares fact, the Peer Table's rule). ``gap`` is
    why it is blank (``flagged`` = a data flag reaches the price, the reason in ``note``); ``value`` is never zero
    for a blank."""

    value: float | None
    tier: str | None
    gap: str | None
    note: str | None
    close: float | None
    close_date: date | None
    shares: float | None
    shares_date: date | None
    ads_ratio: float | None
    split_factor: float | None


class TickerLookupIdentityOut(_Wire):
    """Who the company is: the master's identity (``edgar_url`` from its CIK; ``price_symbol`` only when the
    vendor symbol differs from the ticker; ``former_tickers`` oldest first), its approximate market cap, the 20-day
    dollar volume (from the tape, ``adv_note`` when blank) and ``flag``: the data flags reaching its price readings
    (never hidden)."""

    security_id: UUID
    ticker: str | None
    name: str | None
    cik: str | None
    edgar_url: HttpUrlOut
    exchange: str | None
    business_type: str | None
    supersector: str | None
    royalty: bool
    origin: str | None
    instrument_kind: str
    price_symbol: str | None
    former_tickers: list[str]
    cap: TickerLookupCapOut
    adv_usd_20d: float | None
    adv_note: str | None
    flag: str | None


class TickerLookupLinkOut(_Wire):
    """One basket row of the company on a card: its link (``null`` = no link), the thesis-fit prose with who wrote
    it (``system_drafted`` or ``operator_edited``), whether the operator signed the name off and the operator's
    1-5 weight (display only, never a call input)."""

    link: str | None
    thesis_fit: str | None
    authored_by: str
    signed_off: bool
    weight: int | None


class TickerLookupPlaceOut(_Wire):
    """The company's part in the recorded call in effect: ``armed`` (verdict, grade, setup strength), ``watch``,
    ``triggers`` (live entry triggers; ``turns`` = the keys they turn), ``none``, ``not_counted`` (Context or
    Bench) or ``no_record`` (the card has no recorded call yet)."""

    kind: Literal["armed", "watch", "triggers", "none", "not_counted", "no_record"]
    verdict: str | None
    grade: str | None
    strength: float | None
    live_triggers: int
    turns: list[str]
    live_risks: int


class TickerLookupCardOut(_Wire):
    """One counted card the company sits on, its links merged. ``state`` / ``verdict`` / ``recorded_on`` = the
    recorded call in effect at the as-of (``null`` = none yet); ``silent`` = ``Context`` or ``Bench``.
    """

    thesis_id: UUID
    thesis_name: str
    ticker: str
    links: list[TickerLookupLinkOut]
    silent: str | None
    context_role: str | None
    signed_off: bool
    state: str | None
    verdict: str | None
    recorded_on: date | None
    reconstructed: bool
    place: TickerLookupPlaceOut


class TickerLookupCardNameOut(_Wire):
    thesis_id: UUID
    thesis_name: str


class TickerLookupExcludedOut(_Wire):
    thesis_id: UUID
    thesis_name: str
    reason: str | None


class TickerLookupCardsOut(_Wire):
    """The cards section: ``counted`` = the cards that existed by the as-of (``live_cards`` today, ``not_yet_created``
    left out, ``roster_fallback`` with today's roster standing in), the rows for the ones the company sits on, the
    archived cards that hold it and the counted cards that exclude it."""

    live_cards: int
    not_yet_created: int
    roster_fallback: int
    counted: int
    rows: list[TickerLookupCardOut]
    archived: list[TickerLookupCardNameOut]
    excluded: list[TickerLookupExcludedOut]


class TickerLookupSourceOut(_Wire):
    source: str
    ref: str
    url: HttpUrlOut
    detail: list[str]


class TickerLookupTriggerOut(_Wire):
    """One trigger the recorded calls show on the company (identity: role, kind, fire date; the label is not part
    of it). ``recorded_on`` = the first night in the window the record shows it; ``label`` = its label that night
    and ``label_changes`` = how many distinct other labels the record showed for it from then through the
    as-of; ``recorded_after_days`` = how far that trails the fire date; ``turns`` = the key an entry trigger
    turns; ``live`` = still on the card in effect at the as-of; ``insider_history_mixed`` = a Form 4-sourced
    trigger fired before the steward's insider history cutoff (its trades may be another security's of the same
    issuer: shown, labeled, never hidden).
    """

    thesis_id: UUID
    thesis_name: str
    ticker: str
    recorded_on: date
    reconstructed: bool
    event_date: date | None
    recorded_after_days: int | None
    role: Literal["entry_trigger", "risk_signal"]
    kind: str
    grade: str | None
    label: str
    label_changes: int
    turns: Literal["conviction", "confirmation"] | None
    sources: list[TickerLookupSourceOut]
    live: bool
    insider_history_mixed: bool = False


class TickerLookupInsiderHistoryOut(BaseModel):
    """The steward's insider history data flag on the company: its insider rows dated before ``cutoff`` may
    include trades in other securities of the same issuer (one SEC filer, several listed stocks). ``note`` = the
    steward's words; ``reason`` / ``clears`` = the flag's sentences. A Form 4 filing row holding such a trade
    carries the tag ``may include another security's trade``."""

    cutoff: date
    note: str
    reason: str
    clears: str


class TickerLookupTriggersOut(_Wire):
    window_start: date
    events: list[TickerLookupTriggerOut]
    cards_read: int
    nights_read: int
    reconstructed_nights: int
    before_window_live: int


class TickerLookupFigureOut(_Wire):
    """One tape figure as the display member states it. ``value`` is ``null`` with the member's ``note`` when it
    could not compute it. ``level`` / ``on`` = the 52-week high or low it is measured from, and its day.
    """

    member: str
    key: str
    group: Literal["price", "returns", "range", "volume", "strength", "insider", "flow"]
    label: str
    value: float | None
    unit: Unit | None
    note: str | None
    tone: Literal["pos", "neg"] | None
    level: float | None
    on: date | None


class TickerLookupMemberGapOut(_Wire):
    member: str
    label: str
    note: str


class TickerLookupSparklineOut(_Wire):
    """The company's last closes and IWM's on the same sessions, both indexed to 100 at the first session both
    have a bar (``null`` = no bar that session)."""

    dates: list[date]
    stock: list[float | None]
    iwm: list[float | None]
    bars: int
    iwm_bars: int
    note: str | None


class TickerLookupTapeOut(_Wire):
    figures: list[TickerLookupFigureOut]
    leading: list[str]
    coiling: bool
    coiling_detail: str | None
    headline_notes: list[str]
    gaps: list[TickerLookupMemberGapOut]
    members_read: int
    members_without: int
    figures_blank: int
    sparkline: TickerLookupSparklineOut | None
    window_end: date | None


class TickerLookupFilingOut(_Wire):
    """One filing-derived row in the shared reader's shape (``dashboards/filings.py``). ``set_by`` / ``ratified_on``
    = who set a row a person set, as a kind (``you``: your own purity; ``steward``: the steward verified a shared
    value or catalyst; ``carried``: verified in V1 and carried over), never an email, and the day it was set.
    """

    kind: FilingKind
    form: str
    date: date
    headline: str
    detail: list[str]
    url: HttpUrlOut
    accession: str | None
    tags: list[str]
    routine: bool
    fold: FoldGroup | None
    usd: float | None
    set_by: Literal["you", "steward", "carried"] | None
    ratified_on: date | None
    live: bool = False


class TickerLookupFilingDayOut(_Wire):
    date: date
    rows: list[TickerLookupFilingOut]


class TickerLookupKindCountOut(_Wire):
    kind: FilingKind
    rows: int


class TickerLookupNotListedOut(_Wire):
    fold: FoldGroup | None
    rows: int
    older_than: date | None


class TickerLookupFilingsOut(_Wire):
    """The filing days (newest first) for the last ``read_days`` days; ``rows`` counts every row in the read, listed
    or not (catalyst facts are under Catalysts); ``not_listed`` = routine rows the per-group cap left out.
    """

    read_days: int
    days: list[TickerLookupFilingDayOut]
    rows: int
    by_kind: list[TickerLookupKindCountOut]
    routine: int
    not_listed: list[TickerLookupNotListedOut]


class TickerLookupCardCatalystOut(_Wire):
    """A thesis-level catalyst of a card the company counts on (``null`` ``when_date`` = undated). ``passed`` = dated
    before the countdown origin: the action day (the session after the night) on a live view, the as-of on a past
    one."""

    thesis_id: UUID
    thesis_name: str
    label: str
    kind: str | None
    when_date: date | None
    when_label: str | None
    passed: bool


class TickerLookupDecisionOut(_Wire):
    """A take / pass / close the operator logged on the company (or the void row striking one). ``voided`` = a void
    row names it (shown struck through); shares and price are the operator's own fills."""

    id: UUID
    thesis_id: UUID
    thesis_name: str
    action: str
    decision_date: date
    shares: float | None
    price: float | None
    reason: str | None
    voided: bool
    voids: UUID | None


class TickerLookupPriceWindowOut(BaseModel):
    """As-of-capped daily price tape with 50d/200d SMAs and dated event overlays for one company
    (works even when the company sits on no card). Uses the same two-axis no-lookahead contract as
    the Scoreboard price window (public clock on past as-ofs, record clock live)."""

    security_id: UUID
    start: date
    end: date
    asof: date
    source: Literal["fact_price_eod"] = "fact_price_eod"
    bars: list[PriceBar]
    insider_buys: list[InsiderBuyOut] = []
    insider_sells: list[InsiderSellOut] = []
    corporate_events: list[CorporateEventOut] = []
    activist_stakes: list[ActivistStakeOut] = []


class IndicatorParamOut(BaseModel):
    """One parameter of a catalog indicator: its default and the range a spec may set (``integer``: whole numbers
    only); ``range`` states that range in words."""

    key: str
    label: str
    default: float
    min: float
    max: float
    integer: bool
    range: str


class IndicatorCatalogLineOut(BaseModel):
    """One output line of a catalog indicator at its default numbers. ``unit``: ``price`` for a line in the
    security's price units, ``null`` for a scale-free line; ``pane``: ``price`` (drawn over the price) or ``own``.
    """

    key: str
    label: str
    unit: Literal["price"] | None
    decimals: int
    pane: Literal["price", "own"]


class IndicatorCatalogEntryOut(BaseModel):
    """One indicator the per-name read computes. ``inputs`` = the bar fields it reads; ``guides`` = the literal
    levels drawn as gray reference lines; ``default_spec`` = the spec string at the default numbers and
    ``default_window`` its warm-up window L (the bars needed before every line has a value)."""

    name: str
    label: str
    description: str
    params: list[IndicatorParamOut]
    inputs: list[str]
    lines: list[IndicatorCatalogLineOut]
    pane: Literal["price", "own"]
    guides: list[float]
    default_spec: str
    default_window: int


class TickerLookupIndicatorCatalogOut(BaseModel):
    """The indicator catalog of the per-name read: every indicator, the timeframes, and the read's limits (the
    points drawn by default and at most, the specs one read takes). ``scale_note`` states how price-unit lines
    relate across as-ofs."""

    indicators: list[IndicatorCatalogEntryOut]
    timeframes: list[Literal["daily", "weekly"]]
    points_default: int
    points_max: int
    specs_max: int
    scale_note: str


class IndicatorBarOut(BaseModel):
    """One drawn bar (OHLCV). Daily: as stored on this view's split scale. Weekly: the first open, the highest
    high, the lowest low, the last close and the summed volume of its sessions, dated by its last session;
    ``week_start`` is its Monday, ``sessions`` how many daily bars it holds, ``partial`` whether the week is
    unfinished at the as-of, and ``label`` says so ("week of 2026-11-23, partial: 3 sessions"). A field a bar
    lacks is ``null``, never filled."""

    d: date
    open: float | None
    high: float | None
    low: float | None
    close: float | None
    volume: float | None
    week_start: date | None = None
    sessions: int | None = None
    partial: bool | None = None
    label: str | None = None


class IndicatorLineOut(BaseModel):
    """One computed line, one value per drawn bar (``null`` where its window is short or an input is missing).
    ``window`` = the bars this line needs before its first value; ``notes`` say why slots are blank
    ("n/a: 40/69 bars"); ``guides`` = the indicator's literal levels."""

    spec: str
    key: str
    label: str
    pane: Literal["price", "own"]
    unit: Literal["price"] | None
    decimals: int
    window: int
    values: list[float | None]
    guides: list[float]
    notes: list[str]


class IndicatorEventOut(BaseModel):
    """A dated crossing on the drawn bars, in literal words ("RSI(14) crossed below 30")."""

    d: date
    spec: str
    line: str
    label: str


class IndicatorStateOut(BaseModel):
    """A relation that holds on the last bar ("RSI(14) below 30") and the date its run began. ``since_open_ended``:
    the run reaches back to the start of the data or a gap, so it began on or before ``since``."""

    spec: str
    line: str
    label: str
    since: date
    since_open_ended: bool


class IndicatorSpecBasisOut(BaseModel):
    """One spec as computed: its canonical string, label, numbers by name, window L and each line's window."""

    spec: str
    label: str
    params: dict[str, float]
    window: int
    line_windows: dict[str, int]


class IndicatorBasisOut(BaseModel):
    """How the read was made. ``bars_used`` = bars of the timeframe computed on (``daily_bars_used`` before any
    weekly grouping); ``read_from`` = the first day read (a Monday); ``data_start`` = the first bar held;
    ``window_start`` / ``window_end`` = the first and last drawn bar; ``stale`` = a note when the last bar is more
    than 10 days before the as-of, or "no price bars"."""

    timeframe: Literal["daily", "weekly"]
    asof: date
    specs: list[IndicatorSpecBasisOut]
    bars_used: int
    daily_bars_used: int
    read_from: date
    data_start: date | None
    window_start: date | None
    window_end: date | None
    stale: str | None
    scale_note: str


class TickerLookupIndicatorsOut(BaseModel):
    """Technical indicators for one company at the as-of, computed on the same stored bars its display readings
    read, on the same clock (``record`` live, ``public`` at a past as-of). ``flag`` = the price data flag that
    reaches this company's price readings at the as-of (named, never hidden), else ``null``. Tape context only:
    every value is a literal reading of the bars."""

    security_id: UUID
    asof: date
    clock: Literal["record", "public"]
    timeframe: Literal["daily", "weekly"]
    bars: list[IndicatorBarOut]
    lines: list[IndicatorLineOut]
    events: list[IndicatorEventOut]
    states: list[IndicatorStateOut]
    basis: IndicatorBasisOut
    flag: str | None


class TickerLookupOut(_Wire):
    """The whole page for one company. ``clock``: ``record`` (the live read) or ``public`` (a past as-of: what was
    public by the end of that date). ``catalyst_facts`` = the company's own catalyst facts (also rows of the
    filing reader, listed here once); ``card_catalysts`` = the thesis-level catalysts of the cards it counts on;
    ``scored`` = Workbench scoring meters (runway, dilution overhang, catalysts, purity, market-cap provenance);
    ``shared_values`` = platform share-count and cash/burn status with provenance. ``insider_history_flag`` = the
    steward's insider history data flag, null when none stands. ``cache`` / ``compute_ms`` =
    whether the page came from the shared dashboard cache and how long it took when computed."""

    asof: date
    clock: Literal["record", "public"]
    identity: TickerLookupIdentityOut
    cards: TickerLookupCardsOut
    triggers: TickerLookupTriggersOut
    tape: TickerLookupTapeOut
    filings: TickerLookupFilingsOut
    catalyst_facts: list[TickerLookupFilingOut]
    card_catalysts: list[TickerLookupCardCatalystOut]
    decisions: list[TickerLookupDecisionOut]
    decisions_voided: int
    insider_history_flag: TickerLookupInsiderHistoryOut | None = None
    scored: ScoredMemberOut | None = None
    shared_values: UserCompanyValuesOut | None = None
    cache: Literal["hit", "computed"]
    compute_ms: int


# --- the routes --------------------------------------------------------------------------------------------


@router.get("/resolve", response_model=TickerLookupResolveOut)
def ticker_lookup_resolve(
    t: str = Query(..., min_length=1, max_length=24, description="the ticker to resolve"),
    former: bool = Query(
        False, description="also match a FORMER ticker (a company renamed in place), exactly"
    ),
    conn: psycopg.Connection = Depends(get_conn),
) -> TickerLookupResolveOut:
    """Resolve a typed ticker to its company: the master's exact ticker (upper-cased), else, with ``former=true``,
    the company a former ticker belonged to. 404 when nothing matches; the suggestions as you type come from the
    Workbench's company search. Display only."""
    ticker = t.strip().upper()
    sid = master.ids_for_tickers(conn, [ticker]).get(ticker) if ticker else None
    matched: Literal["ticker", "former"] = "ticker"
    if sid is None and former and ticker:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT security_id FROM security_ticker_history WHERE tenant_id = %s AND old_ticker = %s "
                "ORDER BY seen_at DESC, id LIMIT 1",
                (DATA_TENANT_ID, ticker),
            )
            row = cur.fetchone()
        sid, matched = (row["security_id"] if row else None), "former"
    sec = master.get(conn, sid) if sid is not None else None
    if sec is None or sid is None:
        raise HTTPException(status_code=404, detail=f"no company with ticker {ticker}")
    return TickerLookupResolveOut(
        security_id=sid, ticker=sec.ticker or ticker, name=sec.name, matched=matched
    )


# Declared before the ``/{security_id}`` routes (as ``/resolve`` is), so ``indicators`` is never read as an id.
@router.get("/indicators", response_model=TickerLookupIndicatorCatalogOut)
def ticker_lookup_indicator_catalog() -> TickerLookupIndicatorCatalogOut:
    """The indicator catalog of the per-name read: each indicator's name, label and description, its parameters
    (default, min, max), the bar fields it reads, its output lines (unit, decimals, pane), its literal guide
    levels and its warm-up window at the default numbers; the timeframes; and the read's limits. Every value it
    describes is a literal reading of the tape. Static, no database read."""
    return TickerLookupIndicatorCatalogOut.model_validate(
        {
            "indicators": describe_catalog(),
            "timeframes": list(TIMEFRAMES),
            "points_default": INDICATOR_POINTS_DEFAULT,
            "points_max": INDICATOR_POINTS_MAX,
            "specs_max": INDICATOR_SPECS_MAX,
            "scale_note": SCALE_NOTE,
        }
    )


def _bound_specs(texts: list[str]) -> list[BoundSpec]:
    """Each spec through the catalog (``parse_spec``), in the order asked, each canonical spec once. A spec the
    catalog refuses is a 422 whose detail is the catalog's own message (it names the allowed range).
    """
    out: dict[str, BoundSpec] = {}
    for text in texts:
        try:
            bound = parse_spec(text)
        except SpecError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        out.setdefault(bound.key, bound)
    return list(out.values())


@router.get("/{security_id}/indicators", response_model=TickerLookupIndicatorsOut)
def ticker_lookup_indicators(
    security_id: UUID,
    spec: Annotated[
        list[IndicatorSpecIn],
        Query(
            min_length=1,
            max_length=INDICATOR_SPECS_MAX,
            description=(
                "1 to 8 indicator specs, each a catalog name with optional numbers in catalog order, like "
                "rsi(14) or macd(12,26,9); numbers left off take their defaults"
            ),
        ),
    ],
    asof: AsofDate = Query(..., description="as-of date; nothing public after it is read"),
    tf: Literal["daily", "weekly"] = Query("daily", description="the bar timeframe"),
    points: int = Query(
        INDICATOR_POINTS_DEFAULT,
        ge=1,
        le=INDICATOR_POINTS_MAX,
        description="how many bars to draw (the newest ones)",
    ),
    conn: psycopg.Connection = Depends(get_conn),
    workspace: UUID = Depends(get_workspace),
) -> TickerLookupIndicatorsOut:
    """Technical indicators for one company at the as-of, any company in the security master, on a card or not.
    The bars are the same stored bars its display readings read, on the same clock: what was public by the end of
    the as-of on a past one (a bar version recorded later is not read), never a bar dated after it. Each value at a
    bar is computed from exactly its own warm-up window of bars, so a value does not depend on how many points are
    drawn; a short tape reads ``null`` with a note. Weekly bars group the daily ones by week. Returns the drawn
    bars, one line per output with its values aligned to them, the dated crossings, the relations holding on the
    last bar, the basis (numbers by name, windows, bars used, the read window, a stale note) and the company's
    price data flag. Custom numbers apply to this read only and are never stored. Display only, no cache; 404 for
    an unknown id, 422 for a spec outside the catalog."""
    specs = _bound_specs(spec)
    known_at, clock = serve_view(asof)
    if master.get(conn, security_id) is None:
        raise HTTPException(status_code=404, detail="no company with this id")
    read = read_indicators(
        conn,
        security_id,
        asof,
        known_at,
        clock,
        specs,
        timeframe=tf,
        points=points,
        workspace=workspace,
    )
    payload = read.result.to_dict()
    payload["basis"]["read_from"] = read.read_from
    return TickerLookupIndicatorsOut.model_validate(
        {
            "security_id": security_id,
            "asof": asof,
            "clock": clock,
            "timeframe": payload["timeframe"],
            "bars": payload["bars"],
            "lines": payload["lines"],
            "events": payload["events"],
            "states": payload["states"],
            "basis": payload["basis"],
            "flag": read.flag,
        }
    )


@router.get("/{security_id}/price-window", response_model=TickerLookupPriceWindowOut)
def ticker_lookup_price_window(
    security_id: UUID,
    asof: AsofDate = Query(..., description="as-of date; nothing public after it is read"),
    conn: psycopg.Connection = Depends(get_conn),
    workspace: UUID = Depends(get_workspace),
) -> TickerLookupPriceWindowOut:
    """As-of-capped daily price tape with 50d/200d SMAs and dated event overlays (insider buys/sells,
    8-K corporate events, 13D/G stakes) for one company, independent of whether it sits on any thesis
    card. Display only; 404 for an unknown id."""
    if master.get(conn, security_id) is None:
        raise HTTPException(status_code=404, detail="no company with this id")
    known_at, clock = serve_view(asof)
    tenant = DATA_TENANT_ID
    pit = PointInTimeData(
        conn,
        asof=asof,
        known_at=known_at,
        data_tenant=tenant,
        workspace=workspace,
        basket={security_id},
        bounds={"fact_price_eod": PRICE_WINDOW_DAYS + SMA_WARMUP_DAYS},
        clock=clock,
    )
    floor_anchor = asof - timedelta(days=PRICE_WINDOW_DAYS)
    warmup_floor = floor_anchor - timedelta(days=SMA_WARMUP_DAYS)
    warmup = [
        {
            "d": b["d"],
            "open": float(b["open"]) if b.get("open") is not None else None,
            "high": float(b["high"]) if b.get("high") is not None else None,
            "low": float(b["low"]) if b.get("low") is not None else None,
            "close": float(b["close"]),
            "volume": float(b["volume"]) if b.get("volume") is not None else None,
        }
        for b in pit.price_history(security_id)
        if b["d"] >= warmup_floor and b.get("close") is not None
    ]
    floor = max(floor_anchor, warmup[0]["d"]) if warmup else floor_anchor
    annotated = annotate_sma(warmup)
    window_bars = [b for b in annotated if b["d"] >= floor]
    day_lows = {b["d"]: b["low"] for b in warmup if b.get("low") is not None}
    day_highs = {b["d"]: b["high"] for b in warmup if b.get("high") is not None}
    price_scale = tape_scale(pit.split_events(security_id), through=asof)
    effective_known_at = known_at or db_now(conn)
    # one insider read for the request: the buy and sell ledgers and the 13D holder screen share the rows
    insider_rows = episode_insider_rows(
        conn,
        tenant_id=tenant,
        security_id=security_id,
        asof=asof,
        known_at=effective_known_at,
        clock=clock,
    )
    buys, sells = episode_insider_overlays(
        conn,
        tenant_id=tenant,
        security_id=security_id,
        start=floor,
        end=asof,
        asof=asof,
        known_at=effective_known_at,
        clock=clock,
        day_lows=day_lows,
        price_scale=price_scale,
        day_highs=day_highs,
        rows=insider_rows,
    )
    corp_events = episode_corporate_events(
        conn,
        tenant_id=tenant,
        security_id=security_id,
        start=floor,
        end=asof,
        asof=asof,
        known_at=effective_known_at,
        clock=clock,
    )
    stakes = episode_activist_stakes(
        conn,
        tenant_id=tenant,
        security_id=security_id,
        start=floor,
        end=asof,
        asof=asof,
        known_at=effective_known_at,
        clock=clock,
        insider_rows=insider_rows,
    )
    return TickerLookupPriceWindowOut(
        security_id=security_id,
        start=floor,
        end=asof,
        asof=asof,
        source="fact_price_eod",
        bars=[PriceBar(**b) for b in window_bars],
        insider_buys=[InsiderBuyOut(**b) for b in buys],
        insider_sells=[InsiderSellOut(**s) for s in sells],
        corporate_events=[CorporateEventOut(**e) for e in corp_events],
        activist_stakes=[ActivistStakeOut(**s) for s in stakes],
    )


@router.get("/{security_id}", response_model=TickerLookupOut)
def ticker_lookup(
    security_id: UUID,
    asof: AsofDate = Query(..., description="as-of date; nothing public after it is read"),
    conn: psycopg.Connection = Depends(get_conn),
    workspace: UUID = Depends(get_workspace),
    user: CurrentUser = Depends(require_user),
) -> TickerLookupOut:
    """Everything the platform holds about one company at the as-of: its identity and approximate market cap, the
    counted cards it sits on and its part in each (the recorded call in effect), the triggers the recorded calls
    show on it over the last 365 days, its tape (the display members' readings), its filings and catalyst facts,
    the catalysts of its cards, its Workbench scoring meters and shared platform values, and the operator's logged
    decisions on it. A past as-of reads what was public by the end of that date (a roster row added or a filing
    filed after it never appears). Display only; 404 for an unknown id."""
    mclock = market_clock()
    known_at, clock = serve_view(asof, night=mclock.night)
    if master.get(conn, security_id) is None:
        raise HTTPException(status_code=404, detail="no company with this id")
    # F2: a card catalyst is "passed" when it is dated before the countdown origin (the action day when live)
    origin = countdown_origin(asof, mclock)
    # the clock is part of the key: the same date read live today and on the public clock tomorrow are two reads.
    # The origin is not (it only moves the catalysts' passed flag, which is read live below)
    got = cached(
        conn,
        SLUG,
        (str(security_id), clock),
        asof,
        lambda: read_lookup(conn, security_id, asof, known_at, clock, workspace=workspace),
        workspace=workspace,
    )
    decisions_asof = serve_decisions_asof(asof, mclock)
    # the exclusions, card catalysts, decisions, scoring meters, and shared values are read live on every request
    excluded, catalysts, decisions = read_live_entries(
        conn,
        security_id,
        asof,
        known_at,
        clock,
        origin,
        workspace=workspace,
        decisions_asof=decisions_asof,
    )
    page = with_live_entries(got.value, excluded, catalysts, decisions)
    scored_out, shared_values, live_catalysts = read_company_extras(
        conn, security_id, asof, known_at, clock, workspace=workspace, user_id=user.id
    )
    payload = asdict(page)
    payload.pop("insider_history", None)
    history = page.insider_history
    for cf in payload["catalyst_facts"]:
        cf["live"] = (cf["date"], cf["headline"]) in live_catalysts
    return TickerLookupOut.model_validate(
        {
            **payload,
            "asof": asof,
            "clock": clock,
            "scored": scored_out,
            "shared_values": shared_values,
            "insider_history_flag": (
                None
                if history is None
                else TickerLookupInsiderHistoryOut(
                    cutoff=history.cutoff,
                    note=history.note,
                    reason=insider_history.reason(history),
                    clears=insider_history.clears(history),
                )
            ),
            "cache": got.status,
            "compute_ms": got.compute_ms,
        }
    )
