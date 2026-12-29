"""``pipeline.vendor_share_filing_search`` — the vendor filing search, DB-backed. COUNT THE TABLE.

No network: EDGAR full-text search is a fake of the client seam (``tests/vendor_filing_fixtures.py``) answering
bodies in the service's own shape, and the vendor is the sweep tests' fake. The companies are direct-input
contracts: each has a count shown (or a waiting candidate) and a stored Massive.com reading that agrees or differs
by a stated amount. Covered here: the unit itself, the sweep's ``--filings-only`` and the end of its ``--apply``
run, and the nightly read.
"""

from __future__ import annotations

import io
import uuid
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

from db.session import connect
from domain.scopes import DATA_TENANT_ID
from ingest import CacheMiss
from ingest.edgar.client import RECURRING_CACHE_TTL_S
from ingest.massive_reference import ShareOverview, TickerOverview
from pipeline import vendor_share_check as vsc
from pipeline import vendor_share_evidence as vse
from pipeline import vendor_share_filing_search as fs
from repositories import vendor_share_repo
from tests.pipeline.test_vendor_share_check import _candidate, _shares, _Vendor
from tests.vendor_filing_fixtures import ERROR_BODY, FakeEdgar, body, hit

TABLES = (
    "vendor_share_filing_search",
    "vendor_share_reading",
    "fact_shares_outstanding",
    "extraction_candidate",
    "platform_value_decision",
)
# ticker: (CIK, count shown, candidate, Massive.com's count)
COMPANIES: dict[str, tuple[str | None, int | None, int | None, int]] = {
    "QCAN": (
        "11",
        None,
        30_000_000,
        20_000_000,
    ),  # in the steward's queue; the candidate differs by 50%
    "BIG": ("12345", 50_000_000, None, 45_278_499),  # the count shown is 10.43% higher
    "MID": ("0000320193", 104_000_000, None, 100_000_000),  # 4% higher
    "AGR": ("5", 1_485_308_829, None, 1_485_308_829),  # agrees: never searched
    "SML": ("6", 60_000, None, 50_000),  # differs by 20%, but the count is under 100,000
    "NOC": (None, 80_000_000, None, 70_000_000),  # differs by 14.29%; the master has no CIK
}
ASKED = ["20,000,000", "45,278,499", "100,000,000"]  # the queue first, then the largest gap
BIG_HIT = hit("0000012345-26-000123", "ex99-1.htm", "6-K", "2026-09-16")
ANSWERS = {
    "45,278,499": body(BIG_HIT, hit("0000012345-26-000050", "f20f.htm", "20-F", "2026-03-30"))
}


def _company(db, ticker: str, cik: str | None) -> uuid.UUID:
    sid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, cik, valid_from) "
            "VALUES (%s, %s, %s, %s, %s)",
            (sid, DATA_TENANT_ID, ticker, cik, date(2025, 1, 1)),
        )
    return sid


def _counts(db) -> dict[str, int]:
    db.rollback()
    out = {}
    with db.cursor() as cur:
        for table in TABLES:
            cur.execute(f"SELECT count(*) AS n FROM {table}")  # noqa: S608 — fixed names
            out[table] = cur.fetchone()["n"]
    db.rollback()
    return out


def _searches(db) -> int:
    return _counts(db)["vendor_share_filing_search"]


def _stored(db, ids) -> dict[str, dict]:
    """Each company's ONE stored search, by ticker (a company with none is absent)."""
    db.rollback()
    rows = vendor_share_repo.filing_searches(db, ids.values())
    db.rollback()
    by_id = {sid: t for t, sid in ids.items()}
    assert all(len(v) == 1 for v in rows.values())
    return {by_id[sid]: v[0] for sid, v in rows.items()}


def _seed(db, today: date, *, readings: bool = True) -> dict[str, uuid.UUID]:
    counted = today - timedelta(days=60)
    ids = {}
    for ticker, (cik, shown, candidate, vendor) in COMPANIES.items():
        sid = ids[ticker] = _company(db, ticker, cik)
        if shown is not None:
            _shares(db, sid, shown, counted)
        if candidate is not None:
            _candidate(db, sid, candidate, counted)
        if readings:
            assert vendor_share_repo.append_reading(
                db,
                security_id=sid,
                symbol=ticker,
                read_on=today - timedelta(days=1),
                listed=True,
                type="CS",
                active=True,
                weighted_shares=vendor,
            )
    db.commit()
    return ids


