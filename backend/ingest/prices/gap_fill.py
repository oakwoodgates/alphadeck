"""Fill a session the price vendor served no close for, from Massive.com's raw bar.

``plan_fill`` (pure) fills session ``s`` when: (1) ``s`` is settled, after the first bar; (2) no
vendor or stored bar; (3) Massive.com traded it; (4) ``s`` is on/after the newest in-force split's
first session ``f`` (no rescale); (5) no pending split starts by ``s``; (6) under scope ``split``,
``s`` is within ``split_window`` of ``f`` or the vendor is silent since ``f``. Refusals are listed.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from fractions import Fraction
from typing import Any, Protocol

from domain.market_time import market_tz
from domain.settings import get_settings
from domain.splits import ListedSplit, ratio_label, scale_after, session_distance
from domain.trading_days import is_scheduled_day
from ingest import CacheMiss
from ingest.massive_bars import (
    GroupedDay,
    MassiveBar,
    MassiveBarsError,
    NotServedYet,
    default_bar_source,
    massive_symbol,
)
from ingest.prices.bar_range import checked_range
from ingest.prices.settle import is_settled

SCOPE_OFF = "off"
SCOPE_SPLIT = "split"
# ``split``, plus the session of the grouped day in hand for every tape that has not stopped
SCOPE_TONIGHT = "tonight"
SCOPE_ALL = "all"
SCOPES = (SCOPE_OFF, SCOPE_SPLIT, SCOPE_TONIGHT, SCOPE_ALL)

_FILLING = (SCOPE_SPLIT, SCOPE_TONIGHT, SCOPE_ALL)

SOURCE_MASSIVE = "massive"  # ``price_bar_fill.source`` (the CHECK admits this one value)

# why a gap WAS filled (``price_bar_fill.reason``)
REASON_SPLIT_WINDOW = (
    "split_window"  # within ``split_window`` sessions of the newest split's first session
)
REASON_VENDOR_SILENT = (
    "vendor_silent"  # the vendor has served no bar on or after that first session
)
REASON_TONIGHT = "tonight"  # scope ``tonight``: read off the pass's grouped day
REASON_ALL = "all"  # scope ``all``
REASON_REREAD = "reread"  # the previous session, read off its re-read file
# no gap: Yahoo had tonight's close, or could not be read, and Massive.com's was chosen (``session_pick``)
REASON_SESSION = "session_source"

# what the re-read did for one company (``BarsResult.reread``); ``None`` = nothing to do
REREAD_UPDATED = "updated"  # its stored Massive.com bar got a new version
REREAD_FILLED = "filled"  # its hole was filled
REREAD_UNCHANGED = "unchanged"
REREAD_SPLIT = "split"  # a split moved, or may have moved, the bar's scale since: left alone
REREAD_NO_BAR = "no_bar"  # the re-read has no usable bar for it: left alone
REREAD_SKIPPED = "skipped"  # its price step failed, so its stored Massive.com bar was not compared

# why a gap was NOT filled (listed, never silent)
WHY_BEFORE_SPLIT = "before_split"  # before the newest split in force's first session
WHY_PENDING_SPLIT = "pending_split"  # on/after a pending split's first session
WHY_NO_SPLIT = "no_split"  # scope ``split`` / ``tonight`` and no split in force
WHY_OUTSIDE_WINDOW = "outside_window"  # the same scopes, past the window, the vendor serving again
WHY_STOPPED_TAPE = (
    "stopped_tape"  # scope ``tonight``: the tape stopped before it (a steward's repair)
)
WHY_NO_TRADE = "no_trade"  # Massive.com has no bar, or volume 0
WHY_NOT_READ = (
    "not_read"  # Massive.com was not read for it (deferred past the cap, or the read failed)
)
# why a tape had no fill at all
WHY_UNREADABLE = "unreadable"  # its row in Massive.com's file could not be read
WHY_NO_FILE = "no_file"  # no file with bars was read for the session
WHY_NO_TAPE = "no_tape"  # no earlier bar: the rule fills only after a tape's first one
WHY_FAULT = "fill_failed"  # planning the fill raised
WHY_OFF = "fill_off"
WHY_NO_KEY = "no_key"
WHY_NOT_STARTED = "fill_not_started"  # building the pass's fill context raised


@dataclass(frozen=True)
class FillBar:
    """One planned fill: the bar as stored (``close`` / ``volume`` = the raw values x ``factor``, which is 1 by
    construction) and its provenance."""

    d: date
    open: Decimal | None
    high: Decimal | None
    low: Decimal | None
    close: Decimal
    volume: Decimal
    raw_close: Decimal
    raw_volume: Decimal
    vendor_symbol: str
    factor: Fraction
    reason: str
    range_refused: str | None = None  # why an open, high or low was blanked (``bar_range``)

    @classmethod
    def of(
        cls, bar: MassiveBar, d: date, *, vendor_symbol: str, reason: str, factor: Fraction
    ) -> FillBar:
        """Massive.com's raw bar as the one to store: the one way in, so its open, high and low are always
        checked."""
        ohl = checked_range(bar.open, bar.high, bar.low, bar.close)
        return cls(
            d=d,
            open=ohl.open,  # type: ignore[arg-type]
            high=ohl.high,  # type: ignore[arg-type]
            low=ohl.low,  # type: ignore[arg-type]
            close=bar.close,
            volume=bar.volume,
            raw_close=bar.close,
            raw_volume=bar.volume,
            vendor_symbol=vendor_symbol,
            factor=factor,
            reason=reason,
            range_refused=ohl.why,
        )

    def bar(self) -> dict[str, Any]:
        """The fill as a vendor bar row (``d`` / OHLCV), the shape every price writer takes."""
        return {
            "d": self.d,
            "open": self.open,
            "high": self.high,
            "low": self.low,
            "close": self.close,
            "volume": self.volume,
        }


@dataclass(frozen=True)
class Refused:
    """A gap the rule did not fill, and why (``WHY_*``)."""

    d: date
    why: str


@dataclass
class FillPlan:
    """``plan_fill``'s answer. ``split`` = the newest split in force (for the report line); ``deferred`` /
    ``note`` are the pass context's (``GapSource.plan``): a range read past the cap, or one that failed.
    """

    fills: list[FillBar] = field(default_factory=list)
    refused: list[Refused] = field(default_factory=list)
    split: ListedSplit | None = None
    deferred: bool = False
    note: str | None = None
    # the sessions still without a bar because Massive.com's row for them could not be read
    unreadable: tuple[date, ...] = ()

    @property
    def dates(self) -> tuple[date, ...]:
        return tuple(f.d for f in self.fills)

    @property
    def split_label(self) -> str | None:
        s = self.split
        if s is None:
            return None
        return f"{ratio_label(s.ratio_from, s.ratio_to)} of {s.effective_date.isoformat()}"


# --- the sessions -----------------------------------------------------------------------------------------


def settled_session(now: datetime) -> date:
    """The newest session whose bar is a settled close at ``now`` (AWARE): tonight's once the settle time has
    passed, else the session before."""
    d = now.astimezone(market_tz()).date()
    while not (is_scheduled_day(d) and is_settled(d, now=now)):
        d -= timedelta(days=1)
    return d


def recent_sessions(through: date, n: int) -> list[date]:
    """The newest ``n`` sessions up to ``through`` (inclusive when it is one), oldest first."""
    out: list[date] = []
    d = through
    while len(out) < max(0, n):
        if is_scheduled_day(d):
            out.append(d)
        d -= timedelta(days=1)
    return out[::-1]


def sessions_between(start: date, end: date) -> list[date]:
    """Every session ``start..end`` (inclusive), oldest first."""
    out: list[date] = []
    d = start
    while d <= end:
        if is_scheduled_day(d):
            out.append(d)
        d += timedelta(days=1)
    return out


# --- the rule ---------------------------------------------------------------------------------------------


def gaps(
    fresh: Sequence[Mapping], stored: Mapping[date, Any], sessions: Sequence[date]
) -> list[date]:
    """The candidate sessions with no vendor bar and no stored bar, after the tape's first bar, oldest first."""
    have = {b["d"] for b in fresh} | set(stored)
    if not have:
        return []
    first = min(have)
    return [s for s in sorted(set(sessions)) if is_scheduled_day(s) and s > first and s not in have]


