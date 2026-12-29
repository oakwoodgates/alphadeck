"""The fundamentals refresh's failures, made visible (``pipeline/fundamentals_failures.py``): the run artifact's
fields and exclusions, the walk the data flag reads, the two-passes-running rule the health page reads, and the Admin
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
from pipeline.ingest_thesis import NameResult as IngestResult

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
        FundResult("CCC", absent, error="404 cached", known_absent=True, absent=True),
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
            "first": True,
            "paged": False,
        }
    ]
    # the 404 is absent, never a failure; the busy name counts by its clean retry
    assert sorted(doc["fundamentals_clean"]) == sorted([str(good), str(busy)])
    assert doc["fundamentals_absent"] == [str(absent)]
    assert doc["fundamentals_skipped"] == []  # the retry reached it: not skipped that night


def test_a_lock_busy_result_with_no_retry_is_only_on_the_skipped_list():
    busy = uuid.uuid4()
    doc = _payload(
        [
            _result(
                "T",
                FundResult("DDD", busy, error="not refreshed: held\nby a CLI run"),
                ciks={busy: "0000000004"},
            )
        ]
    )
    assert doc["fundamentals_failures"] == [] and doc["fundamentals_clean"] == []
    assert doc["fundamentals_absent"] == []
    assert doc["fundamentals_skipped"] == [
        {
            "security_id": str(busy),
            "ticker": "DDD",
            "cik": "0000000004",
            "held_by": "held by a CLI run",
        }
    ]


def _held_at_ingest(sid, ticker="DDD", **kw):
    return IngestResult(ticker, sid, 0, 0, lock_busy="another writer holds this company", **kw)


def test_a_company_held_at_the_ingest_walk_is_skipped_too_unless_a_later_thesis_reached_it():
    held, retried = uuid.uuid4(), uuid.uuid4()
    t1 = _result("T1")
    t1.ingested = [_held_at_ingest(held), _held_at_ingest(retried, "EEE")]
    t2 = _result("T2", FundResult("EEE", retried, appended=1))
    doc = _payload([t1, t2])
    (row,) = doc["fundamentals_skipped"]
    assert row["security_id"] == str(held)
    assert row["held_by"] == "another writer holds this company"


def test_a_held_company_with_nothing_to_refresh_is_not_a_skip():
    no_cik, no_master = uuid.uuid4(), uuid.uuid4()
    t = _result("T", ciks={no_cik: None})
    t.ingested = [
        _held_at_ingest(no_cik),
        _held_at_ingest(no_master, "EEE", error="not in tenant master"),
    ]
    assert _payload([t])["fundamentals_skipped"] == []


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


# --- the walk (the data flag's rule) -----------------------------------------------------------------------


def _doc(
    asof: str,
    *,
    failures=(),
    clean=(),
    absent=(),
    skipped=(),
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
        "fundamentals_absent": [str(s) for s in absent],
        "fundamentals_skipped": [
            {"security_id": str(s), "ticker": "AAA", "cik": None, "held_by": "a CLI run"}
            for s in skipped
        ],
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


def test_a_404_decides_not_failing_so_an_earlier_flag_clears():
    a = uuid.uuid4()
    docs = [_doc("2026-11-04", absent=[a]), _doc("2026-11-03", failures=[(a, "HTTP 503")])]
    assert ff.last_failures(docs) == {}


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


# --- the walk (the skipped flag's rule) ---------------------------------------------------------------------


def test_the_newest_skip_stands_until_a_later_pass_reaches_the_company():
    a = uuid.uuid4()
    skips = [_doc("2026-11-03", skipped=[a]), _doc("2026-11-02", skipped=[a])]
    got = ff.last_skips(skips)
    assert set(got) == {a}
    assert got[a].asof == date(2026, 11, 3) and got[a].held_by == "a CLI run"
    # a pass that never walked it says nothing; each outcome ends the skip, the failed flag taking over a failure
    assert set(ff.last_skips([_doc("2026-11-04"), *skips])) == {a}
    assert ff.last_skips([_doc("2026-11-04", clean=[a]), *skips]) == {}
    assert ff.last_skips([_doc("2026-11-04", absent=[a]), *skips]) == {}
    failed = [_doc("2026-11-04", failures=[(a, "HTTP 503")]), *skips]
    assert ff.last_skips(failed) == {} and set(ff.last_failures(failed)) == {a}


def test_a_night_that_reached_the_company_on_either_pass_did_not_skip_it():
    a = uuid.uuid4()
    first, retry = "2026-11-03T03:30:00+00:00", "2026-11-03T04:30:00+00:00"
    after = [
        _doc("2026-11-02", clean=[a], started=retry),
        _doc("2026-11-02", skipped=[a], started=first),
    ]
    before = [
        _doc("2026-11-02", skipped=[a], started=retry),
        _doc("2026-11-02", clean=[a], started=first),
    ]
    older = _doc("2026-11-01", skipped=[a])
    assert ff.last_skips(after) == {} and ff.last_skips([*before, older]) == {}


def test_a_skip_leaves_the_other_flags_walks_as_they_were():
    failed, gone = uuid.uuid4(), uuid.uuid4()
    history = [
        _doc("2026-11-02", failures=[(failed, "boom")], absent=[gone]),
        _doc("2026-11-01", clean=[failed, gone]),
    ]
    docs = [_doc("2026-11-03", skipped=[failed, gone]), *history]
    assert set(ff.last_skips(docs)) == {failed, gone}
    assert ff.last_failures(docs) == ff.last_failures(history)
    assert ff.newly_missing(docs) == ff.newly_missing(history)
    assert ff.no_facts(docs) == ff.no_facts(history)


def test_an_old_or_malformed_artifact_names_no_skip():
    a = uuid.uuid4()
    old = _doc("2026-11-02", failures=[(a, "boom")])
    del old["fundamentals_skipped"]
    assert ff.last_skips([old]) == {} and set(ff.last_failures([old])) == {a}
    for bad in ("nope", {"a": 1}, [None, 3, {}]):
        assert ff.last_skips([{**_doc("2026-11-02"), "fundamentals_skipped": bad}]) == {}
    unread: list[str] = []
    assert ff.last_skips([_doc("2026-11-02", skipped=["not-an-id"])], unread=unread) == {}
    assert unread == ["not-an-id"]
    # a pass that cannot speak about the refresh names none either
    assert ff.last_skips([_doc("2026-11-02", skipped=[a], evaluated=False)]) == {}


# --- the health page: two failing passes running ----------------------------------------------------------


def _fail(sid, ticker="AAA"):
    return [_result("T", FundResult(ticker, sid, error="HTTP 503"))]


def test_a_company_pages_on_its_second_failing_pass_running_only():
    a = uuid.uuid4()
    assert ff.assess(_fail(a), [], allow_live=True).paged == ()  # a one-night blip
    one = [_doc("2026-11-03", failures=[(a, "e")])]
    assert ff.assess(_fail(a), one, allow_live=True).paged == ("AAA",)
    two = [_doc("2026-11-04", failures=[(a, "e")]), *one]
    assert ff.assess(_fail(a), two, allow_live=True).paged == ()  # chronic: paged once


def test_a_flapper_pages_again_only_after_two_failing_passes_running_again():
    a = uuid.uuid4()
    after_clean = [_doc("2026-11-05", clean=[a]), _doc("2026-11-04", failures=[(a, "e")])]
    assert ff.assess(_fail(a), after_clean, allow_live=True).paged == ()
    again = [_doc("2026-11-06", failures=[(a, "e")]), *after_clean]
    assert ff.assess(_fail(a), again, allow_live=True).paged == ("AAA",)


def test_a_pass_that_did_not_walk_it_and_this_passs_own_artifact_are_read_past():
    a = uuid.uuid4()
    me = "2026-11-06T03:30:00+00:00"
    docs = [
        _doc("2026-11-06", failures=[(a, "e")], started=me),  # this pass: left out
        _doc("2026-11-05"),  # did not walk it
        _doc("2026-11-04", failures=[(a, "e")]),
    ]
    page = ff.assess(_fail(a), docs, allow_live=True, exclude_started_at=me)
    assert page.paged == ("AAA",) and page.failures[0]["first"] is False


def test_a_thesis_step_failure_pages_as_a_count_the_first_night_only():
    r = _result("Private card name", error="boom")
    page = ff.assess([r], [], allow_live=True)
    assert page.thesis_errors_new == 1
    before = _payload([r])
    again = _result("Private card name", error="boom")
    again.thesis_id = r.thesis_id
    assert ff.assess([again], [before], allow_live=True).thesis_errors_new == 0
    cleared = _payload([_result("Private card name")])
    cleared["theses"][0]["id"] = str(r.thesis_id)
    assert ff.assess([again], [cleared, before], allow_live=True).thesis_errors_new == 1
    # a night whose ingest of it raised never reached the step: the older failing night decides
    cleared["theses"][0]["error"] = "ingest: boom"
    assert ff.assess([again], [cleared, before], allow_live=True).thesis_errors_new == 0


def test_the_page_words_name_companies_and_count_theses_never_a_thesis_name():
    ev = HealthEvent(
        asof=ASOF,
        theses=1,
        withheld_no_live=0,
        withheld_failure=0,
        errored=0,
        edgar_fetches=5,
        frozen=False,
        fundamentals_failed_new=("AAA",),
        fundamentals_thesis_errors_new=2,
    )
    assert "1 company(ies) failing the fundamentals refresh two passes running: AAA" in ev.label
    assert "2 thesis fundamentals step(s) newly failed" in ev.label
    assert "Private card name" not in ev.label


def test_assess_health_carries_the_fundamentals_item_as_benign():
    res = [_result("T")]
    res[0].edgar_fetches = res[0].edgar_fetches_completed = 10
    assert daily.assess_health(res, asof=ASOF, allow_live=True) is None
    ev = daily.assess_health(res, asof=ASOF, allow_live=True, fundamentals_failed_new=("AAA",))
    assert ev is not None and not (ev.frozen or ev.errored or ev.withheld)
    assert ev.fundamentals_failed_new == ("AAA",)


# --- the Admin run row ---------------------------------------------------------------------------------------


def _paged_night(sid) -> dict:
    """A healthy night but for a company failing its second pass running: the pass saved what it paged."""
    results = _fail(sid)
    for r in results:
        r.edgar_fetches = r.edgar_fetches_completed = 10
    earlier = [_doc("2026-11-01", failures=[(sid, "e")])]
    page = ff.assess(results, earlier, allow_live=True)
    return cron_run_log.build_run_payload(
        results,
        asof=ASOF,
        allow_live=True,
        started_at=STARTED,
        finished_at=STARTED + timedelta(minutes=20),
        fundamentals=page,
    )


def test_a_night_that_paged_only_the_fundamentals_line_is_not_a_green_row():
    doc = _paged_night(uuid.uuid4())
    assert doc["fundamentals_failed_new"] == ["AAA"]
    row = _admin_run_out(doc)
    assert row.healthy is False and row.problems != []
    (line,) = row.problems
    assert "two passes running: AAA" in line and "not an error" in line
    assert (row.fundamentals_refresh.new, row.fundamentals_refresh.known) == (0, 1)


def test_the_admin_row_counts_without_a_page_and_none_when_not_evaluated():
    results = [
        _result("T1", FundResult("AAA", uuid.uuid4(), error="boom")),
        _result("T2"),
    ]
    for r in results:
        r.edgar_fetches = r.edgar_fetches_completed = 10
    row = _admin_run_out(_payload(results))
    assert row.fundamentals_refresh is not None
    assert (row.fundamentals_refresh.new, row.fundamentals_refresh.known) == (1, 0)
    assert row.healthy is True and row.problems == []  # a first failure pages nothing

    assert _admin_run_out(_payload(results, allow_live=False)).fundamentals_refresh is None
    older = _payload(results)
    for k in (ff.EVALUATED_KEY, ff.FAILURES_KEY, ff.CLEAN_KEY, ff.ABSENT_KEY):
        older.pop(k)
    assert _admin_run_out(older).fundamentals_refresh is None


def _write(run_dir: Path, doc: dict) -> None:
    run_dir.mkdir(parents=True, exist_ok=True)
    name = datetime.fromisoformat(doc["started_at"]).strftime("%Y%m%dT%H%M%SZ")
    (run_dir / f"{name}.json").write_text(json.dumps(doc), encoding="utf-8")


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


def test_the_skipped_flag_says_why_and_which_night_and_reaches_no_cell():
    sid = uuid.uuid4()
    skip = ff.RefreshSkip(held_by="pid 41 workbench-ingest", asof=date(2026, 11, 3))
    base = dict(bars=[], split_rows=[], asof=date(2026, 11, 4), stale_days=10)
    with_it = df.member_flags(sid, "AAA", refresh_skip=skip, **base)
    without = df.member_flags(sid, "AAA", **base)
    (f,) = [x for x in with_it.flags if x.kind == "fundamentals_refresh_skipped"]
    assert f.label == "fundamentals refresh skipped" and f.level == "in_doubt"
    assert f.columns == () and f.since == date(2026, 11, 3) and not f.call_affected
    assert f.reason == (
        "The nightly fundamentals refresh skipped this company on the 2026-11-03 pass because another job "
        "held it. The stored fundamentals stay as last refreshed."
    )
    assert "pid" not in f.reason  # who held it is the steward's to see
    assert with_it.marked == without.marked
    assert [x for x in with_it.flags if x is not f] == list(without.flags)


def test_a_skipped_night_never_pages_nor_counts_on_the_run_row():
    a = uuid.uuid4()
    docs: list[dict] = []
    busy = [_result("T", FundResult("AAA", a, error="not refreshed: held"))]
    for night in range(3):
        for r in busy:
            r.edgar_fetches = r.edgar_fetches_completed = 10
        page = _run(docs, busy, night)
        assert page.paged == () and page.failures == () and page.missing == ()
        assert len(page.skipped) == 1
    row = _admin_run_out(docs[0])
    assert row.healthy is True and row.problems == []
    assert (row.fundamentals_refresh.new, row.fundamentals_refresh.known) == (0, 0)
    # and it leaves the two-failing-nights rule as it was: a failure either side of a skip still pages
    docs = []
    _run(docs, _fail(a), 0)
    _run(docs, busy, 1)
    assert _run(docs, _fail(a), 2).paged == ("AAA",)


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


# --- passes by distinct as-of; the "companyfacts newly missing" item; the fail-open assessment --------------


def _run(docs: list[dict], results, night: int, retry: int = 0) -> ff.FundamentalsPage:
    """One pass for the as-of ``ASOF + night`` (``retry`` minutes after that night's first pass): assessed against
    ``docs`` (newest first) through the real ``assess``, its artifact built by the real payload and put in front.
    """
    asof = ASOF + timedelta(days=night)
    started = STARTED + timedelta(days=night, minutes=retry)
    page = ff.assess(
        results, docs, allow_live=True, asof=asof, exclude_started_at=started.isoformat()
    )
    docs.insert(
        0,
        cron_run_log.build_run_payload(
            results,
            asof=asof,
            allow_live=True,
            started_at=started,
            finished_at=started + timedelta(minutes=5),
            fundamentals=page,
        ),
    )
    return page


def _absent(sid, ticker="AAA"):
    return [_result("T", FundResult(ticker, sid, error="404 Not Found", absent=True))]


def _clean(sid, ticker="AAA"):
    return [_result("T", FundResult(ticker, sid, appended=1))]


def test_a_same_as_of_retry_never_pages_and_the_next_night_pages_once():
    a = uuid.uuid4()
    docs: list[dict] = []
    assert _run(docs, _fail(a), 0).paged == ()
    assert (
        _run(docs, _fail(a), 0, retry=20).paged == ()
    )  # a retry of the same night is not night two
    assert _run(docs, _fail(a), 1).paged == ("AAA",)  # the next night still failing: pages
    assert _run(docs, _fail(a), 1, retry=20).paged == ()  # its retry: already paged for this as-of
    assert _run(docs, _fail(a), 2).paged == ()  # chronic: once


def test_the_newest_pass_of_an_as_of_decides_it():
    a = uuid.uuid4()
    docs: list[dict] = []
    _run(docs, _fail(a), 0)
    _run(docs, _clean(a), 0, retry=20)  # the night's retry refreshed it: that night reads clean
    assert _run(docs, _fail(a), 1).paged == ()


def test_clean_then_absent_is_newly_missing_once_and_never_flagged():
    a = uuid.uuid4()
    docs: list[dict] = []
    _run(docs, _clean(a), 0)
    page = _run(docs, _absent(a), 1)
    assert page.missing == ("AAA",) and page.missing_ids == (str(a),) and page.paged == ()
    assert docs[0]["fundamentals_missing_new"] == ["AAA"]
    assert ff.last_failures(docs) == {}  # no data flag
    assert _run(docs, _absent(a), 1, retry=20).missing == ()  # its retry: already told
    assert _run(docs, _absent(a), 2).missing == ()  # absent after absent says nothing


def test_failed_then_absent_and_a_first_ever_absent_say_nothing():
    a, b = uuid.uuid4(), uuid.uuid4()
    docs: list[dict] = []
    _run(docs, _fail(a), 0)
    assert _run(docs, _absent(a), 1).missing == ()
    assert _run(docs, _absent(b), 2).missing == ()  # no earlier listing: not "newly" missing


def test_the_newly_missing_item_pages_benign_and_shows_on_the_admin_row():
    a = uuid.uuid4()
    docs: list[dict] = []
    _run(docs, _clean(a), 0)
    results = _absent(a)
    for r in results:
        r.edgar_fetches = r.edgar_fetches_completed = 10
    _run(docs, results, 1)
    ev = daily.assess_health(results, asof=ASOF, allow_live=True, fundamentals_missing_new=("AAA",))
    assert ev is not None and not (ev.frozen or ev.errored)
    assert "companyfacts newly missing" in ev.label
    row = _admin_run_out(docs[0])
    assert row.healthy is False
    (line,) = row.problems
    assert "companyfacts newly missing (a 404 after a clean refresh): AAA" in line
    assert "not an error" in line


def test_a_failing_assessment_still_writes_the_artifact(monkeypatch, tmp_path):
    """``_assess_fundamentals`` is fail-open: a fault in the assessment of tonight's results is logged and the
    pass writes its artifact as not evaluated, exactly as before (never a crash page over recorded calls).
    """
    from tests.pipeline.test_daily import _ASOF, _prime_pass, _Silent

    run_dir = tmp_path / "cron_runs"
    monkeypatch.setattr(cron_run_log, "_DEFAULT_CRON_RUNS", run_dir)
    _prime_pass(monkeypatch)
    monkeypatch.setattr(daily, "write_cron_run_log", cron_run_log.write_cron_run_log)
    res = _fail(uuid.uuid4())
    monkeypatch.setattr(daily, "run_daily", lambda conn, **k: res)

    def _boom(*a, **k):
        raise RuntimeError("assessment boom")

    monkeypatch.setattr(ff, "pass_outcomes", _boom)  # tonight's results cannot be assessed
    out = daily.run_daily_pass(asof=_ASOF, allow_live=True, notifier=_Silent())
    assert out.log_path is not None
    doc = json.loads(out.log_path.read_text(encoding="utf-8"))
    assert doc["status"] == "finished" and doc["fundamentals_evaluated"] is False
    assert doc["summary"]["theses"] == 1
