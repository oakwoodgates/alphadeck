"""Meta-tests for the per-worktree test-DB resolver (``db/testdb.py``).

These call the pure functions DIRECTLY (never re-invoke ``pytest_configure``, which would abort the live
session). Env is set via ``monkeypatch`` (auto-restored); ``_worktree_root`` is faked via
``monkeypatch.setattr`` so the derived hash is deterministic and no git call is made. The single most
important case is ``test_hard_guard_rejects_non_test_names`` — the fail-closed guard that prevents the
2026-07-21 truncation of the real database.

The Postgres-gated smoke (``test_hook_lands_on_test_db`` / ``test_ensure_test_db_is_idempotent``) uses the
``db`` fixture, so it SKIPs when Postgres is unreachable, exactly like the rest of the DB suite.
"""

from __future__ import annotations

import hashlib
import re

import pytest

from db import testdb
from db.session import DEFAULT_DATABASE_URL

# ---- resolve_test_db_name: auto-derive (no env, faked root) ----


def test_auto_derive_shape(monkeypatch):
    monkeypatch.delenv("ALPHADECK_TEST_DB", raising=False)
    monkeypatch.delenv("PYTEST_XDIST_WORKER", raising=False)
    monkeypatch.setattr(testdb, "_worktree_root", lambda: "/some/worktree/root")
    name = testdb.resolve_test_db_name()
    expected = "alphadeck_test_" + hashlib.sha1(b"/some/worktree/root").hexdigest()[:8]
    assert name == expected
    assert re.fullmatch(r"alphadeck_test_[0-9a-f]{8}", name)


def test_pin_wins_over_derivation(monkeypatch):
    monkeypatch.setenv("ALPHADECK_TEST_DB", "alphadeck_test")
    monkeypatch.setattr(testdb, "_worktree_root", lambda: "/ignored")
    assert testdb.resolve_test_db_name() == "alphadeck_test"


def test_xdist_worker_suffix(monkeypatch):
    monkeypatch.delenv("ALPHADECK_TEST_DB", raising=False)
    monkeypatch.setenv("PYTEST_XDIST_WORKER", "gw3")
    monkeypatch.setattr(testdb, "_worktree_root", lambda: "/root")
    base = "alphadeck_test_" + hashlib.sha1(b"/root").hexdigest()[:8]
    assert testdb.resolve_test_db_name() == base + "_gw3"


def test_distinct_roots_give_distinct_names(monkeypatch):
    monkeypatch.delenv("ALPHADECK_TEST_DB", raising=False)
    monkeypatch.delenv("PYTEST_XDIST_WORKER", raising=False)
    monkeypatch.setattr(testdb, "_worktree_root", lambda: "/root/a")
    a = testdb.resolve_test_db_name()
    monkeypatch.setattr(testdb, "_worktree_root", lambda: "/root/b")
    b = testdb.resolve_test_db_name()
    assert a != b  # two worktrees -> two DBs (the isolation proof)


# ---- THE HARD GUARD (the key test) ----


@pytest.mark.parametrize("bad", ["alphadeck", "foo", "alphadeck_prod"])
def test_hard_guard_rejects_non_test_names(monkeypatch, bad):
    """A pin that does not start with ``alphadeck_test`` aborts before any URL/socket — fail-closed."""
    monkeypatch.setenv("ALPHADECK_TEST_DB", bad)
    with pytest.raises(RuntimeError) as exc:
        testdb.resolve_test_db_name()
    msg = str(exc.value)
    assert "must start with" in msg  # names the guard
    assert "2026-07-21" in msg  # names the reason (the 2026-07-21 truncation)
    assert bad in msg


@pytest.mark.parametrize("ok", ["alphadeck_test", "alphadeck_test_x", "alphadeck_test_deadbeef"])
def test_hard_guard_allows_test_names(monkeypatch, ok):
    monkeypatch.setenv("ALPHADECK_TEST_DB", ok)
    assert testdb.resolve_test_db_name() == ok


# ---- _with_dbname: swap only the db-name ----


def test_with_dbname_swaps_only_name():
    url = "postgresql://alphadeck:alphadeck@localhost:5544/alphadeck"
    out = testdb._with_dbname(url, "alphadeck_test_x")
    assert out == "postgresql://alphadeck:alphadeck@localhost:5544/alphadeck_test_x"


def test_with_dbname_preserves_creds_host_port_and_query():
    url = "postgresql://u:p@h:5544/alphadeck?sslmode=require"
    out = testdb._with_dbname(url, "alphadeck_test_x")
    assert out == "postgresql://u:p@h:5544/alphadeck_test_x?sslmode=require"


def test_with_dbname_on_default_url():
    out = testdb._with_dbname(DEFAULT_DATABASE_URL, "alphadeck_test_abc")
    assert out.endswith("/alphadeck_test_abc")
    assert "@localhost:5544/" in out


# ---- test_db_url: host/creds from DATABASE_URL, name swapped + guarded ----


def test_test_db_url_keeps_host_swaps_name(monkeypatch):
    monkeypatch.delenv("ALPHADECK_TEST_DB", raising=False)
    monkeypatch.delenv("PYTEST_XDIST_WORKER", raising=False)
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@h:5544/alphadeck")
    monkeypatch.setattr(testdb, "_worktree_root", lambda: "/root")
    h = hashlib.sha1(b"/root").hexdigest()[:8]
    assert testdb.test_db_url() == f"postgresql://u:p@h:5544/alphadeck_test_{h}"


# ---- the query can name the database: refused (a pure parse, no connection) ----


