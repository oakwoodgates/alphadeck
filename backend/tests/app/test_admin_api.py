"""The admin ops surface (Slice 1) — /admin/status, /admin/runs, and the run-daily kick-off→poll job,
against the real test DB (the ``db`` fixture → alphadeck_test) with the network stubbed out.

The two invariant gates live here: **the reads write NOTHING** (proved by counting EVERY public table
before/after — a pure ops surface must own no tables), and **the trigger is idempotent to a re-click**
(the second full pass appends ZERO calls rows — COUNT the table, not the read). Staleness pins the
clock via the router's ``_now`` seam: 2026-07-17 is a Friday, 07-20 the following Monday — the
don't-cry-wolf weekend pair. The run history reads the cron's own artifacts (redirected to tmp by the
autouse ``cron_runs_dir`` fixture in this package's conftest)."""

from __future__ import annotations

import json
import uuid
from datetime import date, datetime, timedelta, timezone

import pytest

from app.routers import admin
from db.session import DEFAULT_TENANT_ID
from domain.feed_kinds import StaleFeedLabel
from domain.settings import get_settings
from pipeline import bounded_pass, daily, daily_job
from pipeline.backup import DUMP_COMPLETE_MARKER
from pipeline.cron_run_log import build_run_payload, write_cron_run_log
from pipeline.daily import ThesisRunResult
from pipeline.tape_health import StaleTape
from repositories import calls_repo

_FRI = date(2026, 7, 17)
_MON = date(2026, 7, 20)

# The hole-aware read's week — the MEASURED prod shape (2026-09-08 Tue fired Wed 09:09 and recorded
# Wednesday, leaving Tuesday with no call-of-record under a CURRENT edge): 09-07 Mon … 09-10 Thu.
_S_MON = date(2026, 9, 7)
_S_TUE = date(2026, 9, 8)
_S_WED = date(2026, 9, 9)
_S_THU = date(2026, 9, 10)


@pytest.fixture(autouse=True)
def _inline_daily_jobs(monkeypatch):
    """Run daily jobs INLINE (synchronously) so a kicked-off run is terminal by the time the 202
    returns — no thread-timing flakiness, no race with the test-DB teardown. Reset the in-process
    registry per test. (The job still opens its OWN ``connect()`` to alphadeck_test and sees the
    helpers' COMMITTED rows — exactly the prod path, minus the thread.)"""
    daily_job.reset_state()
    monkeypatch.setattr(
        daily_job, "_DEFAULT_EXECUTOR", lambda job, run: daily_job._run_job(job, run)
    )
    # ...and run the PASS in this process (``pass_payload`` — the same body the bounded runner's child
    # runs), so a test's monkeypatches and tmp homes reach it. The child-process bound itself is proved in
    # tests/pipeline/test_bounded_pass.py; the wiring to it by the two tests that restore it below.
    monkeypatch.setattr(admin, "run_admin_pass", lambda **kw: bounded_pass.pass_payload())
    yield
    daily_job.reset_state()


def _no_network(monkeypatch):
    """Stub the cron's ingest step so a pass never hits the network (the test_daily discipline)."""
    monkeypatch.setattr(daily, "ingest_thesis", lambda *a, **k: [])


def _pin(monkeypatch, now: datetime) -> None:
    """Pin the router's container-local clock seam (the schedule math itself is pure over it)."""
    monkeypatch.setattr(admin, "_now", lambda: now)


# Friday 2026-07-17, 14:00 ET: a market session. "Run daily now" refuses on a day with no session (409), so a
# run-daily test pins the router's clock to this one and passes on any weekday or weekend.
_SESSION_AFTERNOON = datetime(2026, 7, 17, 18, 0, tzinfo=timezone.utc)


def _on_a_session(monkeypatch) -> None:
    _pin(monkeypatch, _SESSION_AFTERNOON)


def _thesis(db, name):
    tid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO thesis (id, tenant_id, name, narrative) VALUES (%s, %s, %s, %s)",
            (tid, DEFAULT_TENANT_ID, name, "n"),
        )
    db.commit()
    return tid


def _calls(db, thesis_id):
    return calls_repo.list_for_thesis(db, thesis_id)  # the full append-only history (every row)


def _tr(**kw) -> ThesisRunResult:
    return ThesisRunResult(thesis_id=uuid.uuid4(), name="T", **kw)


def _artifact(
    *,
    asof: date,
    at: datetime,
    allow_live: bool = True,
    results=None,
    catch_up: bool = False,
    benchmark_errors: int = 0,
    benchmark_leg_failed: bool = False,
    tape_evaluated: bool = False,
    tape_stale_new: tuple[StaleFeedLabel, ...] = (),
    tape_stale_days: int = 5,
    fund_shares_stale_days: int = 7,
    **phase_1b,
):
    """Write a run-of-record artifact through the REAL writer (into the conftest-redirected tmp home).
    ``phase_1b`` passes the identity / env / name-error / audit keys straight to the writer."""
    results = results if results is not None else [_tr(recorded=True, edgar_fetches=88)]
    path = write_cron_run_log(
        results,
        asof=asof,
        allow_live=allow_live,
        started_at=at,
        finished_at=at + timedelta(minutes=2),
        catch_up=catch_up,
        benchmark_errors=benchmark_errors,
        benchmark_leg_failed=benchmark_leg_failed,
        tape_evaluated=tape_evaluated,
        tape_stale_new=tape_stale_new,
        tape_stale_days=tape_stale_days,
        fund_shares_stale_days=fund_shares_stale_days,
        **phase_1b,
    )
    assert path is not None
    return path


def _seed_nights(db, monkeypatch, *asofs: date) -> None:
    """Land one call-of-record per as-of through the REAL daily pass (network stubbed) — the record the
    hole-aware read scans. A night NOT in ``asofs`` has no calls row: a hole."""
    _no_network(monkeypatch)
    _thesis(db, "T")
    for asof in asofs:
        daily.run_daily(db, asof=asof, allow_live=True)


# --- /admin/status: the freshness + health summary ---


def test_status_never_ran_and_never_begun_record_is_QUIET(client):
    """Fresh install: no calls, no artifacts. The record-never-begun state is quiet (stale False,
    days_behind None — decision #5), and the cron verdict is never_ran, not an alarm."""
    body = client.get("/admin/status").json()
    assert body["record"]["edge"] is None
    assert body["record"]["days_behind"] is None
    assert body["record"]["stale"] is False
    assert "never begun" in body["record"]["reason"]
    assert body["last_run"] is None
    assert body["cron"]["status"] == "never_ran"


def test_status_fri_edge_monday_morning_current_monday_night_stale(client, db, monkeypatch):
    """THE spec case: staleness is measured against the last EXPECTED Mon-Fri+RUN_AT run, never raw
    (today - edge) — a Friday edge Monday 09:00 is CURRENT (quiet); the same edge Monday 23:00 (past
    the 22:30 RUN_AT) is 1 behind (loud)."""
    _no_network(monkeypatch)
    _thesis(db, "T")
    daily.run_daily(db, asof=_FRI, allow_live=True)  # the record edge lands on Friday
    _artifact(asof=_FRI, at=datetime(2026, 7, 17, 22, 30, tzinfo=timezone.utc))

    _pin(monkeypatch, datetime(2026, 7, 20, 9, 0))  # Monday morning, before RUN_AT
    body = client.get("/admin/status").json()
    assert body["record"]["edge"] == "2026-07-17"
    assert body["record"]["expected_asof"] == "2026-07-17"  # Monday's run isn't due yet
    assert body["record"]["days_behind"] == 0
    assert body["record"]["stale"] is False  # don't cry wolf over a weekend
    assert body["cron"]["status"] == "healthy"
    assert body["last_run"]["asof"] == "2026-07-17" and body["last_run"]["healthy"] is True

    _pin(monkeypatch, datetime(2026, 7, 20, 23, 0))  # Monday night, past RUN_AT
    body = client.get("/admin/status").json()
    assert body["record"]["expected_asof"] == "2026-07-20"
    assert body["record"]["days_behind"] == 1
    assert body["record"]["stale"] is True
    assert body["cron"]["status"] == "stale"
    assert "behind" in body["cron"]["detail"]


def test_status_unhealthy_when_last_run_FROZE_even_with_a_current_record(client, db, monkeypatch):
    """Decision #7 — the R1 lesson: a FROZEN run (live, 0 EDGAR fetches) appends nothing yet keeps the
    edge current-looking; it must read as LOUD as stale, never hide behind a green 'healthy'."""
    _no_network(monkeypatch)
    _thesis(db, "T")
    daily.run_daily(db, asof=_MON, allow_live=True)  # edge = Monday (current)
    _artifact(
        asof=_MON,
        at=datetime(2026, 7, 20, 22, 30, tzinfo=timezone.utc),
        results=[_tr(recorded=False, edgar_fetches=0)],  # live + 0 fetches = the freeze fingerprint
    )
    _pin(monkeypatch, datetime(2026, 7, 20, 23, 0))
    body = client.get("/admin/status").json()
    assert body["record"]["stale"] is False  # the record LOOKS fine…
    assert body["cron"]["status"] == "unhealthy"  # …but the bad run is loud anyway
    assert "FROZEN" in body["cron"]["detail"]
    assert body["last_run"]["healthy"] is False
    assert any("FROZEN" in p for p in body["last_run"]["problems"])


