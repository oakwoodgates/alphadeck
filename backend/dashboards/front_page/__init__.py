"""Front Page (``docs/dashboards/front-page.md``): the night What Changed lists, told as stories. The changes are
What Changed's own (``what_changed``), never a second diff; this module groups them one story per company across its
cards, puts each in one tier, orders them, picks the lead, says why a name left Armed and counts the night. Every
line What Changed counts is on the payload. The page words and draws it. Display only.
"""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Literal, TypeVar
from uuid import UUID

from dashboards.card_names import short_card_names
from dashboards.filings import source_url
from dashboards.front_page.figures import Figures, figures_of
from dashboards.front_page.names import display_name
from dashboards.front_page.prices import (
    Chart,
    Gap,
    Move,
    RecordedLevel,
    Tape,
    chart,
    day_move,
    since_move,
)
from dashboards.nights import MANAGING_RUN, LogRow, arm_night, winning_nights
from dashboards.what_changed import (
    CardRef,
    Change,
    ChangeItem,
    RecordedCall,
    SourceLink,
    what_changed,
)
from domain.call import CallCard, RiskWithheldReason, TriggerRef
from domain.enums import Kind, State

_log = logging.getLogger(__name__)

T = TypeVar("T")

SLUG = "front-page"
BENCHMARK = "IWM"
CALENDAR_SESSIONS = 1000
TIDE_NIGHTS = 14
LEAD_MIN = 2  # a card leads the page only with this many names changing on it

# the tiers, first to last: a company with changes in two sits in the first
Tier = Literal[
    "newly_armed",
    "left_armed",
    "news",
    "broke_out",
    "fell_back",
    "other_new",
    "still_below",
    "still_firing",
    "stopped",
]
TIERS: tuple[Tier, ...] = (
    "newly_armed",
    "left_armed",
    "news",
    "broke_out",
    "fell_back",
    "other_new",
    "still_below",
    "still_firing",
    "stopped",
)
# the tiers told in small print, listed A to Z
SMALL_PRINT: frozenset[Tier] = frozenset(TIERS[3:])
Side = Literal["gained", "lost"]
_SIDE: dict[Tier, Side] = {
    "newly_armed": "gained",
    "broke_out": "gained",
    "other_new": "gained",
    "still_firing": "gained",
    "left_armed": "lost",
    "fell_back": "lost",
    "still_below": "lost",
    "stopped": "lost",
}
LeadKind = Literal["newly_armed", "left_armed"]
LeftCode = Literal[
    "below_level",  # a close under the level its entry depends on
    "blocked",  # a severe risk withholds it
    "off_card",  # no longer among the card's voting names
    "risk_stands",  # a card stored before withheld names were kept: a risk stands on the name
    "stopped",  # a signal it armed on no longer fires
    "unknown",
]
# the order of the news list
_NEWS_ORDER: tuple[Kind, ...] = (
    Kind.ACTIVIST_STAKE,
    Kind.INSIDER,
    Kind.CATALYST,
    Kind.CORPORATE_RISK,
    Kind.DILUTION_RISK,
    Kind.INSIDER_SELL,
)


# ---------------------------------------------------------------------------------------------------------
# the inputs
# ---------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class FrontPageInputs:
    """What the router read. ``asof`` = the view's day, whose price scale the tapes are on. ``now`` / ``baseline``: each card's row in effect on the two nights. ``runs``: every
    log row of the cards on or before ``latest``. ``voting``: per card, the voting names of its roster as of the
    night (a card with no snapshot by then is absent). ``tapes``: one per company with a change."""

    names: Mapping[UUID, str]
    now: Mapping[UUID, RecordedCall]
    baseline: Mapping[UUID, RecordedCall]
    latest: date | None
    baseline_on: date | None
    asof: date
    origin: date
    tickers: Mapping[UUID, str | None] = field(default_factory=dict)
    registered: Mapping[UUID, str | None] = field(default_factory=dict)
    ciks: Mapping[UUID, str | None] = field(default_factory=dict)
    runs: Mapping[UUID, Sequence[LogRow]] = field(default_factory=dict)
    voting: Mapping[UUID, frozenset[UUID]] = field(default_factory=dict)
    tapes: Mapping[UUID, Tape] = field(default_factory=dict)
    sessions: Sequence[date] = ()


