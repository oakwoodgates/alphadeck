"""Tonight's bar for one tape: gathers the sources' answers, asks ``session_pick``, and hands the writer what to
store. Shared by the company price leg and the benchmark leg. With Yahoo asked first nothing about what is
stored changes; the answers are only labeled for the run record.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from fractions import Fraction
from typing import Any
from uuid import UUID

import psycopg

from domain.market_time import market_tz
from domain.security import Security
from domain.settings import get_settings
from domain.splits import (
    REBASE_CALLED_OFF,
    REBASE_NO_PRICE,
    REBASE_NO_STEP,
    REBASE_NOT_MOVED,
    REBASE_SEC_DIFFERS,
    REBASE_TOO_SMALL,
    REBASE_UNREAD,
    ListedSplit,
    RebaseEvidence,
    applicable,
    session_distance,
)
from ingest import CacheMiss
from ingest.massive_bars import massive_symbol
from ingest.prices import vendor_read as vr
from ingest.prices.gap_fill import (
    REASON_SESSION,
    REASON_TONIGHT,
    SOURCE_MASSIVE,
    WHY_NO_FILE,
    WHY_NO_TAPE,
    WHY_NO_TRADE,
    WHY_NOT_READ,
    WHY_PENDING_SPLIT,
    WHY_STOPPED_TAPE,
    WHY_UNREADABLE,
    FillBar,
    FillPlan,
    GapSource,
    Refused,
    settled_session,
    tape_stopped,
)
from ingest.prices.protected_scale import ONE, listed_scales, named
from ingest.prices.session_pick import (
    HELD,
    HELD_SPLIT_SIZED,
    ONE_SOURCE,
    ORDERS,
    SOURCE_YAHOO,
    Answer,
    alone,
    on_one_scale,
    pick,
)
from ingest.prices.source import PriceSource, VendorAnswer, last_price_on
from ingest.prices.split_undo import (
    STEP_LEFT,
    TRADED_EARLY,
    UNLISTED,
    YahooSeries,
    last_close,
    nearest,
    not_in_force,
    on_store_scale,
)
from skips.kinds import PRICE_SESSION_HELD
from skips.tally import SkipReporter

# the split list's one automatic confirm from prices (``pipeline.detect_splits.SplitDetector.settle``)
Settle = Callable[[psycopg.Connection, Security, UUID, RebaseEvidence], tuple[bool, str | None]]

# what a held row says, by whose bar the session now has
_HELD_WORDS = {
    SOURCE_YAHOO: "Yahoo's price was kept",
    SOURCE_MASSIVE: "Massive.com's price was kept",
    None: "no price was stored",
}
_IN_REVIEW = "a listed split has traded and still needs review, so its price step stays in the stored history"
_NOTE_WORDS = {
    STEP_LEFT: _IN_REVIEW,
    REBASE_NOT_MOVED: f"{_IN_REVIEW}: Yahoo's history has not been seen to move by its ratio",
    REBASE_NO_PRICE: f"{_IN_REVIEW}: Massive.com has no price for its listed first session",
    REBASE_NO_STEP: f"{_IN_REVIEW}: Massive.com's price did not step by its ratio",
    REBASE_TOO_SMALL: f"{_IN_REVIEW}: its ratio is too small to tell from a day's move",
    REBASE_SEC_DIFFERS: f"{_IN_REVIEW}: an SEC filing states another ratio",
    REBASE_CALLED_OFF: f"{_IN_REVIEW}: an SEC filing calls a split off",
    REBASE_UNREAD: f"{_IN_REVIEW}: an SEC filing that could settle it was not read",
    TRADED_EARLY: "both sources show a listed split trading before its listed first session: check its date",
    UNLISTED: "Yahoo moved its history by the size of a split that is not listed: the stored history was kept",
}


@dataclass(frozen=True)
class SessionOutcome:
    """One tape's ``session``. ``first`` = the source asked first; ``label``: ``session_pick.LABELS``, ``None`` =
    no price, or a lone bar refused; ``source`` = whose bar it has; ``why`` = the code for no Massive.com bar;
    ``fault`` = a failed Yahoo pull's class name; ``factor`` puts Yahoo's price on Massive.com's scale;
    ``note``: ``split_undo``'s word on the company, or the condition a split in review fails.
    """

    session: date
    first: str
    label: str | None = None
    source: str | None = None
    why: str | None = None
    fault: str | None = None
    factor: Fraction = ONE
    note: str | None = None


@dataclass
class TonightPlan:
    """What the pass writes from. ``fresh`` / ``stored``: Yahoo's bars and the store's, less the one a
    Massive.com bar takes the place of. ``answer_scale``: the scale of Yahoo's answer over the stored
    Massive.com bar's, when a listed split says they differ."""

    fresh: list[dict]
    stored: Mapping[date, dict]
    outcome: SessionOutcome | None = None
    answer_scale: dict[date, Fraction] = field(default_factory=dict)