def test_status_a_benign_no_live_dev_run_is_NOT_unhealthy(client, db, monkeypatch):
    """Honest loudness: a hand-run --no-live pass writes an artifact whose assessor note is benign
    ('not an error') — the cron verdict must not cry 'unhealthy' over a dev run."""
    _no_network(monkeypatch)
    _thesis(db, "T")
    daily.run_daily(db, asof=_MON, allow_live=True)  # edge = Monday (current)
    _artifact(
        asof=_MON,
        at=datetime(2026, 7, 20, 22, 40, tzinfo=timezone.utc),
        allow_live=False,
        results=[_tr(withheld_reason="no-live", edgar_fetches=0)],
    )
    _pin(monkeypatch, datetime(2026, 7, 20, 23, 0))
    body = client.get("/admin/status").json()
    assert body["last_run"]["mode"] == "no-live"
    assert body["last_run"]["healthy"] is False  # the assessor notes it…
    assert any("not an error" in p for p in body["last_run"]["problems"])
    assert body["cron"]["status"] == "healthy"  # …but it is a note, not an alarm


def test_status_unhealthy_when_the_BENCHMARK_refresh_failed(client, db, monkeypatch):
    """G4 — the shared-input alarm: the per-thesis counts are spotless (calls recorded, fetches healthy)
    and the record edge is current, yet the SPY/IWM tape did not refresh — so every call that night read a
    stale benchmark_rs input. That must be LOUD, not a line on a stdout nobody kept."""
    _no_network(monkeypatch)
    _thesis(db, "T")
    daily.run_daily(db, asof=_MON, allow_live=True)  # edge = Monday (current)
    _artifact(
        asof=_MON,
        at=datetime(2026, 7, 20, 22, 30, tzinfo=timezone.utc),
        results=[_tr(recorded=True, edgar_fetches=88)],  # the per-thesis run is CLEAN
        benchmark_errors=2,
    )
    _pin(monkeypatch, datetime(2026, 7, 20, 23, 0))
    body = client.get("/admin/status").json()
    assert body["record"]["stale"] is False  # nothing else looks wrong…
    assert body["last_run"]["healthy"] is False
    assert any("benchmark refresh error" in p for p in body["last_run"]["problems"])
    assert body["cron"]["status"] == "unhealthy"  # …a real alarm, not a benign note
    assert "benchmark" in body["cron"]["detail"]


def test_runs_history_re_derives_the_BENCHMARK_verdict_and_tolerates_an_old_artifact(
    client, cron_runs_dir
):
    """Two properties of the artifact-sourced history in one read: a night whose benchmark LEG died
    re-reads as unhealthy forever (the verdict the run itself paged), and an artifact written BEFORE the
    keys existed still parses clean — a strict read would raise, the caller would skip it fail-open, and
    the history would silently blank after the deploy."""
    import json as _json

    _artifact(
        asof=_FRI,
        at=datetime(2026, 7, 17, 22, 30, tzinfo=timezone.utc),
        benchmark_leg_failed=True,
    )
    legacy = _artifact(asof=_FRI, at=datetime(2026, 7, 17, 22, 40, tzinfo=timezone.utc))
    doc = _json.loads(legacy.read_text(encoding="utf-8"))
    del doc["benchmark_errors"], doc["benchmark_leg_failed"]  # the pre-deploy artifact shape
    legacy.write_text(_json.dumps(doc), encoding="utf-8")

    runs = client.get("/admin/runs").json()["runs"]
    assert len(runs) == 2  # BOTH rows rendered — the old one was not skipped
    newest, older = runs[0], runs[1]  # newest-first (22:40 then 22:30)
    assert newest["healthy"] is True and newest["problems"] == []  # the legacy artifact reads clean
    assert older["healthy"] is False
    assert any("BENCHMARK REFRESH LEG FAILED" in p for p in older["problems"])


# --- the hole-aware read: missed nights under a CURRENT edge (the wrong-day shape) ---


def test_status_GAPPY_when_a_weekday_inside_the_window_has_no_record(client, db, monkeypatch):
    """THE measured shape: Mon, Wed, Thu recorded — Tuesday's run fired Wednesday morning and recorded
    Wednesday, so Tuesday has NO call-of-record. The edge (Thu) is CURRENT Thursday night and the last run
    is clean, so every existing check reads green — the hole read must be loud: missed 1, the date listed,
    the verdict `gappy`."""
    _seed_nights(db, monkeypatch, _S_MON, _S_WED, _S_THU)
    _artifact(asof=_S_THU, at=datetime(2026, 9, 10, 22, 30, tzinfo=timezone.utc))
    _pin(monkeypatch, datetime(2026, 9, 10, 23, 0))  # Thursday night, past RUN_AT
    body = client.get("/admin/status").json()
    assert body["record"]["edge"] == "2026-09-10"
    assert body["record"]["days_behind"] == 0 and body["record"]["stale"] is False  # edge: current
    assert body["record"]["missed"] == 1
    assert body["record"]["missed_asofs"] == ["2026-09-08"]
    assert body["record"]["window_days"] == 10
    # the reason no longer says "no run is missing"; since G2c it names the CUTOFF a night must clear
    assert "no post-22:30 call-of-record" in body["record"]["reason"]
    # ...and this night has NO row at all, so it is not the daytime-only shape
    assert body["record"]["daytime_only_asofs"] == []
    assert body["last_run"]["healthy"] is True
    assert body["cron"]["status"] == "gappy"
    assert "2026-09-08" in body["cron"]["detail"] and "hole" in body["cron"]["detail"]


def test_status_a_CLEAN_window_is_healthy_with_no_holes_mentioned(client, db, monkeypatch):
    """Honest loudness: a record with every scheduled night present reads healthy — missed 0, an empty
    list, and no mention of holes anywhere (a control that doesn't discriminate stays silent)."""
    _seed_nights(db, monkeypatch, _S_MON, _S_TUE, _S_WED)
    _artifact(asof=_S_WED, at=datetime(2026, 9, 9, 22, 30, tzinfo=timezone.utc))
    _pin(monkeypatch, datetime(2026, 9, 9, 23, 0))  # Wednesday night
    body = client.get("/admin/status").json()
    assert body["record"]["missed"] == 0 and body["record"]["missed_asofs"] == []
    assert body["record"]["reason"] == "current — no scheduled run is missing"
    assert body["cron"]["status"] == "healthy"
    assert "hole" not in body["cron"]["detail"]


def test_status_STALE_wins_over_gappy(client, db, monkeypatch):
    """Priority: a stale edge AND a hole → `stale` (the louder, more actionable verdict) — but the hole
    list still carries both the interior hole and the missing expected day (deliberately in both reads).
    """
    _seed_nights(db, monkeypatch, _S_MON, _S_WED)  # Tuesday hole; Thursday never recorded
    _artifact(asof=_S_WED, at=datetime(2026, 9, 9, 22, 30, tzinfo=timezone.utc))
    _pin(monkeypatch, datetime(2026, 9, 10, 23, 0))  # Thursday night: Thursday's run is expected
    body = client.get("/admin/status").json()
    assert body["record"]["days_behind"] == 1 and body["record"]["stale"] is True
    assert body["record"]["missed"] == 2
    assert body["record"]["missed_asofs"] == ["2026-09-08", "2026-09-10"]
    assert body["cron"]["status"] == "stale"
    assert "behind" in body["record"]["reason"]  # the stale wording keeps its exact meaning


def test_runs_a_CATCH_UP_row_with_zero_fetches_is_healthy_and_tagged(client, db, monkeypatch):
    """The Python side of the sidecar's late-wake catch-up: a `--catch-up` pass runs inside the EDGAR TTL
    and legitimately fetches ~0. Its artifact carries catch_up=true, the history re-derives health WITHOUT
    the freeze predicate (healthy, tagged), and — as the LAST run — it must not paint the cron unhealthy.
    The SAME numbers on a scheduled artifact still read FROZEN (the existing contract is untouched).
    """
    _seed_nights(db, monkeypatch, _S_TUE, _S_WED)
    zero = [_tr(recorded=False, edgar_fetches=0)]
    _artifact(asof=_S_TUE, at=datetime(2026, 9, 9, 3, 0, tzinfo=timezone.utc), results=zero)
    _artifact(
        asof=_S_WED,
        at=datetime(2026, 9, 10, 3, 5, tzinfo=timezone.utc),
        results=zero,
        catch_up=True,
    )
    runs = client.get("/admin/runs").json()["runs"]
    assert [r["asof"] for r in runs] == ["2026-09-09", "2026-09-08"]
    caught_up, scheduled = runs
    assert caught_up["catch_up"] is True and caught_up["healthy"] is True
    assert caught_up["problems"] == []
    assert scheduled["catch_up"] is False and scheduled["healthy"] is False
    assert any("FROZEN" in p for p in scheduled["problems"])

    _pin(monkeypatch, datetime(2026, 9, 9, 23, 0))  # Wednesday night: edge Wed is current
    body = client.get("/admin/status").json()
    assert body["last_run"]["catch_up"] is True
    assert body["cron"]["status"] == "healthy"  # the catch-up's ~0 fetches are not an alarm


# --- /admin/runs: the run history ---


def test_runs_newest_first_skip_unreadable_and_limit(client, cron_runs_dir):
    _artifact(asof=date(2026, 7, 16), at=datetime(2026, 7, 16, 22, 30, tzinfo=timezone.utc))
    _artifact(asof=_FRI, at=datetime(2026, 7, 17, 22, 30, tzinfo=timezone.utc))
    _artifact(asof=_MON, at=datetime(2026, 7, 20, 22, 30, tzinfo=timezone.utc))
    # a corrupt artifact that SORTS between the real ones — skipped fail-open, never a failed history
    (cron_runs_dir / "20260718T000000Z.json").write_text("{ not json", encoding="utf-8")

    body = client.get("/admin/runs").json()
    assert [r["asof"] for r in body["runs"]] == ["2026-07-20", "2026-07-17", "2026-07-16"]
    assert all(r["healthy"] is True for r in body["runs"])

    body = client.get("/admin/runs", params={"limit": 2}).json()
    assert [r["asof"] for r in body["runs"]] == ["2026-07-20", "2026-07-17"]


def test_runs_empty_when_no_artifacts(client):
    assert client.get("/admin/runs").json() == {"runs": [], "unreadable": 0}


