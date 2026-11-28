"""The cross-card basket read the dashboards share (``docs/DASHBOARDS.md``): which cards count at an as-of and
their rosters then, the membership rows, the four groupings and who counts in each, and the chunked
point-in-time read every company goes through. Built with the Rotation Map, shared since the Cross Radar, so
both read the same cards, rosters and groups the same way (never a second copy of the rule).

The rules, in one place:
- **Which cards.** The live (unarchived) cards that existed by the as-of (``cards_that_existed``); at a past
  as-of each card's roster then (``thesis_repo.get_asof``), today's roster standing in for a card with no
  roster snapshot by then (counted, never hidden).
- **Who counts.** Context and Bench memberships (``is_silent``) are left out unless ``include_silent``; a
  basket row with no resolved security is counted, never grouped (rule 5 / invariant #9).
- **The groups.** Link (one per link of a card; a company in two links of a card counts in both), Business
  type, Sector and Card. Inside a group each company counts ONCE (by ``security_id``), its rows' cards and
  links folded together. A row with no link groups as "Unsegmented" (``None``); a company with no business
  type / sector as "Unclassified" (``None``).
- **The picker.** ``picker_cards``: the counted cards A→Z with their link counts (``card_choices``), the read
  every one-card dashboard starts from.
- **A flagged price history.** ``price_flags``: the companies whose data flags reach their PRICE readings at
  the as-of, each with the flags' labels: the same reader the ``/data-flags`` routes serve
  (``pipeline.data_flags.read_flags``), and the domain's own reach rule: a flag whose ``columns`` (the
  Cockpit cells it reaches, ``domain.data_flags.cells_for``) include a price cell (``PRICE_CELLS``, the
  price group's cells). A price dashboard leaves such a company out rather than chain a bad bar, and names
  it (``flagged_in_view``: each company in view once, by ticker, with its reason): left out, never vanished.

Display only (rule 1): this module READS the cards, their roster snapshots and the point-in-time facts; it
writes nothing.
"""

from __future__ import annotations

import bisect
import threading
import weakref
from collections import OrderedDict
from collections.abc import Callable, Hashable, Iterable, Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import date, datetime, timedelta, tzinfo
from typing import Any, Literal, NamedTuple, TypeVar
from uuid import UUID

import psycopg

from dashboards.cache import get_piece, piece_workspace, put_piece
from domain.data_flags import FEED_STOPPED, KIND_LABEL, PRICE_CELLS, DataFlag
from domain.market_time import market_tz
from domain.scopes import DATA_TENANT_ID
from domain.settings import get_settings
from domain.thesis import SILENT_LABELS, Thesis, is_silent
from pipeline import data_flags as flags_reader
from pipeline.backfill import thesis_existed_on
from repositories import thesis_repo
from securities import master
from signals.base import PointInTimeData
from signals.display import registered_display_members
from signals.display.base import DisplayMember, DisplayPointInTimeData, DisplaySignal
from signals.horizons import display_bounds

GroupBy = Literal["link", "business_type", "sector", "card"]
GROUP_BYS: tuple[GroupBy, ...] = ("link", "business_type", "sector", "card")

# Companies per point-in-time view. One view over all ~1,500 companies would hold every company's whole
# bounded price window (~630 calendar days) in memory at once; a view per chunk reads the same rows (the
# prefetch scope only batches the reads, it never changes what a reader sees) and frees them as it goes.
CHUNK = 250

T = TypeVar("T")

# --- the price + split rows ``read_price_flags`` hands to the ``per_company`` that follows it ---------------
#
# On a cold page ``read_price_flags`` loads every company's bars and split list (an unbounded view), and
# ``per_company`` then loads the SAME rows again for the display window. The first read's rows are stashed here
# and seeded into the second's view (``PointInTimeData.seed_price_and_splits``) so Postgres is asked once.
# Keyed on the request's own connection plus ``(asof, clock, known_at)``: only a ``per_company`` on the SAME
# connection and view reads them (a later request, or a test's fresh connection, never sees another's rows).
# An entry is consumed by the first view that seeds from it, and at most ``MAX_TAPE_GROUPS`` groups are held.
MAX_TAPE_GROUPS = 2
_TapeRows = tuple[list[dict[str, Any]], list[date], list[dict[str, Any]]]
_TapeKey = tuple[int, date, str, datetime | None]


