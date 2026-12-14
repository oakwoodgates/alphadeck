"""The steward's ISSUE LOG (migration 0240, ``ops_issue``): "the platform noticed something went wrong".

The rule it serves: every issue the platform notices must be visible to the steward on an Admin page; a log line or
a Slack line is not enough. A caller that catches a failure it will not raise (a model call, an operator Slack
post, a scheduled job, a change stamp) also calls ``report``, and the issue is counted here: one row per kind,
dedupe key and hour, its ``n`` raised by every repeat.

HOW TO CALL IT::

    from db import ops_issue

    ops_issue.report("model_call_failed", subject="discovery draft", message=type(exc).__name__)

- ``kind`` must be in ``KINDS`` (an unknown kind is logged and dropped).
- ``message`` and ``subject`` are an exception CLASS NAME or a fixed phrase. NEVER ``str(exc)`` (it can carry a URL,
  a key or a filing's text) and NEVER free user text. Never a password, a hash, a token, a webhook URL, typed
  sign-in text, a card or thesis name or a discovery term. ``message`` is flattened to one line of at most 200
  characters, ``subject`` to at most 80.
- A kind marked ``workspace_sourced`` (it comes from a user's workspace) refuses a ``security_id``: a user beside a
  company would reveal a basket member.
- ``conn``: pass the caller's connection when it has one. It is used only when IDLE (no open transaction) and the
  write is committed on it at once; a connection inside a transaction is never used, so a report never joins,
  commits or disturbs a caller's work. Otherwise the report goes on a bounded in-process queue that one daemon
  thread drains on its own connection.

``report`` NEVER raises and only enqueues (microseconds), so it is safe from any thread and from async code.
``report_now`` writes synchronously on a short connection (one-shot CLIs). ``flush`` drains the queue (tests and
process exit; an ``atexit`` hook flushes for at most ``ATEXIT_FLUSH_S``).

THE PROD GUARD: ``db/session.py`` defaults ``DATABASE_URL`` to the PROD database, so with no ``DATABASE_URL`` in the
environment nothing is written (one log line instead): a host CLI or script can never write to prod by accident.

The write is ONE statement, ``INSERT ... ON CONFLICT (kind, dedupe_key, bucket) DO UPDATE SET n = n + 1``: exact
across processes, bounded at one row per issue per hour. Operational bookkeeping, never a fact (invariant #1 is
not involved): the counter is updated in place. The nightly prune (``db/housekeeping.py``) calls ``prune``.

THE SINK: every report passes through the module's sink (``DatabaseSink`` in production). The test suite swaps in a
``MemorySink`` for every test (``tests/conftest.py``); a test that needs the real table opts back in with the
``ops_issue_db`` marker.

LAYERING: like ``db/change_stamp.py``, this module imports only psycopg and ``db.session``. Importing it opens no
connection and starts no thread.

CLI: ``python -m db.ops_issue list [--days 7]`` and ``python -m db.ops_issue prune [--keep-days 30]``.
"""

from __future__ import annotations

import argparse
import atexit
import logging
import os
import queue
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol
from uuid import UUID

import psycopg
from psycopg.rows import dict_row

_log = logging.getLogger("alphadeck.ops_issue")

AREAS = ("values", "jobs", "notify", "access", "model", "discovery")  # the migration's CHECK


@dataclass(frozen=True)
class IssueKind:
    """One registered issue kind: its Admin ``area``, whether it comes from a user's workspace (then a
    ``security_id`` is refused) and a short steward-facing ``label``."""

    area: str
    workspace_sourced: bool
    label: str


# The registry: the one list of kinds (the table has no CHECK on kind, so a new kind needs no migration).
KINDS: dict[str, IssueKind] = {
    "model_call_failed": IssueKind("model", True, "A model call failed"),
    "model_call_truncated": IssueKind("model", True, "A model reply was cut short"),
    "operator_slack_failed": IssueKind("notify", False, "The operator's Slack post failed"),
    "scheduled_job_failed": IssueKind("jobs", False, "A scheduled job failed"),
    "change_stamp_failed": IssueKind("values", False, "A company's change stamp failed"),
}