def test_runs_show_the_WHOLE_pass_time_and_its_slowest_leg_from_the_timings_block(
    client, cron_runs_dir
):
    """X5 — measurement only: the row carries the artifact's whole-pass total and its slowest leg; an
    artifact written before X5 (no `timings`) reads null, never an unparseable row."""
    timings = {
        "v": 1,
        "total_s": 905.25,
        "legs": {"form4": 300.5, "submissions": 200.0, "other": 12.0},
        "theses": [],
    }
    _artifact(asof=_MON, at=datetime(2026, 7, 20, 22, 30, tzinfo=timezone.utc), timings=timings)
    _artifact(asof=_FRI, at=datetime(2026, 7, 17, 22, 30, tzinfo=timezone.utc))  # pre-X5 shape

    new, old = client.get("/admin/runs").json()["runs"]
    assert (new["pass_total_s"], new["top_leg"], new["top_leg_s"]) == (905.25, "form4", 300.5)
    assert (old["pass_total_s"], old["top_leg"], old["top_leg_s"]) == (None, None, None)
    assert (
        new["healthy"] is True and old["healthy"] is True
    )  # a measurement never moves the verdict


# --- the pure-ops invariant: the reads WRITE NOTHING ---


def _table_counts(db) -> dict[str, int]:
    """COUNT every public base table — the writes-nothing gate counts the tables, never trusts a read."""
    with db.cursor() as cur:
        cur.execute(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = 'public' AND table_type = 'BASE TABLE' ORDER BY table_name"
        )
        names = [r["table_name"] for r in cur.fetchall()]
        counts: dict[str, int] = {}
        for n in names:
            cur.execute(f'SELECT COUNT(*) AS n FROM "{n}"')  # names come from the catalog, quoted
            counts[n] = cur.fetchone()["n"]
        return counts


def test_admin_reads_write_NOTHING(client, db, monkeypatch):
    """The slice's structural bound: /admin/status + /admin/runs are a pure ops READ surface — every
    public table holds exactly as many rows after the reads as before (over real seeded state, so the
    reads actually traverse data)."""
    _no_network(monkeypatch)
    _thesis(db, "T")
    daily.run_daily(db, asof=_FRI, allow_live=True)
    _artifact(asof=_FRI, at=datetime(2026, 7, 17, 22, 30, tzinfo=timezone.utc))
    before = _table_counts(db)
    assert client.get("/admin/status").status_code == 200
    assert client.get("/admin/runs").status_code == 200
    # the Issues tab (admin_issues.py) is a read too: the issue log, the step files, the Slack records
    assert client.get("/admin/issues").status_code == 200
    assert client.get("/admin/issues?days=30").status_code == 200
    # the Skipped filings card and the list under a kind (admin_skips.py)
    assert client.get("/admin/skips").status_code == 200
    assert client.get("/admin/skips/form4_unparseable?sort=company&dir=asc").status_code == 200
    # the Failing fetches card (admin_failing_fetches.py)
    assert client.get("/admin/failing-fetches").status_code == 200
    assert _table_counts(db) == before


# --- POST /admin/run-daily + the poll: the one explicit trigger ---


def test_run_daily_202_poll_done_shows_in_history_and_reclick_is_idempotent(
    client, db, monkeypatch
):
    """The full trigger loop: 202 + job_id → poll done with the run's counts → the pass wrote the SAME
    artifact the cron writes (it shows in /admin/runs) and the call-of-record landed. Then THE
    idempotency gate: a re-click runs the full pass again and appends ZERO calls rows — asserted by
    COUNTING the table (the read dedups, so a duplicate would hide behind it)."""
    _no_network(monkeypatch)
    _on_a_session(monkeypatch)
    tid = _thesis(db, "T")

    kicked = client.post("/admin/run-daily")
    assert kicked.status_code == 202
    job_id = kicked.json()["job_id"]
    assert kicked.json()["status"] == "running"

    polled = client.get(f"/admin/run-daily/jobs/{job_id}")
    assert polled.status_code == 200
    body = polled.json()
    assert body["status"] == "done" and body["error"] is None
    run = body["result"]
    assert run["mode"] == "live" and run["theses"] == 1
    assert run["appended"] == 1 and run["unchanged"] == 0
    assert len(_calls(db, tid)) == 1  # the call-of-record landed

    # the manual run is in the history exactly like a nightly one (same artifact, same shape)
    hist = client.get("/admin/runs").json()["runs"]
    assert len(hist) == 1 and hist[0]["appended"] == 1 and hist[0]["asof"] == run["asof"]

    # …and the record edge advanced to the pass's asof (today)
    status = client.get("/admin/status").json()
    assert status["record"]["edge"] == run["asof"]

    # THE re-click: a second full pass on unchanged facts appends NOTHING — count the table
    kicked2 = client.post("/admin/run-daily")
    assert kicked2.status_code == 202  # the slot freed on completion; a re-click is allowed
    body2 = client.get(f"/admin/run-daily/jobs/{kicked2.json()['job_id']}").json()
    assert body2["status"] == "done"
    assert body2["result"]["appended"] == 0 and body2["result"]["unchanged"] == 1
    assert len(_calls(db, tid)) == 1  # STILL one row — the table did not grow


def test_run_daily_409_while_a_run_is_in_flight(client, monkeypatch):
    """The concurrent-run guard: while a job holds the single slot, a second kick-off is 409 — a
    double-click can never stack a second live pass."""
    _on_a_session(monkeypatch)
    monkeypatch.setattr(daily_job, "_DEFAULT_EXECUTOR", lambda job, run: None)  # stays running
    assert client.post("/admin/run-daily").status_code == 202
    second = client.post("/admin/run-daily")
    assert second.status_code == 409
    assert "already in progress" in second.json()["detail"]


def test_run_daily_failure_is_a_visible_failed_job(client, monkeypatch):
    """A pass that raises becomes a VISIBLE failed job on the poll (operator-facing message, no result)
    — never a silent 500, and the slot frees so the operator can retry."""

    def boom(**kw):
        raise RuntimeError("db exploded")

    monkeypatch.setattr(admin, "run_admin_pass", boom)
    _on_a_session(monkeypatch)
    job_id = client.post("/admin/run-daily").json()["job_id"]
    body = client.get(f"/admin/run-daily/jobs/{job_id}").json()
    assert body["status"] == "failed" and body["result"] is None
    assert "db exploded" in body["error"]
    # the slot was freed — the trigger isn't bricked
    assert client.post("/admin/run-daily").status_code == 202


def test_run_daily_job_runs_the_BOUNDED_pass_with_the_ONE_run_timeout(client, monkeypatch):
    """The wiring: the job runs the pass through the bounded runner (a child process), with the run
    timeout the sidecar enforces (``Settings.cron_run_timeout_s``), and its payload is the poll's result.
    The runner itself is stubbed here — the real child, lock and timeout are proved in
    tests/pipeline/test_bounded_pass.py."""
    monkeypatch.setattr(
        admin, "run_admin_pass", bounded_pass.run_admin_pass
    )  # undo the inline seam
    seen = []

    def _runner(body, **kw):
        seen.append((body, kw))
        at = datetime(2026, 7, 20, 22, 30, tzinfo=timezone.utc)
        return build_run_payload(
            [_tr(recorded=True)], asof=_MON, allow_live=True, started_at=at, finished_at=at
        )

    monkeypatch.setattr(bounded_pass, "run_bounded", _runner)
    _on_a_session(monkeypatch)
    job_id = client.post("/admin/run-daily").json()["job_id"]
    body = client.get(f"/admin/run-daily/jobs/{job_id}").json()

    assert body["status"] == "done" and body["result"]["asof"] == _MON.isoformat()
    assert seen == [
        (bounded_pass.pass_payload, {"timeout_s": float(get_settings().cron_run_timeout_s)})
    ]


def test_a_TIMED_OUT_admin_pass_is_a_visible_failed_job_that_SAYS_so(client, monkeypatch):
    """Past the run timeout the job fails with the runner's words — the pass was stopped, its artifact is
    marked crashed, the lock released — never a spinner, and the slot frees for a retry."""

    def _timed_out(**kw):
        raise bounded_pass.PassTimedOut(
            "the pass ran past the run timeout (5400 s) and was stopped — its run artifact is marked "
            "crashed and the run lock was released with it"
        )

    monkeypatch.setattr(admin, "run_admin_pass", _timed_out)
    _on_a_session(monkeypatch)
    job_id = client.post("/admin/run-daily").json()["job_id"]
    body = client.get(f"/admin/run-daily/jobs/{job_id}").json()
    assert body["status"] == "failed" and "ran past the run timeout (5400 s)" in body["error"]
    assert client.post("/admin/run-daily").status_code == 202


def test_poll_unknown_job_is_404(client):
    r = client.get("/admin/run-daily/jobs/no-such-job")
    assert r.status_code == 404
    assert "not found" in r.json()["detail"]


@pytest.mark.parametrize(
    "now, says",
    [
        (
            datetime(2026, 7, 18, 15, 0, tzinfo=timezone.utc),
            "2026-07-18 is not a market session (a weekend)",
        ),
        (
            datetime(2026, 11, 26, 15, 0, tzinfo=timezone.utc),
            "2026-11-26 is not a market session (a market holiday (Thanksgiving Day))",
        ),
    ],
)
def test_run_daily_409_on_a_day_that_is_not_a_session(client, monkeypatch, now, says):
    """No pass is expected on a weekend or an NYSE holiday: the click is a 409 that says so and points at
    the boot catch-up and ``pipeline.backfill``; no lock probe, no job, no pass."""
    started, probed = [], []
    monkeypatch.setattr(admin, "start_daily_job", lambda run: started.append(run) or "x")
    monkeypatch.setattr(admin, "probe_pass_lock", lambda: probed.append(1))
    _pin(monkeypatch, now)
    r = client.post("/admin/run-daily")
    assert r.status_code == 409, r.text
    detail = r.json()["detail"]
    assert detail.startswith("No pass is expected today:") and says in detail
    assert (
        "catch-up at its next boot" in detail
        and "python -m pipeline.backfill --asof <night>" in detail
    )
    assert started == [] and probed == []