# ---------------------------------------------------------------------------------------------------------
# the payload
# ---------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Event:
    """One signal's change on one company, once for all the cards that show it in the same words. ``label`` = the
    record's own sentence. ``continuing``: the card already had this fall on the baseline night, which What
    Changed lists again because a fall is dated at the newest bar. ``news``: it rests on something other than
    prices. ``entry``: an entry signal, else a risk."""

    change: Change
    kind: Kind
    on: date | None
    previous_on: date | None
    label: str
    entry: bool
    news: bool
    continuing: bool
    figures: Figures
    sources: tuple[SourceLink, ...]
    thesis_ids: tuple[UUID, ...]


@dataclass(frozen=True)
class LeftReason:
    """One line of the record behind a leaving: a risk (``effect`` as recorded) or a signal that stopped."""

    kind: Kind
    label: str
    figures: Figures
    effect: Literal["blocked", "de_armed"] | None = None
    on: date | None = None


@dataclass(frozen=True)
class LeftArmed:
    """Why a name left a card's armed list and how long it was on it. ``sessions`` = the sessions from its arm
    night through its last armed night, ``None`` when no run is recorded; ``over``: the run reaches the card's
    first recorded night, so it may be longer. ``since`` = its return from the arm night to this one.
    """

    code: LeftCode
    reasons: tuple[LeftReason, ...]
    armed_on: date | None
    sessions: int | None
    over: bool
    since: Move


@dataclass(frozen=True)
class CompanyOnCard:
    """A company's place on one card where it has a line. ``changes`` = its name lines there; ``armed`` = on the
    card's armed list now; ``tier`` and ``side`` = its square on the Night map."""

    thesis_id: UUID
    changes: tuple[Change, ...]
    armed: bool
    tier: Tier
    side: Side
    left: LeftArmed | None


@dataclass(frozen=True)
class Company:
    """One story. ``name`` = the short form of ``registered_name``. ``also_armed_on`` = the cards it is armed on
    with no line tonight."""

    security_id: UUID
    ticker: str | None
    name: str | None
    registered_name: str | None
    tier: Tier
    move: Move
    chart: Chart
    cards: tuple[CompanyOnCard, ...]
    also_armed_on: tuple[UUID, ...]
    events: tuple[Event, ...]


@dataclass(frozen=True)
class KeyTurn:
    label: str
    turned: bool


@dataclass(frozen=True)
class Window:
    """A date coming due: ``days`` from the action day, ``None`` on an exit-by reached."""

    on: date
    days: int | None = None


@dataclass(frozen=True)
class Card:
    """One live card whose call could be read. ``state_before`` / ``armed_before`` are ``None`` when there is no
    earlier call to compare (``new``) or it would not load (``not_compared``). ``lines`` = its lines on What
    Changed."""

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
    keys: tuple[KeyTurn, ...]
    entry_window: Window | None
    exit_by: Window | None
    lines: int


@dataclass(frozen=True)
class Counts:
    """The night in numbers, each a count of companies unless it says cards. Over the cards readable on both
    nights plus the new ones: ``armed_before + entered - left == armed``. ``newly_armed`` / ``left_armed`` count a
    change on any card, so ``newly_armed - newly_armed_already + entered_on_new_cards == entered`` and
    ``left_armed - left_still_armed == left``. ``armed_before`` is ``None`` with no earlier night.
    """

    armed: int
    armed_before: int | None
    entered: int
    entered_on_new_cards: int
    left: int
    newly_armed: int
    newly_armed_already: int
    left_armed: int
    left_still_armed: int
    cards_into_armed: int
    cards_out_of_armed: int
    tiers: dict[Tier, int]


