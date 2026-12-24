"""The edges that report a filing read in part: the nightly's tally, a company's first load and the split jobs."""

from __future__ import annotations

import uuid
from datetime import date

import pytest

from db.session import DEFAULT_TENANT_ID
from pipeline import backfill_splits as bf
from pipeline import detect_splits as ds
from pipeline import ingest_thesis as IT
from pipeline import onboarding
from securities import master
from skips.kinds import FORM4_ROWS_UNDATED, SPLIT_PART_UNREAD
from skips.tally import SkipTally
from tests.pipeline.test_ingest_thesis import _XML, _FakeClient, _patch

_ACC = "0000000000-26-000001"


class _Undated(_FakeClient):
    """The sample Form 4 with its buy's transaction date blank."""

    def get_text(self, url: str, cache_key: str) -> str:
        return _XML.replace("<value>2026-06-01</value>", "<value></value>")


@pytest.fixture
def undated(monkeypatch):
    _patch(monkeypatch, accessions=(_ACC,), bar_dates=(date(2026, 6, 15),))


def test_the_form4_leg_reports_a_stored_filings_undated_trade_once(db, security_id, undated):
    sec = master.get(db, security_id)
    for reported in ([(FORM4_ROWS_UNDATED, _ACC, "4")], []):  # stored: not read a second time
        tally = SkipTally()
        IT._form4_leg(
            db,
            _Undated(),
            sec,
            tenant_id=DEFAULT_TENANT_ID,
            skips=tally.reporter(security_id=security_id, ticker=None),
        )
        db.commit()
        assert [(s.kind, s.accession, s.form) for s in tally] == reported
    with db.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM fact_insider_txn")
        assert cur.fetchone()["n"] == 1


def test_a_first_load_puts_the_undated_trade_on_the_issue_log(
    db, security_id, undated, ops_issue_sink
):
    n = onboarding._run_leg(
        db,
        "form4",
        master.get(db, security_id),
        tenant_id=DEFAULT_TENANT_ID,
        client=_Undated(),
        source=None,  # type: ignore[arg-type]
    )
    assert n == 1
    (rep,) = ops_issue_sink.reports
    assert (rep.kind, str(rep.security_id)) == (FORM4_ROWS_UNDATED, str(security_id))
    assert rep.message == f"4 {_ACC}: 1 trade left out: no transaction date"


_SUBMISSION = (
    "<DOCUMENT>\n<TYPE>8-K\n<FILENAME>a.htm\n<TEXT>\n<p>On June 1, 2026 the Company effected a 1-for-10 reverse "
    "stock split. In 2026 the Company terminated its ADR program.</p>\n</TEXT>\n</DOCUMENT>\n"
    "<DOCUMENT>\n<TYPE>EX-99.1\n<FILENAME>b.htm\n<TEXT>\n<html></html>\n</TEXT>\n</DOCUMENT>\n"
)


class _Edgar:
    def get_text(self, url: str, cache_key: str, **_: object) -> str:
        return _SUBMISSION


def _member() -> bf.Member:
    return bf.Member(
        tenant_id=DEFAULT_TENANT_ID,
        security_id=uuid.uuid4(),
        ticker="AAA",
        price_symbol=None,
        cik="0000000001",
        former_tickers=(),
    )


def _ref() -> bf.FilingRef:
    return bf.FilingRef(_ACC, "8-K", date(2026, 6, 2), ("8.01",))


def test_the_split_reader_names_a_filing_read_in_part_and_a_kept_reading_reports_nothing(tmp_path):
    m, refs = _member(), {_ACC: _ref()}
    first = bf.SecReader(_Edgar(), memo_dir=tmp_path)  # type: ignore[arg-type]
    read = first.read(m, refs)
    (s,) = first.skips.rows()
    assert (s.kind, s.accession, s.form, s.security_id) == (
        SPLIT_PART_UNREAD,
        _ACC,
        "8-K",
        m.security_id,
    )
    assert s.reason == "a document with no text"
    again = bf.SecReader(_Edgar(), memo_dir=tmp_path)  # type: ignore[arg-type]
    assert again.read(m, refs) == read and len(again.skips) == 0
    (adr,) = again.adr_readings(m, refs)
    assert adr.terminations == ()
    assert [s.reason for s in again.skips] == ["an ADR program ending whose date could not be read"]


@pytest.mark.parametrize("apply", [True, False])
def test_the_split_check_reports_when_it_applies_even_when_it_raises(
    monkeypatch, ops_issue_sink, apply
):
    m = _member()

    def read_then_fail(conn, reader, member, rows, **_):
        reader.read(member, {_ACC: _ref()})
        raise RuntimeError("check failed")

    monkeypatch.setattr(ds, "detect_security", read_then_fail)
    monkeypatch.setattr(ds, "_memo_dir", lambda client: None)
    monkeypatch.setattr(ds.split_repo, "latest_versions", lambda conn, **kw: [])
    det = ds.SplitDetector(asof=date(2026, 6, 3), polygon_rows=[], polygon_status="on", apply=apply)
    det._former = {}
    sec = ds._MasterRow(m.security_id, m.ticker, None, m.cik)
    with pytest.raises(RuntimeError):
        det.check(None, _Edgar(), sec, tenant_id=m.tenant_id)  # type: ignore[arg-type]
    assert [s.accession for s in det.left_out] == [_ACC]
    assert [r.kind for r in ops_issue_sink.reports] == ([SPLIT_PART_UNREAD] if apply else [])
