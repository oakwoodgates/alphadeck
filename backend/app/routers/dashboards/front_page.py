"""The Front Page dashboard's API (``docs/dashboards/front-page.md``): one GET, the recorded night at the as-of dial
told as stories. It reads the live cards, the ``calls`` log, the roster snapshots, the companies' closes, splits and
price flags, and hands them to the pure compute in ``dashboards/front_page``, where every rule lives. The changes are
What Changed's own, through that page's readers, so the two pages cannot disagree.
"""

from __future__ import annotations

import logging
from datetime import date, datetime
from typing import Literal
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, ValidationError

from app.deps import get_conn, get_workspace
from app.routers.dashboards.what_changed import _in_effect, _previous_night
from dashboards.baskets import PriceFlagRead, cards_that_existed, per_company, read_price_flags
from dashboards.cache import cached
from dashboards.front_page import (
    BENCHMARK,
    CALENDAR_SESSIONS,
    SLUG,
    FrontPage,
    FrontPageInputs,
    LeadKind,
    LeftCode,
    LoggedCard,
    Side,
    Tier,
    changed_companies,
    front_page,
    leaving_rows,
)
from dashboards.front_page.figures import LevelKind
from dashboards.front_page.prices import GapCode, Tape
from dashboards.nights import LogRow
from dashboards.series import Series, session_calendar
from dashboards.what_changed import (
    Change,
    Since,
    SinceMode,
    SinceOutOfRange,
    baseline_date,
    parse_since,
    security_ids,
)
from domain.call import CallCard
from domain.enums import Kind, State
from domain.links import HttpUrlOut
from domain.market_time import (
    countdown_origin,
    known_at_for_asof,
    market_clock,
    market_tz,
    serve_view,
)
from domain.scopes import DATA_TENANT_ID
from domain.splits import listed_from_row
from domain.text_types import AsofDate
from domain.thesis import is_silent
from repositories import thesis_repo
from securities import master
from signals.base import PointInTimeData
from signals.horizons import display_bounds

router = APIRouter(prefix="/front-page")
_log = logging.getLogger(__name__)

TAPE_PIECE = "front-page.tape"

# The calls-log reads beyond What Changed's own: plain SELECTs scoped to the cards' ids and bounded by the as-of.
_SPAN_SQL = (
    "SELECT min(asof) AS first, max(asof) AS latest FROM calls "
    "WHERE thesis_id = ANY(%s) AND asof <= %s"
)
_RUN_SQL = (
    "SELECT thesis_id, asof, seq, reconstructed, state, "
    "COALESCE(jsonb_path_query_array(card, '$.armed_members[*].security_id'), '[]'::jsonb) AS armed_ids "
    "FROM calls WHERE thesis_id = ANY(%s) AND asof <= %s ORDER BY thesis_id, asof DESC, seq DESC"
)
# the rows a name left between, each with when it was recorded: which roster it was computed from
_LOGGED_SQL = (
    "SELECT thesis_id, asof, seq, recorded_at, card FROM calls "
    "WHERE thesis_id = ANY(%s) AND seq = ANY(%s)"
)


# --- the wire models --------------------------------------------------------------------------------------------


class _Wire(BaseModel):
    # read straight off the compute's frozen dataclasses
    model_config = ConfigDict(from_attributes=True)


class FrontPageGapOut(_Wire):
    """Why a reading is not shown, in its own spot. ``on`` = the day the code is about (the last close, a split's
    step, a bar in doubt); ``closes`` = how many closes there are, for ``few_closes``."""

    code: GapCode
    on: date | None
    closes: int | None


class FrontPageMoveOut(_Wire):
    """A return as a fraction of one, or the ``gap`` that stands in for it."""

    ret: float | None
    gap: FrontPageGapOut | None


class FrontPageChartOut(_Wire):
    """The last closes, oldest first, or the ``gap`` that stands in for them. ``ends_early`` = the last close is
    older than the night's session."""

    closes: list[float]
    first: date | None
    last: date | None
    ends_early: bool
    gap: FrontPageGapOut | None