@dataclass(frozen=True)
class TideNight:
    night: date
    armed: int
    cards: int


@dataclass(frozen=True)
class Lead:
    """The lead. ``thesis_id`` = the card it is about (``None`` = one company leads). ``broke_out`` = how many of a
    newly armed lead's names armed on a breakout dated since the baseline; ``why`` = how many left for each
    reason."""

    kind: LeadKind
    thesis_id: UUID | None
    company_ids: tuple[UUID, ...]
    broke_out: int
    why: dict[LeftCode, int]


@dataclass(frozen=True)
class NewsRef:
    """One event of the news list: the company, and the event's place in its ``events``."""

    security_id: UUID
    event: int


@dataclass(frozen=True)
class FrontPage:
    latest: date | None
    baseline: date | None
    session: date | None  # the session the day's moves are of
    action_day: date
    live_cards: int
    cards_with_change: int
    lines: int
    unrecorded: tuple[CardRef, ...]
    unreadable: tuple[CardRef, ...]
    baseline_unreadable: tuple[CardRef, ...]
    counts: Counts
    nights: tuple[TideNight, ...]
    lead: Lead | None
    news: tuple[NewsRef, ...]
    cards: tuple[Card, ...]
    companies: tuple[Company, ...]


# ---------------------------------------------------------------------------------------------------------
# the events
# ---------------------------------------------------------------------------------------------------------

_PRICE_KINDS: frozenset[Kind] = frozenset(
    {Kind.TECHNICAL_BREAKOUT, Kind.BREAKDOWN, Kind.LAGGARD, Kind.SQUEEZE, Kind.ETF_FLOW}
)


def is_news(t: TriggerRef) -> bool:
    """Does the signal rest on a filing or other company news? By its first source; a theme the user set is not
    news, and a trigger with no source is judged by its kind."""
    if t.kind == Kind.THEME_CONVICTION:
        return False
    return t.sources[0].source != "price" if t.sources else t.kind not in _PRICE_KINDS


def _match(refs: Iterable[TriggerRef], kind: Kind | None, sid: UUID, on: date | None) -> TriggerRef:
    """The card's trigger a line was read from: What Changed's identity, its first copy."""
    return next(t for t in refs if t.kind == kind and t.security_id == sid and t.event_date == on)


def _fell_before(t: TriggerRef, before: CallCard) -> bool:
    """Did the baseline card already carry this fall on the name (the same kind of level)?"""
    if t.kind != Kind.BREAKDOWN:
        return False
    level = figures_of(t).level_kind
    return any(
        r.kind == t.kind and r.security_id == t.security_id and figures_of(r).level_kind == level
        for r in before.risk_signals
    )


def _event(item: ChangeItem, now: CallCard, before: CallCard, cik: str | None) -> Event:
    assert item.security_id is not None and item.signal_kind is not None
    risk = item.change == "risk_new"
    card = before if item.change == "trigger_gone" else now
    t = _match(
        card.risk_signals if risk else card.triggers_fired,
        item.signal_kind,
        item.security_id,
        item.on,
    )
    return Event(
        change=item.change,
        kind=t.kind,
        on=item.on,
        previous_on=item.previous_on,
        label=t.label,
        entry=not risk,
        news=is_news(t),
        continuing=risk and _fell_before(t, before),
        figures=figures_of(t),
        sources=tuple(SourceLink(p.source, p.ref, source_url(p.ref, cik)) for p in t.sources),
        thesis_ids=(item.thesis_id,),
    )


