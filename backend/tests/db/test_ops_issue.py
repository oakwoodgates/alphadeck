"""The steward's issue log (``db/ops_issue.py``, migration 0240).

The writer tests run through the REAL database sink (``@pytest.mark.ops_issue_db``) on this worktree's test
database, and assert on ``count(*)`` of the table, never on the read alone. The privacy rules are pinned on the
built report (``_build``), so they hold whichever sink writes it. The last tests pin the suite's own isolation:
every other test gets the in-memory sink, and importing the module opens nothing.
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
from db.session import DEFAULT_TENANT_ID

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


def _built(kind: str = "scheduled_job_failed", **kw) -> ops_issue.Report:
    base = {
        "user_id": None,
        "security_id": None,
        "subject": None,
        "message": "",
        "dedupe_key": None,
    }
    base.update(kw)
    rep = ops_issue._build(kind, **base)
    assert rep is not None
    return rep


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


@real_sink
def test_report_now_writes_synchronously(db):
    ops_issue.report_now("scheduled_job_failed", subject="backup", message="TimeoutError")
    assert _count(db) == 1


# --- never lose a report to a refusal or a foreign key ------------------------------------------------------


@real_sink
def test_an_unknown_kind_is_dropped_never_raised(db, ops_issue_sink):
    ops_issue.report("no_such_kind", subject="x")
    ops_issue.report_now("no_such_kind", subject="x")
    assert ops_issue.flush(10)
    assert _count(db) == 0
    assert ops_issue_sink.stats()["queued"] == 0


@real_sink
def test_a_workspace_sourced_kind_keeps_the_report_and_strips_the_security_id(db):
    sid = _security(db)
    uid = uuid.uuid4()  # unknown to the database: the FK retry nulls it
    assert ops_issue.KINDS["model_call_failed"].workspace_sourced
    ops_issue.report("model_call_failed", security_id=sid, user_id=uid, message="APIError")
    assert ops_issue.flush(10)
    assert _count(db) == 1
    assert _count(db, "WHERE security_id IS NOT NULL") == 0
    # a platform kind may name the company
    ops_issue.report("change_stamp_failed", security_id=sid, message="LockNotAvailable")
    assert ops_issue.flush(10)
    assert _count(db, "WHERE security_id = %s", sid) == 1


@real_sink
def test_an_unknown_security_id_is_retried_with_both_ids_null(db):
    ops_issue.report("change_stamp_failed", security_id=uuid.uuid4(), message="LockNotAvailable")
    assert ops_issue.flush(10)
    (row,) = _rows(db)
    assert row["security_id"] is None and row["user_id"] is None
    assert row["last_message"] == "LockNotAvailable"  # nothing appended


@real_sink
def test_an_unknown_user_id_is_retried_with_both_ids_null(db):
    sid = _security(db)
    ops_issue.report_now(
        "change_stamp_failed", user_id=uuid.uuid4(), security_id=sid, message="TimeoutError"
    )
    (row,) = _rows(db)
    assert row["user_id"] is None and row["security_id"] is None
    assert row["last_message"] == "TimeoutError"


def test_both_foreign_keys_are_on_delete_set_null(db):
    with db.cursor() as cur:
        cur.execute(
            "SELECT a.attname AS col, c.confdeltype AS action FROM pg_constraint c "
            "JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = ANY(c.conkey) "
            "WHERE c.conrelid = 'ops_issue'::regclass AND c.contype = 'f' ORDER BY a.attname"
        )
        got = {r["col"]: r["action"] for r in cur.fetchall()}
    db.rollback()
    assert got == {"security_id": "n", "user_id": "n"}  # 'n' = SET NULL


# --- privacy in the writer ---------------------------------------------------------------------------------


def test_message_and_subject_are_one_bounded_line():
    rep = _built(subject="s " * 300, message="line one\nline   two\t" + "m " * 1000)
    assert len(rep.subject) == ops_issue.SUBJECT_MAX == 80
    assert len(rep.message) == ops_issue.MESSAGE_MAX == 200
    assert rep.message.startswith("line one line two m")
    assert "\n" not in rep.message and "\t" not in rep.message


def test_urls_and_token_like_runs_are_redacted():
    rep = _built(
        subject="hook https://hooks.slack.com/services/T0/B0/xyz",
        message="POST http://example.test/a?b=c failed; key sk-ant-0123456789abcdef0123456789 "
        "hash 9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08 ok",
    )
    assert rep.subject == "hook <url>"
    assert "<url>" in rep.message and "example.test" not in rep.message
    assert "0123456789abcdef" not in rep.message and "9f86d081" not in rep.message
    assert rep.message.count("<redacted>") == 2
    assert rep.message.endswith(" ok")
    short = _built(message="TimeoutError a1b2c3d4")  # a short run stays
    assert short.message == "TimeoutError a1b2c3d4"


def test_names_survive_the_redaction():
    """A long run that is a CamelCase class name, a snake_case identifier or a UUID is a name, not a secret."""
    cls = "IdleInTransactionSessionTimeout"  # psycopg.errors, 31 characters
    assert len(cls) == 31
    assert _built(message=cls).message == cls
    for name in ("QueryCanceledByTheStatementTimeout", "ForeignKeyViolationOnTheWriter"):
        assert len(name) >= 24 and _built(message=name).message == name
    snake = "platform_extraction_attempt_failed"
    assert _built(message=f"in {snake}").message == f"in {snake}"
    uid = str(uuid.uuid4())
    assert _built(message=f"company {uid} skipped").message == f"company {uid} skipped"


def _shape(text: str) -> str:
    """A token's character-class shape (A upper, a lower, 9 digit, the symbol itself): never the token."""
    return "".join(
        "A" if c.isupper() else "a" if c.islower() else "9" if c.isdigit() else c for c in text
    )


