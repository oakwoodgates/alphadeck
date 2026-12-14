"""The fundamentals refresh's failures, made visible (``pipeline/fundamentals_failures.py``): the run artifact's
fields and exclusions, the walk the data flag reads, the new-versus-known diff the health page reads, and the Admin
run row's count. Direct-input: hand-built results and artifacts, no database."""

from __future__ import annotations

import inspect
import json
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from app.routers.admin import _admin_run_out
from notify import HealthEvent
from pipeline import cron_run_log, daily, ingest_fundamentals
from pipeline import data_flags as df
from pipeline import fundamentals_failures as ff
from pipeline.ingest_fundamentals import NameResult as FundResult

ASOF = date(2026, 11, 2)
STARTED = datetime(2026, 11, 3, 3, 30, tzinfo=timezone.utc)


def _result(name: str, *funds: FundResult, ciks=None, error=None) -> daily.ThesisRunResult:
    return daily.ThesisRunResult(
        thesis_id=uuid.uuid4(),
        name=name,
        recorded=True,
        fundamentals=tuple(funds),
        fundamentals_ciks=dict(ciks or {}),
        fundamentals_error=error,
    )


def _payload(results, *, allow_live=True, started=STARTED, asof=ASOF) -> dict:
    return cron_run_log.build_run_payload(
        results,
        asof=asof,
        allow_live=allow_live,
        started_at=started,
        finished_at=started + timedelta(minutes=20),
    )


# --- the artifact ------------------------------------------------------------------------------------------


def test_the_artifact_lists_failures_with_cik_and_clean_ids_deduped_by_security():
    bad, good, absent, busy = (uuid.uuid4() for _ in range(4))
    t1 = _result(
        "T1",
        FundResult("AAA", bad, error="HTTP 500\nfrom data.sec.gov"),
        FundResult("BBB", good, appended=2),
        FundResult("CCC", absent, error="404 cached", known_absent=True),
        FundResult("DDD", busy, error="not refreshed: company held by a CLI run"),
        ciks={bad: "0000000001", good: "0000000002", absent: "0000000003", busy: "0000000004"},
    )
    # a later thesis retried the lock-busy name and it ran clean; the failing one is not repeated
    t2 = _result("T2", FundResult("DDD", busy, appended=1), ciks={busy: "0000000004"})
    doc = _payload([t1, t2])

    assert doc["fundamentals_evaluated"] is True
    assert doc["fundamentals_failures"] == [
        {
            "security_id": str(bad),
            "ticker": "AAA",
            "cik": "0000000001",
            "error": "HTTP 500 from data.sec.gov",
        }
    ]
    # the cached 404 is in neither list; the busy name counts by its clean retry
    assert sorted(doc["fundamentals_clean"]) == sorted([str(good), str(busy)])
    assert str(absent) not in doc["fundamentals_clean"]


def test_a_lock_busy_result_with_no_retry_is_in_neither_list():
    busy = uuid.uuid4()
    doc = _payload([_result("T", FundResult("DDD", busy, error="not refreshed: held"))])
    assert doc["fundamentals_failures"] == [] and doc["fundamentals_clean"] == []


def test_the_error_text_is_one_line_and_bounded():
    sid = uuid.uuid4()
    doc = _payload([_result("T", FundResult("AAA", sid, error="x" * 5000 + "\n\ty"))])
    (row,) = doc["fundamentals_failures"]
    assert "\n" not in row["error"] and len(row["error"]) <= ff.ERROR_CHARS
    assert row["cik"] is None  # no CIK read for it: null, never invented


def test_a_thesis_level_error_is_a_text_on_its_entry_never_a_company_row():
    doc = _payload([_result("T", error="boom\nsecond line")])
    (entry,) = doc["theses"]
    assert entry["fundamentals_error"] == "boom second line"
    assert doc["fundamentals_failures"] == [] and doc["fundamentals_clean"] == []


def test_a_no_live_pass_evaluates_nothing():
    sid = uuid.uuid4()
    doc = _payload([_result("T", FundResult("AAA", sid, error="boom"))], allow_live=False)
    assert doc["fundamentals_evaluated"] is False
    assert doc["fundamentals_failures"] == [] and doc["fundamentals_clean"] == []


def test_the_lock_busy_prefix_is_the_ingest_steps_own_text():
    src = inspect.getsource(ingest_fundamentals.ingest_fundamentals_for_securities)
    assert f'error=f"{ff.LOCK_BUSY_PREFIX}{{busy}}"' in src


def test_the_refresh_step_hands_back_the_ciks_it_read():
    """``_refresh_fundamentals`` fills ``ciks`` from the master rows it already read (no extra query)."""
    src = inspect.getsource(daily._refresh_fundamentals)
    assert "ciks.update({s.id: s.cik for s in secs})" in src


