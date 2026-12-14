"""The steward's issue log (``db/ops_issue.py``, migration 0240).

The writer tests run through the REAL database sink (``@pytest.mark.ops_issue_db``) on this worktree's test
database, and assert on ``count(*)`` of the table, never on the read alone. The last tests pin the suite's own
isolation: every other test gets the in-memory sink, and importing the module opens nothing.
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import psycopg
import pytest

from db import ops_issue
from db.session import DEFAULT_TENANT_ID, connect

_BACKEND = Path(__file__).resolve().parents[2]

real_sink = pytest.mark.ops_issue_db


def _count(conn, where: str = "", *params) -> int:
    conn.rollback()  # a fresh snapshot: rows other connections committed
    with conn.cursor() as cur:
        cur.execute(f"SELECT count(*) AS n FROM ops_issue {where}", params)  # noqa: S608
        n = cur.fetchone()["n"]
    conn.rollback()
    return n


def _rows(conn) -> list[dict]:
    conn.rollback()
    with conn.cursor() as cur:
        cur.execute("SELECT * FROM ops_issue ORDER BY bucket, kind, dedupe_key")
        rows = cur.fetchall()
    conn.rollback()
    return rows


def _away_from_the_hour_edge() -> None:
    """Two reports meant for one hour must not straddle a UTC hour boundary: wait out its last 3 seconds."""
    now = datetime.now(timezone.utc)
    if now.minute == 59 and now.second >= 57:
        time.sleep(61 - now.second)


def _security(conn) -> uuid.UUID:
    sid = uuid.uuid4()
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, cik, valid_from) "
            "VALUES (%s, %s, 'ISSU', '0009999999', '2026-01-01')",
            (sid, DEFAULT_TENANT_ID),
        )
    conn.commit()
    return sid


# --- the upsert --------------------------------------------------------------------------------------------


@real_sink
def test_two_reports_in_one_hour_are_one_row_counting_n_and_keeping_first_at(db):
    _away_from_the_hour_edge()
    ops_issue.report("scheduled_job_failed", subject="backup", message="TimeoutError")
    assert ops_issue.flush(10)
    first = _rows(db)
    assert len(first) == 1 and first[0]["n"] == 1
    ops_issue.report("scheduled_job_failed", subject="backup", message="CalledProcessError")
    assert ops_issue.flush(10)
    assert _count(db) == 1
    (row,) = _rows(db)
    assert row["n"] == 2
    assert row["first_at"] == first[0]["first_at"]
    assert row["last_at"] >= first[0]["last_at"]
    assert row["last_message"] == "CalledProcessError"
    assert row["area"] == "jobs" and row["subject"] == "backup"
    assert row["bucket"].minute == 0 and row["bucket"].second == 0


@real_sink
def test_a_new_hour_is_a_new_row(db):
    ops_issue.report("scheduled_job_failed", subject="backup", message="x")
    assert ops_issue.flush(10)
    # move the existing row back one hour: the next report falls in a later bucket
    db.execute(
        "UPDATE ops_issue SET bucket = bucket - interval '1 hour', first_at = first_at - interval '1 hour', "
        "last_at = last_at - interval '1 hour'"
    )
    db.commit()
    ops_issue.report("scheduled_job_failed", subject="backup", message="y")
    assert ops_issue.flush(10)
    assert _count(db) == 2
    assert [r["n"] for r in _rows(db)] == [1, 1]


@real_sink
def test_different_subjects_are_different_issues(db):
    _away_from_the_hour_edge()
    ops_issue.report("scheduled_job_failed", subject="backup")
    ops_issue.report("scheduled_job_failed", subject="editions")
    ops_issue.report("scheduled_job_failed", subject="backup", dedupe_key="explicit")
    assert ops_issue.flush(10)
    assert _count(db) == 3


# --- what is refused --------------------------------------------------------------------------------------


@real_sink
def test_an_unknown_kind_is_dropped_never_raised(db, ops_issue_sink):
    ops_issue.report("no_such_kind", subject="x")
    ops_issue.report_now("no_such_kind", subject="x")
    assert ops_issue.flush(10)
    assert _count(db) == 0
    assert ops_issue_sink.stats()["queued"] == 0


@real_sink
def test_a_workspace_sourced_kind_refuses_a_security_id(db):
    sid = _security(db)
    assert ops_issue.KINDS["model_call_failed"].workspace_sourced
    ops_issue.report("model_call_failed", security_id=sid, user_id=None, message="APIError")
    assert ops_issue.flush(10)
    assert _count(db) == 0
    # a platform kind may name the company
    ops_issue.report("change_stamp_failed", security_id=sid, message="LockNotAvailable")
    assert ops_issue.flush(10)
    assert _count(db, "WHERE security_id = %s", sid) == 1


@real_sink
def test_message_and_subject_are_one_bounded_line(db):
    ops_issue.report(
        "scheduled_job_failed",
        subject="s" * 500,
        message="line one\nline   two\t" + "m" * 1000,
    )
    assert ops_issue.flush(10)
    (row,) = _rows(db)
    assert len(row["subject"]) == ops_issue.SUBJECT_MAX == 80
    assert len(row["last_message"]) == ops_issue.MESSAGE_MAX == 200
    assert row["last_message"].startswith("line one line two m")
    assert "\n" not in row["last_message"] and "\t" not in row["last_message"]


# --- the caller's connection ---------------------------------------------------------------------------------


@real_sink
def test_a_connection_inside_a_transaction_is_never_used(db, ops_issue_sink):
    """The caller's own work is untouched: its uncommitted row is not committed by the report, and its rollback
    still removes it. The report goes through the queue instead."""
    db.execute(
        "INSERT INTO security_change (tenant_id, security_id) VALUES (%s, %s)",
        (DEFAULT_TENANT_ID, uuid.uuid4()),
    )
    assert db.info.transaction_status == psycopg.pq.TransactionStatus.INTRANS
    ops_issue.report("scheduled_job_failed", conn=db, subject="backup")
    assert (
        db.info.transaction_status == psycopg.pq.TransactionStatus.INTRANS
    )  # not committed, not ended
    assert ops_issue_sink.stats()["queued"] == 1
    db.rollback()
    with db.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM security_change")
        assert cur.fetchone()["n"] == 0  # the rollback still removed the caller's row
    db.rollback()
    assert ops_issue.flush(10)
    assert _count(db) == 1  # written by the queue's own connection


@real_sink
def test_an_idle_connection_is_used_and_committed(db, ops_issue_sink):
    db.rollback()
    assert db.info.transaction_status == psycopg.pq.TransactionStatus.IDLE
    ops_issue.report("scheduled_job_failed", conn=db, subject="backup")
    assert db.info.transaction_status == psycopg.pq.TransactionStatus.IDLE  # committed
    stats = ops_issue_sink.stats()
    assert stats["queued"] == 0 and stats["written"] == 1
    other = connect()  # visible to another connection at once: committed, no flush
    try:
        assert _count(other) == 1
    finally:
        other.close()


# --- the queue -------------------------------------------------------------------------------------------


@real_sink
def test_the_queue_path_writes_after_flush(db, ops_issue_sink):
    _away_from_the_hour_edge()
    for _ in range(5):
        ops_issue.report("operator_slack_failed", message="http_404")
    assert ops_issue.flush(10)
    assert _count(db) == 1
    assert _rows(db)[0]["n"] == 5
    assert ops_issue_sink.stats()["written"] == 5


@real_sink
def test_a_full_queue_drops_and_counts_without_raising(db):
    sink = ops_issue.DatabaseSink(maxsize=2, autostart=False)
    ops_issue.set_sink(sink)  # the fixture restores its own sink afterwards
    try:
        _away_from_the_hour_edge()
        for _ in range(5):
            ops_issue.report("scheduled_job_failed", subject="backup")
        stats = sink.stats()
        assert stats["queued"] == 2 and stats["dropped"] == 3 and stats["pending"] == 2
        sink.start()
        assert sink.flush(10)
        assert _count(db) == 1
        assert _rows(db)[0]["n"] == 2
    finally:
        sink.stop(5)


@real_sink
def test_no_database_url_means_no_write(db, monkeypatch, ops_issue_sink):
    monkeypatch.delenv("DATABASE_URL")
    ops_issue.report("scheduled_job_failed", subject="backup")
    ops_issue.report_now("scheduled_job_failed", subject="backup")
    db.rollback()
    ops_issue.report(
        "scheduled_job_failed", conn=db, subject="backup"
    )  # even an idle caller connection
    assert ops_issue.flush(10)
    assert ops_issue_sink.stats() == {
        "written": 0,
        "queued": 0,
        "dropped": 0,
        "failed": 0,
        "pending": 0,
    }
    monkeypatch.undo()
    assert _count(db) == 0


@real_sink
def test_report_now_writes_synchronously(db):
    ops_issue.report_now("scheduled_job_failed", subject="backup", message="TimeoutError")
    assert _count(db) == 1


class _Boom:
    def submit(self, rep, conn):
        raise RuntimeError("sink broke")

    def submit_now(self, rep):
        raise RuntimeError("sink broke")

    def flush(self, timeout_s):
        raise RuntimeError("sink broke")


def test_a_sink_that_raises_never_propagates():
    previous = ops_issue.set_sink(_Boom())
    try:
        ops_issue.report("scheduled_job_failed", subject="backup")
        ops_issue.report_now("scheduled_job_failed", subject="backup")
        assert ops_issue.flush(1) is False
        ops_issue.report(
            "scheduled_job_failed", user_id="not-a-uuid"
        )  # a bad argument is swallowed too
    finally:
        ops_issue.set_sink(previous)


@real_sink
def test_twenty_threads_at_once_yield_the_exact_total(db):
    _away_from_the_hour_edge()
    start = threading.Barrier(20)

    def hammer():
        start.wait()
        for _ in range(25):
            ops_issue.report("scheduled_job_failed", subject="backup", message="TimeoutError")

    threads = [threading.Thread(target=hammer) for _ in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert ops_issue.flush(60)
    assert _count(db) == 1
    assert _rows(db)[0]["n"] == 500


@real_sink
def test_report_returns_at_once(db):
    """``report`` only enqueues: even with the writer busy it returns in well under a millisecond on average."""
    t0 = time.perf_counter()
    for _ in range(200):
        ops_issue.report("scheduled_job_failed", subject="backup")
    per_call = (time.perf_counter() - t0) / 200
    assert per_call < 0.005  # generous bound for a loaded CI box; typical is microseconds
    assert ops_issue.flush(30)


# --- the reads and the prune -------------------------------------------------------------------------------


def _seed(conn, kind, key, *, hours_ago: float, n: int = 1, message: str = "", area: str = "jobs"):
    conn.execute(
        "INSERT INTO ops_issue (kind, area, dedupe_key, bucket, n, first_at, last_at, last_message) "
        "VALUES (%s, %s, %s, date_trunc('hour', now() - make_interval(secs => %s)), %s, "
        "now() - make_interval(secs => %s), now() - make_interval(secs => %s), %s)",
        (kind, area, key, hours_ago * 3600, n, hours_ago * 3600, hours_ago * 3600, message),
    )


def test_prune_removes_only_old_rows(db):
    _seed(db, "scheduled_job_failed", "old", hours_ago=31 * 24)
    _seed(db, "scheduled_job_failed", "kept", hours_ago=29 * 24)
    db.commit()
    assert ops_issue.prune(db) == 1
    db.commit()
    assert _count(db) == 1
    assert _count(db, "WHERE dedupe_key = 'kept'") == 1
    assert ops_issue.prune(db) == 0  # a second run deletes nothing
    with pytest.raises(ValueError):
        ops_issue.prune(db, keep_days=-1)


def test_list_recent_groups_across_buckets_newest_first(db):
    _seed(db, "scheduled_job_failed", "a", hours_ago=5, n=2, message="older")
    _seed(db, "scheduled_job_failed", "a", hours_ago=1, n=3, message="newest")
    _seed(db, "operator_slack_failed", "b", hours_ago=3, n=1, message="http_404", area="notify")
    _seed(db, "scheduled_job_failed", "gone", hours_ago=10 * 24, n=9)  # outside the 7-day window
    _seed(db, "retired_kind", "c", hours_ago=2, n=1)  # a kind no longer registered still reads
    db.commit()
    assert _count(db) == 5
    rows = ops_issue.list_recent(db, days=7)
    assert [(r.kind, r.dedupe_key) for r in rows] == [
        ("scheduled_job_failed", "a"),
        ("retired_kind", "c"),
        ("operator_slack_failed", "b"),
    ]
    a = rows[0]
    assert a.n == 5 and a.last_message == "newest" and a.area == "jobs"
    assert a.label == ops_issue.KINDS["scheduled_job_failed"].label
    assert a.last_at - a.first_at > timedelta(hours=3)
    assert rows[1].label == "retired_kind"
    assert len(ops_issue.list_recent(db, days=365)) == 4  # clamped to 30 days: still sees "gone"
    assert len(ops_issue.list_recent(db, days=365, max_days=7)) == 3
    db.rollback()


# --- the suite's isolation and the import surface --------------------------------------------------------


def test_every_other_test_gets_the_memory_sink(ops_issue_sink, db):
    assert isinstance(ops_issue_sink, ops_issue.MemorySink)
    ops_issue.report("scheduled_job_failed", subject="backup", message="TimeoutError")
    assert [r.kind for r in ops_issue_sink.reports] == ["scheduled_job_failed"]
    assert _count(db) == 0


def test_importing_the_module_opens_nothing_and_starts_no_thread():
    """Fresh interpreter: importing the module loads none of app/, notify/, llm/, pipeline/ (nor repositories/ or
    calls/), calls ``psycopg.connect`` zero times and starts no thread. ``DATABASE_URL`` points at a dead port, so
    even a leak could never reach a real database."""
    probe = (
        "import sys, threading, psycopg\n"
        "calls = []\n"
        "psycopg.connect = lambda *a, **k: calls.append(1)\n"
        "before = threading.active_count()\n"
        "import db.ops_issue as m\n"
        "bad = sorted(x for x in sys.modules if x.split('.')[0] in "
        "('app', 'notify', 'llm', 'pipeline', 'repositories', 'calls'))\n"
        "assert not calls, 'a connection was opened'\n"
        "assert threading.active_count() == before, 'a thread started'\n"
        "assert m.get_sink()._thread is None\n"
        "print(bad)\n"
        "sys.exit(1 if bad else 0)\n"
    )
    env = {k: v for k, v in os.environ.items() if k.upper() != "DATABASE_URL"}
    env["DATABASE_URL"] = "postgresql://nobody@127.0.0.1:1/none"
    r = subprocess.run(
        [sys.executable, "-c", probe],
        cwd=_BACKEND,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert r.returncode == 0, r.stdout + r.stderr
