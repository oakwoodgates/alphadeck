"""When a protected Massive.com bar follows its company's history onto a split's scale. Pure: no I/O, no clock.

A bar lacks the listed splits in force after it, less those its fill row's factor carries. Only such
a factor is applied, and only on a move seen in one series over time: an unprotected bar beside it,
else Yahoo's own answers. Two series a split apart move nothing. Bars that lack the same splits
decide together.
"""

from __future__ import annotations

import math
from bisect import bisect_left, bisect_right
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from fractions import Fraction
from itertools import combinations
from statistics import median
from typing import Any

from domain.splits import ListedSplit
from ingest.prices.split_normalize import VENDOR_NOISE

# the unprotected bars read for one protected bar, the nearest first
NEIGHBORS = 5
# the share of the readable sessions that must say the same thing
AGREE_SHARE = 0.8
# different sessions that must share a move before it rescales a bar, or is called one no listed split explains
MIN_SESSIONS = 3
# a shared shift this far from every listed scale is one no listed split explains: x1.05, less the rounding of
# vendor closes
UNLISTED_MIN = 1.045

ONE = Fraction(1)

# a session, and how far one series has moved there
Move = tuple[date, float]


@dataclass(frozen=True)
class YahooRead:
    """A priced Yahoo answer on record and the Massive.com close beside it, both on one scale."""

    close: float
    massive: float


@dataclass
class RescalePlan:
    """``factors``: the exact listed factor each protected bar is multiplied by. Counts of the rest:
    ``unlisted`` = the history moved by a factor no listed split has; ``unclear`` = the bar lacks a listed
    split and no observed move says to follow it; ``revised`` = the list no longer has its fill
    factor (only a first night still moves it)."""

    factors: dict[date, Fraction] = field(default_factory=dict)
    unlisted: int = 0
    unclear: int = 0
    revised: int = 0


def product(splits: Iterable[ListedSplit]) -> Fraction:
    return math.prod((s.factor for s in splits), start=ONE)


def _after(d: date, in_force: Sequence[ListedSplit]) -> tuple[ListedSplit, ...]:
    return tuple(s for s in in_force if s.effective_date > d)


def subsets(splits: Sequence[ListedSplit]) -> list[tuple[ListedSplit, ...]]:
    """Every choice of up to three of ``splits``, and all of them; smallest first, oldest splits first."""
    out = [c for r in range(min(len(splits), 3) + 1) for c in combinations(splits, r)]
    return out if len(splits) <= 3 else [*out, tuple(splits)]


def lacking(
    d: date, factor: Any, in_force: Sequence[ListedSplit]
) -> tuple[ListedSplit, ...] | None:
    """The splits in force after ``d`` that a bar carrying ``factor`` lacks; ``None`` when the factor is no
    product of listed splits."""
    ahead = _after(d, in_force)
    for lacks in reversed(subsets(ahead)):
        carried = [s for s in ahead if s not in lacks]
        if math.isclose(float(product(carried)), float(factor), rel_tol=1e-9):
            return lacks
    return None


def _groups(
    protected: Mapping[date, Mapping], in_force: Sequence[ListedSplit]
) -> dict[tuple[tuple[ListedSplit, ...], tuple[ListedSplit, ...] | None], list[date]]:
    """The bars by (the splits after them, ``lacking``)."""
    out: dict[Any, list[date]] = {}
    for d in sorted(protected):
        key = (_after(d, in_force), lacking(d, protected[d]["factor"], in_force))
        out.setdefault(key, []).append(d)
    return out


def _beside(
    d: date, dates: Sequence[date], firsts: Sequence[date], n: int
) -> tuple[Sequence[date], Sequence[date]]:
    """The ``n`` of ``dates`` (ascending) nearest ``d`` on each side of it, no split's first session (``firsts``)
    between."""
    seg = bisect_right(firsts, d)
    lo = bisect_left(dates, firsts[seg - 1]) if seg else 0
    hi = bisect_left(dates, firsts[seg]) if seg < len(firsts) else len(dates)
    at = bisect_left(dates, d)
    return dates[max(lo, at - n) : at], dates[at : min(hi, at + n)]