def _merged(events: Iterable[Event]) -> tuple[Event, ...]:
    """The same signal in the same words on several cards, once with all of them."""
    out: dict[tuple, Event] = {}
    for e in events:
        key = (e.change, e.kind, e.on, e.previous_on, e.label, e.continuing, e.sources)
        seen = out.get(key)
        ids = e.thesis_ids if seen is None else (*seen.thesis_ids, *e.thesis_ids)
        out[key] = Event(**{**(seen or e).__dict__, "thesis_ids": ids})
    return tuple(out.values())


def tier_of(changes: Iterable[Change], events: Iterable[Event]) -> Tier:
    """The first tier any of the lines belongs to."""
    found: set[Tier] = set()
    for c in changes:
        found.add(
            "newly_armed"
            if c == "armed"
            else "left_armed" if c == "no_longer_armed" else "other_new"
        )
    for e in events:
        if e.change == "trigger_gone":
            found.add("stopped")
        elif e.change == "trigger_redated":
            found.add("still_firing")
        elif e.continuing:
            found.add("still_below")
        elif e.news:
            found.add("news")
        elif e.kind == Kind.TECHNICAL_BREAKOUT:
            found.add("broke_out")
        elif e.kind == Kind.BREAKDOWN:
            found.add("fell_back")
        else:
            found.add("other_new")
    return min(found, key=TIERS.index)


def side_of(tier: Tier, events: Iterable[Event]) -> Side:
    """Which side of the Night map a square sits on: news by whether any of it is an entry signal."""
    if tier != "news":
        return _SIDE[tier]
    fresh = [e for e in events if e.news and e.change in ("trigger_new", "risk_new")]
    return "gained" if any(e.entry for e in fresh) else "lost"


# ---------------------------------------------------------------------------------------------------------
# why a name left Armed
# ---------------------------------------------------------------------------------------------------------


def _armed_ids(card: CallCard) -> set[UUID]:
    return {m.security_id for m in card.armed_members}


def _risk_ref(card: CallCard, sid: UUID, r: RiskWithheldReason) -> TriggerRef | None:
    """The risk signal a withheld reason quotes, which holds its figures."""
    return next(
        (
            t
            for t in card.risk_signals
            if (t.security_id, t.kind, t.event_date, t.label)
            == (sid, r.kind, r.event_date, r.label)
        ),
        None,
    )


def why_left(
    sid: UUID, now: CallCard, before: CallCard, voting: frozenset[UUID] | None
) -> tuple[LeftCode, tuple[LeftReason, ...]]:
    """Why ``sid`` is no longer on the card's armed list, from the record alone. ``voting`` = the card's voting
    names on the night (``None`` = no roster snapshot by then)."""
    held = next((m for m in now.risk_withheld_members if m.security_id == sid), None)
    if held is not None:
        lines: list[LeftReason] = []
        for r in held.reasons:
            ref = _risk_ref(now, sid, r)
            figures = figures_of(ref) if ref is not None else Figures()
            lines.append(LeftReason(r.kind, r.label, figures, r.effect, r.event_date))
        fell = any(r.effect == "de_armed" for r in held.reasons)
        return ("below_level" if fell else "blocked"), tuple(lines)
    if voting is not None and sid not in voting:
        return "off_card", ()
    if "risk_withheld_members" not in now.model_fields_set:
        # the card predates the field, so its silence proves nothing: a standing risk is stated, not blamed
        risks = [t for t in now.risk_signals if t.security_id == sid]
        if risks:
            return "risk_stands", tuple(
                LeftReason(t.kind, t.label, figures_of(t), None, t.event_date) for t in risks
            )
    firing = {t.kind for t in now.triggers_fired if t.security_id == sid}
    member = next((m for m in before.armed_members if m.security_id == sid), None)
    was = (
        member.triggers
        if member is not None and member.triggers
        else [t for t in before.triggers_fired if t.security_id == sid]
    )
    stopped = [t for t in was if t.kind not in firing]
    if stopped:
        return "stopped", tuple(
            LeftReason(t.kind, t.label, figures_of(t), None, t.event_date) for t in stopped
        )
    return "unknown", ()


