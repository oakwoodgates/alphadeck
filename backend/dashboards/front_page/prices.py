"""The Front Page's chart, its day's move and its since-armed return. Each reading is judged over its own bars, so a
bad stretch blanks only the reading that uses it, in its own spot and with a reason (``Gap``); the story itself never
depends on a price. Closes are on the view's scale (splits in force already applied). Pure.
"""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from typing import Literal

from dashboards.baskets import PriceFlagRead
from dashboards.front_page.figures import close_bar, figures_of
from dashboards.series import Series
from domain.call import TriggerRef
from domain.data_flags import MIXED_SCALE, SPLIT_HOLD, SPLIT_REVIEW
from domain.splits import ListedSplit, scale_after

CHART_CLOSES = 44  # about two months of sessions
MIN_CHART_CLOSES = 3
# how far a recorded close, put on the chart's scale, may sit from the chart's own close for that bar
LEVEL_TOLERANCE = 0.02

GapCode = Literal[
    "no_price",  # no close on file
    "no_price_since",  # the closes end before the night; ``on`` = the last one
    "no_prior_close",  # no close for the session before; ``on`` = the last one before that
    "split_unconfirmed",  # ``on`` = the step
    "split_unsettled",  # ``on`` = the listed first session
    "mixed_scale",  # ``on`` = the bar
    "price_in_doubt",
    "few_closes",  # ``closes`` = how many there are
    "read_failed",
    "before_record",  # the run began before the record does
    "level_scale",  # the recorded level cannot be put on the chart's scale
]
_FLAG_GAP: dict[str, GapCode] = {
    SPLIT_HOLD: "split_unconfirmed",
    SPLIT_REVIEW: "split_unsettled",
    MIXED_SCALE: "mixed_scale",
}


@dataclass(frozen=True)
class Gap:
    """Why a reading is not shown, for the page to word."""

    code: GapCode
    on: date | None = None
    closes: int | None = None


@dataclass(frozen=True)
class Tape:
    """One company's closes, its listed splits and its price flags; ``failed`` = the read did not finish."""

    series: Series = Series((), ())
    splits: tuple[ListedSplit, ...] = ()
    flag: PriceFlagRead | None = None
    failed: bool = False


@dataclass(frozen=True)
class Move:
    """A return as a fraction, or the ``gap`` that stands in for it."""

    ret: float | None = None
    gap: Gap | None = None


@dataclass(frozen=True)
class Chart:
    """The last closes, oldest first, or the ``gap`` that stands in for them. ``ends_early`` = the last close is
    older than the night's session. ``level`` = the recorded level on the chart's scale (``level_adjusted``: a
    split moved it); ``level_gap`` = why a recorded level is not drawn."""

    closes: tuple[float, ...] = ()
    first: date | None = None
    last: date | None = None
    ends_early: bool = False
    gap: Gap | None = None
    level: float | None = None
    level_adjusted: bool = False
    level_gap: Gap | None = None


def _blocked(tape: Tape) -> Gap | None:
    if tape.failed:
        return Gap("read_failed")
    return None if tape.series.dates else Gap("no_price")


def _flagged(tape: Tape, first: date, last: date) -> Gap | None:
    mark = tape.flag.mark_in(first, last) if tape.flag is not None else None
    return None if mark is None else Gap(_FLAG_GAP.get(mark.kind, "price_in_doubt"), on=mark.d)


def _ends(tape: Tape, session: date) -> Gap | None:
    """A gap when the newest close is not the session's own."""
    got = tape.series.on_or_before(session)
    if got is None:
        return Gap("no_price")
    return None if got[0] == session else Gap("no_price_since", on=got[0])


