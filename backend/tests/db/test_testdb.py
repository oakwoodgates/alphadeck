"""Meta-tests for the per-worktree test-DB resolver (``db/testdb.py``).

These call the pure functions DIRECTLY (never re-invoke ``pytest_configure``, which would abort the live
session). Env is set via ``monkeypatch`` (auto-restored); ``_worktree_root`` is faked via
``monkeypatch.setattr`` so the derived hash is deterministic and no git call is made. The single most
important case is ``test_hard_guard_rejects_non_test_names`` — the fail-closed guard that prevents the
2026-07-21 truncation of the real database.

The smoke at the end (``test_hook_lands_on_test_db`` / ``test_ensure_test_db_is_idempotent``) uses the ``db``
fixture, so it needs the tests' Postgres, exactly like the rest of the DB suite.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
import subprocess
import sys
from types import SimpleNamespace

import psycopg
import pytest

from db import testdb
from db.session import DEFAULT_DATABASE_URL
from tests.source_tree import REPO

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


def test_a_pin_on_the_maintenance_database_is_refused(monkeypatch):
    """It passes the prefix, and a suite on it would migrate the database every worktree creates its own from."""
    monkeypatch.setenv("ALPHADECK_TEST_DB", testdb.TEST_MAINTENANCE_DB)
    with pytest.raises(RuntimeError, match="maintenance database"):
        testdb.resolve_test_db_name()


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


# ---- test_db_url: the constant server, name derived + guarded ----


@pytest.mark.parametrize("ambient", [None, DEFAULT_DATABASE_URL, "postgresql://u:p@h:5599/x"])
def test_the_environment_never_picks_the_server(monkeypatch, ambient):
    monkeypatch.delenv("ALPHADECK_TEST_DB", raising=False)
    monkeypatch.delenv("PYTEST_XDIST_WORKER", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    if ambient:
        monkeypatch.setenv("DATABASE_URL", ambient)
    monkeypatch.setattr(testdb, "_worktree_root", lambda: "/root")
    h = hashlib.sha1(b"/root").hexdigest()[:8]
    assert testdb.test_db_url() == (
        f"postgresql://alphadeck_test:alphadeck_test@localhost:5599/alphadeck_test_{h}"
    )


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
    monkeypatch.setattr(testdb, "TEST_SERVER_URL", f"postgresql://u:p@h:5599/maint?{query}")
    with pytest.raises(RuntimeError, match="refusing to build the test database URL"):
        testdb.test_db_url()


def test_test_db_url_keeps_a_harmless_query(monkeypatch):
    monkeypatch.setenv("ALPHADECK_TEST_DB", "alphadeck_test_x")
    monkeypatch.setattr(testdb, "TEST_SERVER_URL", "postgresql://u:p@h:5599/maint?sslmode=disable")
    assert testdb.test_db_url() == "postgresql://u:p@h:5599/alphadeck_test_x?sslmode=disable"


def test_test_db_url_refuses_a_url_libpq_cannot_parse(monkeypatch):
    monkeypatch.setenv("ALPHADECK_TEST_DB", "alphadeck_test_x")
    monkeypatch.setattr(testdb, "TEST_SERVER_URL", "postgresql://u:p@h:5599/maint?DBNAME=alphadeck")
    with pytest.raises(RuntimeError, match="does not parse"):
        testdb.test_db_url()


# ---- a real stack's port is refused before any connection ----

_LAST = testdb.REAL_SERVER_PORTS[-1]


# A server address that leads nowhere: a local socket in a folder that does not exist. Every test below that could
# dial uses it with a real stack's PORT, so if the guard (or any part of psycopg) is not what the test expects, the
# connect fails on this machine and no server is asked. Nothing here stubs psycopg.
_NOWHERE = "postgresql://nobody@/none?host=/alphadeck-no-such-dir&port={}"


@pytest.fixture
def nowhere(monkeypatch):
    """``_NOWHERE`` at a port, with the one variable that would send libpq to another address removed."""
    monkeypatch.delenv("PGHOSTADDR", raising=False)
    return _NOWHERE.format


_ENTRY_POINTS = {
    "psycopg.connect": lambda *a, **k: psycopg.connect(*a, **k),
    "Connection.connect": lambda *a, **k: psycopg.Connection.connect(*a, **k),
    "AsyncConnection.connect": lambda *a, **k: _run(_opened(*a, **k)),
}


def _run(coro):
    # psycopg refuses Windows' default event loop
    with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
        return runner.run(coro)


async def _opened(*a, **k):
    return await psycopg.AsyncConnection.connect(*a, **k)


@pytest.mark.parametrize("entry", _ENTRY_POINTS)
def test_every_connect_refuses_a_real_stacks_port(nowhere, entry):
    """The live hook put the guard on each entry point. The last connect shows what a dial looks like here, so a
    refusal is told apart from one."""
    connect = _ENTRY_POINTS[entry]
    with pytest.raises(RuntimeError, match="belongs to a real stack"):
        connect(nowhere(5544))
    with pytest.raises(RuntimeError, match="belongs to a real stack"):
        connect(nowhere(5599), port=_LAST)  # the argument wins over the URL
    with pytest.raises(psycopg.OperationalError, match="alphadeck-no-such-dir"):
        connect(nowhere(5599), autocommit=True)


def test_the_guard_refuses_before_it_calls_psycopg():
    called = []
    guarded = testdb._guarded(lambda cls, conninfo, **kwargs: called.append((conninfo, kwargs)))
    with pytest.raises(RuntimeError, match="belongs to a real stack"):
        guarded(None, DEFAULT_DATABASE_URL)
    assert called == []
    guarded(None, "host=h port=5599", autocommit=True)
    assert called == [("host=h port=5599", {"autocommit": True})]


def test_code_that_falls_back_to_the_default_url_cannot_reach_prod(nowhere, monkeypatch):
    from db import session

    with pytest.raises(RuntimeError, match="port 5544 belongs to a real stack"):
        testdb.refuse_real_server(
            session.DEFAULT_DATABASE_URL
        )  # the real default: judged, never dialed
    monkeypatch.delenv("DATABASE_URL")
    monkeypatch.setattr(session, "DEFAULT_DATABASE_URL", nowhere(5544))
    assert session.database_url() == nowhere(5544)
    for connect in (session.connect, session.connect_request, session.connect_job):
        with pytest.raises(RuntimeError, match="port 5544 belongs to a real stack"):
            connect()


@pytest.mark.parametrize("port", testdb.REAL_SERVER_PORTS)
def test_each_real_port_is_refused(port):
    with pytest.raises(RuntimeError, match=f"port {port} belongs to a real stack"):
        testdb.refuse_real_server(f"postgresql://u:p@h:{port}/alphadeck_test_x")


@pytest.mark.parametrize(
    "conninfo",
    [
        "host=h port=5544",
        "postgresql://h/alphadeck_test_x?port=5544",
        "postgresql://h:5599/alphadeck_test_x?port=5544",  # libpq lets the query win
        "postgresql://a:5599,b:5544/alphadeck_test_x",  # the second host is tried when the first is down
    ],
)
def test_a_real_port_is_refused_however_it_is_written(conninfo):
    with pytest.raises(RuntimeError, match="port 5544 belongs to a real stack"):
        testdb.refuse_real_server(conninfo)


def test_a_port_from_the_environment_counts_and_an_unknown_one_is_refused(monkeypatch):
    monkeypatch.setenv("PGPORT", "5544")
    with pytest.raises(RuntimeError, match="belongs to a real stack"):
        testdb.refuse_real_server("host=h")
    testdb.refuse_real_server("host=h port=5599")  # named: the environment is not asked
    monkeypatch.delenv("PGPORT")
    testdb.refuse_real_server("host=h")  # 5432, libpq's own default
    with pytest.raises(RuntimeError, match="does not show its port"):
        testdb.refuse_real_server("service=prod")
    monkeypatch.setenv("PGSERVICE", "prod")
    with pytest.raises(RuntimeError, match="does not show its port"):
        testdb.refuse_real_server("host=h")


def test_the_suites_own_url_and_create_are_refused_on_a_real_port(monkeypatch, nowhere):
    """Were the constants ever edited to a real stack's port, the run stops before it connects."""
    monkeypatch.setenv("ALPHADECK_TEST_DB", "alphadeck_test_x")
    url = nowhere(5544)
    monkeypatch.setattr(testdb, "TEST_SERVER_URL", url)
    with pytest.raises(RuntimeError, match="belongs to a real stack"):
        testdb.test_db_url()
    with pytest.raises(RuntimeError, match="belongs to a real stack"):
        testdb.ensure_test_db(url)


