"""The per-test database reset: every table that ``TRUNCATE <roots> CASCADE`` would empty, left empty.

``TRUNCATE`` replaces the files of every table it reaches and all their indexes, which takes seconds for a few
rows. ``reset_tables`` deletes from the tables that hold anything and vacuums them, which leaves the same empty
heaps in milliseconds, and runs the ``TRUNCATE`` itself whenever that would not do the same job. It is as
destructive as the truncate, so it asks the server first that it is on a test database, every time.
"""

from __future__ import annotations

import os
from collections.abc import Sequence

import psycopg
from psycopg import sql
from psycopg.pq import TransactionStatus
from psycopg.rows import tuple_row

from db.testdb import assert_test_database, refuse_real_database

FAST = "deleted and vacuumed"
CLEAN = "already empty"
LOCKED = "truncated: another session held a lock"
NOT_EMPTY = "truncated: a table was not empty after the vacuum"
NOT_SUPERUSER = "truncated: the role is not a superuser"

# How each reset of this process went, and one line per truncate: what the server showed when the reset chose it,
# then the test it ran for and the one reset before it. The tests say when it happened, not who caused it: a
# background worker (autovacuum) can hold the lock too. ``tests/conftest.py`` prints both at the end of the run.
outcomes: dict[str, int] = {}
truncated: list[str] = []
_last_test = "no earlier reset"

# The tables ``TRUNCATE <roots> CASCADE`` reaches (the roots and whatever references them, at any depth), each with
# whether it holds anything (heap or toast, dead rows included) and the other sessions with a lock on it (NULL for
# none). ``snapshots`` is every other session whose snapshot can keep a dead row of this database. Both are read
# with the state they explain, because a later query can find the session gone.
_STATE = r"""
WITH RECURSIVE reached(oid) AS (
    SELECT to_regclass(r)::oid FROM unnest(%s::text[]) AS r
    UNION
    SELECT k.conrelid FROM pg_constraint k JOIN reached ON k.confrelid = reached.oid WHERE k.contype = 'f'
), session AS MATERIALIZED (
    SELECT pid, datid, backend_xmin,
           format('%%s pid %%s, %%s, query started %%s: %%s', coalesce(backend_type, 'unknown backend'), pid,
                  coalesce(state, 'no state'), coalesce(to_char(query_start, 'HH24:MI:SS.MS'), 'unknown'),
                  left(regexp_replace(coalesce(query, ''), '\s+', ' ', 'g'), 100)) AS who
    FROM pg_stat_activity WHERE pid <> pg_backend_pid()
), locked AS MATERIALIZED (
    SELECT l.relation,
           array_agg(format('%%s %%s by %%s', l.mode, CASE WHEN l.granted THEN 'held' ELSE 'awaited' END,
                            coalesce(s.who, format('pid %%s, already gone', l.pid))) ORDER BY l.pid, l.mode) AS lockers
    FROM pg_locks l LEFT JOIN session s ON s.pid = l.pid
    WHERE l.locktype = 'relation' AND l.pid <> pg_backend_pid()
      AND l.database = (SELECT oid FROM pg_database WHERE datname = current_database())
    GROUP BY l.relation
)
SELECT n.nspname, c.relname,
       pg_relation_size(c.oid) > 0
           OR (c.reltoastrelid <> 0 AND pg_relation_size(c.reltoastrelid) > 0) AS holds_data,
       locked.lockers,
       current_setting('is_superuser') = 'on' AS superuser,
       (SELECT array_agg(who ORDER BY pid) FROM session
        WHERE backend_xmin IS NOT NULL
          AND (datid IS NULL OR datid = (SELECT oid FROM pg_database WHERE datname = current_database()))
       ) AS snapshots
FROM reached LEFT JOIN pg_class c ON c.oid = reached.oid LEFT JOIN pg_namespace n ON n.oid = c.relnamespace
LEFT JOIN locked ON locked.relation = c.oid
ORDER BY c.relname
"""


def _state(conn: psycopg.Connection, roots: Sequence[str]) -> list[tuple]:
    with conn.cursor(row_factory=tuple_row) as cur:
        return cur.execute(_STATE, (list(roots),)).fetchall()


def _names(rows: list[tuple]) -> sql.Composed:
    return sql.SQL(", ").join(sql.Identifier(r[0], r[1]) for r in rows)