def _is_not_found(e: Exception) -> bool:
    return getattr(getattr(e, "response", None), "status_code", None) == 404


def pull_bars(
    src: PriceSource,
    symbol: str,
    gap_source: GapSource | None,
    *,
    clock: Callable[[], datetime],
    allow_live: bool,
    force_refresh: bool,
) -> tuple[list[dict], Exception | None]:
    """Yahoo's bars; or none and the fault, when Massive.com is asked first and its file is in hand
    (``plan_tonight`` raises the fault unless a Massive.com bar stands in). A symbol Yahoo does not list and an
    uncached one always raise."""
    try:
        return src.get_bars(symbol, allow_live=allow_live, force_refresh=force_refresh), None
    except Exception as e:  # noqa: BLE001
        first = gap_source is not None and gap_source.session_first
        if not first or isinstance(e, CacheMiss) or _is_not_found(e):
            raise
        if gap_source.file_for(settled_session(clock())) is None:
            raise
        return [], e  # quiet: raised again, or counted by its class on the session's outcome


def read_yahoo(
    gap_source: GapSource | None,
    bars: list[dict],
    answer: VendorAnswer,
    stored: Mapping[date, dict],
    listed: Sequence[ListedSplit],
    *,
    symbol: str,
    now: datetime,
) -> tuple[YahooSeries, date]:
    """Yahoo's settled bars as the pass may use them, and the day its splits are in force on. While Massive.com is
    asked first that day is the session's, not the clock's: a run after midnight is still the night before.
    """
    day = now.astimezone(market_tz()).date()
    s = settled_session(now)
    if gap_source is None or not gap_source.session_first or s is None:
        in_force = applicable(listed, on=day)
        return YahooSeries(bars, answer, in_force, tuple(not_in_force(listed, in_force))), day
    theirs, _ = _massive(gap_source, s, symbol)
    close = theirs.price if theirs is not None else None
    return on_store_scale(bars, answer, stored, listed, s, theirs=close), s


def settle_traded(
    conn: psycopg.Connection, sec: Security, yahoo: YahooSeries, settle: Settle
) -> tuple[bool, YahooSeries]:
    """Puts each split of ``yahoo.traded`` to the split list (``SplitDetector.settle``). ``True``: one was
    confirmed, so the list is to be read again. Else ``yahoo``, its note the condition that failed.
    """
    confirmed, note = False, yahoo.note
    for t in yahoo.traded:
        close = t.tonight
        # a later night: the stored first session, when Massive.com supplied it
        if close is None and vr.stored_fill(conn, sec.id, t.first, tenant_id=sec.tenant_id):
            close = t.close
        seen = RebaseEvidence(t.first, t.moved, t.prior, t.prior_close, close)
        done, why = settle(conn, sec, UUID(t.split.version_id), seen)
        confirmed |= done
        note = why or note
    return confirmed, replace(yahoo, note=note)