class _TapeGroup:
    __slots__ = ("conn_ref", "rows")

    def __init__(self, conn_ref: weakref.ref[Any]) -> None:
        self.conn_ref = (
            conn_ref  # guards against a freed connection's id() being handed to a new one
        )
        self.rows: dict[UUID, _TapeRows] = {}


_TAPE_STASH: OrderedDict[_TapeKey, _TapeGroup] = OrderedDict()
_TAPE_LOCK = threading.Lock()


def _stash_tape(
    conn: Any, asof: date, clock: str, known_at: datetime | None, pit: Any, ids: Sequence[UUID]
) -> None:
    """Stash ``pit``'s memoized price + split rows for ``ids``, trimmed to the display window."""
    export = getattr(pit, "export_price_and_splits", None)
    if export is None:
        return
    try:
        ref = weakref.ref(conn)
    except TypeError:  # a connection that cannot be weakly referenced is not shared
        return
    days = display_bounds().get("fact_price_eod")
    lower = None if days is None else asof - timedelta(days=days)
    got: dict[UUID, _TapeRows] = {}
    for sid in ids:
        exported = export(sid)
        if exported is None:
            continue
        bars, dates, splits = exported
        idx = 0 if lower is None else bisect.bisect_left(dates, lower)
        got[sid] = (bars[idx:], dates[idx:], splits)
    key = (id(conn), asof, clock, known_at)
    with _TAPE_LOCK:
        group = _TAPE_STASH.get(key)
        if group is None or group.conn_ref() is not conn:
            group = _TapeGroup(ref)
            _TAPE_STASH[key] = group
        group.rows.update(got)
        _TAPE_STASH.move_to_end(key)
        for k in [k for k, g in _TAPE_STASH.items() if g.conn_ref() is None]:
            del _TAPE_STASH[k]  # a freed connection's rows can never be read
        while len(_TAPE_STASH) > MAX_TAPE_GROUPS:
            _TAPE_STASH.popitem(last=False)


def _seed_from_tape(
    pit: Any,
    chunk: Sequence[UUID],
    conn: Any,
    asof: date,
    clock: str,
    known_at: datetime | None,
) -> None:
    """Seed ``pit`` with the stashed rows of the chunk's companies (each consumed once)."""
    seed = getattr(pit, "seed_price_and_splits", None)
    if seed is None:
        return
    with _TAPE_LOCK:
        group = _TAPE_STASH.get((id(conn), asof, clock, known_at))
        if group is None or group.conn_ref() is not conn:
            return
        taken = [(sid, group.rows.pop(sid)) for sid in chunk if sid in group.rows]
    for sid, rows in taken:
        seed(sid, *rows)


# --- the cards and their rosters ----------------------------------------------------------------------------


@dataclass(frozen=True)
class Membership:
    """One basket row of a counted card, as of the as-of (its roster then)."""

    thesis_id: UUID
    thesis_name: str
    ticker: str
    security_id: UUID | None
    segment: str | None
    silent: bool
    # the company's context role on this card (``BasketMember.context_role``: payer, counter_case, ...); None =
    # unset. Display metadata, read by the Chain Wave's role rows only (never a call input, #4)
    context_role: str | None = None


def cards_that_existed(
    theses: Iterable[Thesis], created_at: Mapping[UUID, datetime], asof: date, tz: tzinfo
) -> tuple[list[Thesis], int]:
    """The cards that existed by ``asof`` (``pipeline.backfill.thesis_existed_on``: created on or before the
    as-of day, market time) and how many were created after it. A missing ``created_at`` (impossible for a
    loaded row) keeps the card: the backfill's own recall-first rule."""
    kept: list[Thesis] = []
    later = 0
    for t in theses:
        born = created_at.get(t.id)
        if born is not None and not thesis_existed_on(born, asof, tz):
            later += 1
        else:
            kept.append(t)
    return kept, later


# --- the one-card picker ---------------------------------------------------------------------------------------


@dataclass(frozen=True)
class CardChoice:
    thesis_id: UUID
    name: str
    links: int  # real links today (Context and Bench not counted)


@dataclass(frozen=True)
class CardsRead:
    """The picker's read: the live cards, how many were created after the as-of, and the counted cards."""

    live_cards: int
    not_yet_created: int
    cards: tuple[CardChoice, ...]