# ---- a run from outside tests/, which never loads tests/conftest.py ----

# The child replaces the default URL with ``_NOWHERE`` at prod's port and checks that it took before it connects, so a
# child whose guard is missing (the plugin off, or a venv that predates it) still has no address to reach.
_OUTSIDE = """
import os
import psycopg
import pytest
from db import session

AT_IMPORT = os.environ.pop("DATABASE_URL", "")
NOWHERE = os.environ["NOWHERE"]
session.DEFAULT_DATABASE_URL = NOWHERE
if os.environ.get("WITHOUT_PRIVATE_NAMES"):
    for name in [n for n in vars(psycopg.Connection) if n.startswith("_connect")]:
        delattr(psycopg.Connection, name)

def test_it_is_on_the_test_server():
    assert ":5599/alphadeck_test_" in AT_IMPORT

def test_the_default_url_is_refused():
    assert session.database_url() == NOWHERE
    with pytest.raises(RuntimeError, match="port 5544 belongs to a real stack"):
        session.connect()
"""


def _run_outside(tmp_path, cwd, *args: str, **extra: str) -> str:
    (tmp_path / "test_outside.py").write_text(_OUTSIDE, encoding="utf-8")
    dropped = ("DATABASE_URL", "PYTEST_ADDOPTS", "PGHOSTADDR")
    env = {k: v for k, v in os.environ.items() if k not in dropped}
    r = subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", *args, str(tmp_path)],
        cwd=cwd,
        env={**env, "NOWHERE": _NOWHERE.format(5544), **extra},
        capture_output=True,
        text=True,
        timeout=60,
    )
    return r.stdout