def neighbors(
    protected: Mapping[date, Mapping],
    plain: Iterable[date],
    in_force: Sequence[ListedSplit],
    versions_of: Callable[[Collection[date]], Mapping[date, Sequence[Mapping]]] | None = None,
) -> dict[date, tuple[date, ...]]:
    """For each protected date, the nearest of the unprotected dates ``plain`` with the same splits after
    them. With ``versions_of`` (every stored version of the dates asked, oldest first), only dates stored by
    the time the protected bar was; it is asked for the nearest dates first, and for more only while a side is
    short of them."""
    every = sorted(plain)
    firsts = sorted({s.effective_date for s in in_force})
    out: dict[date, tuple[date, ...]] = {}
    waiting, n = list(protected), NEIGHBORS
    while waiting:
        sides = {d: _beside(d, every, firsts, n) for d in waiting}
        held = None
        if versions_of is not None:
            held = versions_of({x for pair in sides.values() for side in pair for x in side})
        for d, pair in sides.items():
            by = protected[d].get("recorded_at")
            left, right = (
                [
                    x
                    for x in side
                    if held is None or ((v := held.get(x)) and v[0]["recorded_at"] <= by)
                ]
                for side in pair
            )
            if any(
                len(kept) < NEIGHBORS and len(side) == n
                for kept, side in zip((left, right), pair, strict=True)
                if held is not None
            ):
                continue  # quiet: asked again below, over more dates
            near = [*left[-NEIGHBORS:], *right[:NEIGHBORS]]
            out[d] = tuple(sorted(near, key=lambda x: (abs((x - d).days), x))[:NEIGHBORS])
        waiting = [d for d in waiting if d not in out]
        n *= 2
    return out


def listed_scales(ahead: Sequence[ListedSplit]) -> set[Fraction]:
    """The same scale, or up to three listed splits (or all of them) apart, either way."""
    listed = {product(c) for c in subsets(ahead)}
    return {ONE, *listed, *(1 / k for k in listed)}


def named(ratio: float, scales: Collection[Fraction | float]) -> Fraction | float | None:
    """The scale ``ratio`` is, within the vendor's noise."""
    k = min(sorted(scales), key=lambda k: abs(math.log(ratio / k)))
    return k if abs(math.log(ratio / k)) <= math.log(1 + VENDOR_NOISE) else None


def _vote(reads: Sequence[Fraction | None]) -> Fraction | None:
    """What ``AGREE_SHARE`` of the readable sessions, and half of all of them, say."""
    said = Counter(r for r in reads if r is not None)
    if not said:
        return None
    top, n = said.most_common(1)[0]
    return top if n >= AGREE_SHARE * said.total() and 2 * n >= len(reads) else None


def unlisted_move(moves: Sequence[Move], scales: Collection[Fraction]) -> float | None:
    """The one move ``MIN_SESSIONS`` or more different sessions share, when no listed split explains it."""
    if not moves:
        return None
    m = median(r for _, r in moves)
    near = [d for d, r in moves if abs(math.log(r / m)) <= math.log(1 + VENDOR_NOISE)]
    shared = (
        len(set(near)) >= MIN_SESSIONS
        and len(near) >= AGREE_SHARE * len(moves)
        and all(abs(math.log(m / k)) >= math.log(UNLISTED_MIN) for k in scales)
    )
    return m if shared else None


def _close(row: Mapping | None) -> float | None:
    c = None if row is None else row.get("close")
    return float(c) if c else None


def _yahoo_moves(
    days: Iterable[date],
    protected: Mapping[date, Mapping],
    served: Mapping[date, Mapping],
    last: Mapping[date, YahooRead],
) -> list[Move]:
    """How far Yahoo's answer for each protected session has moved since its last one on record, each read
    against the protected bar on its own scale."""
    return [
        (d, (y / was.close) / (p / was.massive))
        for d in days
        if (y := _close(served.get(d))) and (p := _close(protected[d])) and (was := last.get(d))
    ]