@pytest.fixture
def cap(monkeypatch):
    """The unit's Settings for the test: the cap of requests a run."""

    def set_cap(n: int) -> None:
        monkeypatch.setattr(
            fs, "get_settings", lambda: SimpleNamespace(vendor_share_filing_search_max_names=n)
        )

    set_cap(150)
    return set_cap


@pytest.fixture
def world(db, pinned_today, cap):
    """The six companies, each with a stored reading of yesterday. Returns (ids by ticker, today)."""
    return _seed(db, pinned_today), pinned_today


def _compared(db, today: date) -> list[vsc.Company]:
    companies = vsc.covered(db, today)
    db.rollback()
    vsc.compare_all(companies, day=today, threshold_pct=1.0)
    return companies


def _run(db, today: date, edgar: FakeEdgar, *, apply: bool = True, **kw) -> fs.FilingSearchRun:
    run = fs.run_filing_search(
        db, _compared(db, today), apply=apply, client_factory=lambda: edgar, **kw
    )
    db.rollback()
    return run


# --- what is searched, and what is stored ----------------------------------------------------------------------


def test_it_searches_each_differing_count_once_and_stores_found_not_found_and_not_searched(
    db, world
):
    ids, today = world
    before = _counts(db)
    edgar = FakeEdgar(ANSWERS)
    run = _run(db, today, edgar)
    # the vendor's own number, with commas, in the company's own CIK; the queue first, then the largest gap
    assert [(p, cik) for p, cik, _u, _k in edgar.asked] == [
        ("20,000,000", "0000000011"),
        ("45,278,499", "0000012345"),
        ("100,000,000", "0000320193"),
    ]
    assert (run.status, run.error, run.failed, run.stopped) == (fs.STATUS_ON, None, None, None)
    assert (run.differ, run.owed, run.stored, run.deferred) == (5, 5, 5, 0)
    assert (run.found, run.not_found) == (("BIG",), ("QCAN", "MID"))
    assert run.not_searched == ("SML", "NOC") and run.failures == ()
    after = _counts(db)
    assert after["vendor_share_filing_search"] == 5
    assert {k: v for k, v in after.items() if k != "vendor_share_filing_search"} == {
        k: v for k, v in before.items() if k != "vendor_share_filing_search"
    }  # evidence only: no value, candidate, decision or reading was written
    got = _stored(db, ids)
    assert set(got) == {"QCAN", "BIG", "MID", "SML", "NOC"}  # AGR agrees: never searched
    big = got["BIG"]
    assert (big["status"], big["searched_text"], big["searched_count"], big["cik"]) == (
        "found",
        "45,278,499",
        Decimal(45_278_499),
        "0000012345",
    )
    assert (big["total_hits"], big["reason"]) == (2, None)
    assert big["hits"] == [
        {
            "accession": "0000012345-26-000123",
            "document": "ex99-1.htm",
            "form": "6-K",
            "filed": "2026-09-16",
        },
        {
            "accession": "0000012345-26-000050",
            "document": "f20f.htm",
            "form": "20-F",
            "filed": "2026-03-30",
        },
    ]
    for t in ("QCAN", "MID"):
        assert (got[t]["status"], got[t]["total_hits"], got[t]["hits"]) == ("not_found", 0, [])
    assert (got["SML"]["status"], got["SML"]["reason"], got["SML"]["total_hits"]) == (
        "not_searched",
        "the count is under 100,000, too short to be distinctive",
        None,
    )
    assert (got["NOC"]["status"], got["NOC"]["reason"], got["NOC"]["cik"]) == (
        "not_searched",
        "the company has no CIK on the security master",
        None,
    )
    assert fs.MIN_SEARCHED_COUNT == 100_000


def test_a_second_run_asks_nothing_and_adds_no_row(db, world):
    """Idempotency by COUNTING the table: found, not_found and not_searched are all final for their count."""
    ids, today = world
    _run(db, today, FakeEdgar(ANSWERS))
    n = _searches(db)
    assert n == 5
    edgar = FakeEdgar(ANSWERS)
    again = _run(db, today, edgar)
    assert edgar.asked == []
    assert _searches(db) == n  # the TABLE, not the read
    assert (again.differ, again.owed, again.stored, again.searched) == (5, 0, 0, 0)
    assert fs.words(again) is None and fs.report_lines(again) == []


