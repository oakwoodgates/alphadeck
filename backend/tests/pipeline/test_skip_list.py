"""Admin's read of the skipped filings (``pipeline/skip_list.py``) over hand-built and diff-built artifacts. Pure."""

from __future__ import annotations

import uuid
from datetime import date

from pipeline import skip_list
from pipeline.ingest_skips import diff_skips
from skips.kinds import FORM4_OTHER_ISSUER, FORM4_UNPARSEABLE, SCHEDULE13_IDENTITY
from skips.tally import Skip

_SID_A, _SID_B = uuid.uuid4(), uuid.uuid4()


def _doc(diff, **over) -> dict:
    return {
        "status": "finished",
        "mode": "live",
        "asof": "2099-01-02",
        "started_at": "2099-01-03T03:30:00+00:00",
        **diff.payload(),
        **over,
    }


def _night() -> dict:
    skips = [
        Skip(FORM4_UNPARSEABLE, "A-3", _SID_A, "AAA", "bad xml", form="4", filed=date(2026, 3, 1)),
        Skip(FORM4_UNPARSEABLE, "A-1", _SID_B, "BBB", "404", form="4/A", filed=date(2026, 1, 5)),
        Skip(FORM4_UNPARSEABLE, "A-2", _SID_A, "AAA", "bad xml", form="4"),
        Skip(FORM4_OTHER_ISSUER, "O-1", _SID_A, "AAA", "owner", form="4", other_cik="0000000009"),
    ]
    prev = {FORM4_UNPARSEABLE: {"A-1", "A-2"}, FORM4_OTHER_ISSUER: {"O-1"}}
    return _doc(diff_skips(skips, prev, evaluated=True))


def test_the_newest_finished_live_evaluated_pass_is_read():
    night = _night()
    nolive = {**night, "mode": "cache"}
    running = {**night, "status": "running"}
    unevaluated = {**night, "ingest_skips_evaluated": False}
    assert skip_list.newest_skip_pass([running, nolive, unevaluated, night]) is night
    assert skip_list.newest_skip_pass([]) is None


def test_a_pass_that_skipped_theses_reads_partial():
    """A pass that skipped a thesis, or whose ingest of one raised, holds only the others' skips: ``partial``.
    A pass that walked all reads whole; an artifact with no thesis list cannot say, so no coverage (it reads whole).
    """
    part = _night()
    part["theses"] = [{"id": "t1", "skipped": None}, {"id": "t2", "skipped": "on-time"}, "junk"]
    cov = skip_list.coverage(part)
    assert (cov.covered, cov.roster, cov.partial) == (1, 2, True)
    raised = {**part, "theses": [{"id": "t1"}, {"id": "t2", "error": "ingest: boom"}]}
    assert skip_list.coverage(raised) == skip_list.Coverage(covered=1, roster=2)
    whole = {**part, "theses": [{"id": "t1", "skipped": None}, {"id": "t2"}]}
    assert skip_list.coverage(whole).partial is False
    assert skip_list.coverage(_night()) is None and skip_list.coverage(None) is None


def test_one_line_per_kind_standing_and_new_losses_first():
    lines = {k.spec.key: k for k in skip_list.kind_lines(_night())}
    f4 = lines[FORM4_UNPARSEABLE]
    assert (f4.total, f4.new, f4.rows_recorded) == (3, 1, True)
    other = lines[FORM4_OTHER_ISSUER]
    assert (other.total, other.new) == (1, 0)
    assert lines[SCHEDULE13_IDENTITY].total == 0
    keys = [k.spec.key for k in skip_list.kind_lines(_night())]
    assert keys.index(FORM4_UNPARSEABLE) < keys.index(FORM4_OTHER_ISSUER)