MESSAGE_MAX = 200
SUBJECT_MAX = 80
DEDUPE_KEY_MAX = 300
QUEUE_MAX = 1000
CONNECT_TIMEOUT_S = 2
STATEMENT_TIMEOUT_MS = 2000
LOCK_TIMEOUT_MS = 500
ATTEMPTS = 3  # per queued report, on a connection error; a data error drops it at once
BACKOFF_START_S = 0.5
BACKOFF_MAX_S = 30.0
DROP_LOG_EVERY_S = 60.0
ATEXIT_FLUSH_S = 2.0
DEFAULT_KEEP_DAYS = 30

_UPSERT_SQL = """
INSERT INTO ops_issue (kind, area, dedupe_key, bucket, user_id, security_id, subject, last_message)
VALUES (%s, %s, %s, date_trunc('hour', now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC', %s, %s, %s, %s)
ON CONFLICT (kind, dedupe_key, bucket) DO UPDATE
   SET n = ops_issue.n + 1, last_at = now(), last_message = EXCLUDED.last_message
"""


@dataclass(frozen=True)
class Report:
    """One validated, bounded report, ready to write."""

    kind: str
    area: str
    dedupe_key: str
    user_id: UUID | None
    security_id: UUID | None
    subject: str | None
    message: str


class Sink(Protocol):
    def submit(self, rep: Report, conn: psycopg.Connection | None) -> None: ...

    def submit_now(self, rep: Report) -> None: ...

    def flush(self, timeout_s: float) -> bool: ...


def _one_line(value: object, limit: int) -> str:
    return re.sub(r"\s+", " ", str(value)).strip()[:limit]


def _uuid(value: object) -> UUID | None:
    if value is None:
        return None
    return value if isinstance(value, UUID) else UUID(str(value))


def _build(
    kind: str,
    *,
    user_id: object,
    security_id: object,
    subject: object,
    message: object,
    dedupe_key: object,
) -> Report | None:
    """Validate and bound one report; ``None`` (logged) when it must be dropped."""
    spec = KINDS.get(kind)
    if spec is None:
        _log.warning("ops issue dropped: unknown kind %r", _one_line(kind, 60))
        return None
    uid, sid = _uuid(user_id), _uuid(security_id)
    if spec.workspace_sourced and sid is not None:
        _log.warning("ops issue dropped: %s comes from a workspace and refuses a security_id", kind)
        return None
    subj = _one_line(subject, SUBJECT_MAX) if subject is not None else None
    msg = _one_line(message, MESSAGE_MAX) if message is not None else ""
    if dedupe_key is None:
        key = f"{kind}|{subj or ''}|{uid or ''}|{sid or ''}"
    else:
        key = _one_line(dedupe_key, DEDUPE_KEY_MAX)
    return Report(kind, spec.area, key, uid, sid, subj or None, msg)


def _params(rep: Report) -> tuple:
    return (
        rep.kind,
        rep.area,
        rep.dedupe_key,
        rep.user_id,
        rep.security_id,
        rep.subject,
        rep.message,
    )


def _has_database_url() -> bool:
    """False when ``DATABASE_URL`` is unset: ``db.session`` would fall back to PROD, so nothing is written."""
    if "DATABASE_URL" in os.environ:
        return True
    _log.warning("ops issue not recorded: DATABASE_URL is not set (refusing the prod default)")
    return False


def _connect() -> psycopg.Connection:
    """A short connection of the issue log's own: 2 s to connect, 2 s per statement, 500 ms per lock wait."""
    from db.session import database_url

    return psycopg.connect(
        database_url(),
        row_factory=dict_row,
        connect_timeout=CONNECT_TIMEOUT_S,
        application_name="alphadeck-ops-issue",
        options=f"-c statement_timeout={STATEMENT_TIMEOUT_MS} -c lock_timeout={LOCK_TIMEOUT_MS}",
    )


def _write(conn: psycopg.Connection, rep: Report, *, local_timeouts: bool) -> None:
    """The one upsert, committed. ``local_timeouts`` bounds it on a caller's connection (``SET LOCAL`` ends with
    the commit, so the caller's session settings are untouched)."""
    with conn.cursor() as cur:
        if local_timeouts and not conn.autocommit:
            cur.execute(f"SET LOCAL statement_timeout = {STATEMENT_TIMEOUT_MS}")
            cur.execute(f"SET LOCAL lock_timeout = {LOCK_TIMEOUT_MS}")
        cur.execute(_UPSERT_SQL, _params(rep))
    conn.commit()


