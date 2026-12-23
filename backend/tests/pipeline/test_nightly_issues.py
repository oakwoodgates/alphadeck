"""``pipeline/nightly_issues.py``'s non-session record: ``pipeline.daily`` exit 4 keeps the fact beside the run
artifacts (newest few, the argv shape), fail-open so the exit code never changes, and no artifact reader sees it.
Direct-input: the CLI with the pass stubbed (``test_killed_runs._cli``), no database."""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone

import pytest

from pipeline import cron_run_log, daily, nightly_issues
from tests.pipeline.test_killed_runs import _SAT_NOON, _cli


@pytest.mark.parametrize(
    "argv,shape",
    [
        (["--run-kind", "cron", "--late-ok", "--asof", "2026-10-17"], "scheduled"),
        (["--run-kind", "cron", "--catch-up", "--asof", "2026-10-17"], "catch-up"),
        (
            ["--run-kind", "cron", "--catch-up", "--retry-partial", "--asof", "2026-10-17"],
            "retry",
        ),
    ],
)
def test_exit_4_keeps_the_fact_beside_the_artifacts(monkeypatch, argv, shape):
    monkeypatch.setattr(daily, "market_today", lambda: _SAT_NOON.date())
    _cli(monkeypatch, _SAT_NOON)
    with pytest.raises(SystemExit) as exc:
        daily.main(argv)
    assert exc.value.code == daily.EXIT_NOT_A_SESSION
    (row,) = nightly_issues.read_non_session()
    assert row["asof"] == "2026-10-17" and row["shape"] == shape and row["why"] == "a weekend"
    assert row["run_kind"] == "cron"
    path = nightly_issues.non_session_path()
    assert path.parent == cron_run_log._DEFAULT_CRON_RUNS.parent
    assert cron_run_log.list_run_logs() == []  # no artifact reader sees it


def test_a_write_error_never_changes_the_exit_code(monkeypatch, tmp_path, ops_issue_sink):
    monkeypatch.setattr(daily, "market_today", lambda: _SAT_NOON.date())
    _cli(monkeypatch, _SAT_NOON)
    blocked = tmp_path / "blocked"
    blocked.write_text("a file where the directory should be", encoding="utf-8")
    monkeypatch.setattr(nightly_issues, "non_session_path", lambda: blocked / "ns.json")
    with pytest.raises(SystemExit) as exc:
        daily.main(["--run-kind", "cron", "--late-ok", "--asof", "2026-10-17"])
    assert exc.value.code == daily.EXIT_NOT_A_SESSION
    assert nightly_issues.read_non_session() == []
    (rep,) = ops_issue_sink.reports
    assert (rep.kind, rep.subject) == ("run_record_not_saved", "non_session")


def test_it_keeps_the_newest_few_newest_first(tmp_path):
    path = tmp_path / "ns.json"
    start = datetime(2026, 10, 1, tzinfo=timezone.utc)
    for i in range(nightly_issues.NON_SESSION_KEEP + 3):
        nightly_issues.record_non_session(
            date(2026, 10, 1) + timedelta(days=i),
            shape="scheduled",
            why="a weekend",
            now=start + timedelta(days=i),
            path=path,
        )
    rows = nightly_issues.read_non_session(path)
    assert len(rows) == nightly_issues.NON_SESSION_KEEP
    assert rows[0]["asof"] == "2026-10-08" and rows[-1]["asof"] == "2026-10-04"


def test_the_recent_entry_reads_for_seven_days_and_a_bad_one_reads_none():
    now = datetime(2026, 10, 20, tzinfo=timezone.utc)
    row = {"asof": "2026-10-17", "at": (now - timedelta(days=3)).isoformat(), "shape": "retry"}
    got = nightly_issues.recent_non_session([row], now=now)
    assert got is not None and got.asof == date(2026, 10, 17) and got.shape == "retry"
    old = {**row, "at": (now - timedelta(days=8)).isoformat()}
    assert nightly_issues.recent_non_session([old], now=now) is None
    assert nightly_issues.recent_non_session([{"asof": "x"}], now=now) is None
    assert nightly_issues.recent_non_session([], now=now) is None


def test_an_unreadable_file_reads_none(tmp_path):
    path = tmp_path / "ns.json"
    assert nightly_issues.read_non_session(path) == []
    path.write_text(json.dumps({"entries": "nope"}), encoding="utf-8")
    assert nightly_issues.read_non_session(path) == []


def test_a_hand_typed_catch_up_is_recorded_as_manual(monkeypatch):
    monkeypatch.setattr(daily, "market_today", lambda: _SAT_NOON.date())
    _cli(monkeypatch, _SAT_NOON)
    with pytest.raises(SystemExit) as exc:
        daily.main(["--catch-up", "--asof", "2026-10-17"])
    assert exc.value.code == daily.EXIT_NOT_A_SESSION
    (row,) = nightly_issues.read_non_session()
    assert row["run_kind"] == "manual" and row["shape"] == "catch-up"
    got = nightly_issues.recent_non_session([row], now=datetime.fromisoformat(row["at"]))
    assert got is not None and got.run_kind == "manual"