# --- the walk (the data flag's rule) -----------------------------------------------------------------------


def _doc(
    asof: str,
    *,
    failures=(),
    clean=(),
    mode="live",
    evaluated=True,
    status="finished",
    started=None,
):
    return {
        "status": status,
        "mode": mode,
        "asof": asof,
        "started_at": started or f"{asof}T03:30:00+00:00",
        "fundamentals_evaluated": evaluated,
        "fundamentals_failures": [
            {"security_id": str(s), "ticker": "AAA", "cik": None, "error": e} for s, e in failures
        ],
        "fundamentals_clean": [str(s) for s in clean],
    }


def test_the_newest_pass_that_lists_a_security_decides():
    a, b = uuid.uuid4(), uuid.uuid4()
    docs = [  # newest first
        _doc("2026-11-03", clean=[a]),
        _doc("2026-11-02", failures=[(a, "old"), (b, "boom")]),
    ]
    got = ff.last_failures(docs)
    assert set(got) == {b}
    assert got[b].error == "boom" and got[b].asof == date(2026, 11, 2)


def test_a_pass_that_never_walked_the_name_does_not_clear_it():
    a = uuid.uuid4()
    docs = [
        _doc("2026-11-04"),  # walked other names only
        _doc("2026-11-03", failures=[(a, "boom")]),
    ]
    got = ff.last_failures(docs)
    assert set(got) == {a} and got[a].asof == date(2026, 11, 3)


def test_passes_that_cannot_speak_are_skipped_and_no_listing_means_no_flag():
    a = uuid.uuid4()
    docs = [
        _doc("2026-11-05", clean=[a], mode="no-live"),
        _doc("2026-11-04", clean=[a], evaluated=False),
        _doc("2026-11-04", clean=[a], status="running"),
        {"mode": "live", "asof": "2026-11-03"},  # written before the keys existed
        _doc("2026-11-02", failures=[(a, "boom")]),
    ]
    assert set(ff.last_failures(docs)) == {a}
    assert ff.last_failures([_doc("2026-11-02")]) == {}
    assert ff.last_failures([]) == {}


# --- the health page: new versus known ----------------------------------------------------------------------


def test_only_newly_failing_companies_page():
    known, fresh, returned = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    tonight_started = "2026-11-05T03:30:00+00:00"
    tonight = [
        {"security_id": str(known), "ticker": "KNW"},
        {"security_id": str(fresh), "ticker": None},
        {"security_id": str(returned), "ticker": "RET"},
    ]
    docs = [
        # this pass's own artifact is left out of the baseline
        _doc("2026-11-05", failures=[(known, "e"), (fresh, "e")], started=tonight_started),
        _doc("2026-11-04", clean=[returned]),  # ran clean in between: a clear-and-return
        _doc("2026-11-03", failures=[(known, "e"), (returned, "e")]),
    ]
    new = ff.newly_failing(tonight, docs, exclude_started_at=tonight_started)
    assert [ff.page_label(f) for f in new] == [str(fresh), "RET"]


def test_the_first_evaluated_night_pages_every_failure_once():
    a = uuid.uuid4()
    assert ff.newly_failing([{"security_id": str(a), "ticker": "AAA"}], []) == [
        {"security_id": str(a), "ticker": "AAA"}
    ]


def _write(run_dir: Path, doc: dict) -> None:
    run_dir.mkdir(parents=True, exist_ok=True)
    name = datetime.fromisoformat(doc["started_at"]).strftime("%Y%m%dT%H%M%SZ")
    (run_dir / f"{name}.json").write_text(json.dumps(doc), encoding="utf-8")


def test_the_page_line_rides_the_health_event_once_and_never_the_verdict(tmp_path, monkeypatch):
    """A company failing on two nights in a row pages on the first only; a page with nothing else to say is a
    benign one carrying just this line; a night with nothing new leaves the page as it was."""
    run_dir = tmp_path / "cron_runs"
    monkeypatch.setattr(cron_run_log, "_DEFAULT_CRON_RUNS", run_dir)
    sid = uuid.uuid4()
    results = [_result("T", FundResult("AAA", sid, error="boom"))]

    first = daily._with_fundamentals_page(
        None, results, asof=ASOF, allow_live=True, started_at=STARTED
    )
    assert first is not None and first.fundamentals_failed_new == ("AAA",)
    assert not (first.frozen or first.errored or first.withheld)
    assert "1 company(ies) newly failing the fundamentals refresh: AAA" in first.label

    # the first night's artifact on disk, then the second night with the same failure
    _write(run_dir, _payload(results))
    second_start = STARTED + timedelta(days=1)
    again = daily._with_fundamentals_page(
        None, results, asof=ASOF + timedelta(days=1), allow_live=True, started_at=second_start
    )
    assert again is None  # known: no page

    # an existing page keeps everything it had and gains nothing when nothing is new
    other = HealthEvent(
        asof=ASOF,
        theses=1,
        withheld_no_live=0,
        withheld_failure=0,
        errored=1,
        edgar_fetches=5,
        frozen=False,
    )
    assert (
        daily._with_fundamentals_page(
            other, results, asof=ASOF, allow_live=True, started_at=second_start
        )
        is other
    )
    # a no-live pass never pages it
    assert (
        daily._with_fundamentals_page(
            None, results, asof=ASOF, allow_live=False, started_at=second_start
        )
        is None
    )