def test_a_changed_vendor_count_is_searched_again_and_the_old_answer_stays(db, world):
    ids, today = world
    _run(db, today, FakeEdgar(ANSWERS))
    assert vendor_share_repo.append_reading(
        db, security_id=ids["BIG"], symbol="BIG", read_on=today, listed=True, weighted_shares=46_000_001
    )  # fmt: skip
    db.commit()
    edgar = FakeEdgar()
    run = _run(db, today, edgar)
    assert edgar.phrases == ["46,000,001"]
    assert (run.owed, run.not_found, run.stored) == (1, ("BIG",), 1)
    assert _searches(db) == 6
    db.rollback()
    rows = vendor_share_repo.filing_searches(db, [ids["BIG"]])[ids["BIG"]]
    db.rollback()
    assert [(r["searched_text"], r["status"]) for r in rows] == [
        ("45,278,499", "found"),
        ("46,000,001", "not_found"),
    ]


# --- a failed search ------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "fault",
    [RuntimeError("HTTP 500 for efts"), ERROR_BODY, {"hits": {"hits": []}}],
    ids=["the network", "an error reply", "no total"],
)
def test_a_failed_search_stores_nothing_is_never_not_found_and_is_asked_again(db, world, fault):
    ids, today = world
    first = _run(db, today, FakeEdgar({**ANSWERS, "45,278,499": fault}))
    assert first.failures == ("BIG",) and first.failed is None
    assert (first.found, first.not_found) == ((), ("QCAN", "MID"))  # the run went on
    assert "BIG" not in _stored(db, ids) and _searches(db) == 4
    assert "1 search failed (nothing stored; asked again next run)" in fs.words(first)
    edgar = FakeEdgar(ANSWERS)
    second = _run(db, today, edgar)
    assert edgar.phrases == ["45,278,499"]  # only the one that failed
    assert second.found == ("BIG",) and _stored(db, ids)["BIG"]["status"] == "found"
    assert _searches(db) == 5


def test_three_failed_searches_in_a_row_stop_the_unit_and_keep_what_was_stored(db, world):
    ids, today = world
    extra = {}
    for n in range(3):
        sid = ids[f"X{n}"] = _company(db, f"X{n}", str(900 + n))
        _shares(db, sid, 9_000_000 + n, today - timedelta(days=60))
        vendor_share_repo.append_reading(
            db, security_id=sid, symbol=f"X{n}", read_on=today, listed=True, weighted_shares=8_000_000 + n
        )  # fmt: skip
        extra[f"{8_000_000 + n:,}"] = RuntimeError("down")
    db.commit()
    assert fs.MAX_FAILURES_IN_A_ROW == 3
    # by gap: SML, NOC (no request), X0..X2 (12.5%), BIG (10.43%), MID (4%); the queue's QCAN before them all
    edgar = FakeEdgar({**ANSWERS, **extra})
    run = _run(db, today, edgar)
    assert edgar.phrases == ["20,000,000", "8,000,000", "8,000,001", "8,000,002"]
    assert run.failures == ("X0", "X1", "X2")
    assert run.failed == "3 searches failed in a row (the last: RuntimeError: down)"
    assert (run.not_found, run.deferred) == (("QCAN",), 2)  # BIG and MID wait
    assert set(_stored(db, ids)) == {"QCAN", "SML", "NOC"}
    line = fs.report_lines(run)
    assert len(line) == 1 and "stopped: 3 searches failed in a row" in line[0]
    assert "2 wait for a later run" in line[0]


def test_a_failure_between_successes_does_not_stop_the_unit(db, world):
    ids, today = world
    run = _run(
        db,
        today,
        FakeEdgar({"20,000,000": RuntimeError("a"), "100,000,000": RuntimeError("b")}),
    )
    assert run.failures == ("QCAN", "MID") and run.failed is None and run.not_found == ("BIG",)


def test_a_cache_only_run_stores_nothing_for_a_search_not_in_the_cache(db, world):
    ids, today = world
    run = _run(db, today, FakeEdgar({**ANSWERS, "20,000,000": CacheMiss("not cached")}))
    assert run.not_cached == ("QCAN",) and run.failures == () and run.failed is None
    assert "QCAN" not in _stored(db, ids)


