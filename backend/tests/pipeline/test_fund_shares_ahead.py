"""Fetch the pass's fund share counts ahead on one thread (``pipeline/fund_shares_ahead.py``,
``Settings.nightly_fund_shares_ahead``).

Unit tests drive the prefetch and its wrapper with a fake source (no network, no sleeping beyond a few
milliseconds of busy-wait to give a metered job measurable seconds). The end-to-end ones run ``run_daily`` over
the REAL ``ingest_thesis`` with only the wires stubbed (the price source and the fund source) and COUNT THE
TABLE: what is stored must not depend on the switch.
"""

from __future__ import annotations

import threading
import time
import uuid
from datetime import date
from functools import partial
from types import SimpleNamespace

import pytest

from db.session import DEFAULT_TENANT_ID
from domain.settings import get_settings
from ingest.edgar.client import EdgarClient
from ingest.funds import ingest_security as fund_leg
from pipeline import daily, fund_shares_ahead, pass_timings
from pipeline import ingest_thesis as IT
from pipeline.fund_shares_ahead import FundSharesAhead
from tests.db_reset import reset_tables

_ASOF = date(2026, 6, 10)


class _FakeLock:
    def release(self):
        pass


@pytest.fixture(autouse=True)
def _fake_run_lock(monkeypatch):
    monkeypatch.setattr(daily, "acquire_pass_lock", lambda **kw: _FakeLock())


@pytest.fixture(autouse=True)
def _settings_reset():
    yield
    get_settings.cache_clear()


def _switch(monkeypatch, on: bool) -> None:
    monkeypatch.setenv("ALPHADECK_NIGHTLY_FUND_SHARES_AHEAD", "true" if on else "false")
    get_settings.cache_clear()


def _snap(ticker: str, shares: float = 1_000_000.0) -> dict:
    return {
        "d": _ASOF,
        "shares_out": shares,
        "source": "fake",
        "source_ref": f"https://fake.example/{ticker}",
    }


class _Source:
    """A fund source stub: per-ticker snapshots or exceptions, a call log (ticker, flags, thread name)."""

    def __init__(self, errors: dict[str, Exception] | None = None, none: set[str] = frozenset()):
        self.errors = errors or {}
        self.none = set(none)
        self.calls: list[tuple[str, bool, bool, str]] = []
        self.gate: threading.Event | None = None  # set => the first prefetch blocks on it
        self.started = threading.Event()
        self._lock = threading.Lock()

    def get_snapshot(self, ticker, *, allow_live=False, force_refresh=False):
        with self._lock:
            self.calls.append((ticker, allow_live, force_refresh, threading.current_thread().name))
            first = len(self.calls) == 1
        if first and self.gate is not None:
            self.started.set()
            self.gate.wait(10)
        end = time.perf_counter() + 0.003  # measurable seconds for a metered job
        while time.perf_counter() < end:
            pass
        pass_timings.note("http_get:massive")
        if ticker in self.errors:
            raise self.errors[ticker]
        if ticker in self.none:
            return None
        return _snap(ticker)

    def tickers(self) -> list[str]:
        return [c[0] for c in self.calls]


def _alive() -> list[str]:
    return [
        t.name for t in threading.enumerate() if t.name.startswith(fund_shares_ahead.THREAD_PREFIX)
    ]


# --- the wrapper -------------------------------------------------------------------------------------------


def test_the_prefetch_requests_tickers_in_walk_order_and_each_once():
    src = _Source()
    ahead = FundSharesAhead(src, ["AAA", "BBB", "CCC"], force_refresh=True)
    try:
        got = [
            ahead.source.get_snapshot(t, allow_live=True, force_refresh=True)
            for t in ("CCC", "AAA", "BBB")
        ]
    finally:
        ahead.close()
    assert src.tickers() == ["AAA", "BBB", "CCC"]  # the order planned, not the order read
    assert [g["source_ref"][-3:] for g in got] == ["CCC", "AAA", "BBB"]
    assert all(c[1:3] == (True, True) for c in src.calls)
    assert {c[3].split("_")[0] for c in src.calls} == {
        fund_shares_ahead.THREAD_PREFIX
    }  # off the writer
    assert _alive() == []


def test_a_source_exception_is_re_raised_as_the_SAME_object_and_others_are_unaffected():
    boom = RuntimeError("no samplable source for BBB")
    src = _Source(errors={"BBB": boom}, none={"CCC"})
    ahead = FundSharesAhead(src, ["AAA", "BBB", "CCC"], force_refresh=False)
    try:
        assert ahead.source.get_snapshot("AAA", allow_live=True)["shares_out"] == 1_000_000.0
        with pytest.raises(RuntimeError) as ei:
            ahead.source.get_snapshot("BBB", allow_live=True)
        assert ei.value is boom
        assert ahead.source.get_snapshot("CCC", allow_live=True) is None  # a miss stays a miss
    finally:
        ahead.close()
    assert src.tickers() == ["AAA", "BBB", "CCC"]