def test_a_new_failure_joins_an_existing_page_without_changing_it(tmp_path, monkeypatch):
    monkeypatch.setattr(cron_run_log, "_DEFAULT_CRON_RUNS", tmp_path / "cron_runs")
    other = HealthEvent(
        asof=ASOF,
        theses=1,
        withheld_no_live=0,
        withheld_failure=0,
        errored=1,
        edgar_fetches=5,
        frozen=False,
    )
    results = [_result("T", FundResult(None, uuid.uuid4(), error="boom"))]
    got = daily._with_fundamentals_page(
        other, results, asof=ASOF, allow_live=True, started_at=STARTED
    )
    assert got is not None and got.errored == 1 and len(got.fundamentals_failed_new) == 1
    assert (
        "1 thesis error(s)" in got.label and "newly failing the fundamentals refresh" in got.label
    )


# --- the Admin run row ---------------------------------------------------------------------------------------


def test_the_admin_row_counts_failures_apart_from_problems_and_the_verdict():
    results = [
        _result("T1", FundResult("AAA", uuid.uuid4(), error="boom")),
        _result("T2", error="step raised"),
    ]
    for r in results:
        r.edgar_fetches = r.edgar_fetches_completed = 10
    row = _admin_run_out(_payload(results))
    assert row.fundamentals_refresh is not None
    assert (row.fundamentals_refresh.failed, row.fundamentals_refresh.thesis_errors) == (1, 1)
    assert row.healthy is True and row.problems == []

    # a pass that did not evaluate the refresh (or an older artifact) carries no count
    assert _admin_run_out(_payload(results, allow_live=False)).fundamentals_refresh is None
    older = _payload(results)
    for k in (ff.EVALUATED_KEY, ff.FAILURES_KEY, ff.CLEAN_KEY):
        older.pop(k)
    assert _admin_run_out(older).fundamentals_refresh is None


# --- the data flag ------------------------------------------------------------------------------------------


def test_the_flag_carries_the_error_and_the_pass_asof_and_reaches_no_cell():
    f = df.refresh_failed_flag(ff.RefreshFailure(error="HTTP 500", asof=date(2026, 11, 3)))
    assert f is not None and f.kind == "fundamentals_refresh_failed" and f.level == "in_doubt"
    assert f.columns == () and f.since == date(2026, 11, 3)
    assert "2026-11-03" in f.reason and "HTTP 500" in f.reason
    assert df.refresh_failed_flag(None) is None


def test_member_flags_adds_the_refresh_flag_only_when_given():
    sid = uuid.uuid4()
    failure = ff.RefreshFailure(error="boom", asof=date(2026, 11, 3))
    base = dict(bars=[], split_rows=[], asof=date(2026, 11, 4), stale_days=10)
    with_it = df.member_flags(sid, "AAA", refresh_failure=failure, **base)
    without = df.member_flags(sid, "AAA", **base)
    assert "fundamentals_refresh_failed" in [f.kind for f in with_it.flags]
    assert "fundamentals_refresh_failed" not in [f.kind for f in without.flags]
    # it marks no row: the row's mark is the same with it as without it
    assert with_it.marked == without.marked


def test_the_artifact_reads_hand_the_flag_the_walk_and_reading_twice_is_the_same(
    tmp_path, monkeypatch
):
    run_dir = tmp_path / "cron_runs"
    monkeypatch.setattr(cron_run_log, "_DEFAULT_CRON_RUNS", run_dir)
    sid = uuid.uuid4()
    _write(run_dir, _payload([_result("T", FundResult("AAA", sid, error="boom"))]))
    _write(run_dir, _payload([_result("T")], started=STARTED + timedelta(days=1)))
    first = df.artifact_reads()
    assert set(first.refresh_failures) == {sid}
    assert first.refresh_failures[sid].asof == ASOF
    # idempotent: a read writes nothing, so a second read sees the same files and the same answer
    files = sorted(p.name for p in run_dir.iterdir())
    assert df.artifact_reads().refresh_failures == first.refresh_failures
    assert sorted(p.name for p in run_dir.iterdir()) == files
    # run_reads keeps its two-value shape for the dashboards
    readings, corrections = df.run_reads()
    assert readings == first.readings and corrections == first.corrections
