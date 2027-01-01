"""The shared "is this real?" data flag: the pure model and its rules.

A flag says that one number on a Cockpit row rests on data the platform knows is wrong or cannot
vouch for, and why. ``in_doubt`` shows the number grayed; ``known_wrong`` hides it.
Computed on read, never stored, never a call input; a flag lists only the cells its issue reaches
(``cells_for``). A ``DataNote`` is a quiet marker, never a row mark. ``pipeline/data_flags.py``
builds the flags.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta

from domain.insider_history_flag import KIND as _INSIDER_HISTORY_KIND
from domain.insider_history_flag import LABEL as _INSIDER_HISTORY_LABEL

# --- levels ---------------------------------------------------------------------------------------------
IN_DOUBT = "in_doubt"
KNOWN_WRONG = "known_wrong"
LEVELS = (IN_DOUBT, KNOWN_WRONG)

# --- kinds (wire strings — the FE keys its copy on them; never reformat) -----------------------------------
SPLIT_HOLD = "possible_unconfirmed_split"
SPLIT_REVIEW = "split_needs_review"
MIXED_SCALE = "mixed_scale_history"
FEED_STOPPED = "price_feed_stopped"
MKTCAP_SHARES = "market_cap_share_count"
FUNDAMENTALS_LAG = "fundamentals_not_current"
INSIDER_HOLD_OWED = "insider_row_held"
INSIDER_HISTORY_MIXED = _INSIDER_HISTORY_KIND  # "insider_history_mixed"
PREDECESSOR_SHARE_BASIS = "predecessor_share_basis"
FUNDAMENTALS_REFRESH_FAILED = "fundamentals_refresh_failed"
FUNDAMENTALS_NEWLY_MISSING = "fundamentals_newly_missing"
KINDS = (
    SPLIT_HOLD,
    SPLIT_REVIEW,
    MIXED_SCALE,
    FEED_STOPPED,
    MKTCAP_SHARES,
    FUNDAMENTALS_LAG,
    INSIDER_HOLD_OWED,
    INSIDER_HISTORY_MIXED,
    PREDECESSOR_SHARE_BASIS,
    FUNDAMENTALS_REFRESH_FAILED,
    FUNDAMENTALS_NEWLY_MISSING,
)

KIND_LABEL = {
    SPLIT_HOLD: "possible unconfirmed split",
    SPLIT_REVIEW: "split needs review",
    MIXED_SCALE: "mixed-scale price history",
    FEED_STOPPED: "price feed stopped",
    MKTCAP_SHARES: "market cap on a pre-split or unreadable share count",
    FUNDAMENTALS_LAG: "fundamentals not current",
    INSIDER_HOLD_OWED: "insider row held for review",
    INSIDER_HISTORY_MIXED: _INSIDER_HISTORY_LABEL,
    PREDECESSOR_SHARE_BASIS: "predecessor share counts held out",
    FUNDAMENTALS_REFRESH_FAILED: "fundamentals refresh failed",
    FUNDAMENTALS_NEWLY_MISSING: "SEC fundamentals newly missing",
}

# --- quiet markers (information, not a defect — never a row mark) -----------------------------------------
SHORT_HISTORY = "short_price_history"
NOTE_KINDS = (SHORT_HISTORY,)
NOTE_LABEL = {SHORT_HISTORY: "short price history"}
# Under this many days of stored tape the 52-week checks cannot run (a year: the 52-week window).
SHORT_HISTORY_DAYS = 365

# --- what a flag can reach: four column GROUPS, and the Cockpit CELLS in each ------------------------------
PRICE = "price"
VOLUME = "volume"
INSIDER = "insider"
MARKET_CAP = "market_cap"
GROUPS = (PRICE, VOLUME, INSIDER, MARKET_CAP)

# The cells' keys are the Cockpit basket table's (the FE's sort-column ids where one exists).
PRICE_CELLS = ("sma", "ret_1d", "ret_7d", "ret_30d", "ret_90d", "ret_1y", "path")
VOLUME_CELLS = ("rvol8", "rvol20")
INSIDER_CELLS = ("ins_30d", "ins_90d")
MARKET_CAP_CELLS = ("mktcap",)
CELLS_BY_GROUP = {
    PRICE: PRICE_CELLS,
    VOLUME: VOLUME_CELLS,
    INSIDER: INSIDER_CELLS,
    MARKET_CAP: MARKET_CAP_CELLS,
}

# How far back (in TRADING BARS before the as-of bar) each bar-windowed cell reads. Mirrors the display
# members (``signals/display/`` — trailing_returns WINDOWS, sma SMA_SLOW + SLOPE_BARS, price_path BARS, rvol
# BASELINE_BARS / BASELINE_BARS_20); ``tests/domain/test_data_flags.py`` pins them equal, so widening a member
# widens the cell it reaches. The insider cells read CALENDAR windows (``INSIDER_DAYS``).
BAR_WINDOWS = {
    "ret_1d": 1,
    "ret_7d": 7,
    "ret_30d": 30,
    "ret_90d": 90,
    "ret_1y": 252,
    "sma": 200 + 5,  # the 200-bar SMA, and its slope read 5 bars back
    "path": 90 - 1,  # 90 closes, the as-of bar the newest
    "rvol8": 8,
    "rvol20": 20,
}
INSIDER_DAYS = {"ins_30d": 30, "ins_90d": 90}

# --- how a date marks the tape ---------------------------------------------------------------------------
# STEP: the price SCALE changes at this bar (a split's first session, a cliff, a hold's step) — a window that
#       reads a bar BEFORE it and a bar on/after it straddles two scales.
# BAR:  this one bar's own value is in doubt (an island bar, a flapping bar) — a window that reads it.
STEP = "step"
BAR = "bar"


@dataclass(frozen=True)
class Mark:
    """One date a flag puts in doubt, and how (``STEP`` / ``BAR``)."""

    d: date
    how: str


@dataclass(frozen=True)
class Evidence:
    """One piece of evidence behind a flag (#6): a label, and a link when the source has one (an SEC filing)."""

    label: str
    url: str | None = None


@dataclass(frozen=True)
class DataFlag:
    """One data issue on one security, as of the view's day.

    ``columns`` are the cells the issue reaches (``cells_for``; empty = no row mark). ``affects``
    are the groups the kind can reach; ``dates`` the bar dates the Scoreboard chart shades;
    ``since`` when the issue began; ``until`` when it stops applying (``None`` = open-ended);
    ``clears`` what ends it."""

    kind: str
    level: str
    reason: str
    clears: str
    since: date | None = None
    until: date | None = None
    affects: tuple[str, ...] = ()
    columns: tuple[str, ...] = ()
    dates: tuple[date, ...] = ()
    evidence: tuple[Evidence, ...] = ()
    call_affected: bool = False

    @property
    def label(self) -> str:
        return KIND_LABEL.get(self.kind, self.kind)


@dataclass(frozen=True)
class DataNote:
    """A quiet MARKER on one security: information, not a defect (``short_price_history``). It reaches no
    cell and never marks a row; ``since`` = when the condition began, ``until`` = when it stops applying.
    """

    kind: str
    reason: str
    since: date | None = None
    until: date | None = None

    @property
    def label(self) -> str:
        return NOTE_LABEL.get(self.kind, self.kind)


def plus_one_year(d: date) -> date:
    """The same day a year later (Feb 29 -> Mar 1)."""
    try:
        return d.replace(year=d.year + 1)
    except ValueError:  # quiet: Feb 29 has no next-year twin; Mar 1 is the answer
        return date(d.year + 1, 3, 1)


def short_history_note(bar_dates: Sequence[date], asof: date) -> DataNote | None:
    """The ``short_price_history`` marker: the view's tape starts less than ``SHORT_HISTORY_DAYS`` before
    ``asof``. None when it is longer, or when there is no tape at all (a stopped or missing feed is a flag).
    """
    if not bar_dates:
        return None
    first = bar_dates[0]
    if first <= asof - timedelta(days=SHORT_HISTORY_DAYS):
        return None
    until = plus_one_year(first)
    return DataNote(
        kind=SHORT_HISTORY,
        reason=(
            f"Price history starts {md(first)}; the 52-week checks can't run before {md(until)}."
        ),
        since=first,
        until=until,
    )


@dataclass(frozen=True)
class SplitLabel:
    """One split on the list as the company drawer and the price charts label it (its newest version as the view
    reads it). The events the drawer prints come from these fields: announced (``filed``), confirmed
    (``confirmed_via``), took effect (``effective_date`` on or before the view's day), history corrected
    (``corrected_on``, only when Alpha Deck fixed the vendor's bars — the repair tool's provenance).
    """

    key_date: date
    effective_date: date
    label: str
    factor: float
    direction: str
    status: str
    confirmed_via: str | None = None
    confirmed_by: str | None = None
    value_source: str | None = None
    sec_form: str | None = None
    sec_filed: date | None = None
    sec_url: str | None = None
    polygon: bool = False
    note: str | None = None
    took_effect: bool = False
    corrected_on: date | None = None
    corrected_note: str | None = None
    version_id: str | None = None
    # how many bars the first bar at the new price sits before the view's newest bar (0 = the newest), so a
    # bar-slotted series (the Cockpit sparkline) can place a tick; None when the view has no such bar
    bars_ago: int | None = None


@dataclass(frozen=True)
class MemberFlags:
    """One security's flags, quiet markers and split labels as of the view's day."""

    security_id: object
    ticker: str | None
    flags: tuple[DataFlag, ...] = ()
    splits: tuple[SplitLabel, ...] = field(default_factory=tuple)
    notes: tuple[DataNote, ...] = ()

    @property
    def marked(self) -> bool:
        """Does the ROW carry a mark? Only when some flag reaches a cell on it (WB#3)."""
        return any(f.columns for f in self.flags)


def _window_start(bar_dates: Sequence[date], back: int) -> date | None:
    """The oldest bar a cell reading ``back`` bars before the as-of bar reads (the whole tape when it is
    shorter — the cell then reads "—" anyway)."""
    if not bar_dates:
        return None
    return bar_dates[max(0, len(bar_dates) - 1 - back)]


def _reaches(marks: Iterable[Mark], lo: date, hi: date) -> bool:
    for m in marks:
        if m.how == STEP and lo < m.d <= hi:
            return True
        if m.how == BAR and lo <= m.d <= hi:
            return True
    return False


def cells_for(
    marks: Sequence[Mark], bar_dates: Sequence[date], asof: date, groups: Iterable[str]
) -> tuple[str, ...]:
    """The Cockpit cells in ``groups`` whose window reads a marked date (``STEP``: the window holds a bar
    before it and the bar itself; ``BAR``: the window holds the bar). ``bar_dates`` = the view's tape,
    ascending. Market cap is never reached here. In ``CELLS_BY_GROUP`` order."""
    out: list[str] = []
    marks = list(marks)
    gs = set(groups)
    hi = bar_dates[-1] if bar_dates else None
    for g in (PRICE, VOLUME):
        if g not in gs or hi is None:
            continue  # quiet: the flag does not reach this group, or there is no tape and so no cell to gray
        for cell in CELLS_BY_GROUP[g]:
            lo = _window_start(bar_dates, BAR_WINDOWS[cell])
            if lo is not None and _reaches(marks, lo, hi):
                out.append(cell)
    if INSIDER in gs:
        for cell in INSIDER_CELLS:
            lo = asof - timedelta(days=INSIDER_DAYS[cell])
            # the window is (asof - N, asof]: a STEP inside it leaves the buys before it read against day
            # lows on another scale; a BAR inside it is a day whose own low may be on another scale
            if any(lo < m.d <= asof for m in marks):
                out.append(cell)
    return tuple(out)


def all_cells(groups: Iterable[str]) -> tuple[str, ...]:
    """Every cell of ``groups`` (a stopped feed reaches all of them)."""
    gs = set(groups)
    return tuple(c for g in GROUPS if g in gs for c in CELLS_BY_GROUP[g])


def md(d: date) -> str:
    """The operator's short date: the ISO form, ``YYYY-MM-DD``."""
    return d.isoformat()


def sort_flags(flags: Iterable[DataFlag]) -> list[DataFlag]:
    """The flags that reach a cell on the row first (the row's mark speaks for them), then known
    wrong (it hides a number), then by kind, oldest first.
    """
    return sorted(
        flags,
        key=lambda f: (
            0 if f.columns else 1,
            0 if f.level == KNOWN_WRONG else 1,
            KINDS.index(f.kind) if f.kind in KINDS else len(KINDS),
            f.since or date.min,
        ),
    )
