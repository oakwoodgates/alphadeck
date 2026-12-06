"""``pipeline.vendor_share_evidence`` — the nightly Massive.com share read for the steward's queue, DB-backed.
COUNT THE TABLE.

No network: the vendor is the sweep tests' fake (``tests/pipeline/test_vendor_share_check.py``), answering the REAL
counts of ``tests/fixtures/massive/share_check/massive.json``. The companies are direct-input contracts: each is
in the steward's share-count queue for a candidate the test appends through the real candidate writer. The unit
opens its own connection (the real ``connect``), so every seed is committed first.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest

from db.session import connect
from domain.splits import ListedSplit
from ingest.massive_reference import MassiveReferenceError, ShareOverview
from pipeline import daily
from pipeline import vendor_share_evidence as vse
from repositories import vendor_share_repo
from tests.pipeline.test_daily import _prime_pass, _Silent
from tests.pipeline.test_vendor_share_check import (
    _answer,
    _candidate,
    _company,
    _shares,
    _Vendor,
)

QUEUE = ["QA", "QB", "QC", "QD", "QE"]  # the askable queue companies, by ticker


def _counts(db) -> dict[str, int]:
    """Rows per table the unit could touch: it may add to ``vendor_share_reading`` and to nothing else."""
    out = {}
    db.rollback()
    with db.cursor() as cur:
        for table in ("vendor_share_reading", "fact_shares_outstanding", "extraction_candidate"):
            cur.execute(f"SELECT count(*) AS n FROM {table}")  # noqa: S608 — fixed names
            out[table] = cur.fetchone()["n"]
    db.rollback()
    return out


def _readings(db) -> int:
    return _counts(db)["vendor_share_reading"]


def _read(db, ids, ticker: str, on: date) -> None:
    assert vendor_share_repo.append_reading(
        db, security_id=ids[ticker], symbol=ticker, read_on=on, listed=True, weighted_shares=1000
    )


@pytest.fixture
def dials(monkeypatch):
    """The unit's Settings for the test (read inside its fail-open try): the cap, the freshness days, the pass's
    time bound and the comparison threshold."""

    def set_dials(*, cap: int = 20, fresh_days: int = 7) -> None:
        monkeypatch.setattr(
            vse,
            "get_settings",
            lambda: SimpleNamespace(
                vendor_share_evidence_max_names=cap,
                vendor_share_evidence_fresh_days=fresh_days,
                vendor_share_check_threshold_pct=1.0,
                cron_run_timeout_s=5400.0,
            ),
        )

    set_dials()
    return set_dials


@pytest.fixture
def world(db, pinned_today, dials):
    """Five companies in the steward's share-count queue (a candidate each, appended now, as tonight's extraction
    would), one queue company with no symbol the reader can ask for, and ``NKE``: a count shown, not in the queue.
    Returns (ids by ticker, the fake vendor, today)."""
    counted = pinned_today - timedelta(days=60)
    ids = {t: _company(db, t) for t in [*QUEUE, "Q BAD", "NKE"]}
    for t in [*QUEUE, "Q BAD"]:
        _candidate(db, ids[t], 188_731_914, counted)
    _shares(db, ids["NKE"], 1_485_308_829, counted)
    db.commit()
    vendor = _Vendor({t: _answer(t, measured="OVID") for t in QUEUE})
    return ids, vendor, pinned_today


@pytest.fixture(autouse=True)
def failed_reads(monkeypatch, tmp_path):
    """The failed-reads memory the unit shares with the sweep, in tmp for every test here."""
    path = tmp_path / "memory" / "failed_reads.json"
    monkeypatch.setattr(vse.sweep, "FAILED_READS_PATH", path)
    return path


@pytest.fixture(autouse=True)
def no_sec_client(monkeypatch):
    """The filing search that ends a run (``pipeline/vendor_share_filing_search.py``) builds an SEC client only
    when a search is owed for a company WITH a CIK. No company here has one, so none may be built.
    """
    built: list[dict] = []
    monkeypatch.setattr(vse, "EdgarClient", lambda **kw: built.append(kw))
    yield built
    assert built == []


def _run(vendor, today, **kw) -> vse.ShareEvidenceRun:
    return vse.run_vendor_share_evidence(
        allow_live=kw.pop("allow_live", True), connect=connect, source=vendor, day=today, **kw
    )


# --- what is read, and in what order ----------------------------------------------------------------------------


def test_it_reads_the_queue_only_and_stores_one_reading_per_company(db, world):
    """Every askable queue company is read (never-read: by ticker) and stored; a company outside the queue and one
    with no symbol to ask for are never asked. Nothing but ``vendor_share_reading`` gains a row."""
    ids, vendor, today = world
    before = _counts(db)
    run = _run(vendor, today)
    assert vendor.asked == [(t, today, True) for t in QUEUE]
    assert (run.status, run.error, run.failed, run.stopped) == (vse.STATUS_ON, None, None, None)
    assert (run.queue, run.no_symbol, run.read, run.stored, run.deferred) == (
        6,
        1,
        tuple(QUEUE),
        5,
        0,
    )
    after = _counts(db)
    assert after["vendor_share_reading"] == before["vendor_share_reading"] + 5
    assert {k: v for k, v in after.items() if k != "vendor_share_reading"} == {
        k: v for k, v in before.items() if k != "vendor_share_reading"
    }
    stored = vendor_share_repo.latest_readings(db, ids.values())
    assert set(stored) == {ids[t] for t in QUEUE}
    assert all(r["read_on"] == today for r in stored.values())


def test_a_second_run_the_same_day_asks_nothing_and_adds_no_row(db, world):
    ids, vendor, today = world
    _run(vendor, today)
    n, asked = _readings(db), list(vendor.asked)
    again = _run(vendor, today)
    assert _readings(db) == n == 5  # the TABLE, not the read
    assert vendor.asked == asked
    assert (again.status, again.read, again.stored, again.deferred) == (vse.STATUS_ON, (), 0, 0)
    assert vse.report_lines(again) == []  # a quiet night prints nothing


def test_the_cap_bounds_the_night_and_the_next_night_takes_the_rest(db, world, dials):
    ids, vendor, today = world
    dials(cap=2)
    first = _run(vendor, today)
    assert vendor.symbols == ["QA", "QB"]
    assert (first.read, first.stored, first.deferred, first.cap) == (("QA", "QB"), 2, 3, 2)
    assert _readings(db) == 2
    second = _run(vendor, today)
    assert vendor.symbols == ["QA", "QB", "QC", "QD"]
    assert (second.read, second.deferred) == (("QC", "QD"), 1)
    assert _readings(db) == 4


def test_never_read_first_then_the_oldest_reading_then_the_ticker_and_a_fresh_one_is_skipped(
    db, world, dials
):
    """QA and QE were never read; QC's reading is 30 days old, QB's 10; QD was read 6 days ago, inside the 7-day
    freshness window."""
    ids, vendor, today = world
    _read(db, ids, "QB", today - timedelta(days=10))
    _read(db, ids, "QC", today - timedelta(days=30))
    _read(db, ids, "QD", today - timedelta(days=6))
    db.commit()
    dials(cap=3)
    run = _run(vendor, today)
    assert vendor.symbols == ["QA", "QE", "QC"]
    assert (run.read, run.deferred) == (("QA", "QE", "QC"), 1)  # QB waits; QD is not owed
    dials(cap=20)
    assert _run(vendor, today).read == ("QB",)
    assert "QD" not in vendor.symbols


def test_two_readings_of_one_day_tie_on_the_ticker(db, world, dials):
    ids, vendor, today = world
    for t in QUEUE:
        _read(db, ids, t, today - timedelta(days=9))
    db.commit()
    dials(cap=2)
    assert _run(vendor, today).read == ("QA", "QB")


@pytest.mark.parametrize("age, owed", [(6, False), (7, True), (8, True), (0, False)])
def test_a_reading_is_fresh_for_fewer_than_fresh_days(db, world, age, owed):
    """A Saturday sweep's reading spares the company through Friday (6 days) and is owed again the next Saturday
    (7). A reading of today is never read again."""
    ids, vendor, today = world
    for t in QUEUE:
        _read(db, ids, t, today - timedelta(days=age))
    db.commit()
    assert bool(_run(vendor, today).read) is owed


def test_is_fresh_and_plan_reads_are_pure_rules():
    day = date(2026, 12, 4)
    assert not vse.is_fresh(None, day=day, fresh_days=7)
    assert vse.is_fresh({"read_on": day}, day=day, fresh_days=0)  # today's reading always stands
    assert not vse.is_fresh({"read_on": day - timedelta(days=1)}, day=day, fresh_days=0)
    assert vse.is_fresh({"read_on": day - timedelta(days=1)}, day=day, fresh_days=2)
    assert vse.plan_reads([], day=day, fresh_days=7, cap=-3) == ([], [])


def test_the_symbol_asked_for_is_the_companys_own_vendor_symbol(db, world):
    """The sweep's resolution, exact (invariant 11): the vendor price symbol when one is set, a class share's dash
    a dot; a symbol the reader cannot ask for is never asked."""
    ids, vendor, today = world
    counted = today - timedelta(days=60)
    renamed = _company(db, "QGRP", price_symbol="BTLN")
    class_b = _company(db, "QRK-B")
    for sid in (renamed, class_b):
        _candidate(db, sid, 10_000_000, counted)
    db.commit()
    vendor.answers["BTLN"] = ShareOverview(None)  # the vendor's "not found"
    vendor.answers["QRK.B"] = _answer("QRK.B", measured="NKE")
    run = _run(vendor, today)
    assert vendor.symbols == [*QUEUE, "BTLN", "QRK.B"]  # by ticker: QGRP, then QRK-B
    assert run.not_listed == ("QGRP",) and run.no_symbol == 1
    stored = vendor_share_repo.latest_readings(db, [renamed])
    assert (stored[renamed]["symbol"], stored[renamed]["listed"]) == ("BTLN", False)


# --- the off switches -------------------------------------------------------------------------------------------


def _never_connect():  # pragma: no cover - reaching it is the failure
    raise AssertionError("an off unit opened a connection")


def test_a_no_live_pass_reads_nothing_and_writes_nothing(db, world):
    ids, vendor, today = world
    run = vse.run_vendor_share_evidence(
        allow_live=False, connect=_never_connect, source=vendor, day=today
    )
    assert (run.status, run.note) == (vse.STATUS_NOT_RUN, "a --no-live pass")
    assert vendor.asked == [] and _readings(db) == 0
    assert vse.report_lines(run) == []


def test_no_key_is_off(db, world, monkeypatch):
    ids, vendor, today = world
    monkeypatch.setattr(vse, "default_reference_source", lambda: None)
    run = vse.run_vendor_share_evidence(allow_live=True, connect=_never_connect, day=today)
    assert (run.status, run.note) == (vse.STATUS_OFF, "no MASSIVE_API_KEY")
    assert _readings(db) == 0 and vse.report_lines(run) == []


def test_a_cap_of_zero_is_off(db, world, dials):
    ids, vendor, today = world
    dials(cap=0)
    run = vse.run_vendor_share_evidence(
        allow_live=True, connect=_never_connect, source=vendor, day=today
    )
    assert (run.status, run.note) == (vse.STATUS_OFF, "ALPHADECK_VENDOR_SHARE_EVIDENCE_MAX_NAMES=0")
    assert vendor.asked == [] and _readings(db) == 0


# --- failures: one failed read stops the night; nothing raises ---------------------------------------------------


def _boom() -> MassiveReferenceError:
    return MassiveReferenceError("Massive.com ticker overview: HTTP 500 for <url>")


def test_a_failed_read_is_its_companys_alone_and_the_nights_reads_go_on(db, world):
    ids, vendor, today = world
    vendor.answers["QC"] = _boom()
    run = _run(vendor, today)
    assert vendor.symbols == QUEUE  # QD and QE were read after the failure
    assert (run.status, run.read, run.stored) == (vse.STATUS_ON, ("QA", "QB", "QD", "QE"), 4)
    assert (run.failures, run.failed, run.deferred) == (("QC",), None, 0)
    assert _readings(db) == 4  # nothing stored for QC
    assert ids["QC"] not in vendor_share_repo.latest_readings(db, [ids["QC"]])
    assert vse.report_lines(run) == [
        "Massive.com share counts · 4 companies of the steward's queue read (20-a-night cap); "
        "1 read failed (read last next time)"
    ]
    vendor.answers["QC"] = _answer("QC", measured="OVID")
    assert _run(vendor, today).read == ("QC",)  # a later pass reads it
    assert _readings(db) == 5


def test_three_failed_reads_in_a_row_stop_the_nights_reads_and_keep_what_was_read(db, world):
    ids, vendor, today = world
    for t in ("QB", "QC", "QD"):
        vendor.answers[t] = _boom()
    run = _run(vendor, today)
    assert vendor.symbols == ["QA", "QB", "QC", "QD"]  # QE was never asked: no retry storm
    assert (run.read, run.stored, run.failures, run.deferred) == (("QA",), 1, ("QB", "QC", "QD"), 1)
    assert run.failed == (
        "3 vendor reads failed in a row (the last: Massive.com ticker overview: HTTP 500 for <url>)"
    )
    assert _readings(db) == 1
    assert vse.report_lines(run) == [
        "Massive.com share counts · 1 company of the steward's queue read (20-a-night cap); "
        "3 reads failed (read last next time); stopped: 3 vendor reads failed in a row (the last: "
        "Massive.com ticker overview: HTTP 500 for <url>); 1 wait for a later pass"
    ]


def test_a_company_whose_read_failed_does_not_head_the_next_nights_list(db, world, dials):
    """QA fails every time. With a cap of 2 it is asked on the first night, then only after every other owed
    company: it never again takes a place at the head of the list."""
    ids, vendor, today = world
    vendor.answers["QA"] = _boom()
    dials(cap=2)
    first = _run(vendor, today)
    assert vendor.symbols == ["QA", "QB"] and first.failures == ("QA",)
    second = _run(vendor, today)
    assert vendor.symbols[2:] == ["QC", "QD"] and second.failures == ()
    third = _run(vendor, today)
    assert vendor.symbols[4:] == ["QE", "QA"] and third.failures == ("QA",)  # last, and asked again
    assert _readings(db) == 4


def test_an_unexpected_read_failure_is_named_by_its_type_only(db, world):
    ids, vendor, today = world
    vendor.answers["QA"] = RuntimeError("https://api.example/x?apiKey=sekrit")
    run = _run(vendor, today)
    assert run.failures == ("QA",) and run.failed is None
    assert run.read == ("QB", "QC", "QD", "QE") and _readings(db) == 4
    assert "sekrit" not in " ".join(vse.report_lines(run))


# --- a reading taken before a split is on the old share basis ----------------------------------------------------


def _split(effective: date, status: str = "confirmed") -> ListedSplit:
    return ListedSplit(
        key_date=effective,
        effective_date=effective,
        ratio_from=Decimal(10),
        ratio_to=Decimal(1),
        status=status,
    )


@pytest.mark.parametrize(
    "read_ago, split_ago, status, fresh",
    [
        (3, None, "confirmed", True),  # no split: three days old is fresh
        (3, 1, "confirmed", False),  # first session after the reading: the old basis
        (3, 3, "confirmed", False),  # first session ON the reading's day
        (3, 0, "confirmed", False),  # first session today
        (3, 4, "confirmed", True),  # the split came before the reading
        (3, -1, "confirmed", True),  # first session tomorrow: not in force yet
        (3, 1, "announced", False),  # announced and past its first session: in force
        (3, 1, "needs_review", True),  # not settled: applied to nothing
        (3, 1, "rejected", True),
        (0, 0, "confirmed", True),  # read today: one reading a day, never asked twice
    ],
)
def test_a_reading_from_before_a_split_in_force_is_not_fresh(read_ago, split_ago, status, fresh):
    """Direct-input contract over ``domain.splits.applicable``'s own rule (no second split rule here)."""
    day = date(2026, 12, 4)
    splits = [] if split_ago is None else [_split(day - timedelta(days=split_ago), status)]
    reading = {"read_on": day - timedelta(days=read_ago)}
    assert vse.is_fresh(reading, splits, day=day, fresh_days=7) is fresh


