"""A step that failed, or left a company out, while the pass carried on: on the run record and on Admin."""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone

import psycopg
import pytest

import pipeline.ingest_thesis as IT
from db.session import DEFAULT_TENANT_ID
from domain.enums import InstrumentKind
from domain.security import Security
from ingest import CacheMiss
from ingest.edgar.dailyindex import IndexFiling
from ingest.funds.polygon import PolygonFundSource, PolygonUnreadable
from ingest.funds.source import FIRST_SOURCE_FAILED, IssuerFirstFundSource
from pipeline import cron_run_log, daily, skip_list
from pipeline.failed_steps import (
    AMENDMENT_SCAN,
    AMENDMENT_SWEEP,
    CATCH_UP_READ,
    HOLD_SCAN,
    JUMP_SCAN,
    MASSIVE_REFERENCE,
    SPLIT_CALLOFFS,
    SPLIT_LIST,
    failed_steps,
)
from pipeline.ingest_skips import diff_skips
from pipeline.insider_amendment_scan import AmendmentScan, SweepOutcome, run_amendment_scan
from pipeline.insider_hold_scan import HoldScan, run_hold_scan
from pipeline.nightly_issues import asof_of
from radar import spac
from skips.kinds import FILING_LIST_UNREAD, SPAC_ITEMS_UNREAD
from skips.tally import SkipTally


def _doc(asof: str, polygon: str = "on", called_off_error: str | None = None, **over) -> dict:
    return {
        "asof": asof,
        "split_detect": {
            "evaluated": True,
            "polygon": polygon,
            "called_off_evaluated": called_off_error is None,
            "called_off_error": called_off_error,
        },
        **over,
    }


def test_a_failed_split_source_stands_with_its_passes_and_clears_on_a_clean_pass():
    bad = [
        _doc("2026-11-06", "failed: HTTP 503", "RuntimeError: x"),
        {"asof": "2026-11-05"},  # an older format says nothing of the step
        _doc("2026-11-04", "failed: HTTP 500"),
        _doc("2026-11-03"),
        _doc("2026-11-02", "failed: HTTP 500"),
    ]
    got = {s.step: s for s in failed_steps(bad, asof_of)}
    assert set(got) == {SPLIT_LIST, SPLIT_CALLOFFS}
    s = got[SPLIT_LIST]
    assert (s.detail, s.passes, s.since) == ("HTTP 503", 2, date(2026, 11, 4))
    c = got[SPLIT_CALLOFFS]
    assert (c.detail, c.passes, c.since) == ("RuntimeError: x", 1, date(2026, 11, 6))
    assert failed_steps([_doc("2026-11-07"), *bad], asof_of) == []


def _refused():
    raise psycopg.OperationalError("refused")


def _record(night: int, **over) -> dict:
    """A pass's run record, from the real payload builder, as Admin reads it back."""
    at = datetime(2026, 11, night, 3, 30, tzinfo=timezone.utc)
    scans = {"amendments": AmendmentScan(evaluated=True), "holds": HoldScan(evaluated=True)}
    return json.loads(
        json.dumps(
            cron_run_log.build_run_payload(
                [],
                asof=date(2026, 11, night),
                allow_live=True,
                started_at=at,
                finished_at=at,
                **{**scans, **over},
            )
        )
    )


def test_the_insider_scans_faults_are_read_off_their_own_blocks():
    none = {"allow_live": True, "connect": _refused, "previous": lambda: None, "clock": lambda: 0.0}
    bad = _record(
        6,
        amendments=run_amendment_scan(**none, sweep=SweepOutcome(error="KeyError: 'x'", ran=True)),
        holds=run_hold_scan(**none),
    )
    got = {s.step: s for s in failed_steps([bad, _record(5)], asof_of)}
    assert {k: (s.detail, s.passes) for k, s in got.items()} == {
        AMENDMENT_SWEEP: ("KeyError", 1),
        AMENDMENT_SCAN: ("OperationalError", 1),
        HOLD_SCAN: ("OperationalError", 1),
    }
    # the stored blocks keep the whole text
    assert bad["insider_holds"]["error"] == "OperationalError: refused"
    assert bad["insider_amendments"]["sweep_error"] == "KeyError: 'x'"
    assert failed_steps([_record(7), bad], asof_of) == []
    # the sweep ran clean on a night whose scan failed: only the scan still stands
    scan_only = _record(7, amendments=run_amendment_scan(**none, sweep=SweepOutcome(ran=True)))
    (still,) = failed_steps([scan_only, bad], asof_of)
    assert (still.step, still.passes) == (AMENDMENT_SCAN, 2)


