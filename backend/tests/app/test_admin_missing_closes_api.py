"""MISSING CLOSES on the Admin surface — ``/admin/status``'s ``missing_closes`` block, read from run artifacts
written through the REAL writer (``write_cron_run_log``) into the conftest-redirected tmp home.

The loudness rule: a QUIET line every night; LOUD for an older session's close still missing after a later
session's pass (never the cron verdict, never a run-row problem); and, the same night, a night more than 10% of
whose companies had no close: Nightly issues, the cron verdict and the run row.
"""

from __future__ import annotations

import json
import uuid
from datetime import date, datetime, timedelta, timezone

import pytest

from pipeline import daily
from pipeline import tape_crosscheck as tc
from pipeline.cron_run_log import write_cron_run_log
from pipeline.ingest_thesis import NameResult
from pipeline.massive_reread import RereadRun
from pipeline.missing_closes import (
    BENCHMARK_WHY,
    Facts,
    MissingCloses,
    candidates_of,
    judge,
    open_entries,
)
from pipeline.tape_health import StaleTape

WED, THU = date(2026, 10, 21), date(2026, 10, 22)


def _at(d: date) -> datetime:
    return datetime(d.year, d.month, d.day, 22, 30, tzinfo=timezone.utc) + timedelta(hours=4)


def _artifact(d: date, mc: MissingCloses, *, at: datetime | None = None, **kw):
    at = at or _at(d)
    path = write_cron_run_log(
        [daily.ThesisRunResult(thesis_id=uuid.uuid4(), name="T", recorded=True, edgar_fetches=88)],
        asof=d,
        allow_live=True,
        started_at=at,
        finished_at=at + timedelta(minutes=2),
        missing_closes=mc,
        **kw,
    )
    assert path is not None


def _judge(session, walks, *, previous=(), stored=None, exchanges=None):
    theses = [daily.ThesisRunResult(thesis_id=uuid.uuid4(), name="T", ingested=list(walks))]
    cands, excluded, stale = candidates_of(theses)
    return judge(
        session=session,
        candidates=cands,
        excluded=excluded,
        stale_ids=stale,
        previous=list(previous),
        history=[],
        facts=Facts(benchmarks=("IWM", "SPY"), stored=stored or {}, exchanges=exchanges or {}),
        now=_at(session),
        settled=True,
    )


def _stored(n: int, d: date) -> list[NameResult]:
    """``n`` other companies with their close for ``d``, so a test's few missing ones are a normal night."""
    return [NameResult(f"OK{i}", uuid.uuid4(), 0, 1, tape_edge=d) for i in range(n)]


def test_missing_closes_is_NULL_until_a_live_pass_has_run_the_check(client):
    assert client.get("/admin/status").json()["missing_closes"] is None


def test_the_QUIET_nightly_line_with_its_companies_and_the_OTC_known_issue(client):
    pink, bbb, aaa = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    mc = _judge(
        WED,
        [
            NameResult("PINK", pink, 0, 0, tape_edge=date(2026, 10, 20)),
            NameResult("BBB", bbb, 0, 0, tape_edge=date(2026, 10, 20)),
            NameResult("AAA", aaa, 0, 1, tape_edge=WED),
            *_stored(97, WED),
        ],
        exchanges={pink: "OTC"},
    )
    _artifact(WED, mc)

    body = client.get("/admin/status").json()
    got = body["missing_closes"]
    assert got["line"] == (
        "Closing prices · 2 of 100 companies had no close for Oct 21 at the night's run (1 OTC, a known "
        "issue) · usually arrive with the next night's pull"
    )
    assert got["loud_lines"] == [] and got["still_missing"] == []
    assert {(m["ticker"], m["otc"], m["reason"]) for m in got["missing"]} == {
        ("PINK", True, "no_bar"),
        ("BBB", False, "no_bar"),
    }
    assert got["session"] == WED.isoformat() and got["is_session"] is True and got["judged"] == 100
    # never the cron verdict, never a run-row problem (pages: none)
    assert "close" not in body["cron"]["detail"].lower()
    assert all("close" not in p.lower() for p in body["last_run"]["problems"])
    assert body["last_run"]["healthy"] is True
    assert (body["nightly_issues"] or {}).get("missing_closes") is None


