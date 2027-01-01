from __future__ import annotations

import os
import sys
import tempfile
import uuid
from datetime import date

import psycopg
import pytest

from db.migrate import apply_migrations
from db.session import DEFAULT_TENANT_ID, connect

# Why this run could not make its test database, for the fixture that reports it.
CREATE_DB_ERROR: pytest.StashKey[Exception] = pytest.StashKey()


def _keep_compiled_tests() -> None:
    """Let pytest keep the test modules it compiled when the host forbids bytecode files
    (``PYTHONDONTWRITEBYTECODE``, which an agent's shell may set): compiling all of them again is most of the
    collection time, in every worker of every run. They go to the temporary directory, never the checkout.
    """
    if sys.dont_write_bytecode:
        sys.dont_write_bytecode = False
        sys.pycache_prefix = os.path.join(tempfile.gettempdir(), "alphadeck-test-pycache")


def pytest_configure(config):
    """Point the WHOLE suite at a per-worktree, HARD-GUARDED test DB before any test/fixture/``connect()``.

    Fires at session startup (the configure phase, before collection imports any test module). The server is
    ``db/testdb.py``'s own constant; resolving the name (``test_db_url``) applies the fail-closed guards: a name
    that doesn't start with ``alphadeck_test``, or a real stack's port, raises HERE, before ``os.environ`` is
    touched. Then it overrides ``DATABASE_URL`` (which BOTH the ``db`` fixture AND the app-under-test read late),
    guards every connect of the process, and creates the per-worktree DB if absent. An error there is kept for
    ``_migrated`` to report: the tests that need no database still run.

    Before any of that, the run takes the checkout's run lock (``db/run_lock.py``) or stops, unless the installed
    plugin has taken it already. Then the process that starts the run reads the files it names for a statement that
    reaches past a test database (``tests/server_wide_guard.py``) and stops the run on one. An xdist worker skips
    the read when that process says it has made it (``pytest_configure_node``).
    """
    from db.run_lock import claim

    claim(config)
    from tests.server_wide_guard import check_at_start

    check_at_start(config)
    _keep_compiled_tests()
    from db.testdb import ensure_test_db, pin_process

    # The installed plugin (db/pytest_guard.py) has done this already, unless the venv predates it.
    url = pin_process()
    # X1 — the staged onboarding job's NIGHTLY WINDOW (21:30-23:30 ET by default) is a wall-clock rule: a
    # promote inside it queues instead of taking the fast lane. Off for the suite by default, so no test's
    # outcome depends on the hour it happens to run; the window's own tests set it (and a clock) explicitly.
    os.environ.setdefault("ALPHADECK_ONBOARD_WINDOW_BEFORE_MIN", "0")
    os.environ.setdefault("ALPHADECK_ONBOARD_WINDOW_AFTER_MIN", "0")
    # The nightly's fund-shares prefetch (`pipeline/fund_shares_ahead.py`) builds the REAL fund source on a live
    # pass, so a test that runs `run_daily(allow_live=True)` over an ETF member with the ingest stubbed would reach
    # the scrapers' sites. Off for the suite by default; its own tests switch it on with a fake source.
    os.environ.setdefault("ALPHADECK_NIGHTLY_FUND_SHARES_AHEAD", "false")
    # No vendor key and no model setting of the host's: removed before any settings are built, so no test sends a
    # live request on the host's keys or answers from the host's endpoints. Guarded by tests/test_suite_env.py.
    from tests.host_env import strip_host_env

    strip_host_env(os.environ)
    from domain.settings import get_settings

    get_settings.cache_clear()  # nothing built before this hook keeps a host value
    # F5 — the suite-wide market-clock pin (``_market_clock_from_env``): a malformed, naive or past
    # ALPHADECK_TEST_MARKET_NOW stops the run here, before any test, instead of erroring every one.
    from tests.market_clock_probe import instant_from_env

    try:
        instant_from_env(os.environ)
    except ValueError as exc:
        raise pytest.UsageError(str(exc)) from exc
    try:
        ensure_test_db(url)  # create the per-worktree DB if absent (idempotent, race-tolerant)
    except psycopg.Error as exc:
        config.stash[CREATE_DB_ERROR] = exc  # quiet: every database test reports it (_migrated)


