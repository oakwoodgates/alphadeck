"""The fundamentals refresh's failure rule through the REAL step (``pipeline.daily._refresh_fundamentals`` ->
``pipeline.ingest_fundamentals``) over a stub network and a tmp EDGAR cache, then the real artifact payload and the
real walk: a 404 (fresh, then from the negative cache) is never a failure and never pages; a 5xx is, it flags from
the first night and pages on the second night running; a 5xx followed by a 404 clears the flag; a successor whose
predecessor 404'd is absent, not failed. DB-backed (``db``); fictional 00019902xx CIKs."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import httpx

from pipeline import cron_run_log, daily
from pipeline import fundamentals_failures as ff
from pipeline import ingest_thesis as IT
from pipeline.ingest_fundamentals import PassMemo
from tests.pipeline.test_daily_fundamentals_prefetch import (
    T,
    _client,
    _fact_rows,
    _facts,
    _link,
    _Net,
    _sec,
    _subs,
    _switch,
    _write,
)

NOFACTS = "0001990201"  # data.sec.gov answers 404: the company has no companyfacts
FLAKY = "0001990202"  # data.sec.gov answers 503
TURNS = "0001990203"  # 503 on the first night, 404 on the second
PRED = "0001990204"  # a predecessor with no companyfacts (404)
SUCC = "0001990205"  # its successor, read with it

START = datetime(2026, 11, 3, 3, 30, tzinfo=timezone.utc)


def _503(url: str) -> httpx.HTTPStatusError:
    req = httpx.Request("GET", url)
    return httpx.HTTPStatusError(
        "503 Service Unavailable", request=req, response=httpx.Response(503, request=req)
    )


def _index(cache: Path, *ciks: str) -> None:
    """Tonight's submissions index on disk for each company, nothing new filed: an uncached companyfacts is due,
    a fresh 404 marker is not (the negative cache answers the next night)."""
    old = datetime(2026, 5, 1, 20, 30, tzinfo=timezone.utc)
    now = datetime.now(timezone.utc) - timedelta(hours=1)
    for cik in ciks:
        subs = _subs(cik, ("10-Q", f"{cik}-26-1", old))
        _write(cache, f"submissions/CIK{cik}.json", json.dumps(subs), written=now)


def _night(db, cache: Path, answers: dict, members: list[tuple[str, uuid.UUID]]):
    """One night's fundamentals step for ``members``, through the real step: its ThesisRunResult and requests."""
    net = _Net(answers)
    names = [IT.NameResult(t, sid, 0, 0) for t, sid in members]
    # a healthy night otherwise (EDGAR fetches completed), so the Admin verdict reads only the refresh
    res = daily.ThesisRunResult(
        thesis_id=uuid.uuid4(),
        name="T",
        recorded=True,
        edgar_fetches=10,
        edgar_fetches_completed=10,
    )
    res.fundamentals = tuple(
        daily._refresh_fundamentals(
            db,
            SimpleNamespace(tenant_id=T),
            names,
            _client(cache, net),
            PassMemo(),
            ciks=res.fundamentals_ciks,
        )
    )
    return res, net


def _artifact(results, page: ff.FundamentalsPage, started: datetime) -> dict:
    return cron_run_log.build_run_payload(
        results,
        asof=started.date() - timedelta(days=1),
        allow_live=True,
        started_at=started,
        finished_at=started + timedelta(minutes=20),
        fundamentals=page,
    )


def test_the_step_hands_back_the_cik_of_every_company_it_read(db, tmp_path, monkeypatch):
    _switch(monkeypatch, False)
    _index(tmp_path, FLAKY)
    sid = _sec(db, "FLK", FLAKY)
    res, _net = _night(db, tmp_path, {f"/companyfacts/CIK{FLAKY}": _503("x")}, [("FLK", sid)])
    assert res.fundamentals_ciks == {sid: FLAKY}


