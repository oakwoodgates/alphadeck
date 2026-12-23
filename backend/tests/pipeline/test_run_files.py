"""The jobs' run files (``pipeline/run_files.py``): a file that cannot be read is named beside the older run the
reader answers with, and one that cannot be written is counted in the issue log. Files only, but for ``unsaved_at``.
"""

from __future__ import annotations

import json
import os
import uuid
from datetime import date, datetime, timedelta, timezone

import pytest

from db import ops_issue
from pipeline import (
    cron_run_log,
    cron_steps,
    edition_run_log,
    extraction_run_log,
    hidden_runs,
    nightly_issues,
    onboarding,
    populate_master,
    run_files,
    split_unplaced,
    term_mentions,
)
from pipeline.run_files import NoReadableRun, UnreadFile

_AT = datetime(2026, 11, 14, 3, 0, tzinfo=timezone.utc)
_T1, _T2 = (
    "00000000-0000-4000-8000-00000000000a",
    "00000000-0000-4000-8000-00000000000b",
)


def _put(folder, name, doc) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text(doc if isinstance(doc, str) else json.dumps(doc), encoding="utf-8")


def test_newest_first_names_each_file_it_passes_over_and_stops_when_the_caller_does(tmp_path):
    _put(tmp_path, "20261111T030000Z.json", "{damaged, and older than the run taken")
    _put(tmp_path, "20261112T030000Z.json", {"n": 1})
    _put(tmp_path, "20261113T030000Z.json", "[]")
    _put(tmp_path, "20261114T030000Z.json", {"n": 2})
    _put(tmp_path, "20261115T030000Z.json", "{damaged")
    _put(tmp_path, ".20261116T030000Z.json", "{a dot file is no run")
    unread: list[UnreadFile] = []
    docs = run_files.newest_first(tmp_path, unread)
    assert next(docs) == {"n": 2}
    assert unread == [("20261115T030000Z.json", 0)]
    assert next(docs) == {"n": 1}
    assert unread[1:] == [("20261113T030000Z.json", 1)]


def test_no_folder_is_no_run_and_a_folder_that_will_not_open_is_unread(tmp_path, monkeypatch):
    unread: list[UnreadFile] = []
    assert list(run_files.newest_first(tmp_path / "absent", unread)) == [] and unread == []

    def denied(_):
        raise PermissionError("denied")

    monkeypatch.setattr(os, "listdir", denied)
    assert list(run_files.newest_first(tmp_path / "runs", unread)) == []
    assert unread == [("runs/", 0)] and unread[0].started_on is None


def test_a_job_with_only_unreadable_files_has_not_never_run():
    assert run_files.readable(None, []) is None
    assert run_files.readable({"a": 1}, [UnreadFile("x.json")]) == {"a": 1}
    with pytest.raises(NoReadableRun):
        run_files.readable(None, [UnreadFile("x.json")])


@pytest.mark.parametrize(
    ("write", "job"),
    [
        (
            lambda d: extraction_run_log.write_extraction_run(
                {"started_at": _AT.isoformat()}, base_dir=d
            ),
            extraction_run_log.JOB,
        ),
        (
            lambda d: edition_run_log.write_edition_run(
                {"kind": edition_run_log.KIND, "started_at": _AT.isoformat()}, base_dir=d
            ),
            edition_run_log.JOB,
        ),
        (
            lambda d: edition_run_log.write_edition_run(
                {"kind": "editions_cut", "started_at": _AT.isoformat()}, base_dir=d
            ),
            edition_run_log.JOB_CUT,
        ),
        (
            lambda d: populate_master._write_artifact({"started_at": _AT.isoformat()}, d),
            populate_master.JOB,
        ),
        (
            lambda d: term_mentions._write_artifact(
                {"started_at": _AT.isoformat(), "tenant_id": _T1}, d
            ),
            term_mentions.JOB,
        ),
        (
            lambda d: onboarding._artifact(
                onboarding.BatchOutcome(run_kind="cron", started_at=_AT), "finished", d
            ),
            onboarding.JOB,
        ),
    ],
)
def test_a_run_file_that_cannot_be_written_is_reported_and_never_raises(
    tmp_path, ops_issue_sink, write, job
):
    blocker = tmp_path / "a-file"
    blocker.write_text("x", encoding="utf-8")
    assert write(blocker / "runs") is None
    (rep,) = ops_issue_sink.reports
    assert (rep.kind, rep.subject) == (run_files.NOT_SAVED, job)
    assert "a-file" not in rep.message  # the error's class, never its text
    assert write(tmp_path / "runs") is not None and len(ops_issue_sink.reports) == 1