def test_secrets_are_redacted():
    # fixed literals, so the shapes that once slipped through are pinned (no randomness in this test)
    token = (
        "Fu1iCIVjcrnmWaQ1wLbPOW0A5nkPxC0yDzdREQ05Jbs"  # 43 alphanumerics starting with a capital
    )
    assert len(token) == 43
    caps = "QwertyUIopasdfGHjklzxcvbNMqwerty"  # no digits, but adjacent capitals
    digest = "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08"
    phc = "$argon2id$v=19$m=65536,t=3,p=4$c2FsdHNhbHQ$aGFzaGhhc2hoYXNoaGFzaA"
    hook = "hooks.slack.com/services/T000/B000/abcdefabcdef"
    for secret in (token, caps, digest, phc, hook):
        msg = _built(message=f"before {secret} after").message
        assert secret not in msg, secret
        assert msg.startswith("before <") and msg.endswith("> after"), msg
    assert _built(message=f"x {hook}").message == "x <url>"
    assert _built(message=f"x {phc}").message == "x <redacted>"


def test_no_url_safe_token_survives_the_redaction():
    """Property-style: 2,000 session / API token shapes (``secrets.token_urlsafe(32)``), every one redacted. A
    survivor fails the test naming only its character-class shape, never the token."""
    import secrets

    survivors: list[str] = []
    for _ in range(2000):
        token = secrets.token_urlsafe(32)
        msg = _built(message=f"before {token} after").message
        if token in msg:
            survivors.append(_shape(token))
    assert survivors == [], f"{len(survivors)} of 2000 survived; shapes: {survivors[:5]}"


def test_a_class_name_with_an_acronym_or_a_digit_is_redacted_the_accepted_cost():
    assert _built(message="HTTPStatusErrorFromTheVendorApi").message == "<redacted>"
    assert _built(message="Retry3TimesThenGiveUpOnTheVendor").message == "<redacted>"


def test_an_at_sign_in_subject_or_dedupe_key_is_replaced_and_the_report_kept():
    rep = _built(subject="someone@example.test", dedupe_key="typed@text", message="x")
    assert rep.subject is None
    assert rep.dedupe_key == "scheduled_job_failed|||"  # the default key
    assert rep.message == "x"


def test_a_workspace_sourced_subject_must_be_a_declared_phrase():
    assert _built("model_call_failed", subject="decompose").subject == "decompose"
    assert _built("model_call_truncated", subject="research").subject == "research"
    assert _built("model_call_failed", subject="My secret thesis").subject is None
    # a platform kind takes any (redacted, bounded) fixed phrase
    assert _built("scheduled_job_failed", subject="editions nightly").subject == "editions nightly"


def test_the_model_kinds_subjects_are_the_real_llm_seams():
    from llm.seams import SEAMS

    assert ops_issue.MODEL_SEAMS == frozenset(SEAMS)
    for kind in (
        "model_call_failed",
        "model_call_truncated",
        "model_answer_unreadable",
        "model_choice_not_used",
    ):
        assert ops_issue.KINDS[kind].subjects == frozenset(SEAMS)