class FrontPageTellingOut(_Wire):
    """The company told from one of its tiers. ``event`` = the place in ``events`` of the signal behind it, ``null``
    when no signal of the night is. ``level`` = that signal's level on the chart's price scale, for the headline and
    the chart alike (``level_adjusted`` = a split since then moved it); ``level_gap`` = why a recorded level is not
    shown."""

    tier: Tier
    event: int | None
    level: float | None
    level_kind: LevelKind | None
    average_days: int | None
    level_adjusted: bool
    level_gap: FrontPageGapOut | None


class FrontPageFiguresOut(_Wire):
    """What the record states about one signal, each ``null`` when it does not. ``ret``, ``median``, ``growth`` and
    ``prior_growth`` are fractions of one; ``pct_of_class`` and ``share_growth_pct`` are percents. ``level`` = the
    price the signal is measured against, ``average_days`` long when it is an ``average``. ``close`` and ``level``
    are as recorded that night, on that night's price scale."""

    close: float | None
    level: float | None
    level_kind: LevelKind | None
    average_days: int | None
    volume: float | None
    volume_backed: bool | None
    ret: float | None
    median: float | None
    usd: float | None
    people: int | None
    senior: bool | None
    filer: str | None
    pct_of_class: float | None
    form: str | None
    item: str | None
    item_words: str | None
    growth: float | None
    prior_growth: float | None
    share_growth_pct: float | None
    quarters: int | None
    principal_usd: float | None


class FrontPageSourceOut(_Wire):
    source: str
    ref: str
    url: HttpUrlOut


class FrontPageEventOut(_Wire):
    """One signal's change on a company, once for all the cards in ``thesis_ids`` that show it in the same words.
    ``label`` = the record's own sentence. ``entry`` = an entry signal, else a risk. ``news`` = it rests on a filing
    or other company news, not on prices. ``continuing`` = the card already had this fall on the earlier night.
    """

    change: Change
    kind: Kind
    on: date | None
    previous_on: date | None
    label: str
    entry: bool
    news: bool
    continuing: bool
    figures: FrontPageFiguresOut
    sources: list[FrontPageSourceOut]
    thesis_ids: list[UUID]


class FrontPageLeftReasonOut(_Wire):
    """One line of the record behind a leaving. ``effect`` = the withheld name's recorded effect, ``null`` for a
    signal that stopped and for a risk stated without blame."""

    kind: Kind
    label: str
    figures: FrontPageFiguresOut
    sources: list[FrontPageSourceOut]
    effect: Literal["blocked", "de_armed"] | None
    on: date | None


class FrontPageLeftOut(_Wire):
    """Why a name left a card's armed list, from the record of the night it left (``unknown`` = the record does not
    say), and its run there: from ``armed_on``, ``sessions`` long, ``over`` = the run reaches the start of the record,
    so it may be longer. ``since`` = the return from ``armed_on`` to the page's session.

    Two facts stand beside the reason without blame: ``off_since`` = it was off the card's voting names by the end of
    the page's night; ``window_ended`` = a name taken off the card had an entry window that ended by itself, and when.
    """

    code: LeftCode
    reasons: list[FrontPageLeftReasonOut]
    left_on: date | None
    armed_on: date | None
    sessions: int | None
    over: bool
    since: FrontPageMoveOut
    off_since: bool
    window_ended: date | None


class FrontPageSignalOut(_Wire):
    """A recorded signal that is not a line of the night. ``label`` = the record's own sentence, ``on`` = its date."""

    kind: Kind
    label: str
    figures: FrontPageFiguresOut
    sources: list[FrontPageSourceOut]
    on: date | None