def test_a_queue_company_read_before_its_split_is_read_again_tonight(db, world, monkeypatch):
    """Every queue company was read three days ago. QC's listed split had its first session yesterday, so QC alone
    is owed tonight; the others stay fresh. The split list is the one the sweep's ``covered`` loads.
    """
    ids, vendor, today = world
    for t in QUEUE:
        _read(db, ids, t, today - timedelta(days=3))
    db.commit()
    real = vse.sweep.covered

    def covered(conn, day, **kw):
        companies = real(conn, day, **kw)
        for c in companies:
            if c.ticker == "QC":
                c.splits = [_split(today - timedelta(days=1))]
        return companies

    monkeypatch.setattr(vse.sweep, "covered", covered)
    before = _readings(db)
    run = _run(vendor, today)
    assert vendor.symbols == ["QC"] and run.read == ("QC",)
    assert _readings(db) == before + 1
    assert _run(vendor, today).read == () and _readings(db) == before + 1  # today's reading stands


def test_the_units_own_fault_is_a_status_never_a_raise(db, world, monkeypatch):
    ids, vendor, today = world

    def boom():
        raise RuntimeError("no database")

    run = vse.run_vendor_share_evidence(allow_live=True, connect=boom, source=vendor, day=today)
    assert (run.status, run.error) == (vse.STATUS_FAILED, "RuntimeError: no database")
    assert vse.report_lines(run) == [
        "MASSIVE.COM SHARE COUNTS FAILED — RuntimeError: no database "
        "(the steward's queue got no new reading tonight)"
    ]
    monkeypatch.setattr(vse.sweep, "covered", lambda *a, **k: 1 / 0)
    run = _run(vendor, today)
    assert run.status == vse.STATUS_FAILED and run.error.startswith("ZeroDivisionError")
    assert vendor.asked == [] and _readings(db) == 0