def test_run_daily_runs_on_a_session_half_day(client, monkeypatch):
    """The half-day after Thanksgiving is a session: the click starts the job."""
    started = []
    monkeypatch.setattr(admin, "start_daily_job", lambda run: started.append(run) or "x")
    monkeypatch.setattr(admin, "probe_pass_lock", lambda: None)
    _pin(monkeypatch, datetime(2026, 11, 27, 15, 0, tzinfo=timezone.utc))
    r = client.post("/admin/run-daily")
    assert r.status_code == 202 and len(started) == 1


# --- G5a: the price-tape freshness panel + the verdict it must NOT change -----------------------------


def _stale_row(ticker, *, sid=None, edge=None, kind="price", closed_at=None):
    return StaleTape(
        ticker=ticker, security_id=sid or uuid.uuid4(), edge=edge, kind=kind, closed_at=closed_at
    )


def test_status_tape_lists_every_currently_stale_tape_with_its_EDGE(client, cron_runs_dir, db):
    """The panel is the operator's "is it watched?" view for prices, ARTIFACT-sourced (this router still
    owns no tables). Each row must name WHICH security, WHEN its tape stopped, and under which thesis —
    a count alone is unactionable. A ticker-less row is kept and identified by id (#9)."""
    a, b = uuid.uuid4(), uuid.uuid4()
    one = _thesis(
        db, "Thesis One"
    )  # a card in the caller's workspace: its NAME shows (others: ids only)
    _artifact(
        asof=_MON,
        at=datetime(2026, 7, 20, 22, 30, tzinfo=timezone.utc),
        results=[
            ThesisRunResult(
                thesis_id=one,
                name="Thesis One",
                recorded=True,
                edgar_fetches=88,
                tape_stale=(
                    _stale_row("AAA", sid=a, edge=date(2026, 6, 30)),
                    _stale_row(None, sid=b),
                ),
            )
        ],
        tape_evaluated=True,
        tape_stale_new=(StaleFeedLabel("price", "AAA"),),
    )
    body = client.get("/admin/status").json()

    tape = body["tape"]
    assert tape is not None
    assert tape["stale_days"] == 5 and tape["asof"] == "2026-07-20"
    assert tape["newly_stale"] == ["AAA"]  # the LABELS, never the raw {kind, label} objects
    rows = {r["security_id"]: r for r in tape["stale"]}
    assert rows[str(a)]["ticker"] == "AAA" and rows[str(a)]["edge"] == "2026-06-30"
    assert rows[str(a)]["thesis"] == "Thesis One"
    assert rows[str(b)]["ticker"] is None and rows[str(b)]["edge"] is None  # kept, not dropped


def test_status_tape_counts_the_rows_it_could_not_read(client, cron_runs_dir):
    """A malformed stale row, or a malformed row of Massive.com's check, is counted once and the rest still list."""
    _artifact(
        asof=_MON,
        at=datetime(2026, 7, 20, 22, 30, tzinfo=timezone.utc),
        results=[
            ThesisRunResult(
                thesis_id=uuid.uuid4(),
                name="T",
                recorded=True,
                edgar_fetches=88,
                tape_stale=(_stale_row("AAA", edge=date(2026, 6, 30)),),
            )
        ],
        tape_evaluated=True,
    )
    tape = client.get("/admin/status").json()["tape"]
    assert (tape["unreadable"], tape["massive_unreadable"]) == (0, 0)
    (path,) = cron_runs_dir.glob("*.json")
    doc = json.loads(path.read_text(encoding="utf-8"))
    doc["theses"][0]["tape_stale"] += ["junk", "junk"]
    doc["tape_crosscheck"] = {"evaluated": True, "stale_traded": ["junk"]}
    path.write_text(json.dumps(doc), encoding="utf-8")
    tape = client.get("/admin/status").json()["tape"]
    assert [r["ticker"] for r in tape["stale"]] == ["AAA"]
    assert (tape["unreadable"], tape["massive_unreadable"]) == (1, 1)


def test_status_tape_marks_a_CLOSED_delisted_row_with_its_date(client, cron_runs_dir):
    """G5b — a stopped tape whose name filed a SEC delisting form rides the wire as CLOSED: closed_at set to
    the delisting date, still listed on the panel (never dropped, #9), while a plain feed-gap row keeps
    closed_at null. The closed name is absent from newly_stale — it does not page (#7/WB#3)."""
    _artifact(
        asof=_MON,
        at=datetime(2026, 7, 20, 22, 30, tzinfo=timezone.utc),
        results=[
            ThesisRunResult(
                thesis_id=uuid.uuid4(),
                name="T",
                recorded=True,
                edgar_fetches=88,
                tape_stale=(
                    _stale_row("GONE", edge=date(2026, 6, 30), closed_at=date(2026, 7, 2)),
                    _stale_row("DEAD", edge=date(2026, 6, 30)),
                ),
            )
        ],
        tape_evaluated=True,
        tape_stale_new=(StaleFeedLabel("price", "DEAD"),),  # only the feed gap paged
    )
    tape = client.get("/admin/status").json()["tape"]

    rows = {r["ticker"]: r for r in tape["stale"]}
    assert rows["GONE"]["closed_at"] == "2026-07-02"  # the delisting date rides the wire
    assert rows["DEAD"]["closed_at"] is None  # a feed gap stays a repair row
    assert tape["newly_stale"] == ["DEAD"]  # the closed name never pages


def test_status_tape_carries_the_RENAMED_marker_and_EDGARs_tickers(client, cron_runs_dir):
    """T1 — a renamed repair row rides the wire with `renamed: true` and EDGAR's current symbols, so the
    panel can read "renamed — EDGAR lists OPNW"; a plain repair row reads not-renamed."""
    _artifact(
        asof=_MON,
        at=datetime(2026, 7, 20, 22, 30, tzinfo=timezone.utc),
        results=[
            ThesisRunResult(
                thesis_id=uuid.uuid4(),
                name="T",
                recorded=True,
                edgar_fetches=88,
                tape_stale=(
                    StaleTape(
                        ticker="VRME",
                        security_id=uuid.uuid4(),
                        edge=date(2026, 7, 10),
                        renamed=True,
                        edgar_tickers=("OPNW",),
                    ),
                    _stale_row("DEAD", edge=date(2026, 6, 30)),
                ),
            )
        ],
        tape_evaluated=True,
    )
    rows = {r["ticker"]: r for r in client.get("/admin/status").json()["tape"]["stale"]}
    assert rows["VRME"]["renamed"] is True and rows["VRME"]["edgar_tickers"] == ["OPNW"]
    assert rows["VRME"]["closed_at"] is None  # a renamed row is a REPAIR row, never closed
    assert rows["DEAD"]["renamed"] is False and rows["DEAD"]["edgar_tickers"] is None


def test_status_tape_reads_a_PRE_T1_row_as_NOT_renamed(client, cron_runs_dir):
    """An artifact written before T1 has no `renamed` / `edgar_tickers` keys: it must read clean, as a
    plain repair row (`.get`), never raise and blank the panel."""
    path = _artifact(
        asof=_MON,
        at=datetime(2026, 7, 20, 22, 30, tzinfo=timezone.utc),
        results=[
            ThesisRunResult(
                thesis_id=uuid.uuid4(),
                name="T",
                recorded=True,
                edgar_fetches=88,
                tape_stale=(_stale_row("OLD", edge=date(2026, 6, 30)),),
            )
        ],
        tape_evaluated=True,
    )
    doc = json.loads(path.read_text(encoding="utf-8"))
    for row in doc["theses"][0]["tape_stale"]:
        del row["renamed"], row["edgar_tickers"]
    path.write_text(json.dumps(doc), encoding="utf-8")

    (row,) = client.get("/admin/status").json()["tape"]["stale"]
    assert row["ticker"] == "OLD" and row["renamed"] is False and row["edgar_tickers"] is None


def test_status_tape_DEDUPS_a_security_held_by_two_theses(client, cron_runs_dir, db):
    """One dead tape is ONE row even when two theses hold the name — the same dedup the page and the CLI
    summary apply. Otherwise the panel's count would measure holders, not dead tapes."""
    shared = uuid.uuid4()
    one, two = _thesis(db, "Thesis One"), _thesis(db, "Thesis Two")
    _artifact(
        asof=_MON,
        at=datetime(2026, 7, 20, 22, 30, tzinfo=timezone.utc),
        results=[
            ThesisRunResult(
                thesis_id=one,
                name="Thesis One",
                recorded=True,
                tape_stale=(_stale_row("AAA", sid=shared),),
            ),
            ThesisRunResult(
                thesis_id=two,
                name="Thesis Two",
                recorded=True,
                tape_stale=(_stale_row("AAA", sid=shared),),
            ),
        ],
        tape_evaluated=True,
    )
    tape = client.get("/admin/status").json()["tape"]
    assert (
        len(tape["stale"]) == 1 and tape["stale"][0]["thesis"] == "Thesis One"
    )  # first holder names it


def test_status_tape_is_NULL_until_a_pass_has_EVALUATED_recency(client, cron_runs_dir):
    """The quiet state: right after deploy (and for a history of `--no-live` passes only) nothing has looked
    at tape recency, so the panel is absent rather than an empty list pretending the universe is clean.
    """
    _artifact(
        asof=_MON, at=datetime(2026, 7, 20, 22, 30, tzinfo=timezone.utc)
    )  # tape_evaluated False
    assert client.get("/admin/status").json()["tape"] is None

    _artifact(  # a cache-only pass is excluded by mode even if it claimed to evaluate
        asof=_MON,
        at=datetime(2026, 7, 20, 23, 0, tzinfo=timezone.utc),
        allow_live=False,
        results=[_tr(withheld_reason="no-live")],
        tape_evaluated=True,
    )
    assert client.get("/admin/status").json()["tape"] is None