def _moves(
    d: date,
    protected: Mapping[date, Mapping],
    near: Iterable[date],
    versions: Mapping[date, Sequence[Mapping]],
    after: Mapping[date, Mapping],
) -> list[Move]:
    """How far each unprotected bar beside ``d`` has moved since ``d``'s current version was stored. A
    rescale stores a new version, so no move is read twice."""
    stamp = protected[d]["recorded_at"]
    out = []
    for x in near:
        held = versions.get(x) or ()
        was = _close(next((v for v in reversed(held) if v["recorded_at"] <= stamp), None))
        if was and (now := _close(after.get(x))):
            out.append((x, now / was))
    return out


def plan_rescale(
    protected: Mapping[date, Mapping],
    in_force: Sequence[ListedSplit],
    *,
    first_night: Collection[ListedSplit] = (),
    near: Mapping[date, Sequence[date]],
    versions: Mapping[date, Sequence[Mapping]],
    after: Mapping[date, Mapping],
    served: Mapping[date, Mapping],
    last: Mapping[date, YahooRead],
) -> RescalePlan:
    """The factor each protected bar takes tonight. ``protected``: bar, ``recorded_at`` and fill ``factor``.
    ``first_night``: the splits applied to the whole stored history tonight. ``near`` (``neighbors``), with
    their stored ``versions`` oldest first. ``after``: the newest bar per date once tonight's writes land.
    ``served``: Yahoo's bars tonight; ``last``: its newest priced answers on record."""
    out = RescalePlan()
    for (ahead, lacks), days in _groups(protected, in_force).items():
        if lacks is None:
            out.revised += len(days)
        if (
            k := product(s for s in (ahead if lacks is None else lacks) if s in first_night)
        ) != ONE:
            out.factors.update(dict.fromkeys(days, k))
            continue  # quiet: the first night moves the whole history, these bars with it
        if lacks is None:
            continue  # quiet: counted as revised above
        targets = {product(c) for c in subsets(lacks)} - {ONE}
        beside = [m for d in days for m in _moves(d, protected, near.get(d, ()), versions, after)]
        yahoo = _yahoo_moves(days, protected, served, last)
        by, said = beside, [named(r, {ONE, *targets}) for _, r in beside]
        k = _vote(said)
        # a neighbor that has not moved outweighs Yahoo: a bar moved alone would be a step of its own
        if k is None and ONE not in said:
            by, said = yahoo, [named(r, {ONE, *targets}) for _, r in yahoo]
            k = _vote(said)
        agree = {d for (d, _), n in zip(by, said, strict=True) if n == k}
        scales = listed_scales(ahead)
        if k in targets and len(agree) >= MIN_SESSIONS:
            out.factors.update(dict.fromkeys(days, k))
        elif (unlisted_move(beside, scales) or unlisted_move(yahoo, scales)) is not None:
            out.unlisted += len(days)
        elif targets:
            out.unclear += len(days)
    return out


def answer_scales(
    protected: Mapping[date, Mapping],
    in_force: Sequence[ListedSplit],
    *,
    after: Mapping[date, Mapping],
    served: Mapping[date, Mapping],
    last: Mapping[date, YahooRead],
) -> dict[date, Fraction | None]:
    """The scale Yahoo answered on tonight, relative to each protected bar as it now stands (``None`` = not
    settled): what puts the bar's close on Yahoo's scale, so the two can be kept side by side."""
    out: dict[date, Fraction | None] = {}
    near = neighbors(protected, (d for d in after if d not in protected and d in served), in_force)
    for (ahead, _), days in _groups(protected, in_force).items():
        scales = listed_scales(ahead)
        beside = [
            named(y / c, scales)
            for x in sorted({x for d in days for x in near[d]})
            if (y := _close(served.get(x))) and (c := _close(after.get(x)))
        ]
        moves = _yahoo_moves(days, protected, served, last)
        if unlisted_move(moves, scales) is not None:
            k = None  # left off the record: the move stays readable once its split is listed
        elif not ahead:
            k = ONE  # no split after these bars, so there is only one scale
        elif (k := _vote(beside)) is None:
            k = _vote([named(r, scales) for _, r in moves])
        out.update(dict.fromkeys(days, k))
    return out
