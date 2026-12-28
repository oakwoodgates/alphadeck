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
from functools import cached_property
from typing import Any
from uuid import UUID

import psycopg

from domain.market_time import market_tz
from domain.settings import get_settings
from domain.splits import (
    LIVE_STATUSES,
    STATUS_NEEDS_REVIEW,
    ListedSplit,
    applicable,
    pending,
    scale_after,
    session_distance,
)
from ingest import CacheMiss
from ingest.massive_bars import massive_symbol
from ingest.prices import vendor_read as vr
from ingest.prices.eod_loader import bar_versions
from ingest.prices.gap_fill import (
    REASON_SESSION,
    REASON_TONIGHT,
    SOURCE_MASSIVE,
    WHY_NO_FILE,
    WHY_NO_TAPE,
    WHY_NO_TRADE,
    WHY_NOT_READ,
    WHY_STOPPED_TAPE,
    WHY_UNREADABLE,
    FillBar,
    FillPlan,
    GapSource,
    Refused,
    scale_unsure,
    settled_session,
    tape_stopped,
)
from ingest.prices.protected_scale import NEIGHBORS, ONE, listed_scales, unlisted_move
from ingest.prices.session_pick import (
    HELD,
    ONE_SOURCE,
    ORDERS,
    SOURCE_YAHOO,
    Answer,
    Scales,
    alone,
    on_one_scale,
    pick,
)
from ingest.prices.source import PriceSource, VendorAnswer, last_price_on
from skips.kinds import PRICE_SESSION_HELD
from skips.tally import SkipReporter

# what a held row says, by whose bar the session now has
_HELD_WORDS = {
    SOURCE_YAHOO: "Yahoo's price was kept",
    SOURCE_MASSIVE: "Massive.com's price was stored earlier and was left as it is",
    None: "no price was stored",
}


@dataclass(frozen=True)
class SessionOutcome:
    """One tape's ``session``. ``first`` = the source asked first; ``label``: ``session_pick.LABELS``, ``None`` =
    no price, or a lone bar refused; ``source`` = whose bar it has; ``why`` = the code for no Massive.com bar;
    ``fault`` = a failed Yahoo pull's class name; ``factor`` puts Yahoo's price on Massive.com's scale.
    """

    session: date
    first: str
    label: str | None = None
    source: str | None = None
    why: str | None = None
    fault: str | None = None
    factor: Fraction = ONE


@dataclass
class TonightPlan:
    """What the pass writes from. ``fresh`` / ``stored``: Yahoo's bars and the store's, less the one a
    Massive.com bar takes the place of. ``answer_scale``: the scale of Yahoo's answer over the stored
    Massive.com bar's, when a listed split says they differ."""

    fresh: list[dict]
    stored: Mapping[date, dict]
    outcome: SessionOutcome | None = None
    scales: Scales | None = None
    answer_scale: dict[date, Fraction] = field(default_factory=dict)
    history: YahooMove | None = None


@dataclass
class YahooMove:
    """The factor no listed split has that Yahoo moved its own history by tonight. Read from the store only when
    a gap needs it; ``rows`` counts the versions read."""

    conn: psycopg.Connection
    security_id: UUID
    vendor: Sequence[Mapping]
    stored: Mapping[date, Mapping]
    session: date
    in_force: Sequence[ListedSplit]
    tenant_id: UUID
    rows: int = field(default=0, init=False)

    @cached_property
    def factor(self) -> float | None:
        served = {b["d"]: float(b["close"]) for b in self.vendor if b.get("close")}
        before = sorted(d for d in self.stored if d < self.session)
        days = [d for d in before if d in served][-NEIGHBORS:]
        if not days:
            return None
        held = bar_versions(
            self.conn, self.security_id, {*days, before[-1]}, tenant_id=self.tenant_id
        )
        self.rows += sum(len(v) for v in held.values())
        # the store as it stood before tonight, so a second run the same night still sees the move
        stamp = held[before[-1]][0]["recorded_at"]
        moves = []
        for d in days:
            was = next((v["close"] for v in reversed(held[d]) if v["recorded_at"] <= stamp), None)
            if was:
                moves.append((d, served[d] / float(was)))
        return unlisted_move(moves, listed_scales(self.in_force))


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