def test_status_a_NEWLY_STALE_tape_is_listed_but_does_NOT_make_the_cron_unhealthy(
    client, db, monkeypatch
):
    """THE OPERATOR'S RULE: a stopped price tape is a FEED gap to repair, not a cron fault — the run did its
    job. So it pages (the run row is not `healthy`, the problem line names it) while the one-word verdict
    stays about the CRON. An `unhealthy` chip that really meant "a vendor renamed a ticker" would teach the
    operator to ignore the chip."""
    _no_network(monkeypatch)
    _thesis(db, "T")
    daily.run_daily(db, asof=_MON, allow_live=True)  # edge = Monday (current)
    _artifact(
        asof=_MON,
        at=datetime(2026, 7, 20, 22, 30, tzinfo=timezone.utc),
        results=[
            ThesisRunResult(
                thesis_id=uuid.uuid4(),
                name="T",
                recorded=True,
                edgar_fetches=88,  # the run itself is spotless
                tape_stale=(_stale_row("AAA", edge=date(2026, 6, 30)),),
            )
        ],
        tape_evaluated=True,
        tape_stale_new=(StaleFeedLabel("price", "AAA"),),
    )
    _pin(monkeypatch, datetime(2026, 7, 20, 23, 0))

    body = client.get("/admin/status").json()

    assert body["last_run"]["healthy"] is False  # the assessor DID page…
    assert any("newly STALE" in p and "AAA" in p for p in body["last_run"]["problems"])
    assert any("not an error" in p for p in body["last_run"]["problems"])  # …as a benign note
    assert body["cron"]["status"] == "healthy"  # …and the verdict stays about the cron
    assert "STALE" not in body["cron"]["detail"]
    assert body["tape"]["newly_stale"] == ["AAA"]  # it lives on the panel instead


# --- G2c: a night is COVERED only by a post-RUN_AT row -------------------------------------------------


def _insert_call_at(db, thesis_id, *, asof: date, recorded_at: datetime):
    """Land a call-of-record for ``asof`` with an EXPLICIT ``recorded_at``. The ``calls`` log is immutable (a
    real ``no_update`` trigger), so the stamp cannot be backdated afterwards — it has to be supplied at
    insert time. Everything else is a real row: the card is copied from one the REAL daily pass wrote.
    """
    with db.cursor() as cur:
        cur.execute(
            """INSERT INTO calls (tenant_id, thesis_id, asof, state, verdict, card, recorded_at)
               SELECT tenant_id, thesis_id, %s, state, verdict, card, %s
               FROM calls WHERE thesis_id = %s ORDER BY seq LIMIT 1""",
            (asof, recorded_at, thesis_id),
        )
        assert cur.rowcount == 1, "seed one real row through the daily pass first"
    db.commit()


def test_status_a_night_whose_ONLY_row_is_a_DAYTIME_one_is_listed_as_missed(
    client, db, monkeypatch
):
    """THE G2c CASE, the measured prod shape: a pre-open "Run daily now" writes a row for that as-of off the
    PRIOR session's bars, then the 22:30 pass fails or never fires. The edge is current, the row EXISTS — so
    the old membership test read the night as covered and the hole was invisible. Now the night is listed,
    marked distinctly from "nothing ran at all", and the verdict is `gappy`."""
    _no_network(monkeypatch)
    tid = _thesis(db, "T")
    daily.run_daily(
        db, asof=_S_MON, allow_live=True
    )  # Monday: a real post-close row (recorded now)
    daily.run_daily(db, asof=_S_WED, allow_live=True)  # Wednesday too
    # Tuesday: ONLY a 09:15 ET row (13:15Z) — before that night's 22:30 cutoff
    _insert_call_at(
        db, tid, asof=_S_TUE, recorded_at=datetime(2026, 9, 8, 13, 15, tzinfo=timezone.utc)
    )
    _artifact(asof=_S_WED, at=datetime(2026, 9, 9, 22, 30, tzinfo=timezone.utc))
    _pin(monkeypatch, datetime(2026, 9, 9, 23, 0))  # Wednesday night, past RUN_AT

    body = client.get("/admin/status").json()

    assert body["record"]["edge"] == "2026-09-09"  # the edge LOOKS current…
    assert body["record"]["stale"] is False
    assert body["record"]["missed_asofs"] == ["2026-09-08"]  # …and Tuesday is a hole anyway
    assert body["record"]["daytime_only_asofs"] == ["2026-09-08"]  # named as the daytime-only shape
    assert body["cron"]["status"] == "gappy"
    assert "2026-09-08 (daytime row only)" in body["cron"]["detail"]
    assert "daytime row only" in body["record"]["reason"]


def test_status_a_POST_RUN_AT_row_covers_the_night(client, db, monkeypatch):
    """No false gappy: an ordinary night recorded after its RUN_AT is covered, the window is clean, and
    nothing mentions holes or daytime rows (honest loudness — a control that doesn't discriminate stays
    quiet). The seeded rows here are recorded at the test's own `now`, which is after every 2026-09 cutoff.
    """
    _seed_nights(db, monkeypatch, _S_MON, _S_TUE, _S_WED)
    _artifact(asof=_S_WED, at=datetime(2026, 9, 9, 22, 30, tzinfo=timezone.utc))
    _pin(monkeypatch, datetime(2026, 9, 9, 23, 0))

    body = client.get("/admin/status").json()

    assert body["record"]["missed"] == 0 and body["record"]["missed_asofs"] == []
    assert body["record"]["daytime_only_asofs"] == []
    assert body["record"]["reason"] == "current — no scheduled run is missing"
    assert body["cron"]["status"] == "healthy"
    assert "daytime" not in body["cron"]["detail"]


def test_status_a_NEXT_MORNING_catch_up_row_covers_the_night(client, db, monkeypatch):
    """The catch-up must still count. A boot / late-wake `--catch-up` for last night runs the NEXT morning,
    so its row is recorded well after that night's RUN_AT — later than the cutoff, which is exactly the
    point of comparing against the cutoff rather than against the as-of's own calendar day."""
    _no_network(monkeypatch)
    tid = _thesis(db, "T")
    daily.run_daily(db, asof=_S_MON, allow_live=True)
    daily.run_daily(db, asof=_S_WED, allow_live=True)
    # Tuesday's night was missed and caught up at 09:09 ET on WEDNESDAY (13:09Z) — after Tue 22:30 ET
    _insert_call_at(
        db, tid, asof=_S_TUE, recorded_at=datetime(2026, 9, 9, 13, 9, tzinfo=timezone.utc)
    )
    _artifact(asof=_S_WED, at=datetime(2026, 9, 9, 22, 30, tzinfo=timezone.utc))
    _pin(monkeypatch, datetime(2026, 9, 9, 23, 0))

    body = client.get("/admin/status").json()

    assert body["record"]["missed_asofs"] == []  # the catch-up covered it
    assert body["record"]["daytime_only_asofs"] == []
    assert body["cron"]["status"] == "healthy"


def test_status_a_night_with_NO_row_at_all_is_listed_WITHOUT_the_daytime_mark(
    client, db, monkeypatch
):
    """The two shapes stay distinguishable: a night that produced nothing is a plain hole, and must NOT be
    labeled "daytime row only" — that label is a real diagnosis (a pass ran on the prior session's bars),
    not decoration on every missing night."""
    _seed_nights(db, monkeypatch, _S_MON, _S_WED)  # Tuesday has NO row of any kind
    _artifact(asof=_S_WED, at=datetime(2026, 9, 9, 22, 30, tzinfo=timezone.utc))
    _pin(monkeypatch, datetime(2026, 9, 9, 23, 0))

    body = client.get("/admin/status").json()

    assert body["record"]["missed_asofs"] == ["2026-09-08"]
    assert body["record"]["daytime_only_asofs"] == []  # nothing ran — not the daytime shape
    assert "2026-09-08" in body["cron"]["detail"]
    assert "daytime row only" not in body["cron"]["detail"]


def test_status_a_daytime_row_PLUS_a_post_close_row_covers_the_night(client, db, monkeypatch):
    """Why the repo read takes MAX(recorded_at): an operator who clicks "Run daily now" in the morning AND
    whose nightly pass then works has a perfectly covered night. Reading the earliest stamp (or any single
    row) would have called that night daytime-only."""
    _no_network(monkeypatch)
    tid = _thesis(db, "T")
    daily.run_daily(db, asof=_S_MON, allow_live=True)
    daily.run_daily(db, asof=_S_WED, allow_live=True)
    _insert_call_at(
        db, tid, asof=_S_TUE, recorded_at=datetime(2026, 9, 8, 13, 15, tzinfo=timezone.utc)
    )
    _insert_call_at(
        db, tid, asof=_S_TUE, recorded_at=datetime(2026, 9, 9, 2, 35, tzinfo=timezone.utc)
    )
    _artifact(asof=_S_WED, at=datetime(2026, 9, 9, 22, 30, tzinfo=timezone.utc))
    _pin(monkeypatch, datetime(2026, 9, 9, 23, 0))

    body = client.get("/admin/status").json()

    assert body["record"]["missed_asofs"] == []
    assert body["record"]["daytime_only_asofs"] == []
    assert body["cron"]["status"] == "healthy"