def test_a_404_is_absent_on_both_nights_never_flagged_never_paged(db, tmp_path, monkeypatch):
    _switch(monkeypatch, False)
    _index(tmp_path, NOFACTS)
    sid = _sec(db, "NOF", NOFACTS)
    docs: list[dict] = []

    # night 1: a FRESH 404 from data.sec.gov (not the negative cache)
    r1, net1 = _night(db, tmp_path, {}, [("NOF", sid)])
    (f1,) = r1.fundamentals
    assert f1.error and not f1.known_absent and f1.absent
    p1 = ff.assess([r1], docs, allow_live=True)
    assert p1.failures == () and p1.absent == (str(sid),) and p1.paged == ()
    docs.insert(0, _artifact([r1], p1, START))

    # night 2: the negative cache answers (no request)
    r2, net2 = _night(db, tmp_path, {}, [("NOF", sid)])
    (f2,) = r2.fundamentals
    assert f2.known_absent and f2.absent and net2.companyfacts(NOFACTS) == []
    p2 = ff.assess([r2], docs, allow_live=True)
    assert p2.failures == () and p2.paged == ()
    docs.insert(0, _artifact([r2], p2, START + timedelta(days=1)))

    assert ff.last_failures(docs) == {}
    assert ff.last_failures(docs[1:]) == {}  # nor after night 1 alone


def test_a_5xx_flags_from_the_first_night_and_pages_on_the_second_running(
    db, tmp_path, monkeypatch
):
    _switch(monkeypatch, False)
    _index(tmp_path, FLAKY)
    sid = _sec(db, "FLK", FLAKY)
    answers = {f"/companyfacts/CIK{FLAKY}": _503("x")}
    docs: list[dict] = []

    r1, _ = _night(db, tmp_path, answers, [("FLK", sid)])
    p1 = ff.assess([r1], docs, allow_live=True)
    (row,) = p1.failures
    assert row["cik"] == FLAKY and row["first"] is True and "503" in row["error"]
    assert p1.paged == ()  # one night is a blip: no page
    docs.insert(0, _artifact([r1], p1, START))
    assert set(ff.last_failures(docs)) == {sid}  # the flag shows from the first failure

    r2, _ = _night(db, tmp_path, answers, [("FLK", sid)])
    p2 = ff.assess([r2], docs, allow_live=True)
    assert p2.failures[0]["first"] is False and p2.paged == ("FLK",)
    docs.insert(0, _artifact([r2], p2, START + timedelta(days=1)))

    r3, _ = _night(db, tmp_path, answers, [("FLK", sid)])
    p3 = ff.assess([r3], docs, allow_live=True)
    assert p3.paged == ()  # a chronic failure paged once


def test_a_5xx_then_a_404_clears_the_flag(db, tmp_path, monkeypatch):
    _switch(monkeypatch, False)
    _index(tmp_path, TURNS)
    sid = _sec(db, "TRN", TURNS)
    docs: list[dict] = []

    r1, _ = _night(db, tmp_path, {f"/companyfacts/CIK{TURNS}": _503("x")}, [("TRN", sid)])
    docs.insert(0, _artifact([r1], ff.assess([r1], docs, allow_live=True), START))
    assert set(ff.last_failures(docs)) == {sid}

    r2, _ = _night(db, tmp_path, {}, [("TRN", sid)])  # now data.sec.gov answers 404
    p2 = ff.assess([r2], docs, allow_live=True)
    assert p2.absent == (str(sid),) and p2.paged == ()
    docs.insert(0, _artifact([r2], p2, START + timedelta(days=1)))
    assert ff.last_failures(docs) == {}