def _left(
    sid: UUID,
    now: CallCard,
    before: CallCard,
    voting: frozenset[UUID] | None,
    rows: Sequence[LogRow],
    tape: Tape,
    sessions: Sequence[date],
    session: date | None,
) -> LeftArmed:
    code, reasons = why_left(sid, now, before, voting)
    nights = winning_nights(rows)
    i = next((i for i, n in enumerate(nights) if sid in n.armed_ids), None)
    arm = arm_night(nights[i:], sid, MANAGING_RUN) if i is not None else None
    if i is None or arm is None:
        return LeftArmed(code, reasons, None, None, False, Move(gap=Gap("before_record")))
    # a row stands until the card's next one, so the run ends before the night that dropped the name
    until = nights[i - 1].asof if i > 0 else None
    over = arm.night == nights[-1].asof or not sessions or arm.night < sessions[0]
    spanned = sum(1 for d in sessions if arm.night <= d and (until is None or d < until))
    since = (
        Move(gap=Gap("before_record", on=arm.night))
        if over
        else _safe(lambda: since_move(tape, arm.night, session), Move(gap=Gap("read_failed")))
    )
    return LeftArmed(code, reasons, arm.night, max(spanned, 1), over, since)


# ---------------------------------------------------------------------------------------------------------
# the stories
# ---------------------------------------------------------------------------------------------------------


def _safe(read: Callable[[], T], failed: T) -> T:
    """A company's price reading, or ``failed`` when it raises: one bad series never costs the page."""
    try:
        return read()
    except Exception:  # noqa: BLE001  # quiet: the story prints that its prices could not be read
        _log.warning("front_page: a company's price reading failed", exc_info=True)
        return failed


def _level_ref(
    sid: UUID,
    tier: Tier,
    items: Sequence[ChangeItem],
    inp: FrontPageInputs,
) -> RecordedLevel | None:
    """The trigger whose level the chart draws: what the story is about. A name that armed or broke out shows the
    high it cleared, one that left or fell the level it lost."""
    wanted = (
        (Kind.BREAKDOWN, Kind.TECHNICAL_BREAKOUT)
        if tier in ("left_armed", "fell_back", "still_below")
        else (Kind.TECHNICAL_BREAKOUT, Kind.BREAKDOWN)
    )
    found: dict[Kind, RecordedLevel] = {}
    for (
        item
    ) in (
        items
    ):  # the lines' own cards first, in card order, then the baseline a stopped signal was on
        for row in (inp.now[item.thesis_id], inp.baseline[item.thesis_id]):
            if row.card is None:
                continue  # quiet: a card that would not load has no level, and the page counts it
            for t in (*row.card.triggers_fired, *row.card.risk_signals):
                if (
                    t.security_id == sid
                    and t.kind in wanted
                    and t.kind not in found
                    and figures_of(t).level is not None
                ):
                    found[t.kind] = RecordedLevel(t, row.asof)
    return next((found[k] for k in wanted if k in found), None)


def _move_size(c: Company) -> float:
    """For the order: the size of the day's move, a company with none after every one that has."""
    return -1.0 if c.move.ret is None else abs(c.move.ret)


def _story_key(c: Company) -> tuple:
    """The order of the told stories: changing on the most cards first, then the largest move of the day."""
    on = sum(1 for k in c.cards if k.tier == c.tier)
    return (-on, -_move_size(c), (c.ticker or "~").casefold(), str(c.security_id))


def _page_key(c: Company) -> tuple:
    place = TIERS.index(c.tier)
    if c.tier in SMALL_PRINT:
        return (place, c.ticker is None, (c.ticker or "").casefold(), str(c.security_id))
    return (place, *_story_key(c))


