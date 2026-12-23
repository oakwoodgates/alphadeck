"""The steward's Issues tab, ``GET /admin/issues`` (``app/routers/admin_issues.py``): what is open now (each source
up while it is true and cleared by its own rule), the issue log's recent rows less what is open, the quiet facts,
the display resolution (a user's email, a company's ticker and CIK), the fail-open ``read_error``, the gate, and
privacy (never a card or thesis name or id). Real rows on the test database (skips without Postgres); the step
files and run artifacts in the conftest-redirected tmp homes; the route's clock pinned through its ``_now`` seam.
Generic fixture names only.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app import auth
from app.main import app
from app.routers import admin as admin_status
from app.routers import admin_issues
from db import ops_issue
from db.session import DEFAULT_TENANT_ID
from domain.scopes import FOUNDING_WORKSPACE_ID
from pipeline import cron_run_log, cron_steps
from repositories import user_meta_repo
from tests.app.test_auth_gate import (
    _signed_in,
    anon,  # noqa: F401 — the gate test's fixture, used by name
)
from tests.auth_fixtures import sign_out

# a fixed instant for the step files' clock (the route reads no ambient clock in these tests)
_NOW = datetime(2026, 12, 14, 15, 0, tzinfo=timezone.utc)
_HOOK = "https://hooks.slack.com/services/T0000/B0000/abcdefABCDEF0123456789zz"


@pytest.fixture(autouse=True)
def _pinned(monkeypatch):
    monkeypatch.setattr(admin_issues, "_now", lambda: _NOW)


@pytest.fixture(autouse=True)
def _no_backup_alarm(monkeypatch):
    """The Overview's backup alarm off (``backup_stale_hours`` 0 disables it), so a test that puts the cron on the
    stack sees only what it seeds; the Cron health tests turn it back on."""
    from domain.settings import get_settings

    monkeypatch.setenv("ALPHADECK_BACKUP_STALE_HOURS", "0")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _cron(run_dir: Path) -> None:
    """A finished, healthy CRON-kind pass through the real writer: the stack's run history shows the scheduler."""
    from pipeline.cron_run_log import amend_run_block, write_cron_run_log
    from pipeline.daily import ThesisRunResult

    at = datetime(2026, 7, 17, 22, 30, tzinfo=timezone.utc)
    path = write_cron_run_log(
        [ThesisRunResult(thesis_id=uuid.uuid4(), name="T", recorded=True, edgar_fetches=88)],
        asof=at.date(),
        allow_live=True,
        started_at=at,
        finished_at=at + timedelta(minutes=2),
        base_dir=run_dir,
        run_kind="cron",
        code_sha="0" * 40,
    )
    # its late steps ran to their end (the block every live pass adds after them), or Nightly issues says not
    amend_run_block(path, started_at=at, key="platform_extraction", block={"status": "ok"})


@pytest.fixture
def no_users(db):
    """A clean account table (the shared fixture does not truncate it), so no other test's Slack record leaks in."""
    with db.cursor() as cur:
        cur.execute("TRUNCATE app_user CASCADE")
    db.commit()


def _get(client, path: str = "/admin/issues") -> dict:
    r = client.get(path)
    assert r.status_code == 200, r.text
    return r.json()


def _step(d: Path, step: str, rc: int, at: datetime | None, *, state: str = "ran") -> None:
    d.mkdir(parents=True, exist_ok=True)
    doc = {"step": step, "rc": rc, "seconds": 3, "state": state}
    if at is not None:
        doc["at"] = at.strftime("%Y-%m-%dT%H:%M:%SZ")
    (d / f"{step}.json").write_text(json.dumps(doc), encoding="utf-8")


def _art(run_dir: Path, started: datetime, **fields) -> None:
    """One finished live run artifact (its late steps done), ending two minutes after it started."""
    run_dir.mkdir(parents=True, exist_ok=True)
    doc = {
        "status": "finished",
        "mode": "live",
        "asof": started.date().isoformat(),
        "started_at": started.isoformat(),
        "finished_at": (started + timedelta(minutes=2)).isoformat(),
        "platform_extraction": {"status": "ok"},
        **fields,
    }
    (run_dir / f"{started:%Y%m%dT%H%M%SZ}.json").write_text(json.dumps(doc), encoding="utf-8")


