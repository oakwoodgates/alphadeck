"""Timing words read as a span of days: ``read_timing`` is the only place a catalyst's ``when_label`` gets a
meaning, and ``docs/dashboards/coming-up.md`` lists the words it knows.

A pattern matches the whole text or nothing, so a qualifier it does not know is never skipped. Three rules hold for
every result: a year is only ever the one written in the words, words that name one day are refused (only a date on
the card puts an event on a day), and a text that is not understood says why. Pure; no "today".
"""

from __future__ import annotations

import calendar
import re
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Literal

UnplacedReason = Literal["no_year", "one_day", "not_read"]


@dataclass(frozen=True)
class Span:
    """Inclusive days. ``start`` is ``None`` for "by" and "before", ``end`` is ``None`` for "no earlier than"
    and "after"; one of the two is always set."""

    start: date | None
    end: date | None


@dataclass(frozen=True)
class NoTiming:
    """No words, or words that only say no date is set."""


@dataclass(frozen=True)
class Unplaced:
    reason: UnplacedReason


Timing = Span | NoTiming | Unplaced
_Days = tuple[date, date]

_NO_TIMING = frozenset(
    {
        "",
        "unscheduled",
        "not scheduled",
        "pending",
        "tbd",
        "tba",
        "no date",
        "no date set",
        "date not set",
        "none",
        "none announced",
    }
)

_MONTHS = {
    **{name.lower(): i for i, name in enumerate(calendar.month_name) if name},
    **{name.lower(): i for i, name in enumerate(calendar.month_abbr) if name},
    "sept": 9,
}
# the thirds a part of a month or a year covers, first and last
_PARTS = {
    "early": (0, 0),
    "mid": (1, 1),
    "late": (2, 2),
    "early to mid": (0, 1),
    "early-to-mid": (0, 1),
    "early-mid": (0, 1),
    "mid to late": (1, 2),
    "mid-to-late": (1, 2),
    "mid-late": (1, 2),
}
_ORDINALS = {"first": 1, "second": 2, "third": 3, "fourth": 4}
_SEASON_STARTS = {"spring": 3, "summer": 6, "fall": 9, "autumn": 9}


def _one_of(words) -> str:
    return "|".join(re.escape(w) for w in sorted(words, key=len, reverse=True))


_YEAR = r"(?P<year>20\d\d)"
_MONTH = rf"(?P<month>{_one_of(_MONTHS)})\.?"
_PART = rf"(?P<part>{_one_of(_PARTS)})"

_YEAR_ALONE = re.compile(_YEAR)
_YEAR_PART = re.compile(rf"{_PART}[ -]{_YEAR}")
_YEAR_END = re.compile(rf"(?:year[- ]end|(?:the )?end of)[ -]{_YEAR}")
# A dash straight between a period and its year is a space: "Q1-2031" is that quarter. These may leave the year out,
# to take the one written on the other side of "A to B".
_ITS_YEAR = rf"(?:[ -]{_YEAR})?"
_QUARTER = re.compile(
    rf"(?:q(?P<q>[1-4])|(?P<nth>first|second|third|fourth) quarter(?: of)?){_ITS_YEAR}"
)
_HALF = re.compile(
    rf"(?:h(?P<h>[12])|(?P<h_first>[12])h|(?P<nth>first|second) half(?: of)?){_ITS_YEAR}"
)
_SEASON = re.compile(rf"(?P<season>{_one_of(_SEASON_STARTS)})(?: of)?{_ITS_YEAR}")
_MONTH_PART = re.compile(rf"(?:{_PART}[ -])?{_MONTH}(?:(?:,? |-){_YEAR})?")
_DAY = re.compile(rf"{_MONTH} (?P<day>\d{{1,2}})(?:(?:,? |-){_YEAR})?")
_DAYS_IN_MONTH = re.compile(rf"{_MONTH} (?P<first>\d{{1,2}})-(?P<last>\d{{1,2}}),? {_YEAR}")

_JOIN = re.compile(r" to | through | or |-")
_ENDS_IN_YEAR = re.compile(r"20\d\d$")
_HAS_YEAR = re.compile(r"(?<!\d)20\d\d(?!\d)")  # "FY2028" holds one too
_SOFT_LEAD = re.compile(r"^(?:(?:about|around|approximately|roughly|expected|likely|est\.?) |~ ?)")
_SOFT_TAIL = re.compile(r" (?:target|targeted|expected)$")
_END_OF = re.compile(r"^(?:the )?end of ")

_BY = ("by ", "no later than ")
_BEFORE = ("before ",)
_FROM = ("no earlier than ", "not before ", "as early as ", "as soon as ")
_AFTER = ("after ",)
_AT_THE_EARLIEST = " at the earliest"


def _month_end(year: int, month: int) -> date:
    return date(year, month, calendar.monthrange(year, month)[1])


def _months(year: int, first: int, last: int) -> _Days:
    return date(year, first, 1), _month_end(year, last)


def _year_of(m: re.Match[str], other: int | None) -> int | None:
    return int(m["year"]) if m["year"] else other