def test_no_read_starts_once_the_pass_is_near_its_time_bound(db, world, monkeypatch):
    """The pass's bound is 5400 s and the reserve 600 s: at 4801 s spent no read starts; at 4799 s they do."""
    ids, vendor, today = world
    started = datetime(2026, 12, 4, 3, 30, tzinfo=timezone.utc)
    monkeypatch.setattr(vse, "_now", lambda: started + timedelta(seconds=4801))
    run = _run(vendor, today, pass_started_at=started)
    assert vendor.asked == [] and _readings(db) == 0
    assert (run.status, run.stopped, run.deferred) == (vse.STATUS_ON, vse.STOP_NO_TIME, 5)
    assert vse.report_lines(run) == [
        "Massive.com share counts · stopped (the pass's time bound is near); 5 wait for a later pass"
    ]
    monkeypatch.setattr(vse, "_now", lambda: started + timedelta(seconds=4799))
    assert _run(vendor, today, pass_started_at=started).read == tuple(QUEUE)


def test_the_reserve_covers_one_throttled_read():
    """One read against a throttled vendor: four attempts, each up to 13 s of pacing and the HTTP timeout, and
    three waits after a 429. The reserve must cover it, or a read in flight could carry the pass past its bound.
    """
    from domain.settings import Settings
    from ingest import massive_reference as ref
    from ingest.funds import polygon

    attempts = 4  # ``polite_get``'s ``max_retries=3``
    worst = attempts * (polygon._MIN_INTERVAL_S + Settings().http_timeout_s) + (
        attempts - 1
    ) * float(ref.RETRY_WAIT_S)
    assert worst < vse.RESERVE_S
    assert Settings().cron_run_timeout_s > 2 * vse.RESERVE_S