def link_count(labels: Iterable[str]) -> int:
    """A card's real links (Discovered included; Context and Bench not), from its chain's labels."""
    return sum(1 for s in dict.fromkeys(labels) if s not in SILENT_LABELS)


def card_choices(theses: Iterable[Thesis]) -> tuple[CardChoice, ...]:
    """The picker: each card with its link count, A→Z (ties by id)."""
    out = [CardChoice(t.id, t.name, link_count(s.label for s in t.segments)) for t in theses]
    out.sort(key=lambda c: (c.name.casefold(), str(c.thesis_id)))
    return tuple(out)


def picker_cards(conn: psycopg.Connection, asof: date, *, workspace: UUID) -> CardsRead:
    """The picker every one-card dashboard shares (the Chain Wave, the Filing Stream): the live cards of
    ``workspace`` (the caller's) that existed by the as-of (``cards_that_existed``), each with its link count
    today, A→Z."""
    live = thesis_repo.list_all(conn, workspace=workspace)
    created = thesis_repo.created_at_for(conn, [t.id for t in live], workspace=workspace)
    kept, later = cards_that_existed(live, created, asof, market_tz())
    return CardsRead(len(live), later, card_choices(kept))


def memberships_of(theses: Iterable[Thesis]) -> tuple[Membership, ...]:
    """Every basket row of the counted cards, silent ones included (each view filters its own)."""
    return tuple(
        Membership(
            thesis_id=t.id,
            thesis_name=t.name,
            ticker=m.ticker,
            security_id=m.security_id,
            segment=m.segment,
            silent=is_silent(m),
            context_role=m.context_role.value if m.context_role is not None else None,
        )
        for t in theses
        for m in t.basket
    )


class CardsAsOf(NamedTuple):
    """The counted cards at an as-of, with the counts a page's quiet line shows."""

    live_count: int  # unarchived cards today
    cards: list[Thesis]  # those that existed by the as-of, each with its roster then
    not_yet_created: int  # created after the as-of: left out
    roster_fallback: int  # counted cards with no roster snapshot by then: today's roster stands in


def cards_as_of(
    conn: psycopg.Connection, asof: date, known_at: datetime | None, *, workspace: UUID
) -> CardsAsOf:
    """The live cards of ``workspace`` (the caller's) that existed by ``asof``, each with its roster as of
    ``known_at`` (``serve_view``'s: ``None`` = the live view, where today's roster IS the roster as of today).
    """
    live = thesis_repo.list_all(conn, workspace=workspace)
    created = thesis_repo.created_at_for(conn, [t.id for t in live], workspace=workspace)
    kept, later = cards_that_existed(live, created, asof, market_tz())
    if known_at is None:
        # the live view: today's roster IS the roster as of today (get_asof(now) is byte-identical to it)
        cards, fallback = kept, 0
    else:
        # one batched read of the rosters as known then; a card with no snapshot by then keeps today's roster
        snaps = thesis_repo.snapshots_asof_for(conn, [t.id for t in kept], known_at)
        cards, fallback = [], 0
        for t in kept:
            if t.id in snaps:
                cards.append(t.model_copy(update={"basket": snaps[t.id]}))
            else:
                fallback += 1  # no roster snapshot by then: today's roster stands in
                cards.append(t)
    return CardsAsOf(len(live), cards, later, fallback)


def with_live_entries(conn: psycopg.Connection, cards: Sequence[Thesis]) -> list[Thesis]:
    """The same cards with their catalysts, kill criteria and exclusions read NOW (operator decision 2026-11-04).
    Those lists are written without a roster snapshot, so a cards read held in the shared cache (its generation
    moves on a run, a snapshot or a card rename, never on an entry edit) must not supply them: a page overlays
    these on every request, as the Evidence Ledger does. The roster, segments and everything else stay the cached
    card's (a roster edit writes a snapshot). A card the store no longer has keeps the cached entries.
    """
    live = thesis_repo.entries_for(conn, [t.id for t in cards])
    out: list[Thesis] = []
    for t in cards:
        got = live.get(t.id)
        if got is None:
            out.append(t)
        else:
            out.append(
                t.model_copy(
                    update={"catalysts": got[0], "kill_criteria": got[1], "exclusions": got[2]}
                )
            )
    return out


def resolved_ids(memberships: Iterable[Membership]) -> list[UUID]:
    """Every resolved company on the rows, once, in a stable order (silent ones included)."""
    return sorted({m.security_id for m in memberships if m.security_id is not None}, key=str)


