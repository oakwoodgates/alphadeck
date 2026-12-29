"""A Yahoo close of zero or less, and a bar whose range cannot be right, from the cached chart file to the store and Admin's Skipped filings list: the
real reader, price leg, benchmark leg and nightly pass. Every company and price is made up; rows are counted in
the tables."""

from __future__ import annotations

import json
import uuid
from datetime import date, datetime, time, timezone
from decimal import Decimal
from fractions import Fraction

import pytest

from domain.scopes import DATA_TENANT_ID
from domain.security import Security
from ingest.prices.bar_range import CLOSE_OUTSIDE
from ingest.prices.eod_loader import YahooBars, ingest_prices, stored_bars
from ingest.prices.gap_fill import SCOPE_TONIGHT, FillBar, GapSource
from ingest.prices.refused_close import RefusedRange, refused_ranges
from ingest.prices.source import YahooPriceSource
from pipeline import cron_run_log, daily, fill_price_gaps, onboarding, skip_list
from pipeline import ingest_thesis as IT
from pipeline.backfill_splits import Member
from pipeline.ingest_benchmarks import BenchmarkResult, ingest_benchmarks
from skips.kinds import PRICE_CLOSE_REFUSED, PRICE_RANGE_REFUSED
from skips.tally import Skip
from tests.pipeline.catchup_pass_stubs import prime_pass, run_pass
from tests.pipeline.test_blank_close_night import (  # noqa: F401  (``basket`` is a fixture)
    THU,
    TUE,
    WED,
    _count,
    _file,
    _night,
    _NoRanges,
    basket,
)
from tests.pipeline.test_ingest_thesis import _FakeClient, _subs

REASON = "Yahoo's close was zero or less, so it was not used"
SAT = date(2026, 12, 12)


def _cache(path, ticker: str, closes: dict[date, float | None]) -> None:
    """Yahoo's chart answer for ``ticker`` as the price cache keeps it."""
    n = len(closes)
    quote = {k: [10.0] * n for k in ("open", "high", "low")}
    quote |= {"close": list(closes.values()), "volume": [1000] * n}
    ts = [int(datetime.combine(d, time(14, 30), tzinfo=timezone.utc).timestamp()) for d in closes]
    doc = {"chart": {"result": [{"timestamp": ts, "indicators": {"quote": [quote]}}]}}
    (path / f"{ticker}.yahoo.json").write_text(json.dumps(doc), encoding="utf-8")


def _gap(tickers):
    return GapSource(_NoRanges(), tonight=_file(THU, tickers), scope=SCOPE_TONIGHT)


def _at_most_zero(db) -> int:
    with db.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM fact_price_eod WHERE close <= 0")
        n = cur.fetchone()["n"]
    db.commit()
    return n


@pytest.mark.parametrize("bad", [0, 0.0, -3.5])
def test_a_refused_close_is_filled_like_a_blank_and_counted_once(
    db, monkeypatch, tmp_path, basket, bad  # noqa: F811
):
    tid, cos = basket
    (zero, zero_id), (blank, blank_id) = cos[:2]
    for tk, _ in cos:
        tonight = {zero: bad, blank: None}.get(tk, 10.0)
        _cache(tmp_path, tk, {TUE: 10.0, WED: 10.0, THU: tonight})
    monkeypatch.setattr(IT, "fetch_submissions", lambda client, cik: _subs([]))

    def night():
        out = IT.ingest_thesis(
            db,
            tid,
            allow_live=False,
            edgar_client=_FakeClient(),
            price_source=YahooPriceSource(cache_dir=tmp_path),
            now=_night(THU),
            gap_source=_gap([zero, blank]),
        )
        db.commit()
        return out

    first = night()
    assert [r.error for r in first] == [None] * len(cos)
    assert _count(db, "fact_price_eod") == 3 * len(cos) and _at_most_zero(db) == 0
    assert _count(db, "price_bar_fill") == 2
    for sid in (zero_id, blank_id):
        assert stored_bars(db, sid, tenant_id=DATA_TENANT_ID)[THU]["close"] == Decimal("11.5")
    row = Skip(PRICE_CLOSE_REFUSED, f"close of {zero} on 2026-12-17", zero_id, zero, REASON)
    assert [s for r in first for s in r.ingest_skips] == [row]

    again = night()  # Yahoo still serves it: the same row, and nothing new in the tables
    assert [s for r in again for s in r.ingest_skips] == [row]
    assert _count(db, "fact_price_eod") == 3 * len(cos) and _count(db, "price_bar_fill") == 2


