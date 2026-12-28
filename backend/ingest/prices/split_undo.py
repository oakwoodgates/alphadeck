"""Puts Yahoo's series on the store's scale while a listed split is not in force: the mirror of
``split_normalize``. Pure. Used only while Massive.com is asked first.

Yahoo can re-base its whole history before a split's first session. The list's exact factor is divided out again
when Yahoo's closes have moved from the stored ones by it, so nothing downstream sees it. A split-sized
move no listed split explains is held: Yahoo's history is left out of the pass.
"""

from __future__ import annotations

import math
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date
from fractions import Fraction

from domain.splits import (
    LIVE_STATUSES,
    SESSION_TOLERANCE,
    STATUS_NEEDS_REVIEW,
    ListedSplit,
    applicable,
    session_distance,
    steps_by,
    tape_can_tell,
)
from ingest.prices.protected_scale import (
    AGREE_SHARE,
    MIN_SESSIONS,
    NEIGHBORS,
    ONE,
    listed_scales,
    named,
    unlisted_move,
)
from ingest.prices.source import VendorAnswer, last_price_on
from ingest.prices.split_normalize import _scale

# what the pass says of a company (``YahooSeries.note``)
STEP_LEFT = "needs_review_step"  # a split the list does not trust yet has traded; its step stays
TRADED_EARLY = "traded_early"  # a listed split traded before its listed first session
UNLISTED = (
    "unlisted_move"  # Yahoo moved its history by a split's size and no listed split explains it
)


@dataclass(frozen=True)
class Traded:
    """A listed split past its first session and not in force, whose real step stands in the stored closes: from
    ``prior`` to ``first``, the first bar on or after its listed first session. ``moved`` = Yahoo's history has
    moved by its factor; ``tonight`` = Massive.com's close, when ``first`` is the session priced."""

    split: ListedSplit
    moved: bool
    prior: date
    prior_close: float
    first: date
    close: float
    tonight: float | None = None


@dataclass(frozen=True)
class YahooSeries:
    """Yahoo's settled bars and answer as the pass may use them. ``undone``: the days a factor was divided out
    of. ``in_force``: the splits applied; ``waiting``: the near ones that are not; ``traded``: those of them that
    traded. ``unlisted``: the held factor; ``bars`` then has the session's bar at most."""

    bars: list[dict]
    answer: VendorAnswer
    in_force: list[ListedSplit]
    waiting: tuple[ListedSplit, ...] = ()
    undone: frozenset[date] = frozenset()
    note: str | None = None
    unlisted: float | None = None
    traded: tuple[Traded, ...] = ()


def not_in_force(
    listed: Sequence[ListedSplit], in_force: Sequence[ListedSplit]
) -> list[ListedSplit]:
    """The listed splits that may still come into force: a rejected or revoked one is none."""
    live = (*LIVE_STATUSES, STATUS_NEEDS_REVIEW)
    return [x for x in listed if x.status in live and x not in in_force]


def nearest(ratio: float, scales: Collection[float]) -> float:
    return min(scales, key=lambda k: abs(math.log(ratio / k)))


def last_close(stored: Mapping[date, Mapping], session: date) -> tuple[date, float] | None:
    """The newest stored close before ``session``, and its day."""
    d = max((d for d, r in stored.items() if d < session and r.get("close")), default=None)
    return None if d is None else (d, float(stored[d]["close"]))


