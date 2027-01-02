"""Front Page (``docs/dashboards/front-page.md``): the night What Changed lists, told as stories. The changes are
What Changed's own (``what_changed``), never a second diff; this module groups them one story per company across its
cards, puts each in one tier, orders them, picks the lead, says why a name left Armed and counts the night. Every
line What Changed counts is on the payload. The page words and draws it. Display only.
"""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date
from typing import Literal, TypeVar
from uuid import UUID

from dashboards.card_names import short_card_names
from dashboards.filings import source_url
from dashboards.front_page.figures import Figures, LevelKind, figures_of, same_level
from dashboards.front_page.names import display_name
from dashboards.front_page.prices import (
    Chart,
    Gap,
    Move,
    RecordedLevel,
    Tape,
    chart,
    chart_level,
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
from domain.market_time import action_day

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
    "risk_stands",  # a card stored before it kept withheld names: a risk stands on the name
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
class LoggedCard:
    """One recorded row behind a leaving. ``card`` = ``None`` when the stored card would not load. ``voting`` = the
    voting names of the roster the row was recorded from (``None`` = no roster snapshot by then)."""

    card: CallCard | None
    voting: frozenset[UUID] | None = None


@dataclass(frozen=True)
class FrontPageInputs:
    """What the router read, for the cards in ``names``."""

    names: Mapping[UUID, str]
    now: Mapping[UUID, RecordedCall]  # each card's row in effect on ``latest``
    baseline: Mapping[UUID, RecordedCall]  # and on ``baseline_on``
    latest: date | None
    baseline_on: date | None
    asof: date  # the view's day, whose price scale the tapes are on
    origin: date  # where the countdowns count from
    opens_on: date | None = None  # the session the live view is for, ``None`` on a past one
    tickers: Mapping[UUID, str | None] = field(default_factory=dict)
    registered: Mapping[UUID, str | None] = field(default_factory=dict)
    ciks: Mapping[UUID, str | None] = field(default_factory=dict)
    runs: Mapping[UUID, Sequence[LogRow]] = field(default_factory=dict)  # every row to ``latest``
    # the rows ``leaving_rows`` names, by card and night; one not here reads as the card's row on ``latest``
    log: Mapping[tuple[UUID, date], LoggedCard] = field(default_factory=dict)
    # per card, the voting names of its roster at the end of ``latest``; a card with no snapshot is absent
    voting: Mapping[UUID, frozenset[UUID]] = field(default_factory=dict)
    tapes: Mapping[UUID, Tape] = field(default_factory=dict)  # one per company with a change
    sessions: Sequence[date] = ()


# ---------------------------------------------------------------------------------------------------------
# the payload
# ---------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Event:
    """One signal's change on one company, once for all the cards that show it in the same words. ``label`` = the
    record's own sentence. ``continuing``: the card already had this fall on the baseline night, which What
    Changed lists again because a fall is dated at the newest bar. ``news``: it rests on something other than
    prices. ``entry``: an entry signal, else a risk. ``trigger`` = the recorded signal and ``recorded_on`` the night
    of the row that holds it, both for the compute only."""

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
    trigger: TriggerRef
    recorded_on: date


@dataclass(frozen=True)
class LeftReason:
    """One line of the record behind a leaving: a risk (``effect`` as recorded) or a signal that stopped.
    ``trigger`` and ``recorded_on`` are for the compute only, as on ``Event``."""

    kind: Kind
    label: str
    figures: Figures
    sources: tuple[SourceLink, ...] = ()
    effect: Literal["blocked", "de_armed"] | None = None
    on: date | None = None
    trigger: TriggerRef | None = None
    recorded_on: date | None = None


@dataclass(frozen=True)
class Signal:
    """A recorded signal that is not a line of the night, as the card words it. ``on`` = its date."""

    kind: Kind
    label: str
    figures: Figures
    sources: tuple[SourceLink, ...]
    on: date | None


@dataclass(frozen=True)
class LeftArmed:
    """Why a name left a card's armed list, read on the night it left, and how long it was on it."""

    code: LeftCode
    reasons: tuple[LeftReason, ...]
    left_on: date | None  # the night of the first row without it; ``None`` = no run is recorded
    armed_on: date | None
    sessions: int | None  # from its arm night through its last armed night
    over: bool  # the run reaches the card's first recorded night, so it may be longer
    since: Move  # its return from the arm night to the page's session
    # facts beside the reason, stated without blame: off the voting names by the end of the page's night, and
    # (``off_card`` only) the last day of an entry window that had ended by itself
    off_since: bool = False
    window_ended: date | None = None


@dataclass(frozen=True)
class CompanyOnCard:
    """A company's place on one card where it has a line. ``changes`` = its name lines there; ``armed`` = on the
    card's armed list now; ``tier`` and ``side`` = its square on the Night map.

    On a card it newly armed on: ``earlier`` = what it is armed on that had already fired on the baseline night,
    ``lifted`` = the risks the baseline card had on it that this one does not. Both are stated, neither is blamed.
    """

    thesis_id: UUID
    changes: tuple[Change, ...]
    armed: bool
    tier: Tier
    side: Side
    left: LeftArmed | None
    earlier: tuple[Signal, ...] = ()
    lifted: tuple[Signal, ...] = ()


@dataclass(frozen=True)
class Telling:
    """The company told from one of its tiers: what a headline may quote and the level its chart draws, which are
    the same signal's."""

    tier: Tier
    event: (
        int | None
    )  # the signal's place in ``events``; ``None`` = no signal of the night is behind the tier
    level: (
        float | None
    )  # its level on the chart's price scale; ``None`` = none, or the closes do not bear it out
    level_kind: LevelKind | None
    average_days: int | None
    level_adjusted: bool  # a split since the recorded night moved it
    level_gap: Gap | None  # why a recorded level is not drawn


@dataclass(frozen=True)
class Company:
    """One story. ``name`` = the short form of ``registered_name``. ``also_armed_on`` = the cards it is armed on
    with no line tonight. ``told`` = one telling per tier it has on any card, its own tier's first.
    """

    security_id: UUID
    ticker: str | None
    name: str | None
    registered_name: str | None
    tier: Tier
    move: Move
    chart: Chart
    told: tuple[Telling, ...]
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
    ``left_armed - left_still_armed == left``. ``armed_before`` is ``None`` when no card was compared.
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
    reason, one company counted once per card it left."""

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
    opens_on: date | None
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
    """Did the baseline card already carry this very fall on the name: the same level lost, not one like it?"""
    return t.kind == Kind.BREAKDOWN and any(
        r.kind == t.kind and r.security_id == t.security_id and same_level(t, r)
        for r in before.risk_signals
    )


def _sources(t: TriggerRef, cik: str | None) -> tuple[SourceLink, ...]:
    return tuple(SourceLink(p.source, p.ref, source_url(p.ref, cik)) for p in t.sources)


def _event(item: ChangeItem, now: RecordedCall, base: RecordedCall, cik: str | None) -> Event:
    assert item.security_id is not None and item.signal_kind is not None
    assert now.card is not None and base.card is not None
    risk = item.change == "risk_new"
    row = base if item.change == "trigger_gone" else now
    assert row.card is not None
    t = _match(
        row.card.risk_signals if risk else row.card.triggers_fired,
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
        continuing=risk and _fell_before(t, base.card),
        figures=figures_of(t),
        sources=_sources(t, cik),
        thesis_ids=(item.thesis_id,),
        trigger=t,
        recorded_on=row.asof,
    )


def _merged(events: Iterable[Event]) -> tuple[Event, ...]:
    """The same signal in the same words on several cards, once with all of them."""
    out: dict[tuple, Event] = {}
    for e in events:
        key = (e.change, e.kind, e.on, e.previous_on, e.label, e.continuing, e.sources)
        seen = out.get(key)
        out[key] = (
            e if seen is None else replace(seen, thesis_ids=(*seen.thesis_ids, *e.thesis_ids))
        )
    return tuple(out.values())


def event_tier(e: Event) -> Tier:
    if e.change == "trigger_gone":
        return "stopped"
    if e.change == "trigger_redated":
        return "still_firing"
    if e.continuing:
        return "still_below"
    if e.news:
        return "news"
    if e.kind == Kind.TECHNICAL_BREAKOUT:
        return "broke_out"
    return "fell_back" if e.kind == Kind.BREAKDOWN else "other_new"


_NAME_TIER: dict[Change, Tier] = {"armed": "newly_armed", "no_longer_armed": "left_armed"}


def tier_of(changes: Iterable[Change], events: Iterable[Event]) -> Tier:
    """The first tier any of the lines belongs to."""
    found = {_NAME_TIER.get(c, "other_new") for c in changes} | {event_tier(e) for e in events}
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


def _standing(card: CallCard, sid: UUID) -> list[TriggerRef]:
    """The name's risks, a fall first: its level is the one the chart draws."""
    risks = [t for t in card.risk_signals if t.security_id == sid]
    return sorted(risks, key=lambda t: t.kind != Kind.BREAKDOWN)


def _armed_on(card: CallCard, sid: UUID) -> list[TriggerRef]:
    """The entry signals the card's armed call on ``sid`` rests on; a card that kept none on the member answers with
    the name's fired signals."""
    member = next((m for m in card.armed_members if m.security_id == sid), None)
    if member is not None and member.triggers:
        return list(member.triggers)
    return [t for t in card.triggers_fired if t.security_id == sid]


def why_left(
    sid: UUID, gone: CallCard, last: CallCard | None, voting: frozenset[UUID] | None
) -> tuple[LeftCode, list[tuple[TriggerRef | None, RiskWithheldReason | None]]]:
    """Why ``sid`` is not on ``gone``'s armed list, from the record alone: the code, and the recorded signals behind
    it (with the withheld reason that quotes one). ``gone`` = the first row without it, ``last`` = the row before
    (``None`` = it would not load), ``voting`` = the voting names ``gone`` was recorded from."""
    held = next((m for m in gone.risk_withheld_members if m.security_id == sid), None)
    if held is not None:
        # the fall first: it is what the code, the headline and the level are about
        reasons = sorted(held.reasons, key=lambda r: r.effect != "de_armed")
        code: LeftCode = "below_level" if reasons[0].effect == "de_armed" else "blocked"
        return code, [(_risk_ref(gone, sid, r), r) for r in reasons]
    risks: list[tuple[TriggerRef | None, RiskWithheldReason | None]] = [
        (t, None) for t in _standing(gone, sid)
    ]
    if voting is not None and sid not in voting:
        return (
            "off_card",
            risks,
        )  # its signals leave with it, so only a risk still standing is a second fact
    if "risk_withheld_members" not in gone.model_fields_set and risks:
        # the card predates the field, so its silence proves nothing: a standing risk is stated, not blamed
        return "risk_stands", risks
    if last is None:
        return "unknown", []
    firing = {t.kind for t in gone.triggers_fired if t.security_id == sid}
    stopped = [t for t in _armed_on(last, sid) if t.kind not in firing]
    return ("stopped", [(t, None) for t in stopped]) if stopped else ("unknown", [])


@dataclass(frozen=True)
class _Rows:
    """The two recorded nights a name left a card between."""

    last: LogRow  # the last that names it armed
    gone: LogRow  # the next one, without it


def _leaving(rows: Sequence[LogRow], sid: UUID) -> _Rows | None:
    nights = winning_nights(rows)
    i = next((i for i, n in enumerate(nights) if sid in n.armed_ids), None)
    return None if not i else _Rows(last=nights[i], gone=nights[i - 1])


def leaving_rows(
    now: Mapping[UUID, RecordedCall],
    baseline: Mapping[UUID, RecordedCall],
    runs: Mapping[UUID, Sequence[LogRow]],
) -> set[tuple[UUID, int]]:
    """The ``(card, seq)`` of every row ``FrontPageInputs.log`` holds: for each name armed on the earlier night and not
    on this one, the two rows it left between. Over a longer span neither need be a night the page compares.
    """
    out: set[tuple[UUID, int]] = set()
    for tid, row in now.items():
        base = baseline.get(tid)
        if row.card is None or base is None or base.card is None:
            continue  # quiet: a card not compared has no leaving, and the page counts it
        for sid in _armed_ids(base.card) - _armed_ids(row.card):
            if (at := _leaving(runs.get(tid, ()), sid)) is not None:
                out |= {(tid, at.last.seq), (tid, at.gone.seq)}
    return out


def _left(
    sid: UUID, tid: UUID, inp: FrontPageInputs, tape: Tape, session: date | None
) -> LeftArmed:
    rows = inp.runs.get(tid, ())
    at = _leaving(rows, sid)
    now, base = inp.now[tid], inp.baseline[tid]
    gone_on, last_on = (at.gone.asof, at.last.asof) if at is not None else (now.asof, base.asof)
    gone = inp.log.get((tid, gone_on), LoggedCard(now.card))
    last = inp.log.get((tid, last_on), LoggedCard(base.card))
    code, found = (
        why_left(sid, gone.card, last.card, gone.voting)
        if gone.card is not None
        else ("unknown", [])
    )
    recorded_on = last_on if code == "stopped" else gone_on
    cik = inp.ciks.get(sid)
    reasons = tuple(
        LeftReason(
            kind=(r or t).kind,  # type: ignore[union-attr]
            label=(r or t).label,  # type: ignore[union-attr]
            figures=figures_of(t) if t is not None else Figures(),
            sources=_sources(t, cik) if t is not None else (),
            effect=r.effect if r is not None else None,
            on=(r or t).event_date,  # type: ignore[union-attr]
            trigger=t,
            recorded_on=recorded_on,
        )
        for t, r in found
    )
    voting = inp.voting.get(tid)
    member = next(
        (m for m in (last.card.armed_members if last.card else ()) if m.security_id == sid), None
    )
    ended = member.arm_until if member is not None and code == "off_card" else None
    facts = {
        "code": code,
        "reasons": reasons,
        "off_since": code != "off_card" and voting is not None and sid not in voting,
        "window_ended": ended if ended is not None and ended < action_day(gone_on) else None,
    }
    arm = (
        arm_night([r for r in rows if r.asof <= at.last.asof], sid, MANAGING_RUN)
        if at is not None
        else None
    )
    if at is None or arm is None:
        before = Move(gap=Gap("before_record"))
        on = at.gone.asof if at is not None else None
        return LeftArmed(
            **facts, left_on=on, armed_on=None, sessions=None, over=False, since=before
        )
    sessions = inp.sessions
    over = arm.night == min(r.asof for r in rows) or not sessions or arm.night < sessions[0]
    # a row stands until the card's next one, so the run ends before the night that dropped the name
    spanned = sum(1 for d in sessions if arm.night <= d < at.gone.asof)
    since = (
        Move(gap=Gap("before_record", on=arm.night))
        if over
        else _safe(lambda: since_move(tape, arm.night, session), Move(gap=Gap("read_failed")))
    )
    return LeftArmed(
        **facts,
        left_on=at.gone.asof,
        armed_on=arm.night,
        sessions=max(spanned, 1),
        over=over,
        since=since,
    )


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


def _standing_level(sid: UUID, tids: Iterable[UUID], inp: FrontPageInputs) -> RecordedLevel | None:
    """A level for the chart of a story that quotes none: the breakout on the cards that changed, else the fall."""
    found: dict[Kind, RecordedLevel] = {}
    for tid in tids:
        row = inp.now[tid]
        assert row.card is not None  # a card with a name line was compared
        for t in (*row.card.triggers_fired, *row.card.risk_signals):
            if (
                t.security_id == sid
                and t.kind in (Kind.TECHNICAL_BREAKOUT, Kind.BREAKDOWN)
                and figures_of(t).level is not None
            ):
                found.setdefault(t.kind, RecordedLevel(t, row.asof))
    return found.get(Kind.TECHNICAL_BREAKOUT) or found.get(Kind.BREAKDOWN)


def _behind(tier: Tier, cards: Sequence[CompanyOnCard], events: Sequence[Event]) -> int | None:
    """The place in ``events`` of the signal ``tier`` is about, on one of ``cards``. A newly armed name's is the
    fresh breakout it armed on; a leaving has none, its reasons say it."""
    on = {k.thesis_id for k in cards}

    def about(e: Event) -> bool:
        if tier == "newly_armed":
            return e.kind == Kind.TECHNICAL_BREAKOUT and e.change in (
                "trigger_new",
                "trigger_redated",
            )
        return tier != "left_armed" and event_tier(e) == tier

    return next((i for i, e in enumerate(events) if about(e) and on & set(e.thesis_ids)), None)


def _telling(
    tier: Tier,
    sid: UUID,
    cards: Sequence[CompanyOnCard],
    events: Sequence[Event],
    inp: FrontPageInputs,
    tape: Tape,
    drawn: Chart,
) -> Telling:
    """``cards`` = the company's cards in ``tier``, ``drawn`` = its chart."""
    i = _behind(tier, cards, events)
    ref: RecordedLevel | None = None
    if tier == "left_armed":
        firsts = [k.left.reasons[0] if k.left and k.left.reasons else None for k in cards]
        first = firsts[0]
        # two leavings for different reasons are told apart in words, and neither's level is drawn for both
        if (
            first is not None
            and first.trigger is not None
            and first.recorded_on is not None
            and len(
                {
                    (k.left.code, r.label if r else None)
                    for k, r in zip(cards, firsts, strict=True)
                    if k.left
                }
            )
            == 1
        ):
            ref = RecordedLevel(first.trigger, first.recorded_on)
    elif i is not None:
        ref = RecordedLevel(events[i].trigger, events[i].recorded_on)
    if tier != "left_armed" and (ref is None or figures_of(ref.trigger).level is None):
        ref = _standing_level(sid, [k.thesis_id for k in cards], inp)
    figures = figures_of(ref.trigger) if ref is not None else Figures()
    if figures.level is None or drawn.gap is not None:
        return Telling(tier, i, None, figures.level_kind, figures.average_days, False, None)
    failed = Gap("read_failed")
    level, gap = _safe(
        lambda: (chart_level(ref, tape, inp.asof), Gap("level_scale")),  # type: ignore[arg-type]
        (None, failed),
    )
    return Telling(
        tier=tier,
        event=i,
        level=level[0] if level else None,
        level_kind=figures.level_kind,
        average_days=figures.average_days,
        level_adjusted=bool(level and level[1]),
        level_gap=None if level else gap,
    )


def _signal(t: TriggerRef, cik: str | None) -> Signal:
    return Signal(t.kind, t.label, figures_of(t), _sources(t, cik), t.event_date)


def _armed_why(
    sid: UUID, now: CallCard, base: CallCard, here: Sequence[Event], cik: str | None
) -> dict[str, tuple[Signal, ...]]:
    """What the record holds behind a name newly armed beside the night's own lines (``here``): ``earlier`` and
    ``lifted`` of ``CompanyOnCard``. A risk lifts when no risk of its kind, and of its kind of level, is left.
    """
    tonight = {(e.kind, e.on) for e in here if e.change in ("trigger_new", "trigger_redated")}
    left = {(t.kind, figures_of(t).level_kind) for t in _standing(now, sid)}
    return {
        "earlier": tuple(
            _signal(t, cik) for t in _armed_on(now, sid) if (t.kind, t.event_date) not in tonight
        ),
        "lifted": tuple(
            _signal(t, cik)
            for t in _standing(base, sid)
            if (t.kind, figures_of(t).level_kind) not in left
        ),
    }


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
        now, base = inp.now[tid], inp.baseline[tid]
        # a card with a name line was compared
        assert now.card is not None and base.card is not None
        here = [_event(i, now, base, inp.ciks.get(sid)) for i in lines if i.signal_kind is not None]
        changes = tuple(i.change for i in lines if i.signal_kind is None)
        tier = tier_of(changes, here)
        cards.append(
            CompanyOnCard(
                thesis_id=tid,
                changes=changes,
                armed=sid in _armed_ids(now.card),
                tier=tier,
                side=side_of(tier, here),
                left=(
                    _left(sid, tid, inp, tape, session) if "no_longer_armed" in changes else None
                ),
                **(
                    _armed_why(sid, now.card, base.card, here, inp.ciks.get(sid))
                    if "armed" in changes
                    else {}
                ),
            )
        )
        events += here
    tier = min((c.tier for c in cards), key=TIERS.index)
    prior = max((d for d in inp.sessions if session is not None and d < session), default=None)
    failed = Gap("read_failed")
    registered = inp.registered.get(sid)
    merged = _merged(events)
    drawn = _safe(lambda: chart(tape, session), Chart(gap=failed))
    return Company(
        security_id=sid,
        ticker=inp.tickers.get(sid),
        name=display_name(registered),
        registered_name=registered,
        tier=tier,
        move=_safe(lambda: day_move(tape, session, prior), Move(gap=failed)),
        chart=drawn,
        told=tuple(
            _telling(t, sid, [k for k in cards if k.tier == t], merged, inp, tape, drawn)
            for t in TIERS
            if any(k.tier == t for k in cards)
        ),
        cards=tuple(cards),
        also_armed_on=tuple(
            tid
            for tid, row in inp.now.items()
            if tid not in by_card and row.card is not None and sid in _armed_ids(row.card)
        ),
        events=merged,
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
        armed_before=len(before) if compared else None,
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
        places = [(pool[0], k) for k in pool[0].cards if change in k.changes]
    else:
        picked = [
            c for c in pool if any(k.thesis_id == top and change in k.changes for k in c.cards)
        ]
        tid = top
        places = [(c, k) for c in picked for k in c.cards if k.thesis_id == top]
    return Lead(
        kind=kind,
        thesis_id=tid,
        company_ids=tuple(c.security_id for c in picked),
        broke_out=len(
            {
                c.security_id
                for c, k in places
                if kind == "newly_armed" and _armed_on_breakout(c.security_id, k.thesis_id, inp)
            }
        ),
        why=dict(Counter(k.left.code for _, k in places if k.left is not None)),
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
        opens_on=inp.opens_on,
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