def test_the_noted_scans_stand_until_a_pass_without_the_note():
    noted = {JUMP_SCAN: "OperationalError", MASSIVE_REFERENCE: "MassiveReferenceError"}
    bad = [_record(6, failed_steps=noted), _record(5, failed_steps=noted), _record(4)]
    got = {s.step: (s.detail, s.passes, s.since) for s in failed_steps(bad, asof_of)}
    assert got == {k: (v, 2, date(2026, 11, 5)) for k, v in noted.items()}
    assert failed_steps([_record(7), *bad], asof_of) == []


@pytest.mark.parametrize(
    ("status", "detail"),
    [
        ("on (2 unreadable row(s) skipped)", "2 unreadable row(s) skipped"),
        ("off (no MASSIVE_API_KEY)", None),
        ("on", None),
    ],
)
def test_a_partial_split_list_is_shown_and_a_source_turned_off_is_not(status, detail):
    got = failed_steps([_doc("2026-11-06", status)], asof_of)
    assert [s.detail for s in got] == ([detail] if detail else [])


@pytest.mark.parametrize(
    "block", ["x", None, {"evaluated": True}, {"evaluated": True, "polygon": 3}]
)
def test_a_damaged_block_never_raises(block):
    doc = {"split_detect": block, "failed_steps": block}
    assert (
        failed_steps([{**doc, "insider_amendments": block, "insider_holds": block}], asof_of) == []
    )


def test_a_catch_up_that_could_not_read_the_recorded_theses_says_so(monkeypatch):
    class _Conn:
        def rollback(self):
            pass

    def boom(*a, **k):
        raise psycopg.OperationalError("connection\nlost")

    monkeypatch.setattr(daily, "read_on_time_theses", boom)
    noted: dict[str, str] = {}
    assert daily._catch_up_skip_set(_Conn(), date(2026, 11, 6), noted) == {}
    assert noted == {CATCH_UP_READ: "OperationalError: connection lost"}
    at = datetime(2026, 11, 7, 3, 30, tzinfo=timezone.utc)
    payload = cron_run_log.build_run_payload(
        [],
        asof=date(2026, 11, 6),
        allow_live=True,
        started_at=at,
        finished_at=at + timedelta(minutes=1),
        catch_up=True,
        failed_steps=noted,
    )
    (step,) = failed_steps([json.loads(json.dumps(payload))], asof_of)
    assert (step.step, step.passes) == (CATCH_UP_READ, 1)


def test_a_company_whose_filing_list_cannot_be_read_is_a_row_on_the_run(monkeypatch):
    def boom(client, cik):
        raise RuntimeError("HTTP 500")

    monkeypatch.setattr(IT, "fetch_submissions", boom)
    monkeypatch.setattr(IT.sec_tickers, "cached_tickers_for_cik", lambda cik: None)
    sec = Security(
        id="00000000-0000-0000-0000-0000000000aa",
        tenant_id=DEFAULT_TENANT_ID,
        ticker="AAA",
        cik="0000000009",
        instrument_kind=InstrumentKind.EQUITY,
    )
    tally = SkipTally()
    assert IT._stop_facts(object(), sec, tally) == IT._StopFacts()
    (row,) = tally.rows()
    assert (row.kind, row.ticker, row.reason) == (
        FILING_LIST_UNREAD,
        "AAA",
        "RuntimeError: HTTP 500",
    )
    doc = diff_skips(tally.rows(), None, evaluated=True).payload()
    doc.update(mode="live", status="finished")
    (line,) = skip_list.new_loss_lines([doc])
    assert (line.spec.key, line.new) == (FILING_LIST_UNREAD, 1)
    (shown,) = skip_list.to_rows(
        skip_list.kind_rows(doc, FILING_LIST_UNREAD), {str(sec.id): sec.cik}
    )
    assert (shown.ticker, shown.cik, shown.new) == ("AAA", "0000000009", True)


