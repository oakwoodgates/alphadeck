from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.deps import get_conn
from app.main import app
from pipeline import backup, cron_run_log
from securities import sec_tickers
from tests.auth_fixtures import sign_in_as_steward, sign_out
from workbench import discovery_skip_log, draft_run_log, ingest_jobs


@pytest.fixture(autouse=True)
def _no_ingest_threads(monkeypatch):
    """Neuter the new-member ingest executor for EVERY app test — a basket write that adds members kicks
    a background ingest job (``start_member_load``), and without this every such write in the suite would
    spawn a REAL daemon thread running the REAL ``pipeline.ingest_thesis`` (live EDGAR/Yahoo if a
    User-Agent is configured, plus test-DB races against per-test truncates). The job still REGISTERS
    (the response's ``ingest`` ref is real and pollable as 'running'); it just never executes. The
    dedicated kick suite (``test_member_load_kick``) overrides this with an inline executor + a faked
    ingest unit. Autouse so no test can forget it."""
    ingest_jobs.reset_state()
    monkeypatch.setattr(ingest_jobs, "_DEFAULT_EXECUTOR", lambda job: None)
    yield
    ingest_jobs.reset_state()


@pytest.fixture(autouse=True)
def _signed_in_as_steward():
    """Sign EVERY app test in as a super admin on workspace ...0001 (the login door, docs/AUTH.md): both gates
    are overridden, so a route test exercises the route, not the login. Autouse, so a module that builds its own
    ``TestClient(app)`` is covered too. Set again before each test, because ``client``'s teardown clears every
    override. The gate tests (``test_auth_gate.py``) remove it with ``tests.auth_fixtures.sign_out``.
    """
    sign_in_as_steward(app)
    yield
    sign_out(app)


@pytest.fixture
def client(db):
    """A ``TestClient`` sharing the test's ``db`` connection (overrides ``get_conn``), with dependency
    overrides CLEARED on teardown — so a test can add its own (e.g. a fake LLM client) with no ``try/finally``
    and a forgotten cleanup is impossible. ``db`` comes from the root ``tests/conftest.py``; ``get_conn`` is
    request-cached, so the test's committed seeds are the same connection the app's requests read.
    """
    app.dependency_overrides[get_conn] = lambda: db
    yield TestClient(app)
    app.dependency_overrides.clear()


@pytest.fixture(autouse=True)
def draft_runs_dir(tmp_path, monkeypatch):
    """Redirect the discovery run-of-record home (``workbench/draft_run_log``) to a per-test tmp dir for EVERY
    app test — a completed discovery job dumps an artifact, and the suite must never litter the real gitignored
    ``data/draft_runs``. Autouse so no discovery test can forget it; request it by name to assert on the
    written artifact."""
    d = tmp_path / "draft_runs"
    monkeypatch.setattr(draft_run_log, "_DEFAULT_RUNS", d)
    return d


@pytest.fixture(autouse=True)
def discovery_skips_dir(tmp_path, monkeypatch):
    """Redirect the discovery skip lists (``workbench/discovery_skip_log``) to a per-test tmp dir: a discovery
    job writes one and Admin's Skipped filings card reads them."""
    d = tmp_path / "discovery_skips"
    monkeypatch.setattr(discovery_skip_log, "_DEFAULT_DIR", d)
    return d


@pytest.fixture
def sec_ticker_file(tmp_path, monkeypatch):
    """Redirect the cached SEC ticker file to a per-test tmp dir. Call it with ``(cik, ticker)`` pairs to write
    one; until then there is no copy."""
    d = tmp_path / "sec_cache"
    monkeypatch.setattr(sec_tickers, "_DEFAULT_CACHE", d)

    def write(*rows: tuple[int, str]):
        data = [[cik, "Made Up Inc", ticker, "Nasdaq"] for cik, ticker in rows]
        return sec_tickers.store_raw(
            {"fields": ["cik", "name", "ticker", "exchange"], "data": data}, d
        )

    return write


@pytest.fixture(autouse=True)
def cron_runs_dir(tmp_path, monkeypatch):
    """Redirect the cron run-of-record home (``pipeline/cron_run_log``) to a per-test tmp dir for EVERY app
    test — the admin surface READS it (``/admin/status``, ``/admin/runs``) and the run-daily job WRITES it,
    so without this a dev machine's REAL ``data/cron_runs`` artifacts would leak into assertions (and a test
    run would litter them). Autouse so no admin test can forget it; request it by name to seed/assert
    artifacts."""
    d = tmp_path / "cron_runs"
    monkeypatch.setattr(cron_run_log, "_DEFAULT_CRON_RUNS", d)
    return d


