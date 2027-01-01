"""The tests' own Postgres server and the per-worktree database on it, so a test run never reaches a real one.

The server is a constant of this module: one container apart from every stack (``scripts/test-db.sh``), signed in to
with a login no real stack has. ``DATABASE_URL`` in the environment never picks it. Every worktree shares it, each
with databases of its own.

The guards, in the order a run meets them:

- ``resolve_test_db_name``: the name must start with ``alphadeck_test`` and is never the maintenance database.
- ``test_db_url``: the URL's query may not name ``dbname`` or ``service`` (libpq lets the query win over the path).
- ``refuse_real_server``: no connect to a port a real stack publishes on the host. Host ports only: a stack's 5432
  inside its own container or network is not refused.
- ``assert_test_database``: the server itself says which database a connection landed on.

Importing this module opens no connection."""

from __future__ import annotations

import hashlib
import os
import subprocess
from pathlib import Path
from urllib.parse import parse_qs, urlsplit, urlunsplit

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict

TEST_DB_PREFIX = "alphadeck_test"  # the ONLY prefix the hard guard permits; defined once, here
# The one test server. ``scripts/test-db.sh`` makes it with the same values, so change both together.
TEST_HOST = "localhost"
TEST_PORT = 5599
TEST_USER = "alphadeck_test"
TEST_PASSWORD = "alphadeck_test"
TEST_MAINTENANCE_DB = (
    "alphadeck_test_maint"  # where CREATE DATABASE is sent from; never a suite's own
)
TEST_SERVER_URL = (
    f"postgresql://{TEST_USER}:{TEST_PASSWORD}@{TEST_HOST}:{TEST_PORT}/{TEST_MAINTENANCE_DB}"
)
START_COMMAND = "bash scripts/test-db.sh up"
# Every host port a real stack's Postgres can have: prod 5544, dev 5545, sig 5546, a fork's slot 3 to 9.
REAL_SERVER_PORTS = range(5544, 5554)
TEST_CONNECT_TIMEOUT_S = (
    15  # bounds a TEST connection when the Docker loopback stalls (a healthy connect: ms)
)


def _worktree_root() -> str:
    """The physical checkout root, stable per worktree.

    ``git rev-parse --show-toplevel`` returns the LINKED worktree's own root (not the main checkout), so two
    worktrees hash to two names -> two DBs; the root is stable across branch switches within a worktree
    (unlike a branch name). Falls back to ``Path.cwd()`` when git is absent/errors (pytest runs from
    ``backend/``, a stable path).
    """
    try:
        r = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if r.returncode == 0 and r.stdout.strip():
            return r.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass  # quiet: no git here; the working directory names the database instead
    return str(Path.cwd())


def resolve_test_db_name() -> str:
    """Resolve the per-worktree test DB name, then hard-guard it (fail-closed). An explicit
    ``ALPHADECK_TEST_DB`` pin wins (serial runs only: a pin skips the worker suffix); otherwise a
    name stable per worktree from a hash of its root, plus a ``PYTEST_XDIST_WORKER`` suffix. On both
    paths the name must start with ``alphadeck_test`` or this raises, and so does a pin on the maintenance
    database, which no suite may migrate or empty."""
    name = os.environ.get("ALPHADECK_TEST_DB")  # 1. explicit pin wins (serial runs only)
    if not name:
        root = _worktree_root()  # 2. auto-derive, stable per worktree
        name = f"{TEST_DB_PREFIX}_" + hashlib.sha1(root.encode()).hexdigest()[:8]
        worker = os.environ.get(
            "PYTEST_XDIST_WORKER"
        )  # within-run parallelism -> its own DB (future-proof)
        if worker:
            name += "_" + worker
    if not name.startswith(TEST_DB_PREFIX):  # 3. THE HARD GUARD — fail-closed, always
        raise RuntimeError(
            f"refusing to run the DB suite against {name!r} — the test DB name must start with "
            f"{TEST_DB_PREFIX!r} (this guard exists because an un-guarded run TRUNCATED the real "
            "database on 2026-07-21). Set ALPHADECK_TEST_DB to an alphadeck_test* name, or unset it to auto-derive."
        )
    if name == TEST_MAINTENANCE_DB:
        raise RuntimeError(
            f"refusing to run the DB suite against {name!r}: it is the test server's maintenance database. "
            "Unset ALPHADECK_TEST_DB to auto-derive."
        )
    return name