# --- the chunked point-in-time read --------------------------------------------------------------------------


@dataclass
class _CompanyView:
    """The point-in-time view ``per_company`` is running its callbacks over (``pit`` = the current chunk's)."""

    asof: date
    known_at: datetime | None
    clock: Literal["record", "public"]
    workspace: UUID
    pit: PointInTimeData | None = None


_VIEW: ContextVar[_CompanyView | None] = ContextVar("dashboard_company_view", default=None)


@dataclass(frozen=True, slots=True)
class SharedMember(DisplayMember):
    """A registered display member whose reading of one company is shared by every page of a cache generation
    (a ``dashboards.cache`` piece, kind ``member:<name>``). Shared ONLY when called from a ``per_company``
    callback with that call's own view and as-of, inside a page compute of the same workspace; any other call
    computes as the plain member does (its kind check included)."""

    def __call__(
        self, pit: DisplayPointInTimeData, security_id: UUID, asof: date
    ) -> DisplaySignal | None:
        view = _VIEW.get()
        if (
            view is None
            or pit is not view.pit
            or asof != view.asof
            or pit.asof != view.asof
            or getattr(pit, "clock", None) != view.clock
            or piece_workspace() != view.workspace
        ):
            return DisplayMember.__call__(self, pit, security_id, asof)
        kind = f"member:{self.name}"
        found, value = get_piece(kind, security_id, view.asof, view.clock, view.known_at)
        if found:
            return value
        sig = DisplayMember.__call__(self, pit, security_id, asof)
        put_piece(kind, security_id, view.asof, view.clock, view.known_at, sig)
        return sig


def display_members(names: Sequence[str], dashboard: str) -> dict[str, DisplayMember]:
    """The named display members, in ``names`` order, each a ``SharedMember`` (its reading of a company is
    shared across pages, see the class). A renamed member fails loud, never reads as "no tape"."""
    by_name = {m.name: m for m in registered_display_members()}
    missing = [n for n in names if n not in by_name]
    if missing:  # a renamed member must fail loud, never read as "no tape"
        raise RuntimeError(f"{dashboard}: display members not registered: {missing}")
    return {
        n: SharedMember(
            name=by_name[n].name, compute=by_name[n].compute, horizons=by_name[n].horizons
        )
        for n in names
    }


def per_company(
    conn: psycopg.Connection,
    sids: Sequence[UUID],
    asof: date,
    known_at: datetime | None,
    clock: Literal["record", "public"],
    read: Callable[[PointInTimeData, UUID], T],
    *,
    workspace: UUID,
    piece: str | None = None,
    variant: Callable[[UUID], Hashable] | None = None,
) -> dict[UUID, T]:
    """``read(pit, sid)`` ONCE per company, through the same point-in-time view the Cockpit's
    ``/display-signals`` builds (``bounds=display_bounds()``; ``known_at`` + ``clock`` from ``serve_view``:
    the public clock at a past as-of, the live read today), ``CHUNK`` companies per view. The view reads the
    DATA facts and ``workspace``'s own ratified rows (the caller's), never another workspace's.

    ``piece`` names the page's own per-company result (a ``dashboards.cache`` piece, kind ``page:<piece>``),
    so a recompute after a basket edit or one company's change reads only the companies with no stored result.
    Shared ONLY inside a page compute of the same ``workspace``; anywhere else (and with ``piece=None``) every
    company is read and nothing is stored. ``variant(sid)`` is the one per-company page value ``read`` also
    depends on besides the view (a price flag, say): a stored result is reused only while it is unchanged.
    The stored results are shared between pages and recomputes: a caller treats them as read-only. The result
    keeps ``sids``' order either way; the companies read are chunked in their own order."""
    if piece is None or piece_workspace() != workspace:
        return _read_companies(conn, sids, asof, known_at, clock, read, workspace=workspace)
    kind = f"{PAGE_PIECE_PREFIX}{piece}"
    known: dict[UUID, T] = {}
    want: dict[UUID, Hashable] = {}
    for sid in dict.fromkeys(sids):
        value = variant(sid) if variant is not None else _NO_VARIANT
        found, stored = get_piece(kind, sid, asof, clock, known_at)
        if found and stored[0] == value:
            known[sid] = stored[1]
        else:
            want[sid] = value
    if want:
        got = _read_companies(conn, list(want), asof, known_at, clock, read, workspace=workspace)
        for sid, result in got.items():
            put_piece(kind, sid, asof, clock, known_at, (want[sid], result))
            known[sid] = result
    return {sid: known[sid] for sid in sids}


