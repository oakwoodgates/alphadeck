"""The per-company write lock: one fact writer per company at a time, across processes.

Fact ingest is read-compare-append, idempotent only when nothing else appends for the same company
in between. Two session-level advisory locks, taken together on the writer's own connection: the
company lock (exclusive) and the fact-writer gate (shared; a repair takes it exclusive). A bounded
poll, never a blocking wait, then ``CompanyLockBusy``. Lock order: call-of-record lock -> gate ->
company. ``CompanyLock.release()`` stamps the company's change log."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from uuid import UUID

import psycopg
from psycopg.pq import TransactionStatus
from psycopg.rows import dict_row

from db import ops_issue
from db.change_stamp import mark_changed

_log = logging.getLogger("alphadeck.write_lock")

# The company locks' namespace — "ADC" (Alpha Deck Company), DISTINCT from the run-lock namespace so a company
# key can never equal the call-of-record lock's id. In ``pg_locks``: classid = 4277315, objid = the key as an
# unsigned 32-bit int, objsubid = 2 (the two-int form).
COMPANY_LOCK_NAMESPACE = 0x414443
# The fact-writer gate shares the run-lock namespace ("ADK", ``pipeline.run_lock.LOCK_NAMESPACE``): id 1 is the
# call-of-record lock, id 2 is this gate. Defined here (not imported) so this module stays below ``pipeline``.
FACT_GATE_NAMESPACE = 0x41444B
FACT_GATE_ID = 2

# How often a waiting writer re-tries. Small against every wait above, large against a lock round trip.
DEFAULT_POLL_S = 0.5


def company_key(security_id: UUID) -> int:
    """The company's advisory key: the first 32 bits of its security id as a SIGNED int4 (the two-int form's
    second argument). Deterministic in every process. Two companies sharing a key (p = 2^-32 per pair) only
    serialize with each other — a wasted wait, never a missed one."""
    return int.from_bytes(security_id.bytes[:4], "big", signed=True)


def _as_oid(key: int) -> int:
    """``pg_locks.objid`` shows an int4 key as an unsigned oid."""
    return key & 0xFFFFFFFF


class CompanyLockBusy(RuntimeError):
    """Another writer held the company (or a repair held the fact-writer gate) for the whole bounded wait.
    ``holder`` is a plain-English description of who (pid, application name, since when), or ``None`` when it
    could not be read; ``waited_s`` how long this writer tried."""

    def __init__(
        self, security_id: UUID, holder: str | None, waited_s: float, *, gate: bool = False
    ) -> None:
        self.security_id = security_id
        self.holder = holder
        self.waited_s = waited_s
        self.gate = gate  # True = a REPAIR held the gate (every company), not this one company
        what = "a fact repair holds every company" if gate else "another writer holds this company"
        who = f" — {holder}" if holder else ""
        super().__init__(f"{what}{who} (waited {waited_s:.0f}s)")


@dataclass
class CompanyLock:
    """A HELD company lock (gate shared + company exclusive) on ``conn``'s session. ``release()`` is
    idempotent and fail-open (closing the session releases both anyway). Release it only AFTER the writes it
    guards are committed — a release before the commit reopens the very race it closes. A context manager.
    """

    conn: psycopg.Connection
    security_id: UUID
    waited_s: float = 0.0
    _released: bool = field(default=False, repr=False)

    @property
    def released(self) -> bool:
        return self._released

    def release(self) -> None:
        if self._released:
            return
        self._released = True
        conn = self.conn
        try:
            if conn.closed:
                return  # the session is gone, and its locks with it
            if conn.info.transaction_status == TransactionStatus.INERROR:
                # an aborted transaction refuses every statement; it can commit nothing, so ending it loses
                # nothing — and without it the unlock below could not run
                conn.rollback()
            # the dashboards' change stamp, BEFORE the unlock (so the next holder's writes stamp after ours)
            _stamp_company(conn, self.security_id)
            was_idle = _is_idle(conn)
            conn.execute(
                "SELECT pg_advisory_unlock(%s, %s), pg_advisory_unlock_shared(%s, %s)",
                (
                    COMPANY_LOCK_NAMESPACE,
                    company_key(self.security_id),
                    FACT_GATE_NAMESPACE,
                    FACT_GATE_ID,
                ),
            )
            if was_idle:
                conn.rollback()  # end the transaction the unlock opened; the unlock itself stands
        except Exception:  # noqa: BLE001 — the session's end releases the lock regardless
            _log.warning(
                "company lock: explicit unlock failed for %s (it ends with the session)",
                self.security_id,
                exc_info=True,
            )  # quiet: the session's end releases the lock

    def __enter__(self) -> CompanyLock:
        return self

    def __exit__(self, *exc: object) -> None:
        self.release()


def _stamp_company(conn: psycopg.Connection, security_id: UUID) -> None:
    """Append ``security_id``'s change stamp as part of a lock release. Never raises and never ends
    or poisons a caller's transaction: a SAVEPOINT inside an open one, its own short transaction
    otherwise. A failure is a warning and an issue-log report, never a blocked unlock."""
    try:
        with conn.transaction():
            mark_changed(conn, [security_id])
    except Exception as exc:  # noqa: BLE001 — a stamp never blocks the unlock or fails the writer
        _log.warning(
            "company lock: change stamp failed for %s — dashboards may show this company stale until "
            "the next pass",
            security_id,
            exc_info=True,
        )
        # only enqueues (never raises, never touches ``conn``): the steward sees it on the issue log
        ops_issue.report("change_stamp_failed", security_id=security_id, message=type(exc).__name__)


def _is_idle(conn: psycopg.Connection) -> bool:
    """No transaction open (and not autocommit): an attempt opens one only for the lock call, so it may end
    it at once. An OPEN caller transaction is never ended here — that is the caller's to commit."""
    return not conn.autocommit and conn.info.transaction_status == TransactionStatus.IDLE