# --- the bounds -----------------------------------------------------------------------------------------------


def test_the_cap_bounds_the_requests_and_the_next_run_takes_the_rest(db, world, cap):
    ids, today = world
    cap(2)
    edgar = FakeEdgar(ANSWERS)
    first = _run(db, today, edgar)
    assert edgar.phrases == ASKED[:2]
    assert (first.cap, first.searched, first.deferred) == (2, 2, 1)
    assert first.not_searched == ("SML", "NOC")  # no request: not counted against the cap
    second = _run(db, today, edgar)
    assert edgar.phrases == ASKED and (second.searched, second.deferred) == (1, 0)
    assert _searches(db) == 5


def test_a_limit_lowers_the_cap(db, world):
    ids, today = world
    edgar = FakeEdgar(ANSWERS)
    run = _run(db, today, edgar, limit=1)
    assert edgar.phrases == ASKED[:1] and run.deferred == 2


def test_a_cap_of_zero_is_off(db, world, cap):
    ids, today = world
    cap(0)
    edgar = FakeEdgar(ANSWERS)
    run = _run(db, today, edgar)
    assert (run.status, run.note) == (
        fs.STATUS_OFF,
        "ALPHADECK_VENDOR_SHARE_FILING_SEARCH_MAX_NAMES=0",
    )
    assert edgar.asked == [] and _searches(db) == 0
    assert fs.report_lines(run) == []
    assert fs.summary_lines(run) == [
        "  filing search: off (ALPHADECK_VENDOR_SHARE_FILING_SEARCH_MAX_NAMES=0)"
    ]


def test_the_window_is_asked_before_every_request_and_stops_the_run(db, world):
    ids, today = world
    edgar = FakeEdgar(ANSWERS)
    answers = iter([None, "inside the nightly window"])
    run = _run(db, today, edgar, window=lambda: next(answers))
    assert edgar.phrases == ASKED[:1]
    assert (run.stopped, run.deferred) == ("inside the nightly window", 2)
    assert set(_stored(db, ids)) == {"QCAN", "SML", "NOC"}


def test_a_dry_run_makes_no_request_and_no_write_and_lists_what_it_would_search(db, world):
    ids, today = world
    before = _counts(db)
    built = []
    run = fs.run_filing_search(
        db,
        _compared(db, today),
        apply=False,
        client_factory=lambda: built.append(1) or FakeEdgar(),
    )
    assert built == []  # no client was even built
    assert _counts(db) == before
    assert run.would_search == (
        'QCAN "20,000,000" (CIK 0000000011)',
        'BIG "45,278,499" (CIK 0000012345)',
        'MID "100,000,000" (CIK 0000320193)',
    )
    assert (run.stored, run.searched, run.not_searched) == (0, 0, ("SML", "NOC"))
    assert fs.summary_lines(run)[0] == (
        "  filing search: 5 companies whose latest Massive.com count differs, 5 not searched yet · "
        "3 searches would be made (a dry run asks nothing); 2 not searched (a dry run stores nothing)"
    )


def test_the_units_own_fault_is_a_status_never_a_raise(db, world, monkeypatch):
    ids, today = world
    companies = _compared(db, today)

    def boom(*a, **k):
        raise RuntimeError("the store is gone")

    monkeypatch.setattr(fs.vendor_share_repo, "filing_searches", boom)
    run = fs.run_filing_search(db, companies, apply=True, client_factory=FakeEdgar)
    assert (run.status, run.error) == (fs.STATUS_FAILED, "RuntimeError: the store is gone")
    assert fs.report_lines(run) == [
        "Massive.com's numbers in SEC filings · FAILED — RuntimeError: the store is gone "
        "(no filing was searched)"
    ]
    assert _searches(db) == 0


# --- the pure rules -------------------------------------------------------------------------------------------