def _issue(
    db,
    kind: str,
    *,
    hours_ago: float = 0,
    first_hours_ago: float | None = None,
    n: int = 1,
    user_id=None,
    security_id=None,
    subject: str | None = None,
    message: str = "",
    dedupe_key: str | None = None,
) -> None:
    """One ``ops_issue`` row, as the writer would have stored it (one hourly bucket)."""
    key = dedupe_key or f"{kind}|{subject or ''}|{user_id or ''}|{security_id or ''}"
    first = hours_ago if first_hours_ago is None else first_hours_ago
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO ops_issue (kind, area, dedupe_key, bucket, user_id, security_id, subject, n, first_at, "
            "last_at, last_message) VALUES (%s, %s, %s, date_trunc('hour', now() - make_interval(secs => %s)), "
            "%s, %s, %s, %s, now() - make_interval(secs => %s), now() - make_interval(secs => %s), %s)",
            (
                kind,
                ops_issue.KINDS[kind].area,
                key,
                hours_ago * 3600,
                user_id,
                security_id,
                subject,
                n,
                first * 3600,
                hours_ago * 3600,
                message,
            ),
        )
    db.commit()


def _security(db, ticker: str, cik: str) -> uuid.UUID:
    sid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, cik, valid_from) VALUES (%s, %s, %s, %s, %s)",
            (sid, DEFAULT_TENANT_ID, ticker, cik, "2020-01-01"),
        )
    db.commit()
    return sid


def _user(db, email: str) -> uuid.UUID:
    uid = auth.create_user(
        db,
        email=email,
        display_name=email.split("@")[0],
        password="a-long-test-password-1",
        role="user",
        workspace_id=FOUNDING_WORKSPACE_ID,
    )
    db.commit()
    return uid


def _slack(
    db, uid, *, delivered: bool, detail: str, kind: str = "digest", url: str | None = _HOOK
) -> None:
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO user_meta (user_id, slack_webhook_url, slack_last_attempt_at, slack_last_kind, "
            "slack_last_delivered, slack_last_detail) VALUES (%s, %s, now(), %s, %s, %s)",
            (uid, url, kind, delivered, detail),
        )
    db.commit()


def _kinds(items: list[dict]) -> list[str]:
    return [i["kind"] for i in items]


# --- quiet ---------------------------------------------------------------------------------------------------


def test_quiet_when_nothing_is_wrong(client, no_users):
    got = _get(client)
    assert got == {"days": 7, "open": [], "recent": [], "facts": [], "read_error": False}


# --- (a) the step status files -------------------------------------------------------------------------------


def test_a_failed_step_is_open_and_clears_when_it_next_runs_clean(
    client, cron_steps_dir, cron_runs_dir, no_users
):
    _cron(cron_runs_dir)
    _step(cron_steps_dir, "warm_dashboards", 1, _NOW - timedelta(hours=9))
    got = _get(client)
    [item] = got["open"]
    assert item["kind"] == "step_failed" and item["area"] == "jobs"
    assert item["subject"] == "warm_dashboards"
    assert item["detail"] == f"exit 1 at {(_NOW - timedelta(hours=9)):%Y-%m-%d %H:%M} UTC"
    assert item["link"] is None
    _step(cron_steps_dir, "warm_dashboards", 0, _NOW - timedelta(hours=1))
    assert _get(client)["open"] == []


def test_without_the_cron_on_this_stack_step_files_are_only_a_fact(
    client, cron_steps_dir, cron_runs_dir, no_users
):
    """A copied stack carries the source's step files: with no cron pass in this stack's run history they are
    never judged (the backup alarm's gate, ``admin.cron_present``)."""
    _step(cron_steps_dir, "warm_dashboards", 1, _NOW - timedelta(hours=9))
    _step(cron_steps_dir, "signin_prune", 0, _NOW - timedelta(days=20))
    _step(cron_steps_dir, "failure_page", 1, _NOW - timedelta(days=1))
    _step(cron_steps_dir, "master_refresh", 0, _NOW - timedelta(days=3), state="off")
    _art(cron_runs_dir, datetime(2026, 7, 17, 22, 30, tzinfo=timezone.utc), run_kind="manual")
    got = _get(client)
    assert [i for i in got["open"] if i["kind"].startswith("step_")] == []
    assert got["recent"] == []
    facts = {f["kind"]: f for f in got["facts"]}
    assert facts["no_scheduler"]["label"] == "No scheduler on this stack"
    assert facts["no_scheduler"]["detail"].startswith("4 step status files on disk, not judged")
    assert facts["step_off"]["subject"] == "master_refresh"  # a record stays a record
    # the same files on a stack whose run history shows the cron are judged
    _cron(cron_runs_dir)
    got = _get(client)
    assert sorted(_kinds(got["open"])) == ["step_failed", "step_stale"]
    assert _kinds(got["recent"]) == ["failure_page_failed"]
    assert "no_scheduler" not in {f["kind"] for f in got["facts"]}