def _is_idle(conn: psycopg.Connection) -> bool:
    return (not conn.closed) and conn.info.transaction_status == psycopg.pq.TransactionStatus.IDLE


class DatabaseSink:
    """The production sink: the caller's idle connection, else a bounded queue drained by ONE lazily started
    daemon thread on its own connection (reconnecting with backoff, never busy-looping). ``autostart=False``
    leaves the thread unstarted until ``start`` (tests)."""

    def __init__(self, *, maxsize: int = QUEUE_MAX, autostart: bool = True) -> None:
        self.maxsize = maxsize
        self.autostart = autostart
        self.written = 0
        self.queued = 0
        self.dropped = 0  # the queue was full
        self.failed = 0  # a queued report could not be written
        self._q: queue.Queue[Report] = queue.Queue(maxsize=maxsize)
        self._lock = threading.Lock()
        self._done = threading.Condition()  # guards the counters and _pending
        self._pending = 0
        self._thread: threading.Thread | None = None
        self._last_drop_log = float("-inf")

    # --- the caller's side -----------------------------------------------------------------------------------

    def submit(self, rep: Report, conn: psycopg.Connection | None) -> None:
        if not _has_database_url():
            return
        if conn is not None and _is_idle(conn):
            try:
                _write(conn, rep, local_timeouts=True)
                with self._done:
                    self.written += 1
                return
            except Exception:  # noqa: BLE001 — fall through to the queue
                try:
                    conn.rollback()
                except Exception:  # noqa: BLE001
                    pass
                _log.warning("ops issue write on the caller's connection failed; queued instead")
        self._enqueue(rep)

    def submit_now(self, rep: Report) -> None:
        if not _has_database_url():
            return
        conn = _connect()
        try:
            _write(conn, rep, local_timeouts=False)
            with self._done:
                self.written += 1
        finally:
            conn.close()

    def _enqueue(self, rep: Report) -> None:
        with self._done:
            self._pending += 1
        try:
            self._q.put_nowait(rep)
        except queue.Full:
            with self._done:
                self._pending -= 1
                self.dropped += 1
                self._done.notify_all()
                now = time.monotonic()
                log_it = now - self._last_drop_log >= DROP_LOG_EVERY_S
                if log_it:
                    self._last_drop_log = now
                dropped = self.dropped
            if log_it:
                _log.warning("ops issue queue full: %d report(s) dropped so far", dropped)
            return
        with self._done:
            self.queued += 1
        if self.autostart:
            self.start()

    def start(self) -> None:
        """Start the drain thread once (idempotent); registers the bounded ``atexit`` flush."""
        t = self._thread
        if t is not None and t.is_alive():
            return
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._thread = threading.Thread(
                target=self._drain, name="ops-issue-writer", daemon=True
            )
            self._thread.start()
            atexit.register(self.flush, ATEXIT_FLUSH_S)

    def flush(self, timeout_s: float) -> bool:
        """Wait up to ``timeout_s`` for every queued report to be written or given up; True when drained."""
        if self._pending and self.autostart:
            self.start()
        deadline = time.monotonic() + max(0.0, timeout_s)
        with self._done:
            while self._pending:
                left = deadline - time.monotonic()
                if left <= 0:
                    return False
                self._done.wait(left)
        return True

    def stop(self, timeout_s: float = ATEXIT_FLUSH_S) -> None:
        """Flush, then end the drain thread and close its connection (tests; never needed in production, where
        the thread is a daemon). Never raises."""
        try:
            self.flush(timeout_s)
            t = self._thread
            if t is not None and t.is_alive():
                self._q.put(None, timeout=max(0.1, timeout_s))  # type: ignore[arg-type]
                t.join(timeout_s)
        except Exception:  # noqa: BLE001
            pass

    # --- the drain thread ------------------------------------------------------------------------------------

    def _drain(self) -> None:
        conn: psycopg.Connection | None = None
        backoff = BACKOFF_START_S
        while True:
            rep = self._q.get()  # blocks: no busy loop
            if rep is None:  # ``stop``'s sentinel
                _close(conn)
                return
            ok = False
            try:
                for attempt in range(ATTEMPTS):
                    if not _has_database_url():  # never fall back to db.session's prod default
                        conn = _close(conn)
                        break
                    try:
                        if conn is None or conn.closed:
                            conn = _connect()
                        _write(conn, rep, local_timeouts=False)
                        ok = True
                        backoff = BACKOFF_START_S
                        break
                    except psycopg.OperationalError:
                        _log.warning(
                            "ops issue writer: connection failed (attempt %d)", attempt + 1
                        )
                        conn = _close(conn)
                        time.sleep(backoff)
                        backoff = min(backoff * 2, BACKOFF_MAX_S)
                    except Exception as exc:  # noqa: BLE001 — a data error: drop this report
                        _log.warning("ops issue writer: write failed (%s)", type(exc).__name__)
                        try:
                            conn.rollback()  # type: ignore[union-attr]
                        except Exception:  # noqa: BLE001
                            conn = _close(conn)
                        break
            except BaseException:  # noqa: BLE001 — the writer thread never dies
                conn = _close(conn)
            finally:
                with self._done:
                    if ok:
                        self.written += 1
                    else:
                        self.failed += 1
                    self._pending -= 1
                    self._done.notify_all()

    def stats(self) -> dict[str, int]:
        with self._done:
            return {
                "written": self.written,
                "queued": self.queued,
                "dropped": self.dropped,
                "failed": self.failed,
                "pending": self._pending,
            }