def _period(s: str, year: int | None = None) -> _Days | None:
    """The days of one named period. ``year`` stands in for a year the period itself leaves out."""
    if m := _YEAR_ALONE.fullmatch(s):
        return _months(int(m["year"]), 1, 12)
    if m := _YEAR_PART.fullmatch(s):
        first, last = _PARTS[m["part"]]
        return _months(int(m["year"]), 4 * first + 1, 4 * last + 4)
    if m := _YEAR_END.fullmatch(s):
        return _months(int(m["year"]), 12, 12)
    if (m := _QUARTER.fullmatch(s)) and (y := _year_of(m, year)):
        n = int(m["q"] or _ORDINALS[m["nth"]])
        return _months(y, 3 * n - 2, 3 * n)
    if (m := _HALF.fullmatch(s)) and (y := _year_of(m, year)):
        n = int(m["h"] or m["h_first"] or _ORDINALS[m["nth"]])
        return _months(y, 6 * n - 5, 6 * n)
    if (m := _SEASON.fullmatch(s)) and (y := _year_of(m, year)):
        start = _SEASON_STARTS[m["season"]]
        return _months(y, start, start + 2)
    if (m := _MONTH_PART.fullmatch(s)) and (y := _year_of(m, year)):
        month = _MONTHS[m["month"]]
        first, last = _PARTS[m["part"]] if m["part"] else (0, 2)
        end = _month_end(y, month) if last == 2 else date(y, month, 10 * last + 10)
        return date(y, month, 10 * first + 1), end
    return None


def _day(s: str, year: int | None = None) -> date | None:
    m = _DAY.fullmatch(s)
    y = _year_of(m, year) if m else None
    return _real_day(y, m["month"], m["day"]) if m and y else None


def _real_day(year: int, month: str, day: str) -> date | None:
    try:
        return date(year, _MONTHS[month], int(day))
    except (
        ValueError
    ):  # quiet: a day the month does not have is reported as words that were not read
        return None


def _span(s: str) -> _Days | None:
    """One period, or "A to B". A takes B's year when it has none, and only if A then starts and ends no later
    than B, so "Oct-Feb 2031" is not read. A B that is only a year lends A nothing: in "Q1 to 2032" the words do
    not say which year Q1 is in."""
    if p := _period(s):
        return p
    if m := _DAYS_IN_MONTH.fullmatch(s):
        y = int(m["year"])
        first, last = _real_day(y, m["month"], m["first"]), _real_day(y, m["month"], m["last"])
        return (first, last) if first and last and first < last else None
    for join in _JOIN.finditer(s):
        left, right = s[: join.start()], s[join.end() :]
        written = _ENDS_IN_YEAR.search(right)
        if not written:
            continue  # quiet: no year on the right of this dash or word; the caller reports the words
        y = None if _YEAR_ALONE.fullmatch(right) else int(written[0])
        a, b = _period(left, y), _period(right)
        if a and b and a[0] <= b[0] and a[1] <= b[1]:
            return a[0], b[1]
        # "Oct 3 or 9" is two days, not the days between them
        if join[0] != " or ":
            first, last = _day(left, y), _day(right)
            if first and last and first < last:
                return first, last
    return None


def _soften(s: str) -> str:
    """The text without the words that only say it is an estimate."""
    while (shorter := _SOFT_TAIL.sub("", _SOFT_LEAD.sub("", s))) != s:
        s = shorter
    return s


def _after_prefix(s: str, prefixes: tuple[str, ...]) -> str | None:
    return next((_soften(s[len(p) :]) for p in prefixes if s.startswith(p)), None)


def _period_or_day(s: str) -> _Days | None:
    if p := _period(s):
        return p
    d = _day(s)
    return (d, d) if d else None


def _bounded(s: str) -> Span | None:
    """A span open on one side."""
    if (rest := _after_prefix(s, _BY)) is not None:
        x = _period_or_day(_END_OF.sub("", rest))
        return Span(None, x[1]) if x else None
    if (rest := _after_prefix(s, _BEFORE)) is not None:
        # the span "end of 2027" stands for is a guess at where the end begins, so "before" it is not read
        x = None if _YEAR_END.fullmatch(rest) else _period_or_day(rest)
        return Span(None, x[0] - timedelta(days=1)) if x else None
    if (rest := _after_prefix(s, _AFTER)) is not None:
        x = _period_or_day(rest)
        return Span(x[1] + timedelta(days=1), None) if x else None
    rest = _after_prefix(s, _FROM)
    if rest is None and s.endswith(_AT_THE_EARLIEST):
        rest = _soften(s.removesuffix(_AT_THE_EARLIEST))
    x = _period_or_day(rest) if rest is not None else None
    return Span(x[0], None) if x else None


def read_timing(words: str | None) -> Timing:
    """What ``words`` say about when, as a span, as no timing at all, or as unplaced with the reason."""
    s = " ".join((words or "").casefold().replace("\u2013", "-").replace("\u2014", "-").split())
    if s in _NO_TIMING:
        return NoTiming()
    s = _soften(s)
    if bounded := _bounded(s):
        return bounded
    if days := _span(s):
        return Span(*days)
    if _day(s):
        return Unplaced("one_day")
    return Unplaced("not_read" if _HAS_YEAR.search(s) else "no_year")