def test_a_stale_nightly_step_is_open_at_6_days_not_at_4_and_a_half(
    client, cron_steps_dir, cron_runs_dir, no_users
):
    _cron(cron_runs_dir)
    _step(cron_steps_dir, "signin_prune", 0, _NOW - timedelta(days=4, hours=12))
    assert _get(client)["open"] == []
    _step(cron_steps_dir, "signin_prune", 0, _NOW - timedelta(days=6))
    [item] = _get(client)["open"]
    assert item["kind"] == "step_stale" and item["subject"] == "signin_prune"
    assert item["detail"] == f"has not run since {(_NOW - timedelta(days=6)):%Y-%m-%d}"


def test_the_onboarding_interval_comes_from_settings(
    client, cron_steps_dir, cron_runs_dir, monkeypatch, no_users
):
    from domain.settings import get_settings

    _cron(cron_runs_dir)
    _step(cron_steps_dir, "onboarding", 0, _NOW - timedelta(hours=5))
    assert _kinds(_get(client)["open"]) == ["step_stale"]  # 3 x 1800 s, floored at 2 h
    monkeypatch.setenv("ALPHADECK_ONBOARD_EVERY_S", "7200")
    get_settings.cache_clear()
    try:
        assert _get(client)["open"] == []  # 3 x 2 h = 6 h
    finally:
        monkeypatch.delenv("ALPHADECK_ONBOARD_EVERY_S")
        get_settings.cache_clear()


def test_a_failed_boot_backup_is_superseded_by_a_later_good_nightly_one(
    client, cron_steps_dir, cron_runs_dir, no_users
):
    _cron(cron_runs_dir)
    _step(cron_steps_dir, "backup_boot", 1, _NOW - timedelta(days=2))
    [failed] = _get(client)["open"]
    assert failed["kind"] == "step_failed" and failed["subject"] == "backup_boot"
    assert failed["link"] == {"tab": "runs-backups", "anchor": "adm-backups"}
    _step(cron_steps_dir, "backup", 0, _NOW - timedelta(days=1))
    assert _get(client)["open"] == []
    # a failed nightly backup is NOT superseded by a later good boot one
    _step(cron_steps_dir, "backup", 1, _NOW - timedelta(days=1))
    _step(cron_steps_dir, "backup_boot", 0, _NOW - timedelta(hours=2))
    assert [i["subject"] for i in _get(client)["open"]] == ["backup"]


def test_the_newest_backup_fact_is_the_dump_on_disk_not_a_step_file(
    client, cron_steps_dir, cron_runs_dir, backups_dir, no_users
):
    _cron(cron_runs_dir)
    _step(cron_steps_dir, "backup_boot", 0, _NOW - timedelta(hours=1))  # proves no dump of its own
    assert "backup_last" not in {f["kind"] for f in _get(client)["facts"]}
    backups_dir.mkdir(parents=True, exist_ok=True)
    (backups_dir / "alphadeck-20261213T033000Z.sql").write_text(
        "-- dump\n-- PostgreSQL database dump complete\n", encoding="utf-8"
    )
    [fact] = [f for f in _get(client)["facts"] if f["kind"] == "backup_last"]
    assert fact["subject"] == "alphadeck-20261213T033000Z.sql"
    assert fact["detail"].startswith("the newest dump on disk was written ")


def test_a_failed_failure_page_is_recent_never_open_for_seven_days(
    client, cron_steps_dir, cron_runs_dir, no_users
):
    _cron(cron_runs_dir)
    _step(cron_steps_dir, "failure_page", 3, _NOW - timedelta(days=3))
    got = _get(client)
    assert got["open"] == []
    [item] = got["recent"]
    assert item["kind"] == "failure_page_failed"
    assert item["detail"] == (
        f"the page that a night or a backup had failed, {(_NOW - timedelta(days=3)):%Y-%m-%d}: "
        "Slack refused it (exit 3)"
    )
    _step(cron_steps_dir, "failure_page", 1, _NOW - timedelta(days=8))
    assert _get(client)["recent"] == []