def test_a_second_read_a_ticker_with_no_future_and_other_flags_read_in_line():
    src = _Source()
    ahead = FundSharesAhead(src, ["AAA", "BBB"], force_refresh=True)
    try:
        ahead.source.get_snapshot("AAA", allow_live=True, force_refresh=True)  # the prefetch
        ahead.source.get_snapshot(
            "AAA", allow_live=True, force_refresh=True
        )  # a later read: in line
        ahead.source.get_snapshot("ZZZ", allow_live=True, force_refresh=True)  # no future: in line
        # flags that were not prefetched leave BBB's future alone and read in line
        ahead.source.get_snapshot("BBB", allow_live=True, force_refresh=False)
        ahead.source.get_snapshot("BBB", allow_live=False, force_refresh=True)
        ahead.source.get_snapshot("BBB", allow_live=True, force_refresh=True)  # now the prefetch
    finally:
        ahead.close()
    main = threading.current_thread().name
    by_thread = [(c[0], c[3] == main) for c in src.calls]
    assert src.tickers().count("AAA") == 2 and src.tickers().count("BBB") == 3
    assert ("ZZZ", True) in by_thread
    in_line = [t for t, inline in by_thread if inline]
    assert sorted(in_line) == ["AAA", "BBB", "BBB", "ZZZ"]


def test_a_cancelled_future_reads_in_line():
    src = _Source()
    src.gate = threading.Event()
    ahead = FundSharesAhead(src, ["AAA", "BBB"], force_refresh=True)
    assert src.started.wait(10)  # AAA is in flight, BBB queued behind it
    assert ahead._futures["BBB"].cancel()
    src.gate.set()
    try:
        assert ahead.source.get_snapshot("BBB", allow_live=True, force_refresh=True) is not None
        assert ahead.source.get_snapshot("AAA", allow_live=True, force_refresh=True) is not None
    finally:
        ahead.close()
    bbb = [c for c in src.calls if c[0] == "BBB"]
    assert len(bbb) == 1 and bbb[0][3] == threading.current_thread().name  # in line, once


def test_an_inline_read_waits_for_its_own_inflight_prefetch():
    """Never two reads of one ticker at once: the writer waits for the future before any in-line read."""
    src = _Source()
    src.gate = threading.Event()
    ahead = FundSharesAhead(src, ["AAA"], force_refresh=True)
    assert src.started.wait(10)
    threading.Timer(0.05, src.gate.set).start()
    try:
        ahead.source.get_snapshot(
            "AAA", allow_live=True, force_refresh=True
        )  # blocks until released
    finally:
        ahead.close()
    assert src.tickers() == ["AAA"] and _alive() == []


def test_close_cancels_the_unstarted_and_leaves_no_thread():
    src = _Source()
    src.gate = threading.Event()
    ahead = FundSharesAhead(src, ["AAA", "BBB", "CCC"], force_refresh=True)
    assert src.started.wait(10)
    threading.Timer(0.05, src.gate.set).start()
    ahead.close()
    assert src.tickers() == ["AAA"]  # BBB and CCC never started
    assert _alive() == []


def test_the_threads_seconds_and_requests_land_in_concurrent_s_under_fund_shares():
    timer = pass_timings.start()
    token = pass_timings.activate(timer)
    try:
        src = _Source()
        ahead = FundSharesAhead(src, ["AAA", "BBB"], force_refresh=True)
        try:
            for t in pass_timings.per_thesis([SimpleNamespace(id="t1", name="one")]):
                for tk in ("AAA", "BBB"):
                    pass_timings.timed("fund_shares")(ahead.source.get_snapshot)(
                        tk, allow_live=True, force_refresh=True
                    )
        finally:
            ahead.close()
        snap = timer.snapshot()
    finally:
        pass_timings.deactivate(token)
    th = snap["theses"][0]
    assert th["concurrent_s"].get("fund_shares", 0) > 0  # the thread's seconds, overlapping
    assert snap["concurrent_s"].get("fund_shares", 0) > 0
    assert snap["counts"]["fund_shares"]["http_get:massive"] == 2  # its requests, once each
    assert abs(sum(th["legs"].values()) - th["total_s"]) < 0.05  # the exclusive legs still sum


# --- the pass --------------------------------------------------------------------------------------------


class _Prices:
    def get_bars(self, ticker, *, allow_live=False, force_refresh=False):
        return [
            {"d": d, "open": 1.0, "high": 1.0, "low": 1.0, "close": 1.0, "volume": 100.0}
            for d in (date(2026, 6, 8), date(2026, 6, 9))
        ]


