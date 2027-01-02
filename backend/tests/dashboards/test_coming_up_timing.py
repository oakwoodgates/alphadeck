"""Coming Up's timing words (``docs/dashboards/coming-up.md``): every pattern with the days it gives, every text it
refuses with the reason, and two sweeps over generated texts (no invented year, no words turned into a day).
"""

from __future__ import annotations

import itertools
import re
from datetime import date

import pytest

from dashboards.coming_up.kinds import kind_group
from dashboards.coming_up.timing import NoTiming, Span, Unplaced, read_timing


def d(text: str) -> date:
    return date.fromisoformat(text)


def span(start: str | None, end: str | None) -> Span:
    return Span(d(start) if start else None, d(end) if end else None)


@pytest.mark.parametrize(
    ("words", "start", "end"),
    [
        ("2031", "2031-01-01", "2031-12-31"),
        ("H1 2031", "2031-01-01", "2031-06-30"),
        ("1H 2031", "2031-01-01", "2031-06-30"),
        ("first half of 2031", "2031-01-01", "2031-06-30"),
        ("second half 2031", "2031-07-01", "2031-12-31"),
        ("2H 2031", "2031-07-01", "2031-12-31"),
        ("Q1 2031", "2031-01-01", "2031-03-31"),
        ("Q2 2031", "2031-04-01", "2031-06-30"),
        ("Q3 2031", "2031-07-01", "2031-09-30"),
        ("Q4 2031", "2031-10-01", "2031-12-31"),
        ("third quarter of 2031", "2031-07-01", "2031-09-30"),
        ("early 2031", "2031-01-01", "2031-04-30"),
        ("mid-2031", "2031-05-01", "2031-08-31"),
        ("late 2031", "2031-09-01", "2031-12-31"),
        ("early to mid 2031", "2031-01-01", "2031-08-31"),
        ("spring 2031", "2031-03-01", "2031-05-31"),
        ("summer 2031", "2031-06-01", "2031-08-31"),
        ("summer of 2031", "2031-06-01", "2031-08-31"),
        ("fall 2031", "2031-09-01", "2031-11-30"),
        ("autumn 2031", "2031-09-01", "2031-11-30"),
        ("year-end 2030", "2030-12-01", "2030-12-31"),
        ("end of 2030", "2030-12-01", "2030-12-31"),
        ("March 2031", "2031-03-01", "2031-03-31"),
        ("Sept. 2031", "2031-09-01", "2031-09-30"),
        ("February 2032", "2032-02-01", "2032-02-29"),
        ("early February 2031", "2031-02-01", "2031-02-10"),
        ("mid-Feb 2031", "2031-02-11", "2031-02-20"),
        ("late Feb 2031", "2031-02-21", "2031-02-28"),
        ("late Feb 2032", "2032-02-21", "2032-02-29"),
        ("early to mid Aug 2031", "2031-08-01", "2031-08-20"),
        ("early-mid Aug 2031", "2031-08-01", "2031-08-20"),
        ("mid to late Aug 2031", "2031-08-11", "2031-08-31"),
    ],
)
def test_a_named_period_gives_its_own_days(words, start, end):
    assert read_timing(words) == span(start, end)


@pytest.mark.parametrize(
    ("words", "start", "end"),
    [
        ("Jan-Feb 2031", "2031-01-01", "2031-02-28"),
        ("January through March 2031", "2031-01-01", "2031-03-31"),
        ("Q1-Q2 2031", "2031-01-01", "2031-06-30"),
        ("2031-2033", "2031-01-01", "2033-12-31"),
        ("2031 or 2032", "2031-01-01", "2032-12-31"),
        ("Nov 2030 to Jan 2031", "2030-11-01", "2031-01-31"),
        ("late 2030 to 2032", "2030-09-01", "2032-12-31"),
        ("late Jan to early Feb 2031", "2031-01-21", "2031-02-10"),
        ("mid-Feb to early Mar 2031", "2031-02-11", "2031-03-10"),
        ("Oct 7-9, 2030", "2030-10-07", "2030-10-09"),
        ("Oct 7\u20139, 2030", "2030-10-07", "2030-10-09"),
        ("Nov 12 to Dec 11, 2030", "2030-11-12", "2030-12-11"),
        ("Dec 20, 2030 to Jan 5, 2031", "2030-12-20", "2031-01-05"),
    ],
)
def test_a_to_b_runs_from_the_start_of_a_to_the_end_of_b(words, start, end):
    assert read_timing(words) == span(start, end)