# the kind prefix of a page's own per-company result (``per_company(piece=...)``)
PAGE_PIECE_PREFIX = "page:"
# the stored variant value of a piece read with no ``variant`` (equal only to itself)
_NO_VARIANT: Hashable = object()


def seed_page_piece(
    piece: str,
    pit: DisplayPointInTimeData,
    security_id: UUID,
    compute: Callable[[], T],
    *,
    variant: Hashable = _NO_VARIANT,
) -> None:
    """Populate a ``per_company(piece=...)`` entry from an active ``per_company`` callback's ``pit`` when not
    already stored, so a later ``per_company(piece=...)`` for ``piece`` in the same workspace and generation
    is a cache hit without re-querying ``fact_price_eod``. Outside an active ``per_company`` view of the same
    workspace (mirroring ``SharedMember``'s guard), does nothing."""
    view = _VIEW.get()
    if (
        view is None
        or pit is not view.pit
        or pit.asof != view.asof
        or getattr(pit, "clock", None) != view.clock
        or piece_workspace() != view.workspace
    ):
        return
    kind = f"{PAGE_PIECE_PREFIX}{piece}"
    found, stored = get_piece(kind, security_id, view.asof, view.clock, view.known_at)
    if found and stored[0] == variant:
        return
    put_piece(
        kind,
        security_id,
        view.asof,
        view.clock,
        view.known_at,
        (variant, compute()),
    )


def _read_companies(
    conn: psycopg.Connection,
    sids: Sequence[UUID],
    asof: date,
    known_at: datetime | None,
    clock: Literal["record", "public"],
    read: Callable[[PointInTimeData, UUID], T],
    *,
    workspace: UUID,
) -> dict[UUID, T]:
    """``per_company``'s read: one view per ``CHUNK`` of ``sids`` (in their order), ``read`` once per company."""
    bounds = display_bounds()
    out: dict[UUID, T] = {}
    view = _CompanyView(asof, known_at, clock, workspace)
    # a ``SharedMember`` that ``read`` calls with this view may share its reading
    active = _VIEW.set(view)
    try:
        for i in range(0, len(sids), CHUNK):
            chunk = list(sids[i : i + CHUNK])
            pit = PointInTimeData(
                conn,
                asof=asof,
                known_at=known_at,
                data_tenant=DATA_TENANT_ID,
                workspace=workspace,
                basket=chunk,
                bounds=bounds,
                clock=clock,
            )
            _seed_from_tape(pit, chunk, conn, asof, clock, known_at)
            view.pit = pit
            for sid in chunk:
                out[sid] = read(pit, sid)
    finally:
        _VIEW.reset(active)
    return out


# --- the data flags that reach a price reading ----------------------------------------------------------------


def reaches_price(flag: DataFlag) -> bool:
    """Does the flag reach a PRICE reading? The domain's own rule: its ``columns`` (the Cockpit cells whose
    window reads a marked date, ``domain.data_flags.cells_for``; every cell of a stopped feed) include a price
    cell (``PRICE_CELLS``, the price group's cells, the 1Y return among them). A flag whose dates no price
    cell reads (history only, a split within the vendor's noise, a market cap, fundamentals) reaches none.
    """
    return any(cell in PRICE_CELLS for cell in flag.columns)


def price_reason(flags: Iterable[DataFlag]) -> str | None:
    """The labels of the flags that reach a price reading, in the reader's order (``sort_flags``: a known
    wrong number first), each once; ``None`` when none does."""
    labels = list(dict.fromkeys(f.label for f in flags if reaches_price(f)))
    return "; ".join(labels) if labels else None


@dataclass(frozen=True)
class PriceFlagRead:
    """One company's price-reaching data flags: their labels (``reason``, the reader's own words), their kinds,
    and the stopped feed's last bar date (``since``; ``None`` when the feed is not stopped)."""

    reason: str
    kinds: tuple[str, ...]
    since: date | None