class FrontPageOnCardOut(_Wire):
    """A company's place on one card where it has a line. ``tier`` and ``side`` place its square on the Night map.

    On a card it newly armed on, two facts of the record, stated without blame: ``earlier`` = what it is armed on that
    had already fired on the earlier night; ``lifted`` = the risks that night's card had on it and this one does not.
    """

    thesis_id: UUID
    changes: list[Change]
    armed: bool
    tier: Tier
    side: Side
    left: FrontPageLeftOut | None
    earlier: list[FrontPageSignalOut]
    lifted: list[FrontPageSignalOut]


class FrontPageCompanyOut(_Wire):
    """One story: a company with at least one line, in one tier. ``name`` = ``registered_name`` without its legal
    tail. ``told`` = one telling per tier it has on any card, its own tier's first. ``also_armed_on`` = the cards it
    is armed on with no line tonight."""

    security_id: UUID
    ticker: str | None
    name: str | None
    registered_name: str | None
    tier: Tier
    move: FrontPageMoveOut
    chart: FrontPageChartOut
    told: list[FrontPageTellingOut]
    cards: list[FrontPageOnCardOut]
    also_armed_on: list[UUID]
    events: list[FrontPageEventOut]


class FrontPageKeyOut(_Wire):
    label: str
    turned: bool


class FrontPageWindowOut(_Wire):
    """A card's date coming due: ``days`` from the action day, ``null`` on an exit-by reached."""

    on: date
    days: int | None


class FrontPageCardOut(_Wire):
    """One live card whose call could be read. ``new`` = it had no call on the earlier night; ``not_compared`` = that
    call would not load; on both the ``_before`` fields are ``null``. ``lines`` = its lines on What Changed.
    """

    thesis_id: UUID
    name: str
    short_name: str
    state: State
    state_before: State | None
    armed: int
    armed_before: int | None
    new: bool
    not_compared: bool
    reconstructed: bool
    keys: list[FrontPageKeyOut]
    entry_window: FrontPageWindowOut | None
    exit_by: FrontPageWindowOut | None
    lines: int


class FrontPageCountsOut(_Wire):
    """The night in numbers, each a count of companies unless it says cards. A card that would not load on either
    night is in no side of a sum.

    - ``armed_before + entered - left == armed``
    - ``newly_armed - newly_armed_already + entered_on_new_cards == entered``
    - ``left_armed - left_still_armed == left``
    """

    armed: int
    armed_before: int | None  # ``null`` = no card was compared
    entered: int
    entered_on_new_cards: int
    left: int
    newly_armed: int  # armed on any card it was not armed on before
    newly_armed_already: int  # of those, armed on another card already
    left_armed: int  # left any card's armed list
    left_still_armed: int  # of those, still armed on another card
    cards_into_armed: int
    cards_out_of_armed: int
    tiers: dict[Tier, int]


class FrontPageNightOut(_Wire):
    night: date
    armed: int
    cards: int


class FrontPageLeadOut(_Wire):
    """The lead: ``thesis_id`` = the card it is about, ``null`` when one company leads. ``broke_out`` = how many of a
    newly armed lead's names armed on a breakout dated since the earlier night; ``why`` = how many left per reason,
    one company counted once per card it left."""

    kind: LeadKind
    thesis_id: UUID | None
    company_ids: list[UUID]
    broke_out: int
    why: dict[LeftCode, int]


class FrontPageNewsOut(_Wire):
    security_id: UUID
    event: int


class FrontPageCardRefOut(_Wire):
    thesis_id: UUID
    thesis_name: str