def test_the_searched_text_and_the_reasons_not_to_search():
    assert fs.searched_text(Decimal(45_278_499)) == "45,278,499"
    assert fs.searched_text(Decimal("45278499.0")) == "45,278,499"
    assert fs.searched_text(Decimal("45278499.5")) is None
    assert fs.not_searched_reason(Decimal(100_000), "7") is None  # the floor itself is searched
    assert fs.not_searched_reason(Decimal(99_999), "7") == fs.REASON_SMALL
    assert fs.not_searched_reason(Decimal("45278499.5"), "7") == fs.REASON_NOT_WHOLE
    for cik in (None, "", "abc", "0"):
        assert fs.not_searched_reason(Decimal(45_278_499), cik) == fs.REASON_NO_CIK


def test_only_a_company_whose_latest_reading_differs_is_owed(db, world):
    ids, today = world
    differ = fs.differing(_compared(db, today))
    assert [(o.label, o.in_queue, round(o.gap, 2)) for o in differ] == [
        ("QCAN", True, 50.0),
        ("SML", False, 20.0),
        ("NOC", False, 14.29),
        ("BIG", False, 10.43),
        ("MID", False, 4.0),
    ]
    assert fs.unsearched(differ, {}) == differ
    searched = {ids["BIG"]: [{"vendor": "massive", "searched_count": Decimal(45_278_499)}]}
    assert [o.label for o in fs.unsearched(differ, searched)] == ["QCAN", "SML", "NOC", "MID"]
    earlier = {ids["BIG"]: [{"vendor": "massive", "searched_count": Decimal(1)}]}
    assert fs.unsearched(differ, earlier) == differ  # a search of an earlier count does not count


# --- the sweep: --filings-only, and the end of an --apply run ---------------------------------------------------


@pytest.fixture
def cli(monkeypatch, tmp_path):
    """The sweep's seams for a CLI run: the window open, the failed-reads memory in tmp, a recorded EDGAR
    client. Returns the namespace the test fills (``edgar``, the vendor) and reads (``built``)."""
    box = SimpleNamespace(edgar=FakeEdgar(ANSWERS), built=[], csv=tmp_path / "out.csv")

    def client(**kw):
        box.built.append(kw)
        return box.edgar

    monkeypatch.setattr(vsc, "_inside_the_window", lambda: None)
    monkeypatch.setattr(vsc, "FAILED_READS_PATH", tmp_path / "memory" / "failed_reads.json")
    monkeypatch.setattr(vsc, "EdgarClient", client)
    return box


def _main(cli, *args: str) -> tuple[int, str]:
    out = io.StringIO()
    code = vsc.main([*args, "--csv", str(cli.csv)], out=out)
    return code, out.getvalue()


def _no_vendor(monkeypatch) -> None:
    def never():
        raise AssertionError("--filings-only read the vendor")

    monkeypatch.setattr(vsc, "default_reference_source", never)


def test_filings_only_dry_run_lists_the_searches_and_makes_no_request_and_no_write(
    db, world, cli, monkeypatch
):
    _no_vendor(monkeypatch)
    before = _counts(db)
    code, out = _main(cli, "--filings-only")
    assert code == 0
    assert "FILINGS ONLY · DRY-RUN (no vendor read, no SEC request, nothing stored)" in out
    assert cli.built == [] and cli.edgar.asked == []
    assert _counts(db) == before
    assert '    would search BIG "45,278,499" (CIK 0000012345)' in out
    assert "3 searches would be made (a dry run asks nothing)" in out
    assert not Path(cli.csv).exists()  # no vendor data, no CSV


def test_filings_only_apply_searches_the_stored_readings_and_reads_no_vendor(
    db, world, cli, monkeypatch
):
    ids, today = world
    _no_vendor(monkeypatch)
    before = _counts(db)
    code, out = _main(cli, "--filings-only", "--apply")
    assert code == 0 and "FILINGS ONLY · APPLY (no vendor read)" in out
    # the recurring lane: a weekly sweep never takes a user's share of SEC's limit
    assert cli.built == [{"allow_live": True, "cache_ttl_s": RECURRING_CACHE_TTL_S}]
    assert cli.edgar.phrases == ASKED
    assert "3 searched: 1 found, 2 not found; 2 not searched (the reason is stored)" in out
    after = _counts(db)
    assert after["vendor_share_filing_search"] == 5
    assert after["vendor_share_reading"] == before["vendor_share_reading"]  # no reading was taken
    code, out = _main(cli, "--filings-only", "--apply")  # again: nothing owed, nothing asked
    assert code == 0 and cli.edgar.phrases == ASKED and _searches(db) == 5
    assert "5 companies whose latest Massive.com count differs, 0 not searched yet" in out