def _master(db, ticker: str, kind: str) -> uuid.UUID:
    sid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, cik, valid_from, instrument_kind) "
            "VALUES (%s, %s, %s, %s, %s, %s)",
            (sid, DEFAULT_TENANT_ID, ticker, None, "2026-01-01", kind),
        )
    db.commit()
    return sid


def _thesis(db, name: str, members: list[tuple[str, uuid.UUID]]) -> uuid.UUID:
    tid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO thesis (id, tenant_id, name, narrative) VALUES (%s, %s, %s, %s)",
            (tid, DEFAULT_TENANT_ID, name, "n"),
        )
        for i, (ticker, sid) in enumerate(members):
            cur.execute(
                "INSERT INTO basket_member "
                "(id, tenant_id, thesis_id, ordinal, ticker, role, security_id) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s)",
                (uuid.uuid4(), DEFAULT_TENANT_ID, tid, i, ticker, "—", sid),
            )
    db.commit()
    return tid


def _fund_rows(db) -> int:
    with db.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM fact_fund_shares")
        n = cur.fetchone()["n"]
    db.commit()
    return n


def _reset(db) -> None:
    db.commit()
    reset_tables(db, ("thesis", "security_master", "fact_fund_shares", "fact_price_eod"))


def _universe(db):
    """Two theses: a-first holds SHRD (an ETF), a stock and ONLA; b-second holds SHRD again and ONLB."""
    shrd = _master(db, "SHRD", "etf")
    onla = _master(db, "ONLA", "etf")
    onlb = _master(db, "ONLB", "etf")
    eq = _master(db, "EQTY", "equity")
    a = _thesis(db, "a-first", [("EQTY", eq), ("SHRD", shrd), ("ONLA", onla)])
    b = _thesis(db, "b-second", [("SHRD", shrd), ("ONLB", onlb)])
    return {"a": a, "b": b}


def _wire(monkeypatch, tmp_path, src) -> list[dict]:
    """Stub the wires; record each ``ingest_thesis`` call's ``fund_source`` argument (absent = None)."""
    monkeypatch.setattr(IT, "YahooPriceSource", lambda: _Prices())
    monkeypatch.setattr(fund_shares_ahead, "default_fund_source", lambda: src)
    monkeypatch.setattr(fund_leg, "default_fund_source", lambda: src)
    monkeypatch.setattr(
        daily, "EdgarClient", partial(EdgarClient, cache_dir=tmp_path / "edgar", max_per_sec=1000)
    )
    seen: list[dict] = []
    real = daily.ingest_thesis

    def spy(conn, thesis_id, **kw):
        seen.append(kw)
        return real(conn, thesis_id, **kw)

    monkeypatch.setattr(daily, "ingest_thesis", spy)
    return seen


def _run(db, tmp_path, monkeypatch, *, on: bool, allow_live=True, src=None, **kw):
    _reset(db)
    _switch(monkeypatch, on)
    src = src or _Source()
    seen = _wire(monkeypatch, tmp_path, src)
    _universe(db)
    results = daily.run_daily(db, asof=_ASOF, allow_live=allow_live, user_agent="test ua", **kw)
    return src, seen, results


def _by_name(results) -> dict:
    return {
        r.name: [
            (n.ticker, n.error, n.fund_shares_appended, n.fund_shares_reversioned)
            for n in r.ingested
        ]
        for r in results
    }


def test_the_switch_changes_nothing_stored_and_each_ticker_is_fetched_once(
    db, tmp_path, monkeypatch
):
    off_src, off_seen, off = _run(db, tmp_path, monkeypatch, on=False)
    off_rows, off_names = _fund_rows(db), _by_name(off)
    on_src, on_seen, on = _run(db, tmp_path, monkeypatch, on=True)

    assert _fund_rows(db) == off_rows == 3  # COUNT THE TABLE: SHRD, ONLA, ONLB
    assert _by_name(on) == off_names
    assert sorted(on_src.tickers()) == [
        "ONLA",
        "ONLB",
        "SHRD",
    ]  # each once, though SHRD sits in two theses
    assert {c[3].split("_")[0] for c in on_src.calls} == {fund_shares_ahead.THREAD_PREFIX}
    assert all(c[3] == threading.current_thread().name for c in off_src.calls)
    assert on_src.tickers() == ["SHRD", "ONLA", "ONLB"]  # walk order
    assert all("fund_source" in kw for kw in on_seen)
    assert _alive() == []


