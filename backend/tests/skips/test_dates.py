"""The shared filing-date reader (``skips/dates.py``) and the submissions readers that report through it: a
filing with no readable date is left out exactly as before, and is now on the tally. Pure."""

from __future__ import annotations

import uuid
from datetime import date

import pytest

from ingest.edgar.form4a import filed_dates
from ingest.edgar.submissions import delisting_filings, deregistration, name_change_filings
from ingest.edgar.succession import succession_context, succession_filings
from skips.dates import filed_or_report
from skips.kinds import FILING_DATE_UNREADABLE
from skips.tally import Skip, SkipTally


def _reporter():
    tally: SkipTally[Skip] = SkipTally()
    return tally, tally.reporter(security_id=uuid.uuid4(), ticker="ZZ")


def _doc(*rows: tuple[str, object, str]) -> dict:
    """A submissions doc from ``(form, filingDate, items)``; accession N is row N's."""
    recent = {
        "form": [r[0] for r in rows],
        "filingDate": [r[1] for r in rows],
        "items": [r[2] for r in rows],
        "accessionNumber": [f"0000000001-26-{i:06d}" for i in range(len(rows))],
        "primaryDocument": ["x.htm"] * len(rows),
    }
    return {"cik": "0000000001", "filings": {"recent": recent}}


@pytest.mark.parametrize("bad", [None, "", "06/03/2026", "2026-02-30", 20260603])
def test_an_unreadable_date_is_none_and_one_row(bad):
    tally, skips = _reporter()
    assert filed_or_report(bad, skips, accession="A-1", form="25") is None
    (s,) = tally.rows()
    assert (s.kind, s.accession, s.form, s.filed) == (FILING_DATE_UNREADABLE, "A-1", "25", None)
    assert ("blank" in s.reason) == (bad in (None, ""))
    assert filed_or_report(bad, None, accession="A-1", form="25") is None  # no tally, no error


def test_a_readable_date_reports_nothing_and_a_row_without_an_accession_is_still_listed():
    tally, skips = _reporter()
    assert filed_or_report("2026-06-03", skips, accession="A", form="4") == date(2026, 6, 3)
    assert not len(tally)
    filed_or_report("", skips, accession="", form="25")
    assert [s.accession for s in tally] == ["no accession: 25 of ZZ"]


@pytest.mark.parametrize(
    ("read", "form", "items"),
    [
        (delisting_filings, "25-NSE", ""),
        (deregistration, "15-12G", ""),
        (name_change_filings, "8-K", "5.03"),
        (succession_filings, "8-K12B", ""),
    ],
)
def test_each_stop_reader_reports_the_filing_it_leaves_out_and_reads_the_rest(read, form, items):
    good, bad = (form, "2026-06-03", items), (form, "soon", items)
    tally, skips = _reporter()
    both = read(_doc(good, bad), skips)
    assert both == read(_doc(good, bad)) and both  # the same answer with and without a tally
    assert [(s.accession, s.form) for s in tally] == [("0000000001-26-000001", form)]


def test_a_successors_undated_periodic_report_is_reported():
    tally, skips = _reporter()
    succession_context(_doc(("8-K12B", "2026-06-03", ""), ("10-K", "", "")), skips=skips)
    assert [s.form for s in tally] == ["10-K"]


def test_filed_dates_leaves_out_and_reports_a_form_4_with_no_date():
    tally, skips = _reporter()
    rows = [{"accession": "A", "filed": "2026-06-03"}, {"accession": "B", "filed": ""}]
    assert filed_dates(rows, skips) == {"A": date(2026, 6, 3)}
    assert [(s.accession, s.form) for s in tally] == [("B", "4")]
