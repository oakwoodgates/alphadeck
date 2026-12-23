"""What Changed (``docs/dashboards/what-changed.md``): what moved on the live cards between two
recorded nights (states, keys, names, triggers) and the clocks coming due on the newest one. A
card's call in effect at a night is its ``calls`` row with the greatest ``(asof, seq)`` on or before
it. A trigger's identity is kind, security and event date, never its label, so a continuing signal
never reads as new. Cards with no recorded call, or an unread one, are counted. Display only.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Literal
from uuid import UUID

from dashboards.filings import source_url
from domain.call import CallCard, MemberCall, TriggerRef
from domain.enums import Kind, State

# the entry window "closes in N days" while arm_until is within this many calendar days of the countdown origin (0..3)
ENTRY_WINDOW_DAYS = 3
LAST_WEEK_DAYS = 7

SinceMode = Literal["last_night", "7d", "date"]
Section = Literal["column_moves", "keys", "names", "triggers", "clocks", "new_cards"]
Change = Literal[
    "state",  # column_moves
    "key_on",  # keys
    "key_off",
    "armed",  # names
    "no_longer_armed",
    "new_watch",
    "trigger_new",  # triggers
    "trigger_gone",
    "risk_new",
    "trigger_redated",
    "entry_window",  # clocks
    "exit_by",
    "new_card",  # new_cards
]

# the page's section order (group by kind)
SECTIONS: tuple[Section, ...] = (
    "column_moves",
    "keys",
    "names",
    "triggers",
    "clocks",
    "new_cards",
)

_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


# ---------------------------------------------------------------------------------------------------------
# the "since" selector
# ---------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Since:
    mode: SinceMode
    on: date | None = None  # the picked date, for mode "date"


class SinceOutOfRange(ValueError):
    """A picked date outside the record: after T, or before the first recorded night."""


def parse_since(raw: str) -> Since:
    """``last_night`` | ``7d`` | ``YYYY-MM-DD``; anything else raises ``ValueError``."""
    if raw == "last_night":
        return Since("last_night")
    if raw == "7d":
        return Since("7d")
    if _DATE.fullmatch(raw):
        return Since("date", date.fromisoformat(raw))  # an impossible date raises ValueError
    raise ValueError(f"since must be last_night, 7d or a YYYY-MM-DD date, not {raw!r}")


def baseline_date(
    since: Since, *, latest: date | None, previous: date | None, first: date | None
) -> date | None:
    """The baseline night for ``since``. ``latest`` = T; ``first``: the first recorded night
    (``None`` = an empty log, no baseline); ``previous``: the greatest recorded night before T
    (``None`` = no "last night" baseline). A picked date after T or before ``first`` raises
    ``SinceOutOfRange``.
    """
    if latest is None:
        return None
    if since.mode == "last_night":
        return previous
    if since.mode == "7d":
        return latest - timedelta(days=LAST_WEEK_DAYS)
    assert since.on is not None
    if since.on > latest:
        raise SinceOutOfRange(
            f"{since.on.isoformat()} is after the newest recorded night ({latest.isoformat()})"
        )
    if first is not None and since.on < first:
        raise SinceOutOfRange(
            f"{since.on.isoformat()} is before the first recorded night ({first.isoformat()})"
        )
    return since.on


# ---------------------------------------------------------------------------------------------------------
# the payload
# ---------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class RecordedCall:
    """One ``calls`` row in effect on a night: its own night (``asof``), its insertion order (``seq``),
    whether ``pipeline.backfill`` wrote it (``reconstructed``) and the card (``None`` = the stored card would
    not load)."""

    asof: date
    seq: int
    reconstructed: bool
    card: CallCard | None


@dataclass(frozen=True)
class CardRef:
    thesis_id: UUID
    thesis_name: str


@dataclass(frozen=True)
class SourceLink:
    """First provenance on a trigger or risk line; ``url`` is ``None`` when no link can be built."""

    source: str
    ref: str
    url: str | None = None


@dataclass(frozen=True)
class ChangeItem:
    """One line. ``security_id`` / ``ticker``: set for a name or a trigger (``None`` = card-level,
    or no ticker). ``on``: the trigger's event date or the clock's date; ``previous_on``: a re-dated
    trigger's baseline event date; ``days``: calendar days from the countdown origin to
    ``arm_until``. ``source``: a trigger line's first provenance. ``reconstructed``: the now row was
    written by ``pipeline.backfill``.
    """

    section: Section
    change: Change
    thesis_id: UUID
    thesis_name: str
    reconstructed: bool = False
    security_id: UUID | None = None
    ticker: str | None = None
    from_state: State | None = None
    to_state: State | None = None
    label: str | None = None
    signal_kind: Kind | None = None
    on: date | None = None
    previous_on: date | None = None
    days: int | None = None
    source: SourceLink | None = None


@dataclass(frozen=True)
class WhatChanged:
    latest: date | None  # T: the newest recorded night across the live cards (None = an empty log)
    baseline: date | None  # the baseline night (None = no earlier night to compare)
    live_cards: int
    cards_with_change: int
    unrecorded: tuple[CardRef, ...]  # live cards with no recorded call yet (by name)
    unreadable: tuple[CardRef, ...]  # live cards whose newest recorded call would not load
    baseline_unreadable: tuple[CardRef, ...]  # live cards whose baseline call would not load
    items: tuple[ChangeItem, ...]


# ---------------------------------------------------------------------------------------------------------
# the diff
# ---------------------------------------------------------------------------------------------------------


def _trigger_id(t: TriggerRef) -> tuple[Kind, UUID, date | None]:
    """Kind, security, event date: never the label, whose numbers move night to night."""
    return (t.kind, t.security_id, t.event_date)


def _triggers(refs: Iterable[TriggerRef]) -> dict[tuple, TriggerRef]:
    """By identity; a re-listed identity keeps its first entry and its label (the same signal, once)."""
    out: dict[tuple, TriggerRef] = {}
    for t in refs:
        out.setdefault(_trigger_id(t), t)
    return out


def _redated(new: list[TriggerRef], gone: list[TriggerRef]) -> list[tuple[TriggerRef, TriggerRef]]:
    """The fired triggers that only moved their event date, as ``(now, baseline)`` pairs: per
    ``(kind, security)``, EXACTLY one new and EXACTLY one gone. Any other count pairs nothing (those stay
    separate new / gone lines)."""

    def by_name(refs: list[TriggerRef]) -> dict[tuple[Kind, UUID], list[TriggerRef]]:
        out: dict[tuple[Kind, UUID], list[TriggerRef]] = {}
        for t in refs:
            out.setdefault((t.kind, t.security_id), []).append(t)
        return out

    gone_by = by_name(gone)
    return [
        (now[0], gone_by[k][0])
        for k, now in by_name(new).items()
        if len(now) == 1 and len(gone_by.get(k, ())) == 1
    ]


def _members(members: Iterable[MemberCall]) -> list[UUID]:
    seen: list[UUID] = []
    for m in members:
        if m.security_id not in seen:
            seen.append(m.security_id)
    return seen


def _first_source(t: TriggerRef, ciks: Mapping[UUID, str | None] | None) -> SourceLink | None:
    cik = ciks.get(t.security_id) if ciks else None
    for p in t.sources:
        return SourceLink(p.source, p.ref, source_url(p.ref, cik))
    return None


def _card_changes(
    ref: CardRef,
    now: RecordedCall,
    base: RecordedCall | None,
    tickers: Mapping[UUID, str | None],
    *,
    ciks: Mapping[UUID, str | None] | None = None,
    latest: date,
    baseline_on: date | None,
    origin: date,
) -> list[ChangeItem]:
    """One card's lines, in the fixed in-card order. ``origin`` = where the entry-window countdown counts from.
    ``now`` holds a card. A baseline that would not load gives the clocks alone, which need no baseline.
    """
    items: list[ChangeItem] = []

    def add(section: Section, change: Change, **kw) -> None:
        if (sid := kw.get("security_id")) is not None:
            kw["ticker"] = tickers.get(sid)
        items.append(
            ChangeItem(
                section=section,
                change=change,
                thesis_id=ref.thesis_id,
                thesis_name=ref.thesis_name,
                reconstructed=now.reconstructed,
                **kw,
            )
        )

    def by_ticker(sid: UUID) -> tuple[str, str]:
        return ((tickers.get(sid) or "").casefold(), str(sid))

    def add_clocks() -> None:
        # on the now card as of T: the entry window counts down from the origin; the exit-by is a span
        if (
            n.arm_until is not None
            and 0 <= (days := (n.arm_until - origin).days) <= ENTRY_WINDOW_DAYS
        ):
            add("clocks", "entry_window", on=n.arm_until, days=days)
        if n.exit_by is not None and baseline_on < n.exit_by <= latest:
            add("clocks", "exit_by", on=n.exit_by)

    n = now.card
    if base is None or baseline_on is None:
        add("new_cards", "new_card", to_state=n.state)
        return items
    b = base.card
    if b is None:
        add_clocks()
        return items

    # 1. column moves
    if n.state != b.state:
        add("column_moves", "state", from_state=b.state, to_state=n.state)

    # 2. keys turned (the key's own label, on and off)
    for nk, bk in ((n.key_conviction, b.key_conviction), (n.key_confirmation, b.key_confirmation)):
        if nk.turned != bk.turned:
            add("keys", "key_on" if nk.turned else "key_off", label=nk.label)

    # 3. names, matched by security
    now_armed, base_armed = _members(n.armed_members), _members(b.armed_members)
    base_watch = set(_members(b.watch_members))
    for change, sids in (
        ("armed", [s for s in now_armed if s not in base_armed]),
        ("no_longer_armed", [s for s in base_armed if s not in now_armed]),
        ("new_watch", [s for s in _members(n.watch_members) if s not in base_watch]),
    ):
        for sid in sorted(sids, key=by_ticker):
            add("names", change, security_id=sid)

    # 4. triggers (identity = kind, security, event date; a new line carries the now card's label, a gone
    # line the baseline card's, since each comes from its own card's map). A fired trigger that only moved
    # its event date is one re-dated line, never a gone + new pair; risk signals are never re-dated.
    now_fired, base_fired = _triggers(n.triggers_fired), _triggers(b.triggers_fired)
    base_risk = _triggers(b.risk_signals)
    fired_new = [t for k, t in now_fired.items() if k not in base_fired]
    fired_gone = [t for k, t in base_fired.items() if k not in now_fired]
    redated = _redated(fired_new, fired_gone)
    paired = {(t.kind, t.security_id) for t, _ in redated}

    def trigger_order(t: TriggerRef) -> tuple:
        return (*by_ticker(t.security_id), t.kind.value, t.label, t.event_date or date.min)

    for change, refs in (
        ("trigger_new", [t for t in fired_new if (t.kind, t.security_id) not in paired]),
        ("trigger_gone", [t for t in fired_gone if (t.kind, t.security_id) not in paired]),
        ("risk_new", [t for k, t in _triggers(n.risk_signals).items() if k not in base_risk]),
    ):
        for t in sorted(refs, key=trigger_order):
            add(
                "triggers",
                change,
                security_id=t.security_id,
                label=t.label,
                signal_kind=t.kind,
                on=t.event_date,
                source=_first_source(t, ciks),
            )
    for t, was in sorted(redated, key=lambda pair: trigger_order(pair[0])):
        add(
            "triggers",
            "trigger_redated",
            security_id=t.security_id,
            label=t.label,  # the now card's
            signal_kind=t.kind,
            on=t.event_date,
            previous_on=was.event_date,
            source=_first_source(t, ciks),
        )

    # 5. clocks
    add_clocks()
    return items


def security_ids(rows: Iterable[RecordedCall]) -> set[UUID]:
    """Every security a line can name on these cards (armed and watch members, triggers, risk signals): the
    ids the router resolves to tickers."""
    return {
        sid
        for r in rows
        if r.card is not None
        for sid in (
            *(m.security_id for m in (*r.card.armed_members, *r.card.watch_members)),
            *(t.security_id for t in (*r.card.triggers_fired, *r.card.risk_signals)),
        )
    }


def _name_key(ref: CardRef) -> tuple[str, str]:
    return (ref.thesis_name.casefold(), str(ref.thesis_id))


def what_changed(
    names: Mapping[UUID, str],
    now: Mapping[UUID, RecordedCall],
    baseline: Mapping[UUID, RecordedCall],
    tickers: Mapping[UUID, str | None],
    *,
    ciks: Mapping[UUID, str | None] | None = None,
    latest: date | None,
    baseline_on: date | None,
    origin: date | None = None,
) -> WhatChanged:
    """The What Changed payload over the live cards ``names`` (``thesis_id -> name``). ``now`` /
    ``baseline``: each card's recorded call in effect at ``latest`` (T) and at ``baseline_on``; a
    card absent from ``now`` has no recorded call, one absent from ``baseline`` is new. Cards
    outside ``names`` are ignored. ``origin``: where the entry-window countdown counts from
    (``latest`` when none).
    """
    refs = sorted((CardRef(tid, nm) for tid, nm in names.items()), key=_name_key)
    items: list[ChangeItem] = []
    unrecorded: list[CardRef] = []
    unreadable: list[CardRef] = []
    baseline_unreadable: list[CardRef] = []
    for ref in refs:
        row = now.get(ref.thesis_id)
        if row is None or latest is None:
            unrecorded.append(ref)
            continue  # quiet: listed on the page as a card with no recorded call
        if row.card is None:  # there is a call and it would not load: not "no recorded call"
            unreadable.append(ref)
            continue
        base = baseline.get(ref.thesis_id)
        if base is not None and base.card is None:
            baseline_unreadable.append(ref)
        items += _card_changes(
            ref,
            row,
            base,
            tickers,
            ciks=ciks,
            latest=latest,
            baseline_on=baseline_on,
            origin=origin or latest,
        )
    # cards are already in name order and each card's lines in its fixed order: a stable sort by section
    items.sort(key=lambda i: SECTIONS.index(i.section))
    return WhatChanged(
        latest=latest,
        baseline=baseline_on,
        live_cards=len(refs),
        cards_with_change=len({i.thesis_id for i in items}),
        unrecorded=tuple(unrecorded),
        unreadable=tuple(unreadable),
        baseline_unreadable=tuple(baseline_unreadable),
        items=tuple(items),
    )