def plan_tonight(
    conn: psycopg.Connection,
    security_id: UUID,
    gap_source: GapSource | None,
    vendor: list[dict],
    stored: Mapping[date, dict],
    fill: FillPlan,
    listed: Sequence[ListedSplit],
    *,
    answer: VendorAnswer,
    symbol: str,
    now: datetime,
    tenant_id: UUID,
    fault: Exception | None = None,
) -> TonightPlan:
    """Tonight's bar by the rule. ``fill`` = the pass's planned gap fills, changed in place: a chosen Massive.com
    bar is one of them. A session already stored from Massive.com and protected is left as it is. Raises
    ``fault`` when no Massive.com bar stands in for the failed pull."""
    out = TonightPlan(list(vendor), stored)
    if gap_source is None:
        return out
    s = settled_session(now)
    day = now.astimezone(market_tz()).date()
    first = SOURCE_MASSIVE if gap_source.session_first else SOURCE_YAHOO
    in_force = applicable(listed, on=day)

    def near(splits: Iterable[ListedSplit]) -> list[ListedSplit]:
        n = gap_source.split_sessions
        return [x for x in splits if abs(session_distance(x.effective_date, s)) < n]

    out.history = YahooMove(conn, security_id, vendor, stored, s, in_force, tenant_id)
    out.scales = Scales(
        near(in_force),
        near(
            x
            for x in listed
            if x.status in (*LIVE_STATUSES, STATUS_NEEDS_REVIEW) and x not in in_force
        ),
        lambda: out.history.factor,
    )
    ours = s in stored and vr.stored_fill(conn, security_id, s, tenant_id=tenant_id) is not None
    served = next((r for r in vendor if r["d"] == s), None)
    leave = ours and (served is None or vr.protecting())
    yahoo = _yahoo(served or (None if ours else stored.get(s)), answer, s, first)
    planned = next((f for f in fill.fills if f.d == s), None)
    no_bar: str | None = None
    if leave:
        massive = Answer(SOURCE_MASSIVE, stored[s], float(stored[s]["close"]))
    elif planned is not None:
        massive = Answer(SOURCE_MASSIVE, planned, float(planned.close))
    else:
        massive, no_bar = _massive(gap_source, s, symbol)
        if massive is not None:
            have = [*vendor, *(f.bar() for f in fill.fills)]
            f = max((x.effective_date for x in in_force), default=None)
            massive = replace(
                massive,
                scale=scale_after(in_force, s, through=day),
                doubt=(
                    alone(
                        scale_unsure(s, f, pending(listed, on=day)),
                        None if have or stored else WHY_NO_TAPE,
                        (
                            WHY_STOPPED_TAPE
                            if tape_stopped(have, stored, s, gap_source.stale_days)
                            else None
                        ),
                    )
                    if first == SOURCE_MASSIVE
                    # Yahoo first: a blank is a gap, and the fill rule has already refused it
                    else next((r.why for r in fill.refused if r.d == s), WHY_NOT_READ)
                ),
            )
    by_source = {SOURCE_YAHOO: yahoo, SOURCE_MASSIVE: massive}
    got = pick(
        [a for name in ORDERS[first] if (a := by_source[name]) is not None],
        out.scales,
        tolerance=get_settings().tape_crosscheck_tolerance,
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
    )
    if source == SOURCE_MASSIVE and y != ONE:
        out.answer_scale = {s: 1 / y}
    if leave:
        return out
    if source == SOURCE_MASSIVE:
        if planned is None:
            gap = yahoo is None or yahoo.bar is None
            reason = REASON_TONIGHT if gap and fault is None else REASON_SESSION
            fill.fills.append(replace(got.bar, reason=reason))
        out.fresh = [r for r in vendor if r["d"] != s]
        out.stored = {d: r for d, r in stored.items() if d != s}
    elif source is None and first == SOURCE_MASSIVE:
        fill.fills = [f for f in fill.fills if f.d != s]
        why = out.outcome.why
        if why == WHY_UNREADABLE:
            fill.unreadable = tuple(sorted({*fill.unreadable, s}))
        elif why is not None and all(r.d != s for r in fill.refused):
            fill.refused.append(Refused(s, why))
    return out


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


def split_apart(scales: Scales, new: float, held: float, yahoo: float | None) -> bool:
    """May the re-read's close ``new`` not replace the stored ``held``: they are a split apart, or Yahoo's own
    close is one from ``held`` that no listed split explains?"""
    tolerance = get_settings().tape_crosscheck_tolerance
    ours = Answer(SOURCE_MASSIVE, price=held)
    again = on_one_scale([Answer("again", price=new), ours], scales, tolerance)
    if again.held or set(again.factors.values()) != {ONE}:
        return True
    if not yahoo:
        return False
    return on_one_scale([Answer(SOURCE_YAHOO, price=yahoo), ours], scales, tolerance).held


def report_held(skips: SkipReporter, outcome: SessionOutcome | None, name: str) -> None:
    """A held session as a skip row; only while Massive.com is asked first."""
    if outcome is None or outcome.first != SOURCE_MASSIVE or outcome.label != HELD:
        return
    skips.skip(
        PRICE_SESSION_HELD,
        f"price of {name} for {outcome.session.isoformat()}",
        f"Yahoo's and Massive.com's prices are a split apart: {_HELD_WORDS[outcome.source]}",
    )


def tally(outcomes: Iterable[tuple[Any, str, SessionOutcome | None]]) -> dict[str, Any]:
    """The run record's counts over ``(company id, name, outcome)``, each company once: per label, whose bar was
    stored, why Massive.com's was not, failed Yahoo pulls by class, and the held companies by name.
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
        "yahoo_faults": dict(sorted(Counter(o.fault for o in seen if o.fault).items())),
        "held": [
            {"security_id": str(sid), "ticker": name, "stored": o.source}
            for sid, (name, o) in sorted(once.items(), key=lambda x: (x[1][0], str(x[0])))
            if o.label == HELD
        ],
    }
