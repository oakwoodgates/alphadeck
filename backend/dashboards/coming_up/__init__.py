"""Coming Up (``docs/dashboards/coming-up.md``): every catalyst of every live card, placed by what its date or its
timing words say, with each card's latest entry window and exit-by.

``coming_up`` is pure: ``today`` is a parameter. Every catalyst lands in exactly one ``Place``, so the counts add up
to all of them; one that cannot be placed carries the reason. What is filtered, grouped by day or led with is the
page's own work over this payload. The cards and their latest calls are the Catalyst Calendar's read, so the two
pages cannot disagree on what exists. Display only.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from typing import Literal
from uuid import UUID

from dashboards.card_names import short_card_names
from dashboards.catalyst_calendar import LatestCall
from dashboards.coming_up.kinds import KindGroup, kind_group
from dashboards.coming_up.timing import NoTiming, Span, UnplacedReason, read_timing
from domain.thesis import Catalyst, Thesis

Place = Literal["dated", "range", "passed", "range_passed", "unplaced", "no_timing"]
PLACES: tuple[Place, ...] = (
    "dated",
    "range",
    "passed",
    "range_passed",
    "unplaced",
    "no_timing",
)


@dataclass(frozen=True)
class Card:
    """A live card and its latest recorded call's two clocks, as recorded: a clock may have passed."""

    thesis_id: UUID
    name: str
    short_name: str
    state: str | None
    entry_window_end: date | None
    exit_by: date | None
    catalysts: int


@dataclass(frozen=True)
class OnCard:
    """One catalyst row behind an entry, with the kind and the timing words that card holds."""

    thesis_id: UUID
    catalyst_id: UUID
    kind: str | None
    when_label: str | None


@dataclass(frozen=True)
class Entry:
    """One event as worded: the catalysts that share a place in time, the exact same label and a kind group."""

    key: str
    place: Place
    label: str
    kind_group: KindGroup
    on: date | None
    start: date | None
    end: date | None
    unplaced_reason: UnplacedReason | None
    on_cards: tuple[OnCard, ...]


@dataclass(frozen=True)
class Counts:
    """Catalysts, one per card row, never merged entries."""

    all: int
    dated: int
    range: int
    passed: int
    range_passed: int
    unplaced: int
    no_timing: int


@dataclass(frozen=True)
class ComingUp:
    today: date
    live_cards: int
    cards_without_calls: int
    cards_without_catalysts: int
    counts: Counts
    cards: tuple[Card, ...]
    entries: tuple[Entry, ...]


@dataclass(frozen=True)
class _Placed:
    place: Place
    on: date | None = None
    start: date | None = None
    end: date | None = None
    reason: UnplacedReason | None = None


def _place(c: Catalyst, today: date) -> _Placed:
    """A date on the card always wins over its words. A range has passed once its last day has; one with no last
    day never does."""
    if c.when_date is not None:
        return _Placed("dated" if c.when_date >= today else "passed", on=c.when_date)
    timing = read_timing(c.when_label)
    if isinstance(timing, Span):
        over = timing.end is not None and timing.end < today
        return _Placed("range_passed" if over else "range", start=timing.start, end=timing.end)
    if isinstance(timing, NoTiming):
        return _Placed("no_timing")
    return _Placed("unplaced", reason=timing.reason)


def _order(e: Entry) -> tuple:
    """Within a place: by day, a range by its end and then its start (an open side last), then by wording."""
    return (
        PLACES.index(e.place),
        e.on or e.end or date.max,
        e.start or date.min,
        e.label.casefold(),
        e.key,
    )


def coming_up(
    theses: Iterable[Thesis], latest: Mapping[UUID, LatestCall], *, today: date
) -> ComingUp:
    """The payload over ``theses`` (the live cards; the caller leaves archived ones out)."""
    theses = sorted(theses, key=lambda t: (t.name.casefold(), str(t.id)))
    short = short_card_names({t.id: t.name for t in theses})
    tally: dict[Place, int] = dict.fromkeys(PLACES, 0)
    merged: dict[tuple, list[OnCard]] = {}
    for t in theses:
        for c in t.catalysts:
            at = _place(c, today)
            tally[at.place] += 1
            words = c.when_label if at.place in ("unplaced", "no_timing") else None
            same = (at, c.label.strip(), kind_group(c.kind), (words or "").strip())
            merged.setdefault(same, []).append(OnCard(t.id, c.id, c.kind or None, c.when_label))

    entries = [
        Entry(
            key=str(on_cards[0].catalyst_id),
            place=at.place,
            label=label,
            kind_group=group,
            on=at.on,
            start=at.start,
            end=at.end,
            unplaced_reason=at.reason,
            on_cards=tuple(on_cards),
        )
        for (at, label, group, _), on_cards in merged.items()
    ]
    no_call = LatestCall(state="", arm_until=None, exit_by=None)
    cards = []
    for t in theses:
        call = latest.get(t.id, no_call)
        cards.append(
            Card(
                thesis_id=t.id,
                name=t.name,
                short_name=short[t.id],
                state=call.state or None,
                entry_window_end=call.arm_until,
                exit_by=call.exit_by,
                catalysts=len(t.catalysts),
            )
        )
    return ComingUp(
        today=today,
        live_cards=len(theses),
        cards_without_calls=sum(1 for t in theses if t.id not in latest),
        cards_without_catalysts=sum(1 for t in theses if not t.catalysts),
        counts=Counts(all=sum(len(t.catalysts) for t in theses), **tally),
        cards=tuple(cards),
        entries=tuple(sorted(entries, key=_order)),
    )