def test_libpq_lets_a_query_dbname_replace_the_path():
    """WHY the refusal exists: libpq's own parse puts the query's ``dbname`` over the path's."""
    from psycopg.conninfo import conninfo_to_dict

    parsed = conninfo_to_dict("postgresql://u:p@h:5544/alphadeck_test_x?dbname=alphadeck")
    assert parsed["dbname"] == "alphadeck"


@pytest.mark.parametrize(
    "query",
    [
        "dbname=alphadeck",
        "sslmode=disable&dbname=alphadeck",
        "%64bname=alphadeck",  # percent-encoded key: libpq decodes it, so must the check
        "dbname=alphadeck_test_x",  # even one that agrees: the path alone names the database
        "service=prod",
    ],
)
def test_test_db_url_refuses_a_query_that_names_the_database_or_a_service(monkeypatch, query):
    monkeypatch.setenv("ALPHADECK_TEST_DB", "alphadeck_test_x")
    monkeypatch.setenv("DATABASE_URL", f"postgresql://u:p@h:5544/alphadeck?{query}")
    with pytest.raises(RuntimeError, match="refusing to build the test database URL"):
        testdb.test_db_url()


def test_test_db_url_keeps_a_harmless_query(monkeypatch):
    monkeypatch.setenv("ALPHADECK_TEST_DB", "alphadeck_test_x")
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@h:5544/alphadeck?sslmode=disable")
    assert testdb.test_db_url() == "postgresql://u:p@h:5544/alphadeck_test_x?sslmode=disable"


def test_test_db_url_refuses_a_url_libpq_cannot_parse(monkeypatch):
    monkeypatch.setenv("ALPHADECK_TEST_DB", "alphadeck_test_x")
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@h:5544/alphadeck?DBNAME=alphadeck")
    with pytest.raises(RuntimeError, match="does not parse"):
        testdb.test_db_url()


# ---- assert_test_database: where the session actually landed ----


class _OnDatabase:
    """A stand-in connection that answers ``current_database()`` with a fixed name (no socket)."""

    def __init__(self, name: str):
        self.name, self.rolled_back = name, False

    def cursor(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, query):
        assert query == "SELECT current_database()"

    def fetchone(self):
        return {"current_database": self.name}

    def rollback(self):
        self.rolled_back = True


@pytest.mark.parametrize("name", ["alphadeck", "alphadeck_dev", "postgres"])
def test_assert_test_database_raises_on_a_real_database(name):
    with pytest.raises(RuntimeError, match="Nothing was migrated or truncated"):
        testdb.assert_test_database(_OnDatabase(name))


def test_assert_test_database_passes_a_test_database_and_ends_its_read():
    conn = _OnDatabase("alphadeck_test_ab12cd34_gw1")
    assert testdb.assert_test_database(conn) == "alphadeck_test_ab12cd34_gw1"
    assert conn.rolled_back


def test_assert_test_database_on_the_live_connection(db):
    from psycopg.pq import TransactionStatus

    assert testdb.assert_test_database(db).startswith(testdb.TEST_DB_PREFIX)
    assert db.info.transaction_status == TransactionStatus.IDLE


def test_the_migrated_fixture_checks_the_database_before_it_migrates():
    """The session fixture's first act on its connection is the check (read off its source: re-running a
    session fixture inside a session is not possible)."""
    import inspect

    from tests import conftest

    src = inspect.getsource(conftest._migrated.__wrapped__)
    assert 0 < src.index("assert_test_database(conn)") < src.index("apply_migrations(conn)")
    assert "docker compose" not in src  # the skip gives no command


# ---- with_connect_timeout: the test URL's bound on a stalled connect ----


def test_with_connect_timeout_adds_the_bound():
    url = "postgresql://u:***@h:5544/alphadeck_test_ab12cd34"
    assert (
        testdb.with_connect_timeout(url) == f"{url}?connect_timeout={testdb.TEST_CONNECT_TIMEOUT_S}"
    )
    assert testdb.with_connect_timeout(url, 7).endswith("?connect_timeout=7")


def test_with_connect_timeout_keeps_an_existing_query_and_never_overrides_one():
    base = "postgresql://u:***@h:5544/alphadeck_test_x"
    assert testdb.with_connect_timeout(base + "?sslmode=disable", 9) == (
        base + "?sslmode=disable&connect_timeout=9"
    )
    pinned = base + "?connect_timeout=3"
    assert testdb.with_connect_timeout(pinned, 9) == pinned


def test_the_live_suite_url_carries_the_connect_timeout():
    """The conftest hook exported it: every ``connect()`` in this session is bounded (no Postgres needed)."""
    import os

    assert f"connect_timeout={testdb.TEST_CONNECT_TIMEOUT_S}" in os.environ["DATABASE_URL"]


# ---- Postgres-gated smoke (uses the db/_migrated fixtures -> skips if Postgres is unreachable) ----


def test_hook_lands_on_test_db(db):
    """After the live pytest_configure hook, the suite connects to an alphadeck_test* DB, never prod."""
    with db.cursor() as cur:
        cur.execute("SELECT current_database()")
        current = cur.fetchone()["current_database"]
    assert current.startswith("alphadeck_test")  # the override reached the fixture's connection
    assert current != "alphadeck"  # never prod


def test_ensure_test_db_is_idempotent(_migrated):
    """A second ensure_test_db on the already-created DB is a no-op (DuplicateDatabase swallowed, no raise)."""
    testdb.ensure_test_db(testdb.test_db_url())