@pytest.fixture(autouse=True)
def cron_steps_dir(tmp_path, monkeypatch):
    """Redirect the cron sidecar's step status files (``pipeline/cron_steps``) to a per-test tmp dir for EVERY app
    test: ``/admin/issues`` reads them, so a dev machine's real ``data/cron_steps`` must never leak into an
    assertion. Request it by name to write one."""
    from pipeline import cron_steps

    d = tmp_path / "cron_steps"
    monkeypatch.setattr(cron_steps, "_DEFAULT_STEPS_DIR", d)
    return d


@pytest.fixture(autouse=True)
def share_audit_dir(tmp_path, monkeypatch):
    """Redirect the share-count audit's stored run (``platform_values/audit_artifact``) to a per-test tmp dir for
    EVERY app test: the queue route and ``/admin/share-audit`` read it, so a dev machine's real
    ``data/share_audit`` must never leak into an assertion. Request it by name to write one."""
    from platform_values import audit_artifact

    d = tmp_path / "share_audit"
    monkeypatch.setattr(audit_artifact, "DEFAULT_DIR", d)
    return d


@pytest.fixture(autouse=True)
def onboard_runs_dir(tmp_path, monkeypatch):
    """X1 — redirect the onboarding job's run artifacts (``pipeline/onboarding``) to a per-test tmp dir for
    EVERY app test: the Admin / Workbench onboarding reads list them, so a dev machine's real
    ``data/onboard_runs`` must never leak into an assertion. Request it by name to seed artifacts.
    """
    from pipeline import onboarding

    d = tmp_path / "onboard_runs"
    monkeypatch.setattr(onboarding, "_DEFAULT_RUNS_DIR", d)
    return d


@pytest.fixture(autouse=True)
def master_runs_dir(tmp_path, monkeypatch):
    """S28 — redirect the company-list refresh's run artifacts (``pipeline/populate_master``) to a per-test tmp dir
    for EVERY app test: ``/admin/status`` reads the newest one for its line and the conflict list, so a dev
    machine's real ``data/master_runs`` must never leak into an assertion. Request it by name to write one.
    """
    from pipeline import populate_master

    d = tmp_path / "master_runs"
    monkeypatch.setattr(populate_master, "DEFAULT_RUNS_DIR", d)
    return d


@pytest.fixture(autouse=True)
def edition_runs_dir(tmp_path, monkeypatch):
    """Editions S5 — redirect the editions nightly page job's run artifacts (``pipeline/edition_run_log``) to a
    per-test tmp dir for EVERY app test: ``/admin/status`` reads the newest one for its editions line, so a dev
    machine's real ``data/edition_runs`` must never leak into an assertion. Request it by name to seed one.
    """
    from pipeline import edition_run_log

    d = tmp_path / "edition_runs"
    monkeypatch.setattr(edition_run_log, "EDITION_RUNS_DIR", d)
    return d


@pytest.fixture(autouse=True)
def term_mention_runs_dir(tmp_path, monkeypatch):
    """Redirect the term-mentions job's artifact directory for EVERY app test: the Skipped filings card and the
    narrative-adoption dashboard read it, so a dev machine's real ``data/term_mentions`` must never leak into an
    assertion."""
    from pipeline import term_mentions

    d = tmp_path / "term_mentions"
    monkeypatch.setattr(term_mentions, "DEFAULT_RUNS_DIR", d)
    return d


@pytest.fixture(autouse=True)
def extraction_runs_dir(tmp_path, monkeypatch):
    """V2 W3c — redirect background extraction's run artifacts (``pipeline/extraction_run_log``) to a per-test tmp
    dir for EVERY app test: ``/admin/status`` reads the newest one for its shared-facts line, so a dev machine's real
    ``data/extraction_runs`` must never leak into an assertion. Request it by name to seed one.
    """
    from pipeline import extraction_run_log

    d = tmp_path / "extraction_runs"
    monkeypatch.setattr(extraction_run_log, "EXTRACTION_RUNS_DIR", d)
    return d


@pytest.fixture(autouse=True)
def backups_dir(tmp_path, monkeypatch):
    """Redirect the DB-snapshot home (``pipeline/backup``) to a per-test tmp dir for EVERY app test — the
    admin surface READS it (``/admin/status`` last_backup, ``/admin/backups``) and the create job WRITES
    it, so without this a dev machine's REAL ``data/backups`` dumps would leak into assertions (and a test
    run would litter them). Autouse so no backup test can forget it; request it by name to seed/assert
    snapshots. Defaults ``last_backup`` to null (an empty dir)."""
    d = tmp_path / "backups"
    monkeypatch.setattr(backup, "_DEFAULT_BACKUPS", d)
    return d
