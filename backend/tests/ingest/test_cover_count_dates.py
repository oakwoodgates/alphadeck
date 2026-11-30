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
        ("XNDU", 298_511_364, date(2026, 4, 2), None),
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


@pytest.mark.parametrize(("name", "value"), [("LAES", 199_024_129), ("GRFS", 687_554_908)])
def test_an_undated_cover_without_statements_is_flagged_count_undated(name, value):
    """Rule zero (operator decision on Q1): a cover count with no date of its own, and no statement count at the
    period end that agrees (W1's text fixtures carry no statements), is ``count-undated``; the period end is its
    provisional date and the note says so in words."""
    fact = _annual(name)
    assert fact.value == value and fact.event_date == date(2025, 12, 31)
    assert COUNT_UNDATED in fact.flags
    assert "provisional" in fact.note


def test_an_undated_cover_with_no_value_is_not_flagged_undated():
    """SRAD's bare count offers no value (its class terms are not in this cut), so there is no date to confirm: the
    note says the cover prints no date, and no ``count-undated``."""
    fact = _annual("SRAD")
    assert fact.value is None
    assert COUNT_UNDATED not in fact.flags
    assert "The cover prints no date beside its count (no value is offered" in fact.note