def test_off_and_refused_steps_are_facts_never_issues(
    client, cron_steps_dir, cron_runs_dir, no_users
):
    _cron(cron_runs_dir)
    _step(cron_steps_dir, "master_refresh", 0, _NOW - timedelta(days=60), state="off")
    _step(cron_steps_dir, "term_mentions", 75, _NOW - timedelta(days=2))
    got = _get(client)
    assert got["open"] == [] and got["recent"] == []
    facts = {f["kind"]: f for f in got["facts"]}
    assert facts["step_off"]["subject"] == "master_refresh"
    assert facts["step_off"]["detail"] == f"off as of {(_NOW - timedelta(days=60)):%Y-%m-%d}"
    assert facts["step_refused"]["subject"] == "term_mentions"


# --- (b) change stamps ---------------------------------------------------------------------------------------


def _open_stamps(got: dict) -> list[dict]:
    return [i for i in got["open"] if i["kind"] == "change_stamp_failed"]


def test_a_change_stamp_failure_is_open_until_a_newer_finished_pass(
    client, db, cron_runs_dir, no_users
):
    sid = _security(db, "ZZQA", "0000000901")
    _art(cron_runs_dir, datetime(2026, 1, 5, 3, 30, tzinfo=timezone.utc))  # an older finished pass
    _issue(
        db,
        "change_stamp_failed",
        hours_ago=2,
        first_hours_ago=5,
        n=3,
        security_id=sid,
        message="OperationalError",
    )
    got = _get(client)
    [item] = _open_stamps(got)
    assert item["area"] == "values"
    assert item["subject"] == "ZZQA · CIK 0000000901"
    assert item["detail"] == "its dashboards may be stale until the next nightly"
    assert item["count"] == 3
    assert got["recent"] == []  # an open item is not repeated under recent
    # a pass that finished after the failure rebuilt every cache: it clears, and shows under recent instead
    _art(cron_runs_dir, datetime(2099, 1, 5, 3, 30, tzinfo=timezone.utc))
    got = _get(client)
    assert _open_stamps(got) == []
    assert _kinds(got["recent"]) == ["change_stamp_failed"]
    assert got["recent"][0]["subject"] == "ZZQA · CIK 0000000901"


def test_an_open_stamp_counts_only_buckets_after_the_clearing_pass(
    client, db, cron_runs_dir, no_users
):
    """A failure 5 days ago, a pass that finished after it, a failure today: open shows today's only, and the
    earlier, cleared episode stays under recent."""
    sid = _security(db, "ZZQD", "0000000904")
    _issue(db, "change_stamp_failed", hours_ago=24 * 5, n=4, security_id=sid, message="old")
    with db.cursor() as cur:
        cur.execute("SELECT now() - interval '3 days' AS t")
        mid = cur.fetchone()["t"]
    _art(cron_runs_dir, mid - timedelta(minutes=2))  # finished three days ago
    _issue(db, "change_stamp_failed", hours_ago=1, n=2, security_id=sid, message="new")
    got = _get(client)
    [item] = _open_stamps(got)
    assert item["count"] == 2
    assert datetime.fromisoformat(item["since"]) > mid
    [old] = [i for i in got["recent"] if i["kind"] == "change_stamp_failed"]
    assert old["count"] == 4 and old["detail"] == "old"


def test_a_running_pass_does_not_clear_a_change_stamp_failure(client, db, cron_runs_dir, no_users):
    sid = _security(db, "ZZQB", "0000000902")
    _issue(db, "change_stamp_failed", hours_ago=1, security_id=sid)
    cron_runs_dir.mkdir(parents=True, exist_ok=True)
    started = datetime(2099, 1, 6, 3, 30, tzinfo=timezone.utc)
    (cron_runs_dir / f"{started:%Y%m%dT%H%M%SZ}.json").write_text(
        json.dumps(
            {
                "status": "running",
                "asof": "2099-01-06",
                "started_at": started.isoformat(),
                "finished_at": None,
            }
        ),
        encoding="utf-8",
    )
    assert len(_open_stamps(_get(client))) == 1