@pytest.hookimpl(optionalhook=True)
def pytest_configure_node(node):
    """Each xdist worker learns that this process, which starts the run, has read the test files for a
    server-wide statement, so the worker does not read them again."""
    from tests.server_wide_guard import mark_checked

    mark_checked(node.workerinput)


def pytest_sessionfinish(session):
    """An xdist worker hands its reset counts to the run that prints them."""
    from tests import db_reset

    if hasattr(session.config, "workeroutput"):
        session.config.workeroutput["db_resets"] = [db_reset.outcomes, db_reset.truncated]


@pytest.hookimpl(optionalhook=True)
def pytest_testnodedown(node, error):
    from tests import db_reset

    outcomes, truncated = getattr(node, "workeroutput", {}).get("db_resets", ({}, []))
    for outcome, n in outcomes.items():
        db_reset.outcomes[outcome] = db_reset.outcomes.get(outcome, 0) + n
    db_reset.truncated.extend(truncated)


def pytest_terminal_summary(terminalreporter):
    """How the per-test database resets went, with a line for each that fell back to the truncate, which costs
    seconds: the sessions the server showed at that moment, and the tests it happened between."""
    from tests import db_reset

    if db_reset.outcomes:
        counts = ", ".join(f"{n} {outcome}" for outcome, n in sorted(db_reset.outcomes.items()))
        terminalreporter.write_line(f"database resets: {counts}")
        for line in db_reset.truncated:
            terminalreporter.write_line(f"  {line}")


@pytest.fixture(scope="session", autouse=True)
def _fast_argon2_for_tests():
    """Use a fast real Argon2id profile for the suite (1 MiB, 1 iteration vs RFC 9106's 64 MiB x 3).

    Every password hash/verify still runs real argon2id and produces real ``$argon2id$`` PHC strings, while
    avoiding hundreds of CPU-seconds spent hashing test passwords. Production's default ``PasswordHasher()``
    parameters are pinned in ``tests/app/test_auth_gate.py::test_prod_argon2_uses_rfc9106_defaults``.
    """
    from argon2 import PasswordHasher

    from app import auth

    orig_hasher = auth._HASHER
    auth._HASHER = PasswordHasher(time_cost=1, memory_cost=1024, parallelism=1)
    auth._DUMMY_HASH = None
    try:
        yield orig_hasher
    finally:
        auth._HASHER = orig_hasher
        auth._DUMMY_HASH = None


@pytest.fixture(scope="session", autouse=True)
def _market_clock_from_env():
    """F5: ``ALPHADECK_TEST_MARKET_NOW=<ISO instant with offset>`` runs the WHOLE suite at that market instant.

    ``market_now`` starts there and ticks, and so do ``market_today`` / ``market_clock`` / ``current_night`` /
    ``pinned_today`` and every route they serve; transaction time is not moved (``tests/market_clock_probe.py``).
    ``scripts/closure_probe.py`` runs the suite this way at NYSE closures. Unset, as in CI, it patches nothing.
    Set up at the first test, after collection imported every module, so the modules that imported
    ``market_now`` BY NAME are pinned too.
    """
    from tests.market_clock_probe import pin_from_env

    mp = pytest.MonkeyPatch()
    try:
        yield pin_from_env(os.environ, mp)
    finally:
        mp.undo()


@pytest.fixture(scope="session", autouse=True)
def _first_night_provenance_in_tmp(tmp_path_factory):
    """A first night's provenance file (``ingest_security._write_provenance``) goes to a temporary directory,
    never the checkout's ``data/repairs`` (where ``--revoke`` and the data flags read real ones)."""
    from ingest.prices import ingest_security

    orig = ingest_security.PROVENANCE_DIR
    ingest_security.PROVENANCE_DIR = tmp_path_factory.mktemp("first_night_provenance")
    try:
        yield ingest_security.PROVENANCE_DIR
    finally:
        ingest_security.PROVENANCE_DIR = orig