def _close(conn: psycopg.Connection | None) -> None:
    if conn is not None:
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass
    return None


@dataclass
class MemorySink:
    """An in-memory sink: records every report, writes nothing (the test suite's default sink)."""

    reports: list[Report] = field(default_factory=list)

    def submit(self, rep: Report, conn: psycopg.Connection | None) -> None:
        self.reports.append(rep)

    def submit_now(self, rep: Report) -> None:
        self.reports.append(rep)

    def flush(self, timeout_s: float) -> bool:
        return True


_sink: Sink = DatabaseSink()


def get_sink() -> Sink:
    return _sink


def set_sink(sink: Sink) -> Sink:
    """Swap the module's sink; returns the previous one (tests)."""
    global _sink
    previous, _sink = _sink, sink
    return previous


def report(
    kind: str,
    *,
    conn: psycopg.Connection | None = None,
    user_id: UUID | str | None = None,
    security_id: UUID | str | None = None,
    subject: str | None = None,
    message: str = "",
    dedupe_key: str | None = None,
) -> None:
    """Count one issue. NEVER raises. Writes on ``conn`` only when it is idle, else enqueues (see the module)."""
    try:
        rep = _build(
            kind,
            user_id=user_id,
            security_id=security_id,
            subject=subject,
            message=message,
            dedupe_key=dedupe_key,
        )
        if rep is not None:
            _sink.submit(rep, conn)
    except BaseException:  # noqa: BLE001 — an issue report never costs its caller
        try:
            _log.warning("ops issue report failed (fail-open)", exc_info=True)
        except BaseException:  # noqa: BLE001
            pass


def report_now(
    kind: str,
    *,
    user_id: UUID | str | None = None,
    security_id: UUID | str | None = None,
    subject: str | None = None,
    message: str = "",
    dedupe_key: str | None = None,
) -> None:
    """Count one issue synchronously on a short connection of its own (one-shot CLIs). NEVER raises."""
    try:
        rep = _build(
            kind,
            user_id=user_id,
            security_id=security_id,
            subject=subject,
            message=message,
            dedupe_key=dedupe_key,
        )
        if rep is not None:
            _sink.submit_now(rep)
    except BaseException:  # noqa: BLE001
        try:
            _log.warning("ops issue report failed (fail-open)", exc_info=True)
        except BaseException:  # noqa: BLE001
            pass


def flush(timeout_s: float = ATEXIT_FLUSH_S) -> bool:
    """Drain the queue for at most ``timeout_s``; True when nothing is left. Never raises."""
    try:
        return bool(_sink.flush(timeout_s))
    except Exception:  # noqa: BLE001
        return False