def test_a_night_SHORT_of_closes_is_a_NIGHTLY_ISSUE_and_the_cron_reads_UNHEALTHY(client):
    prior = date(2026, 10, 20)
    walks = [NameResult(f"C{i}", uuid.uuid4(), 0, 0, tape_edge=prior) for i in range(56)]
    short = _judge(WED, [*walks, *_stored(44, WED)])
    _artifact(WED, short)
    line = (
        "Closing prices missing: 56 of 100 companies had no close for Oct 21 at the night's run, so that "
        "night's calls used the prior close for them"
    )
    body = client.get("/admin/status").json()
    assert body["nightly_issues"]["missing_closes"] == line
    assert body["cron"]["status"] == "unhealthy" and body["cron"]["detail"].count(line) == 1
    assert body["last_run"]["healthy"] is False and body["last_run"]["problems"] == [line]

    # a cache-only run on top of it judged nothing: the night still reads unhealthy, through the alarms
    at = _at(WED) + timedelta(hours=1)
    write_cron_run_log(
        [], asof=WED, allow_live=False, started_at=at, finished_at=at + timedelta(minutes=1)
    )
    body = client.get("/admin/status").json()
    assert body["cron"]["status"] == "unhealthy" and line in body["cron"]["alarms"]
    assert body["nightly_issues"]["missing_closes"] == line

    # the next session's normal pass clears both; the short night's own run row keeps saying it
    _artifact(THU, _judge(THU, _stored(100, THU)))
    body = client.get("/admin/status").json()
    assert (body["nightly_issues"] or {}).get("missing_closes") is None
    assert line not in body["cron"]["detail"] and line not in body["cron"]["alarms"]
    runs = {r["asof"]: r for r in client.get("/admin/runs").json()["runs"] if r["mode"] == "live"}
    assert runs[WED.isoformat()]["problems"] == [line] and runs[THU.isoformat()]["healthy"] is True


def test_a_MALFORMED_missing_closes_block_never_fails_the_status_read(client):
    from pipeline import cron_run_log

    _artifact(WED, _judge(WED, _stored(3, WED)))
    (path,) = cron_run_log._DEFAULT_CRON_RUNS.glob("*.json")
    doc = json.loads(path.read_text(encoding="utf-8"))
    doc["missing_closes"].update(judged="x", missing=7)
    path.write_text(json.dumps(doc), encoding="utf-8")
    body = client.get("/admin/status").json()
    assert body["last_run"]["asof"] == WED.isoformat() and body["last_run"]["healthy"] is True


def test_a_close_STILL_missing_after_the_next_pass_is_LOUD_and_an_arrival_is_quiet(client):
    bbb, ccc = uuid.uuid4(), uuid.uuid4()
    wed = _judge(
        WED,
        [
            NameResult("BBB", bbb, 0, 0, tape_edge=date(2026, 10, 20)),
            NameResult("CCC", ccc, 0, 0, tape_edge=date(2026, 10, 20)),
        ],
    )
    _artifact(WED, wed)
    thu = _judge(
        THU,
        [
            NameResult("BBB", bbb, 0, 0, tape_edge=date(2026, 10, 20)),
            NameResult("CCC", ccc, 0, 2, tape_edge=THU),
        ],
        previous=open_entries(wed.payload()["missing_closes"]),
        stored={(ccc, WED): _at(THU) + timedelta(minutes=6)},
    )
    _artifact(THU, thu)

    got = client.get("/admin/status").json()["missing_closes"]
    assert got["loud_lines"] == ["1 company still has no close for Oct 21: BBB"]
    (loud,) = got["still_missing"]
    assert (loud["ticker"], loud["session"], loud["loud"]) == ("BBB", WED.isoformat(), True)
    assert [(a["ticker"], a["session"], a["lag_h"]) for a in got["arrived"]] == [
        ("CCC", WED.isoformat(), 24.1)
    ]
    assert got["asof"] == THU.isoformat()