def test_an_artifact_from_before_the_list_reads_counts_and_no_rows():
    """An older pass kept the counts (``new`` as a list) and no rows: every line says the list is not
    recorded, the page is empty, and nothing raises."""
    old = {
        "status": "finished",
        "mode": "live",
        "asof": "2099-01-01",
        "ingest_skips_evaluated": True,
        "ingest_skips": {
            FORM4_UNPARSEABLE: {"total": 5, "known": 4, "new": [{"accession": "X"}]},
            FORM4_OTHER_ISSUER: {"total": 9, "known": 9, "new": [], "accessions": ["Y"]},
        },
    }
    lines = {k.spec.key: k for k in skip_list.kind_lines(old)}
    assert (lines[FORM4_UNPARSEABLE].total, lines[FORM4_UNPARSEABLE].new) == (5, 1)
    assert not any(k.rows_recorded for k in lines.values())
    assert skip_list.kind_rows(old, FORM4_UNPARSEABLE) == []
    assert skip_list.dropped_rows(old, FORM4_UNPARSEABLE) == 0
    assert [k.total for k in skip_list.kind_lines(None)] == [0] * 21


def test_a_correct_kind_keeps_no_reason_and_names_the_other_company():
    (row,) = skip_list.to_rows(skip_list.kind_rows(_night(), FORM4_OTHER_ISSUER), {})
    assert row.reason is None and row.other_cik == "0000000009"


def _rows():
    raw = skip_list.kind_rows(_night(), FORM4_UNPARSEABLE)
    return skip_list.to_rows(raw, {str(_SID_A): "0000000001", str(_SID_B): "0000000002"})


def _q(**kw):
    return [r.accession for r in skip_list.query_rows(_rows(), skip_list.RowQuery(**kw)).rows]


def test_sort_on_every_column_both_ways_blank_last():
    assert _q(sort="filed", desc=True) == ["A-3", "A-1", "A-2"]  # no date sorts last
    assert _q(sort="filed", desc=False) == ["A-1", "A-3", "A-2"]
    assert _q(sort="company", desc=False) == ["A-2", "A-3", "A-1"]
    assert _q(sort="cik", desc=True) == ["A-1", "A-3", "A-2"]
    assert _q(sort="new", desc=True)[0] == "A-3"  # the one new filing
    for sort in skip_list.SORTS:
        assert sorted(_q(sort=sort)) == ["A-1", "A-2", "A-3"]
    assert _q(sort="nonsense") == _q(sort="filed")


def test_filter_by_company_form_date_range_and_new():
    assert _q(q="bbb") == ["A-1"]
    assert _q(q="0000000001") == ["A-3", "A-2"]
    assert _q(q="a-2") == ["A-2"]
    assert _q(form="4/A") == ["A-1"]
    assert _q(since=date(2026, 2, 1)) == ["A-3"]
    assert _q(until=date(2026, 2, 1)) == ["A-1"]
    assert _q(new_only=True) == ["A-3"]
    page = skip_list.query_rows(_rows(), skip_list.RowQuery(form="4"))
    assert page.matched == 2 and page.forms == ["4", "4/A"]


def test_paging():
    assert _q(page_size=2, page=1) == ["A-3", "A-1"]
    assert _q(page_size=2, page=2) == ["A-2"]
    assert _q(page_size=2, page=9) == []


def test_a_malformed_row_is_counted_never_raised():
    doc = _night()
    doc["ingest_skip_rows"][FORM4_UNPARSEABLE].append(["too", "short"])
    doc["ingest_skip_rows"][FORM4_UNPARSEABLE].append("not a row")
    assert len(skip_list.kind_rows(doc, FORM4_UNPARSEABLE)) == 3
    assert skip_list.dropped_rows(doc, FORM4_UNPARSEABLE) == 2


def test_the_nightly_issues_line_is_a_new_loss_only():
    (line,) = skip_list.new_loss_lines([_night()])
    assert (line.spec.key, line.new) == (FORM4_UNPARSEABLE, 1)
    quiet = _doc(
        diff_skips(
            [Skip(FORM4_OTHER_ISSUER, "O-2", _SID_A, "AAA", "owner")],
            {FORM4_OTHER_ISSUER: set()},
            evaluated=True,
        )
    )
    assert skip_list.new_loss_lines([quiet]) == []  # a new correct skip stays quiet
