"""The figures a story prints as pills, read from what the record keeps on a trigger (``TriggerRef.sources[].detail``,
the detector's own computation inputs). A kind whose figures are only in its sentence has none here and the page
prints the sentence. The one exception is an insider buy, whose dollars and head count the detector writes nowhere
else: ``insider_buy`` reads them with one pattern that must match the whole sentence. Pure.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any, Literal

from domain.call import TriggerRef
from domain.enums import Kind
from domain.signal import Provenance
from signals.corporate_events import ITEM_LABELS

LevelKind = Literal["recent_high", "high_52w", "average"]


@dataclass(frozen=True)
class Figures:
    """What one trigger's record states, each ``None`` when it does not. Shares of one (``ret``, ``median``,
    ``growth``, ``prior_growth``) are fractions; ``pct_of_class`` and ``share_growth_pct`` are percents, as the
    detectors keep them. ``level`` = the price the signal measures against; ``average_days`` = the length of an
    ``average`` level. ``volume`` = a multiple of the usual volume, ``volume_backed`` = whether the detector counted
    it as strong.
    """

    close: float | None = None
    level: float | None = None
    level_kind: LevelKind | None = None
    average_days: int | None = None
    volume: float | None = None
    volume_backed: bool | None = None
    ret: float | None = None
    median: float | None = None
    usd: float | None = None
    people: int | None = None
    senior: bool | None = None
    filer: str | None = None
    pct_of_class: float | None = None
    form: str | None = None
    item: str | None = None
    item_words: str | None = None
    growth: float | None = None
    prior_growth: float | None = None
    share_growth_pct: float | None = None
    quarters: int | None = None
    principal_usd: float | None = None


Detail = Mapping[str, Any]


def _num(d: Detail, key: str) -> float | None:
    v = d.get(key)
    if isinstance(v, bool) or not isinstance(v, int | float) or not math.isfinite(v):
        return None
    return float(v)


def _int(d: Detail, key: str) -> int | None:
    v = _num(d, key)
    return None if v is None else int(v)


def _text(d: Detail, key: str) -> str | None:
    v = d.get(key)
    return v if isinstance(v, str) and v else None


def _first_with(sources: Sequence[Provenance], key: str) -> Detail:
    return next((p.detail for p in sources if p.detail.get(key) is not None), {})


# the insider detector's own sentence, whole: head count, the senior words, the dollars, the trades and their span,
# then any clauses it appends after a semicolon
_INSIDER_BUY = re.compile(
    r"(?P<people>\d+) insider(?P<many>s?)(?P<senior> incl\. senior officer)? bought "
    r"\$(?P<usd>\d{1,3}(?:,\d{3})*) open-market \(code P\) across \d+ txns "
    r"\(traded \d{4}-\d{2}-\d{2}(?: to \d{4}-\d{2}-\d{2})?\)(?:; .+)?"
)


def insider_buy(label: str) -> Figures:
    """The dollars and head count of an insider buy, from the detector's sentence; no figure when any part of the
    sentence reads otherwise."""
    m = _INSIDER_BUY.fullmatch(label)
    if m is None or (int(m["people"]) == 1) != (m["many"] == ""):
        return Figures()
    return Figures(
        usd=float(m["usd"].replace(",", "")),
        people=int(m["people"]) or None,
        senior=m["senior"] is not None,
    )


def _price(d: Detail) -> Figures:
    """A breakout or a breakdown: the recorded close, and the level it cleared or lost."""
    level, kind = None, None
    for key, name in (("high_52w", "high_52w"), ("sma", "average"), ("base_high", "recent_high")):
        if (v := _num(d, key)) is not None:
            level, kind = v, name
            break
    volume = _num(d, "vol_ratio")
    backed = d.get("volume_backed")
    return Figures(
        close=_num(d, "close"),
        level=level,
        level_kind=kind,  # type: ignore[arg-type]
        average_days=_int(d, "sma_window") if kind == "average" else None,
        volume=_num(d, "rvol") if volume is None else volume,
        volume_backed=backed if isinstance(backed, bool) else None,
        ret=_num(d, "ret"),
    )


def _stake(sources: Sequence[Provenance]) -> Figures:
    """The 13D the signal fired on: the first original on the trigger that the holder screen did not set aside."""
    for p in sources:
        form = _text(p.detail, "form") or ""
        if "13D" in form and not form.endswith("/A") and "holder" not in p.detail:
            return Figures(
                filer=_text(p.detail, "filer_name"),
                pct_of_class=_num(p.detail, "pct_owned"),
                form=form,
            )
    return Figures()


def _item(d: Detail) -> Figures:
    item = _text(d, "item")
    return Figures(form=_text(d, "form"), item=item, item_words=ITEM_LABELS.get(item or ""))


def _catalyst(sources: Sequence[Provenance]) -> Figures:
    growth = _first_with(sources, "yoy_growth")
    if growth:
        return Figures(
            growth=_num(growth, "yoy_growth"), prior_growth=_num(growth, "prior_yoy_growth")
        )
    # an 8-K catalyst lists every live item, oldest first, and does not say which one fired
    items = {p.detail.get("item") for p in sources}
    return _item(sources[0].detail) if len(items) == 1 and None not in items else Figures()


def _dilution(sources: Sequence[Provenance]) -> Figures:
    creep = _first_with(sources, "cum_pct")
    if creep:
        return Figures(
            share_growth_pct=_num(creep, "cum_pct"), quarters=_int(creep, "window_quarters")
        )
    notes = [_num(p.detail, "principal_usd") for p in sources]
    known = [v for v in notes if v is not None]
    return Figures(principal_usd=sum(known) if known and len(known) == len(notes) else None)


def figures_of(t: TriggerRef) -> Figures:
    """One recorded trigger's figures; every field ``None`` for a kind that keeps none."""
    if t.kind == Kind.INSIDER:
        return insider_buy(t.label)
    if not t.sources:
        return Figures()
    first = t.sources[0].detail
    if t.kind in (Kind.TECHNICAL_BREAKOUT, Kind.BREAKDOWN):
        return _price(first)
    if t.kind == Kind.LAGGARD:
        return Figures(
            ret=_num(first, "ret"), median=_num(first, "median"), close=_num(first, "close")
        )
    if t.kind == Kind.INSIDER_SELL:
        senior = first.get("senior_in_cluster")
        return Figures(
            usd=_num(first, "total_usd"),
            people=_int(first, "distinct_sellers"),
            senior=senior if isinstance(senior, bool) else None,
        )
    if t.kind == Kind.ACTIVIST_STAKE:
        return _stake(t.sources)
    if t.kind == Kind.CORPORATE_RISK:
        return _item(first)  # the most severe live item leads the list
    if t.kind == Kind.CATALYST:
        return _catalyst(t.sources)
    if t.kind == Kind.DILUTION_RISK:
        return _dilution(t.sources)
    return Figures()


def close_bar(t: TriggerRef, recorded_on: date) -> date | None:
    """The day of the bar a recorded ``close`` is: the event's own, except a fall below an average, which is dated
    at the cross and keeps the newest close of the night it was recorded."""
    if t.sources and _num(t.sources[0].detail, "sma") is not None and t.kind == Kind.BREAKDOWN:
        return recorded_on
    return t.event_date


def same_level(a: TriggerRef, b: TriggerRef) -> bool:
    """Do two falls on one company lose the same level? A breakout's base is told by the day of that breakout, an
    average by the day it was crossed, since both keep their kind when the level itself is a new one.
    """
    kinds = {figures_of(t).level_kind for t in (a, b)}
    if len(kinds) != 1 or None in kinds:
        return False
    if kinds == {"average"}:
        return a.event_date == b.event_date
    bases = [_text(t.sources[0].detail, "breakout_date") for t in (a, b)]
    return None not in bases and bases[0] == bases[1]