def _try_both(conn: psycopg.Connection, security_id: UUID) -> tuple[bool, bool]:
    """ONE attempt: the gate (shared) first, then the company (exclusive) — the lock order. Both or neither:
    a held gate with a busy company is given back at once. Returns ``(gate_ok, company_ok)``."""
    key = company_key(security_id)
    was_idle = _is_idle(conn)
    try:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                "SELECT pg_try_advisory_lock_shared(%s, %s) AS got",
                (FACT_GATE_NAMESPACE, FACT_GATE_ID),
            )
            gate_ok = bool(cur.fetchone()["got"])
            company_ok = False
            if gate_ok:
                cur.execute(
                    "SELECT pg_try_advisory_lock(%s, %s) AS got", (COMPANY_LOCK_NAMESPACE, key)
                )
                company_ok = bool(cur.fetchone()["got"])
                if not company_ok:
                    cur.execute(
                        "SELECT pg_advisory_unlock_shared(%s, %s)",
                        (FACT_GATE_NAMESPACE, FACT_GATE_ID),
                    )
    finally:
        if was_idle and not conn.closed:
            conn.rollback()  # session locks survive a rollback; the attempt's transaction does not linger
    return gate_ok, company_ok


def acquire_company_lock(
    conn: psycopg.Connection,
    security_id: UUID,
    *,
    wait_s: float,
    poll_s: float = DEFAULT_POLL_S,
) -> CompanyLock:
    """Take ``security_id``'s company lock (and the fact-writer gate, shared) on ``conn``'s session,
    re-trying for up to ``wait_s`` seconds (``wait_s <= 0`` = one attempt). Raises
    ``CompanyLockBusy``, nothing held, when the wait runs out. Re-entrant: release once per
    acquisition."""
    start = time.monotonic()
    while True:
        gate_ok, company_ok = _try_both(conn, security_id)
        if gate_ok and company_ok:
            return CompanyLock(conn, security_id, waited_s=time.monotonic() - start)
        waited = time.monotonic() - start
        if waited >= wait_s:
            if not gate_ok:
                raise CompanyLockBusy(security_id, describe_gate_holder(conn), waited, gate=True)
            raise CompanyLockBusy(security_id, describe_company_holder(conn, security_id), waited)
        time.sleep(max(0.0, min(poll_s, wait_s - waited)))


_HOLDER_SQL = """SELECT a.pid, a.application_name, a.backend_start, l.mode
                   FROM pg_locks l JOIN pg_stat_activity a ON a.pid = l.pid
                  WHERE l.locktype = 'advisory' AND l.granted
                    AND l.classid = %s AND l.objid = %s AND l.objsubid = 2
                    AND l.database = (SELECT oid FROM pg_database WHERE datname = current_database())
                    AND l.pid <> pg_backend_pid() {mode}
                  ORDER BY a.backend_start LIMIT 1"""


def _describe(conn: psycopg.Connection, classid: int, objid: int, mode: str = "") -> str | None:
    was_idle = _is_idle(conn)
    try:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(_HOLDER_SQL.format(mode=mode), (classid, objid))
            row = cur.fetchone()
    except Exception:  # noqa: BLE001 — a descriptive read never changes the outcome
        return None  # quiet: the busy error is still raised, without naming the holder
    finally:
        if was_idle and not conn.closed:
            try:
                conn.rollback()
            except Exception:  # noqa: BLE001
                pass  # quiet: a broken connection; the caller's next statement says so
    if row is None:
        return None
    app = row["application_name"] or "unnamed session"
    since = row["backend_start"].isoformat() if row["backend_start"] else "unknown"
    return f"pid {row['pid']} ({app}, connected {since})"


def describe_company_holder(conn: psycopg.Connection, security_id: UUID) -> str | None:
    """Who holds ``security_id``'s company lock right now (another session), as a plain-English line — or
    ``None`` when nobody does or it cannot be read. READ-ONLY (``pg_locks`` x ``pg_stat_activity``).
    """
    return _describe(conn, COMPANY_LOCK_NAMESPACE, _as_oid(company_key(security_id)))


def describe_gate_holder(conn: psycopg.Connection) -> str | None:
    """Who holds the fact-writer gate EXCLUSIVELY (a repair) right now, or ``None``. READ-ONLY."""
    return _describe(conn, FACT_GATE_NAMESPACE, FACT_GATE_ID, "AND l.mode = 'ExclusiveLock'")


def describe_gate_writers(conn: psycopg.Connection) -> str | None:
    """Who holds the fact-writer gate SHARED (a company writer mid-company) right now — the first of them —
    or ``None``. READ-ONLY. What a repair waiting for the gate names when the writers do not drain.
    """
    return _describe(conn, FACT_GATE_NAMESPACE, FACT_GATE_ID, "AND l.mode = 'ShareLock'")
