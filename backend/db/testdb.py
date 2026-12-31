"""Per-worktree test-DB resolution, so a test run can never reach a real database.

One Postgres serves prod and every worktree's tests. ``resolve_test_db_name`` derives a per-worktree
name and hard-guards it: it must start with ``alphadeck_test`` or it raises before any URL is built.
``test_db_url`` refuses a URL whose query names ``dbname`` or ``service`` (libpq lets the query win
over the path), and ``assert_test_database`` asks the server which database a connection landed on.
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

from db.session import DEFAULT_DATABASE_URL

TEST_DB_PREFIX = "alphadeck_test"  # the ONLY prefix the hard guard permits; defined once, here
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
    paths the name must start with ``alphadeck_test`` or this raises."""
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
            f"refusing to build the test database URL: DATABASE_URL does not parse ({exc})"
        ) from exc
    named = [k for k in _DB_NAMING_PARAMS if k in parse_qs(urlsplit(url).query)]
    if named or "service" in parsed or parsed.get("dbname") != name:
        what = " and ".join(repr(k) for k in named) or "a parameter"
        raise RuntimeError(
            f"refusing to build the test database URL: DATABASE_URL's query sets {what}, which can point the "
            f"connection away from {name!r} (libpq reads the query after the path). Remove it from DATABASE_URL."
        )


def test_db_url() -> str:
    """The full per-worktree test DB URL: host/port/creds from ``DATABASE_URL`` (or the default), db-name
    ALWAYS the resolved + guarded test name. A stale ``DATABASE_URL=…/alphadeck`` is neutralized here (its
    db-name is replaced), and the retired ``DATABASE_URL=…/alphadeck_test`` habit becomes a harmless no-op.
    A ``DATABASE_URL`` whose query names ``dbname`` or ``service`` is REFUSED (``_refuse_db_override``).
    """
    name = resolve_test_db_name()
    url = _with_dbname(os.environ.get("DATABASE_URL", DEFAULT_DATABASE_URL), name)
    _refuse_db_override(url, name)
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
    to the ``postgres`` maintenance DB (``CREATE DATABASE`` cannot run in a transaction); a
    ``DuplicateDatabase`` from a racing worker is swallowed. An ``OperationalError`` (Postgres down)
    propagates to the caller."""
    maint = _with_dbname(url, "postgres")
    target = urlsplit(url).path.lstrip("/")
    with psycopg.connect(maint, autocommit=True) as conn:
        try:
            conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(target)))
        except psycopg.errors.DuplicateDatabase:
            pass  # quiet: already there, or another worker made it first
