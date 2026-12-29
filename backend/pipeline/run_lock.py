"""The cross-process run lock: one call-of-record writer at a time.

A Postgres session-level advisory lock held on a dedicated autocommit connection, so a killed pass
releases it with its session. Every acquisition is a TRY: a second pass raises
``PassAlreadyRunning`` and exits ``EXIT_ALREADY_RUNNING`` without writing. Taken by the daily pass,
the backfill and every fact repair (``acquire_repair_lock``). Lock order: this lock, then the
fact-writer gate, then a company lock (``db/write_lock.py``). Imports only ``db`` and psycopg so
``pipeline.backfill`` can use it.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field

import psycopg
from psycopg.rows import dict_row

from db import ops_issue
from db.session import connect
from db.write_lock import FACT_GATE_ID, FACT_GATE_NAMESPACE, describe_gate_writers

_log = logging.getLogger("alphadeck.run_lock")

# The advisory key — the TWO-int form, (namespace, lock id). The namespace is "ADK" (0x41444B) so the key
# reads as ours in ``pg_locks`` (classid = 4277323, objid = 1) and cannot collide with a future lock that
# picks a small integer. One id for the whole call-of-record writer set: the nightly pass and the backfill
# exclude EACH OTHER, which is the point (both write ``calls``).
LOCK_NAMESPACE = 0x41444B
LOCK_ID_CALL_OF_RECORD = 1
# The ids taken in the same namespace: 2 = the fact-writer gate (``db.write_lock.FACT_GATE_ID``), 3 = the
# staged onboarding job (``pipeline.onboarding.ONBOARD_LOCK_ID``), 4 = the Scoreboard editions nightly page job
# (``editions.nightly``; holder ``editions``). The editions job only ever PROBES id 1
# (``call_of_record_holder``), never takes it. 5 = the weekly company-list
# refresh (``pipeline.populate_master --apply``; holder ``master-refresh``), which likewise only PROBES id 1.
# 6 = the weekly EDGAR term-mentions count (``pipeline.term_mentions --apply``; holder ``term-mentions``), which
# likewise only PROBES id 1 and never takes the fact-writer gate (id 2): it writes display data only.
# 7 = the platform-value extraction backfill (``pipeline.extract_values --apply``; holder ``extract-values``): one
# backfill at a time; it only PROBES id 1 and never takes the gate (each company's write takes its own company
# lock inside the machine writer).
LOCK_ID_EDITIONS = 4
LOCK_ID_MASTER_REFRESH = 5
LOCK_ID_TERM_MENTIONS = 6
LOCK_ID_EXTRACTION = 7

# The exit code a CLI uses when another process holds the lock (EX_TEMPFAIL, sysexits.h: "a temporary
# failure; the user is invited to retry"). DISTINCT from 1 ("this night has no record") on purpose: this
# invocation did not run at all, and the night's record is the RUNNING pass's to make.
EXIT_ALREADY_RUNNING = 75

# What the holder's ``application_name`` starts with, so ``pg_stat_activity`` (and the refusal message)
# says which kind of pass holds the lock: ``alphadeck-pass:cron`` / ``:manual`` / ``:backfill``.
_APP_PREFIX = "alphadeck-pass:"

# ``call_of_record_holder``'s answer when the lock could not be read: words, never ``None``, so a caller
# that only tests for a holder stops.
UNKNOWN_HOLDER = (
    "could not tell whether a pass, backfill or repair is running (the lock could not be read)"
)
LOCK_UNREAD = "pass_lock_unread"  # the issue-log kind (``db.ops_issue.KINDS``)
_REPORT_EVERY_S = 3600.0
_reported_at: dict[str, float] = {}  # job -> when this process last reported an unread lock
_reported_lock = threading.Lock()


class PassAlreadyRunning(RuntimeError):
    """Another process holds the call-of-record lock. ``holder`` is a plain-English description of who
    (pid, application name, since when) — or ``None`` when it could not be read (the refusal stands
    regardless: the lock said no)."""

    def __init__(self, holder: str | None) -> None:
        self.holder = holder
        who = f" — held by {holder}" if holder else ""
        super().__init__(f"another daily pass or backfill is already running{who}")


class FactWritersBusy(PassAlreadyRunning):
    """A repair holds the call-of-record lock, but company writers were still writing when its
    bounded wait for the fact-writer gate ran out. Subclasses ``PassAlreadyRunning`` so repairs exit
    75 with nothing written, naming the writer instead of a pass."""

    def __init__(self, holder: str | None, waited_s: float) -> None:
        self.holder = holder
        self.waited_s = waited_s
        who = f" — e.g. {holder}" if holder else ""
        RuntimeError.__init__(
            self,
            f"fact writers (a Workbench or CLI ingest) were still writing after {waited_s:.0f}s{who}",
        )


@dataclass
class PassLock:
    """A HELD call-of-record lock (and, for a repair, the fact-writer gate — ``gate``). ``release()`` is
    idempotent and fail-open (closing the connection releases a session lock anyway, so the explicit unlock
    is belt-and-suspenders). A context manager.
    """

    conn: psycopg.Connection
    holder: str
    gate: bool = False
    _released: bool = field(default=False, repr=False)

    @property
    def released(self) -> bool:
        return self._released

    def release(self) -> None:
        if self._released:
            return
        self._released = True
        try:
            if (
                self.gate
            ):  # the reverse of the lock order: the gate first, then the call-of-record lock
                self.conn.execute(
                    "SELECT pg_advisory_unlock(%s, %s)", (FACT_GATE_NAMESPACE, FACT_GATE_ID)
                )
            self.conn.execute(
                "SELECT pg_advisory_unlock(%s, %s)", (LOCK_NAMESPACE, LOCK_ID_CALL_OF_RECORD)
            )
        except Exception:  # noqa: BLE001  # quiet: closing the session below frees the lock
            _log.warning("run lock: explicit unlock failed (closing the session)", exc_info=True)
        finally:
            try:
                self.conn.close()
            except Exception:  # noqa: BLE001  # quiet: Postgres frees a dead session's lock
                _log.warning("run lock: closing the lock session failed", exc_info=True)

    def __enter__(self) -> PassLock:
        return self

    def __exit__(self, *exc: object) -> None:
        self.release()


def _read_holder(conn: psycopg.Connection, lock_id: int) -> str | None:
    """Who holds ``lock_id`` right now as a plain-English line, or ``None`` when nobody does. READ-ONLY
    (``pg_locks`` × ``pg_stat_activity``); raises when it cannot be read. The two-int advisory form shows in
    ``pg_locks`` as ``classid`` = key1, ``objid`` = key2, ``objsubid`` = 2.
    """
    row = conn.execute(
        """SELECT a.pid, a.application_name, a.backend_start
             FROM pg_locks l JOIN pg_stat_activity a ON a.pid = l.pid
            WHERE l.locktype = 'advisory' AND l.granted
              AND l.classid = %s AND l.objid = %s AND l.objsubid = 2
              AND l.database = (SELECT oid FROM pg_database WHERE datname = current_database())
            LIMIT 1""",
        (LOCK_NAMESPACE, lock_id),
    ).fetchone()
    if row is None:
        return None
    app = row["application_name"] or "unnamed session"
    since = row["backend_start"].isoformat() if row["backend_start"] else "unknown"
    return f"pid {row['pid']} ({app}, connected {since})"


def describe_holder(
    conn: psycopg.Connection, *, lock_id: int = LOCK_ID_CALL_OF_RECORD
) -> str | None:
    """Who holds ``lock_id``, for the words of a refusal already decided: ``None`` when nobody does OR it
    cannot be read. Never raises. To decide whether to go ahead, ask ``call_of_record_holder``.
    """
    try:
        return _read_holder(conn, lock_id)
    except Exception:  # noqa: BLE001 — a descriptive read never changes the refusal
        return None  # quiet: the refusal stands; it only names no holder


def call_of_record_holder(conn: psycopg.Connection, *, job: str | None) -> str | None:
    """Who holds the call-of-record lock: ``None`` = nobody, ``UNKNOWN_HOLDER`` = it could not be read.
    Never takes the lock, never raises.

    A failed read files one issue-log line an hour per process under ``job``, however often it asks;
    ``None`` files none, for a caller that goes ahead on unknown.
    """
    try:
        return _read_holder(conn, LOCK_ID_CALL_OF_RECORD)
    except Exception as exc:  # noqa: BLE001  # quiet: answered as unknown; the issue log has it
        _log.warning("run lock: the call-of-record lock could not be read", exc_info=True)
        if job is not None:
            _report_unread(job, exc)
        return UNKNOWN_HOLDER


def _report_unread(job: str, exc: Exception) -> None:
    now = time.monotonic()
    with _reported_lock:
        last = _reported_at.get(job)
        if last is not None and now - last < _REPORT_EVERY_S:
            return
        _reported_at[job] = now
    ops_issue.report(LOCK_UNREAD, subject=job, message=type(exc).__name__)


def held_words(holder: str, held: str = "a pass holds the call-of-record lock") -> str:
    """Why a job yields: ``held (holder)``, or ``UNKNOWN_HOLDER`` alone, which claims no pass."""
    return holder if holder == UNKNOWN_HOLDER else f"{held} ({holder})"


def acquire_pass_lock(*, holder: str, conninfo: str | None = None) -> PassLock:
    """TRY to take the call-of-record lock on a fresh dedicated autocommit connection.

    Raises ``PassAlreadyRunning`` (connection closed) when another session holds it, and the connect
    error unchanged when the database is unreachable: it never fails open. ``holder`` names the pass
    in ``pg_stat_activity`` as ``alphadeck-pass:<holder>``. ``conninfo`` targets the database being
    written (locks are per database); default ``DATABASE_URL``."""
    conn = psycopg.connect(conninfo, row_factory=dict_row) if conninfo else connect()
    try:
        conn.autocommit = True
        conn.execute(
            "SELECT set_config('application_name', %s, false)", (f"{_APP_PREFIX}{holder}"[:63],)
        )
        got = conn.execute(
            "SELECT pg_try_advisory_lock(%s, %s) AS got", (LOCK_NAMESPACE, LOCK_ID_CALL_OF_RECORD)
        ).fetchone()["got"]
    except BaseException:
        conn.close()
        raise
    if not got:
        who = describe_holder(conn)
        conn.close()
        raise PassAlreadyRunning(who)
    return PassLock(conn=conn, holder=holder)


def acquire_repair_lock(
    *,
    holder: str,
    wait_s: float | None = None,
    conninfo: str | None = None,
    poll_s: float = 0.5,
) -> PassLock:
    """The lock a fact repair takes before it writes: the call-of-record lock, then the fact-writer
    gate exclusively, so no company writer runs during the repair.

    The gate is polled for up to ``wait_s`` (default ``Settings.repair_lock_wait_s``); if writers do
    not drain, both locks are released and ``FactWritersBusy`` is raised. ``PassLock.release()``
    frees both."""
    if wait_s is None:
        # lazy: keeps the pass-lock import surface what it was (db.session + db.write_lock only)
        from domain.settings import get_settings

        wait_s = get_settings().repair_lock_wait_s
    lock = acquire_pass_lock(holder=holder, conninfo=conninfo)
    start = time.monotonic()
    try:
        while True:
            got = lock.conn.execute(
                "SELECT pg_try_advisory_lock(%s, %s) AS got", (FACT_GATE_NAMESPACE, FACT_GATE_ID)
            ).fetchone()["got"]
            if got:
                lock.gate = True
                return lock
            waited = time.monotonic() - start
            if waited >= wait_s:
                who = describe_gate_writers(lock.conn)
                raise FactWritersBusy(who, waited)
            time.sleep(max(0.0, min(poll_s, wait_s - waited)))
    except BaseException:
        lock.release()
        raise


def repair_lock_or_exit(*, holder: str, conninfo: str | None = None) -> PassLock:
    """``acquire_repair_lock`` for a repair CLI's write path, with the repairs' shared refusal: on a pass,
    a backfill, another repair or undrained company writers it prints ONE line and exits 75
    (``EXIT_ALREADY_RUNNING``) — nothing written."""
    try:
        return acquire_repair_lock(holder=holder, conninfo=conninfo)
    except PassAlreadyRunning as exc:
        print(
            f"{holder}: ALREADY RUNNING — {exc}. Nothing was written (exit {EXIT_ALREADY_RUNNING})"
        )
        raise SystemExit(EXIT_ALREADY_RUNNING) from None


def probe_pass_lock() -> str | None:
    """Whether the call-of-record lock is free right now: ``None`` when free (taken and released at
    once), else the holder description (``"another session"`` when unnamed). A courtesy check, never
    the guard: the pass itself takes the lock. Raises the connect error when the database is
    unreachable."""
    try:
        lock = acquire_pass_lock(holder="probe")
    except PassAlreadyRunning as exc:  # quiet: the holder is the answer
        return exc.holder or "another session"
    lock.release()
    return None


# --- the Scoreboard editions nightly page job's own lock (LOCK_ID_EDITIONS) ---------------------------------


class EditionsJobRunning(RuntimeError):
    """Another editions nightly page job holds ``LOCK_ID_EDITIONS``; this one did not run."""

    def __init__(self, holder: str | None) -> None:
        self.holder = holder
        who = f" — held by {holder}" if holder else ""
        super().__init__(f"another editions page job is already running{who}")


@dataclass
class JobLock:
    """A HELD job lock (``lock_id`` in this namespace) on its own dedicated autocommit session. ``release()``
    is idempotent and fail-open (closing the session releases a session lock anyway). A context manager.
    """

    conn: psycopg.Connection
    lock_id: int
    holder: str
    _released: bool = field(default=False, repr=False)

    def release(self) -> None:
        if self._released:
            return
        self._released = True
        try:
            self.conn.execute("SELECT pg_advisory_unlock(%s, %s)", (LOCK_NAMESPACE, self.lock_id))
        except Exception:  # noqa: BLE001  # quiet: closing the session below frees the job lock
            _log.warning("job lock: explicit unlock failed (closing the session)", exc_info=True)
        finally:
            try:
                self.conn.close()
            except Exception:  # noqa: BLE001  # quiet: Postgres reaps the dead session and its lock
                _log.warning("job lock: closing the lock session failed", exc_info=True)

    def call_of_record_holder(self) -> str | None:
        """``call_of_record_holder`` on this session, reported under this lock's ``holder``: a ``pg_locks``
        PROBE, never an acquisition (one that took lock 1 could make a starting nightly pass exit 75).
        """
        return call_of_record_holder(self.conn, job=self.holder)

    def __enter__(self) -> JobLock:
        return self

    def __exit__(self, *exc: object) -> None:
        self.release()


class JobAlreadyRunning(RuntimeError):
    """Another process holds a job lock (``acquire_job_lock``); this run did not start."""

    def __init__(self, what: str, holder: str | None) -> None:
        self.holder = holder
        who = f" — held by {holder}" if holder else ""
        super().__init__(f"another {what} is already running{who}")


def acquire_job_lock(*, lock_id: int, holder: str, what: str) -> JobLock:
    """TRY to take job lock ``lock_id`` (this namespace) on a fresh, dedicated, autocommit session
    (``alphadeck-pass:<holder>`` in ``pg_stat_activity``). Raises ``JobAlreadyRunning`` (the session closed,
    nothing written) when another session holds it. Never touches the call-of-record lock — a job that must
    yield to a pass PROBES it (``JobLock.call_of_record_holder``)."""
    if lock_id in (LOCK_ID_CALL_OF_RECORD, FACT_GATE_ID):
        raise ValueError(f"lock id {lock_id} is not a job lock")
    conn = connect()
    try:
        conn.autocommit = True
        conn.execute(
            "SELECT set_config('application_name', %s, false)", (f"{_APP_PREFIX}{holder}"[:63],)
        )
        got = conn.execute(
            "SELECT pg_try_advisory_lock(%s, %s) AS got", (LOCK_NAMESPACE, lock_id)
        ).fetchone()["got"]
    except BaseException:
        conn.close()
        raise
    if not got:
        who = describe_holder(conn, lock_id=lock_id)
        conn.close()
        raise JobAlreadyRunning(what, who)
    return JobLock(conn=conn, lock_id=lock_id, holder=holder)


def acquire_editions_lock(*, holder: str = "editions") -> JobLock:
    """TRY to take ``LOCK_ID_EDITIONS`` on a fresh, dedicated, autocommit session (``alphadeck-pass:editions``
    in ``pg_stat_activity``). Raises ``EditionsJobRunning`` (the session closed, nothing written) when another
    editions job holds it. Never touches the call-of-record lock."""
    conn = connect()
    try:
        conn.autocommit = True
        conn.execute(
            "SELECT set_config('application_name', %s, false)", (f"{_APP_PREFIX}{holder}"[:63],)
        )
        got = conn.execute(
            "SELECT pg_try_advisory_lock(%s, %s) AS got", (LOCK_NAMESPACE, LOCK_ID_EDITIONS)
        ).fetchone()["got"]
    except BaseException:
        conn.close()
        raise
    if not got:
        who = describe_holder(conn, lock_id=LOCK_ID_EDITIONS)
        conn.close()
        raise EditionsJobRunning(who)
    return JobLock(conn=conn, lock_id=LOCK_ID_EDITIONS, holder=holder)