def test_the_registry_areas_are_the_migrations_check():
    assert {k.area for k in ops_issue.KINDS.values()} <= set(ops_issue.AREAS)
    sql = (_BACKEND / "db" / "migrations" / "0240_ops_issue.sql").read_text(encoding="utf-8")
    for area in ops_issue.AREAS:
        assert f"'{area}'" in sql


# --- the queue and the caller's transaction ------------------------------------------------------------------


@real_sink
def test_a_callers_open_transaction_is_unaffected_by_a_report(db, ops_issue_sink):
    db.execute(
        "INSERT INTO security_change (tenant_id, security_id) VALUES (%s, %s)",
        (DEFAULT_TENANT_ID, uuid.uuid4()),
    )
    assert db.info.transaction_status == psycopg.pq.TransactionStatus.INTRANS
    ops_issue.report("scheduled_job_failed", subject="backup")
    assert ops_issue.flush(10)
    assert (
        db.info.transaction_status == psycopg.pq.TransactionStatus.INTRANS
    )  # not committed, not ended
    assert ops_issue_sink.stats()["written"] == 1
    db.rollback()
    with db.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM security_change")
        assert cur.fetchone()["n"] == 0  # the rollback still removed the caller's row
    db.rollback()
    assert _count(db) == 1  # written on the issue log's own connection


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
def test_the_drain_thread_checks_the_guard_before_it_connects(db, monkeypatch):
    """A report queued while DATABASE_URL was set, drained after it was removed: never written (the thread
    would otherwise fall back to db.session's prod default)."""
    sink = ops_issue.DatabaseSink(autostart=False)
    ops_issue.set_sink(sink)
    try:
        ops_issue.report("scheduled_job_failed", subject="backup")
        assert sink.stats()["queued"] == 1
        connects = []
        monkeypatch.setattr(ops_issue, "_connect", lambda: connects.append(1))
        monkeypatch.delenv("DATABASE_URL")
        sink.start()
        assert sink.flush(10)
        assert connects == []
        assert sink.stats()["failed"] == 1 and sink.stats()["written"] == 0
    finally:
        sink.stop(5)
        monkeypatch.undo()
    assert _count(db) == 0


def test_the_no_database_url_warning_is_rate_limited(monkeypatch, caplog):
    monkeypatch.delenv("DATABASE_URL")
    monkeypatch.setattr(ops_issue, "_NO_URL_WARNING", ops_issue._RateLimit())
    with caplog.at_level("WARNING", logger="alphadeck.ops_issue"):
        for _ in range(20):
            assert ops_issue._has_database_url() is False
    assert sum("DATABASE_URL is not set" in r.getMessage() for r in caplog.records) == 1


def test_the_cli_refuses_without_a_database_url(monkeypatch, capsys):
    import db.session

    monkeypatch.delenv("DATABASE_URL")
    monkeypatch.setattr(db.session, "connect", lambda: pytest.fail("the CLI connected"))
    assert ops_issue.main(["list"]) == 2
    assert ops_issue.main(["prune"]) == 2
    assert "DATABASE_URL is not set" in capsys.readouterr().out


class _Boom:
    def submit(self, rep):
        raise RuntimeError("sink broke")

    def submit_now(self, rep):
        raise RuntimeError("sink broke")

    def flush(self, timeout_s):
        raise RuntimeError("sink broke")


def test_an_unknown_keyword_is_ignored_and_the_report_recorded(ops_issue_sink):
    assert ops_issue.report("scheduled_job_failed", conn=object(), subject="backup") is None
    assert ops_issue.report_now("scheduled_job_failed", conn=object(), subject="backup") is None
    assert [r.subject for r in ops_issue_sink.reports] == ["backup", "backup"]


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
    assert ops_issue.lost_reports() == 3  # each one counted (a failed flush loses nothing yet)