def test_filings_only_takes_the_sweeps_bounds(db, world, cli, monkeypatch):
    _no_vendor(monkeypatch)
    code, out = _main(
        cli, "--filings-only", "--apply", "--no-live", "--tickers", "BIG,MID", "--limit", "1"
    )
    assert code == 0
    # --no-live: the cache only
    assert cli.built == [{"allow_live": False, "cache_ttl_s": RECURRING_CACHE_TTL_S}]
    assert cli.edgar.phrases == ["45,278,499"] and "1 wait for a later run" in out
    code, out = _main(cli, "--filings-only", "--apply", "--flagged")
    assert cli.edgar.phrases == ["45,278,499", "20,000,000"]  # the steward's queue only


@pytest.mark.parametrize("args", [("--filings-only",), ("--filings-only", "--apply")])
def test_filings_only_refuses_inside_the_nightly_window(db, world, cli, monkeypatch, args):
    monkeypatch.setattr(vsc, "_inside_the_window", lambda: "inside the nightly window (x)")
    code, out = _main(cli, *args)
    assert code == vsc.EXIT_BUSY and "REFUSED" in out
    assert cli.edgar.asked == [] and _searches(db) == 0


def test_filings_only_exit_codes_are_the_searchs(db, world, cli, monkeypatch):
    _no_vendor(monkeypatch)
    answers = iter([None, None, "inside the nightly window (x)"])
    monkeypatch.setattr(
        vsc, "_inside_the_window", lambda: next(answers)
    )  # the start, then per request
    code, out = _main(cli, "--filings-only", "--apply")
    assert code == vsc.EXIT_BUSY and "stopped (inside the nightly window (x))" in out
    assert cli.edgar.phrases == ASKED[:1]
    monkeypatch.setattr(vsc, "_inside_the_window", lambda: None)
    cli.edgar = FakeEdgar({p: RuntimeError("down") for p in ASKED})
    code, out = _main(cli, "--filings-only", "--apply")
    assert (
        code == 0 and "2 searches failed" in out
    )  # two failures (QCAN is stored): listed, not a stop


def test_filings_only_exits_1_when_three_searches_fail_in_a_row(db, world, cli, monkeypatch):
    _no_vendor(monkeypatch)
    cli.edgar = FakeEdgar({p: RuntimeError("down") for p in ASKED})
    code, out = _main(cli, "--filings-only", "--apply")
    assert code == vsc.EXIT_FAILED
    assert "stopped: 3 searches failed in a row (the last: RuntimeError: down)" in out
    assert set(_stored(db, world[0])) == {"SML", "NOC"}  # no failed search became a row


def _overview(ticker: str, count: int) -> ShareOverview:
    return ShareOverview(
        TickerOverview(ticker=ticker, active=True, type="CS", delisted_utc=None), Decimal(count)
    )


def test_an_apply_sweep_ends_with_the_search_and_a_dry_sweep_only_counts_it(
    db, pinned_today, cap, cli, monkeypatch
):
    """No reading is stored yet. The sweep reads the vendor, stores the readings, then searches the counts that
    differ; its exit code is the reads'."""
    ids = _seed(db, pinned_today, readings=False)
    vendor = _Vendor({t: _overview(t, c[3]) for t, c in COMPANIES.items()})
    monkeypatch.setattr(vsc, "default_reference_source", lambda: vendor)
    code, out = _main(cli)  # the dry run reads the vendor, as before, and asks EDGAR nothing
    assert code == 0 and cli.edgar.asked == [] and cli.built == []
    assert _counts(db)["vendor_share_filing_search"] == 0
    assert "3 searches would be made (a dry run asks nothing)" in out
    assert "would search BIG" not in out  # the plain sweep counts them; --filings-only lists them
    code, out = _main(cli, "--apply")
    assert code == 0 and "stored: 6 reading(s) written" in out
    assert cli.edgar.phrases == ASKED
    assert "filing search: 5 companies whose latest Massive.com count differs" in out
    assert _counts(db)["vendor_share_filing_search"] == 5
    assert _stored(db, ids)["BIG"]["status"] == "found"
    # a failing search never changes the sweep's exit code
    assert vendor_share_repo.append_reading(
        db, security_id=ids["BIG"], symbol="BIG", read_on=pinned_today + timedelta(days=1),
        listed=True, weighted_shares=46_000_001,
    )  # fmt: skip
    db.commit()
    cli.edgar = FakeEdgar({"46,000,001": RuntimeError("down")})
    monkeypatch.setattr(vsc, "market_today", lambda: pinned_today + timedelta(days=1))
    code, out = _main(cli, "--apply", "--tickers", "BIG")
    assert code == 0 and "1 search failed" in out


