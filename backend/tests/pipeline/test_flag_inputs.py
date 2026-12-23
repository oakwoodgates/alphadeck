"""The nightly check of the data flags' inputs (``pipeline/flag_inputs.py``): what it finds on a real database and a
temporary EDGAR cache, what counts as new, and the reader Admin uses. A synthetic company under a fictional CIK.
"""

from __future__ import annotations

import json
import uuid
from datetime import date, datetime, timezone

import pytest

from db.session import DEFAULT_TENANT_ID, connect
from pipeline import cron_run_log, fundamentals_lag
from pipeline import data_flags as df
from pipeline import flag_inputs as leg
from skips.kinds import FLAG_FUNDAMENTALS_UNREAD, FLAG_RUN_RECORD_UNREAD
from skips.tally import UnreadInput

CIK = "0001990051"
ASOF = date(2099, 1, 2)
STARTED = datetime(2099, 1, 3, 3, 30, tzinfo=timezone.utc)


@pytest.fixture
def homes(tmp_path, monkeypatch):
    runs, edgar = tmp_path / "runs", tmp_path / "edgar"
    for d in (runs, edgar / "submissions", edgar / "companyfacts"):
        d.mkdir(parents=True)
    monkeypatch.setattr(cron_run_log, "_DEFAULT_CRON_RUNS", runs)
    monkeypatch.setattr(fundamentals_lag, "DEFAULT_EDGAR_CACHE", edgar)
    monkeypatch.setattr(df, "DEFAULT_REPAIRS_DIR", tmp_path / "repairs")
    return runs, edgar


def _card(db, *, archived: bool = False, cik: str = CIK) -> uuid.UUID:
    tid, sid = uuid.uuid4(), uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO thesis (id, tenant_id, name, narrative, archived_at) VALUES (%s, %s, 't', 'n', %s)",
            (tid, DEFAULT_TENANT_ID, STARTED if archived else None),
        )
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, cik, valid_from) "
            "VALUES (%s, %s, 'AAA', %s, '2020-01-01')",
            (sid, DEFAULT_TENANT_ID, cik),
        )
        cur.execute(
            "INSERT INTO basket_member (id, tenant_id, thesis_id, ordinal, ticker, role, security_id) "
            "VALUES (%s, %s, %s, 0, 'AAA', '-', %s)",
            (uuid.uuid4(), DEFAULT_TENANT_ID, tid, sid),
        )
    db.commit()
    return sid


def _run(started=STARTED):
    return leg.run(live=True, connect=connect, asof=ASOF, started_at=started)


def test_the_check_finds_a_company_whose_filing_list_is_missing_and_new_means_new(db, homes):
    runs, _ = homes
    sid = _card(db)
    _card(db, archived=True, cik="0001990052")
    block = _run()
    assert (block["evaluated"], block["error"]) == (True, None)
    (row,) = leg.FlagInputCheck("x", block).rows(FLAG_FUNDAMENTALS_UNREAD)
    assert (row["security_id"], row["new"]) == (str(sid), True)
    assert row["source"] == f"submissions/CIK{CIK}.json"
    assert "missing" in row["reason"]
    assert leg.report_line(block).startswith("data flag inputs: 1 could not be read, 1 new")

    # the next pass finds it standing
    doc = {
        "status": "finished",
        "mode": "live",
        "asof": str(ASOF),
        "started_at": STARTED.isoformat(),
    }
    (runs / "20990103T033000Z.json").write_text(json.dumps({**doc, leg.BLOCK_KEY: block}), "utf-8")
    again = _run(STARTED.replace(day=4))
    assert [k_n[1:] for k_n in leg.FlagInputCheck("x", again).lines()] == [(1, 0)]


def test_every_input_read_is_no_row(db, homes):
    _, edgar = homes
    _card(db)
    (edgar / "submissions" / f"CIK{CIK}.json").write_text('{"filings": {"recent": {}}}', "utf-8")
    block = _run()
    assert leg.FlagInputCheck("x", block).lines() == []
    assert leg.report_line(block) == "data flag inputs: all read"


def test_a_failed_check_is_an_error_and_a_no_live_pass_opens_nothing(homes):
    def _down():
        raise RuntimeError("database down")

    failed = leg.run(live=True, connect=_down, asof=ASOF, started_at=STARTED)
    assert (failed["evaluated"], failed["error"]) == (False, "RuntimeError: database down")
    assert leg.report_line(failed).startswith("WARNING")
    quiet = leg.run(live=False, connect=_down, asof=ASOF, started_at=STARTED)
    assert quiet == {"evaluated": False, "error": None}


def test_the_reader_serves_the_newest_good_check_and_says_a_newer_one_failed():
    good = leg.build_block([UnreadInput(FLAG_RUN_RECORD_UNREAD, "a.json", "why")], None)
    bad = {"evaluated": False, "error": "RuntimeError: x"}
    docs = [
        {"status": "running", "asof": "2099-01-05"},
        {"status": "finished", "asof": "2099-01-04", leg.BLOCK_KEY: bad},
        {"status": "finished", "asof": "2099-01-03", leg.BLOCK_KEY: good},
    ]
    got = leg.latest(docs)
    assert (got.asof, got.error) == ("2099-01-03", "RuntimeError: x")
    assert [(k.key, n, new) for k, n, new in got.lines()] == [(FLAG_RUN_RECORD_UNREAD, 1, 1)]
    assert leg.latest(docs[:1]) is None