def test_a_FAILED_check_shows_its_error_over_the_last_good_flag(client):
    bbb = uuid.uuid4()
    good = _judge(WED, [NameResult("BBB", bbb, 0, 0, tape_edge=date(2026, 10, 20))])
    _artifact(WED, good)
    _artifact(THU, MissingCloses(session=THU, error="OperationalError: db down"))

    got = client.get("/admin/status").json()["missing_closes"]
    assert got["error"] == "OperationalError: db down"
    assert got["asof"] == WED.isoformat()  # the rows stay the last evaluated pass's
    assert [m["ticker"] for m in got["missing"]] == ["BBB"]


def test_tonights_cross_check_shows_even_when_tonights_missing_closes_check_failed(client):
    def cross(d):
        return tc.TapeCrossCheck(session=d, evaluated=True, status=tc.STATUS_ON, massive_rows=1)

    _artifact(WED, _judge(WED, _stored(2, WED)), tape_crosscheck=cross(WED))
    _artifact(THU, MissingCloses(session=THU, error="OperationalError"), tape_crosscheck=cross(THU))
    got = client.get("/admin/status").json()["missing_closes"]
    assert (got["asof"], got["error"]) == (WED.isoformat(), "OperationalError")
    assert got["crosscheck"]["session"] == THU.isoformat()


def test_a_check_that_FAILED_with_no_good_pass_before_it_says_so(client):
    _artifact(THU, MissingCloses(session=THU, error="OperationalError: db down"))
    got = client.get("/admin/status").json()["missing_closes"]
    assert got["error"] == "OperationalError: db down"
    assert got["line"].startswith("Closing prices · not checked")


# --- W6-3a: the Massive.com tape cross-check rides the same pass's block, and marks the stale rows that traded ----


def _crosscheck(session: date):
    """The REAL judge over a REAL grouped day (``tests/fixtures/massive/grouped``): SNDK and SCNI stale (no close
    since their splits), AITX with no close tonight, MARA stored at Massive.com's close."""
    from decimal import Decimal
    from pathlib import Path

    from domain.splits import ListedSplit
    from ingest.massive_bars import parse_grouped
    from pipeline import tape_crosscheck as tc

    text = (
        Path(__file__).resolve().parents[1]
        / "fixtures"
        / "massive"
        / "grouped"
        / f"{session.isoformat()}.json"
    ).read_text("utf-8")
    ids = {t: uuid.uuid4() for t in ("SNDK", "SCNI", "AITX", "MARA", "BRK-B")}
    sndk_split = ListedSplit(
        date(2026, 11, 20), date(2026, 11, 20), Decimal(1), Decimal(8), "confirmed"
    )
    out = tc.judge(
        session=session,
        asof=session,
        judged=[tc.Name(ids[t], t) for t in ("AITX", "MARA", "BRK-B")],
        stale=[
            tc.Name(ids["SNDK"], "SNDK", edge=date(2026, 11, 19)),
            tc.Name(ids["SCNI"], "SCNI", edge=date(2026, 11, 18)),
        ],
        stored={ids["MARA"]: Decimal("5.42"), ids["BRK-B"]: Decimal("579.32")},
        filled={ids["BRK-B"]},  # the price fill's own close
        massive=parse_grouped(text, session=session),
        listed={ids["SNDK"]: [sndk_split]},
        tolerance=0.02,
    )
    return out, ids