def on_store_scale(
    bars: Sequence[Mapping],
    answer: VendorAnswer,
    stored: Mapping[date, Mapping],
    listed: Sequence[ListedSplit],
    session: date,
    *,
    theirs: float | None,
) -> YahooSeries:
    """Yahoo's ``bars`` for a pass over ``session`` (module docstring). ``stored``: the newest version per date;
    ``theirs``: Massive.com's as-traded close for the session."""
    out = [dict(b) for b in bars]
    in_force = applicable(listed, on=session)
    waiting = sorted(
        (
            x
            for x in not_in_force(listed, in_force)
            if x.factor != ONE and session_distance(session, x.effective_date) <= SESSION_TOLERANCE
        ),
        key=lambda x: x.effective_date,
        reverse=True,
    )
    # before a split in force the two may differ by its factor, which is the normalizer's to read
    since = max((x.effective_date for x in in_force), default=date.min)
    last = last_close(stored, session)
    undone: set[date] = set()
    note = None
    traded = []
    for x in waiting:
        reads = _reads(out, stored, x, since, session)
        moved = _moved(reads, x.factor)
        if x.effective_date <= session:
            t = _traded(out, answer, stored, x, session, moved=moved, theirs=theirs)
            if t is not None:
                traded.append(t)
                note = STEP_LEFT
            elif moved and next(reversed(reads.values())) == ONE:
                note = TRADED_EARLY  # its newest sessions before the listed one are already on one scale
        if not moved:
            continue  # quiet: Yahoo does not show this split, so there is nothing to undo
        lacks = _by_day(out, reads, x)
        if x.effective_date > session:
            y = _price(out, answer, session)
            as_served = y is not None and _as_served(y, x, reads, last, theirs)
            if as_served:
                lacks.discard(session)
                old = float(stored[max(d for d, k in reads.items() if k == x.factor)]["close"])
                if theirs and nearest(theirs / old, (1.0, float(x.factor))) != 1.0:
                    note = TRADED_EARLY
            elif y is not None:
                answer = _answer_over(answer, x.factor)
        out = [_scale(b, 1 / float(x.factor)) if b["d"] in lacks else b for b in out]
        undone |= lacks & {b["d"] for b in out}
    closes = {b["d"]: float(b["close"]) for b in out if b["d"] in answer.closes and b.get("close")}
    got = YahooSeries(
        out,
        replace(answer, closes={**answer.closes, **closes}),
        in_force,
        tuple(waiting),
        frozenset(undone),
        note,
        traded=tuple(traded),
    )
    m = _unlisted(out, stored, listed, in_force, session)
    return got if m is None else _held(got, m, session, last, theirs)


def _traded(
    bars: Sequence[Mapping],
    answer: VendorAnswer,
    stored: Mapping[date, Mapping],
    split: ListedSplit,
    session: date,
    *,
    moved: bool,
    theirs: float | None,
) -> Traded | None:
    """The split's step in the closes as stored once tonight's is; ``None`` when they do not step by about it."""
    closes = {d: float(r["close"]) for d, r in stored.items() if d < session and r.get("close")}
    held = stored.get(session)
    tonight = theirs or (held.get("close") if held else None) or _price(bars, answer, session)
    if tonight:
        closes[session] = float(tonight)
    prior = max((d for d in closes if d < split.effective_date), default=None)
    first = min((d for d in closes if d >= split.effective_date), default=None)
    if prior is None or first is None or not steps_by(closes[first] / closes[prior], split.factor):
        return None
    ours = theirs if first == session else None
    return Traded(split, moved, prior, closes[prior], first, closes[first], ours)


def _reads(
    bars: Sequence[Mapping],
    stored: Mapping[date, Mapping],
    split: ListedSplit,
    since: date,
    session: date,
) -> dict[date, Fraction | None]:
    """Per stored session before the split, oldest first: Yahoo's close over the stored one as 1, the split's
    factor, or neither."""
    end = min(split.effective_date, session)
    return {
        b["d"]: named(float(b["close"]) / float(prior["close"]), {ONE, split.factor})
        for b in sorted(bars, key=lambda b: b["d"])
        if since <= b["d"] < end
        and b.get("close")
        and (prior := stored.get(b["d"]))
        and prior.get("close")
    }


def _moved(reads: Mapping[date, Fraction | None], factor: Fraction) -> bool:
    """Has Yahoo's history moved by ``factor``? The newest sessions may already be on one scale with it, when
    the split traded before its listed first session."""
    said = list(reads.values())
    for _ in range(SESSION_TOLERANCE):
        if said and said[-1] == ONE:
            said.pop()
    said = said[-NEIGHBORS:]
    n = said.count(factor)
    return n >= MIN_SESSIONS and n >= AGREE_SHARE * len(said)