class FrontPageOut(_Wire):
    """The whole page. Every line What Changed has for the same two nights is here. ``companies`` and ``cards`` come
    in page order."""

    asof: date
    since: SinceMode
    since_date: date | None
    first_recorded: date | None
    not_yet_created: int
    latest: date | None  # the newest recorded night on or before the as-of; ``null`` = none
    baseline: date | None  # the night it is compared with; ``null`` = no earlier one
    session: date | None  # the session the day's moves are of
    opens_on: date | None  # the session a live view is for; ``null`` on a past one
    live_cards: int
    cards_with_change: int
    lines: int  # the lines What Changed has
    unrecorded: list[FrontPageCardRefOut]  # cards with no recorded call
    unreadable: list[FrontPageCardRefOut]  # cards whose newest call would not load
    baseline_unreadable: list[FrontPageCardRefOut]  # cards whose earlier call would not load
    counts: FrontPageCountsOut
    nights: list[FrontPageNightOut]
    lead: FrontPageLeadOut | None
    news: list[FrontPageNewsOut]  # the night's new filing signals, in their own order
    cards: list[FrontPageCardOut]
    companies: list[FrontPageCompanyOut]
    cache: Literal["hit", "computed"]
    compute_ms: int


# --- the reads (SELECT only) ------------------------------------------------------------------------------------


def read_span(
    conn: psycopg.Connection, ids: list[UUID], asof: date
) -> tuple[date | None, date | None]:
    """``(first, latest)``: the first and the newest recorded night across ``ids`` on or before the as-of."""
    if not ids:
        return None, None
    with conn.cursor() as cur:
        cur.execute(_SPAN_SQL, (ids, asof))
        row = cur.fetchone()
    return row["first"], row["latest"]


def read_runs(conn: psycopg.Connection, ids: list[UUID], asof: date) -> dict[UUID, list[LogRow]]:
    """Every log row of the cards on or before ``asof``, narrowed to its state and its armed members' ids."""
    out: dict[UUID, list[LogRow]] = {}
    if not ids:
        return out
    with conn.cursor() as cur:
        cur.execute(_RUN_SQL, (ids, asof))
        for r in cur.fetchall():
            out.setdefault(r["thesis_id"], []).append(
                LogRow(
                    asof=r["asof"],
                    seq=r["seq"],
                    reconstructed=r["reconstructed"],
                    state=State(r["state"]),
                    armed_ids=frozenset(UUID(s) for s in r["armed_ids"]),
                )
            )
    return out


def _voting(conn: psycopg.Connection, ids: list[UUID], at: datetime) -> dict[UUID, frozenset[UUID]]:
    """Each card's voting names (no Context, no Bench) on the roster in force at ``at``; a card with no roster
    snapshot by then is absent."""
    return {
        tid: frozenset(m.security_id for m in roster if m.security_id and not is_silent(m))
        for tid, roster in thesis_repo.snapshots_asof_for(conn, ids, at).items()
    }


def read_log(
    conn: psycopg.Connection, wanted: set[tuple[UUID, int]]
) -> dict[tuple[UUID, date], LoggedCard]:
    """The ``wanted`` rows (card, ``seq``) by card and night, each with the voting names of the roster it was recorded
    from: the snapshot in force when the row was written, and never one later than its own night (a row written
    afterwards for a missed night)."""
    if not wanted:
        return {}
    with conn.cursor() as cur:
        cur.execute(_LOGGED_SQL, (list({t for t, _ in wanted}), [q for _, q in wanted]))
        rows = cur.fetchall()
    by_cut: dict[datetime, list[UUID]] = {}
    cuts = [min(r["recorded_at"], known_at_for_asof(r["asof"])) for r in rows]
    for r, at in zip(rows, cuts, strict=True):
        by_cut.setdefault(at, []).append(r["thesis_id"])
    rosters = {at: _voting(conn, tids, at) for at, tids in by_cut.items()}
    out: dict[tuple[UUID, date], LoggedCard] = {}
    for r, at in zip(rows, cuts, strict=True):
        try:
            card: CallCard | None = CallCard.model_validate(r["card"])
        except (
            ValidationError
        ):  # quiet: kept with no card, and the story says its reason is unknown
            card = None
            _log.warning(
                "front_page: unreadable calls row thesis_id=%s seq=%s",
                r["thesis_id"],
                r["seq"],
                exc_info=True,
            )
        tid = r["thesis_id"]
        out[(tid, r["asof"])] = LoggedCard(card, rosters[at].get(tid))
    return out