def test_status_daytime_only_lists_SCHEDULED_nights_only_never_a_weekend(client, db, monkeypatch):
    """``daytime_only_asofs`` is a SUBSET OF ``missed_asofs`` — the holes whose only row is a pre-``RUN_AT``
    one — not "every as-of carrying a pre-cutoff row".

    MEASURED on dev and it bit: an operator's weekend manual pass leaves rows for a SATURDAY as-of recorded
    before 22:30, and computing the field as `set(stamps) - covered` listed that Saturday. No pass is ever
    SCHEDULED on a weekend (``missed_asofs`` walks scheduled weekdays only), so such a day is not a hole and
    "daytime only" means nothing for it — the field contradicted its own docstring. The verdict, the reason
    and the FE were never wrong (they all intersect with ``missed``); the wire field was.

    Here: Saturday 09-05 and a real scheduled night, Tuesday 09-08, BOTH carry only a pre-cutoff row. Only
    Tuesday may appear."""
    _no_network(monkeypatch)
    tid = _thesis(db, "T")
    saturday = date(2026, 9, 5)
    assert (saturday.weekday(), _S_TUE.weekday()) == (5, 1)  # pin the fixture's own calendar claim
    daily.run_daily(db, asof=_S_MON, allow_live=True)  # a real post-close row (recorded now)
    daily.run_daily(db, asof=_S_WED, allow_live=True)
    # the weekend manual pass: a Saturday as-of, recorded 09:22 ET (13:22Z) — before that day's 22:30
    _insert_call_at(
        db, tid, asof=saturday, recorded_at=datetime(2026, 9, 5, 13, 22, tzinfo=timezone.utc)
    )
    # and a SCHEDULED night with the same shape — this one IS a hole
    _insert_call_at(
        db, tid, asof=_S_TUE, recorded_at=datetime(2026, 9, 8, 13, 15, tzinfo=timezone.utc)
    )
    _artifact(asof=_S_WED, at=datetime(2026, 9, 9, 22, 30, tzinfo=timezone.utc))
    _pin(monkeypatch, datetime(2026, 9, 9, 23, 0))  # Wednesday night, past RUN_AT

    body = client.get("/admin/status").json()

    assert body["record"]["missed_asofs"] == ["2026-09-08"]  # the weekend was never scheduled
    assert body["record"]["daytime_only_asofs"] == ["2026-09-08"]  # ...so it cannot be daytime-only
    # the contract the docstring states: a subset of the holes, nothing more
    assert set(body["record"]["daytime_only_asofs"]) <= set(body["record"]["missed_asofs"])
    assert "2026-09-05" not in body["cron"]["detail"]
    assert (
        "1 with a daytime row only" in body["record"]["reason"]
    )  # counts the hole, not the Saturday


# --- F1 + F6: the fund-shares rows on the panel, and the thresholds the PASS judged under -------------


def test_status_tape_lists_a_FUND_SHARES_row_tagged_with_its_kind(client, cron_runs_dir):
    """A stopped ETF sleeve sampling lands on the same panel as a stopped price tape, tagged with the feed
    that stopped — the FE renders the two as separate blocks because the repairs differ, and it can only
    do that if the row says which. One security stale on BOTH feeds is two rows, not one."""
    both = uuid.uuid4()
    _artifact(
        asof=_MON,
        at=datetime(2026, 7, 20, 22, 30, tzinfo=timezone.utc),
        results=[
            ThesisRunResult(
                thesis_id=uuid.uuid4(),
                name="Thesis One",
                recorded=True,
                edgar_fetches=88,
                tape_stale=(
                    _stale_row("AAA", sid=both, edge=date(2026, 6, 30)),
                    _stale_row("AAA", sid=both, edge=date(2026, 7, 1), kind="fund_shares"),
                ),
            )
        ],
        tape_evaluated=True,
        tape_stale_new=(StaleFeedLabel("fund_shares", "AAA"),),
    )

    tape = client.get("/admin/status").json()["tape"]

    rows = {(r["security_id"], r["kind"]): r for r in tape["stale"]}
    assert len(rows) == 2  # the same security, two dead feeds, two repairs
    assert rows[(str(both), "price")]["edge"] == "2026-06-30"
    assert rows[(str(both), "fund_shares")]["edge"] == "2026-07-01"
    assert tape["newly_stale"] == ["AAA"]


def test_status_tape_reports_the_PASSS_thresholds_not_the_LIVE_setting(
    client, cron_runs_dir, monkeypatch
):
    """F6: the panel states the number its list was computed with. Reading the setting live instead
    misdescribes the inventory whenever it changed between the pass and the read — the list says one thing
    and the sentence above it says another. Both feeds' thresholds come off the artifact."""
    _artifact(
        asof=_MON,
        at=datetime(2026, 7, 20, 22, 30, tzinfo=timezone.utc),
        results=[
            ThesisRunResult(
                thesis_id=uuid.uuid4(),
                name="T",
                recorded=True,
                edgar_fetches=88,
                tape_stale=(_stale_row("AAA", edge=date(2026, 6, 30)),),
            )
        ],
        tape_evaluated=True,
        tape_stale_days=5,
        fund_shares_stale_days=7,
    )
    # the operator retunes BOTH settings after that pass ran
    monkeypatch.setenv("ALPHADECK_TAPE_STALE_DAYS", "99")
    monkeypatch.setenv("ALPHADECK_FUND_SHARES_STALE_DAYS", "42")
    get_settings.cache_clear()
    try:
        tape = client.get("/admin/status").json()["tape"]
    finally:
        get_settings.cache_clear()

    assert tape["stale_days"] == 5 and tape["fund_shares_stale_days"] == 7


def test_status_tape_keeps_a_STORED_ZERO_threshold_rather_than_the_live_value(
    client, cron_runs_dir, monkeypatch
):
    """The `or`-trap, pinned: 0 is a REAL stored value meaning that feed's monitor was DISABLED for the
    pass. A truthiness check would silently swap in whatever the setting says today — the very
    misdescription F6 exists to stop, inverted."""
    _artifact(
        asof=_MON,
        at=datetime(2026, 7, 20, 22, 30, tzinfo=timezone.utc),
        results=[
            ThesisRunResult(
                thesis_id=uuid.uuid4(),
                name="T",
                recorded=True,
                edgar_fetches=88,
                tape_stale=(_stale_row("AAA", edge=date(2026, 6, 30)),),
            )
        ],
        tape_evaluated=True,
        tape_stale_days=5,
        fund_shares_stale_days=0,  # the fund monitor was OFF for this pass
    )

    tape = client.get("/admin/status").json()["tape"]

    assert tape["fund_shares_stale_days"] == 0  # not the live default


def test_status_a_newly_stale_FUND_SHARES_tape_is_BENIGN_like_its_price_sibling(
    client, db, monkeypatch
):
    """The operator's rule applied to the second feed: a stopped fund-shares tape is a FEED gap to repair,
    not a cron fault, so it pages and lists but never takes over the one-word cron verdict. Its problem
    line must also carry its OWN repair, not the price tape's."""
    _no_network(monkeypatch)
    _thesis(db, "T")
    daily.run_daily(db, asof=_MON, allow_live=True)  # edge = Monday (current)
    _artifact(
        asof=_MON,
        at=datetime(2026, 7, 20, 22, 30, tzinfo=timezone.utc),
        results=[
            ThesisRunResult(
                thesis_id=uuid.uuid4(),
                name="T",
                recorded=True,
                edgar_fetches=88,  # the run itself is spotless
                tape_stale=(_stale_row("ETF1", edge=date(2026, 6, 30), kind="fund_shares"),),
            )
        ],
        tape_evaluated=True,
        tape_stale_new=(StaleFeedLabel("fund_shares", "ETF1"),),
    )
    _pin(monkeypatch, datetime(2026, 7, 20, 23, 0))

    body = client.get("/admin/status").json()

    assert body["last_run"]["healthy"] is False  # the assessor DID page…
    line = next(p for p in body["last_run"]["problems"] if "fund-shares tape(s) newly STALE" in p)
    assert "ETF1" in line and "not an error" in line  # …as a benign note
    assert "price symbol" not in line  # …with ITS repair, not the price tape's
    assert body["cron"]["status"] == "healthy"  # …and the verdict stays about the cron


def test_an_artifact_WITHOUT_the_FUND_keys_still_parses_and_reads_as_price(client, cron_runs_dir):
    """Back-compat, the strictness trap again: every artifact on disk right now predates the fund feed —
    no `kind` on its rows, no threshold keys, and bare strings in `tape_stale_new`. All of it must still
    render (a raising reader would blank the whole run history and `last_run`), with its rows read as
    PRICE rows and the thresholds falling back to the live settings."""
    a = uuid.uuid4()
    path = _artifact(
        asof=_MON,
        at=datetime(2026, 7, 20, 22, 30, tzinfo=timezone.utc),
        results=[
            ThesisRunResult(
                thesis_id=uuid.uuid4(),
                name="T",
                recorded=True,
                edgar_fetches=88,
                tape_stale=(_stale_row("AAA", sid=a, edge=date(2026, 6, 30)),),
            )
        ],
        tape_evaluated=True,
        tape_stale_new=(StaleFeedLabel("price", "AAA"),),
    )
    doc = json.loads(path.read_text(encoding="utf-8"))
    del doc["theses"][0]["tape_stale"][0]["kind"]  # a pre-F1 artifact, exactly as it sits on disk
    del doc["tape_stale_days"]
    del doc["fund_shares_stale_days"]
    doc["tape_stale_new"] = ["AAA"]  # the old bare-string shape
    path.write_text(json.dumps(doc), encoding="utf-8")

    body = client.get("/admin/status").json()

    assert body["last_run"] is not None  # the history did NOT blank
    assert any(
        "price tape(s) newly STALE" in p and "AAA" in p for p in body["last_run"]["problems"]
    )
    tape = body["tape"]
    assert tape["stale"][0]["kind"] == "price" and tape["stale"][0]["security_id"] == str(a)
    assert tape["stale_days"] == 5 and tape["fund_shares_stale_days"] == 7  # the live defaults
    assert tape["newly_stale"] == ["AAA"]


# --- Phase 1B: the identity / env alarms (I1/I2), the backup-age alarm (B4), the audit (V1), O1, C1 ----