# --- (c) the Cron health card --------------------------------------------------------------------------------


def _cron_lines(got: dict) -> list[dict]:
    return [i for i in got["open"] if i["kind"] == "cron_health"]


def test_the_nightly_issues_block_is_counted_on_the_one_cron_health_line(
    client, cron_runs_dir, no_users
):
    leg = {"leg": "fund_radar", "raised": True, "error": "RuntimeError", "errors": 0}
    _art(
        cron_runs_dir,
        datetime(2099, 1, 5, 3, 30, tzinfo=timezone.utc),
        passenger_failures={"legs": [leg]},
    )
    [item] = _cron_lines(_get(client))
    assert "Nightly issues: 1 item" in item["label"]
    assert item["link"] == {"tab": "overview", "anchor": "adm-cron"}
    assert "fund_radar" not in json.dumps(item)  # counts and a link, never a copy of the card
    _art(cron_runs_dir, datetime(2099, 1, 6, 3, 30, tzinfo=timezone.utc))  # a clean pass
    assert all("Nightly issues" not in i["label"] for i in _cron_lines(_get(client)))


def test_a_cron_alarm_is_never_hidden_behind_nothing_open(
    client, cron_runs_dir, monkeypatch, no_users
):
    """The cron runs here and no complete dump is on disk: the Overview's backup alarm fires, so the Issues tab
    says so too, through the status route's own builder."""
    from domain.settings import get_settings

    _cron(cron_runs_dir)
    assert _cron_lines(_get(client)) == []  # the backup alarm off (this module's default): healthy
    monkeypatch.setenv("ALPHADECK_BACKUP_STALE_HOURS", "30")
    get_settings.cache_clear()
    got = _get(client)
    [item] = _cron_lines(got)
    assert item["label"] == "Cron health: unhealthy · 1 alarm"
    assert item["detail"] == "see the Overview's Cron health card"
    status = client.get("/admin/status").json()["cron"]
    assert status["status"] == "unhealthy" and len(status["alarms"]) == 1


def test_the_cron_line_counts(monkeypatch):
    from app.schemas_api import AdminCronOut, AdminNightlyIssuesOut

    class H:
        cron = AdminCronOut(status="healthy", detail="", alarms=[])

    assert admin_issues.cron_line(None, None) is None
    assert admin_issues.cron_line(H(), None) is None
    H.cron = AdminCronOut(status="gappy", detail="", alarms=[])
    block = AdminNightlyIssuesOut(thesis_fundamentals_errors=2, read_error=True)
    line = admin_issues.cron_line(H(), block)
    assert line.label == "Cron health: gappy · Nightly issues: 2 items"
    assert "could not be read" in line.detail
    H.cron = AdminCronOut(status="running", detail="", alarms=[])
    assert admin_issues.cron_line(H(), None) is None


def test_the_count_is_the_blocks_own_lines():
    from app.schemas_api import AdminNightlyIssuesOut

    assert admin_issues.nightly_count(None) == 0
    block = AdminNightlyIssuesOut(
        thesis_fundamentals_errors=2, cron_at_fallback=True, read_error=True
    )
    assert admin_issues.nightly_count(block) == 3


# --- (d) users' Slack deliveries -----------------------------------------------------------------------------


def test_a_users_failed_slack_delivery_is_open_by_email_never_the_url(client, db, no_users):
    bad = _user(db, f"slack-bad-{uuid.uuid4().hex[:6]}@issues.test")
    good = _user(db, f"slack-good-{uuid.uuid4().hex[:6]}@issues.test")
    _slack(db, bad, delivered=False, detail="http_404")
    _slack(db, good, delivered=True, detail="http_200")
    got = _get(client)
    [item] = got["open"]
    assert item["kind"] == "user_slack_failed" and item["area"] == "notify"
    assert item["subject"].startswith("slack-bad-")
    assert item["detail"] == (
        "http_404 on the nightly digest; only the user can replace the webhook in Settings"
    )
    assert item["link"] == {"tab": "users", "anchor": None}
    body = json.dumps(got)
    assert "hooks.slack.com" not in body and "abcdefABCDEF" not in body
    # a disabled user is never posted to, so their old record is not an issue
    with db.cursor() as cur:
        cur.execute("UPDATE app_user SET disabled_at = now() WHERE id = %s", (bad,))
    db.commit()
    assert _get(client)["open"] == []