def _by_day(
    bars: Sequence[Mapping], reads: Mapping[date, Fraction | None], split: ListedSplit
) -> set[date]:
    """The days whose bar carries the split's factor: as read, else as the bar before it."""
    out, at = set(), split.factor
    for d in sorted(b["d"] for b in bars if b["d"] < split.effective_date):
        at = reads.get(d) or at
        if at != ONE:
            out.add(d)
    return out


def _price(bars: Sequence[Mapping], answer: VendorAnswer, session: date) -> float | None:
    """Yahoo's price for the session: its close, else its last price."""
    row = next((b for b in bars if b["d"] == session), None)
    if row is not None and row.get("close"):
        return float(row["close"])
    return last_price_on(answer, session)


def _as_served(
    y: float,
    split: ListedSplit,
    reads: Mapping[date, Fraction | None],
    last: tuple[date, float] | None,
    theirs: float | None,
) -> bool:
    """Is Yahoo's price for the session, before the listed first session, right as it was served? Massive.com's
    says; without it the last stored close, for a factor a day's move cannot be taken for."""
    k = float(split.factor)
    if theirs:
        return nearest(y / theirs, (1.0, k)) == 1.0
    if last is None or not tape_can_tell(k):
        return False
    return reads.get(last[0]) == ONE or nearest(y / last[1], (1.0, k)) == 1.0


def _answer_over(answer: VendorAnswer, factor: Fraction) -> VendorAnswer:
    p = answer.last_price
    if p is None:
        return answer
    return replace(answer, last_price=replace(p, price=p.price / float(factor)))


def _unlisted(
    bars: Sequence[Mapping],
    stored: Mapping[date, Mapping],
    listed: Sequence[ListedSplit],
    in_force: Sequence[ListedSplit],
    session: date,
) -> float | None:
    """The split-sized factor Yahoo's closes stand from the stored ones before some session, when nothing listed
    explains it. Sessions traded since are on one scale and say nothing. When there are any, the whole history
    before them must share the move: a stretch inside it is Yahoo's own repair."""
    moves = [
        (b["d"], float(b["close"]) / float(prior["close"]))
        for b in sorted(bars, key=lambda b: b["d"])
        if b["d"] < session
        and b.get("close")
        and (prior := stored.get(b["d"]))
        and prior.get("close")
    ]
    # a store that took a split too early goes back as any restatement does
    back = {1 / x.factor for x in listed if x not in in_force}

    def explained(d: date, ratio: float) -> bool:
        scales = listed_scales([x for x in in_force if x.effective_date > d])
        return named(ratio, scales | back) is not None

    off = [(d, r) for d, r in moves if tape_can_tell(r) and not explained(d, r)]
    m = unlisted_move(off[-NEIGHBORS:], {ONE})
    if m is None:
        return None
    step = max(d for d, r in off if named(r, {m}) is not None)
    # an older split in force may have left another scale before it
    start = max((x.effective_date for x in in_force if x.effective_date <= step), default=date.min)
    before = [d for d, _ in moves if start <= d <= step]
    if step == moves[-1][0]:
        before = before[-NEIGHBORS:]
    n = sum(d in before for d, _ in off)
    return m if n >= AGREE_SHARE * len(before) else None


def _held(
    got: YahooSeries,
    m: float,
    session: date,
    last: tuple[date, float] | None,
    theirs: float | None,
) -> YahooSeries:
    """Yahoo's history left out. Its bar for the session stays to be weighed against Massive.com's; alone, only
    when it fits the stored history."""
    bars = [b for b in got.bars if b["d"] == session]
    y = _price(bars, got.answer, session)
    if not theirs and last and y and nearest(y / last[1], (1.0, m)) != 1.0:
        bars = []
    return replace(got, bars=bars, undone=frozenset(), note=UNLISTED, unlisted=m, traded=())
