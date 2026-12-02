"""Editions S5 — the Admin status's one line for the Scoreboard editions' nightly page job: the newest APPLIED
run artifact's own ``admin_line`` (a directory read, no DB), ``null`` until the job has run, a dry run never
shown, ``attention`` passed through (a real self-check mismatch or a crash)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from pipeline import edition_run_log


def _artifact(edition_runs_dir, started: datetime, *, mode="apply", line="x", attention=False):
    edition_run_log.write_edition_run(
        {
            "kind": edition_run_log.KIND,
            "mode": mode,
            "status": "done",
            "started_at": started.isoformat(),
            "finished_at": (started + timedelta(seconds=70)).isoformat(),
            "end": "2026-10-23",
            "admin_line": line,
            "attention": attention,
        },
        base_dir=edition_runs_dir,
    )


def test_the_line_is_null_until_the_job_has_run(client):
    assert client.get("/admin/status").json()["editions_nightly"] is None


def test_the_newest_applied_run_is_the_line_and_a_dry_run_never_shows(client, edition_runs_dir):
    t = datetime(2026, 10, 24, 3, 0, tzinfo=timezone.utc)
    line = "Edition 1 · page for Oct 23 added · 10 theses · self-check passed"
    _artifact(edition_runs_dir, t, line=line)
    _artifact(edition_runs_dir, t + timedelta(hours=1), mode="dry_run", line="a dry run")
    got = client.get("/admin/status").json()["editions_nightly"]
    assert got["line"] == line and got["attention"] is False and got["night"] == "2026-10-23"
    assert got["ran_at"].startswith("2026-10-24T03:01:10")


def test_attention_rides_through(client, edition_runs_dir):
    t = datetime(2026, 10, 24, 3, 0, tzinfo=timezone.utc)
    _artifact(edition_runs_dir, t, line="self-check: 1 thesis differs", attention=True)
    assert client.get("/admin/status").json()["editions_nightly"]["attention"] is True


def test_edition_run_log_separates_same_second_tenants_and_prioritizes_batch(tmp_path):
    """Multi-workspace artifacts sharing a timestamp do not overwrite each other, and ``latest_edition_run``
    surfaces attention and active-edition runs within the newest ``batch_id``."""
    t = datetime(2026, 10, 24, 3, 0, 0, tzinfo=timezone.utc)
    w1 = "11111111-1111-1111-1111-111111111111"
    w2 = "22222222-2222-2222-2222-222222222222"

    # Legacy artifact_path without tenant_id is unchanged; with tenant_id includes 8-char prefix.
    assert edition_run_log.artifact_path(tmp_path, t).name == "20261024T030000Z.json"
    assert (
        edition_run_log.artifact_path(tmp_path, t, tenant_id=w1).name
        == "20261024T030000Z-11111111.json"
    )

    batch1 = "2026-10-24T03:00:00+00:00"
    p1 = edition_run_log.write_edition_run(
        {
            "kind": edition_run_log.KIND,
            "mode": edition_run_log.MODE_APPLY,
            "status": "crashed",
            "started_at": t.isoformat(),
            "tenant_id": w1,
            "batch_id": batch1,
            "edition": None,
            "admin_line": "Editions · crashed for w1",
            "attention": True,
        },
        base_dir=tmp_path,
    )
    # An intervening editions_cut file and unreadable file must be skipped without breaking the batch scan.
    edition_run_log.write_edition_run(
        {
            "kind": "editions_cut",
            "mode": edition_run_log.MODE_APPLY,
            "started_at": (t + timedelta(seconds=1)).isoformat(),
            "tenant_id": w1,
            "cut": {"status": "no_change"},
        },
        base_dir=tmp_path,
    )
    (tmp_path / "20261024T030001Z-bad.json").write_text("{not json", encoding="utf-8")
    p2 = edition_run_log.write_edition_run(
        {
            "kind": edition_run_log.KIND,
            "mode": edition_run_log.MODE_APPLY,
            "status": "done",
            "started_at": t.isoformat(),
            "tenant_id": w2,
            "batch_id": batch1,
            "edition": {"id": "ed-2", "number": 1},
            "admin_line": "Edition 1 · quiet w2",
            "attention": False,
        },
        base_dir=tmp_path,
    )
    assert p1 is not None and p2 is not None and p1 != p2
    assert p1.exists() and p2.exists()

    # Attention from w1 beats newer-sorted quiet w2 in the same batch.
    picked = edition_run_log.latest_edition_run(base_dir=tmp_path)
    assert picked is not None and picked["tenant_id"] == w1 and picked["attention"] is True

    # A newer batch where w2 has no open edition and w1 has a real edition: w1 wins over "no open edition".
    batch2 = "2026-10-25T03:00:00+00:00"
    t2 = t + timedelta(days=1)
    edition_run_log.write_edition_run(
        {
            "kind": edition_run_log.KIND,
            "mode": edition_run_log.MODE_APPLY,
            "status": "done",
            "started_at": t2.isoformat(),
            "tenant_id": w1,
            "batch_id": batch2,
            "edition": {"id": "ed-1", "number": 1},
            "admin_line": "Edition 1 · real run",
            "attention": False,
        },
        base_dir=tmp_path,
    )
    edition_run_log.write_edition_run(
        {
            "kind": edition_run_log.KIND,
            "mode": edition_run_log.MODE_APPLY,
            "status": "done",
            "started_at": (t2 + timedelta(seconds=5)).isoformat(),
            "tenant_id": w2,
            "batch_id": batch2,
            "edition": None,
            "admin_line": "Editions · no open edition to add pages to",
            "attention": False,
        },
        base_dir=tmp_path,
    )
    # Earlier batch1's attention must NOT leak into batch2.
    picked2 = edition_run_log.latest_edition_run(base_dir=tmp_path)
    assert picked2 is not None and picked2["batch_id"] == batch2
    assert picked2["tenant_id"] == w1 and picked2["edition"] is not None

    # Legacy artifact (no batch_id) newer than everything is returned directly.
    t3 = t + timedelta(days=2)
    edition_run_log.write_edition_run(
        {
            "kind": edition_run_log.KIND,
            "mode": edition_run_log.MODE_APPLY,
            "status": "done",
            "started_at": t3.isoformat(),
            "edition": None,
            "admin_line": "legacy run",
            "attention": False,
        },
        base_dir=tmp_path,
    )
    picked3 = edition_run_log.latest_edition_run(base_dir=tmp_path)
    assert picked3 is not None and picked3["admin_line"] == "legacy run"