def read_price_flags(
    conn: psycopg.Connection,
    security_ids: Sequence[UUID],
    asof: date,
    *,
    known_at: datetime | None,
    clock: Literal["record", "public"],
) -> dict[UUID, PriceFlagRead]:
    """``security_id -> PriceFlagRead`` for each company whose data flags reach its price readings at ``asof``
    (``reaches_price``; the reason is the flags' labels, e.g. "mixed-scale price history", UNCHANGED: the
    off-every-card wording is ``price_flags``'s).

    The SAME read the ``/data-flags`` routes serve (``app/routers/data_flags._read``): ``read_flags`` with the
    nightly's readings and corrections (``run_reads``), the master's tickers and ``tape_stale_days``, on the
    view's clock. ``known_at`` + ``clock`` are the request's ``serve_view(asof)`` pair (the route takes the
    same pair; a dashboard calls ``serve_view`` once per request, ``docs/DASHBOARDS.md`` rule 2). Read
    ``CHUNK`` companies per call: each company's flags are its own reads, so a chunk changes nothing but the
    memory one view holds.

    Inside a page compute (``dashboards.cache``) each company's read is a shared piece (kind ``price_flags``,
    ``None`` = no price-reaching flag): only the companies no page of this generation has read yet are read,
    in ``CHUNK``s in their asked order. The result keeps the asked order either way (``read_flags`` answers
    each chunk in the order it was asked)."""
    ids = list(dict.fromkeys(security_ids))
    if not ids:
        return {}
    known: dict[UUID, PriceFlagRead | None] = {}
    for sid in ids:
        found, value = get_piece(PRICE_FLAGS_PIECE, sid, asof, clock, known_at)
        if found:
            known[sid] = value
    missing = [sid for sid in ids if sid not in known]
    if missing:
        readings, corrections = flags_reader.run_reads()
        tickers = master.tickers_for(conn, missing, tenant_id=DATA_TENANT_ID)
        stale_days = get_settings().tape_stale_days

        def on_pit(pit: Any, pit_ids: list[UUID]) -> None:
            _stash_tape(conn, asof, clock, known_at, pit, pit_ids)

        token = flags_reader._ON_PIT.set(on_pit)
        try:
            for i in range(0, len(missing), CHUNK):
                chunk = missing[i : i + CHUNK]
                got = flags_reader.read_flags(
                    conn,
                    tenant_id=DATA_TENANT_ID,
                    security_ids=chunk,
                    tickers=tickers,
                    asof=asof,
                    known_at=known_at,
                    clock=clock,
                    stale_days=stale_days,
                    readings=readings,
                    corrections=corrections,
                    price_only=True,  # only price-reaching flags are read: skip fundamentals/insider/share reads
                )
                for sid in chunk:
                    member = got.get(sid)
                    read = None if member is None else _price_flag_read(member.flags)
                    known[sid] = read
                    put_piece(PRICE_FLAGS_PIECE, sid, asof, clock, known_at, read)
        finally:
            flags_reader._ON_PIT.reset(token)
    return {sid: r for sid in ids if (r := known[sid]) is not None}


PRICE_FLAGS_PIECE = "price_flags"


def _price_flag_read(flags: Sequence[DataFlag]) -> PriceFlagRead | None:
    """One company's ``PriceFlagRead`` from its flags, ``None`` when none reaches a price reading."""
    reason = price_reason(flags)
    if reason is None:
        return None
    reaching = [f for f in flags if reaches_price(f)]
    since = next((f.since for f in reaching if f.kind == FEED_STOPPED), None)
    return PriceFlagRead(reason, tuple(dict.fromkeys(f.kind for f in reaching)), since)


def live_card_ids(conn: psycopg.Connection, *, workspace: UUID) -> set[UUID]:
    """Every company on the basket of a live (unarchived) card of ``workspace`` (the caller's), silent rows
    included: a company on none of them is one the nightly stopped fetching prices for, as far as this
    workspace can see."""
    return {
        m.security_id
        for t in thesis_repo.list_all(conn, workspace=workspace)
        for m in t.basket
        if m.security_id
    }


def off_card_reason(read: PriceFlagRead) -> str:
    """The reason of a company on NO live card (operator decision 2026-11-04): its stopped-feed label reads "no
    longer priced: off every live card since <last bar date>" (the nightly stopped fetching a company that left
    every card; it still trades), any other flag's label unchanged and in the reader's order."""
    if FEED_STOPPED not in read.kinds:
        return read.reason
    since = f" since {read.since.isoformat()}" if read.since else ""
    wording = f"no longer priced: off every live card{since}"
    return "; ".join(
        wording if p == KIND_LABEL[FEED_STOPPED] else p for p in read.reason.split("; ")
    )