@pytest.fixture(autouse=True)
def ops_issue_sink(request):
    """The steward's issue log (``db/ops_issue.py``) records into memory for every test: no test writes through a
    second connection or a background thread, none waits on one, and a test that counts every public table sees
    no ``ops_issue`` row it did not make. Yields the sink, so a test can assert what was reported
    (``ops_issue_sink.reports``).

    A test marked ``@pytest.mark.ops_issue_db`` gets a fresh REAL ``DatabaseSink`` instead (the issue log's own
    writer tests, on this worktree's test database); it is flushed and its writer thread stopped before the swap
    back. The process's lost-report count starts each test at zero."""
    from db import ops_issue

    real = request.node.get_closest_marker("ops_issue_db") is not None
    sink = ops_issue.DatabaseSink() if real else ops_issue.MemorySink()
    previous = ops_issue.set_sink(sink)
    ops_issue._lost = 0
    try:
        yield sink
    finally:
        ops_issue.set_sink(previous)
        if real:
            sink.stop(5.0)


@pytest.fixture(autouse=True)
def _empty_dashboard_cache():
    """Every test leaves the process-wide dashboard cache (``dashboards.cache.CACHE``) empty: any test that asks
    the app for a dashboard page, from any folder, stores that page and its company pieces there. Autouse and
    apart from ``db``, because a test with a fake connection can fill it too."""
    yield
    from dashboards.cache import CACHE

    CACHE.clear()


class UnreadableLock:
    """While ``broken``, every read of a run lock's holder fails in Postgres itself, so the session is left as a
    real failed query leaves it; otherwise the real read answers."""

    def __init__(self, real, sink) -> None:
        self.broken = True
        self._real, self._sink = real, sink

    def __call__(self, conn, lock_id):
        if self.broken:
            conn.execute("SELECT 1/0")
        return self._real(conn, lock_id)

    def reported(self) -> list[tuple[str | None, str]]:
        """``(job, message)`` of every issue line filed for an unread lock."""
        from pipeline.run_lock import LOCK_UNREAD

        return [(r.subject, r.message) for r in self._sink.reports if r.kind == LOCK_UNREAD]


@pytest.fixture
def unreadable_lock(monkeypatch, ops_issue_sink) -> UnreadableLock:
    from pipeline import run_lock

    fake = UnreadableLock(run_lock._read_holder, ops_issue_sink)
    monkeypatch.setattr(run_lock, "_read_holder", fake)
    monkeypatch.setattr(run_lock, "_reported_at", {})
    return fake


@pytest.fixture(scope="session")
def _migrated(pytestconfig):
    """Apply migrations once. A test database that cannot be reached FAILS every test that needs it, with the
    command that starts the server, never a skip; so does a connection that landed on anything but a test
    database (``db.testdb.assert_test_database``).
    """
    from db.testdb import assert_test_database, unreachable_message

    try:
        conn = connect()
    except psycopg.OperationalError as exc:
        pytest.fail(
            unreachable_message(pytestconfig.stash.get(CREATE_DB_ERROR, None), exc), pytrace=False
        )
    try:
        assert_test_database(conn)  # before any migration or truncate
        apply_migrations(conn)
    finally:
        conn.close()


# What the ``db`` fixture empties, with every table that references one of these. ``thesis`` reaches the whole spine
# (basket, evidence, catalyst, kill criterion, calls) and ``security_master`` its facts and decisions; ``edition``'s
# event, entry, page and cause rows follow it. The rest reference nothing here, so each is named: the repair
# journal, the dashboards' change log, the company-list acknowledgments, the steward's issue log and the editions'
# reset and purge records. The seeded tenant and the sign-in tables are kept.
RESET_ROOTS = (
    "thesis",
    "fact_insider_txn",
    "fact_price_eod",
    "security_master",
    "edition",
    "data_repair",
    "security_change",
    "company_list_conflict_ack",
    "ops_issue",
    "edition_reset",
    "edition_purge",
)