# --- the nightly read -----------------------------------------------------------------------------------------


@pytest.fixture
def night(monkeypatch, tmp_path):
    monkeypatch.setattr(vse.sweep, "FAILED_READS_PATH", tmp_path / "memory" / "failed_reads.json")
    monkeypatch.setattr(
        vse,
        "get_settings",
        lambda: SimpleNamespace(
            vendor_share_evidence_max_names=20,
            vendor_share_evidence_fresh_days=7,
            vendor_share_check_threshold_pct=1.0,
            cron_run_timeout_s=5400.0,
        ),
    )


def test_the_nightly_read_searches_the_stewards_queue_on_its_latest_reading(db, world, night):
    """QCAN is the one queue company. Its reading of yesterday is fresh, so the vendor is not asked tonight; its
    count still differs from the waiting candidate, so the filing search runs for it. No other company is
    searched at night."""
    ids, today = world
    vendor = _Vendor({})
    edgar = FakeEdgar(
        {"20,000,000": body(hit("0000000011-26-000001", "a.htm", "8-K", "2026-11-30"))}
    )
    run = vse.run_vendor_share_evidence(
        allow_live=True, connect=connect, source=vendor, day=today, edgar=lambda: edgar
    )
    assert (run.status, run.read, vendor.asked) == (vse.STATUS_ON, (), [])
    assert edgar.phrases == ["20,000,000"]
    assert (run.filing_search.status, run.filing_search.found) == (fs.STATUS_ON, ("QCAN",))
    assert set(_stored(db, ids)) == {"QCAN"}
    assert vse.report_lines(run) == [
        "Massive.com's numbers in SEC filings · 1 searched: 1 found, 0 not found"
    ]
    again = vse.run_vendor_share_evidence(
        allow_live=True, connect=connect, source=vendor, day=today, edgar=lambda: edgar
    )
    assert edgar.phrases == ["20,000,000"] and _searches(db) == 1
    assert vse.report_lines(again) == []  # a quiet night prints nothing


def test_the_nightly_search_respects_the_pass_time_bound_and_a_no_live_pass(db, world, night):
    from datetime import datetime, timezone

    ids, today = world
    edgar = FakeEdgar()
    started = datetime.now(timezone.utc) - timedelta(
        seconds=5400 - 300
    )  # 300 s left, under the reserve
    run = vse.run_vendor_share_evidence(
        allow_live=True,
        connect=connect,
        source=_Vendor({}),
        day=today,
        edgar=lambda: edgar,
        pass_started_at=started,
    )
    assert edgar.asked == [] and run.filing_search.stopped == vse.STOP_NO_TIME
    assert _searches(db) == 0
    off = vse.run_vendor_share_evidence(
        allow_live=False, connect=connect, source=_Vendor({}), day=today, edgar=lambda: edgar
    )
    assert off.filing_search.status == fs.STATUS_NOT_RUN and edgar.asked == []
    assert _searches(db) == 0 and vse.report_lines(off) == []


def test_the_nightly_searchs_fault_never_voids_the_reads_or_raises(db, world, night, monkeypatch):
    ids, today = world

    def boom(*a, **k):
        raise RuntimeError("the store is gone")

    monkeypatch.setattr(fs.vendor_share_repo, "filing_searches", boom)
    run = vse.run_vendor_share_evidence(
        allow_live=True, connect=connect, source=_Vendor({}), day=today, edgar=FakeEdgar
    )
    assert (run.status, run.error) == (vse.STATUS_ON, None)
    assert run.filing_search.status == fs.STATUS_FAILED
    assert vse.report_lines(run) == [
        "Massive.com's numbers in SEC filings · FAILED — RuntimeError: the store is gone "
        "(no filing was searched)"
    ]
