"""The per-test database reset (``tests/db_reset.py``) leaves what ``TRUNCATE ... CASCADE`` leaves, for the same
tables, and never runs on anything but a test database."""

from __future__ import annotations

import time
import uuid

import psycopg
import pytest
from psycopg.pq import TransactionStatus

from db.session import DEFAULT_TENANT_ID, connect
from db.testdb import assert_test_database
from tests import db_reset
from tests.conftest import RESET_ROOTS
from tests.db_reset import CLEAN, FAST, LOCKED, NOT_EMPTY, NOT_SUPERUSER, reset_tables

_FILES = """SELECT relname, relfilenode::bigint AS file FROM pg_class
            WHERE relkind = 'r' AND relnamespace = 'public'::regnamespace"""
_HEAPS = """SELECT c.relname, pg_relation_size(c.oid) + CASE WHEN c.reltoastrelid = 0 THEN 0
                       ELSE pg_relation_size(c.reltoastrelid) END AS bytes
            FROM pg_class c WHERE c.relkind = 'r' AND c.relnamespace = 'public'::regnamespace"""


def _no_autovacuum_worker(conn) -> None:
    """Return once no autovacuum worker is in this database."""
    deadline = time.monotonic() + 60
    while conn.execute(
        "SELECT 1 FROM pg_stat_activity WHERE backend_type = 'autovacuum worker' AND datname = current_database()"
    ).fetchone():
        assert time.monotonic() < deadline, "an autovacuum worker stayed in the test database"
        time.sleep(0.02)


@pytest.fixture(scope="module")
def _autovacuum_off(_migrated):
    """These tests assert which way a reset went, and a worker that locks one of the tables or holds a snapshot
    changes that. So autovacuum is off on this database's tables while this file runs. No migration sets the
    option, so taking it away is the way back, also after a run that was killed here."""
    conn = connect()
    assert_test_database(conn)
    conn.autocommit = True
    tables = [
        r["t"]
        for r in conn.execute(
            "SELECT oid::regclass::text AS t FROM pg_class "
            "WHERE relkind = 'r' AND relnamespace = 'public'::regnamespace"
        )
    ]

    def alter(change: str) -> None:
        conn.execute("; ".join(f"ALTER TABLE {t} {change}" for t in tables))

    try:
        alter("SET (autovacuum_enabled = false)")
        _no_autovacuum_worker(conn)  # one that read the options before the change
        yield
    finally:
        alter("RESET (autovacuum_enabled)")
        conn.close()


@pytest.fixture
def db(_autovacuum_off, db, monkeypatch):
    """The suite's connection, whose VACUUM starts with no worker in the database: one still visits the system
    catalogs, and its snapshot would keep the rows just deleted."""
    execute = db.execute

    def when_no_worker(query, *args, **kwargs):
        text = query if isinstance(query, str) else query.as_string(db)
        if text.startswith("VACUUM"):
            _no_autovacuum_worker(db)
        return execute(query, *args, **kwargs)

    monkeypatch.setattr(db, "execute", when_no_worker)
    return db


@pytest.fixture(autouse=True)
def _own_outcomes(monkeypatch):
    """The resets this file forces are not the suite's: the run's summary leaves them out."""
    monkeypatch.setattr(db_reset, "outcomes", {})
    monkeypatch.setattr(db_reset, "truncated", [])


def _security(conn, name: str = "Reset Test Inc") -> uuid.UUID:
    sid = uuid.uuid4()
    conn.execute(
        "INSERT INTO security_master (id, tenant_id, ticker, name, cik, valid_from) "
        "VALUES (%s, %s, 'RSET', %s, '0000999001', '2026-01-01')",
        (sid, DEFAULT_TENANT_ID, name),
    )
    return sid


def _files(conn) -> dict[str, int]:
    return {r["relname"]: r["file"] for r in conn.execute(_FILES)}


def _heaps(conn) -> dict[str, int]:
    return {r["relname"]: r["bytes"] for r in conn.execute(_HEAPS)}


def _rows(conn) -> int:
    return conn.execute("SELECT count(*) AS n FROM security_master").fetchone()["n"]


@pytest.fixture
def other(db):
    """A second session on the same test database."""
    conn = connect()
    yield conn
    conn.close()


def test_it_empties_exactly_the_tables_the_truncate_empties(db):
    """The truncate gives every table it empties a new file, so the changed files are its reach."""
    computed = db_reset.reached_tables(db, RESET_ROOTS)
    before = _files(db)
    db.execute("TRUNCATE " + ", ".join(RESET_ROOTS) + " CASCADE")
    after = _files(db)
    db.rollback()
    assert computed == {t for t in before if after[t] != before[t]}
    assert "tenant" not in computed and "calls" in computed