def test_a_successor_whose_predecessor_404d_is_still_read_and_refreshed(db, tmp_path, monkeypatch):
    """The predecessor (a security of its own, read first) 404s: it has no companyfacts. The successor read with it
    is NOT short-cut by the pass memo: its own read runs, the predecessor adds nothing, and it is refreshed.
    """
    _switch(monkeypatch, False)
    _index(tmp_path, PRED, SUCC)
    pred = _sec(db, "PRD", PRED)
    succ = _sec(db, "SUC", SUCC)
    _link(db, succ, PRED, SUCC)
    quarter = ("2026-01-01", "2026-03-31", 100.0, "2026-05-01", "0001990205-26-000001")
    answers = {f"/companyfacts/CIK{SUCC}": _facts(SUCC, quarter)}  # PRED: anything else answers 404
    before = _fact_rows(db)
    res, net = _night(db, tmp_path, answers, [("PRD", pred), ("SUC", succ)])
    by = {f.security_id: f for f in res.fundamentals}
    assert by[pred].absent and by[pred].error
    assert by[succ].error is None and by[succ].appended == 1 and not by[succ].absent
    assert _fact_rows(db) == before + 1
    assert (
        net.companyfacts(PRED) and len(net.companyfacts(PRED)) == 1
    )  # the predecessor was asked once
    page = ff.assess([res], [], allow_live=True)
    assert page.failures == () and page.absent == (str(pred),) and page.clean == (str(succ),)


def test_the_admin_row_counts_new_and_known(db, tmp_path, monkeypatch):
    from app.routers.admin import _admin_run_out

    _switch(monkeypatch, False)
    _index(tmp_path, FLAKY)
    sid = _sec(db, "FLK", FLAKY)
    answers = {f"/companyfacts/CIK{FLAKY}": _503("x")}
    docs: list[dict] = []
    r1, _ = _night(db, tmp_path, answers, [("FLK", sid)])
    docs.insert(0, _artifact([r1], ff.assess([r1], docs, allow_live=True), START))
    row1 = _admin_run_out(docs[0]).fundamentals_refresh
    assert row1 is not None and (row1.new, row1.known) == (1, 0)
    assert _admin_run_out(docs[0]).healthy is True  # the first night's blip paged nothing
    r2, _ = _night(db, tmp_path, answers, [("FLK", sid)])
    docs.insert(
        0, _artifact([r2], ff.assess([r2], docs, allow_live=True), START + timedelta(days=1))
    )
    out = _admin_run_out(docs[0])
    assert (out.fundamentals_refresh.new, out.fundamentals_refresh.known) == (0, 1)
    # the night it paged is not a green row: the page item is a problems line with the benign marker
    assert out.healthy is False
    assert any("two passes running: FLK" in p and "not an error" in p for p in out.problems)


def _chained(outer: Exception, cik: str) -> Exception:
    """``outer`` raised from data.sec.gov's 404 (``raise outer from http_404``)."""
    req = httpx.Request("GET", f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json")
    outer.__cause__ = httpx.HTTPStatusError(
        "404 Not Found", request=req, response=httpx.Response(404, request=req)
    )
    return outer


def test_a_404_cause_counts_only_when_the_raised_error_has_no_response_of_its_own(
    db, tmp_path, monkeypatch
):
    """Through the real step: a plain error raised from a 404 (no response of its own) is a 404, absent; a 5xx
    raised from a 404 carries its own response and is a failure."""
    _switch(monkeypatch, False)
    _index(tmp_path, NOFACTS, FLAKY)
    wrapped = _sec(db, "WRP", NOFACTS)
    fivexx = _sec(db, "FVX", FLAKY)
    answers = {
        f"/companyfacts/CIK{NOFACTS}": _chained(RuntimeError("read failed"), NOFACTS),
        f"/companyfacts/CIK{FLAKY}": _chained(_503("x"), FLAKY),
    }
    res, _ = _night(db, tmp_path, answers, [("WRP", wrapped), ("FVX", fivexx)])
    by = {f.security_id: f for f in res.fundamentals}
    assert by[wrapped].error and by[wrapped].absent
    assert by[fivexx].error and not by[fivexx].absent
    page = ff.assess([res], [], allow_live=True)
    assert page.absent == (str(wrapped),)
    assert [f["security_id"] for f in page.failures] == [str(fivexx)]