def reached_tables(conn: psycopg.Connection, roots: Sequence[str]) -> set[str]:
    """The names of the tables a reset of ``roots`` empties."""
    return {r[1] for r in _state(conn, roots)}


def reset_tables(conn: psycopg.Connection, roots: Sequence[str]) -> str:
    """Empty ``roots`` and every table that references them, at any depth; committed on return. Returns which way
    it went (one of the constants above). ``conn`` must have no open transaction.

    The truncate runs instead when another session holds a lock on any of the tables (it waits for that session,
    so a leftover writer cannot add a row after the reset), when a table still holds something after the vacuum
    (a leftover session's old snapshot keeps its dead rows), and when the role may not switch the triggers off.
    """
    if conn.info.transaction_status != TransactionStatus.IDLE:
        raise RuntimeError("reset_tables: commit or roll back the open transaction first")
    assert_test_database(conn)
    autocommit = conn.autocommit
    conn.autocommit = True  # VACUUM cannot run inside a transaction
    try:
        outcome, seen = _reset(conn, roots)
    finally:
        conn.autocommit = autocommit
    _record(outcome, seen)
    return outcome


def _reset(conn: psycopg.Connection, roots: Sequence[str]) -> tuple[str, str]:
    """How the reset went, and for a truncate what the server showed when it was chosen."""
    tables = _state(conn, roots)
    if any(name is None for _, name, *_ in tables):
        raise RuntimeError(f"reset_tables: a table is missing from this database: {list(roots)}")
    if any(t[3] for t in tables):
        return _truncate(conn, roots, LOCKED), _lockers(tables)
    if not all(t[4] for t in tables):
        return _truncate(conn, roots, NOT_SUPERUSER), "session_replication_role needs one"
    full = [t for t in tables if t[2]]
    if not full:
        return CLEAN, ""
    with conn.transaction():
        # no trigger runs on a DELETE below: not the foreign keys (every referencing table is in the set) and not
        # the ones that forbid a delete, which a truncate does not fire either
        conn.execute("SET LOCAL session_replication_role = replica")
        conn.execute(
            sql.SQL("; ").join(sql.SQL("DELETE FROM {}").format(_names([t])) for t in full)
        )
    conn.execute(sql.SQL("VACUUM (INDEX_CLEANUP ON, TRUNCATE ON) {}").format(_names(full)))
    left = [t for t in _state(conn, roots) if t[2]]
    if left:
        # a holder can end while the vacuum runs, so the ones seen before the delete are named too
        seen = (
            f"{', '.join(t[1] for t in left)}; sessions with a snapshot before the delete: {_some(tables[0][5])}; "
            f"after the vacuum: {_some(left[0][5])}"
        )
        if any(t[3] for t in left):
            seen += f"; locks: {_lockers(left)}"
        return _truncate(conn, roots, NOT_EMPTY), seen
    return FAST, ""


def _lockers(tables: list[tuple]) -> str:
    return _some([f"{t[1]}: {locker}" for t in tables for locker in t[3] or ()])


def _some(items: Sequence[str] | None) -> str:
    """The first few of ``items``; one session can hold a lock on every table."""
    items = items or ["none seen"]
    more = f" (and {len(items) - 3} more)" if len(items) > 3 else ""
    return " | ".join(items[:3]) + more


def _truncate(conn: psycopg.Connection, roots: Sequence[str], why: str) -> str:
    names = sql.SQL(", ").join(sql.Identifier(r) for r in roots)
    conn.execute(sql.SQL("TRUNCATE {} CASCADE").format(names))
    return why


def _record(outcome: str, seen: str) -> None:
    global _last_test
    test = os.environ.get("PYTEST_CURRENT_TEST", "?").removesuffix(" (setup)")
    outcomes[outcome] = outcomes.get(outcome, 0) + 1
    if outcome not in (FAST, CLEAN):
        truncated.append(f"{outcome}: {seen} (reset for {test}, the one before for {_last_test})")
    _last_test = test


def reset_users(conn: psycopg.Connection) -> None:
    """Empty the accounts and everything that hangs off one (sessions, tokens, grants, flags), which the ``db``
    fixture keeps. Commits what ``conn`` has open, once the server says it is on a test database."""
    refuse_real_database(conn)
    conn.commit()
    reset_tables(conn, ("app_user",))