def test_a_report_lost_before_the_sink_is_counted(ops_issue_sink):
    ops_issue.report("no_such_kind")
    ops_issue.report_now("no_such_kind")
    ops_issue.report_skips(None)  # not a list: nothing to count
    assert ops_issue.lost_reports() == 3
    ops_issue.report("scheduled_job_failed", subject="backup")
    assert ops_issue.lost_reports() == 3 and len(ops_issue_sink.reports) == 1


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
def test_concurrent_connections_count_exactly(db):
    """Across CONNECTIONS (``report_now``: each its own), the one upsert is exact: one row, n == N."""
    _away_from_the_hour_edge()
    n = 10
    start = threading.Barrier(n)

    def one():
        start.wait()
        ops_issue.report_now("scheduled_job_failed", subject="backup", message="TimeoutError")

    threads = [threading.Thread(target=one) for _ in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert _count(db) == 1
    assert _rows(db)[0]["n"] == n


@real_sink
def test_report_returns_at_once(db):
    """``report`` only enqueues: even with the writer busy it returns in well under a millisecond on average."""
    t0 = time.perf_counter()
    for _ in range(200):
        ops_issue.report("scheduled_job_failed", subject="backup")
    per_call = (time.perf_counter() - t0) / 200
    assert per_call < 0.005  # generous bound for a loaded CI box; typical is microseconds
    assert ops_issue.flush(30)


# --- fork safety and the exit hook ---------------------------------------------------------------------------


def test_the_fork_reset_gives_an_empty_queue_zeroed_counters_and_no_thread():
    sink = ops_issue.DatabaseSink(maxsize=3, autostart=False)  # never started: nothing is written
    previous = ops_issue.set_sink(sink)
    try:
        for _ in range(5):
            ops_issue.report("scheduled_job_failed", subject="backup")
        sink._thread = threading.Thread(target=lambda: None)  # stands in for the parent's writer
        assert sink.stats()["queued"] == 3 and sink.stats()["dropped"] == 2
        old_queue = sink._q
        old_stripped = ops_issue._STRIPPED_ONCE
        old_stripped._lock.acquire()  # held by a "parent thread" at the fork
        ops_issue.report("no_such_kind")
        old_lost = ops_issue._lost_lock
        old_lost.acquire()
        ops_issue._after_fork_in_child()
        assert ops_issue._lost_lock is not old_lost and ops_issue.lost_reports() == 0
        assert ops_issue._STRIPPED_ONCE is not old_stripped
        assert ops_issue._STRIPPED_ONCE.ready() is True  # its lock is free in the child
        _built("model_call_failed", security_id=uuid.uuid4())  # a stripped report does not deadlock
        assert sink.stats() == {"written": 0, "queued": 0, "dropped": 0, "failed": 0, "pending": 0}
        assert sink._q is not old_queue and sink._q.empty()
        assert sink._thread is None
        assert sink._q.maxsize == 3
    finally:
        ops_issue.set_sink(previous)


def test_the_fork_hook_is_registered_where_the_platform_has_one():
    # Windows has no fork: the module guards on hasattr. Where it exists, the hook is installed at import; the
    # reset itself is tested directly above (never by forking in the suite).
    assert callable(ops_issue._after_fork_in_child)


def test_the_atexit_hook_is_registered_once(monkeypatch):
    registered = []
    monkeypatch.setattr(ops_issue.atexit, "register", lambda fn, *a: registered.append(fn))
    monkeypatch.setattr(ops_issue, "_atexit_registered", False)
    for _ in range(3):
        ops_issue._register_atexit()
    assert registered == [ops_issue._atexit_flush]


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


# --- the refresh scripts' issue-log statement, run for real on the test database --------------------------


def _refresh_statement() -> str:
    text = (_BACKEND.parent / "scripts" / "clear-webhooks.sh").read_text(encoding="utf-8")
    start = text.index('"DO \\$q\\$')
    end = text.index('"', start + 1)
    return text[start + 1 : end].replace("\\$", "$")


def _last_value(cur) -> str:
    """The value the script's ``psql -tAc`` prints: the last statement's one cell (DO yields no rows)."""
    value = None
    while True:
        if cur.description is not None:
            value = list(cur.fetchone().values())[0]
        if not cur.nextset():
            return value


def test_the_refresh_statement_empties_the_table_and_prints_the_count(db):
    _seed(db, "scheduled_job_failed", "a", hours_ago=1)
    _seed(db, "scheduled_job_failed", "b", hours_ago=2)
    db.commit()
    with db.cursor() as cur:
        cur.execute(_refresh_statement())
        assert _last_value(cur) == "2"
    db.commit()
    assert _count(db) == 0


def test_the_refresh_statement_reports_none_without_the_table(db):
    """A database older than 0240 (the table dropped inside a transaction that is rolled back)."""
    with db.cursor() as cur:
        cur.execute("DROP TABLE ops_issue")
        cur.execute(_refresh_statement())
        assert _last_value(cur) == "none"
    db.rollback()
    assert _count(db) == 0  # the table is back