def plan_tonight(
    conn: psycopg.Connection,
    security_id: UUID,
    gap_source: GapSource | None,
    yahoo: YahooSeries,
    stored: Mapping[date, dict],
    fill: FillPlan,
    *,
    symbol: str,
    now: datetime,
    tenant_id: UUID,
    fault: Exception | None = None,
) -> TonightPlan:
    """Tonight's bar by the rule. ``yahoo``: ``read_yahoo``'s. ``fill`` = the pass's planned gap fills, changed in
    place: a chosen Massive.com bar is one of them. A session already stored from Massive.com and protected is
    left as it is. Raises ``fault`` when no Massive.com bar stands in for the failed pull."""
    vendor = yahoo.bars
    out = TonightPlan(list(vendor), stored)
    if gap_source is None:
        return out
    s = settled_session(now)
    first = SOURCE_MASSIVE if gap_source.session_first else SOURCE_YAHOO
    in_force = recent(gap_source, yahoo.in_force, s)
    waiting = recent(gap_source, yahoo.waiting, s)
    ours = s in stored and vr.stored_fill(conn, security_id, s, tenant_id=tenant_id) is not None
    served = next((r for r in vendor if r["d"] == s), None)
    leave = ours and (served is None or vr.protecting())
    theirs = _yahoo(served or (None if ours else stored.get(s)), yahoo.answer, s, first)
    planned = next((f for f in fill.fills if f.d == s), None)
    last = last_close(stored, s)
    no_bar: str | None = None
    if leave:
        massive = Answer(SOURCE_MASSIVE, stored[s], float(stored[s]["close"]))
    else:
        massive, no_bar = _massive(gap_source, s, symbol)
        if planned is not None:
            massive, no_bar = Answer(SOURCE_MASSIVE, planned, float(planned.close)), None
        if massive is not None and first == SOURCE_MASSIVE:
            have = [r for r in (*vendor, *(f.bar() for f in fill.fills)) if r["d"] != s]
            massive = replace(
                massive,
                doubt=alone(
                    _misfit(massive.price, last, yahoo, waiting),
                    None if have or stored else WHY_NO_TAPE,
                    (
                        WHY_STOPPED_TAPE
                        if tape_stopped(have, stored, s, gap_source.stale_days)
                        else None
                    ),
                ),
            )
        elif massive is not None and planned is None:
            # Yahoo first: a blank is a gap, and the fill rule has already refused it
            why = next((r.why for r in fill.refused if r.d == s), WHY_NOT_READ)
            massive = replace(massive, doubt=why)
    # a held night compares with the last stored close, unless a split came into force since: the store may be on
    # either side of it
    crossed = last is not None and any(last[0] < x.effective_date <= s for x in in_force)
    by_source = {SOURCE_YAHOO: theirs, SOURCE_MASSIVE: massive}
    got = pick(
        [a for name in ORDERS[first] if (a := by_source[name]) is not None],
        in_force,
        tolerance=get_settings().tape_crosscheck_tolerance,
        last=last[1] if last and not crossed and first == SOURCE_MASSIVE else None,
        waiting=waiting if first == SOURCE_YAHOO else (),
    )
    source = SOURCE_MASSIVE if leave else got.source
    if fault is not None and source != SOURCE_MASSIVE:
        raise fault
    y, m = got.factors.get(SOURCE_YAHOO, ONE), got.factors.get(SOURCE_MASSIVE, ONE)
    out.outcome = SessionOutcome(
        s,
        first,
        label=got.label or (ONE_SOURCE if leave else None),
        source=source,
        why=got.why or no_bar,
        fault=type(fault).__name__ if fault is not None else None,
        factor=y / m,
        note=yahoo.note,
    )
    if source == SOURCE_MASSIVE and y != ONE:
        out.answer_scale = {s: 1 / y}
    if leave:
        return out
    if source == SOURCE_MASSIVE:
        fill.refused = [r for r in fill.refused if r.d != s]
        if planned is None:
            gap = theirs is None or theirs.bar is None
            reason = REASON_TONIGHT if gap and fault is None else REASON_SESSION
            fill.fills.append(replace(got.bar, reason=reason))
        out.fresh = [r for r in vendor if r["d"] != s]
        out.stored = {d: r for d, r in stored.items() if d != s}
    elif first == SOURCE_MASSIVE:
        fill.fills = [f for f in fill.fills if f.d != s]
        why = out.outcome.why
        if source is not None:
            return out
        if why == WHY_UNREADABLE:
            fill.unreadable = tuple(sorted({*fill.unreadable, s}))
        elif why is not None and all(r.d != s for r in fill.refused):
            fill.refused.append(Refused(s, why))
    return out


def recent(
    gap_source: GapSource, splits: Iterable[ListedSplit], session: date
) -> list[ListedSplit]:
    """The splits near enough ``session`` to be why two prices of it differ."""
    n = gap_source.split_sessions
    return [x for x in splits if abs(session_distance(x.effective_date, session)) < n]