def test_the_steward_read_returns_no_url(db, no_users):
    uid = _user(db, f"slack-read-{uuid.uuid4().hex[:6]}@issues.test")
    _slack(db, uid, delivered=False, detail="timeout", kind="armed_call")
    [row] = user_meta_repo.failed_deliveries(db)
    assert row.user_id == uid and row.detail == "timeout" and row.kind == "armed_call"
    assert _HOOK not in repr(row)


# --- the writer's own losses: a fact, never open --------------------------------------------------------------


def test_the_writer_losing_reports_is_a_fact_since_the_process_started(client, no_users):
    sink = ops_issue.DatabaseSink(autostart=False)
    sink.dropped, sink.failed = 2, 1
    previous = ops_issue.set_sink(sink)
    try:
        got = _get(client)
    finally:
        ops_issue.set_sink(previous)
    assert got["open"] == []
    [fact] = [f for f in got["facts"] if f["kind"] == "issue_log_dropped"]
    assert fact["detail"].startswith("the issue log dropped 3 reports since this process started (")
    # a report that never reached the sink counts too
    ops_issue.report("no_such_kind")
    [fact] = [
        f for f in client.get("/admin/issues").json()["facts"] if f["kind"] == "issue_log_dropped"
    ]
    assert fact["detail"].startswith("the issue log dropped 1 report since this process started (")
    ops_issue._lost = 0
    # the test suite's memory sink keeps no counters: nothing
    assert _get(client)["facts"] == []


# --- recent ------------------------------------------------------------------------------------------------


def test_recent_groups_one_issue_across_hours_with_its_total(client, db, no_users):
    _issue(db, "operator_slack_failed", hours_ago=5, n=3, message="HTTP 404")
    _issue(db, "operator_slack_failed", hours_ago=1, n=2, message="ConnectTimeout")
    got = _get(client)
    [item] = got["recent"]
    assert item["kind"] == "operator_slack_failed" and item["area"] == "notify"
    assert item["label"] == ops_issue.KINDS["operator_slack_failed"].label
    assert item["count"] == 5
    assert item["detail"] == "ConnectTimeout"  # the newest bucket's message
    assert datetime.fromisoformat(item["since"]) < datetime.fromisoformat(item["last"])


def test_an_unsent_message_shows_its_kind_and_reason_one_line_each(client, db, no_users):
    for message, reason in (("Armed push", "HTTP 404"), ("Nightly digest", "HTTP 404")):
        _issue(db, "message_not_sent", hours_ago=1, subject=message, message=reason)
    got = _get(client)
    assert got["open"] == []
    assert sorted((i["subject"], i["detail"], i["area"]) for i in got["recent"]) == [
        ("Armed push", "HTTP 404", "notify"),
        ("Nightly digest", "HTTP 404", "notify"),
    ]
    assert {i["label"] for i in got["recent"]} == {ops_issue.KINDS["message_not_sent"].label}


def test_recent_honors_days_and_orders_newest_first(client, db, no_users):
    _issue(
        db, "scheduled_job_failed", hours_ago=24 * 10, subject="warm_dashboards", message="exit 1"
    )
    _issue(db, "operator_slack_failed", hours_ago=2, message="HTTP 500")
    _issue(db, "scheduled_job_failed", hours_ago=1, subject="signin_prune", message="exit 2")
    assert [i["subject"] for i in _get(client)["recent"]] == ["signin_prune", None]
    got = _get(client, "/admin/issues?days=30")
    assert got["days"] == 30
    assert [i["subject"] for i in got["recent"]] == ["signin_prune", None, "warm_dashboards"]
    assert client.get("/admin/issues?days=31").status_code == 422
    assert client.get("/admin/issues?days=0").status_code == 422


def test_a_model_failure_names_its_seam_only(client, db, no_users):
    _issue(
        db, "model_call_failed", hours_ago=1, n=2, subject="decompose", message="APITimeoutError"
    )
    [item] = _get(client)["recent"]
    assert item["area"] == "model" and item["subject"] == "decompose"
    assert item["detail"] == "APITimeoutError"
    assert item["link"] == {"tab": "model-routing", "anchor": None}