def test_every_table_of_the_set_is_left_empty_and_the_rest_is_kept(db):
    """A row in every table of the set that takes a plain one (triggers and foreign keys off, so no row needs a real
    parent), a value stored out of line and an insert that was rolled back: every heap comes back at zero bytes.
    """
    reached = db_reset.reached_tables(db, RESET_ROOTS)
    kept = _heaps(db)
    kept_rows = db.execute("SELECT count(*) AS n FROM tenant").fetchone()["n"]
    db.execute("SET LOCAL session_replication_role = replica")
    columns: dict[str, list[tuple[str, str]]] = {}
    for r in db.execute(
        "SELECT c.relname, a.attname, format_type(a.atttypid, a.atttypmod) AS type "
        "FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid "
        "WHERE c.relname = ANY(%s) AND c.relnamespace = 'public'::regnamespace AND a.attnum > 0 "
        "AND NOT a.attisdropped AND a.attnotnull AND NOT a.atthasdef AND a.attidentity = ''",
        (sorted(reached),),
    ):
        columns.setdefault(r["relname"], []).append((r["attname"], r["type"]))
    unfilled = set()  # a CHECK there wants a real shape
    for table in sorted(reached):
        cols = columns.get(table, [])
        names = ", ".join(f'"{c}"' for c, _ in cols)
        try:
            with db.transaction():
                db.execute(
                    f'INSERT INTO "{table}" ({names}) VALUES ({", ".join(_value(t) for _, t in cols)})'
                )
        except psycopg.errors.CheckViolation:
            unfilled.add(table)
    big = "".join(uuid.uuid4().hex for _ in range(4_000))  # incompressible: stored out of line
    db.execute("SET LOCAL session_replication_role = origin")
    _security(db, big)
    db.commit()
    _security(db)
    db.rollback()

    filled = _heaps(db)
    db.rollback()
    assert {t for t in reached if not filled[t]} <= unfilled
    assert "edition_purge" not in unfilled  # its trigger forbids a delete
    assert len(reached - unfilled) >= 30, sorted(unfilled)
    toast = db.execute(
        "SELECT pg_relation_size(reltoastrelid) AS n FROM pg_class WHERE oid = 'security_master'::regclass"
    ).fetchone()["n"]
    db.rollback()
    assert toast > 0

    assert reset_tables(db, RESET_ROOTS) == FAST
    left = _heaps(db)
    assert {t: n for t, n in left.items() if t in reached and n} == {}
    assert {t: n for t, n in left.items() if t not in reached} == {
        t: n for t, n in kept.items() if t not in reached
    }
    assert db.execute("SELECT count(*) AS n FROM tenant").fetchone()["n"] == kept_rows


def _value(type_: str) -> str:
    """A literal every column of this type takes."""
    base = type_.split("(")[0]
    return {
        "uuid": "gen_random_uuid()",
        "date": "DATE '2026-01-02'",
        "timestamp with time zone": "now()",
        "boolean": "false",
        "jsonb": "'{}'::jsonb",
        "text": "'x'",
        "character varying": "'x'",
        "text[]": "'{}'::text[]",
        "uuid[]": "'{}'::uuid[]",
    }.get(base, "1")


def test_a_clean_database_needs_nothing(db):
    assert reset_tables(db, RESET_ROOTS) == CLEAN


def test_the_triggers_fire_again_after_a_reset(db):
    _security(db)
    db.commit()
    assert reset_tables(db, RESET_ROOTS) == FAST
    assert db.autocommit is False and db.info.transaction_status == TransactionStatus.IDLE
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        db.execute(
            "INSERT INTO security_ticker_history (tenant_id, security_id, old_ticker, new_ticker, source) "
            "VALUES (%s, %s, 'A', 'B', 'test')",
            (DEFAULT_TENANT_ID, uuid.uuid4()),
        )


def test_it_truncates_when_an_old_snapshot_keeps_a_table_from_emptying(db, other):
    """A leftover session that read before the delete: the vacuum may not drop rows it could still see."""
    other.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
    _security(db)
    db.commit()
    other.execute("SELECT 1")  # a snapshot, and no lock on any table
    before = _files(db)["security_master"]
    db.rollback()
    assert reset_tables(db, RESET_ROOTS) == NOT_EMPTY
    assert _files(db)["security_master"] != before and _heaps(db)["security_master"] == 0
    assert db_reset.outcomes[NOT_EMPTY] == 1
    (line,) = db_reset.truncated
    holder = f"client backend pid {other.info.backend_pid}, idle in transaction"
    assert line.startswith(
        f"{NOT_EMPTY}: security_master; sessions with a snapshot before the delete: "
    )
    before, after = line.split("; after the vacuum: ")
    assert holder in before and holder in after
    assert "test_it_truncates_when_an_old_snapshot" in line