# --- in the pass ------------------------------------------------------------------------------------------------

_ASOF = date(2026, 6, 10)


def test_the_pass_runs_it_after_the_extraction_step_on_its_own_connection(monkeypatch):
    """A company the extraction step flags tonight is in the queue the unit reads: the unit runs AFTER the step,
    last in the pass, with the pass's connection factory and its start time."""
    order, _, _ = _prime_pass(monkeypatch)
    seen: dict = {}
    monkeypatch.setattr(
        daily, "_platform_extraction_leg", lambda **k: order.append("platform_extraction")
    )

    def unit(**k):
        order.append("vendor_share_evidence")
        seen.update(k)
        return vse.ShareEvidenceRun(status=vse.STATUS_ON)

    monkeypatch.setattr(daily, "run_vendor_share_evidence", unit)
    out = daily.run_daily_pass(asof=_ASOF, allow_live=True, notifier=_Silent())
    assert order[-2:] == ["platform_extraction", "vendor_share_evidence"]
    assert seen == {
        "allow_live": True,
        "connect": daily._pass_connect,
        "pass_started_at": out.started_at,
    }
    assert out.vendor_share_evidence.status == vse.STATUS_ON
    daily.run_daily_pass(asof=_ASOF, allow_live=False, notifier=_Silent())
    assert seen["allow_live"] is False


def test_the_units_fault_never_fails_the_pass(monkeypatch):
    """With a key and a connection that cannot read, the unit reports ``failed`` and the pass returns as ever."""
    _prime_pass(monkeypatch)  # its fake connection has no cursor
    monkeypatch.setattr(vse, "default_reference_source", lambda: _Vendor({}))
    out = daily.run_daily_pass(asof=_ASOF, allow_live=True, notifier=_Silent())
    assert isinstance(out, daily.DailyPassOutcome)
    assert out.vendor_share_evidence.status == vse.STATUS_FAILED
    assert out.vendor_share_evidence.error


def test_the_pass_prints_one_quiet_line_and_never_pages_it():
    """``main`` prints the unit's line; the health page (``assess_health``) is not given the unit's outcome."""
    import inspect

    src = inspect.getsource(daily)
    assert "for line in vendor_share_report_lines(outcome.vendor_share_evidence):" in src
    assert "vendor_share" not in inspect.getsource(daily.assess_health)
    health_call = src[src.index("health = assess_health(") : src.index("if health is not None:")]
    assert "vendor_share" not in health_call