@pytest.mark.parametrize(
    ("words", "start", "end"),
    [
        ("by Feb 2031", None, "2031-02-28"),
        ("by summer 2031", None, "2031-08-31"),
        ("by end of 2030", None, "2030-12-31"),
        ("by the end of March 2031", None, "2031-03-31"),
        ("by end of Q1 2031", None, "2031-03-31"),
        ("by Jul 20, 2031", None, "2031-07-20"),
        ("by about Mar 9, 2031", None, "2031-03-09"),
        ("no later than Q2 2031", None, "2031-06-30"),
        ("before May 3 2031", None, "2031-05-02"),
        ("before March 2032", None, "2032-02-29"),
        ("no earlier than February 2031", "2031-02-01", None),
        ("not before Feb 9, 2031", "2031-02-09", None),
        ("as early as end of 2030", "2030-12-01", None),
        ("as soon as 2030", "2030-01-01", None),
        ("Q2 2031 at the earliest", "2031-04-01", None),
        ("after Feb 2031", "2031-03-01", None),
        ("after Dec 31, 2030", "2031-01-01", None),
    ],
)
def test_a_bound_leaves_the_other_side_open(words, start, end):
    assert read_timing(words) == span(start, end)


# one of every kind of period that holds a year, with the space a dash can stand in for
SPACED = [
    *("early 2031", "mid 2031", "late 2031", "early to mid 2031", "year-end 2031", "end of 2031"),
    *("Q1 2031", "Q4 2031", "first quarter 2031", "H1 2031", "2H 2031", "second half 2031"),
    *("spring 2031", "summer 2031", "fall 2031", "autumn 2031"),
    *("Jan 2031", "January 2031", "Sept. 2031", "Dec 2031"),
    *("early Jan 2031", "mid-Jan 2031", "late December 2031", "mid to late Aug 2031"),
]


@pytest.mark.parametrize("dash", ["-", "\u2013"])
@pytest.mark.parametrize("spaced", SPACED)
def test_a_dash_between_a_period_and_its_year_is_a_space(spaced, dash):
    dashed = spaced.replace(" 2031", f"{dash}2031")
    want = read_timing(spaced)
    assert isinstance(want, Span)
    assert read_timing(dashed) == want
    for lead in ("about ", "by ", "after ", "no earlier than "):
        assert read_timing(lead + dashed) == read_timing(lead + spaced), lead
    if spaced != "year-end 2031" and spaced != "end of 2031":
        assert read_timing("before " + dashed) == read_timing("before " + spaced)
    assert read_timing(f"{dashed} to 2033") == read_timing(f"{spaced} to 2033")


def test_a_dash_before_the_year_gives_the_period_and_not_the_year():
    assert read_timing("Q1-2031") == span("2031-01-01", "2031-03-31")
    assert read_timing("Jan-2031") == span("2031-01-01", "2031-01-31")
    assert read_timing("early Jan-2031") == span("2031-01-01", "2031-01-10")
    assert read_timing("Dec-2031") == span("2031-12-01", "2031-12-31")
    assert read_timing("Jan-Feb-2031") == span("2031-01-01", "2031-02-28")
    assert read_timing("Jun 4-2031") == Unplaced("one_day")


@pytest.mark.parametrize(
    "a", ["Q1", "H1", "first half of", "spring", "fall", "Jan", "early Jan", "December", "Jan 5"]
)
@pytest.mark.parametrize("join", [" to ", " through ", " or "])
def test_a_bare_year_lends_its_year_to_nothing(a, join):
    assert read_timing(f"{a}{join}2032") == Unplaced("not_read")
    # with its own year, or with more than a year on the other side, it is read
    if a != "Jan 5":
        assert isinstance(read_timing(f"{a} 2031{join}2032"), Span)
        assert isinstance(read_timing(f"{a}{join}Dec 2032"), Span)