def test_a_stored_close_outlives_a_later_zero_for_its_day(
    db, monkeypatch, tmp_path, basket  # noqa: F811
):
    tid, cos = basket
    monkeypatch.setattr(IT, "fetch_submissions", lambda client, cik: _subs([]))
    for closes in ({TUE: 10.0, WED: 10.0}, {TUE: 10.0, WED: 0.0}):
        for tk, _ in cos:
            _cache(tmp_path, tk, closes)
        out = IT.ingest_thesis(
            db,
            tid,
            allow_live=False,
            edgar_client=_FakeClient(),
            price_source=YahooPriceSource(cache_dir=tmp_path),
            now=_night(WED),
        )
        db.commit()
    assert _count(db, "fact_price_eod") == 2 * len(cos) and _at_most_zero(db) == 0
    assert sum(len(r.ingest_skips) for r in out) == len(cos)
    assert {r.tape_edge for r in out} == {WED}


def test_a_benchmarks_refused_close_is_filled_and_counted(db, tmp_path, capsys):
    from pipeline.ingest_benchmarks import _report

    _cache(tmp_path, "SPY", {TUE: 10.0, WED: 10.0, THU: 0.0})
    _cache(tmp_path, "IWM", {TUE: 10.0, WED: 10.0, THU: 10.0})
    out = ingest_benchmarks(
        db,
        allow_live=False,
        source=YahooPriceSource(cache_dir=tmp_path),
        window_sessions=10,
        now=_night(THU),
        gap_source=_gap(["SPY", "IWM"]),
    )
    got = {r.ticker: r for r in out}
    assert got["SPY"].filled_dates == (THU,) and got["IWM"].filled_dates == ()
    assert _count(db, "fact_price_eod") == 6 and _at_most_zero(db) == 0
    assert [(s.kind, s.accession, s.reason) for s in got["SPY"].ingest_skips] == [
        (PRICE_CLOSE_REFUSED, "close of SPY on 2026-12-17", REASON)
    ]
    assert got["IWM"].ingest_skips == ()
    assert _report(out) == 0
    assert f"close of SPY on 2026-12-17: {REASON}" in capsys.readouterr().out


def _broken(*_a, **_k):
    raise RuntimeError("the store went away")


def test_a_refused_close_is_reported_when_the_price_leg_then_fails(
    db, monkeypatch, tmp_path, basket  # noqa: F811
):
    from ingest.prices import ingest_security

    tid, cos = basket
    zero, zero_id = cos[0]
    for tk, _ in cos:
        _cache(tmp_path, tk, {TUE: 10.0, WED: 10.0, THU: 0.0 if tk == zero else 10.0})
    monkeypatch.setattr(IT, "fetch_submissions", lambda client, cik: _subs([]))
    monkeypatch.setattr(ingest_security, "withhold_unsettled", _broken)
    out = IT.ingest_thesis(
        db,
        tid,
        allow_live=False,
        edgar_client=_FakeClient(),
        price_source=YahooPriceSource(cache_dir=tmp_path),
        now=_night(THU),
    )
    db.commit()
    assert _count(db, "fact_price_eod") == 0  # every price leg failed after its pull
    assert [(s.kind, s.security_id) for r in out for s in r.ingest_skips] == [
        (PRICE_CLOSE_REFUSED, zero_id)
    ]


def test_a_benchmarks_refused_close_is_reported_when_its_leg_then_fails(db, monkeypatch, tmp_path):
    from pipeline import ingest_benchmarks as IB

    _cache(tmp_path, "SPY", {TUE: 10.0, WED: 10.0, THU: 0.0})
    _cache(tmp_path, "IWM", {TUE: 10.0, WED: 10.0, THU: 10.0})
    monkeypatch.setattr(IB, "stored_bars", _broken)
    out = ingest_benchmarks(
        db,
        allow_live=False,
        source=YahooPriceSource(cache_dir=tmp_path),
        window_sessions=10,
        now=_night(THU),
    )
    got = {r.ticker: r for r in out}
    assert got["SPY"].error and got["IWM"].error
    assert [s.accession for s in got["SPY"].ingest_skips] == ["close of SPY on 2026-12-17"]
    assert got["IWM"].ingest_skips == ()