def _company(
    sid: UUID, items: Sequence[ChangeItem], inp: FrontPageInputs, session: date | None
) -> Company:
    tape = inp.tapes.get(sid, Tape())
    by_card: dict[UUID, list[ChangeItem]] = {}
    for item in items:
        by_card.setdefault(item.thesis_id, []).append(item)
    cards: list[CompanyOnCard] = []
    events: list[Event] = []
    for tid, lines in by_card.items():
        now, before = inp.now[tid].card, inp.baseline[tid].card
        assert now is not None and before is not None  # a card with a name line was compared
        here = [
            _event(i, now, before, inp.ciks.get(sid)) for i in lines if i.signal_kind is not None
        ]
        changes = tuple(i.change for i in lines if i.signal_kind is None)
        tier = tier_of(changes, here)
        cards.append(
            CompanyOnCard(
                thesis_id=tid,
                changes=changes,
                armed=sid in _armed_ids(now),
                tier=tier,
                side=side_of(tier, here),
                left=(
                    _left(
                        sid,
                        now,
                        before,
                        inp.voting.get(tid),
                        inp.runs.get(tid, ()),
                        tape,
                        inp.sessions,
                        session,
                    )
                    if "no_longer_armed" in changes
                    else None
                ),
            )
        )
        events += here
    tier = min((c.tier for c in cards), key=TIERS.index)
    prior = max((d for d in inp.sessions if session is not None and d < session), default=None)
    failed = Gap("read_failed")
    registered = inp.registered.get(sid)
    return Company(
        security_id=sid,
        ticker=inp.tickers.get(sid),
        name=display_name(registered),
        registered_name=registered,
        tier=tier,
        move=_safe(lambda: day_move(tape, session, prior), Move(gap=failed)),
        chart=_safe(
            lambda: chart(tape, session, inp.asof, _level_ref(sid, tier, items, inp)),
            Chart(gap=failed),
        ),
        cards=tuple(cards),
        also_armed_on=tuple(
            tid
            for tid, row in inp.now.items()
            if tid not in by_card and row.card is not None and sid in _armed_ids(row.card)
        ),
        events=_merged(events),
    )


# ---------------------------------------------------------------------------------------------------------
# the cards, the counts, the lead
# ---------------------------------------------------------------------------------------------------------


def _card(
    ref: CardRef, short: str, now: RecordedCall, base: RecordedCall | None, lines: list[ChangeItem]
) -> Card:
    assert now.card is not None
    before = base.card if base is not None else None

    def window(change: Change) -> Window | None:
        return next((Window(i.on, i.days) for i in lines if i.change == change and i.on), None)

    return Card(
        thesis_id=ref.thesis_id,
        name=ref.thesis_name,
        short_name=short,
        state=now.card.state,
        state_before=before.state if before is not None else None,
        armed=len(_armed_ids(now.card)),
        armed_before=len(_armed_ids(before)) if before is not None else None,
        new=any(i.change == "new_card" for i in lines),
        not_compared=base is not None and before is None,
        reconstructed=now.reconstructed,
        keys=tuple(
            KeyTurn(i.label or "", i.change == "key_on")
            for i in lines
            if i.change in ("key_on", "key_off")
        ),
        entry_window=window("entry_window"),
        exit_by=window("exit_by"),
        lines=len(lines),
    )


def _counts(
    inp: FrontPageInputs, compared: set[UUID], new: set[UUID], companies: Sequence[Company]
) -> Counts:
    def armed(rows: Mapping[UUID, RecordedCall], cards: set[UUID]) -> set[UUID]:
        return {sid for tid in cards if (c := rows[tid].card) is not None for sid in _armed_ids(c)}

    before, now = armed(inp.baseline, compared), armed(inp.now, compared | new)
    came = {c.security_id for c in companies if any("armed" in k.changes for k in c.cards)}
    went = {
        c.security_id for c in companies if any("no_longer_armed" in k.changes for k in c.cards)
    }
    moved = [(inp.baseline[t].card.state, inp.now[t].card.state) for t in compared]  # type: ignore[union-attr]
    return Counts(
        armed=len(now),
        armed_before=len(before) if inp.baseline_on is not None else None,
        entered=len(now - before),
        entered_on_new_cards=len(now - before - came),
        left=len(before - now),
        newly_armed=len(came),
        newly_armed_already=len(came & before),
        left_armed=len(went),
        left_still_armed=len(went & now),
        cards_into_armed=sum(1 for a, b in moved if a != b and b == State.ARMED),
        cards_out_of_armed=sum(1 for a, b in moved if a != b and a == State.ARMED),
        tiers={t: sum(1 for c in companies if c.tier == t) for t in TIERS},
    )