_SHA = "2f3cdfa0aaaabbbbccccdddd0000111122223333"
_OTHER_SHA = "9cd6862bbbbccccddddeeee1111222233334444"
# a realistic, CLEAN env fingerprint (what `daily.env_fingerprint` writes on a configured prod pass)
_GOOD_ENV = {
    "tz": "America/New_York",
    "market_tz": "America/New_York",
    "run_at": "22:30",
    "cron_at": "22:30",
    "user_agent_set": True,
    "slack_webhook_set": True,
    "polygon_api_key_set": True,
    "heartbeat_url_set": True,
    "notifier": "SlackNotifier",
}


@pytest.fixture
def backend_sha(monkeypatch):
    """This backend's OWN image sha (Settings.image_sha) — the half of the mismatch check the router
    reads from itself."""
    monkeypatch.setenv("ALPHADECK_IMAGE_SHA", _SHA)
    get_settings.cache_clear()
    yield _SHA
    get_settings.cache_clear()


def _friday_record(db, monkeypatch):
    """A CURRENT record read on Monday morning (the Friday edge — `healthy` absent any alarm), with this
    backend process started BEFORE Friday night's cron pass (so the sha comparison applies)."""
    _no_network(monkeypatch)
    _thesis(db, "T")
    daily.run_daily(db, asof=_FRI, allow_live=True)
    _pin(monkeypatch, datetime(2026, 7, 20, 9, 0))
    monkeypatch.setattr(
        admin, "_backend_started_at", lambda: datetime(2026, 7, 1, tzinfo=timezone.utc)
    )


def _cron_artifact(**kw):
    """A cron-kind pass artifact for Friday night, carrying the Phase-1B identity keys."""
    kw.setdefault("run_kind", "cron")
    kw.setdefault("code_sha", _SHA)
    kw.setdefault("env", dict(_GOOD_ENV))
    return _artifact(asof=_FRI, at=datetime(2026, 7, 18, 2, 31, tzinfo=timezone.utc), **kw)


def _dump(backups_dir, utc_stamp: str, label: str | None = None, *, complete: bool = True):
    """A real snapshot listing entry — `list_backups` dates a dump by its filename timestamp (UTC). A
    ``complete`` one ends with ``pg_dump``'s own trailer, as every finished plain-SQL dump does (S29: the
    alarm counts only COMPLETE dumps, the boot gate's rule); ``complete=False`` is a truncated file.
    """
    backups_dir.mkdir(parents=True, exist_ok=True)
    name = f"alphadeck-{utc_stamp}" + (f"-{label}" if label else "") + ".sql"
    tail = f"\n{DUMP_COMPLETE_MARKER}\n--\n" if complete else ""
    (backups_dir / name).write_text("-- dump\n" + tail, encoding="utf-8")
    return name


def test_status_a_CLEAN_identity_raises_NO_alarm(client, db, monkeypatch, backend_sha, backups_dir):
    """The positive control: the cron's sha matches the backend's, Slack + UA are set, and Friday night's
    dump is on disk — healthy, `alarms` empty, both shas on the wire."""
    _friday_record(db, monkeypatch)
    _cron_artifact()
    _dump(backups_dir, "20260718T031000")  # Fri 23:10 ET
    body = client.get("/admin/status").json()
    assert body["cron"]["status"] == "healthy", body["cron"]
    assert body["cron"]["alarms"] == []
    assert body["backend_sha"] == _SHA and body["cron_sha"] == _SHA
    assert body["last_run"]["run_kind"] == "cron" and body["last_run"]["code_sha"] == _SHA
    assert body["last_run"]["env"]["notifier"] == "SlackNotifier"


def test_status_alarms_when_the_CRON_pass_ran_with_an_UNKNOWN_sha(
    client, db, monkeypatch, backend_sha, backups_dir
):
    """84 cron rows carried a NULL sha (MEASURED 09-18..09-28) — the night it happens is now loud."""
    _friday_record(db, monkeypatch)
    _cron_artifact(code_sha=None)
    _dump(backups_dir, "20260718T031000")
    body = client.get("/admin/status").json()
    assert body["cron"]["status"] == "unhealthy"
    (alarm,) = body["cron"]["alarms"]
    assert "code_sha UNKNOWN" in alarm and "GIT_SHA" in alarm
    assert alarm in body["cron"]["detail"]
    assert body["cron_sha"] is None


def test_status_alarms_when_the_cron_and_backend_SHAS_DIFFER(
    client, db, monkeypatch, backend_sha, backups_dir
):
    """MEASURED 2026-10-16: the cron ran 2f3cdfa while the backend ran 9cd6862 — one image left stale."""
    _friday_record(db, monkeypatch)
    _cron_artifact(code_sha=_OTHER_SHA)
    _dump(backups_dir, "20260718T031000")
    body = client.get("/admin/status").json()
    assert body["cron"]["status"] == "unhealthy"
    (alarm,) = body["cron"]["alarms"]
    assert f"the cron runs {_OTHER_SHA[:12]} but the backend runs {_SHA[:12]}" in alarm
    assert (body["cron_sha"], body["backend_sha"]) == (_OTHER_SHA, _SHA)


def test_a_cron_pass_from_BEFORE_this_backend_started_is_not_compared(
    client, db, monkeypatch, backend_sha, backups_dir
):
    """The full-deploy case: both images rebuilt at 14:00, the cron's last artifact is still last night's
    (old sha). That pass says nothing about the cron's CURRENT image, so no mismatch alarm until the next
    cron pass — which is when a backend-only rebuild (the measured failure) gets caught."""
    _friday_record(db, monkeypatch)
    monkeypatch.setattr(
        admin, "_backend_started_at", lambda: datetime(2026, 7, 20, 8, 0, tzinfo=timezone.utc)
    )  # the backend (re)started Monday — AFTER Friday night's cron pass
    _cron_artifact(code_sha=_OTHER_SHA)
    _dump(backups_dir, "20260718T031000")
    body = client.get("/admin/status").json()
    assert body["cron"]["alarms"] == [] and body["cron"]["status"] == "healthy"
    assert body["cron_sha"] == _OTHER_SHA  # still reported — just not judged yet


def test_status_alarms_when_the_BACKEND_sha_is_unknown(client, db, monkeypatch, backups_dir):
    monkeypatch.delenv("ALPHADECK_IMAGE_SHA", raising=False)
    get_settings.cache_clear()
    try:
        _friday_record(db, monkeypatch)
        _cron_artifact()
        _dump(backups_dir, "20260718T031000")
        body = client.get("/admin/status").json()
    finally:
        get_settings.cache_clear()
    assert body["cron"]["status"] == "unhealthy"
    assert any("backend's own code_sha is UNKNOWN" in a for a in body["cron"]["alarms"])


def test_status_alarms_on_the_LOG_notifier_and_an_UNSET_user_agent(
    client, db, monkeypatch, backend_sha, backups_dir
):
    """A live pass that paged into the log pages NOBODY; one with no User-Agent fetched no EDGAR at all."""
    _friday_record(db, monkeypatch)
    _cron_artifact(env={**_GOOD_ENV, "notifier": "LogNotifier", "user_agent_set": False})
    _dump(backups_dir, "20260718T031000")
    body = client.get("/admin/status").json()
    assert body["cron"]["status"] == "unhealthy"
    alarms = " | ".join(body["cron"]["alarms"])
    assert "LOG notifier" in alarms and "SLACK_WEBHOOK_URL is unset" in alarms
    assert "ALPHADECK_USER_AGENT unset" in alarms


def test_status_an_artifact_WITHOUT_the_identity_keys_raises_no_identity_alarm(
    client, db, monkeypatch
):
    """Every artifact written before Phase 1B lacks run_kind / env — "not recorded", never an alarm by
    absence (or the deploy itself would page until the first new pass)."""
    _friday_record(db, monkeypatch)
    path = _artifact(asof=_FRI, at=datetime(2026, 7, 18, 2, 31, tzinfo=timezone.utc))
    doc = json.loads(path.read_text(encoding="utf-8"))
    for k in ("code_sha", "config_hash", "run_kind", "env", "audit", "name_errors_new"):
        doc.pop(k, None)
    path.write_text(json.dumps(doc), encoding="utf-8")
    body = client.get("/admin/status").json()
    assert body["cron"]["status"] == "healthy" and body["cron"]["alarms"] == []
    assert body["last_run"]["code_sha"] is None and body["last_run"]["audit"] == []


# --- B4: the backup-age alarm, schedule-aware ---------------------------------------------------------


def test_backup_alarm_is_SCHEDULE_AWARE_a_friday_dump_is_current_all_weekend(
    client, db, monkeypatch, backend_sha, backups_dir
):
    """The nightly dump rides the weekday pass: Friday 23:10's dump is current on Sunday (60 h of WALL
    time, 0 of schedule time) and still on Monday morning; by Tuesday 05:00 Monday night's dump is due
    and missing — the alarm."""
    _friday_record(db, monkeypatch)
    _cron_artifact()
    _dump(backups_dir, "20260718T031000")  # Fri 2026-07-17 23:10 ET
    _pin(monkeypatch, datetime(2026, 7, 19, 12, 0))  # Sunday noon
    assert client.get("/admin/status").json()["cron"]["alarms"] == []
    _pin(monkeypatch, datetime(2026, 7, 20, 9, 0))  # Monday morning
    assert client.get("/admin/status").json()["cron"]["alarms"] == []
    _pin(monkeypatch, datetime(2026, 7, 21, 5, 0))  # Tuesday 05:00 — Monday night's dump is missing
    body = client.get("/admin/status").json()
    assert body["cron"]["status"] == "unhealthy"
    assert any(
        "newest complete backup" in a and "unlabeled" in a and "2026-07-20 pass" in a
        for a in body["cron"]["alarms"]
    )