def test_onboarding_refuses_and_prints_the_close(db, tmp_path, basket, capsys):  # noqa: F811
    _, cos = basket
    tk, sid = cos[0]
    # a zero on a day with no session is no lost close: neither stored nor listed
    _cache(tmp_path, tk, {date(2026, 12, 11): 10.0, SAT: 0.0, TUE: 0.0, WED: 10.0})
    source = YahooPriceSource(cache_dir=tmp_path)
    sec = Security(id=sid, tenant_id=DATA_TENANT_ID, ticker=tk)
    client = _FakeClient()
    client.allow_live = False
    n = onboarding._run_leg(
        db, "price", sec, tenant_id=DATA_TENANT_ID, client=client, source=source
    )
    db.commit()
    assert n == _count(db, "fact_price_eod") == 2 and _at_most_zero(db) == 0
    out = capsys.readouterr().out
    assert f"close of {tk} on 2026-12-15: {REASON}" in out and "2026-12-12" not in out


@pytest.mark.parametrize("apply", [False, True])
def test_the_gap_fill_tool_prints_a_refused_close(
    db, tmp_path, basket, capsys, apply  # noqa: F811
):
    _, cos = basket
    tk, sid = cos[0]
    _cache(tmp_path, tk, {TUE: 10.0, WED: 10.0, THU: 0.0})
    rows = fill_price_gaps.run(
        db,
        [Member(DATA_TENANT_ID, sid, tk, None, None)],
        gap=_gap([tk]),
        source=YahooPriceSource(cache_dir=tmp_path),
        now=_night(THU),
        allow_live=False,
        apply=apply,
    )
    assert _count(db, "fact_price_eod") == (3 if apply else 0) and _at_most_zero(db) == 0
    fill_price_gaps.report(rows, apply=apply)
    out = capsys.readouterr().out
    assert out.count(f"close of {tk} on 2026-12-17: {REASON}") == 1
    assert ("filled 1 (2026-12-17)" if apply else "FILL 2026-12-17") in out


def test_an_unsettled_zero_is_not_counted_until_its_session_settles(tmp_path):
    from ingest.prices.refused_close import refused_sessions

    _cache(tmp_path, "ZQ00", {WED: 0.0, THU: 0.0})
    pulled = YahooPriceSource(cache_dir=tmp_path).get_bars("ZQ00")
    assert pulled == []
    assert refused_sessions(pulled, now=_night(WED)) == (WED,)
    assert refused_sessions(pulled, now=_night(THU)) == (WED, THU)
    assert refused_sessions([], now=_night(THU)) == ()  # a source that reports none


@pytest.mark.parametrize("kind", [PRICE_CLOSE_REFUSED, PRICE_RANGE_REFUSED])
def test_a_benchmarks_row_reaches_admins_list_and_is_new_once(monkeypatch, tmp_path, kind):
    """The real pass, its artifact and its baseline. SPY is on no card, so its row belongs to no thesis."""
    monkeypatch.setattr(cron_run_log, "_DEFAULT_CRON_RUNS", tmp_path)
    pager = prime_pass(monkeypatch)
    spy, sid = uuid.uuid4(), uuid.uuid4()

    def row(ticker, security_id, d):
        name = f"close of {ticker} on {d}"
        return Skip(kind, name, security_id, ticker, REASON)

    bench = [row("SPY", spy, "2026-12-16")]
    monkeypatch.setattr(
        "pipeline.ingest_benchmarks.ingest_benchmarks",
        lambda conn, **k: [BenchmarkResult("SPY", spy, 0, ingest_skips=tuple(bench))],
    )
    names = [IT.NameResult("ZQ00", sid, 0, 0, ingest_skips=(row("ZQ00", sid, "2026-12-16"),))]
    roster = [
        daily.ThesisRunResult(thesis_id=uuid.uuid4(), name="T", recorded=True, ingested=names)
    ]

    def counts(asof):
        out, _ = run_pass(monkeypatch, pager, roster, asof=asof)
        doc = json.loads(out.log_path.read_text(encoding="utf-8"))
        (line,) = [k for k in skip_list.kind_lines(doc) if k.spec.key == kind]
        loud = {k.spec.key for k in skip_list.new_loss_lines([doc])}
        return line.total, line.new, kind in loud

    assert counts(WED) == (2, 2, True)
    assert counts(THU) == (2, 0, False)
    bench.append(row("SPY", spy, "2026-12-17"))
    assert counts(THU) == (3, 1, True)