def _with_dbname(url: str, name: str) -> str:
    """Swap ONLY the URL's db-name (the path segment); keep scheme/host/port/creds/query intact."""
    p = urlsplit(url)
    return urlunsplit((p.scheme, p.netloc, "/" + name, p.query, p.fragment))


_DB_NAMING_PARAMS = (
    "dbname",
    "service",
)  # query parameters that can pick the database or the server


def _refuse_db_override(url: str, name: str) -> None:
    """Raise unless ``url`` connects to ``name`` by its PATH alone. A pure parse (libpq's own, through
    ``conninfo_to_dict``): no connection. A ``dbname`` in the query replaces the path's name, and a ``service``
    reads connection settings from a file this module cannot see; both are refused, and so is a URL libpq
    cannot parse."""
    try:
        parsed = conninfo_to_dict(url)
    except psycopg.ProgrammingError as exc:
        raise RuntimeError(
            f"refusing to build the test database URL: it does not parse ({exc})"
        ) from exc
    named = [k for k in _DB_NAMING_PARAMS if k in parse_qs(urlsplit(url).query)]
    if named or "service" in parsed or parsed.get("dbname") != name:
        what = " and ".join(repr(k) for k in named) or "a parameter"
        raise RuntimeError(
            f"refusing to build the test database URL: its query sets {what}, which can point the "
            f"connection away from {name!r} (libpq reads the query after the path)."
        )


def _ports(conninfo: str, kwargs: dict) -> list[int] | None:
    """The ports a connect with these arguments would try, as libpq picks them: the argument, then the URL or
    keyword string, then ``PGPORT``, then 5432. ``None`` when a ``service`` picks the port from a file this
    module cannot see, or when a port is not a number."""
    parsed = {**conninfo_to_dict(conninfo), **{k: v for k, v in kwargs.items() if v is not None}}
    port = parsed.get("port")
    if port is None:
        if parsed.get("service") or os.environ.get("PGSERVICE"):
            return None
        port = os.environ.get("PGPORT") or 5432
    try:
        return [int(p) if p.strip() else 5432 for p in str(port).split(",")]  # one per host
    except ValueError:
        return None  # quiet: the caller refuses the connect and says so


def refuse_real_server(conninfo: str = "", **kwargs) -> None:
    """Raise when a connect with these arguments could reach a real stack's Postgres, by its port, whatever the
    host, login or database. The ports are those published on the host (``REAL_SERVER_PORTS``); 5432, the port inside
    a container, passes. Takes what ``psycopg.connect`` takes and opens nothing. A port it cannot tell is
    refused too."""
    ports = _ports(conninfo, kwargs)
    if ports is None:
        raise RuntimeError("refusing to connect from a test: the connection does not show its port")
    real = [p for p in ports if p in REAL_SERVER_PORTS]
    if real:
        raise RuntimeError(
            f"refusing to connect from a test: port {real[0]} belongs to a real stack (ports "
            f"{REAL_SERVER_PORTS[0]} to {REAL_SERVER_PORTS[-1]}). The tests' server is on {TEST_PORT}."
        )


def guard_connects() -> None:
    """Put ``refuse_real_server`` in front of every psycopg connect of this process, for its lifetime: code under
    test that falls back to ``db.session``'s default would otherwise reach prod. A pool connects through the same
    two classes. A child process is not covered; it inherits the suite's ``DATABASE_URL``. A second call does
    nothing."""
    if getattr(psycopg.Connection.connect, "refuses_real_servers", False):
        return
    for cls in (psycopg.Connection, psycopg.AsyncConnection):
        cls.connect = classmethod(_guarded(cls.connect.__func__))
    psycopg.connect = psycopg.Connection.connect