def price_flags(
    conn: psycopg.Connection,
    security_ids: Sequence[UUID],
    asof: date,
    *,
    known_at: datetime | None,
    clock: Literal["record", "public"],
    workspace: UUID,
) -> dict[UUID, str]:
    """``security_id -> reason`` for each company whose data flags reach its price readings at ``asof``
    (``read_price_flags``). A stopped feed on a company on NO live card (any basket row, silent ones included,
    on an unarchived card) reads "no longer priced: off every live card since <its last bar date>" (operator
    decision 2026-11-04: the nightly stopped fetching a company that left every card, and "price feed stopped"
    misdescribes it); on a company still on a card it keeps "price feed stopped"."""
    reads = read_price_flags(conn, security_ids, asof, known_at=known_at, clock=clock)
    if not any(FEED_STOPPED in r.kinds for r in reads.values()):
        return {sid: r.reason for sid, r in reads.items()}
    on_cards = live_card_ids(conn, workspace=workspace)
    return {sid: r.reason if sid in on_cards else off_card_reason(r) for sid, r in reads.items()}


# --- who counts, and the groups ------------------------------------------------------------------------------


class CountedRows(NamedTuple):
    rows: list[Membership]  # the rows in view: resolved, silent ones only when included
    basket_rows: int  # every row on the counted cards, before any filter
    silent_rows_left_out: int
    unresolved_rows: int  # rows in view with no resolved security: counted, never grouped


def counted_rows(memberships: Iterable[Membership], include_silent: bool) -> CountedRows:
    """The rows a view groups: Context and Bench left out unless ``include_silent``, unresolved rows
    counted and set aside."""
    rows = list(memberships)
    basket_rows = len(rows)
    silent_left_out = 0
    if not include_silent:
        silent_left_out = sum(1 for m in rows if m.silent)
        rows = [m for m in rows if not m.silent]
    unresolved = sum(1 for m in rows if m.security_id is None)
    rows = [m for m in rows if m.security_id is not None]
    return CountedRows(rows, basket_rows, silent_left_out, unresolved)


def link_label(segment: str | None) -> str:
    return segment if segment is not None else "Unsegmented"


def group_of(
    m: Membership, group_by: GroupBy, identity: Mapping[UUID, Mapping[str, object]]
) -> tuple[str, str, dict[str, object]]:
    """The group a (resolved) row lands in: ``(key, label, meta)``. ``meta`` is the group's identity on the
    wire (Link: ``link`` + its card; Card: the card; Business type: ``business_type``; Sector:
    ``supersector``). ``identity`` maps a security to its ``business_type`` and ``business_supersector``
    (``securities.master.identity_for``); only the type and sector views read it."""
    sid = m.security_id
    assert sid is not None

    def ident(field_name: str) -> str | None:
        v = (identity.get(sid) or {}).get(field_name)
        return str(v) if v else None

    if group_by == "link":
        key = f"link:{m.thesis_id}:{m.segment if m.segment is not None else ''}"
        label = f"{link_label(m.segment)} · {m.thesis_name}"
        meta: dict[str, object] = {
            "link": m.segment,
            "thesis_id": m.thesis_id,
            "thesis_name": m.thesis_name,
        }
        return key, label, meta
    if group_by == "card":
        return (
            f"card:{m.thesis_id}",
            m.thesis_name,
            {"thesis_id": m.thesis_id, "thesis_name": m.thesis_name},
        )
    if group_by == "business_type":
        bt = ident("business_type")
        return f"type:{bt or ''}", bt or "Unclassified", {"business_type": bt}
    ss = ident("business_supersector")
    return f"sector:{ss or ''}", ss or "Unclassified", {"supersector": ss}


def buckets(
    rows: Iterable[Membership],
    group_by: GroupBy,
    identity: Mapping[UUID, Mapping[str, object]],
) -> dict[str, tuple[list[Membership], str, dict[str, object]]]:
    """Every group in view, in first-seen order: ``key -> (its rows, label, meta)``."""
    out: dict[str, tuple[list[Membership], str, dict[str, object]]] = {}
    for m in rows:
        key, label, meta = group_of(m, group_by, identity)
        out.setdefault(key, ([], label, meta))[0].append(m)
    return out


