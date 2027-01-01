"""A degraded discovery run reaches the steward's Issues tab by its user and its counts, and NOTHING of the card.

Through the real route (``POST /build/theses/{id}/discover``), the REAL issue-log writer (``@pytest.mark.ops_issue_db``) and ``GET /admin/issues``. The discovery pipeline itself is
replaced by a fake that returns a degraded run report; the test's marker string sits in the thesis name, its
narrative, every term list and sweep line the report can carry, and must appear nowhere in the stored row (every
column) or in the steward's read. A clean run stores no row. DB-backed: needs the tests' Postgres.
"""

from __future__ import annotations

import json
import uuid

import pytest

from app import auth
from app.deps import get_decompose_client, get_edgar_client, get_research_client
from app.main import app
from app.routers import build_studio as bs_router
from db import ops_issue
from ingest.edgar.fulltext import DiscoveryDegraded
from skips.kinds import DISCOVERY_NO_ENTRY
from skips.tally import MissingCompany
from tests.app import test_auth_gate as _gate
from tests.app.test_auth_gate import _signed_in
from tests.cards import save_card_for
from workbench.discovery_v2 import MultiNetDiscoveryResult, MultiNetRunReport

anon = _gate.anon  # the gate suite's fixture: no signed-in override, real cookies

MARKER = "QxPrivateMarker9"


@pytest.fixture
def world(anon, db, monkeypatch):
    """One plain user with one card whose name and narrative carry the marker, the steward, and the job inline."""
    monkeypatch.setattr(bs_router, "_DISCOVERY_EXECUTOR", lambda fn: fn())
    for dep in (get_edgar_client, get_research_client, get_decompose_client):
        app.dependency_overrides[dep] = lambda: None  # the faked pipeline never calls a client
    email = f"disc-{uuid.uuid4().hex[:6]}@issues.test"
    user = _signed_in(db, email)
    tid = str(
        save_card_for(
            db,
            user,
            {
                "name": f"{MARKER} Card",
                "narrative": f"{MARKER}: a private narrative for the discovery issue test",
            },
        )
    )
    uid = auth.find_user_by_email(db, email)["id"]
    db.rollback()
    auth.reset_throttle()
    steward = _signed_in(db, f"st-{uuid.uuid4().hex[:6]}@issues.test", role="super_admin")
    yield {"db": db, "user": user, "uid": uid, "email": email, "tid": tid, "steward": steward}


def _rows(db) -> list[dict]:
    db.rollback()
    with db.cursor() as cur:
        cur.execute("SELECT * FROM ops_issue ORDER BY kind")
        rows = cur.fetchall()
    db.rollback()
    return rows


def _steward_read(world) -> tuple[dict, str]:
    r = world["steward"].get("/admin/issues")
    assert r.status_code == 200, r.text
    return r.json(), r.text


def _multinet(report: MultiNetRunReport):
    def fake(*args, **kwargs):
        return MultiNetDiscoveryResult(candidates=[], report=report)

    return fake


def _degraded_multinet() -> MultiNetRunReport:
    return MultiNetRunReport(
        efts_pages_ok=7,
        efts_pages_attempted=10,
        efts_failed_terms=[f"{MARKER} seed"],
        capped_terms=[f"{MARKER} broad"],
        empty_terms=[f"{MARKER} empty"],
        tail_sweep_status="truncated",
        tail_unparsed_count=2,
        tail_unparsed_lines=[f"- {MARKER} Holdings (QXPM)", f"{MARKER} line"],
    )


def _assert_private(world, rows: list[dict], body: str) -> None:
    stored = json.dumps(rows, default=str)
    for secret in (MARKER, str(world["tid"]), str(world["tid"])[:8]):
        assert secret not in stored
        assert secret not in body


@pytest.mark.ops_issue_db
def test_a_degraded_build_studio_run_shows_the_user_and_counts_never_the_card(world, monkeypatch):
    monkeypatch.setattr(
        bs_router.discovery_v2, "run_multinet_discovery", _multinet(_degraded_multinet())
    )
    r = world["user"].post(
        f"/build/theses/{world['tid']}/discover", json={"include_tail_sweep": True}
    )
    assert r.status_code == 202, r.text
    assert ops_issue.flush(10)

    [row] = _rows(world["db"])
    assert row["kind"] == "discovery_degraded" and row["area"] == "discovery"
    assert row["user_id"] == world["uid"] and row["subject"] == "Build Studio discovery"
    assert row["security_id"] is None and row["n"] == 1
    assert row["last_message"] == (
        "3 of 10 search pages failed · across 1 term · 1 term hit the search cap · tail sweep cut off · "
        "2 sweep lines not read"
    )
    got, body = _steward_read(world)
    [item] = [i for i in got["recent"] if i["kind"] == "discovery_degraded"]
    assert item["area"] == "discovery" and item["subject"] == world["email"]
    assert item["label"] == ops_issue.KINDS["discovery_degraded"].label
    assert all(i["area"] != "discovery" for i in got["open"])  # an event, never open
    _assert_private(world, _rows(world["db"]), body)