def _tide(runs: Mapping[UUID, Sequence[LogRow]], cards: set[UUID]) -> tuple[TideNight, ...]:
    """Companies armed and cards Armed on each of the last recorded nights, over the cards the counts are over."""
    won = {tid: winning_nights(runs.get(tid, ())) for tid in cards}
    nights = sorted({r.asof for rows in won.values() for r in rows})[-TIDE_NIGHTS:]
    out: list[TideNight] = []
    for night in nights:
        rows = [r for rs in won.values() if (r := next((x for x in rs if x.asof <= night), None))]
        out.append(
            TideNight(
                night,
                len({sid for r in rows for sid in r.armed_ids}),
                sum(1 for r in rows if r.state == State.ARMED),
            )
        )
    return tuple(out)


def _lead(companies: Sequence[Company], cards: Sequence[Card], inp: FrontPageInputs) -> Lead | None:
    """The bigger of "newly armed" and "left Armed" by companies, newly armed on a tie; within it the card with
    the most such names (ties by name, then id), or the first company when no card has ``LEAD_MIN``.
    """

    def having(change: Change) -> list[Company]:
        got = [c for c in companies if any(change in k.changes for k in c.cards)]
        return sorted(got, key=lambda c: (-_changed_on(c, change), *_story_key(c)[1:]))

    came, went = having("armed"), having("no_longer_armed")
    if not came and not went:
        return None
    kind: LeadKind = "newly_armed" if len(came) >= len(went) else "left_armed"
    change: Change = "armed" if kind == "newly_armed" else "no_longer_armed"
    pool = came if kind == "newly_armed" else went
    per_card = Counter(k.thesis_id for c in pool for k in c.cards if change in k.changes)
    by_name = {c.thesis_id: c.name.casefold() for c in cards}
    top = min(per_card, key=lambda t: (-per_card[t], by_name[t], str(t)))
    if per_card[top] < LEAD_MIN:
        picked, tid = pool[:1], None
        places = [k for k in picked[0].cards if change in k.changes][:1]
    else:
        picked = [
            c for c in pool if any(k.thesis_id == top and change in k.changes for k in c.cards)
        ]
        tid = top
        places = [k for c in picked for k in c.cards if k.thesis_id == top]
    return Lead(
        kind=kind,
        thesis_id=tid,
        company_ids=tuple(c.security_id for c in picked),
        broke_out=sum(
            1
            for c, k in zip(picked, places, strict=True)
            if kind == "newly_armed" and _armed_on_breakout(c.security_id, k.thesis_id, inp)
        ),
        why=dict(Counter(k.left.code for k in places if k.left is not None)),
    )


def _changed_on(c: Company, change: Change) -> int:
    return sum(1 for k in c.cards if change in k.changes)


def _armed_on_breakout(sid: UUID, tid: UUID, inp: FrontPageInputs) -> bool:
    """Does the member's armed call rest on a breakout dated after the baseline night?"""
    card = inp.now[tid].card
    assert card is not None and inp.baseline_on is not None
    return any(
        t.kind == Kind.TECHNICAL_BREAKOUT and t.event_date and t.event_date > inp.baseline_on
        for m in card.armed_members
        if m.security_id == sid
        for t in m.triggers
    )


