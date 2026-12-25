"""When a protected Massive.com bar follows its company's history onto a split's scale. Pure: no I/O, no clock.

A bar lacks the listed splits in force after it, less the ones its fill row's factor carries; only
such a factor is ever applied. Evidence decides only whether the history around it is on the new
scale yet: the unprotected bars beside it, else Yahoo's own answers for the protected sessions. Bars
that lack the same splits decide together.
"""

from __future__ import annotations

import math
from bisect import bisect_left, bisect_right
from collections import Counter
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from fractions import Fraction
from itertools import combinations
from statistics import median
from typing import Any

from domain.market_time import market_tz
from domain.splits import ListedSplit
from ingest.prices.split_normalize import VENDOR_NOISE, _read

# the unprotected bars read for one protected bar, the nearest first
NEIGHBORS = 5
# the share of the readable sessions that must say the same thing
AGREE_SHARE = 0.8
# sessions needed before a level alone (no move seen), or a factor no listed split has, says anything:
# one session's two sources can sit any distance apart
MIN_SESSIONS = 3
# a shared shift this far from every listed scale is one no listed split explains: x1.05, less the rounding of
# vendor closes
UNLISTED_MIN = 1.045

ONE = Fraction(1)


@dataclass(frozen=True)
class YahooRead:
    """A priced Yahoo answer on record and the Massive.com close beside it, both on one scale."""

    close: float
    massive: float


@dataclass
class RescalePlan:
    """``factors``: the exact listed factor each protected bar is multiplied by. Counts of the rest:
    ``unlisted`` = the history moved by a factor no listed split has; ``unclear`` = the bar lacks a listed
    split and nothing settles whether its history carries it; ``revised`` = the list no longer has
    its fill factor (only a newer split still moves it)."""

    factors: dict[date, Fraction] = field(default_factory=dict)
    unlisted: int = 0
    unclear: int = 0
    revised: int = 0


def product(splits: Iterable[ListedSplit]) -> Fraction:
    return math.prod((s.factor for s in splits), start=ONE)


def _after(d: date, in_force: Sequence[ListedSplit]) -> tuple[ListedSplit, ...]:
    return tuple(s for s in in_force if s.effective_date > d)


def _subsets(splits: Sequence[ListedSplit]) -> list[tuple[ListedSplit, ...]]:
    """Every choice of up to three of ``splits``, and all of them; smallest first, oldest splits first."""
    out = [c for r in range(min(len(splits), 3) + 1) for c in combinations(splits, r)]
    return out if len(splits) <= 3 else [*out, tuple(splits)]


def lacking(
    d: date, factor: Any, in_force: Sequence[ListedSplit]
) -> tuple[ListedSplit, ...] | None:
    """The splits in force after ``d`` that a bar carrying ``factor`` lacks; ``None`` when the factor is no
    product of listed splits."""
    ahead = _after(d, in_force)
    for lacks in reversed(_subsets(ahead)):
        carried = [s for s in ahead if s not in lacks]
        if math.isclose(float(product(carried)), float(factor), rel_tol=1e-9):
            return lacks
    return None


def _day(version: Mapping) -> date:
    """The market day a version was stored on."""
    return version["recorded_at"].astimezone(market_tz()).date()


def _groups(
    protected: Mapping[date, Mapping],
    in_force: Sequence[ListedSplit],
    first_night: Collection[ListedSplit] = (),
) -> dict[tuple[tuple[ListedSplit, ...], tuple[ListedSplit, ...], bool], list[date]]:
    """The bars by (the splits after them, the ones they lack, is the factor off the list). A bar whose factor is
    off the list still lacks every split later than its own version, and any in ``first_night``."""
    out: dict[Any, list[date]] = {}
    for d in sorted(protected):
        ahead = _after(d, in_force)
        lacks = lacking(d, protected[d]["factor"], in_force)
        if revised := lacks is None:
            stored = _day(protected[d])
            lacks = tuple(s for s in ahead if s in first_night or s.effective_date > stored)
        out.setdefault((ahead, lacks, revised), []).append(d)
    return out