def read_tape(pit: PointInTimeData, sid: UUID, flag: PriceFlagRead | None) -> Tape:
    """One company's closes (a non-positive one is no bar) and splits, through the point-in-time view."""
    bars = [
        (b["d"], float(b["close"]))
        for b in pit.price_history(sid)
        if b.get("close") is not None and float(b["close"]) > 0
    ]
    return Tape(
        Series(tuple(d for d, _ in bars), tuple(c for _, c in bars)),
        tuple(listed_from_row(r) for r in pit.split_events(sid)),
        flag,
    )


def _read_flags(
    conn: psycopg.Connection,
    sids: list[UUID],
    asof: date,
    known_at: datetime | None,
    clock: Literal["record", "public"],
) -> tuple[dict[UUID, PriceFlagRead], set[UUID]]:
    """The price flags, and the companies whose flags could not be read. A batch that raises is read again one
    company at a time, so one bad history costs only its own company."""
    try:
        return read_price_flags(conn, sids, asof, known_at=known_at, clock=clock), set()
    except psycopg.Error:
        raise
    except Exception:  # noqa: BLE001  # quiet: read again below, one company at a time
        _log.warning("front_page: reading the price flags together failed", exc_info=True)
    flags: dict[UUID, PriceFlagRead] = {}
    failed: set[UUID] = set()
    for sid in sids:
        try:
            flags.update(read_price_flags(conn, [sid], asof, known_at=known_at, clock=clock))
        except psycopg.Error:
            raise
        except Exception:  # noqa: BLE001
            failed.add(sid)
            _log.warning("front_page: the price flags of %s failed", sid, exc_info=True)
    return flags, failed


def read_tapes(
    conn: psycopg.Connection,
    sids: list[UUID],
    asof: date,
    known_at: datetime | None,
    clock: Literal["record", "public"],
    *,
    workspace: UUID,
) -> dict[UUID, Tape]:
    """One tape per company. A company whose own read raises gets a failed tape, which the page words in the
    chart's and the move's spot; a database error still fails the request."""
    flags, unflagged = _read_flags(conn, sids, asof, known_at, clock)

    def read(pit: PointInTimeData, sid: UUID) -> Tape:
        if sid in unflagged:
            return Tape(failed=True)
        try:
            return read_tape(pit, sid, flags.get(sid))
        except psycopg.Error:
            raise
        except (
            Exception
        ):  # noqa: BLE001  # quiet: the company's story says its prices could not be read
            _log.warning("front_page: the price read of %s failed", sid, exc_info=True)
            return Tape(failed=True)

    return per_company(
        conn,
        sids,
        asof,
        known_at,
        clock,
        read,
        workspace=workspace,
        piece=TAPE_PIECE,
        variant=lambda sid: (flags.get(sid), sid in unflagged),
    )


def read_sessions(
    conn: psycopg.Connection,
    asof: date,
    known_at: datetime | None,
    clock: Literal["record", "public"],
    tapes: dict[UUID, Tape],
    *,
    workspace: UUID,
) -> tuple[date, ...]:
    """The market's sessions through the as-of: the benchmark's bar dates."""
    bounds = display_bounds()
    pit = PointInTimeData(
        conn,
        asof=asof,
        known_at=known_at,
        data_tenant=DATA_TENANT_ID,
        bounds=bounds,
        clock=clock,
        workspace=workspace,
    )
    bars = pit.benchmark_prices(BENCHMARK, lookback_days=bounds.get("fact_price_eod"))
    days, _ = session_calendar(
        (b["d"] for b in bars if b.get("close") is not None),
        (d for t in tapes.values() for d in t.series.dates),
        asof,
        CALENDAR_SESSIONS,
    )
    return days


