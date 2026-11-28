"""The Chain Wave dashboard's API (``docs/dashboards/chain-wave.md``): one card's links in chain order, week by week
against SPY, with its counting names and one row per context role, at the as-of dial. It READS the cards that
existed by the as-of (``dashboards/baskets.py``), the picked card's roster as of the as-of (``thesis_repo.get_asof``),
every company's closes and SPY's on the public clock and the price flags, and hands them to the pure compute in
``dashboards/chain_wave.py`` (the line math is the shared ``dashboards/series.py``). Every row's 52 weeks are
computed once per (card, clock, as-of) in the shared dashboard cache (``dashboards/cache.py``,
``docs/DASHBOARDS.md`` rule 7); the window and the Context/Bench toggle are sliced per request. Its wire models live
here, not in ``app/schemas_api.py`` (rule 8).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import asdict
from datetime import date, datetime
from enum import IntEnum
from typing import Literal
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict

from app.deps import get_conn, get_workspace
from dashboards.baskets import (  # noqa: F401  (CardChoice: re-exported under its old name)
    CardChoice,
    CardsRead,
    cards_as_of,
    memberships_of,
    per_company,
    picker_cards,
    price_flags,
    resolved_ids,
)
from dashboards.cache import Cached, cached
from dashboards.chain_wave import (
    BENCHMARK,
    READOUT_WEEKS,
    THIN_BELOW,
    WINDOWS,
    PlaybookCardSpec,
    PlaybookChoice,
    PlaybooksRead,
    PlaybookWaveInputs,
    WaveInputs,
    playbook_wave_inputs,
    wave_inputs,
)
from dashboards.chain_wave import chain_wave as compute_chain_wave
from dashboards.chain_wave import (
    playbook_chain_wave as compute_playbook_chain_wave,
)
from domain.enums import ContextRole
from domain.market_time import serve_view
from domain.scopes import DATA_TENANT_ID
from domain.text_types import AsofDate
from repositories import playbook_repo, thesis_repo
from signals.base import PointInTimeData
from signals.display import trailing_returns
from signals.horizons import display_bounds

router = APIRouter(prefix="/chain-wave")

SLUG = "chain-wave"
# calendar days of bars read per company and for SPY: the Cockpit's own 1Y-return lookback (the Narrative Index's
# and the Rotation Quadrant's), comfortably past the 53 weeks the 52 columns read
LOOKBACK_DAYS = trailing_returns.LOOKBACK_DAYS


class ChainWaveWeeks(IntEnum):
    """The window: the last 13, 26 or 52 week columns."""

    W13 = 13
    W26 = 26
    W52 = 52


Gap = Literal["no_session", "not_started", "no_return", "no_spy"]


class _Wire(BaseModel):
    # read straight off the compute's frozen dataclasses
    model_config = ConfigDict(from_attributes=True)


class ChainWaveCardOut(_Wire):
    """A card in the picker: its name and its real links today (Context and Bench not counted)."""

    thesis_id: UUID
    name: str
    links: int


class ChainWaveCardsOut(_Wire):
    """The picker: the cards counted at the as-of (the live cards that existed by then), A→Z. ``cache`` /
    ``compute_ms`` = whether the list came from the shared dashboard cache and how long it took when computed.
    """

    asof: date
    live_cards: int
    not_yet_created: int
    cards: list[ChainWaveCardOut]
    cache: Literal["hit", "computed"]
    compute_ms: int


class ChainWaveWeekOut(_Wire):
    """One week column: its Monday, its first and last session (``close``, the week's close) and how many sessions
    it holds (0 = none). ``to_date`` = the as-of's week, with the as-of before its Friday."""

    monday: date
    first_session: date | None
    close: date | None
    sessions: int
    to_date: bool


class ChainWaveCellOut(_Wire):
    """One week of a row. ``diff`` = the row's weekly return minus SPY's, in percentage points (``null`` = "—",
    ``gap`` says why: ``no_session`` no session that week, ``not_started`` the line had not started by last week's
    close, ``no_return`` no name contributed a daily return that week, ``no_spy`` SPY had no return that week).
    ``ret`` / ``spy`` = the two weekly returns in percent; ``names`` = names contributing a daily return that week.
    On the SPY row ``ret`` is SPY's own return and ``diff`` is null."""

    diff: float | None
    ret: float | None
    spy: float | None
    names: int
    gap: Gap | None


class ChainWaveMemberOut(_Wire):
    """One company on a row, each once. ``key`` = its ``security_id`` (``ticker:<T>`` for a basket row with no
    resolved security). ``ticker`` = its ticker on the card (the Cockpit's ``?name=`` key). ``flag`` = why it is
    left out (a flagged price history); ``priced`` = a daily return in one of the window's weeks. ``cells`` = its
    own weekly return vs SPY over the window; empty when never read (flagged, or no resolved security).
    """

    key: str
    ticker: str
    security_id: UUID | None
    flag: str | None
    priced: bool
    cells: list[ChainWaveCellOut]


class ChainWaveRowOut(_Wire):
    """One row. ``kind``: ``link`` (a real link today, chain order), ``old_link`` (a roster link that is not on the
    card today), ``no_link``, ``silent`` (Context / Bench, only with the toggle), ``counting`` (every company that
    counts toward the call) or ``role`` (``role``: one context role, Context and Bench names included). ``label`` =
    the link's label (``role`` rows: the role's value). ``names`` = companies, each once (flagged and unresolved
    included); ``priced`` = of those, priced in the window; ``thin`` = fewer than ``thin_below`` priced.
    """

    key: str
    kind: Literal["link", "old_link", "no_link", "silent", "counting", "role"]
    label: str
    role: ContextRole | None
    names: int
    priced: int
    thin: bool
    cells: list[ChainWaveCellOut]
    members: list[ChainWaveMemberOut]


class ChainWaveReadoutOut(_Wire):
    """Only when the card has payers: over the last ``weeks`` week columns (from the close ``start`` to the last
    session ``end``), the payers' line and the counting names' line, each minus SPY's, in pp (``null`` = "—").
    """

    weeks: int
    start: date | None
    end: date | None
    payers: float | None
    counting: float | None


class ChainWaveFlaggedOut(_Wire):
    """A company on the card left out of every line: its data flags reach its price readings at the as-of (the
    reason the Cockpit grays its price cells). ``reason`` = the flags' labels."""

    security_id: UUID
    ticker: str
    reason: str


class ChainWaveOut(_Wire):
    """One card's grid for one window: ``week_columns`` oldest first; ``spy`` = SPY's own weekly return per week;
    ``rows`` in page order (the chain in today's link order, then Counting names, then one row per role set:
    payers, counter-case, direct read, participant, financier, benchmark). ``sessions`` = daily returns read
    (``first_session`` → ``last_session``); ``session_source`` = where the calendar came from (SPY's tape, or the
    companies' bars when SPY has none). ``roster_fallback`` = no roster snapshot by the as-of: today's roster stands
    in. ``cache`` / ``compute_ms`` = whether the 52 weeks came from the shared dashboard cache and how long they
    took when computed."""

    asof: date
    thesis_id: UUID
    thesis_name: str
    weeks: int
    include_silent: bool
    roster_fallback: bool
    links_today: int
    basket_rows: int
    silent_rows: int
    unresolved_rows: int
    sessions: int
    first_session: date | None
    last_session: date | None
    session_source: Literal["benchmarks", "companies", "none"]
    spy_available: bool
    week_columns: list[ChainWaveWeekOut]
    spy: list[ChainWaveCellOut]
    rows: list[ChainWaveRowOut]
    readout: ChainWaveReadoutOut | None
    flagged: list[ChainWaveFlaggedOut]
    roles_set: int
    windows: list[int]
    thin_below: int
    readout_weeks: int
    cache: Literal["hit", "computed"]
    compute_ms: int


class ChainWavePlaybookChoiceOut(_Wire):
    """One active Umbrella Playbook in the Chain Wave picker."""

    playbook_id: UUID
    name: str
    cards: int
    total_cards: int


class ChainWavePlaybooksOut(_Wire):
    """The Playbook picker: active Playbooks in the caller's workspace, A→Z."""

    asof: date
    playbooks: list[ChainWavePlaybookChoiceOut]


class ChainWavePlaybookRowOut(_Wire):
    """One row of a Playbook's wave: either a sibling card in capital-rotation order (``card``) or the
    umbrella's deduped companies combined (``all``)."""

    key: str
    kind: Literal["card", "all"]
    thesis_id: UUID | None
    label: str
    order: int | None
    role_note: str | None
    roster_fallback: bool
    names: int
    priced: int
    thin: bool
    cells: list[ChainWaveCellOut]
    members: list[ChainWaveMemberOut]


class ChainWavePlaybookOut(_Wire):
    """One Umbrella Playbook's ordered sibling cards plotted week-by-week vs SPY (display only)."""

    asof: date
    playbook_id: UUID
    playbook_name: str
    weeks: int
    include_silent: bool
    cards_total: int
    cards_counted: int
    cards_not_yet_created: int
    roster_fallback_cards: int
    basket_rows: int
    silent_rows: int
    unresolved_rows: int
    sessions: int
    first_session: date | None
    last_session: date | None
    session_source: Literal["benchmarks", "companies", "none"]
    spy_available: bool
    week_columns: list[ChainWaveWeekOut]
    spy: list[ChainWaveCellOut]
    rows: list[ChainWavePlaybookRowOut]
    flagged: list[ChainWaveFlaggedOut]
    windows: list[int]
    thin_below: int
    cache: Literal["hit", "computed"]
    compute_ms: int


# --- the reads (SELECT only, through the point-in-time view) -----------------------------------------------


# the picker is the shared basket read (``baskets.picker_cards``); ``read_cards`` is its old name here (the tests
# stub it on this module)
read_cards = picker_cards


def _closes(
    conn: psycopg.Connection,
    sids: Sequence[UUID],
    asof: date,
    known_at: datetime | None,
    clock: Literal["record", "public"],
    *,
    workspace: UUID,
) -> dict[UUID, dict[date, float]]:
    """Each company's ``{day: close}`` up to the as-of, from the same point-in-time view the Cockpit's
    ``/display-signals`` builds (``known_at`` + ``clock`` from ``serve_view``)."""
    return per_company(
        conn,
        sids,
        asof,
        known_at,
        clock,
        lambda pit, sid: {
            b["d"]: float(b["close"])
            for b in pit.price_history(sid, lookback_days=LOOKBACK_DAYS)
            if b.get("close") is not None
        },
        workspace=workspace,
        piece=f"closes.{LOOKBACK_DAYS}d",
    )


def _spy(
    conn: psycopg.Connection,
    asof: date,
    known_at: datetime | None,
    clock: Literal["record", "public"],
    *,
    workspace: UUID,
) -> dict[date, float]:
    """SPY's ``{day: close}`` (``pit.benchmark_prices``; empty = no tape at the as-of)."""
    pit = PointInTimeData(
        conn,
        asof=asof,
        known_at=known_at,
        data_tenant=DATA_TENANT_ID,
        bounds=display_bounds(),
        clock=clock,
        workspace=workspace,
    )
    return {
        b["d"]: float(b["close"])
        for b in pit.benchmark_prices(BENCHMARK, lookback_days=LOOKBACK_DAYS)
        if b.get("close") is not None
    }


def read_inputs(
    conn: psycopg.Connection,
    thesis_id: UUID,
    asof: date,
    known_at: datetime | None,
    clock: Literal["record", "public"],
    *,
    workspace: UUID,
) -> WaveInputs:
    """The heavy read the cache holds: the card's roster as of the as-of (``baskets.cards_as_of``'s rule for one
    card: the live view reads today's roster, a past view the latest snapshot by ``known_at``, today's roster
    standing in before the first one), every company's closes and price flags (Context and Bench included: the
    role rows read them and the toggle is sliced per request), SPY's closes, built into every row's 52 weeks.
    """
    if known_at is None:
        card, fallback = thesis_repo.get(conn, thesis_id, workspace=workspace), False
    else:
        fallback = not thesis_repo.snapshot_exists_asof(conn, thesis_id, known_at)
        card = thesis_repo.get_asof(conn, thesis_id, known_at, workspace=workspace)
    if card is None:
        raise HTTPException(status_code=404, detail="card not counted at this as-of")
    memberships = memberships_of([card])
    sids = resolved_ids(memberships)
    return wave_inputs(
        thesis_id=card.id,
        thesis_name=card.name,
        segments=[s.label for s in card.segments],
        memberships=memberships,
        closes=_closes(conn, sids, asof, known_at, clock, workspace=workspace),
        spy=_spy(conn, asof, known_at, clock, workspace=workspace),
        asof=asof,
        roster_fallback=fallback,
        flagged=price_flags(conn, sids, asof, known_at=known_at, clock=clock, workspace=workspace),
    )


def read_playbook_inputs(
    conn: psycopg.Connection,
    pb: playbook_repo.Playbook,
    asof: date,
    known_at: datetime | None,
    clock: Literal["record", "public"],
    include_silent: bool,
    *,
    workspace: UUID,
) -> PlaybookWaveInputs:
    """The heavy read for one Playbook's wave: counted sibling cards in capital-rotation order, their
    as-of rosters (via ``cards_as_of``), every company's closes and price flags, and SPY's closes.
    """
    counted = cards_as_of(conn, asof, known_at, workspace=workspace)
    counted_by_id = {c.id: c for c in counted.cards}
    live_ids = {t.id for t in thesis_repo.list_all(conn, workspace=workspace)}

    live_pb_cards = [pc for pc in pb.cards if pc.thesis_id in live_ids]
    # track which sibling cards fell back to today's roster on a past view
    snaps = (
        thesis_repo.snapshots_asof_for(
            conn, [pc.thesis_id for pc in live_pb_cards if pc.thesis_id in counted_by_id], known_at
        )
        if known_at is not None
        else {}
    )
    specs: list[PlaybookCardSpec] = []
    not_yet = 0
    order = 0
    for pc in live_pb_cards:
        card = counted_by_id.get(pc.thesis_id)
        if card is None:
            not_yet += 1
            continue
        order += 1
        specs.append(
            PlaybookCardSpec(
                thesis_id=card.id,
                thesis_name=card.name,
                order=order,
                position=pc.position,
                role_note=pc.role_note,
                memberships=memberships_of([card]),
                roster_fallback=known_at is not None and card.id not in snaps,
            )
        )

    all_ms = [m for s in specs for m in s.memberships if include_silent or not m.silent]
    sids = resolved_ids(all_ms)
    return playbook_wave_inputs(
        playbook_id=pb.id,
        playbook_name=pb.name,
        cards=specs,
        closes=_closes(conn, sids, asof, known_at, clock, workspace=workspace),
        spy=_spy(conn, asof, known_at, clock, workspace=workspace),
        asof=asof,
        include_silent=include_silent,
        cards_total=len(live_pb_cards),
        cards_not_yet_created=not_yet,
        flagged=price_flags(conn, sids, asof, known_at=known_at, clock=clock, workspace=workspace),
    )


def _cards(
    conn: psycopg.Connection, asof: date, clock: Literal["record", "public"], *, workspace: UUID
) -> Cached[CardsRead]:
    return cached(
        conn,
        SLUG,
        ("cards", clock),
        asof,
        lambda: read_cards(conn, asof, workspace=workspace),
        workspace=workspace,
    )


@router.get("/cards", response_model=ChainWaveCardsOut)
def chain_wave_cards(
    asof: AsofDate = Query(
        ..., description="as-of date; only the cards that existed by then are listed"
    ),
    conn: psycopg.Connection = Depends(get_conn),
    workspace: UUID = Depends(get_workspace),
) -> ChainWaveCardsOut:
    """The card picker: the live cards that existed by the as-of, A→Z, each with its link count today. Display
    only."""
    _, clock = serve_view(asof)
    got = _cards(conn, asof, clock, workspace=workspace)
    return ChainWaveCardsOut.model_validate(
        {
            "asof": asof,
            "live_cards": got.value.live_cards,
            "not_yet_created": got.value.not_yet_created,
            "cards": [asdict(c) for c in got.value.cards],
            "cache": got.status,
            "compute_ms": got.compute_ms,
        }
    )


@router.get("/playbooks", response_model=ChainWavePlaybooksOut)
def chain_wave_playbooks(
    asof: AsofDate = Query(
        ..., description="as-of date; card counts reflect live cards that existed by then"
    ),
    conn: psycopg.Connection = Depends(get_conn),
    workspace: UUID = Depends(get_workspace),
) -> ChainWavePlaybooksOut:
    """The Playbook picker: active Umbrella Playbooks in the caller's workspace, A→Z, with how many of
    their live sibling cards existed by the as-of. Display only."""
    _, clock = serve_view(asof)
    counted_ids = {c.thesis_id for c in _cards(conn, asof, clock, workspace=workspace).value.cards}
    live_ids = {t.id for t in thesis_repo.list_all(conn, workspace=workspace)}
    pbs = playbook_repo.list_playbooks(conn, workspace, include_archived=False)
    choices = PlaybooksRead(
        playbooks=tuple(
            PlaybookChoice(
                playbook_id=pb.id,
                name=pb.name,
                cards=sum(1 for c in pb.cards if c.thesis_id in counted_ids),
                total_cards=sum(1 for c in pb.cards if c.thesis_id in live_ids),
            )
            for pb in pbs
        )
    )
    return ChainWavePlaybooksOut.model_validate(
        {
            "asof": asof,
            "playbooks": [asdict(c) for c in choices.playbooks],
        }
    )


@router.get("/playbook/{playbook_id}", response_model=ChainWavePlaybookOut)
def chain_wave_playbook(
    playbook_id: UUID,
    asof: AsofDate = Query(..., description="as-of date; no price published after it is read"),
    weeks: ChainWaveWeeks = Query(ChainWaveWeeks.W26, description="the window: 13 | 26 | 52 weeks"),
    include_silent: bool = Query(
        False, description="include Context and Bench names in each sibling card's weekly return"
    ),
    conn: psycopg.Connection = Depends(get_conn),
    workspace: UUID = Depends(get_workspace),
) -> ChainWavePlaybookOut:
    """One Umbrella Playbook's ordered sibling cards plotted week-by-week vs SPY in capital-rotation order
    (#1 -> #2 -> #3 ...), plus an umbrella summary row with each company counted once. Display only; 404
    when the Playbook is absent, archived, or belongs to another workspace."""
    known_at, clock = serve_view(asof)
    pb = playbook_repo.get_playbook(conn, playbook_id, workspace)
    if pb is None or pb.archived_at is not None:
        raise HTTPException(status_code=404, detail="playbook not found")
    # Include the playbook's revision and ordered card signature in the cache key so reorders/edits
    # immediately recompute while repeated window slices hit cache cleanly (Rule 7).
    card_sig = tuple((str(c.thesis_id), c.position, c.role_note or "") for c in pb.cards)
    got = cached(
        conn,
        SLUG,
        ("playbook", str(playbook_id), pb.updated_at.isoformat(), card_sig, include_silent, clock),
        asof,
        lambda: read_playbook_inputs(
            conn, pb, asof, known_at, clock, include_silent, workspace=workspace
        ),
        workspace=workspace,
    )
    page = compute_playbook_chain_wave(got.value, asof=asof, weeks=int(weeks))
    return ChainWavePlaybookOut.model_validate(
        {
            **asdict(page),
            "windows": list(WINDOWS),
            "thin_below": THIN_BELOW,
            "cache": got.status,
            "compute_ms": got.compute_ms,
        }
    )


@router.get("/{thesis_id}", response_model=ChainWaveOut)
def chain_wave(
    thesis_id: UUID,
    asof: AsofDate = Query(..., description="as-of date; no price published after it is read"),
    weeks: ChainWaveWeeks = Query(ChainWaveWeeks.W26, description="the window: 13 | 26 | 52 weeks"),
    include_silent: bool = Query(
        False, description="add Context and Bench as the last two chain rows"
    ),
    conn: psycopg.Connection = Depends(get_conn),
    workspace: UUID = Depends(get_workspace),
) -> ChainWaveOut:
    """One card's links in chain order, week by week: each cell is the link's equal-weighted weekly return
    (rebalanced daily) minus SPY's, in percentage points, so a move traveling along the chain shows as a
    diagonal. Below the chain, its counting names and one row per context role (payers first), each with its
    companies' own weekly cells. A name whose data flags reach its price readings is left out of every line and
    listed. Display only; a past as-of reads what was public by the end of that date. 404 when the card is not
    counted at the as-of."""
    known_at, clock = serve_view(asof)
    if not any(
        c.thesis_id == thesis_id for c in _cards(conn, asof, clock, workspace=workspace).value.cards
    ):
        raise HTTPException(status_code=404, detail="card not counted at this as-of")
    # the clock is part of the key: the same date read live today and on the public clock tomorrow are two
    # reads (a new run clears the cache anyway; this holds even on a night with no run)
    got = cached(
        conn,
        SLUG,
        (str(thesis_id), clock),
        asof,
        lambda: read_inputs(conn, thesis_id, asof, known_at, clock, workspace=workspace),
        workspace=workspace,
    )
    page = compute_chain_wave(got.value, asof=asof, weeks=int(weeks), include_silent=include_silent)
    return ChainWaveOut.model_validate(
        {
            **asdict(page),
            "windows": list(WINDOWS),
            "thin_below": THIN_BELOW,
            "readout_weeks": READOUT_WEEKS,
            "cache": got.status,
            "compute_ms": got.compute_ms,
        }
    )