def _newest_first_session(in_force: Sequence[ListedSplit]) -> date | None:
    return max((s.effective_date for s in in_force), default=None)


def tape_stopped(
    fresh: Sequence[Mapping], stored: Mapping[date, Any], s: date | None, stale_days: int
) -> bool:
    """Is the newest bar before ``s`` already ``stale_days`` old (the stopped-tape monitor's threshold; 0 =
    never)? One new bar there would clear that flag and leave a hole behind it."""
    if s is None or stale_days <= 0:
        return False
    before = [d for d in ({b["d"] for b in fresh} | set(stored)) if d < s]
    return bool(before) and (s - max(before)).days >= stale_days


def scale_unsure(s: date, f: date | None, pending: Sequence[ListedSplit]) -> str | None:
    """Why the scale of Massive.com's as-traded bar for ``s`` cannot be told from the split list alone (rules 4
    and 5); ``None`` = it is the store's. ``f`` = the newest first session of a split in force."""
    if f is not None and s < f:
        return WHY_BEFORE_SPLIT
    if any(p.effective_date <= s for p in pending):
        return WHY_PENDING_SPLIT
    return None


def _rule(
    s: date,
    *,
    f: date | None,
    pending: Sequence[ListedSplit],
    vendor_since_f: bool,
    scope: str,
    split_window: int,
    tonight: date | None,
    stopped: Collection[date],
    late: date | None,
) -> tuple[str | None, str | None]:
    """``(reason, None)`` when rules 4-6 allow filling ``s``, else ``(None, why)``. ``late`` = the session of
    the re-read file; ``stopped`` = which of the two files' sessions a stopped tape would restart at.
    """
    if why := scale_unsure(s, f, pending):
        return None, why
    if scope == SCOPE_ALL:
        return (REASON_REREAD if s == late else REASON_ALL), None
    if f is not None:
        if session_distance(f, s) < split_window:
            return (REASON_REREAD if s == late else REASON_SPLIT_WINDOW), None
        if not vendor_since_f:
            return (REASON_REREAD if s == late else REASON_VENDOR_SILENT), None
    if scope == SCOPE_TONIGHT and s in (tonight, late):
        if s in stopped:
            return None, WHY_STOPPED_TAPE
        return (REASON_TONIGHT if s == tonight else REASON_REREAD), None
    return None, WHY_NO_SPLIT if f is None else WHY_OUTSIDE_WINDOW