_PLUGIN_OFF = ("-p", "no:alphadeck_db_guard")


@pytest.mark.parametrize("inside_backend", [True, False])
def test_a_run_outside_the_tests_folder_cannot_reach_a_real_stack(tmp_path, inside_backend):
    """Run for real in a child pytest, from ``backend/`` and from the file's own folder. With the plugin switched
    off the same file does dial, at the address that leads nowhere, so the pass is the plugin's doing.
    """
    cwd = REPO / "backend" if inside_backend else tmp_path
    out = _run_outside(tmp_path, cwd)
    assert "2 passed" in out, f"is this venv current? run: bash scripts/ensure-venv.sh\n{out}"
    out = _run_outside(tmp_path, cwd, *_PLUGIN_OFF)
    assert "2 failed" in out and "/alphadeck-no-such-dir/.s.PGSQL.5544" in out, out


def test_the_outside_run_is_safe_whatever_psycopg_calls_its_own_parts(tmp_path):
    """psycopg's private connect methods change between versions, so neither the guard nor this file's safety may
    rest on one. With them gone the guard still refuses, and without the guard no stack is reached.
    """
    gone = {"WITHOUT_PRIVATE_NAMES": "1"}
    out = _run_outside(tmp_path, tmp_path, **gone)
    assert "2 passed" in out, out
    out = _run_outside(tmp_path, tmp_path, *_PLUGIN_OFF, **gone)
    assert "2 failed" in out and "localhost" not in out and "127.0.0.1" not in out, out


# ---- the server is down: an error that names the fix, never a skip ----


def _migrated_with(monkeypatch, create_error, connect_error):
    """Run the session fixture's own body against a server that cannot be reached."""
    from tests import conftest

    def refused():
        raise connect_error

    monkeypatch.setattr(conftest, "connect", refused)
    stash = {conftest.CREATE_DB_ERROR: create_error} if create_error else {}
    return conftest._migrated.__wrapped__(SimpleNamespace(stash=stash))


def test_an_unreachable_server_fails_the_database_tests_and_names_the_fix(monkeypatch):
    down = psycopg.OperationalError("connection refused")
    with pytest.raises(
        pytest.fail.Exception
    ) as exc:  # a skip is another exception, and would escape
        _migrated_with(monkeypatch, None, down)
    assert "bash scripts/test-db.sh up" in str(exc.value)
    assert "localhost:5599" in str(exc.value) and "connection refused" in str(exc.value)


def test_the_error_from_creating_the_database_is_shown_with_the_one_it_caused(monkeypatch):
    create = psycopg.errors.InsufficientPrivilege("permission denied")
    with pytest.raises(pytest.fail.Exception) as exc:
        _migrated_with(monkeypatch, create, psycopg.OperationalError("database does not exist"))
    said = str(exc.value)
    assert said.index("permission denied") < said.index("database does not exist")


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
    assert f"connect_timeout={testdb.TEST_CONNECT_TIMEOUT_S}" in os.environ["DATABASE_URL"]


# ---- smoke on the live server (the db/_migrated fixtures) ----


def test_hook_lands_on_test_db(db):
    """After the live pytest_configure hook, the suite connects to an alphadeck_test* DB, never prod."""
    with db.cursor() as cur:
        cur.execute("SELECT current_database()")
        current = cur.fetchone()["current_database"]
    assert current.startswith("alphadeck_test")  # the override reached the fixture's connection
    assert current != "alphadeck"  # never prod
    assert (db.info.port, db.info.user) == (testdb.TEST_PORT, testdb.TEST_USER)  # its own server


def test_ensure_test_db_is_idempotent(_migrated):
    """A second ensure_test_db on the already-created DB is a no-op (DuplicateDatabase swallowed, no raise)."""
    testdb.ensure_test_db(testdb.test_db_url())