@pytest.fixture
def db(_migrated):
    """A clean connection per test: empty the facts + security master, keep the seeded tenant."""
    from tests.db_reset import reset_tables

    conn = connect()
    try:
        reset_tables(conn, RESET_ROOTS)
    except BaseException:
        conn.close()
        raise
    from app import call_cache

    call_cache.CACHE.clear()
    from platform_values import cap_cache

    # the steward queue's per-company caps (keyed by company and market day): the reset above empties the change
    # log their stamps read, so a cell from an earlier test is never served
    cap_cache.CACHE.clear()
    from platform_values import market_cap

    market_cap.FLAG_CACHE.clear()  # the price-flag reasons, keyed the same way
    try:
        yield conn
    finally:
        conn.rollback()
        conn.close()


@pytest.fixture
def pinned_today(monkeypatch) -> date:
    """The market day, PINNED for one test, so the test's "today" and the app's are the SAME read.

    The code under test reads ``market_today()`` at REQUEST time. A module-level
    ``TODAY = market_today()`` reads it at IMPORT time instead, when the module is collected, which
    under ``-n 6`` can be minutes before the test runs. A run that crossed midnight ET therefore
    compared yesterday's date with today's: started 2026-10-16 23:59:11 ET, 8 failures in
    ``test_decisions_api`` / ``test_thesis_lists_api``, and every one was a CORRECT app answer (a fill
    dated "yesterday" but recorded after yesterday ended is invisible to yesterday's as-of: no
    lookahead on the transaction axis, invariant #1). Reading ``market_today()`` inside the test only
    narrows that window to the test's own runtime; pinning closes it.

    Pins ``domain.market_time.market_now`` at the instant this fixture runs. Every ``market_today()``
    goes through that module attribute, so the test and every route it calls agree on the day by
    construction, even across a real midnight. NOT pinned: transaction time (``recorded_at`` from the
    DB clock, ``datetime.now(timezone.utc)``, the ``known_at`` cap's ``now``), so a pinned DAY never
    fakes when a fact was learned (INVARIANTS.md §1). A module that imported ``market_now`` BY NAME
    (``pipeline/daily.py``) keeps the live clock; a test that needs it pinned patches that name too.
    """
    # Imported here, not at the top: this conftest is imported before its ``pytest_configure`` test-DB
    # guard runs, so its import surface stays exactly what it was.
    from domain import market_time

    frozen = market_time.market_now()
    monkeypatch.setattr(
        market_time, "market_now", lambda tz=None: frozen.astimezone(tz or market_time.market_tz())
    )
    return frozen.date()


@pytest.fixture
def pin_market_clock(monkeypatch):
    """Pin the market clock at an EXACT instant for one test: ``pin_market_clock(instant)`` (an AWARE datetime).

    ``pinned_today`` freezes the clock at whatever instant the fixture happens to run, which is enough for a test
    that only needs the DAY to hold still. A test that depends on the TIME of day (F2: the current night, and so the
    action day a countdown counts from, change at the 22:30 pass) pins the instant itself. Same seam as
    ``pinned_today`` (``domain.market_time.market_now``), so ``market_today`` / ``market_clock`` / ``current_night``
    and every route they serve read the one pinned instant. The pass time and zone are the defaults the suite's
    environment sets (an unset ``ALPHADECK_CRON_AT`` / ``ALPHADECK_MARKET_TZ``); transaction time is not pinned.
    """
    from domain import market_time
    from domain.settings import get_settings

    monkeypatch.delenv("ALPHADECK_CRON_AT", raising=False)
    monkeypatch.delenv("ALPHADECK_MARKET_TZ", raising=False)
    get_settings.cache_clear()

    def pin(instant) -> None:
        monkeypatch.setattr(
            market_time,
            "market_now",
            lambda tz=None: instant.astimezone(tz or market_time.market_tz()),
        )

    yield pin
    get_settings.cache_clear()


@pytest.fixture
def security_id(db) -> uuid.UUID:
    """Insert one security_master row so facts have something to reference."""
    sid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, cik, valid_from) "
            "VALUES (%s, %s, %s, %s, %s)",
            (sid, DEFAULT_TENANT_ID, "DEVCO", "0001234567", "2026-01-01"),
        )
    db.commit()
    return sid
