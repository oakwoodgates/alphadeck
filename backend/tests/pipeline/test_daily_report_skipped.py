"""``_report``'s closing lines read the list of catch-up-skipped theses; the per-thesis loop counts each
thesis's skipped Form 4 filings under its own name, so the last processed thesis's count never stands in for
that list. Direct-input: hand-built results, no database."""

from __future__ import annotations

import uuid

from pipeline import daily
from pipeline.ingest_thesis import NameResult


def _name(form4_skipped: int) -> NameResult:
    return NameResult(
        ticker="AAA",
        security_id=uuid.uuid4(),
        form4_appended=0,
        price_bars_appended=0,
        form4_skipped=form4_skipped,
    )


def test_last_processed_thesis_with_form4_skips_and_no_skipped_thesis_does_not_raise(capsys):
    results = [
        daily.ThesisRunResult(thesis_id=uuid.uuid4(), name="T1", recorded=True),
        daily.ThesisRunResult(
            thesis_id=uuid.uuid4(), name="T2", recorded=True, ingested=[_name(3)]
        ),
    ]
    assert daily._report(results) == 0
    out = capsys.readouterr().out
    assert "T2: +0 facts · 3 form4 skipped" in out
    assert "thesis(es) skipped" not in out
    assert "skipped (on-time)" not in out


def test_catch_up_shape_prints_the_skipped_line_and_suffix(capsys):
    results = [
        daily.ThesisRunResult(
            thesis_id=uuid.uuid4(), name="ONTIME", skipped="on-time call-of-record stands"
        ),
        daily.ThesisRunResult(
            thesis_id=uuid.uuid4(), name="T1", recorded=True, ingested=[_name(2)]
        ),
        daily.ThesisRunResult(
            thesis_id=uuid.uuid4(), name="T2", recorded=False, ingested=[_name(0)]
        ),
    ]
    daily._report(results)
    out = capsys.readouterr().out
    assert "1 thesis(es) skipped — an on-time call-of-record for the night already stands" in out
    assert ": ONTIME" in out
    assert "· 1 skipped (on-time)" in out
    assert "T1: +0 facts · 2 form4 skipped" in out


def test_catch_up_shape_with_the_last_thesis_carrying_form4_skips(capsys):
    results = [
        daily.ThesisRunResult(
            thesis_id=uuid.uuid4(), name="ONTIME", skipped="on-time call-of-record stands"
        ),
        daily.ThesisRunResult(
            thesis_id=uuid.uuid4(), name="T1", recorded=False, ingested=[_name(0)]
        ),
        daily.ThesisRunResult(
            thesis_id=uuid.uuid4(), name="T2", recorded=True, ingested=[_name(5)]
        ),
    ]
    daily._report(results)
    out = capsys.readouterr().out
    assert "1 thesis(es) skipped" in out
    assert "· 1 skipped (on-time)" in out