def _news(companies: Sequence[Company]) -> tuple[NewsRef, ...]:
    """Every new filing or news signal of the night, whoever it is on: by kind (``_NEWS_ORDER``), then the largest
    dollars, then ticker."""
    rows: list[tuple[tuple, NewsRef]] = []
    for c in companies:
        for i, e in enumerate(c.events):
            if e.news and e.change in ("trigger_new", "risk_new"):
                place = _NEWS_ORDER.index(e.kind) if e.kind in _NEWS_ORDER else len(_NEWS_ORDER)
                size = -(e.figures.usd or 0.0)
                ticker = (c.ticker or "~").casefold()
                rows.append(
                    ((place, size, ticker, str(c.security_id), i), NewsRef(c.security_id, i))
                )
    return tuple(ref for _, ref in sorted(rows, key=lambda r: r[0]))


def _card_key(card: Card, companies: Sequence[Company]) -> tuple:
    """The Night map's order: names armed minus names that left, then breakouts minus falls, then name."""
    here = Counter(k.tier for c in companies for k in c.cards if k.thesis_id == card.thesis_id)
    return (
        here["left_armed"] - here["newly_armed"],
        here["fell_back"] - here["broke_out"],
        card.name.casefold(),
        str(card.thesis_id),
    )


def changed_companies(
    names: Mapping[UUID, str],
    now: Mapping[UUID, RecordedCall],
    baseline: Mapping[UUID, RecordedCall],
    *,
    latest: date | None,
    baseline_on: date | None,
) -> list[UUID]:
    """The companies What Changed has a line for: whose prices the page reads."""
    got = what_changed(names, now, baseline, {}, latest=latest, baseline_on=baseline_on)
    return sorted({i.security_id for i in got.items if i.security_id is not None}, key=str)


def front_page(inp: FrontPageInputs) -> FrontPage:
    """The Front Page payload: What Changed's lines for the same cards and nights, told by company and by card."""
    got = what_changed(
        inp.names,
        inp.now,
        inp.baseline,
        inp.tickers,
        ciks=inp.ciks,
        latest=inp.latest,
        baseline_on=inp.baseline_on,
        origin=inp.origin,
    )
    session = max((d for d in inp.sessions if inp.latest and d <= inp.latest), default=inp.latest)
    by_company: dict[UUID, list[ChangeItem]] = {}
    by_card: dict[UUID, list[ChangeItem]] = {}
    for item in got.items:
        by_card.setdefault(item.thesis_id, []).append(item)
        if item.security_id is not None:
            by_company.setdefault(item.security_id, []).append(item)
    companies = sorted(
        (_company(sid, items, inp, session) for sid, items in by_company.items()), key=_page_key
    )
    short = short_card_names(inp.names)
    cards = [
        _card(
            CardRef(tid, name),
            short[tid],
            row,
            inp.baseline.get(tid) if inp.baseline_on is not None else None,
            by_card.get(tid, []),
        )
        for tid, name in inp.names.items()
        if (row := inp.now.get(tid)) is not None and row.card is not None
    ]
    cards.sort(key=lambda c: _card_key(c, companies))
    new = {c.thesis_id for c in cards if c.new}
    compared = {c.thesis_id for c in cards if c.state_before is not None}
    return FrontPage(
        latest=got.latest,
        baseline=got.baseline,
        session=session,
        action_day=inp.origin,
        live_cards=got.live_cards,
        cards_with_change=got.cards_with_change,
        lines=len(got.items),
        unrecorded=got.unrecorded,
        unreadable=got.unreadable,
        baseline_unreadable=got.baseline_unreadable,
        counts=_counts(inp, compared, new, companies),
        nights=_tide(inp.runs, compared | new),
        lead=_lead(companies, cards, inp),
        news=_news(companies),
        cards=tuple(cards),
        companies=tuple(companies),
    )