# --- the reads and the prune (the Admin package and the nightly) ---------------------------------------------


@dataclass(frozen=True)
class IssueSummary:
    """One issue across its hourly buckets: ``n`` is the total."""

    kind: str
    area: str
    label: str
    dedupe_key: str
    first_at: datetime
    last_at: datetime
    n: int
    last_message: str
    user_id: UUID | None
    security_id: UUID | None
    subject: str | None


_LIST_SQL = """
SELECT kind, dedupe_key,
       min(first_at) AS first_at,
       max(last_at) AS last_at,
       sum(n)::bigint AS n,
       (array_agg(last_message ORDER BY last_at DESC))[1] AS last_message,
       (array_agg(area ORDER BY last_at DESC))[1] AS area,
       (array_agg(user_id ORDER BY last_at DESC))[1] AS user_id,
       (array_agg(security_id ORDER BY last_at DESC))[1] AS security_id,
       (array_agg(subject ORDER BY last_at DESC))[1] AS subject
  FROM ops_issue
 WHERE last_at >= now() - make_interval(days => %s)
 GROUP BY kind, dedupe_key
 ORDER BY max(last_at) DESC, kind, dedupe_key
 LIMIT %s
"""


def list_recent(
    conn: psycopg.Connection, *, days: int = 7, max_days: int = 30, limit: int = 500
) -> list[IssueSummary]:
    """The issues seen in the last ``days`` (clamped to 1..``max_days``), one per (kind, dedupe_key) across its
    hourly buckets, newest first. Read-only, on the caller's connection (and transaction)."""
    span = max(1, min(int(days), int(max_days)))
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(_LIST_SQL, (span, max(1, int(limit))))
        rows = cur.fetchall()
    out: list[IssueSummary] = []
    for r in rows:
        spec = KINDS.get(r["kind"])
        out.append(
            IssueSummary(
                kind=r["kind"],
                area=r["area"],
                label=spec.label if spec else r["kind"],
                dedupe_key=r["dedupe_key"],
                first_at=r["first_at"],
                last_at=r["last_at"],
                n=int(r["n"]),
                last_message=r["last_message"],
                user_id=r["user_id"],
                security_id=r["security_id"],
                subject=r["subject"],
            )
        )
    return out


def prune(conn: psycopg.Connection, *, keep_days: int = DEFAULT_KEEP_DAYS) -> int:
    """Delete the rows whose ``last_at`` is more than ``keep_days`` old, in the caller's transaction (it commits);
    returns how many."""
    if keep_days < 0:
        raise ValueError("keep_days cannot be negative")
    with conn.cursor() as cur:
        cur.execute(
            "DELETE FROM ops_issue WHERE last_at < now() - make_interval(days => %s)",
            (int(keep_days),),
        )
        return cur.rowcount


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="The steward's issue log (ops_issue): list or prune.")
    sub = p.add_subparsers(dest="cmd", required=True)
    ls = sub.add_parser("list", help="print the issues seen recently, newest first")
    ls.add_argument("--days", type=int, default=7)
    pr = sub.add_parser("prune", help="delete rows older than the cut")
    pr.add_argument("--keep-days", type=int, default=DEFAULT_KEEP_DAYS)
    args = p.parse_args(argv)
    if "DATABASE_URL" not in os.environ:
        print("ops issue: DATABASE_URL is not set; refusing the prod default")
        return 2
    from db.session import connect

    conn = connect()
    try:
        if args.cmd == "prune":
            n = prune(conn, keep_days=args.keep_days)
            conn.commit()
            print(f"ops issue: pruned {n} row(s) older than {args.keep_days} day(s)")
            return 0
        rows = list_recent(conn, days=args.days)
        conn.rollback()
    finally:
        conn.close()
    for r in rows:
        print(
            f"{r.last_at:%Y-%m-%d %H:%M} {r.area:<9} {r.kind:<22} n={r.n:<5} "
            f"{r.subject or '-'}: {r.last_message}"
        )
    print(f"ops issue: {len(rows)} issue(s) in the last {args.days} day(s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