# --- a bar whose open, high or low cannot be right -----------------------------------------------------

OUTSIDE = (
    "Yahoo's close was outside the day's high and low, so its open, high and low are not used. The bar "
    "likely holds two price scales, usually a split not yet applied"
)


def _ohlc(db, sid, d):
    with db.cursor() as cur:
        cur.execute(
            "SELECT open, high, low, close FROM fact_price_eod WHERE security_id = %s AND d = %s "
            "ORDER BY recorded_at DESC, id DESC LIMIT 1",
            (sid, d),
        )
        bar = cur.fetchone()
    db.commit()
    return tuple(None if v is None else float(v) for v in bar.values())


def test_a_refused_range_is_blanked_listed_each_night_and_a_stored_one_is_kept(
    db, monkeypatch, tmp_path, basket  # noqa: F811
):
    """The first name's bar is new tonight; the second's was stored whole before the check existed."""
    tid, cos = basket
    (new, new_id), (old, old_id) = cos[:2]
    for tk, _ in cos:
        _cache(tmp_path, tk, {TUE: 10.0, WED: 10.0, THU: 20.0 if tk in (new, old) else 10.0})
    stored = {"d": THU, "open": 10.0, "high": 10.0, "low": 10.0, "close": 20.0, "volume": 1000}
    before = [{**stored, "d": d, "close": 10.0} for d in (TUE, WED)]
    ingest_prices(db, old_id, [*before, stored], tenant_id=DATA_TENANT_ID)
    db.commit()
    monkeypatch.setattr(IT, "fetch_submissions", lambda client, cik: _subs([]))

    def night():
        out = IT.ingest_thesis(
            db,
            tid,
            allow_live=False,
            edgar_client=_FakeClient(),
            price_source=YahooPriceSource(cache_dir=tmp_path),
            now=_night(THU),
        )
        db.commit()
        return [s for r in out for s in r.ingest_skips]

    def row(tk, sid):
        return Skip(PRICE_RANGE_REFUSED, f"price range of {tk} on 2026-12-17", sid, tk, OUTSIDE)

    first = night()
    assert first == [row(new, new_id), row(old, old_id)]
    assert _ohlc(db, new_id, THU) == (None, None, None, 20.0)
    assert _ohlc(db, old_id, THU) == (10.0, 10.0, 10.0, 20.0)  # its close did not change
    assert _count(db, "fact_price_eod") == 3 * len(cos)
    assert night() == first
    assert _count(db, "fact_price_eod") == 3 * len(cos)


def _bad_file(tickers):
    """Massive.com's grouped day with each close at twice its range."""
    return _file(THU, tickers, close=23.0)


def test_massives_refused_range_is_listed_and_yahoos_is_not_for_a_session_it_fills(
    db, tmp_path, basket  # noqa: F811
):
    _, cos = basket
    tk, sid = cos[0]
    _cache(tmp_path, tk, {TUE: 10.0, WED: 10.0, THU: None})
    gap = GapSource(_NoRanges(), tonight=_bad_file([tk]), scope=SCOPE_TONIGHT)
    source = YahooPriceSource(cache_dir=tmp_path)
    member = [Member(DATA_TENANT_ID, sid, tk, None, None)]
    want = (RefusedRange(THU, "Massive.com", CLOSE_OUTSIDE),)
    for apply in (False, True):
        (got,) = fill_price_gaps.run(
            db, member, gap=gap, source=source, now=_night(THU), allow_live=False, apply=apply
        )
        assert (got.error, got.refused_ranges) == (None, want)
        (line,) = fill_price_gaps._refused_lines(got)
        assert f"price range of {tk} on 2026-12-17: Massive.com's close was outside" in line
    assert _ohlc(db, sid, THU) == (None, None, None, 23.0)
    assert _count(db, "fact_price_eod") == 3

    pulled = YahooBars(refused_ranges={WED: CLOSE_OUTSIDE, THU: CLOSE_OUTSIDE, SAT: CLOSE_OUTSIDE})
    filled = FillBar.of(
        _bad_file([tk]).bars[tk], THU, vendor_symbol=tk, reason="tonight", factor=Fraction(1)
    )
    assert [(r.d, r.source) for r in refused_ranges(pulled, [filled], now=_night(THU))] == [
        (WED, "Yahoo"),
        (THU, "Massive.com"),
    ]
    assert refused_ranges(pulled, [], now=_night(WED)) == (
        RefusedRange(WED, "Yahoo", CLOSE_OUTSIDE),
    )
    assert refused_ranges(pulled, [], now=_night(THU), kept={WED, THU}) == ()