@pytest.mark.ops_issue_db
def test_a_clean_build_studio_run_reports_nothing(world, monkeypatch):
    clean = MultiNetRunReport(efts_pages_ok=4, efts_pages_attempted=4, empty_terms=[MARKER])
    monkeypatch.setattr(bs_router.discovery_v2, "run_multinet_discovery", _multinet(clean))
    r = world["user"].post(
        f"/build/theses/{world['tid']}/discover", json={"include_tail_sweep": False}
    )
    assert r.status_code == 202, r.text
    assert ops_issue.flush(10)
    assert _rows(world["db"]) == []


@pytest.mark.ops_issue_db
def test_a_build_studio_run_that_failed_on_too_many_pages_is_reported(world, monkeypatch):
    def boom(*args, **kwargs):
        raise DiscoveryDegraded(6, 10)

    monkeypatch.setattr(bs_router.discovery_v2, "run_multinet_discovery", boom)
    r = world["user"].post(f"/build/theses/{world['tid']}/discover", json={})
    assert r.status_code == 202, r.text
    assert ops_issue.flush(10)
    [row] = _rows(world["db"])
    assert row["kind"] == "discovery_failed" and row["user_id"] == world["uid"]
    assert row["last_message"] == "6 of 10 search pages failed after the retry"
    _assert_private(world, _rows(world["db"]), _steward_read(world)[1])


@pytest.mark.ops_issue_db
def test_a_fault_reading_the_gaps_leaves_the_build_studio_job_done(world, monkeypatch):
    from workbench import discovery_issues

    def boom(report):
        raise RuntimeError("unreadable report")

    monkeypatch.setattr(discovery_issues, "build_studio_gaps", boom)
    monkeypatch.setattr(
        bs_router.discovery_v2, "run_multinet_discovery", _multinet(_degraded_multinet())
    )
    r = world["user"].post(f"/build/theses/{world['tid']}/discover", json={})
    assert r.status_code == 202, r.text
    db = world["db"]
    db.rollback()
    with db.cursor() as cur:
        cur.execute("SELECT status, error FROM draft_job WHERE job_id = %s", (r.json()["job_id"],))
        job = cur.fetchone()
    db.rollback()
    assert job["status"] == "done" and job["error"] is None
    assert ops_issue.flush(10)
    assert _rows(db) == []


@pytest.mark.ops_issue_db
def test_a_finished_run_puts_its_missing_companies_on_admin_without_the_card(
    world, monkeypatch, discovery_skips_dir, sec_ticker_file
):
    """The job writes the list once; the steward sees the company, never the card, the user or a term."""
    found = MissingCompany(
        DISCOVERY_NO_ENTRY, "filing search", cik="0000003002", name="Stray Widgets Inc"
    )

    def fake(*args, **kwargs):
        return MultiNetDiscoveryResult(missing_companies=[found])

    sec_ticker_file((3002, "SWGT"))
    monkeypatch.setattr(bs_router.discovery_v2, "run_multinet_discovery", fake)
    r = world["user"].post(f"/build/theses/{world['tid']}/discover", json={})
    assert r.status_code == 202, r.text
    [path] = discovery_skips_dir.glob("*.json")
    stored = path.read_text(encoding="utf-8")
    got = world["steward"].get(f"/admin/skips/{DISCOVERY_NO_ENTRY}")
    assert [x["cik"] for x in got.json()["rows"]] == ["0000003002"]
    for secret in (MARKER, str(world["tid"]), str(world["uid"]), world["email"]):
        assert secret not in stored and secret not in got.text
    assert ops_issue.flush(10)
    assert _rows(world["db"]) == []  # a company with no entry alone is not a gap of the run


@pytest.mark.ops_issue_db
def test_a_missing_company_list_that_cannot_be_saved_is_an_issue(world, monkeypatch):
    monkeypatch.setattr(bs_router.discovery_skip_log, "write_missing", lambda rows: False)
    monkeypatch.setattr(
        bs_router.discovery_v2, "run_multinet_discovery", _multinet(MultiNetRunReport())
    )
    r = world["user"].post(f"/build/theses/{world['tid']}/discover", json={})
    assert r.status_code == 202, r.text
    assert ops_issue.flush(10)
    [row] = _rows(world["db"])
    assert row["last_message"] == "the list of companies with no entry was not saved"


@pytest.mark.ops_issue_db
def test_a_run_whose_file_was_not_written_says_so_to_the_user_and_the_steward(world, monkeypatch):
    monkeypatch.setattr(
        bs_router.discovery_v2, "run_multinet_discovery", _multinet(MultiNetRunReport())
    )
    monkeypatch.setattr(
        bs_router.draft_run_log, "write_build_discovery_run_log", lambda *a, **kw: None
    )
    r = world["user"].post(f"/build/theses/{world['tid']}/discover", json={})
    assert r.status_code == 202, r.text
    assert r.json()["status"] == "done" and r.json()["result_json"]["run_not_saved"] is True
    assert ops_issue.flush(10)
    [row] = _rows(world["db"])
    assert row["kind"] == "discovery_degraded" and row["last_message"] == "the run was not saved"