def neighbors(
    protected: Iterable[date], plain: Iterable[date], in_force: Sequence[ListedSplit]
) -> dict[date, tuple[date, ...]]:
    """For each protected date, the nearest of the unprotected dates ``plain`` with the same splits after
    them."""
    dates = sorted(plain)
    firsts = sorted({s.effective_date for s in in_force})
    out = {}
    for d in protected:
        seg = bisect_right(firsts, d)
        lo = bisect_left(dates, firsts[seg - 1]) if seg else 0
        hi = bisect_left(dates, firsts[seg]) if seg < len(firsts) else len(dates)
        at = bisect_left(dates, d)
        near = dates[max(lo, at - NEIGHBORS) : min(hi, at + NEIGHBORS)]
        out[d] = tuple(sorted(near, key=lambda x: (abs((x - d).days), x))[:NEIGHBORS])
    return out


def _scales(ahead: Sequence[ListedSplit]) -> list[tuple[Fraction, tuple, int]]:
    """The ratios a read can name, in ``split_normalize``'s candidate shape: the same scale, or up to three
    listed splits (or all of them) apart, either way."""
    listed = [product(c) for c in _subsets(ahead)]
    return [(k, (), 0) for k in dict.fromkeys([ONE, *listed, *(1 / k for k in listed)])]


def _named(ratio: float | None, scales: Sequence[tuple[Fraction, tuple, int]]) -> Fraction | None:
    if not ratio or ratio <= 0:
        return None
    hit = _read(ratio, scales)
    return None if hit is None else hit[0]


def _vote(reads: Sequence[Fraction | None]) -> Fraction | None:
    """What ``AGREE_SHARE`` of the readable sessions, and half of all of them, say."""
    named = Counter(r for r in reads if r is not None)
    if not named:
        return None
    top, n = named.most_common(1)[0]
    return top if n >= AGREE_SHARE * named.total() and 2 * n >= len(reads) else None


def _unlisted(ratios: Sequence[float], scales: Sequence[tuple[Fraction, tuple, int]]) -> bool:
    """Do these sessions share one shift that no listed split explains?"""
    if len(ratios) < MIN_SESSIONS:
        return False
    m = median(ratios)
    near = sum(1 for r in ratios if abs(math.log(r / m)) <= math.log(1 + VENDOR_NOISE))
    return near >= AGREE_SHARE * len(ratios) and all(
        abs(math.log(m / k)) >= math.log(UNLISTED_MIN) for k, _, _ in scales
    )


def _close(row: Mapping | None) -> float | None:
    c = None if row is None else row.get("close")
    return float(c) if c else None


def _yahoo_reads(
    days: Sequence[date],
    protected: Mapping[date, Mapping],
    served: Mapping[date, Mapping],
    first: Mapping[date, YahooRead],
    scales: Sequence[tuple[Fraction, tuple, int]],
) -> tuple[list[Fraction | None], list[float]]:
    """``(reads, levels)``: for each session Yahoo priced tonight, its scale relative to the protected bar.

    ``levels`` is tonight's answer over the bar. Two sources can sit any distance apart, so a level that
    names a split counts alone only where Yahoo moved by it since its first answer, else only among
    ``MIN_SESSIONS`` or more."""
    priced = [
        (d, y, p) for d in days if (y := _close(served.get(d))) and (p := _close(protected[d]))
    ]
    reads: list[Fraction | None] = []
    for d, y, p in priced:
        level, was = _named(y / p, scales), first.get(d)
        move = _named((y / was.close) / (p / was.massive), scales) if was else None
        if level in (None, ONE):
            reads.append(level or move)
        elif move in (None, ONE):
            reads.append(level if len(priced) >= MIN_SESSIONS else None)
        else:
            reads.append(level if move == level else None)
    return reads, [y / p for _, y, p in priced]