def test_a_benchmarks_refused_range_is_listed(db, tmp_path):
    _cache(tmp_path, "SPY", {TUE: 10.0, WED: 10.0, THU: 20.0})
    _cache(tmp_path, "IWM", {TUE: 10.0, WED: 10.0, THU: 10.0})
    got = {
        r.ticker: r
        for r in ingest_benchmarks(
            db,
            allow_live=False,
            source=YahooPriceSource(cache_dir=tmp_path),
            window_sessions=10,
            now=_night(THU),
        )
    }
    assert [(s.kind, s.accession, s.reason) for s in got["SPY"].ingest_skips] == [
        (PRICE_RANGE_REFUSED, "price range of SPY on 2026-12-17", OUTSIDE)
    ]
    assert got["IWM"].ingest_skips == ()
    assert _ohlc(db, got["SPY"].security_id, THU) == (None, None, None, 20.0)


# where the leg fails: before anything is planned, then at the first write; and whose bar the row then names
_FAILS = [("withhold_unsettled", "Yahoo"), ("ingest_prices", "Massive.com")]


@pytest.mark.parametrize("step, source", _FAILS)
def test_a_refused_range_is_reported_when_the_price_leg_then_fails(
    db, monkeypatch, tmp_path, basket, step, source  # noqa: F811
):
    """Yahoo's bad bar is on Wednesday, Massive.com's fill of Thursday is bad too."""
    from ingest.prices import ingest_security

    tid, cos = basket
    bad, bad_id = cos[0]
    for tk, _ in cos:
        _cache(tmp_path, tk, {TUE: 10.0, WED: 20.0 if tk == bad else 10.0, THU: None})
    monkeypatch.setattr(IT, "fetch_submissions", lambda client, cik: _subs([]))
    monkeypatch.setattr(ingest_security, step, _broken)
    out = IT.ingest_thesis(
        db,
        tid,
        allow_live=False,
        edgar_client=_FakeClient(),
        price_source=YahooPriceSource(cache_dir=tmp_path),
        now=_night(THU),
        gap_source=GapSource(_NoRanges(), tonight=_bad_file([bad]), scope=SCOPE_TONIGHT),
    )
    db.commit()
    assert _count(db, "fact_price_eod") == 0 and all(r.error for r in out)
    rows = [s for r in out for s in r.ingest_skips]
    assert {(s.kind, s.security_id) for s in rows} == {(PRICE_RANGE_REFUSED, bad_id)}
    want = [(f"price range of {bad} on 2026-12-16", "Yahoo's")]
    if source == "Massive.com":
        want.append((f"price range of {bad} on 2026-12-17", "Massive.com's"))
    assert [(s.accession, s.reason.split()[0]) for s in rows] == want


@pytest.mark.parametrize("step, source", [("stored_bars", "Yahoo"), _FAILS[1]])
def test_a_benchmarks_refused_range_is_reported_when_its_leg_then_fails(
    db, monkeypatch, tmp_path, step, source
):
    from pipeline import ingest_benchmarks as IB

    _cache(tmp_path, "SPY", {TUE: 10.0, WED: 20.0, THU: None})
    _cache(tmp_path, "IWM", {TUE: 10.0, WED: 10.0, THU: 10.0})
    monkeypatch.setattr(IB, step, _broken)
    out = ingest_benchmarks(
        db,
        allow_live=False,
        source=YahooPriceSource(cache_dir=tmp_path),
        window_sessions=10,
        now=_night(THU),
        gap_source=GapSource(_NoRanges(), tonight=_bad_file(["SPY"]), scope=SCOPE_TONIGHT),
    )
    got = {r.ticker: r for r in out}
    assert got["SPY"].error and got["IWM"].error and got["IWM"].ingest_skips == ()
    want = [("price range of SPY on 2026-12-16", "Yahoo's")]
    if source == "Massive.com":
        want.append(("price range of SPY on 2026-12-17", "Massive.com's"))
    assert [(s.accession, s.reason.split()[0]) for s in got["SPY"].ingest_skips] == want
