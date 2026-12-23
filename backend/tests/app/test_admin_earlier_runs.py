"""A job's newest run record is damaged: the screen that shows the run says it is an earlier one.

Each record is written by its real writer or damaged on disk. Tickers and names are made up.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from app.routers import admin as admin_mod
from pipeline import edition_run_log, extraction_run_log, populate_master
from skips.kinds import RUN_FILE_UNREAD
from tests.app.test_admin_unread_parts import _AT, _closes, _edit, _night, _status

_BAD = "20270101T030000Z.json"


def _damage(folder, name: str = _BAD) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text("{damaged", encoding="utf-8")


def _put(folder, name: str, doc: dict) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text(json.dumps(doc), encoding="utf-8")


def _editions(folder) -> None:
    edition_run_log.write_edition_run(
        {
            "kind": edition_run_log.KIND,
            "mode": "apply",
            "started_at": _AT.isoformat(),
            "admin_line": "x",
        },
        base_dir=folder,
    )


def _extraction(folder) -> None:
    extraction_run_log.write_extraction_run(
        {
            "kind": extraction_run_log.KIND,
            "run_kind": "backfill",
            "started_at": _AT.isoformat(),
            "admin_line": "x",
        },
        base_dir=folder,
    )


def _master(folder, status: str = "finished", at: datetime = _AT) -> None:
    populate_master._write_artifact(
        {
            "kind": populate_master.PASS_KIND,
            "mode": populate_master.MODE_APPLY,
            "status": status,
            "started_at": at.isoformat(),
            "admin_line": "x",
        },
        folder,
    )


@pytest.mark.parametrize(
    ("part", "home", "write"),
    [
        ("editions_nightly", "edition_runs_dir", _editions),
        ("platform_extraction", "extraction_runs_dir", _extraction),
        ("master_refresh", "master_runs_dir", _master),
    ],
)
def test_a_jobs_line_counts_the_newer_records_and_none_readable_is_not_never_run(
    client, db, cron_runs_dir, request, part, home, write
):
    folder = request.getfixturevalue(home)
    _damage(folder)
    body = _status(client)
    assert body[part] is None and body["unread"] == [part]
    write(folder)
    body = _status(client)
    assert (body[part]["line"], body[part]["newer_unreadable"]) == ("x", 1)
    assert body[part]["unsaved_at"] is None and body["unread"] == []
    (folder / _BAD).unlink()
    _damage(folder, "20260101T030000Z.json")  # older than the run shown: it hides nothing
    assert _status(client)[part]["newer_unreadable"] == 0


def test_the_conflict_list_counts_its_own_older_run(client, db, cron_runs_dir, master_runs_dir):
    """The newest run failed and reads; the finished one the conflicts would come from does not."""
    _master(master_runs_dir)
    _damage(master_runs_dir, "20260725T030000Z.json")
    _master(master_runs_dir, status="failed", at=_AT + timedelta(days=9))
    mr = _status(client)["master_refresh"]
    assert (mr["newer_unreadable"], mr["conflicts_newer_unreadable"]) == (0, 1)


def test_an_unsaved_run_is_dated_on_its_line(
    client, db, cron_runs_dir, edition_runs_dir, monkeypatch
):
    _editions(edition_runs_dir)
    at = datetime(2027, 1, 1, tzinfo=timezone.utc)
    monkeypatch.setattr(admin_mod, "unsaved_at", lambda conn, job, **_: at)
    assert _status(client)["editions_nightly"]["unsaved_at"].startswith("2027-01-01T00:00:00")


# --- the nightly run's own records ---


def test_a_damaged_newest_nightly_record_is_an_alarm_and_the_older_run_is_not_the_latest(
    client, db, cron_runs_dir
):
    _night()
    assert _status(client)["runs_unreadable"] == 0
    _damage(cron_runs_dir)
    body = _status(client)
    assert body["runs_unreadable"] == 1 and body["last_run"]["asof"] == "2026-07-20"
    assert body["cron"]["status"] == "unhealthy"
    (alarm,) = [a for a in body["cron"]["alarms"] if "could not be read" in a]
    assert "the last run shown (asof 2026-07-20) is the one before" in alarm
    assert client.get("/admin/runs").json()["unreadable"] == 1
    issues = client.get("/admin/issues").json()
    assert [i for i in issues["open"] if i["kind"] == "cron_health"]


def test_only_damaged_nightly_records_is_never_never_ran(client, db, cron_runs_dir):
    assert _status(client)["cron"]["status"] == "never_ran"
    _damage(cron_runs_dir)
    body = _status(client)
    assert body["cron"]["status"] == "unhealthy" and body["last_run"] is None
    assert "no finished run on record can be" in body["cron"]["detail"]


@pytest.mark.parametrize("change", [{"asof": "junk"}, {"status": "running", "asof": "junk"}])
def test_a_record_that_opens_but_does_not_read_counts_too(client, db, cron_runs_dir, change):
    _night()
    path = _night()  # the same instant: one file
    _put(cron_runs_dir, _BAD, {**json.loads(path.read_text(encoding="utf-8")), **change})
    body = _status(client)
    assert body["runs_unreadable"] == 1 and body["last_run"]["asof"] == "2026-07-20"


def test_a_pass_in_flight_is_not_unreadable(client, db, cron_runs_dir):
    path = _night()
    doc = json.loads(path.read_text(encoding="utf-8"))
    _put(cron_runs_dir, _BAD, {**doc, "status": "running", "asof": "2026-07-21"})
    assert _status(client)["runs_unreadable"] == 0
    assert client.get("/admin/runs").json()["unreadable"] == 0


def test_a_panel_from_an_older_pass_says_so_and_none_readable_is_named(client, db, cron_runs_dir):
    blocks = {
        "split_evaluated": True,
        "split_defects": [],
        "split_settled": [],
        "missing_closes": _closes(),
    }
    path = _night(**blocks)
    good = json.loads(path.read_text(encoding="utf-8"))
    _put(cron_runs_dir, _BAD, {**good, "asof": "junk"})
    body = _status(client)
    for part in ("split_defects", "missing_closes"):
        assert (body[part]["asof"], body[part]["newer_unreadable"]) == ("2026-07-20", 1)
    _edit(path, lambda doc: doc.update(asof="junk"))
    body = _status(client)
    assert {"split_defects", "missing_closes"} <= set(body["unread"])
    assert body["split_defects"] is None and body["missing_closes"] is None


# --- Onboarding, the scheduled steps, the list ---


def test_onboarding_says_its_last_run_is_an_earlier_one(client, db, onboard_runs_dir):
    good = {"started_at": _AT.isoformat(), "status": "finished", "counts": {"done": 1}}
    _put(onboard_runs_dir, "20260721T023000Z.json", good)
    _damage(onboard_runs_dir)
    out = client.get("/admin/onboarding").json()
    assert out["last_run"]["status"] == "finished" and out["runs_unreadable"] == 1
    _put(onboard_runs_dir, _BAD, {**good, "started_at": "junk"})  # it opens, and does not read
    out = client.get("/admin/onboarding").json()
    assert out["last_run"] is None and out["runs_unreadable"] == 1


def test_a_damaged_step_file_is_an_open_issue(client, db, cron_runs_dir, cron_steps_dir):
    _edit(_night(), lambda doc: doc.update(run_kind="cron"))  # this stack has a scheduler
    _damage(cron_steps_dir, "nightly.json")
    (item,) = [i for i in client.get("/admin/issues").json()["open"] if i["kind"] == "step_unread"]
    assert (item["area"], item["subject"]) == ("jobs", "nightly")


def test_the_list_holds_every_jobs_damaged_record_sorted_and_filtered(
    client, db, onboard_runs_dir, master_runs_dir, term_mention_runs_dir
):
    _damage(onboard_runs_dir)
    _damage(master_runs_dir, "20270103T030000Z.json")
    _damage(term_mention_runs_dir, "20270102T030000Z-0000000a.json")
    (line,) = [
        k for k in client.get("/admin/skips").json()["kinds"] if k["kind"] == RUN_FILE_UNREAD
    ]
    assert (line["source"], line["total"], line["new"]) == ("runs", 3, 0)

    def jobs(query: str) -> list[str]:
        r = client.get(f"/admin/skips/{RUN_FILE_UNREAD}?{query}")
        assert r.status_code == 200, r.text
        return [x["name"] for x in r.json()["rows"]]

    assert jobs("sort=last_found&dir=asc") == [
        "Onboarding job",
        "Term-mentions count",
        "Company-list refresh",
    ]
    assert jobs("sort=name&dir=asc")[0] == "Company-list refresh"
    assert jobs("q=onboard_runs") == ["Onboarding job"]
