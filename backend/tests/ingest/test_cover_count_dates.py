"""Each cover count with its own date (``ingest.edgar.cover_dates``, steward W3: S18 and S10).

Real covers only (``tests/fixtures/sec_extractor/steward_w3/``, README there): the cleaned text of each 20-F cover as
the annual reader sees it, and the cut raw 10-Q covers. Every expected date and count below is what the filing prints.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest

from domain.extraction import Tier
from ingest.edgar import extract as ex
from ingest.edgar import inline_xbrl as ix
from ingest.edgar.annual_shares import (
    _COVER_INSTRUCTION_ALT_RE,
    _COVER_INSTRUCTION_RE,
    extract_annual_shares,
)
from ingest.edgar.converts import clean_filing_text, visible_text
from ingest.edgar.cover_dates import (
    COUNT_UNDATED,
    COVER_DATE_DISAGREES,
    DATE_FROM_FILING_DAY,
    date_cover,
    date_of_count,
)
from ingest.edgar.extract import _inline_cover_passage

_FX = (
    Path(__file__).resolve().parent.parent / "fixtures" / "sec_extractor" / "steward_w3" / "covers"
)
# the annual reader's own segment width (``ExtractorConfig.annual_cover_segment_chars``)
_SEGMENT = 900

# each 20-F's filing date (its submissions row or companyfacts ``filed``)
FILED = {
    "SHMD": date(2026, 5, 15),
    "BOSC": date(2026, 3, 31),
    "PRZO": date(2026, 3, 26),
    "SCAG": date(2025, 11, 12),
    "ATEYY": date(2015, 6, 25),
    "SGBAF": date(2026, 4, 1),
    "XNDU": date(2026, 4, 9),
    "LAES": date(2026, 3, 31),
    "SRAD": date(2026, 3, 27),
    "GRFS": date(2026, 4, 17),
    "TIGR": date(2026, 4, 24),
}


def _segment(name: str) -> str:
    text = (_FX / f"{name}-20f-cover.txt").read_text(encoding="utf-8")
    m = _COVER_INSTRUCTION_RE.search(text) or _COVER_INSTRUCTION_ALT_RE.search(text)
    assert m is not None, name
    return text[m.end() : m.end() + _SEGMENT]


def _dating(name: str):
    return date_cover(_segment(name), FILED[name])


def _readings(name: str) -> list[tuple[date, str, list[str]]]:
    return [(r.asof, r.how, [c.shown for c in r.counts]) for r in _dating(name).readings]


# (ticker, every dated reading oldest first: (as-of, how, counts as printed))
DATED = [
    # "On December 31, 2025, the issuer had 43,062,427 ... As of the day of the filing of this annual report, the
    # issuer had 57,800,864": the later count was never offered (S18)
    (
        "SHMD",
        [
            (date(2025, 12, 31), "printed", ["43,062,427"]),
            (date(2026, 5, 15), "filing-day", ["57,800,864"]),
        ],
    ),
    # "7,028,934 ... as of December 31, 2025 and 7,049,810 ... as of March 15, 2026": one sentence, each count before
    # its own date
    (
        "BOSC",
        [
            (date(2025, 12, 31), "printed", ["7,028,934"]),
            (date(2026, 3, 15), "printed", ["7,049,810"]),
        ],
    ),
    # "as of December 31, 2025 and March 25, 2026: 19,666,030 ordinary shares and 23,426,906 ordinary shares,
    # respectively"
    (
        "PRZO",
        [
            (date(2025, 12, 31), "printed", ["19,666,030"]),
            (date(2026, 3, 25), "printed", ["23,426,906"]),
        ],
    ),
    # two sentences; the November 12 count is 72,609,665, not the June 30 one companyfacts dates November 12 (S18)
    (
        "SCAG",
        [
            (date(2025, 6, 30), "printed", ["72,243,992", "21,734,165"]),
            (date(2025, 11, 12), "printed", ["72,609,665", "21,734,165"]),
        ],
    ),
    # "On 19 March 2026, the issuer had 557,186,400 shares outstanding, consisting of ...": day-month-year, after the
    # period end the reader dated it to (2025-12-31)
    (
        "SGBAF",
        [(date(2026, 3, 19), "printed", ["557,186,400", "371,457,600", "185,728,800"])],
    ),
    # "As of December 31, 2025, ... had 1 common share ... As of April 2, 2026, the issuer had 255,226,928 Class A
    # ... and 43,284,436 Class B": a single share is not a grouped count, so the April reading is the only one
    ("XNDU", [(date(2026, 4, 2), "printed", ["255,226,928", "43,284,436"])]),
    # "Title of class: Outstanding as of March 31, 2015: Common Stock 174,546,476 American Depositary Shares ..."
    ("ATEYY", [(date(2015, 3, 31), "printed", ["174,546,476", "1,132,523"])]),
    # each row repeats its date: one distinct date dates both
    ("TIGR", [(date(2025, 12, 31), "printed", ["2,747,878,321", "97,611,722"])]),
]


@pytest.mark.parametrize(("name", "expected"), DATED, ids=[n for n, _ in DATED])
def test_each_count_takes_the_date_its_sentence_states(name, expected):
    dating = _dating(name)
    assert _readings(name) == expected
    assert dating.undated == () and dating.ambiguous == () and dating.after_filing == ()


@pytest.mark.parametrize(
    ("name", "asof", "first"),
    [
        ("SHMD", date(2026, 5, 15), "57,800,864"),
        ("BOSC", date(2026, 3, 15), "7,049,810"),
        ("PRZO", date(2026, 3, 25), "23,426,906"),
        ("SCAG", date(2025, 11, 12), "72,609,665"),
        ("SGBAF", date(2026, 3, 19), "557,186,400"),
        ("XNDU", date(2026, 4, 2), "255,226,928"),
    ],
)
def test_newest_is_the_reading_to_offer(name, asof, first):
    """S18: the reading to offer is the newest, with its own date; before, the first count went out dated to the
    period of report (SHMD 43,062,427, BOSC 7,028,934, PRZO 19,666,030 at 2025-12-31; SGBAF and XNDU dated
    2025-12-31)."""
    newest = _dating(name).newest
    assert newest is not None
    assert newest.asof == asof and newest.counts[0].shown == first


def test_a_filing_day_date_is_marked_as_resolved_from_the_filing_date():
    newest = _dating("SHMD").newest
    assert newest is not None and newest.how == "filing-day"
    assert newest.dates[0].text == "the day of the filing of this annual report"
    assert _dating("BOSC").newest.how == "printed"  # type: ignore[union-attr]


@pytest.mark.parametrize(
    ("name", "counts"),
    [
        ("LAES", ["191,525,129", "1,499,800"]),
        ("SRAD", ["221,390,294", "903,670,701"]),
        ("GRFS", ["426,129,798", "261,425,110"]),
    ],
)
def test_a_cover_that_prints_no_date_leaves_its_counts_undated(name, counts):
    """Rule zero: the instruction's "as of the close of the period" is not the count's own date, so a bare count is
    undated (the caller dates it only when the statements agree, else flags it ``count-undated``).
    """
    dating = _dating(name)
    assert dating.readings == () and dating.newest is None
    assert [c.shown for c in dating.undated] == counts


def test_a_reading_dated_after_the_filing_date_is_refused():
    """The bound, as a contract on the real XNDU cover: with a filing date before its printed April 2, 2026, the
    reading is refused, never offered."""
    dating = date_cover(_segment("XNDU"), date(2026, 4, 1))
    assert dating.readings == ()
    assert [r.asof for r in dating.after_filing] == [date(2026, 4, 2)]


def test_spans_point_at_the_printed_text():
    dating = _dating("SCAG")
    newest = dating.newest
    assert newest is not None
    c = newest.counts[0]
    assert dating.text[c.start : c.end] == "72,609,665"
    d = newest.dates[0]
    assert dating.text[d.start : d.end] == "November 12, 2025"


# --- S10: the 10-Q cover's printed date ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "tagged", "printed", "filed"),
    [
        # "The number of shares outstanding of the registrant's Common Stock as of November 3, 2026 was 69,772,815
        # shares, consisting of 55,220,462 ...": the inline cover tags 2026-11-02
        ("JETMF", date(2026, 11, 2), date(2026, 11, 3), date(2026, 11, 5)),
        # "As of November 3, 2026, the registrant had 4,015,604 shares of Class A ...": the tag says 2026-11-04
        ("PIII", date(2026, 11, 4), date(2026, 11, 3), date(2026, 11, 9)),
    ],
)
def test_the_printed_cover_date_is_read_beside_the_tag(name, tagged, printed, filed):
    """S10: the candidate's date was the inline tag's instant; the cover sentence the passage shows states its own.
    Read from the located passage (the visible text, S12), the printed date can differ from the tag by a day.
    """
    raw = (_FX / f"{name}-10q.htm").read_text(encoding="utf-8")
    cover = ix.read_cover(raw)
    assert cover is not None and cover.asof == tagged
    passage = _inline_cover_passage(visible_text(raw), "ref", cover)
    assert passage is not None
    found = date_of_count(passage.excerpt, cover.counted[0].shown, filed)
    assert found is not None and found.day == printed and found.how == "printed"


@pytest.mark.parametrize(
    ("name", "tagged", "printed", "filed"),
    [
        ("JETMF", date(2026, 11, 2), date(2026, 11, 3), date(2026, 11, 5)),
        ("PIII", date(2026, 11, 4), date(2026, 11, 3), date(2026, 11, 9)),
    ],
)
def test_the_10q_candidate_takes_the_printed_date_and_flags_the_tag(name, tagged, printed, filed):
    """S10 through the 10-Q share reader: the candidate was dated by the inline tag (JETMF 2026-11-02, PIII
    2026-11-04); now it is dated by the printed cover date, FLAG, ``cover-date-disagrees``, both dates in the note.
    Neither company has a ``dei`` cover row in companyfacts (their cover counts are per class, which companyfacts
    drops), so the reader starts from no rows, as it does live."""
    raw = (_FX / f"{name}-10q.htm").read_text(encoding="utf-8")
    fact = ex._shares({}, clean_filing_text(raw), "ref", date(2026, 9, 30), raw=raw, filed=filed)
    assert fact.event_date == printed
    assert fact.tier is Tier.FLAG
    assert COVER_DATE_DISAGREES in fact.flags
    assert tagged.isoformat() in fact.note
    assert any("November 3, 2026" in p.excerpt for p in fact.located_passages)


# --- the annual reader, wired (S18) ----------------------------------------------------------------------------

_REPORT = {"SCAG": date(2025, 6, 30), "ATEYY": date(2015, 3, 31)}
_TODAY = date(2026, 11, 30)


# W1's fixtures carry the class terms beside the cover (the class weights are read from them)
_W1 = _FX.parents[1] / "annual" / "steward-2026-11-30"
_TEXT = {
    "SGBAF": _W1 / "SGBAF-20f.txt",
    "XNDU": _W1 / "XNDU-20f.txt",
    "LAES": _W1 / "LAES-20f.txt",
    "GRFS": _W1 / "GRFS-20f.txt",
}


def _annual(name: str, cf: dict | None = None):
    [fact] = extract_annual_shares(
        cf,
        _TEXT.get(name, _FX / f"{name}-20f-cover.txt").read_text(encoding="utf-8"),
        annual_ref="ref",
        annual_form="20-F",
        report_date=_REPORT.get(name, date(2025, 12, 31)),
        today=_TODAY,
        filed=FILED[name],
    )
    return fact


@pytest.mark.parametrize(
    ("name", "value", "asof", "flag"),
    [
        # before: 43,062,427 at 2025-12-31 (the year-end count; the filing-day count was skipped)
        ("SHMD", 57_800_864, date(2026, 5, 15), DATE_FROM_FILING_DAY),
        # before: 7,028,934 at 2025-12-31
        ("BOSC", 7_049_810, date(2026, 3, 15), None),
        # before: 19,666,030 at 2025-12-31
        ("PRZO", 23_426_906, date(2026, 3, 25), None),
        # before: the classes at 2025-12-31
        ("SGBAF", 445_749_120, date(2026, 3, 19), None),
        # the broad equal guard leaves XNDU's classes undecided (it offered 298,511,364): no value, but the
        # reading is still dated by its own sentence
        ("XNDU", None, date(2026, 4, 2), "class-economics-unread"),
    ],
)
def test_the_annual_candidate_is_the_newest_reading_at_its_own_date(name, value, asof, flag):
    """The newest dated reading is offered, dated by its own sentence, with the older readings in the note. The
    classes of SGBAF and XNDU are weighed by W1 on that reading's sentence (SGBAF's B shares at 40%). A later-dated
    count has no statement figure at its date, so it is never confirmed (``cover-unconfirmed``)."""
    fact = _annual(name)
    assert fact.value == value and fact.event_date == asof
    assert fact.tier is Tier.FLAG
    assert "cover-unconfirmed" in fact.flags
    assert "statements-agree" not in fact.flags
    if flag is not None:
        assert flag in fact.flags
    assert "dated by its own sentence" in fact.note


def test_scag_companyfacts_pairing_is_refused_for_the_cover_pairing():
    """S18: companyfacts dates SCAG's June 30 count (72,243,992) at November 12, 2025, so it won as the later row.
    The cover prints 72,609,665 as of November 12, 2025: that is offered, flagged ``cover-date-disagrees`` and
    ``source-disagreement``."""
    cf = json.loads((_FX / "cf-SCAG.json").read_text(encoding="utf-8"))
    fact = _annual("SCAG", cf)
    assert fact.value == 72_609_665 and fact.event_date == date(2025, 11, 12)
    assert COVER_DATE_DISAGREES in fact.flags and "source-disagreement" in fact.flags
    assert "the cover prints that count as of 2025-06-30" in fact.note


# GRFS left this list: the broad equal guard leaves its classes undecided (it offered 687,554,908), so it has no value
# and no ``count-undated`` (``test_an_undated_cover_with_no_value_is_not_flagged_undated``)
@pytest.mark.parametrize(("name", "value"), [("LAES", 199_024_129)])
def test_an_undated_cover_without_statements_is_flagged_count_undated(name, value):
    """Rule zero (operator decision on Q1): a cover count with no date of its own, and no statement count at the
    period end that agrees (W1's text fixtures carry no statements), is ``count-undated``; the period end is its
    provisional date and the note says so in words."""
    fact = _annual(name)
    assert fact.value == value and fact.event_date == date(2025, 12, 31)
    assert COUNT_UNDATED in fact.flags
    assert "provisional" in fact.note


@pytest.mark.parametrize("name", ["SRAD", "GRFS"])
def test_an_undated_cover_with_no_value_is_not_flagged_undated(name):
    """SRAD's bare count offers no value (its class terms are not in this cut), nor does GRFS's (the broad equal guard
    leaves its classes undecided), so there is no date to confirm: the note says the cover prints no date, and no
    ``count-undated``."""
    fact = _annual(name)
    assert fact.value is None
    assert COUNT_UNDATED not in fact.flags
    assert "The cover prints no date beside its count (no value is offered" in fact.note


# S43: TAC's 40-F cover abbreviates the month ("At Dec. 31, 2025, 296,717,495 common shares were issued and
# outstanding"). The period after "Dec" is no sentence end, so the count keeps its own date.
_TAC = _FX.parent.parent / "share_provenance" / "TAC-40f-cover.txt"


def test_a_month_abbreviation_before_its_day_is_no_sentence_end():
    text = _TAC.read_text(encoding="utf-8")
    m = _COVER_INSTRUCTION_RE.search(text) or _COVER_INSTRUCTION_ALT_RE.search(text)
    dating = date_cover(text[m.end() : m.end() + _SEGMENT], date(2026, 2, 27))
    assert [(r.asof, r.values) for r in dating.readings] == [(date(2025, 12, 31), (296_717_495.0,))]
    assert dating.undated == ()
    assert dating.readings[0].dates[0].text == "Dec. 31, 2025"


def test_tacs_annual_candidate_is_dated_by_its_printed_sentence():
    [fact] = extract_annual_shares(
        None,
        _TAC.read_text(encoding="utf-8"),
        annual_ref="ref",
        annual_form="40-F",
        report_date=date(2025, 12, 31),
        today=_TODAY,
        filed=date(2026, 2, 27),
    )
    assert fact.value == 296_717_495 and fact.event_date == date(2025, 12, 31)
    assert COUNT_UNDATED not in fact.flags


# --- S41: a 10-Q share-count candidate's date and filing (``extract._shares_candidate``) ---------------------------
#
# LEU's Q3 10-Q (0001628280-26-070557, filed 2026-11-05) prints "As of November 1, 2026, there were 19,899,250 shares
# of the registrant's Class A Common Stock ... and 719,200 shares of the registrant's Class B Common Stock". Its
# companyfacts' newest undimensioned cover row is the 2022 10-K's (13,673,933 at 2022-03-01). Read without its inline
# XBRL, the cover-text classes were dated 2022-03-01. The rows below are the real companyfacts rows (2026-12-05 cache).
_LEU_Q3 = _FX.parent.parent / "share_provenance" / "LEU-q3-10q-cover.txt"
_LEU_REF = "https://www.sec.gov/Archives/edgar/data/1065059/000162828026070557/leu-20260930.htm"
_LEU_ROWS = [
    {"end": "2021-03-01", "val": 12660676, "accn": "0001065059-21-000009", "filed": "2021-03-22"},
    {"end": "2022-03-01", "val": 13673933, "accn": "0001065059-22-000012", "filed": "2022-03-11"},
]


def test_the_cover_text_classes_are_dated_by_their_own_sentence():
    fact = ex._shares_candidate(
        _LEU_ROWS,
        _LEU_Q3.read_text(encoding="utf-8"),
        _LEU_REF,
        date(2026, 9, 30),
        filed=date(2026, 11, 5),
    )
    assert fact.event_date == date(2026, 11, 1)
    assert "dual-class" in fact.flags and COUNT_UNDATED not in fact.flags


def test_cover_text_classes_with_no_date_to_read_are_dated_at_the_period_end_and_flagged():
    """No filing date to bound a printed date: the period end, flagged ``count-undated``; never companyfacts' 2022
    row."""
    fact = ex._shares_candidate(
        _LEU_ROWS, _LEU_Q3.read_text(encoding="utf-8"), _LEU_REF, date(2026, 9, 30)
    )
    assert fact.event_date == date(2026, 9, 30)
    assert COUNT_UNDATED in fact.flags
    assert "prints no single date of its own" in fact.note


# VTGN's 10-Q 0001628280-26-007718 (period 2025-12-31) and its companyfacts' rows: the newest is the 10-K's
# (0001628280-26-043271, 41,032,453 at 2026-06-12). GFUZ's single row is its 20-F's (0001104659-26-084015) while the
# value cited the SPAC's 10-Q 0001104659-26-061398.
_VTGN_REF = "https://www.sec.gov/Archives/edgar/data/1411685/000162828026007718/vtgn-20251231.htm"
_VTGN_ROWS = [
    {"end": "2026-02-11", "val": 39620317, "accn": "0001628280-26-007718", "filed": "2026-02-12"},
    {"end": "2026-06-12", "val": 41032453, "accn": "0001628280-26-043271", "filed": "2026-06-15"},
]


def test_a_newer_row_of_another_filing_keeps_the_cited_filings_own_row():
    """VTGN's rows: the newest is the 10-K's (41,032,453), but the cited 10-Q's own row is there, so the 10-Q's own
    count and date are read; the 10-K's count differs, so it is FLAG ``newer-count-other-filing`` naming it.
    """
    fact = ex._shares_candidate(_VTGN_ROWS, "no cover text", _VTGN_REF, date(2025, 12, 31))
    assert (fact.tier, fact.value, fact.event_date, fact.flags) == (
        Tier.FLAG,
        39_620_317,
        date(2026, 2, 11),
        [ex.NEWER_COUNT_OTHER_FILING],
    )
    assert "41,032,453 as of 2026-06-12 (0001628280-26-043271)" in fact.note


def test_no_row_of_the_cited_filing_is_a_flag_naming_both_filings():
    """The GFUZ shape (its only row is the 20-F's, under the SPAC 10-Q's link), on VTGN's rows without the cited 10-Q's
    own: the newest row's count is offered as a FLAG naming both filings."""
    fact = ex._shares_candidate(_VTGN_ROWS[1:], "no cover text", _VTGN_REF, date(2025, 12, 31))
    assert (fact.tier, fact.value, fact.event_date) == (
        Tier.FLAG,
        41_032_453,
        date(2026, 6, 12),
    )
    assert fact.flags == [ex.COVER_ROW_OTHER_FILING]
    assert "0001628280-26-043271" in fact.note and "0001628280-26-007718" in fact.note


def test_the_cited_filings_own_newest_row_stays_auto():
    rows = _VTGN_ROWS[:1]
    fact = ex._shares_candidate(rows, "no cover text", _VTGN_REF, date(2025, 12, 31))
    assert (fact.tier, fact.value, fact.flags) == (Tier.AUTO, 39_620_317, [])
    # a citation that names no archive document is not checked
    fact = ex._shares_candidate(_VTGN_ROWS, "no cover text", "ref", date(2025, 12, 31))
    assert fact.tier is Tier.AUTO


def test_cover_text_classes_take_the_cited_filings_own_row_date_when_no_date_is_read():
    """No filing date, so no printed date is read; the newest companyfacts row is the cited filing's own: its date
    stands (the same statement), unflagged. LEU's 2022 row of another filing never dates them (above).
    """
    # a contract input: two cover values of the cited filing on one date (the classes LEU's cover prints)
    rows = [
        {"end": "2026-11-01", "val": 19899250, "accn": "0001628280-26-070557"},
        {"end": "2026-11-01", "val": 719200, "accn": "0001628280-26-070557"},
    ]
    fact = ex._shares_candidate(
        rows, _LEU_Q3.read_text(encoding="utf-8"), _LEU_REF, date(2026, 9, 30)
    )
    assert fact.event_date == date(2026, 11, 1)
    assert "dual-class" in fact.flags and COUNT_UNDATED not in fact.flags


def test_a_month_abbreviation_before_a_grouped_number_still_ends_the_sentence():
    """ "Jun." before 12,345,678 is no day of the month: the sentence ends there, so the count keeps its own date."""
    text = (
        "Results for the second quarter ended Jun. 12,345,678 shares of common stock were outstanding as of "
        "March 1, 2026."
    )
    dating = date_cover(text, date(2026, 3, 10), annual=False)
    assert [(r.asof, r.values) for r in dating.readings] == [(date(2026, 3, 1), (12_345_678.0,))]