def day_move(tape: Tape, session: date | None, prior: date | None) -> Move:
    """The session's close against the close of the session before it. ``prior`` = that session (``None`` = not
    known: the close before is taken)."""
    if session is None:
        return Move(gap=Gap("no_price"))
    if (gap := _blocked(tape) or _ends(tape, session)) is not None:
        return Move(gap=gap)
    i = bisect_right(tape.series.dates, session) - 1
    if i < 1:
        return Move(gap=Gap("few_closes", closes=1))
    before = tape.series.dates[i - 1]
    if prior is not None and before != prior:
        return Move(gap=Gap("no_prior_close", on=before))
    if (gap := _flagged(tape, before, session)) is not None:
        return Move(gap=gap)
    return Move(ret=tape.series.closes[i] / tape.series.closes[i - 1] - 1.0)


def since_move(tape: Tape, start: date, session: date | None) -> Move:
    """The session's close against the first close on or after ``start``."""
    if session is None:
        return Move(gap=Gap("no_price"))
    if (gap := _blocked(tape) or _ends(tape, session)) is not None:
        return Move(gap=gap)
    first = tape.series.on_or_after(start)
    if first is None or first[0] > session:
        return Move(gap=Gap("no_price"))
    if (gap := _flagged(tape, first[0], session)) is not None:
        return Move(gap=gap)
    return Move(ret=tape.series.on_or_before(session)[1] / first[1] - 1.0)  # type: ignore[index]


@dataclass(frozen=True)
class RecordedLevel:
    """A trigger whose level the chart draws, and the night of the card that recorded it."""

    trigger: TriggerRef
    recorded_on: date


def _near(a: float, b: float) -> bool:
    return b > 0 and abs(a / b - 1.0) <= LEVEL_TOLERANCE


def chart_level(ref: RecordedLevel, tape: Tape, through: date) -> tuple[float, bool] | None:
    """``(level, a split moved it)`` on the scale of ``through``, or ``None`` when the closes do not bear it out.
    The splits after the recorded night are applied, then (a split listed late) those after the bar itself. The
    recorded close must then match the chart's close for its bar, and a high must match a close before it.
    """
    fig = figures_of(ref.trigger)
    bar = close_bar(ref.trigger, ref.recorded_on)
    at = tape.series.on_or_before(bar) if bar is not None else None
    if fig.level is None or fig.close is None or at is None:
        return None
    for after in dict.fromkeys((ref.recorded_on, at[0])):
        k = float(scale_after(tape.splits, after, through=through))
        level = fig.level * k
        if not _near(fig.close * k, at[1]):
            continue  # quiet: the next scale is tried, and no match leaves the level off with a reason
        if fig.level_kind != "average":
            earlier = tape.series.closes[: bisect_right(tape.series.dates, at[0]) - 1]
            if not any(_near(level, c) for c in earlier):
                continue  # quiet: as above
        return level, k != 1.0
    return None


def chart(tape: Tape, session: date | None, through: date, level: RecordedLevel | None) -> Chart:
    """The last ``CHART_CLOSES`` closes up to the session, with the recorded level when the closes bear it out."""
    if (gap := _blocked(tape)) is not None:
        return Chart(gap=gap)
    n = len(tape.series.dates) if session is None else bisect_right(tape.series.dates, session)
    dates: Sequence[date] = tape.series.dates[max(0, n - CHART_CLOSES) : n]
    if len(dates) < MIN_CHART_CLOSES:
        return Chart(gap=Gap("few_closes", closes=len(dates)))
    if (gap := _flagged(tape, dates[0], dates[-1])) is not None:
        return Chart(gap=gap)
    drawn = chart_level(level, tape, through) if level is not None else None
    stated = level is not None and figures_of(level.trigger).level is not None
    return Chart(
        closes=tuple(float(f"{c:.6g}") for c in tape.series.closes[n - len(dates) : n]),
        first=dates[0],
        last=dates[-1],
        ends_early=session is not None and dates[-1] < session,
        level=drawn[0] if drawn else None,
        level_adjusted=bool(drawn and drawn[1]),
        level_gap=Gap("level_scale") if stated and drawn is None else None,
    )