def read_front_page(
    conn: psycopg.Connection,
    asof: date,
    since: Since,
    known_at: datetime | None,
    clock: Literal["record", "public"],
    origin: date,
    *,
    workspace: UUID,
) -> tuple[FrontPage, date | None, int]:
    """``(page, first recorded night, cards created after the as-of)``: the cached read. A live view counts every
    live card, as What Changed does; a past one the cards that existed by its day."""
    theses = thesis_repo.list_all(conn, workspace=workspace)
    later = 0
    if known_at is not None:
        created = thesis_repo.created_at_for(conn, [t.id for t in theses], workspace=workspace)
        theses, later = cards_that_existed(theses, created, asof, market_tz())
    names = {t.id: t.name for t in theses}
    ids = list(names)
    first, latest = read_span(conn, ids, asof)
    previous = (
        _previous_night(conn, ids, latest)
        if latest is not None and since.mode == "last_night"
        else None
    )
    baseline_on = baseline_date(since, latest=latest, previous=previous, first=first)
    now = _in_effect(conn, ids, latest) if latest is not None else {}
    baseline = _in_effect(conn, ids, baseline_on) if baseline_on is not None else {}
    sids = security_ids([*now.values(), *baseline.values()])
    changed = changed_companies(names, now, baseline, latest=latest, baseline_on=baseline_on)
    tapes = read_tapes(conn, changed, asof, known_at, clock, workspace=workspace)
    runs = read_runs(conn, ids, latest) if latest is not None else {}
    page = front_page(
        FrontPageInputs(
            names=names,
            now=now,
            baseline=baseline,
            latest=latest,
            baseline_on=baseline_on,
            asof=asof,
            origin=origin,
            opens_on=origin if known_at is None else None,  # a live view's origin is the action day
            tickers=master.tickers_for(conn, sids),
            registered=master.names_for(conn, changed),
            ciks=master.ciks_for(conn, sids),
            runs=runs,
            log=read_log(conn, leaving_rows(now, baseline, runs)),
            voting=_voting(conn, ids, known_at_for_asof(latest)) if latest is not None else {},
            tapes=tapes,
            sessions=read_sessions(conn, asof, known_at, clock, tapes, workspace=workspace),
        )
    )
    return page, first, later


# --- the route --------------------------------------------------------------------------------------------------


@router.get("", response_model=FrontPageOut)
def front_page_page(
    asof: AsofDate = Query(
        ..., description="as-of date; only what was recorded and public by then is read"
    ),
    since: str = Query(
        "last_night",
        pattern=r"^(last_night|7d|\d{4}-\d{2}-\d{2})$",
        description=(
            "the night to compare with: last_night (the previous recorded night), 7d (7 calendar days before "
            "the newest night) or a YYYY-MM-DD date between the first recorded night and the newest"
        ),
    ),
    conn: psycopg.Connection = Depends(get_conn),
    workspace: UUID = Depends(get_workspace),
) -> FrontPageOut:
    """The newest recorded night at the as-of told as stories: one per company with a change, in tiers, with a lead,
    why a name left Armed, its chart and its day's move, and the night's counts. The changes are What Changed's own
    for the same two nights, and every one of them is here. Display only. A date to compare with after the newest
    recorded night, or before the first, is a 422.
    """
    try:
        choice = parse_since(since)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    mclock = market_clock()
    known_at, clock = serve_view(asof, night=mclock.night)
    origin = countdown_origin(asof, mclock)
    try:
        got = cached(
            conn,
            SLUG,
            (clock, origin, since),
            asof,
            lambda: read_front_page(
                conn, asof, choice, known_at, clock, origin, workspace=workspace
            ),
            workspace=workspace,
        )
    except SinceOutOfRange as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    page, first, later = got.value
    return FrontPageOut.model_validate(
        {
            **{f: getattr(page, f) for f in page.__dataclass_fields__},
            "asof": asof,
            "since": choice.mode,
            "since_date": choice.on,
            "first_recorded": first,
            "not_yet_created": later,
            "cache": got.status,
            "compute_ms": got.compute_ms,
        }
    )