def test_the_CROSSCHECK_rides_the_missing_close_flag_and_marks_the_stale_rows_that_traded(client):
    nov25 = date(2026, 11, 25)
    cc, ids = _crosscheck(nov25)
    mc = _judge(nov25, [NameResult("MARA", ids["MARA"], 0, 1, tape_edge=nov25)])
    at = _at(nov25)
    write_cron_run_log(
        [
            daily.ThesisRunResult(
                thesis_id=uuid.uuid4(),
                name="T",
                recorded=True,
                edgar_fetches=88,
                tape_stale=(
                    StaleTape("SNDK", ids["SNDK"], date(2026, 11, 19)),
                    StaleTape("SCNI", ids["SCNI"], date(2026, 11, 18)),
                ),
            )
        ],
        asof=nov25,
        allow_live=True,
        started_at=at,
        finished_at=at + timedelta(minutes=2),
        tape_evaluated=True,
        tape_stale_days=5,
        missing_closes=mc,
        tape_crosscheck=cc,
    )
    body = client.get("/admin/status").json()
    got = body["missing_closes"]["crosscheck"]
    assert got["line"] == (
        "Massive.com cross-check · Nov 25: 1 agree with Yahoo's close, 0 disagree; 2 from Massive.com alone "
        "(no Yahoo price for that day); Massive.com traded 1 we have no close for: AITX 0.0002"
    )
    assert (got["status"], got["session"]) == ("on", "2026-11-25")
    assert (got["judged"], got["compared"], got["agree"], got["one_source"]) == (3, 1, 1, 2)
    assert (got["by_quote"], got["no_close"], got["quote_unreadable"]) == (0, 0, 0)
    assert (got["vendor_gap"], got["disagree"], got["no_trade"], got["unmapped"]) == (1, 0, 0, 0)
    assert [(r["ticker"], r["kind"], r["massive"], r["otc"]) for r in got["rows"]] == [
        ("AITX", "vendor_gap", 0.0002, True)
    ]
    assert got["stale_lines"] == [
        "SCNI: no close stored since 2026-11-18, but Massive.com shows it traded tonight (1.69) — a vendor "
        "gap, not a rename",
        "SNDK: no close stored since 2026-11-19, but Massive.com shows it traded tonight (73.61) — a vendor "
        "gap, not a rename; the 8-for-1 forward split of 2026-11-20 is on the list",
    ]
    stale = {r["ticker"]: r for r in body["tape"]["stale"]}
    assert (stale["SNDK"]["massive_traded"], stale["SNDK"]["massive_close"]) == (
        "2026-11-25",
        73.61,
    )
    assert (stale["SCNI"]["massive_traded"], stale["SCNI"]["massive_close"]) == ("2026-11-25", 1.69)
    # never the cron verdict, never a run-row problem (pages: none)
    assert "massive" not in body["cron"]["detail"].lower()
    assert all("massive" not in p.lower() for p in body["last_run"]["problems"])


def test_a_pass_that_never_ran_the_CROSSCHECK_reads_not_run_and_an_OFF_check_says_so(client):
    from pipeline import tape_crosscheck as tc

    bbb = uuid.uuid4()
    _artifact(WED, _judge(WED, [NameResult("BBB", bbb, 0, 0, tape_edge=date(2026, 10, 20))]))
    got = client.get("/admin/status").json()["missing_closes"]
    # the writer always writes the block: a pass that never ran the check reads "not run"
    assert got["crosscheck"]["status"] == "not_run" and got["crosscheck"]["rows"] == []
    at = _at(THU)
    write_cron_run_log(
        [daily.ThesisRunResult(thesis_id=uuid.uuid4(), name="T", recorded=True, edgar_fetches=88)],
        asof=THU,
        allow_live=True,
        started_at=at,
        finished_at=at + timedelta(minutes=2),
        missing_closes=_judge(THU, [NameResult("BBB", bbb, 0, 1, tape_edge=THU)]),
        tape_crosscheck=tc.TapeCrossCheck(
            session=THU, status=tc.STATUS_OFF, note="no MASSIVE_API_KEY"
        ),
    )
    got = client.get("/admin/status").json()["missing_closes"]["crosscheck"]
    assert got["line"] == "Massive.com cross-check · off (no MASSIVE_API_KEY)"
    assert (got["status"], got["note"]) == ("off", "no MASSIVE_API_KEY")