@pytest.mark.ops_issue_db
def test_unsaved_at_is_the_last_failed_save_since_the_run_shown(db, tmp_path):
    blocker = tmp_path / "a-file"
    blocker.write_text("x", encoding="utf-8")
    assert run_files.unsaved_at(db, "Some job", shown=None) is None
    run_files.save(blocker / "runs", lambda: "x.json", {}, job="Some job", scope="0000000a")
    assert ops_issue.flush(10)
    now = datetime.now(timezone.utc)
    older = {"started_at": (now - timedelta(hours=2)).isoformat()}
    newer = {"started_at": older["started_at"], "finished_at": (now + timedelta(1)).isoformat()}

    def at(shown, scope="0000000a"):
        return run_files.unsaved_at(db, "Some job", shown=shown, scope=scope)

    assert at(older) is not None and at(None) is not None
    assert at(newer) is None  # a later run saved its own
    assert at(older, scope="0000000b") is None  # another workspace's run


def test_an_editions_batch_names_its_own_damaged_file_and_never_an_older_one(tmp_path):
    def doc(at: datetime, tenant: str) -> dict:
        return {
            "kind": edition_run_log.KIND,
            "mode": edition_run_log.MODE_APPLY,
            "started_at": at.isoformat(),
            "tenant_id": tenant,
            "batch_id": _AT.isoformat(),
        }

    _put(tmp_path, "20261113T030000Z-0000000a.json", "{the night before")
    _put(tmp_path, "20261114T030000Z-0000000a.json", "{this batch")
    edition_run_log.write_edition_run(doc(_AT + timedelta(minutes=1), _T2), base_dir=tmp_path)
    unread: list[UnreadFile] = []
    assert edition_run_log.latest_edition_run(base_dir=tmp_path, unread=unread)
    assert [f.name for f in unread] == ["20261114T030000Z-0000000a.json"]


def _count_run(at: datetime, tenant: str, folder) -> None:
    doc = {
        "kind": term_mentions.PASS_KIND,
        "mode": term_mentions.MODE_APPLY,
        "started_at": at.isoformat(),
        "tenant_id": tenant,
    }
    assert term_mentions._write_artifact(doc, folder) is not None


def test_a_workspaces_damaged_count_file_is_never_told_to_another(tmp_path):
    _count_run(_AT, _T1, tmp_path)
    _count_run(_AT, _T2, tmp_path)
    _put(tmp_path, "20261121T030000Z-0000000a.json", "{damaged")

    def unread_for(tenant) -> list[str]:
        out: list[UnreadFile] = []
        assert term_mentions.latest_run(runs_dir=tmp_path, tenant_id=tenant, unread=out)
        return [f.name for f in out]

    assert unread_for(_T1) == ["20261121T030000Z-0000000a.json"] and unread_for(_T2) == []
    # another workspace's later run does not clear it; its own does
    _count_run(_AT + timedelta(days=14), _T2, tmp_path)
    assert [f.name for f in term_mentions.hidden_runs(tmp_path)] == [
        "20261121T030000Z-0000000a.json"
    ]
    _count_run(_AT + timedelta(days=14), _T1, tmp_path)
    assert term_mentions.hidden_runs(tmp_path) == []


def test_hidden_runs_reads_every_job_and_a_good_run_clears_it(tmp_path, monkeypatch):
    homes = {
        "editions": (edition_run_log, "EDITION_RUNS_DIR"),
        "extraction": (extraction_run_log, "EXTRACTION_RUNS_DIR"),
        "master": (populate_master, "DEFAULT_RUNS_DIR"),
        "onboard": (onboarding, "_DEFAULT_RUNS_DIR"),
        "terms": (term_mentions, "DEFAULT_RUNS_DIR"),
    }
    for name, (module, attr) in homes.items():
        monkeypatch.setattr(module, attr, tmp_path / name)
        _put(tmp_path / name, "20261114T030000Z.json", "{damaged")
    got = hidden_runs.hidden_runs()
    assert [h.path for h in got] == [f"{n}/20261114T030000Z.json" for n in homes]
    assert {h.file.started_on for h in got} == {date(2026, 11, 14)} and len(
        {h.job for h in got}
    ) == 5
    _put(tmp_path / "onboard", "20261115T030000Z.json", {"status": "finished"})
    assert "onboard/20261114T030000Z.json" not in {h.path for h in hidden_runs.hidden_runs()}