def test_backup_alarm_clears_once_the_due_night_has_a_dump(
    client, db, monkeypatch, backend_sha, backups_dir
):
    _friday_record(db, monkeypatch)
    _cron_artifact()
    _dump(backups_dir, "20260718T031000")  # Friday's
    _dump(backups_dir, "20260721T031000")  # Monday 2026-07-20 23:10 ET
    _pin(monkeypatch, datetime(2026, 7, 21, 5, 0))
    alarms = client.get("/admin/status").json()["cron"]["alarms"]
    assert not any("backup" in a for a in alarms)


def test_backup_alarm_a_complete_LABELED_dump_after_the_due_night_satisfies_it(
    client, db, monkeypatch, backend_sha, backups_dir
):
    """S29: the alarm judges freshness by the boot gate's rule, so a COMPLETE labeled dump (a deploy's
    pre-deploy snapshot) taken after the due night's RUN_AT is a current backup, not an old one."""
    _friday_record(db, monkeypatch)
    _cron_artifact()
    _dump(backups_dir, "20260718T031000")  # Friday's nightly
    _dump(backups_dir, "20260721T031000", label="pre-deploy")  # Monday 2026-07-20 23:10 ET, labeled
    _pin(monkeypatch, datetime(2026, 7, 21, 5, 0))
    alarms = client.get("/admin/status").json()["cron"]["alarms"]
    assert not any("backup" in a for a in alarms)


def test_backup_alarm_a_labeled_dump_BEFORE_the_due_night_does_not_satisfy_it(
    client, db, monkeypatch, backend_sha, backups_dir
):
    """A labeled dump counts by the same clock as a nightly one: Monday 22:00 ET is before Monday's RUN_AT,
    so Monday night's dump is still missing, and the alarm names the labeled dump as the newest."""
    _friday_record(db, monkeypatch)
    _cron_artifact()
    _dump(backups_dir, "20260718T031000")
    _dump(backups_dir, "20260721T020000", label="pre-deploy")  # Monday 22:00 ET
    _pin(monkeypatch, datetime(2026, 7, 21, 5, 0))
    alarms = client.get("/admin/status").json()["cron"]["alarms"]
    assert any(
        "newest complete backup (alphadeck-20260721T020000-pre-deploy.sql, labeled)" in a
        and "2026-07-20 pass" in a
        for a in alarms
    )


def test_backup_alarm_an_INCOMPLETE_dump_never_counts_and_is_named(
    client, db, monkeypatch, backend_sha, backups_dir
):
    """A truncated dump (no pg_dump trailer) after the due night is not a backup: the alarm still fires,
    reads its age from the newest COMPLETE dump, and names the broken file so it stays loud."""
    _friday_record(db, monkeypatch)
    _cron_artifact()
    _dump(backups_dir, "20260718T031000")  # Friday's, complete
    broken = _dump(backups_dir, "20260721T031000", complete=False)  # Monday night's, truncated
    _pin(monkeypatch, datetime(2026, 7, 21, 5, 0))
    alarms = client.get("/admin/status").json()["cron"]["alarms"]
    assert any(
        "newest complete backup (alphadeck-20260718T031000.sql, unlabeled)" in a
        and "INCOMPLETE" in a
        and broken in a
        for a in alarms
    )


def test_backup_alarm_with_ONLY_incomplete_dumps_says_no_complete_backup_exists(
    client, db, monkeypatch, backend_sha, backups_dir
):
    _friday_record(db, monkeypatch)
    _cron_artifact()
    broken = _dump(backups_dir, "20260718T031000", label="pre-migration", complete=False)
    alarms = client.get("/admin/status").json()["cron"]["alarms"]
    assert any("no complete backup exists" in a and broken in a for a in alarms)


def test_backup_alarm_a_FUTURE_dated_dump_never_satisfies_it(
    client, db, monkeypatch, backend_sha, backups_dir
):
    """The clock went backwards: a dump stamped after now is no proof of a current backup (the boot gate
    reads it the same way), so the alarm reads the newest dump that is not in the future."""
    _friday_record(db, monkeypatch)
    _cron_artifact()
    _dump(backups_dir, "20260718T031000")  # Friday's
    _dump(backups_dir, "20260801T031000")  # stamped eleven days ahead
    _pin(monkeypatch, datetime(2026, 7, 21, 5, 0))
    alarms = client.get("/admin/status").json()["cron"]["alarms"]
    assert any("newest complete backup (alphadeck-20260718T031000.sql" in a for a in alarms)


def test_backup_alarm_is_OFF_on_a_stack_without_the_cron_sidecar(
    client, db, monkeypatch, backups_dir
):
    """Dev runs with the cron OFF — no cron-kind artifact in its history — so no nightly dump is expected
    there and an old snapshot is not an alarm."""
    _friday_record(db, monkeypatch)
    _artifact(asof=_FRI, at=datetime(2026, 7, 18, 2, 31, tzinfo=timezone.utc), run_kind="manual")
    _dump(backups_dir, "20260101T031000")  # ancient
    _pin(monkeypatch, datetime(2026, 7, 21, 5, 0))
    assert not any("backup" in a for a in client.get("/admin/status").json()["cron"]["alarms"])


# --- V1 + O1 on the run row ---------------------------------------------------------------------------


def test_a_FAILED_self_audit_is_an_alarm_and_a_not_applicable_one_is_not(client, db, monkeypatch):
    from pipeline.self_audit import AuditResult

    _friday_record(db, monkeypatch)
    _artifact(
        asof=_FRI,
        at=datetime(2026, 7, 18, 2, 31, tzinfo=timezone.utc),
        audit=(
            AuditResult("on_time_rows", False, "2 of 12 active theses have NO on-time row"),
            AuditResult("code_sha_known", None, "not applicable — a --no-live pass"),
        ),
    )
    body = client.get("/admin/status").json()
    assert body["cron"]["status"] == "unhealthy"
    assert any(
        "SELF-AUDIT FAILED — on_time_rows: 2 of 12" in p for p in body["last_run"]["problems"]
    )
    assert [a["ok"] for a in body["last_run"]["audit"]] == [False, None]  # null = n/a, never a pass
    assert not any("code_sha_known" in p for p in body["last_run"]["problems"])


def test_NEW_name_errors_show_on_the_run_but_do_NOT_make_the_cron_unhealthy(
    client, db, monkeypatch
):
    from pipeline.name_errors import NameIngestError

    _friday_record(db, monkeypatch)
    _artifact(
        asof=_FRI,
        at=datetime(2026, 7, 18, 2, 31, tzinfo=timezone.utc),
        name_errors_evaluated=True,
        name_errors_new=(NameIngestError(uuid.uuid4(), "WONDF", "price", "no data"),),
        name_errors_known=5,
    )
    body = client.get("/admin/status").json()
    assert (
        body["cron"]["status"] == "healthy"
    )  # the thesis recorded — a name's leg is not a cron fault
    assert body["last_run"]["name_errors_new"] == ["WONDF (price)"]
    assert body["last_run"]["name_errors_known"] == 5
    assert any("newly failing to ingest: WONDF (price)" in p for p in body["last_run"]["problems"])
    hist = client.get("/admin/runs").json()["runs"][0]
    assert hist["name_errors_new"] == ["WONDF (price)"]


# --- C1: the Admin "Run daily now" sees ANOTHER PROCESS's pass --------------------------------------------


def _spawn_lock_holder(holder: str):
    """A real second OS process holding the call-of-record lock until its stdin closes."""
    import os
    import subprocess
    import sys
    from pathlib import Path

    code = (
        "import sys\n"
        "from pipeline.run_lock import acquire_pass_lock\n"
        "lock = acquire_pass_lock(holder=sys.argv[1])\n"
        "print('held', flush=True)\n"
        "sys.stdin.read()\n"
        "lock.release()\n"
    )
    proc = subprocess.Popen(
        [sys.executable, "-c", code, holder],
        cwd=Path(__file__).resolve().parents[2],
        env={**os.environ},
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    assert proc.stdout.readline().strip() == "held"
    return proc


def test_run_daily_409_when_ANOTHER_PROCESS_holds_the_run_lock(client, db, monkeypatch):
    """The in-process slot could never see the cron sidecar's pass in its own container (the 09-01 /
    09-09 overlaps). Now a click while another process holds the lock is a 409 naming the holder — and no
    job is started, so the in-process slot stays free."""
    started = []
    monkeypatch.setattr(admin, "start_daily_job", lambda run: started.append(run) or "x")
    _on_a_session(monkeypatch)
    proc = _spawn_lock_holder("cron")
    try:
        r = client.post("/admin/run-daily")
        assert r.status_code == 409
        assert "another process" in r.json()["detail"]
        assert "alphadeck-pass:cron" in r.json()["detail"]
        assert started == []  # no job, no pass
    finally:
        proc.stdin.close()
        proc.wait(timeout=30)
    from pipeline.run_lock import probe_pass_lock

    assert probe_pass_lock() is None  # the holder's exit released it


def test_run_daily_503_when_the_lock_cannot_be_checked(client, monkeypatch):
    def _down():
        raise ConnectionRefusedError("connection refused")

    monkeypatch.setattr(admin, "probe_pass_lock", _down)
    _on_a_session(monkeypatch)
    r = client.post("/admin/run-daily")
    assert r.status_code == 503 and "cannot be reached" in r.json()["detail"]


def test_status_counts_the_cards_left_on_the_data_tenant(client, db, cron_runs_dir):
    """auth PR 2: a card belongs to a workspace; one on the DATA tenant ``...0001`` is read by no user, and the
    status counts them (the Admin page shows one loud line when the count is not 0)."""
    assert client.get("/admin/status").json()["data_tenant_theses"] == 0
    _thesis(
        db, "A card on the data tenant"
    )  # the helper files it under DEFAULT_TENANT_ID == DATA_TENANT_ID
    assert client.get("/admin/status").json()["data_tenant_theses"] == 1