def test_an_EARLIER_finding_is_listed_with_the_night_it_was_found_beside_tonights(client):
    from dataclasses import replace

    from pipeline import tape_crosscheck as tc

    nov25 = date(2026, 11, 25)
    cc, ids = _crosscheck(nov25)

    def finding(ticker, kind, session):
        return tc.OpenFinding(
            ids[ticker], ticker, ticker, massive=2.0, kind=kind, session=session, raw=2.0
        )

    cc = replace(
        cc,
        carried=(
            finding("AITX", "vendor_gap", date(2026, 11, 20)),
            finding("SNDK", "stopped_tape", date(2026, 11, 20)),  # tonight's own line names it
        ),
        carried_ok=True,
        carried_error="OperationalError: db down",
    )
    at = _at(nov25)
    write_cron_run_log(
        [daily.ThesisRunResult(thesis_id=uuid.uuid4(), name="T", recorded=True, edgar_fetches=88)],
        asof=nov25,
        allow_live=True,
        started_at=at,
        finished_at=at + timedelta(minutes=2),
        missing_closes=_judge(nov25, [NameResult("MARA", ids["MARA"], 0, 1, tape_edge=nov25)]),
        tape_crosscheck=cc,
    )
    got = client.get("/admin/status").json()["missing_closes"]["crosscheck"]
    assert [(r["ticker"], r["kind"], r["session"], r["earlier"]) for r in got["rows"]] == [
        ("AITX", "vendor_gap", "2026-11-25", False),
        ("AITX", "vendor_gap", "2026-11-20", True),
    ]
    assert (got["vendor_gap"], got["earlier"]) == (1, 1)  # the class counts stay tonight's
    assert got["earlier_line"].endswith("1 still open from earlier nights: AITX (2026-11-20)")
    assert got["earlier_error"] == "OperationalError: db down"


def _filled(n: int, of: int) -> MissingCloses:
    """A night whose ``of`` companies all have a close, the first ``n`` of them from Massive.com."""
    walks = _stored(of, WED)
    theses = [daily.ThesisRunResult(thesis_id=uuid.uuid4(), name="T", ingested=walks)]
    cands, excluded, stale = candidates_of(theses)
    return judge(
        session=WED,
        candidates=cands,
        excluded=excluded,
        stale_ids=stale,
        previous=[],
        history=[],
        facts=Facts(benchmarks=("IWM", "SPY"), filled=[w.security_id for w in walks[:n]]),
        now=_at(WED),
        settled=True,
    )


def test_closes_from_MASSIVE_are_one_quiet_line_and_loud_past_the_same_ten_percent(client):
    _artifact(WED, _filled(10, 100))  # the limit itself is quiet
    body = client.get("/admin/status").json()
    got = body["missing_closes"]
    assert got["filled_line"] == (
        "Closing prices from Massive.com · Yahoo had no close for Oct 21 for 10 of 100 companies, so "
        "Massive.com's was stored: OK0, OK1, OK2, OK3, OK4, OK5, OK6, OK7, +2 more"
    )
    assert got["filled_loud"] is False
    assert (body["nightly_issues"] or {}).get("filled_closes") is None

    _artifact(WED, _filled(56, 100), at=_at(WED) + timedelta(minutes=30))
    body = client.get("/admin/status").json()
    assert body["missing_closes"]["filled_loud"] is True
    assert body["nightly_issues"]["filled_closes"] == (
        "Yahoo had no close for Oct 21 for 56 of 100 companies at the night's run; Massive.com's was "
        "stored, and that night's calls used it"
    )
    # the calls used that night's close: never a missing close, a run problem or the cron verdict
    assert body["nightly_issues"]["missing_closes"] is None
    assert body["last_run"]["healthy"] is True and body["last_run"]["problems"] == []

    _artifact(THU, _judge(THU, _stored(100, THU)))
    body = client.get("/admin/status").json()
    assert body["missing_closes"]["filled_line"] is None
    assert (body["nightly_issues"] or {}).get("filled_closes") is None


