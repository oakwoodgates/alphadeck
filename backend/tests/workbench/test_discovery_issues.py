"""Which discovery run is degraded, and what its issue-log message may say (``workbench/discovery_issues.py``).

Pure: the two run reports in, count phrases out. The privacy rule is pinned on the message: a marker string in every
term list, sweep line and name the reports can carry never reaches it. The end-to-end proof through the real routes,
the real writer and ``GET /admin/issues`` is ``tests/app/test_discovery_issues_api.py``.
"""

from __future__ import annotations

import uuid

from app.schemas_api import DraftCoverageOut, DraftReportOut
from db import ops_issue
from ingest.edgar.fulltext import DiscoveryDegraded
from workbench import discovery_issues as di
from workbench.discovery_v2 import MultiNetRunReport

MARKER = "QxPrivateMarker9"


def _clean_chain() -> DraftReportOut:
    return DraftReportOut(
        coverage=DraftCoverageOut(pages_ok=12, pages_attempted=12, failed_terms=[]),
        capped_terms=[],
        empty_terms=[f"{MARKER} empty"],  # an empty term is an answer, not a gap
        tail_sweep="ran",
        narration_needed=4,
        narration_filled=4,
    )


def _degraded_chain() -> DraftReportOut:
    return DraftReportOut(
        coverage=DraftCoverageOut(
            pages_ok=9, pages_attempted=12, failed_terms=[f"{MARKER} a", f"{MARKER} b"]
        ),
        capped_terms=[f"{MARKER} capped"],
        empty_terms=[],
        tail_sweep="truncated",
        narration_needed=10,
        narration_filled=7,
        organize_truncated=True,
    )


def test_a_clean_chain_draft_has_no_gap_and_reports_nothing(ops_issue_sink):
    assert di.chain_draft_gaps(_clean_chain()) == []
    di.report_degraded(di.CHAIN_DRAFT, uuid.uuid4(), _clean_chain())
    assert ops_issue_sink.reports == []


def test_a_skipped_sweep_is_a_chosen_state_not_a_gap():
    r = _clean_chain().model_copy(update={"tail_sweep": "skipped", "scope": "seeds_only"})
    assert di.chain_draft_gaps(r) == []


def test_a_degraded_chain_draft_counts_every_gap_and_names_no_term(ops_issue_sink):
    uid = uuid.uuid4()
    gaps = di.chain_draft_gaps(_degraded_chain())
    assert gaps == [
        "3 of 12 search pages failed",
        "across 2 terms",
        "1 term hit the search cap",
        "tail sweep cut off",
        "thesis-fit lines 7 of 10 (a model batch failed or was cut off)",
        "organize call cut off",
    ]
    di.report_degraded(di.CHAIN_DRAFT, uid, _degraded_chain())
    [rep] = ops_issue_sink.reports
    assert rep.kind == "discovery_degraded" and rep.area == "discovery"
    assert rep.user_id == uid and rep.subject == di.CHAIN_DRAFT
    assert MARKER not in repr(rep)


def test_a_build_studio_run_counts_its_own_gaps():
    r = MultiNetRunReport(
        efts_pages_ok=5,
        efts_pages_attempted=5,
        efts_failed_terms=[],
        capped_terms=[MARKER, f"{MARKER}2"],
        tail_sweep_status="busy",
        tail_unparsed_count=3,
        tail_unparsed_lines=[f"- {MARKER} Corp (ZZZ)"],
        grounding_attempted=8,
        grounded_count=6,
    )
    gaps = di.build_studio_gaps(r)
    assert gaps == [
        "2 terms hit the search cap",
        "tail sweep did not run (another run held it)",
        "3 sweep lines not read",
        "grounding 6 of 8 (a model batch failed or was cut off)",
    ]
    assert MARKER not in " ".join(gaps)
    assert di.build_studio_gaps(MultiNetRunReport()) == []  # the defaults are a clean run


def test_a_failed_page_term_with_whole_page_counts_is_still_a_gap():
    r = MultiNetRunReport(efts_pages_ok=4, efts_pages_attempted=4, efts_failed_terms=[MARKER])
    assert di.build_studio_gaps(r) == ["1 term with a failed search page"]


def test_a_run_that_failed_on_too_many_pages_is_its_own_kind(ops_issue_sink):
    uid = uuid.uuid4()
    di.report_failed(di.BUILD_STUDIO, uid, DiscoveryDegraded(7, 10))
    di.report_failed(di.BUILD_STUDIO, uid, RuntimeError(MARKER))  # any other failure: nothing
    [rep] = ops_issue_sink.reports
    assert rep.kind == "discovery_failed" and rep.subject == di.BUILD_STUDIO
    assert rep.message == "7 of 10 search pages failed after the retry"


def test_an_unknown_run_name_is_never_written(ops_issue_sink):
    di.report_degraded(f"{MARKER} card", uuid.uuid4(), _degraded_chain())
    assert ops_issue_sink.reports == []


def test_the_registry_declares_the_two_discovery_kinds_workspace_sourced():
    for kind in ("discovery_degraded", "discovery_failed"):
        spec = ops_issue.KINDS[kind]
        assert spec.area == "discovery" and spec.workspace_sourced
        assert spec.subjects == di.RUNS
    # a subject outside the fixed run names is dropped by the writer itself
    rep = ops_issue._build(
        "discovery_degraded",
        user_id=None,
        security_id=uuid.uuid4(),
        subject=f"{MARKER} card",
        message="x",
        dedupe_key=None,
    )
    assert rep is not None and rep.subject is None and rep.security_id is None


def test_a_fault_reading_the_gaps_reports_nothing_and_never_raises(ops_issue_sink, monkeypatch):
    def boom(report):
        raise RuntimeError("unreadable report")

    monkeypatch.setattr(di, "chain_draft_gaps", boom)
    monkeypatch.setattr(di, "build_studio_gaps", boom)
    di.report_degraded(di.CHAIN_DRAFT, uuid.uuid4(), _degraded_chain())
    di.report_degraded(di.BUILD_STUDIO, uuid.uuid4(), MultiNetRunReport(efts_pages_attempted=3))
    assert ops_issue_sink.reports == []