def _guarded(connect):
    def guarded(cls, conninfo: str = "", **kwargs):
        refuse_real_server(conninfo, **kwargs)
        return connect(cls, conninfo, **kwargs)

    guarded.refuses_real_servers = True
    return guarded


def test_db_url() -> str:
    """The full per-worktree test DB URL: the constant server with the resolved and guarded name. Nothing in the
    environment but ``ALPHADECK_TEST_DB`` and the worker suffix changes it, and a ``DATABASE_URL`` is not read.
    """
    name = resolve_test_db_name()
    url = _with_dbname(TEST_SERVER_URL, name)
    _refuse_db_override(url, name)
    refuse_real_server(url)
    return url


def pin_process() -> str:
    """Put this process on its test database: ``DATABASE_URL`` becomes the test URL (child processes inherit it) and
    every connect refuses a real stack. Raises before it changes anything when a guard refuses the name or the URL.
    Opens no connection and creates no database. Returns the URL."""
    url = with_connect_timeout(test_db_url())
    os.environ["DATABASE_URL"] = url
    guard_connects()
    return url


def refuse_real_database(conn: psycopg.Connection) -> str:
    """Ask the SERVER which database ``conn`` is on and raise unless its name starts with the test prefix.
    The last line before anything destructive: the name guard and the URL check reason about text, this
    reads where the session actually landed. Leaves the caller's transaction as it is. Returns the name.
    """
    with conn.cursor() as cur:
        cur.execute("SELECT current_database()")
        row = cur.fetchone()
    current = row["current_database"] if isinstance(row, dict) else row[0]
    if not str(current).startswith(TEST_DB_PREFIX):
        raise RuntimeError(
            f"refusing to run the DB suite: the connection is on {current!r}, not a {TEST_DB_PREFIX}* "
            "database. Nothing was migrated or truncated."
        )
    return str(current)


def assert_test_database(conn: psycopg.Connection) -> str:
    """``refuse_real_database``, then end the transaction (its read opened one), whichever way it went."""
    try:
        return refuse_real_database(conn)
    finally:
        conn.rollback()


def with_connect_timeout(url: str, seconds: int = TEST_CONNECT_TIMEOUT_S) -> str:
    """``url`` with libpq's ``connect_timeout`` set, unless the URL already names one.

    Applied ONLY by the test configuration (``tests/conftest.py``) to the URL it exports as ``DATABASE_URL``, so
    every connection the suite opens (and every child process a test spawns, which inherits that variable)
    fails in ``seconds`` instead of blocking for minutes. Production never calls this.
    """
    p = urlsplit(url)
    if "connect_timeout" in parse_qs(p.query):
        return url
    query = f"{p.query}&" if p.query else ""
    return urlunsplit((p.scheme, p.netloc, p.path, f"{query}connect_timeout={seconds}", p.fragment))


def ensure_test_db(url: str) -> None:
    """Create the per-worktree test DB if absent; idempotent and race-tolerant. Connects autocommit
    to ``TEST_MAINTENANCE_DB`` (``CREATE DATABASE`` cannot run in a transaction); a
    ``DuplicateDatabase`` from a racing worker is swallowed. Any other error (the server is down, or refuses the
    login) propagates to the caller."""
    maint = _with_dbname(url, TEST_MAINTENANCE_DB)
    target = urlsplit(url).path.lstrip("/")
    with psycopg.connect(maint, autocommit=True) as conn:
        try:
            conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(target)))
        except psycopg.errors.DuplicateDatabase:
            pass  # quiet: already there, or another worker made it first


def unreachable_message(*errors: Exception | None) -> str:
    """What a database test says when its database cannot be reached: each distinct error, then the fix."""
    seen = dict.fromkeys(f"{type(e).__name__}: {str(e).strip()}" for e in errors if e is not None)
    return (
        f"the tests' Postgres on {TEST_HOST}:{TEST_PORT} cannot be used. Start it from the checkout's root: "
        f"{START_COMMAND}\n" + "\n".join(seen)
    )