@pytest.mark.parametrize(
    ("have", "filled", "tail"),
    [
        (("IWM", "SPY"), (), ""),
        (
            ("IWM", "SPY"),
            ("IWM", "SPY"),
            " · the SPY and IWM close came from Massive.com, because Yahoo had none",
        ),
        (("IWM",), (), " · SPY had none"),
        ((), (), " · neither SPY nor IWM had one"),
    ],
)
def test_the_nightly_line_says_where_the_benchmarks_close_came_from(client, have, filled, tail):
    out = judge(
        session=WED,
        candidates={},
        excluded={},
        stale_ids=set(),
        previous=[],
        history=[],
        facts=Facts(benchmarks=have, benchmarks_filled=filled),
        now=_at(WED),
        settled=True,
    )
    _artifact(WED, out)
    got = client.get("/admin/status").json()["missing_closes"]
    assert got["line"] == (
        "Closing prices · all 0 companies had a close for Oct 21 at the night's run" + tail
    )
    assert got["filled_line"] is None  # that line counts companies


@pytest.mark.parametrize(("code", "words"), sorted(BENCHMARK_WHY.items()))
def test_the_nightly_line_gives_each_reason_a_benchmark_has_no_close(client, code, words):
    out = _judge(WED, _stored(3, WED))
    out.benchmarks, out.benchmark_reasons = ("IWM",), {"SPY": code}
    _artifact(WED, out)
    body = client.get("/admin/status").json()
    assert body["missing_closes"]["line"].endswith(f" run · SPY had none ({words})")
    # quiet: no verdict, no run problem
    assert body["last_run"]["healthy"] is True and body["last_run"]["problems"] == []


def test_two_reasons_are_each_named_and_an_unknown_code_is_not_shown(client):
    out = _judge(WED, _stored(3, WED))
    out.benchmarks, out.benchmark_reasons = (), {"SPY": "no_trade", "IWM": "https://x/?key=1"}
    _artifact(WED, out)
    assert (
        client.get("/admin/status")
        .json()["missing_closes"]["line"]
        .endswith(" run · SPY had none (Massive.com's file shows no trade) · IWM had none")
    )


def test_the_second_read_of_the_last_sessions_file_is_one_quiet_line(client):
    _artifact(WED, _filled(0, 100))
    assert (
        client.get("/admin/status").json()["missing_closes"]["reread_line"] is None
    )  # it did not run
    tue = WED - timedelta(days=1)
    row = tc.OpenFinding(
        uuid.uuid4(),
        "ZQAA",
        "ZQAA",
        14.0,
        11.0,
        kind="disagree",
        session=tue,
        raw=11.0,
        first_raw=10.5,
    )
    _artifact(
        WED,
        _filled(0, 100),
        at=_at(WED) + timedelta(minutes=30),
        massive_reread=RereadRun(tc.STATUS_ON, tue, counts={"updated": 3, "filled": 1}),
        tape_crosscheck=tc.TapeCrossCheck(session=WED, carried=(row,), carried_ok=True),
    )
    body = client.get("/admin/status").json()
    got = body["missing_closes"]
    assert got["reread_line"] == (
        "Massive.com re-read · the file for Oct 20 was read again: 3 stored bar(s) updated, 1 late close(s) filled"
    )
    assert [r["first_massive"] for r in got["crosscheck"]["rows"]] == [10.5]
    assert body["last_run"]["healthy"] is True