def wanted(
    fresh: Sequence[Mapping],
    stored: Mapping[date, Any],
    in_force: Sequence[ListedSplit],
    *,
    sessions: Sequence[date],
    scope: str,
    split_window: int,
    pending: Sequence[ListedSplit] = (),
    tonight: date | None = None,
    stale_days: int = 0,
    late: date | None = None,
) -> list[date]:
    """The gaps rules 1-2 and 4-6 would fill if Massive.com traded them: the sessions worth reading it for."""
    if scope not in _FILLING:
        return []
    stopped = {s for s in (tonight, late) if tape_stopped(fresh, stored, s, stale_days)}
    f = _newest_first_session(in_force)
    vendor_since_f = f is not None and any(b["d"] >= f for b in fresh)
    return [
        s
        for s in gaps(fresh, stored, sessions)
        if _rule(
            s,
            f=f,
            pending=pending,
            vendor_since_f=vendor_since_f,
            scope=scope,
            split_window=split_window,
            tonight=tonight,
            stopped=stopped,
            late=late,
        )[0]
        is not None
    ]


def plan_fill(
    fresh: Sequence[Mapping],
    stored: Mapping[date, Any],
    in_force: Sequence[ListedSplit],
    *,
    sessions: Sequence[date],
    massive: Mapping[date, MassiveBar],
    scope: str,
    split_window: int,
    symbol: str,
    pending: Sequence[ListedSplit] = (),
    unread: Collection[date] = (),
    tonight: date | None = None,
    stale_days: int = 0,
    late: date | None = None,
) -> FillPlan:
    """The fills for one name (the module docstring's rule). ``fresh`` = the vendor's settled, session-dated
    pull; ``stored`` = the newest stored version per date; ``in_force`` / ``pending`` = the split list read on the
    pass's market day; ``massive`` = Massive.com's raw bars by session (``symbol`` its spelling); ``unread`` = the
    sessions Massive.com was not read for (listed ``not_read``, never ``no_trade``)."""
    # ``tonight`` / ``late`` = the session of tonight's file and of the re-read one, None without it
    out = FillPlan(split=max(in_force, key=lambda s: s.effective_date, default=None))
    if scope not in _FILLING:
        return out
    stopped = {s for s in (tonight, late) if tape_stopped(fresh, stored, s, stale_days)}
    f = _newest_first_session(in_force)
    vendor_since_f = f is not None and any(b["d"] >= f for b in fresh)
    through = max(sessions) if sessions else None
    for s in gaps(fresh, stored, sessions):
        reason, why = _rule(
            s,
            f=f,
            pending=pending,
            vendor_since_f=vendor_since_f,
            scope=scope,
            split_window=split_window,
            tonight=tonight,
            stopped=stopped,
            late=late,
        )
        if reason is None:
            out.refused.append(Refused(s, why or WHY_NO_TRADE))
            continue
        bar = massive.get(s)
        if bar is None:
            out.refused.append(Refused(s, WHY_NOT_READ if s in unread else WHY_NO_TRADE))
            continue
        if bar.volume <= 0:
            out.refused.append(Refused(s, WHY_NO_TRADE))
            continue
        k = scale_after(in_force, s, through=through or s)
        if k != 1:  # unreachable on/after the newest split's first session; never a rescaled fill
            out.refused.append(Refused(s, WHY_BEFORE_SPLIT))
            continue
        out.fills.append(FillBar.of(bar, s, vendor_symbol=symbol, reason=reason, factor=k))
    return out