def test_every_8k_of_a_spac_whose_filing_list_failed_is_reported_once_each(monkeypatch):
    calls: list[str] = []

    def boom(client, cik):
        calls.append(cik)
        raise RuntimeError("HTTP 500")

    monkeypatch.setattr(spac, "fetch_submissions", boom)
    filings = [
        IndexFiling("7", "AAA Acquisition Corp", "8-K", date(2026, 11, 5), f"edgar/data/7/{n}.txt")
        for n in ("0000000007-26-000001", "0000000007-26-000002")
    ]
    memo: dict = {}
    tally = SkipTally()
    assert [spac._items_for(object(), f, memo, tally) for f in filings] == [None, None]
    assert calls == ["0000000007"]  # still one read a company
    rows = tally.rows()
    assert [(r.kind, r.accession, r.cik) for r in rows] == [
        (SPAC_ITEMS_UNREAD, f.accession, "0000000007") for f in filings
    ]
    assert rows[0].reason.endswith("could not be read: RuntimeError: HTTP 500")


def test_an_8k_not_listed_yet_is_no_failure():
    f = IndexFiling("7", "AAA Acquisition Corp", "8-K", date(2026, 11, 5), "edgar/data/7/a.txt")
    tally = SkipTally()
    memo = {"0000000007": {"cik": "7", "filings": {"recent": {}}}}
    assert spac._items_for(object(), f, memo, tally) is None and len(tally) == 0


class _Source:
    def __init__(self, result=None, error=None, name="scraper"):
        self.result, self.error, self.name = result, error, name

    def get_snapshot(self, ticker, *, allow_live=False, force_refresh=False):
        if self.error is not None:
            raise self.error
        return self.result


_SNAP = {"d": date(2026, 11, 5), "shares_out": 1.0, "source": "s", "source_ref": "u"}


def test_a_backup_share_count_carries_why_the_first_source_failed():
    broken = _Source(error=PolygonUnreadable("not JSON"), name="polygon")
    snap = IssuerFirstFundSource(broken, _Source(_SNAP)).get_snapshot("AAA")
    assert snap == {**_SNAP, FIRST_SOURCE_FAILED: "Massive.com: not JSON"}
    # a fund the first source does not cover, and a cache-only miss, are no failure
    for first in (_Source(), _Source(error=CacheMiss("x"))):
        assert IssuerFirstFundSource(first, _Source(_SNAP)).get_snapshot("AAA") == _SNAP


def test_an_unreadable_answer_raises_for_the_nightly_and_is_no_sample_for_the_backfill(tmp_path):
    d = date(2026, 11, 5)
    (tmp_path / f"AAA.polygon.{d}.json").write_text("<html>", encoding="utf-8")
    src = PolygonFundSource(api_key="k", cache_dir=tmp_path)
    assert src.get_snapshot_at("AAA", d) is None
    with pytest.raises(PolygonUnreadable):
        src._snapshot("AAA", d, allow_live=False, force_refresh=False)


def test_the_writer_keeps_the_failed_steps(tmp_path):
    at = datetime(2026, 11, 7, 3, 30, tzinfo=timezone.utc)
    path = cron_run_log.write_cron_run_log(
        [],
        asof=date(2026, 11, 6),
        allow_live=True,
        started_at=at,
        finished_at=at,
        base_dir=tmp_path,
        failed_steps={CATCH_UP_READ: "x"},
    )
    assert json.loads(path.read_text(encoding="utf-8"))["failed_steps"] == {CATCH_UP_READ: "x"}