def _misfit(
    price: float,
    last: tuple[date, float] | None,
    yahoo: YahooSeries,
    waiting: Sequence[ListedSplit],
) -> str | None:
    """Why a lone Massive.com bar does not fit the stored history: it is a factor away from the last stored close
    that a split not in force has, or that Yahoo moved its history by."""
    if last is None:
        return None
    ratio = price / last[1]
    if named(ratio, listed_scales(waiting)) not in (None, ONE):
        return WHY_PENDING_SPLIT
    if yahoo.unlisted and nearest(ratio, (1.0, yahoo.unlisted)) != 1.0:
        return HELD_SPLIT_SIZED
    return None


def _yahoo(row: Mapping | None, answer: VendorAnswer, s: date, first: str) -> Answer | None:
    """Yahoo's answer: its bar, else (only while Massive.com is asked first) its last price that day."""
    if row is not None and row.get("close"):
        return Answer(SOURCE_YAHOO, row, float(row["close"]), resends=True)
    last = last_price_on(answer, s) if first == SOURCE_MASSIVE else None
    return None if last is None else Answer(SOURCE_YAHOO, price=last, resends=True)


def _massive(gap_source: GapSource, s: date, symbol: str) -> tuple[Answer | None, str | None]:
    """Massive.com's answer from the session's file, or why there is none."""
    file, sym = gap_source.file_for(s), massive_symbol(symbol)
    if file is None:
        return None, WHY_NO_FILE
    bar = file.get(sym)
    if bar is None and sym in file.unread:
        return None, WHY_UNREADABLE
    if sym is None:
        return None, WHY_NOT_READ
    if bar is None or bar.volume <= 0:
        return None, WHY_NO_TRADE
    row = FillBar(
        d=s,
        open=bar.open,
        high=bar.high,
        low=bar.low,
        close=bar.close,
        volume=bar.volume,
        raw_close=bar.close,
        raw_volume=bar.volume,
        vendor_symbol=sym,
        factor=ONE,
        reason=REASON_SESSION,
    )
    return Answer(SOURCE_MASSIVE, row, float(bar.close)), None


def split_apart(
    in_force: Sequence[ListedSplit], new: float, held: float, yahoo: float | None
) -> bool:
    """May the re-read's close ``new`` not replace the stored ``held``: they are a split apart, or Yahoo's own
    close is one from ``held`` that no listed split explains?"""
    tolerance = get_settings().tape_crosscheck_tolerance
    ours = Answer(SOURCE_MASSIVE, price=held)
    again = on_one_scale([Answer("again", price=new), ours], in_force, tolerance)
    if again is None or set(again.values()) != {ONE}:
        return True
    if not yahoo:
        return False
    return on_one_scale([Answer(SOURCE_YAHOO, price=yahoo), ours], in_force, tolerance) is None


def report_held(skips: SkipReporter, outcome: SessionOutcome | None, name: str) -> None:
    """The company's one skip row for a held session, or for a split its stored prices wait on
    (``SessionOutcome.note``); only while Massive.com is asked first."""
    if outcome is None or outcome.first != SOURCE_MASSIVE:
        return
    if outcome.note is not None:
        reason = _NOTE_WORDS[outcome.note]
    elif outcome.label == HELD:
        reason = (
            f"Yahoo's and Massive.com's prices are a split apart: {_HELD_WORDS[outcome.source]}"
        )
    else:
        return
    skips.skip(PRICE_SESSION_HELD, f"price of {name} for {outcome.session.isoformat()}", reason)


def tally(outcomes: Iterable[tuple[Any, str, SessionOutcome | None]]) -> dict[str, Any]:
    """The run record's counts over ``(company id, name, outcome)``, each company once: per label, whose bar was
    stored, why Massive.com's was not, the companies waiting on a split, failed Yahoo pulls by class, and the held companies by name.
    """
    once = {}
    for sid, name, o in outcomes:
        if o is not None:
            once.setdefault(sid, (name, o))
    seen = [o for _, o in once.values()]
    return {
        "labels": dict(sorted(Counter(o.label or "none" for o in seen).items())),
        "stored": dict(sorted(Counter(o.source or "none" for o in seen).items())),
        "reasons": dict(sorted(Counter(o.why for o in seen if o.why).items())),
        "splits": dict(sorted(Counter(o.note for o in seen if o.note).items())),
        "yahoo_faults": dict(sorted(Counter(o.fault for o in seen if o.fault).items())),
        "held": [
            {"security_id": str(sid), "ticker": name, "stored": o.source}
            for sid, (name, o) in sorted(once.items(), key=lambda x: (x[1][0], str(x[0])))
            if o.label == HELD
        ],
    }