@dataclass(frozen=True)
class PlaybookSpec:
    """One active Umbrella Playbook for display-only dashboard grouping (never a call input, #4)."""

    playbook_id: UUID
    name: str
    thesis_ids: frozenset[UUID]


def playbook_buckets(
    rows: Iterable[Membership],
    playbooks: Sequence[PlaybookSpec],
) -> dict[str, tuple[list[Membership], str, dict[str, object]]]:
    """Group ``rows`` by active Umbrella Playbook (many-to-many: a card in two Playbooks counts in both).
    Rows on cards belonging to no active Playbook land in ``"No Playbook"`` (never silently dropped, rule 5 / #9).
    """
    rows_list = list(rows)
    by_thesis: dict[UUID, list[Membership]] = {}
    for m in rows_list:
        by_thesis.setdefault(m.thesis_id, []).append(m)

    out: dict[str, tuple[list[Membership], str, dict[str, object]]] = {}
    assigned_theses: set[UUID] = set()
    for pb in playbooks:
        pb_rows: list[Membership] = []
        for tid, ms in by_thesis.items():
            if tid in pb.thesis_ids:
                pb_rows.extend(ms)
                assigned_theses.add(tid)
        if pb_rows:
            out[f"playbook:{pb.playbook_id}"] = (
                pb_rows,
                pb.name,
                {"playbook_id": pb.playbook_id, "playbook_name": pb.name},
            )
    unassigned = [m for m in rows_list if m.thesis_id not in assigned_theses]
    if unassigned:
        out["playbook:"] = (
            unassigned,
            "No Playbook",
            {"playbook_id": None, "playbook_name": None},
        )
    return out


@dataclass(frozen=True)
class NameCard:
    thesis_id: UUID
    thesis_name: str
    ticker: str  # the company's ticker on that card (the Cockpit's ?name= key)
    links: tuple[str | None, ...]  # its links on that card in this group (None = Unsegmented)


def companies_in(rows: Sequence[Membership]) -> list[tuple[UUID, tuple[NameCard, ...]]]:
    """A group's companies, each ONCE (first-seen order), with its cards there (by name) and its links on
    each card folded together."""
    by_company: dict[UUID, dict[UUID, list[Membership]]] = {}
    for m in rows:
        assert m.security_id is not None
        by_company.setdefault(m.security_id, {}).setdefault(m.thesis_id, []).append(m)
    out: list[tuple[UUID, tuple[NameCard, ...]]] = []
    for sid, per_card in by_company.items():
        cards: list[NameCard] = []
        for tid, ms in per_card.items():
            links: list[str | None] = []
            for m in ms:
                if m.segment not in links:
                    links.append(m.segment)
            cards.append(NameCard(tid, ms[0].thesis_name, ms[0].ticker, tuple(links)))
        cards.sort(key=lambda c: (c.thesis_name.casefold(), str(c.thesis_id)))
        out.append((sid, tuple(cards)))
    return out


def display_ticker(cards: Sequence[NameCard]) -> str:
    """The ticker a company shows under: the one most of its cards use, ties by ticker."""
    counts: dict[str, int] = {}
    for c in cards:
        counts[c.ticker] = counts.get(c.ticker, 0) + 1
    return min(counts, key=lambda t: (-counts[t], t))


@dataclass(frozen=True)
class FlaggedCompany:
    """A company in view that a price dashboard leaves out: its data flags reach its price readings at the
    as-of (``price_flags``). Named on the page's quiet note, never silently dropped (rule 5 / #9).
    """

    security_id: UUID
    ticker: str  # its display ticker (``display_ticker``)
    reason: str  # the flags' labels ("mixed-scale price history")


def flagged_in_view(
    rows: Sequence[Membership], flagged: Mapping[UUID, str]
) -> tuple[FlaggedCompany, ...]:
    """The flagged companies among the (resolved) rows in view, each ONCE, by ticker."""
    if not flagged:
        return ()
    out = [
        FlaggedCompany(sid, display_ticker(cards), flagged[sid])
        for sid, cards in companies_in(rows)
        if sid in flagged
    ]
    out.sort(key=lambda f: (f.ticker.casefold(), str(f.security_id)))
    return tuple(out)
