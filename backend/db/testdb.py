"""Per-worktree test-DB resolution — the systemic shared-Postgres fix.

One Postgres (host ``:5544``) is shared by the PROD database (``alphadeck``) and the test DB across EVERY
worktree. Two failure modes bit repeatedly: an un-overridden ``pytest`` (no ``DATABASE_URL``) resolved to
the DEFAULT ``alphadeck`` and the ``db`` fixture's ``TRUNCATE`` wiped it (the 2026-07-21 catastrophe);
and multiple worktrees all pinning ``DATABASE_URL=…alphadeck_test`` contended on ONE DB (serialized
TRUNCATEs, cross-process deadlocks). This module makes the isolation **structural**, replacing the human
"remember to set ``DATABASE_URL``" memory rule.

Pure + unit-testable: importing this module has NO side effects and opens NO connection. The
``pytest_configure`` hook (``tests/conftest.py``) calls ``test_db_url`` + ``ensure_test_db`` at session
startup, before any fixture or ``connect()``. The load-bearing safety property is the HARD GUARD in
``resolve_test_db_name``: the resolved name MUST start with ``alphadeck_test`` or it raises *before* any URL
is built or any socket opened — so no missing env, stale ``DATABASE_URL=…/alphadeck``, or typo can ever
point the suite at prod.

The name is not the whole story, so two more checks close what it cannot see. libpq lets a URL's QUERY name
the database: ``…/alphadeck_test_x?dbname=alphadeck`` connects to ``alphadeck`` (the query wins over the
path), so ``test_db_url`` refuses a URL whose query names ``dbname`` or ``service``. And
``assert_test_database`` asks the server which database a connection landed on; the ``_migrated`` fixture
calls it once per session, before any migration or ``TRUNCATE``.
"""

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
        pass
    return str(Path.cwd())


def resolve_test_db_name() -> str:
    """Resolve the per-worktree test DB name, then HARD-GUARD it (fail-closed).

    Precedence: an explicit ``ALPHADECK_TEST_DB`` pin wins (a deliberate serial run only; never combine a
    pin with ``-n``, since a pin skips the worker suffix and all workers would share one DB); otherwise
    auto-derive a name stable per worktree by hashing the worktree root (with a ``PYTEST_XDIST_WORKER``
    suffix so within-run parallelism gets its own DB too). The guard fires on BOTH paths, before any URL is
    built or socket opened: the name MUST start with ``alphadeck_test`` or this raises.
    """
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


def assert_test_database(conn: psycopg.Connection) -> str:
    """Ask the SERVER which database ``conn`` is on and raise unless its name starts with the test prefix.
    The last line before anything destructive: the name guard and the URL check reason about text, this
    reads where the session actually landed. Ends the transaction its read opened. Returns the name.
    """
    with conn.cursor() as cur:
        cur.execute("SELECT current_database()")
        row = cur.fetchone()
    conn.rollback()
    current = row["current_database"] if isinstance(row, dict) else row[0]
    if not str(current).startswith(TEST_DB_PREFIX):
        raise RuntimeError(
            f"refusing to run the DB suite: the connection is on {current!r}, not a {TEST_DB_PREFIX}* "
            "database. Nothing was migrated or truncated."
        )
    return str(current)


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
    """CREATE the per-worktree test DB if absent. Idempotent + race-tolerant.

    ``CREATE DATABASE`` cannot run in a transaction, so this connects autocommit to the ``postgres``
    maintenance DB (same creds; the postgres image always exposes it). A concurrent worker that wins the
    race raises ``DuplicateDatabase`` here, which is swallowed. A Postgres-down ``OperationalError`` is NOT
    caught here — the caller (``pytest_configure``) catches it so the existing ``_migrated`` skip still fires.
    """
    maint = _with_dbname(url, "postgres")
    target = urlsplit(url).path.lstrip("/")
    with psycopg.connect(maint, autocommit=True) as conn:
        try:
            conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(target)))
        except psycopg.errors.DuplicateDatabase:
            pass  # already present (or another worker won the race) — idempotent