@pytest.mark.parametrize(
    "words",
    [
        "about Q1 2031",
        "~Q1 2031",
        "~ Q1 2031",
        "expected Q1 2031",
        "Q1 2031 target",
        "est. Q1 2031",
    ],
)
def test_an_estimate_word_leaves_the_period_as_written(words):
    assert read_timing(words) == span("2031-01-01", "2031-03-31")


def test_case_and_spaces_do_not_matter():
    assert read_timing("  LATE   january  2031 ") == span("2031-01-21", "2031-01-31")


@pytest.mark.parametrize(
    "words",
    [None, "", "  ", "unscheduled", "Pending", "TBD", "tba", "no date set", "none announced"],
)
def test_words_that_say_no_date_is_set_are_no_timing(words):
    assert read_timing(words) == NoTiming()


@pytest.mark.parametrize(
    "words",
    [
        "Q4",
        "Nov",
        "early Oct",
        "about May 19",
        "summer",
        "by month end",
        "any week",
        "quarterly",
        "FY31",
    ],
)
def test_words_with_no_year_are_never_given_one(words):
    assert read_timing(words) == Unplaced("no_year")


@pytest.mark.parametrize("words", ["Aug 19, 2031", "about Aug 19, 2031", "~August 19 2031"])
def test_words_that_name_one_day_are_not_put_on_it(words):
    assert read_timing(words) == Unplaced("one_day")


@pytest.mark.parametrize(
    "words",
    [
        "winter 2031",  # crosses a year, and the words do not say which
        "FY2032",
        "Oct 3 or 9, 2030",
        "Oct-Feb 2031",
        "Dec 2030 to Feb 2030",
        "Feb 30, 2031",
        "Feb 2-30, 2031",
        "by Feb 30, 2031",
        "before year-end 2031",
        "unscheduled 2031",
        "2031-04-28",
        "2031-02",
        "after the 2031 launch",
        "Q1 2031 (if approved)",
        "early Q1 2031",
    ],
)
def test_a_year_in_words_that_are_not_understood_is_not_read(words):
    assert read_timing(words) == Unplaced("not_read")


PERIODS = [
    f"{part}{base}"
    for part, base in itertools.product(
        ("", "early ", "mid-", "late ", "early to mid "), ("Jan", "February", "Nov")
    )
] + ["Q1", "Q4", "H1", "second half of", "summer", "fall"]
WRAPS = ("{}", "about {}", "by {}", "before {}", "after {}", "no earlier than {}", "{} target")


def test_no_text_without_a_year_is_ever_placed():
    for period, wrap in itertools.product(PERIODS, WRAPS):
        words = wrap.format(period)
        assert read_timing(words) == Unplaced("no_year"), words
    for a, b in itertools.product(PERIODS, PERIODS):
        assert read_timing(f"{a} to {b}") == Unplaced("no_year"), (a, b)


def test_a_span_only_reaches_the_years_written_and_never_one_day():
    texts = [wrap.format(f"{p} 2031") for p, wrap in itertools.product(PERIODS, WRAPS[:-1])]
    texts += [f"{a} to {b} 2031" for a, b in itertools.product(PERIODS, PERIODS)]
    texts += [f"{a} 2030 to {b} 2031" for a, b in itertools.product(PERIODS, PERIODS)]
    placed = 0
    for words in texts:
        got = read_timing(words)
        if not isinstance(got, Span):
            continue
        placed += 1
        written = {int(y) for y in re.findall(r"20\d\d", words)}
        # "before" and "after" end or start on the neighboring day, which can be in the next year over
        near = {y + n for y in written for n in (-1, 0, 1)}
        allowed = near if words.startswith(("before", "after")) else written
        assert {x.year for x in (got.start, got.end) if x} <= allowed, words
        if got.start and got.end:
            assert (got.end - got.start).days >= 7, words
    assert placed > 300


@pytest.mark.parametrize(
    ("kind", "group"),
    [
        ("regulatory", "law"),
        ("Earnings", "earnings"),
        ("data_release", "earnings"),
        ("macro", "earnings"),
        ("governance", "company"),
        (" IPO  watch ", "deals"),
        ("calendar", "other"),
        ("a kind nobody listed", "other"),
        (None, "other"),
        ("", "other"),
    ],
)
def test_a_kind_falls_in_one_group_and_an_unknown_one_in_other(kind, group):
    assert kind_group(kind) == group