def test_it_truncates_and_waits_when_another_session_holds_a_lock(db, other):
    """A leftover session that has only read so far could still write: the truncate waits for it to end."""
    other.execute("SELECT count(*) FROM thesis")
    db.execute("SET lock_timeout = '300ms'")
    db.commit()
    with pytest.raises(psycopg.errors.LockNotAvailable):
        reset_tables(db, RESET_ROOTS)
    assert db.autocommit is False
    _security(other)
    other.commit()  # it wrote after all, and ended
    assert _rows(db) == 1
    db.rollback()
    assert reset_tables(db, RESET_ROOTS) == FAST
    assert _rows(db) == 0


def test_a_lock_is_reported_as_the_reason(db, other, monkeypatch):
    other.execute("SELECT count(*) FROM thesis")
    ran = []
    monkeypatch.setattr(db_reset, "_truncate", lambda conn, roots, why: ran.append(roots) or why)
    assert reset_tables(db, RESET_ROOTS) == LOCKED
    assert ran == [RESET_ROOTS]


def test_a_lock_line_says_which_session_held_what(db, other, monkeypatch):
    """The holder is read with the lock: the session is gone by the time the line is written."""
    other.execute("SELECT count(*) FROM thesis")
    pid = other.info.backend_pid
    monkeypatch.setattr(db_reset, "_truncate", lambda conn, roots, why: other.close() or why)
    assert reset_tables(db, RESET_ROOTS) == LOCKED
    (line,) = db_reset.truncated
    assert f"thesis: AccessShareLock held by client backend pid {pid}, idle in transaction" in line
    assert "SELECT count(*) FROM thesis" in line


def test_a_table_with_only_out_of_line_data_left_is_emptied(db):
    """The heap is at zero bytes and its toast is not, as when only the heap was vacuumed."""
    toast = "SELECT pg_relation_size(reltoastrelid) AS n FROM pg_class WHERE oid = 'security_master'::regclass"
    _security(db, "".join(uuid.uuid4().hex for _ in range(1_000)))
    db.execute("DELETE FROM security_master")
    db.commit()
    db.autocommit = True
    db.execute("VACUUM (PROCESS_TOAST OFF, TRUNCATE ON) security_master")
    heap = db.execute("SELECT pg_relation_size('security_master') AS n").fetchone()["n"]
    assert heap == 0 and db.execute(toast).fetchone()["n"] > 0
    assert reset_tables(db, RESET_ROOTS) == FAST
    assert db.execute(toast).fetchone()["n"] == 0


def test_the_users_reset_keeps_what_the_caller_had_open(db):
    _security(db)
    db_reset.reset_users(db)
    db.rollback()
    assert _rows(db) == 1


def test_a_role_that_cannot_switch_triggers_off_truncates(db, monkeypatch):
    _security(db)
    db.commit()
    real = db_reset._state
    monkeypatch.setattr(
        db_reset, "_state", lambda conn, roots: [(*r[:4], False) for r in real(conn, roots)]
    )
    assert reset_tables(db, RESET_ROOTS) == NOT_SUPERUSER
    assert _rows(db) == 0


def test_an_open_transaction_is_refused(db):
    _security(db)
    with pytest.raises(RuntimeError, match="commit or roll back"):
        reset_tables(db, RESET_ROOTS)
    assert _rows(db) == 1


def test_a_missing_table_is_refused(db):
    with pytest.raises(RuntimeError, match="missing from this database"):
        reset_tables(db, ("thesis", "no_such_table"))


class _OnDatabase:
    """A stand-in connection on a database of the given name: it records every statement and opens no socket."""

    autocommit = False

    class info:  # noqa: N801 - psycopg's attribute name
        transaction_status = TransactionStatus.IDLE

    def __init__(self, name: str) -> None:
        self.name, self.statements = name, []

    def cursor(self, **_):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, query, params=None):
        self.statements.append(query)
        return self

    def fetchone(self):
        return {"current_database": self.name}

    def commit(self):
        self.statements.append("COMMIT")

    def rollback(self):
        pass


@pytest.mark.parametrize("name", ["alphadeck", "alphadeck_dev", "postgres"])
def test_it_refuses_a_database_that_is_not_a_test_database(name):
    conn = _OnDatabase(name)
    with pytest.raises(RuntimeError, match="not a alphadeck_test"):
        reset_tables(conn, RESET_ROOTS)
    assert conn.statements == ["SELECT current_database()"]


@pytest.mark.parametrize("name", ["alphadeck", "alphadeck_dev", "postgres"])
def test_the_users_reset_commits_nothing_on_a_database_that_is_not_a_test_database(name):
    conn = _OnDatabase(name)
    with pytest.raises(RuntimeError, match="not a alphadeck_test"):
        db_reset.reset_users(conn)
    assert conn.statements == ["SELECT current_database()"]  # and no commit