def test_the_shared_history_view_names_the_damaged_files_it_walks_past(tmp_path):
    _put(tmp_path, "20261113T030000Z.json", {"n": 1})
    _put(tmp_path, "20261114T030000Z.json", "{damaged")
    logs = cron_run_log.RunLogs(base_dir=tmp_path)
    assert list(logs) == [{"n": 1}] and logs.unread == [("20261114T030000Z.json", 0)]


def test_read_steps_names_a_damaged_step_and_one_whose_unknown_time_nothing_else_would_show(
    tmp_path,
):
    _put(tmp_path, "nightly.json", "{damaged")
    never_stale = next(s for s, c in cron_steps.CADENCE.items() if c == "on_failure")
    aged = next(s for s, c in cron_steps.CADENCE.items() if c not in ("on_failure", "boot", None))
    for step in (never_stale, aged):
        _put(tmp_path, f"{step}.json", {"step": step, "rc": 0, "at": "junk", "state": "ran"})
    unread: list[str] = []
    steps = cron_steps.read_steps(tmp_path, unread)
    assert {s.step for s in steps} == {never_stale, aged}
    assert sorted(unread) == sorted(["nightly", never_stale])


def test_a_damaged_non_session_record_is_not_no_record(tmp_path):
    path = tmp_path / "non_session.json"
    unread: list[str] = []
    assert nightly_issues.read_non_session(path, unread=unread) == [] and unread == []
    _put(tmp_path, path.name, "{damaged")
    assert nightly_issues.read_non_session(path, unread=unread) == []
    _put(tmp_path, path.name, {"entries": "junk"})
    assert nightly_issues.read_non_session(path, unread=unread) == []
    assert unread == [path.name] * 2
    assert nightly_issues.recent_non_session([{"asof": "junk"}], now=_AT, unread=unread) is None
    assert len(unread) == 3


def test_a_live_pass_with_no_readable_start_is_judged_as_past_its_timeout():
    doc = {"asof": "2026-11-13", "started_at": "junk", "late_steps_finished": False}
    _, late = nightly_issues.passenger_issues([doc], now=_AT, timeout_s=60)
    assert late == date(2026, 11, 13)


def test_a_split_check_with_no_readable_date_is_named_unreadable(tmp_path):
    good = {"kind": split_unplaced.KIND, "asof": "2026-11-13"}
    _put(tmp_path, "20261113T030000Z.json", good)
    _put(tmp_path, "20261114T030000Z.json", {**good, "asof": "junk"})
    unreadable: list[str] = []
    split_unplaced._newest(tmp_path, split_unplaced._check_rows, unreadable)
    assert unreadable == [f"{tmp_path.name}/20261114T030000Z.json"]


def test_the_onboarding_status_line_never_says_no_run_when_the_file_is_damaged(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(extraction_run_log, "EXTRACTION_RUNS_DIR", tmp_path)
    assert "no extraction run yet" in onboarding._extraction_status_line()
    _put(tmp_path, "20261114T030000Z.json", "{damaged")
    line = onboarding._extraction_status_line()
    assert "no readable extraction run yet" in line and "1 newer run file(s) could not be" in line


def test_the_file_names_are_the_ones_every_stack_already_holds(tmp_path):
    out = onboarding.BatchOutcome(run_kind="cron", started_at=_AT)
    doc = {"started_at": _AT.isoformat()}
    assert onboarding._artifact(out, "finished", tmp_path).name == "20261114T030000Z.json"
    assert populate_master._write_artifact(doc, tmp_path).name == "20261114T030000Z.json"
    tenant = str(uuid.UUID(_T1))
    assert (
        term_mentions._write_artifact({**doc, "tenant_id": tenant}, tmp_path).name
        == "20261114T030000Z-0000000a.json"
    )
