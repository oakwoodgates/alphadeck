"""Which source's bar is stored for tonight's session. Pure: no I/O, no clock.

1. Each source answers with a bar, a price alone, or nothing (``Answer``).
2. A listed split's factor puts the prices on one scale (``on_one_scale``).
3. The first source in the order with a usable bar is stored, whole and as served.
4. The other prices are the check: agreed, disagreed, or one source.
5. Prices on no one scale are held.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from fractions import Fraction
from typing import Any

from domain.splits import ListedSplit, tape_can_tell
from ingest.prices.gap_fill import SOURCE_MASSIVE
from ingest.prices.protected_scale import ONE, listed_scales, named, product, subsets

SOURCE_YAHOO = "yahoo"
# the two orders of ``Settings.price_session_source``, by its value
ORDERS = {
    SOURCE_YAHOO: (SOURCE_YAHOO, SOURCE_MASSIVE),
    SOURCE_MASSIVE: (SOURCE_MASSIVE, SOURCE_YAHOO),
}

AGREED = "agreed"
DISAGREED = "disagreed"
ONE_SOURCE = "one_source"
HELD = "held"
LABELS = (AGREED, DISAGREED, ONE_SOURCE, HELD)

# why a night was held
HELD_SPLIT_SIZED = "split_sized"  # a gap the size of a split that no split in force explains
HELD_OTHER_SCALE = "other_scale"  # the only bar lacks a listed split

# A disagreement must also be worth a cent: two sub-penny OTC prints never disagree.
PRICE_FLOOR = 0.01


@dataclass(frozen=True)
class Answer:
    """One source's answer. ``price`` = its bar's close, or a price without a bar, which checks and is never
    stored. ``resends`` = it sends its whole history again every night. ``scale`` = the listed factor it is
    known to lack beforehand. ``doubt`` = why its bar may not stand alone (``alone``)."""

    source: str
    bar: Any = None
    price: float | None = None
    resends: bool = False
    scale: Fraction = ONE
    doubt: str | None = None

    @property
    def at(self) -> float:
        """The price on the session's scale, as far as is known before comparing."""
        return (self.price or 0.0) * float(self.scale)


@dataclass(frozen=True)
class Pick:
    """``source`` / ``bar`` = what is stored (``None`` = nothing); ``label`` = ``None`` when no source priced the
    session or its lone bar was refused (``why``). ``factors`` = the listed factor each source's price was found
    to lack beside the others'."""

    source: str | None = None
    bar: Any = None
    label: str | None = None
    why: str | None = None
    factors: Mapping[str, Fraction] = field(default_factory=dict)


@dataclass(frozen=True)
class Scales:
    """What may explain a gap between two prices of one session: ``in_force`` = the recent splits in force, the
    only ones whose factor is applied; ``waiting`` = the ones listed but not in force; ``moved`` = the factor
    Yahoo's own history moved by tonight, asked for only when nothing listed explains the gap."""

    in_force: Sequence[ListedSplit] = ()
    waiting: Sequence[ListedSplit] = ()
    moved: Callable[[], float | None] = lambda: None


@dataclass(frozen=True)
class OneScale:
    """``on_one_scale``'s answer. ``factors`` = the listed factor each source's price lacks (1 = none);
    ``held`` = no factor puts them on one scale, and ``keep`` is then the answer whose bar is stored.
    """

    factors: Mapping[str, Fraction]
    held: bool = False
    keep: Answer | None = None


def on_one_scale(priced: Sequence[Answer], scales: Scales, tolerance: float) -> OneScale:
    """Which answers are on the session's own scale, and what a gap the size of a split means. The one place
    that decides it.

    OPEN CHOICE, the operator's: the evening before a listed split's first session Yahoo may already serve its
    close and history on the new scale, beside an as-traded price on the old. Held here: Yahoo's bar stays.
    """
    lead = priced[0]
    to_lead = {a.source: ONE for a in priced}  # what puts each price on the first one's scale
    to_new = {product(c) for c in subsets(scales.in_force)}  # a listed factor turns old into new
    keep = next((a for a in priced if a.bar is not None and a.resends), None)
    held = OneScale(to_lead, True, keep)
    for other in priced[1:]:
        ratio = lead.at / other.at
        if abs(math.log(ratio)) <= tolerance:
            continue  # quiet: the same scale
        k = named(ratio, listed_scales(scales.in_force))
        if k is not None:
            if k != ONE and k in to_new and 1 / k in to_new:
                return (
                    held  # two listed splits undo each other: which price lacks one cannot be told
                )
            to_lead[other.source] = k
            continue  # quiet: a listed split explains the gap
        if tape_can_tell(ratio) or named(ratio, listed_scales(scales.waiting)) not in (None, ONE):
            return held
        moved = scales.moved()
        if moved is not None and _nearest(ratio, (1.0, moved, 1 / moved)) != 1.0:
            return held
    lacks = next((1 / k for k in to_lead.values() if k not in to_new), ONE)
    return OneScale({s: k * lacks for s, k in to_lead.items()})


def _nearest(ratio: float, scales: Collection[float]) -> float:
    return min(scales, key=lambda k: abs(math.log(ratio / k)))


def disagrees(ours: float, theirs: float, tolerance: float) -> tuple[bool, float | None]:
    """``(disagree, ours / theirs)``: past the log tolerance and by more than ``PRICE_FLOOR``."""
    ratio = ours / theirs if ours > 0 else None
    off = ratio is None or abs(math.log(ratio)) > tolerance
    return off and abs(ours - theirs) > PRICE_FLOOR, ratio


def pick(answers: Sequence[Answer], scales: Scales, *, tolerance: float) -> Pick:
    """The rule in the module docstring. ``answers``: in the order asked."""
    priced = [a for a in answers if a.price is not None and a.price > 0]
    if not priced:
        return Pick()
    one = on_one_scale(priced, scales, tolerance)
    if one.held:
        kept = one.keep or Answer("")
        return Pick(kept.source or None, kept.bar, HELD, HELD_SPLIT_SIZED)
    at = [a.at * float(one.factors[a.source]) for a in priced]
    off = any(disagrees(at[0], x, tolerance)[0] for x in at[1:])
    label = ONE_SOURCE if len(priced) == 1 else DISAGREED if off else AGREED
    bars = [a for a in priced if a.bar is not None]
    why = None
    for a in bars:
        why = _unusable(a, one.factors[a.source], lone=len(bars) == 1)
        if why is None:
            return Pick(a.source, a.bar, label, None, one.factors)
    return Pick(None, None, HELD if why == HELD_OTHER_SCALE else None, why, one.factors)


def _unusable(a: Answer, factor: Fraction, *, lone: bool) -> str | None:
    """Why ``a``'s bar may not be stored. A source that sends its history again corrects itself; another's bar
    stays, so with no bar beside it nothing about it may be in doubt, and it must be on the session's own scale:
    no bar is ever rescaled to be stored."""
    if a.resends:
        return None
    if lone and a.doubt is not None:
        return a.doubt
    return HELD_OTHER_SCALE if a.scale * factor != ONE else None


def alone(*tests: str | None) -> str | None:
    """``Answer.doubt`` from the tests a lone bar must pass, each ``None`` when it does: that its scale is the
    store's, and that the tape is live, so the bar hides no hole before it."""
    return next((why for why in tests if why is not None), None)