def test_a_user_shows_by_email_and_a_gone_user_never_breaks_the_read(client, db, no_users):
    email = f"gone-{uuid.uuid4().hex[:6]}@issues.test"
    uid = _user(db, email)
    _issue(db, "operator_slack_failed", hours_ago=1, user_id=uid, message="HTTP 404")
    [item] = _get(client)["recent"]
    assert item["subject"] == email
    with db.cursor() as cur:
        # the log keeps the row, its user_id set NULL
        cur.execute("DELETE FROM app_user WHERE id = %s", (uid,))
    db.commit()
    [item] = _get(client)["recent"]
    assert item["subject"] is None and item["detail"] == "HTTP 404"
    # a user the account table does not answer for reads as a short id
    assert admin_issues._user_label({}, uid) == f"user {str(uid)[:8]}"


def test_a_company_without_a_ticker_or_cik_falls_back_to_a_short_id():
    sid = uuid.uuid4()
    assert admin_issues._company_label({}, {}, sid) == f"company {str(sid)[:8]}"
    assert admin_issues._company_label({sid: "ZZQC"}, {}, sid) == "ZZQC"


# --- fail-open -----------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "target",
    [
        (cron_steps, "read_steps"),
        (cron_run_log, "list_run_logs"),
        (ops_issue, "list_recent"),
        (user_meta_repo, "failed_deliveries"),
        (admin_status, "_identities"),
        (admin_issues, "_emails"),
        (admin_status, "_nightly_reads"),
        (admin_issues, "_writer_fact"),
        (admin_issues, "_step_items"),
        (admin_status, "cron_health"),
        (admin_status, "cron_present"),
    ],
    ids=lambda t: t[1],
)
def test_every_part_fails_open_into_read_error(
    client, db, cron_steps_dir, cron_runs_dir, monkeypatch, no_users, target
):
    _cron(cron_runs_dir)
    _step(cron_steps_dir, "warm_dashboards", 1, _NOW - timedelta(hours=9))
    uid = _user(db, f"fo-{uuid.uuid4().hex[:6]}@issues.test")
    _slack(db, uid, delivered=False, detail="http_410")
    _issue(db, "operator_slack_failed", hours_ago=1, message="HTTP 404")

    def boom(*a, **k):
        raise RuntimeError("read failed")

    module, name = target
    monkeypatch.setattr(module, name, boom)
    got = _get(client)
    assert got["read_error"] is True
    kinds = _kinds(got["open"]) + _kinds(got["recent"])
    # every part the fault did not touch is still returned
    if name not in ("read_steps", "_step_items", "list_run_logs", "cron_present"):
        assert "step_failed" in kinds
    if name != "failed_deliveries":
        assert "user_slack_failed" in kinds
    if name != "list_recent":
        assert "operator_slack_failed" in kinds


# --- the gate and privacy ------------------------------------------------------------------------------------


def test_the_gate_signed_out_401_and_a_plain_user_403(anon, db):  # noqa: F811
    sign_out(app)
    assert anon.get("/admin/issues").status_code == 401
    plain = _signed_in(db, "issues-plain@test.invalid")
    assert plain.get("/admin/issues").status_code == 403


def test_never_a_thesis_name_or_id(client, db, cron_runs_dir, no_users):
    tid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO thesis (id, tenant_id, name, narrative) VALUES (%s, %s, %s, %s)",
            (tid, FOUNDING_WORKSPACE_ID, "Private Card Gamma", "a private narrative"),
        )
    db.commit()
    theses = [{"id": str(tid), "name": "Private Card Gamma", "fundamentals_error": "boom"}]
    _art(
        cron_runs_dir,
        datetime(2099, 1, 5, 3, 30, tzinfo=timezone.utc),
        fundamentals_evaluated=True,
        theses=theses,
    )
    uid = _user(db, f"priv-{uuid.uuid4().hex[:6]}@issues.test")
    _issue(
        db,
        "model_call_failed",
        hours_ago=1,
        user_id=uid,
        subject="decompose",
        message="RateLimitError",
    )
    got = _get(client)
    assert "cron_health" in _kinds(got["open"])
    body = json.dumps(got)
    for secret in (
        "Private Card Gamma",
        str(tid),
        str(tid)[:8],
        "private narrative",
        str(FOUNDING_WORKSPACE_ID),
    ):
        assert secret not in body