# --- the pass's context -----------------------------------------------------------------------------------


class RangeSource(Protocol):
    """The range read's seam (``ingest.massive_bars.MassiveBarSource.bars``)."""

    def bars(
        self, symbol: str, start: date, end: date, *, allow_live: bool
    ) -> Mapping[date, MassiveBar]: ...


@dataclass(frozen=True)
class MassiveRead:
    """Massive.com's bars for the sessions asked: ``unread`` = the ones not read (deferred, failed, no source);
    ``unreadable`` = the ones asked for whose row came back unreadable, or that have no bar beside a row naming
    no readable session."""

    bars: dict[date, MassiveBar]
    unread: tuple[date, ...] = ()
    deferred: bool = False
    note: str | None = None
    unreadable: tuple[date, ...] = ()


class GapSource:
    """The pass's fill context: ``tonight`` is the grouped day already fetched; ``source`` serves
    range reads for older sessions, at most ``max_names`` a pass (past it a name is listed in
    ``deferred``). ``since`` widens the candidate sessions to every session since that day;
    ``stale_days`` is the stopped-tape threshold of scope ``tonight``. ``reread`` is the previous
    session's file, read again."""

    # ``session_first``: Massive.com is asked first for tonight's bar, so tonight is ``session_pick``'s and never a
    # gap here while its file is in hand
    # ``reread`` updates the bars stored from Massive.com under any scope; what it may fill is ``late``

    def __init__(
        self,
        source: RangeSource | None,
        *,
        tonight: GroupedDay | None = None,
        scope: str = SCOPE_SPLIT,
        split_sessions: int = 20,
        max_names: int = 10,
        allow_live: bool = True,
        since: date | None = None,
        stale_days: int = 5,
        reread: GroupedDay | None = None,
        files_alone: bool = False,
        session_first: bool = False,
    ) -> None:
        if scope not in SCOPES:
            raise ValueError(f"price gap fill scope must be one of {SCOPES}, not {scope!r}")
        self.source = source
        self.tonight = tonight
        self.scope = scope
        self.split_sessions = split_sessions
        self.max_names = max_names
        self.allow_live = allow_live
        self.since = since
        self.stale_days = stale_days
        self.reread = reread
        self.files_alone = files_alone
        self.session_first = session_first
        self.range_reads = 0
        self.deferred: list[str] = []

    @property
    def late(self) -> date | None:
        """The previous session, when its hole may be filled from the re-read file."""
        if self.reread is None or self.scope not in (SCOPE_TONIGHT, SCOPE_ALL):
            return None
        return self.reread.session

    def file_for(self, session: date) -> GroupedDay | None:
        """Tonight's file, when it is ``session``'s and has bars."""
        day = self.tonight
        return day if day is not None and day.session == session and day.bars else None

    def files_only(self) -> GapSource | None:
        """The same fill over the two grouped files alone, for the benchmarks: never a range read, so never
        a request. ``None`` when there is neither."""
        if self.tonight is None and self.reread is None:
            return None
        return GapSource(
            None,
            tonight=self.tonight,
            scope=self.scope,
            split_sessions=self.split_sessions,
            allow_live=self.allow_live,
            stale_days=self.stale_days,
            reread=self.reread,
            files_alone=True,
            session_first=self.session_first,
        )

    def sessions(self, now: datetime) -> list[date]:
        through = settled_session(now)
        if self.files_alone:
            out = [self.tonight.session] if self.tonight is not None else []
        elif self.since is not None:
            out = sessions_between(self.since, through)
        else:
            out = recent_sessions(through, self.split_sessions)
        if self.late is not None:
            out.append(self.late)
        if self.session_first and self.file_for(through) is not None:
            out = [s for s in out if s != through]
        return sorted({s for s in out if s <= through})

    def read(self, symbol: str | None, dates: Sequence[date]) -> MassiveRead:
        """Massive.com's bars for ``dates``: tonight's session and the ``late`` one from their files, the rest in
        ONE range read (``min..max``), or deferred past the cap. A failed read is a note, never an exception.
        """
        if not dates:
            return MassiveRead({})
        if symbol is None:
            return MassiveRead({}, tuple(dates), note="no symbol to read Massive.com under")
        out: dict[date, MassiveBar] = {}
        rest = list(dates)
        garbled: tuple[date, ...] = ()
        for file in (self.reread if self.late is not None else None, self.tonight):
            if file is None or file.session not in rest:
                continue  # quiet: no such file, or its session is not asked for
            bar = file.get(symbol)
            if bar is not None:
                out[file.session] = bar
            elif symbol in file.unread:
                garbled += (file.session,)
            rest = [d for d in rest if d != file.session]
        if not rest:
            return MassiveRead(out, unreadable=garbled)
        if self.source is None:
            return MassiveRead(
                out, tuple(rest), note="no Massive.com range source", unreadable=garbled
            )
        if self.range_reads >= self.max_names:
            self.deferred.append(symbol)
            return MassiveRead(out, tuple(rest), deferred=True, unreadable=garbled)
        self.range_reads += 1
        try:
            got = self.source.bars(symbol, min(rest), max(rest), allow_live=self.allow_live)
        except (NotServedYet, CacheMiss, MassiveBarsError, ValueError) as e:
            return MassiveRead(
                out, tuple(rest), note=f"{type(e).__name__}: {e}"[:200], unreadable=garbled
            )  # quiet: the note reaches the pass as the fill error, and the dates as unread
        keep = set(rest)
        out.update({d: b for d, b in got.items() if d in keep})
        bad, undated = getattr(got, "unread_days", ()), getattr(got, "unread_undated", 0)
        lost = {d for d in keep if d not in got and (undated or d in bad)}
        return MassiveRead(out, unreadable=tuple(sorted({*lost, *garbled})))

    def plan(
        self,
        fresh: Sequence[Mapping],
        stored: Mapping[date, Any],
        in_force: Sequence[ListedSplit],
        *,
        symbol: str | None,
        now: datetime,
        pending: Sequence[ListedSplit] = (),
    ) -> FillPlan:
        """One name's fills for a pass at ``now``: the rule's gaps, Massive.com read only for those."""
        msym = massive_symbol(symbol)
        sessions = self.sessions(now)
        tonight = self.tonight.session if self.tonight is not None else None
        want = wanted(
            fresh,
            stored,
            in_force,
            sessions=sessions,
            scope=self.scope,
            split_window=self.split_sessions,
            pending=pending,
            tonight=tonight,
            stale_days=self.stale_days,
            late=self.late,
        )
        read = self.read(msym, want)
        plan = plan_fill(
            fresh,
            stored,
            in_force,
            sessions=sessions,
            massive=read.bars,
            scope=self.scope,
            split_window=self.split_sessions,
            symbol=msym or "",
            pending=pending,
            unread=read.unread,
            tonight=tonight,
            stale_days=self.stale_days,
            late=self.late,
        )
        plan.deferred, plan.note, plan.unreadable = read.deferred, read.note, read.unreadable
        return plan