def _moves(
    d: date,
    protected: Mapping[date, Mapping],
    lacks: Sequence[ListedSplit],
    near: Iterable[date],
    versions: Mapping[date, Sequence[Mapping]],
    after: Mapping[date, Mapping],
    scales: Sequence[tuple[Fraction, tuple, int]],
) -> list[float]:
    """How far each unprotected bar beside ``d`` has moved since ``d``'s bar was stored. One that has not, or
    was stored later, is read from its last version before the first split ``d`` lacks (it may have been
    re-based before ``d`` was filled); with none it says nothing."""
    stamp: datetime = protected[d]["recorded_at"]
    first = min((s.effective_date for s in lacks), default=date.max)
    out = []
    for x in near:
        held, now = versions.get(x) or (), _close(after.get(x))
        if not now:
            continue  # quiet: no close to compare
        since = _close(next((v for v in reversed(held) if v["recorded_at"] <= stamp), None))
        if since and (not lacks or _named(now / since, scales) != ONE):
            out.append(now / since)
        elif traded := _close(next((v for v in reversed(held) if _day(v) < first), None)):
            out.append(now / traded)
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
    first: Mapping[date, YahooRead],
) -> RescalePlan:
    """The factor each protected bar takes tonight. ``protected``: bar, ``recorded_at`` and fill ``factor``.
    ``first_night``: the splits applied to the whole stored history tonight. ``near`` (``neighbors``), with
    their stored ``versions`` oldest first. ``after``: the newest bar per date once tonight's writes land.
    ``served``: Yahoo's bars tonight; ``first``: its first priced answers."""
    out = RescalePlan()
    for (ahead, lacks, revised), days in _groups(protected, in_force, first_night).items():
        if revised:
            out.revised += len(days)
            if not lacks:
                continue  # quiet: counted just above
        if (k := product(s for s in lacks if s in first_night)) != ONE:
            out.factors.update(dict.fromkeys(days, k))
            continue  # quiet: the first night moves the whole history, these bars with it
        targets = {product(c) for c in _subsets(lacks)} - {ONE}
        scales = _scales(ahead)
        moves = [
            m
            for d in days
            for m in _moves(d, protected, lacks, near.get(d, ()), versions, after, scales)
        ]
        named = [_named(m, scales) for m in moves]
        beside = _vote(named)
        reads, levels = _yahoo_reads(days, protected, served, first, scales)
        yahoo = _vote(reads)
        # a neighbor that has not moved outweighs Yahoo: a bar moved alone would be a step of its own
        k = yahoo if beside is None and ONE not in named else beside
        if k in targets:
            out.factors.update(dict.fromkeys(days, k))
        elif revised:
            continue  # quiet: counted as revised above
        elif _unlisted(moves, scales) or _unlisted(levels, scales):
            out.unlisted += len(days)
        elif targets and (k != ONE or yahoo in targets):
            out.unclear += len(days)
    return out


def answer_scales(
    protected: Mapping[date, Mapping],
    in_force: Sequence[ListedSplit],
    *,
    after: Mapping[date, Mapping],
    served: Mapping[date, Mapping],
    first: Mapping[date, YahooRead],
) -> dict[date, Fraction | None]:
    """The scale Yahoo answered on tonight, relative to each protected bar as it now stands (``None`` = not
    settled): what puts the bar's close on Yahoo's scale, so the two can be kept side by side."""
    out: dict[date, Fraction | None] = {}
    near = neighbors(protected, (d for d in after if d not in protected and d in served), in_force)
    for (ahead, _, _), days in _groups(protected, in_force).items():
        if not ahead:
            out.update(dict.fromkeys(days, ONE))
            continue  # quiet: no split after these bars, so there is only one scale
        scales = _scales(ahead)
        beside = [
            _named(y / c, scales)
            for x in sorted({x for d in days for x in near[d]})
            if (y := _close(served.get(x))) and (c := _close(after.get(x)))
        ]
        k = _vote(beside) if beside else None
        if k is None:
            k = _vote(_yahoo_reads(days, protected, served, first, scales)[0])
        out.update(dict.fromkeys(days, k))
    return out