def test_a_failing_ticker_is_recorded_as_today_and_its_second_walk_reads_in_line(
    db, tmp_path, monkeypatch
):
    boom = RuntimeError("no samplable source for SHRD")
    _, _, off = _run(db, tmp_path, monkeypatch, on=False, src=_Source(errors={"SHRD": boom}))
    off_names = _by_name(off)
    src, _, on = _run(db, tmp_path, monkeypatch, on=True, src=_Source(errors={"SHRD": boom}))

    assert _by_name(on) == off_names
    assert any(
        "fund_shares: no samplable source for SHRD" in (e or "")
        for rows in off_names.values()
        for _, e, *_ in rows
    )
    # SHRD errored in a-first, so b-second walks it again: prefetch once + one in-line read
    assert src.tickers().count("SHRD") == 2
    assert (
        sum(1 for c in src.calls if c[0] == "SHRD" and c[3] == threading.current_thread().name) == 1
    )
    assert src.tickers().count("ONLA") == 1 and src.tickers().count("ONLB") == 1


@pytest.mark.parametrize("mode", ["off", "no-live"])
def test_no_executor_and_no_fund_source_argument_when_off_or_not_live(
    db, tmp_path, monkeypatch, mode
):
    made: list[object] = []
    real = fund_shares_ahead.FundSharesAhead
    monkeypatch.setattr(
        fund_shares_ahead, "FundSharesAhead", lambda *a, **k: made.append(1) or real(*a, **k)
    )
    src, seen, _ = _run(
        db, tmp_path, monkeypatch, on=(mode != "off"), allow_live=(mode != "no-live")
    )
    assert made == []
    assert seen and all("fund_source" not in kw for kw in seen)
    assert _alive() == []


def test_the_executor_is_shut_down_when_the_loop_raises(db, tmp_path, monkeypatch):
    src = _Source()
    _reset(db)
    _switch(monkeypatch, True)
    _wire(monkeypatch, tmp_path, src)
    _universe(db)

    def kaboom(*a, **k):
        raise KeyboardInterrupt("stop")  # escapes every per-thesis `except Exception`

    monkeypatch.setattr(daily, "call_for_thesis", kaboom)
    with pytest.raises(KeyboardInterrupt):
        daily.run_daily(db, asof=_ASOF, allow_live=True, user_agent="test ua")
    assert _alive() == []


def test_a_catch_up_does_not_prefetch_for_skipped_theses(db, tmp_path, monkeypatch):
    _reset(db)
    _switch(monkeypatch, True)
    src = _Source()
    _wire(monkeypatch, tmp_path, src)
    ids = _universe(db)
    from datetime import datetime, timezone

    monkeypatch.setattr(
        daily,
        "_catch_up_skip_set",
        lambda conn, asof, failed: {ids["a"]: datetime(2026, 6, 10, tzinfo=timezone.utc)},
    )
    daily.run_daily(db, asof=_ASOF, allow_live=True, user_agent="test ua", catch_up=True)
    assert sorted(src.tickers()) == ["ONLB", "SHRD"]  # a-first's ONLA is never requested
    assert _alive() == []


def test_plan_tickers_reads_the_master_in_walk_order_and_skips_non_funds(db):
    ids = _universe(db)
    from domain.scopes import WORKSPACE_ANY
    from repositories import thesis_repo

    theses = thesis_repo.list_all(db, workspace=WORKSPACE_ANY)
    assert fund_shares_ahead.plan_tickers(db, theses) == ["SHRD", "ONLA", "ONLB"]
    assert fund_shares_ahead.plan_tickers(db, theses, skip={ids["a"]}) == ["SHRD", "ONLB"]
    db.rollback()


@pytest.mark.parametrize("ahead", [True, False])
def test_a_count_from_a_backup_source_is_a_skip_and_never_an_error(
    db, tmp_path, monkeypatch, ahead
):
    """The sample is stored as before and the name stays clean; the run carries why the first source failed."""
    from ingest.funds.source import IssuerFirstFundSource
    from skips.kinds import FUND_SHARES_BACKUP

    _reset(db)
    _switch(monkeypatch, ahead)
    first = _Source(errors={"SHRD": RuntimeError("not JSON")}, none={"ONLA", "ONLB"})
    first.name = "polygon"
    _wire(monkeypatch, tmp_path, IssuerFirstFundSource(first, _Source()))
    _universe(db)
    results = daily.run_daily(db, asof=_ASOF, allow_live=True, user_agent="test ua")
    names = [n for r in results for n in r.ingested if n.ticker == "SHRD"]
    rows = [s for n in names for s in n.ingest_skips if s.kind == FUND_SHARES_BACKUP]
    assert {(s.ticker, s.reason) for s in rows} == {("SHRD", "Massive.com: not JSON")}
    assert all("fund_shares" not in (n.error or "") for n in names)
    others = [s for r in results for n in r.ingested for s in n.ingest_skips if n.ticker != "SHRD"]
    assert not [s for s in others if s.kind == FUND_SHARES_BACKUP]
    with db.cursor() as cur:
        cur.execute(
            "SELECT count(*) AS n FROM fact_fund_shares f JOIN security_master m "
            "ON m.id = f.security_id WHERE m.ticker = 'SHRD'"
        )
        assert cur.fetchone()["n"] == 1