def massive_first() -> bool:
    """Is Massive.com asked first for tonight's bar (``price_session_source``)?"""
    return get_settings().price_session_source == SOURCE_MASSIVE


def why_no_source() -> str:
    """Why ``default_gap_source`` gave the pass no fill, as a ``WHY_*`` code. Never raises."""
    try:
        if get_settings().price_gap_fill == SCOPE_OFF and not massive_first():
            return WHY_OFF
        if default_bar_source() is None:
            return WHY_NO_KEY
    except Exception:  # noqa: BLE001  # quiet: the code returned says the fill could not start
        pass
    return WHY_NOT_STARTED


def default_gap_source(
    *, tonight: GroupedDay | None, allow_live: bool, reread: GroupedDay | None = None
) -> GapSource | None:
    """The nightly's context from the settings, or ``None`` when the fill is off (``price_gap_fill = "off"``) and
    Massive.com is not asked first, or there is no ``MASSIVE_API_KEY``. Raises on a settings fault: the caller
    is fail-open."""
    s = get_settings()
    scope = s.price_gap_fill
    if scope == SCOPE_OFF and not massive_first():
        return None
    source = default_bar_source()
    if source is None:
        return None
    return GapSource(
        source,
        tonight=tonight,
        scope=scope,
        split_sessions=s.price_gap_fill_split_sessions,
        max_names=s.price_gap_fill_max_names,
        allow_live=allow_live,
        stale_days=s.tape_stale_days,
        reread=reread,
        session_first=massive_first(),
    )
