"""A night Yahoo serves the session's bar with no close, for half the companies and for all of them, through the
real ingest walk, the real price leg and the real missing-close check, on the test database.

Every company and price is made up. Yahoo's answer is a chart body read by the real parser; Massive.com's file is a
grouped-day body read by the real parser. Rows are counted in the tables, never through a read that dedups.
"""

from __future__ import annotations

import json
import uuid
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest

from db.session import DEFAULT_TENANT_ID, connect
from domain.scopes import DATA_TENANT_ID
from ingest.massive_bars import parse_grouped
from ingest.prices import gap_fill as gf
from ingest.prices.eod_loader import parse_yahoo_chart, stored_bars
from ingest.prices.gap_fill import SCOPE_SPLIT, SCOPE_TONIGHT, GapSource
from pipeline import daily
from pipeline import ingest_thesis as IT
from pipeline import missing_closes as mc
from pipeline import tape_crosscheck as tc
from pipeline.ingest_benchmarks import BenchmarkResult, ingest_benchmarks
from repositories import split_repo
from securities.benchmarks import BENCHMARKS, benchmark_ids
from tests.pipeline.test_ingest_thesis import _FakeClient, _FakePriceSource, _subs

TUE, WED, THU, FRI = (date(2026, 12, d) for d in (15, 16, 17, 18))
N = 12


def _night(d: date) -> datetime:
    return datetime.combine(d, time(22, 30), tzinfo=timezone(timedelta(hours=-5)))


def _chart(days: list[date], blank: date | None, last: tuple[float, datetime] | None = None):
    """Yahoo's chart body for ``days``; ``blank`` is served as a bar with no close; ``last`` = the last price
    in the answer's ``meta`` and when it traded."""
    vals = [None if d == blank else 10.0 for d in days]
    quote = {k: [10.0] * len(days) for k in ("open", "high", "low")}
    quote |= {"close": vals, "volume": [1000] * len(days)}
    meta = (
        {}
        if last is None
        else dict(regularMarketPrice=last[0], regularMarketTime=int(last[1].timestamp()))
    )
    ts = [int(datetime.combine(d, time(14, 30), tzinfo=timezone.utc).timestamp()) for d in days]
    return parse_yahoo_chart(
        {"chart": {"result": [{"meta": meta, "timestamp": ts, "indicators": {"quote": [quote]}}]}}
    )


def _file(session: date, tickers: list[str], close: float = 11.5):
    rows = [{"T": t, "o": 11, "h": 12, "l": 10, "c": close, "v": 5000} for t in tickers]
    return parse_grouped(json.dumps({"status": "DELAYED", "results": rows}), session=session)


class _NoRanges:
    def bars(self, *a, **k):
        raise AssertionError("a blank session of tonight's costs no range read")


@pytest.fixture
def basket(db):
    """``N`` made-up companies in one thesis."""
    tid, cos = uuid.uuid4(), [(f"ZQ{i:02d}", uuid.uuid4()) for i in range(N)]
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO thesis (id, tenant_id, name, narrative) VALUES (%s, %s, 'T', 'n')",
            (tid, DEFAULT_TENANT_ID),
        )
        for i, (tk, sid) in enumerate(cos):
            cur.execute(
                "INSERT INTO security_master (id, tenant_id, ticker, cik, valid_from) "
                "VALUES (%s, %s, %s, %s, '2025-01-01')",
                (sid, DATA_TENANT_ID, tk, f"{9_900_000 + i:010d}"),
            )
            cur.execute(
                "INSERT INTO basket_member (id, tenant_id, thesis_id, ordinal, ticker, role, security_id) "
                "VALUES (%s, %s, %s, %s, %s, '—', %s)",
                (uuid.uuid4(), DEFAULT_TENANT_ID, tid, i, tk, sid),
            )
    db.commit()
    return tid, cos


def _count(db, table: str) -> int:
    with db.cursor() as cur:
        cur.execute(f"SELECT count(*) AS n FROM {table}")
        n = cur.fetchone()["n"]
    db.commit()
    return n


def _walk(
    db,
    monkeypatch,
    tid,
    session,
    *,
    blank=(),
    blank_day=None,
    file=None,
    scope=SCOPE_TONIGHT,
    last=None,
):
    """One night's walk of the basket: ``blank`` = the tickers Yahoo serves no close for on ``blank_day``
    (the session by default); ``last`` = the last price per ticker. Returns the per-company results.
    """
    days = [d for d in (TUE, WED, THU, FRI) if d <= session]
    day = blank_day or session
    monkeypatch.setattr(IT, "fetch_submissions", lambda client, cik: _subs([]))
    out = IT.ingest_thesis(
        db,
        tid,
        allow_live=True,
        force_refresh=True,
        edgar_client=_FakeClient(),
        price_source=_FakePriceSource(
            lambda tk: _chart(days, day if tk in blank else None, (last or {}).get(tk))
        ),
        now=_night(session),
        gap_source=GapSource(_NoRanges(), tonight=file, scope=scope),
    )
    db.commit()
    return out


def _check(results, session, payloads=(), why=None) -> mc.MissingCloses:
    out = mc.run_missing_closes(
        results=[daily.ThesisRunResult(thesis_id=uuid.uuid4(), name="T", ingested=results)],
        asof=session,
        allow_live=True,
        started_at=_night(session),
        tenant_id=DATA_TENANT_ID,
        connect=connect,
        payloads=lambda: list(payloads),
        clock=lambda: 0.0,
        benchmark_why=why,
    )
    assert out.error is None and out.evaluated
    return out


def _cross(results, session, file, payloads=()) -> tc.TapeCrossCheck:
    out = tc.run_tape_crosscheck(
        results=[daily.ThesisRunResult(thesis_id=uuid.uuid4(), name="T", ingested=results)],
        asof=session,
        allow_live=True,
        grouped=tc.GroupedFetch(session, tc.STATUS_ON, None, file),
        tenant_id=DATA_TENANT_ID,
        connect=connect,
        payloads=lambda: list(payloads),
        clock=lambda: 0.0,
        tolerance=0.02,
    )
    assert out.error is None and out.evaluated
    return out


def _doc(out: mc.MissingCloses, *, catch_up: bool = False) -> dict:
    return {"status": "finished", "mode": "live", "catch_up": catch_up, **out.payload()}


@pytest.mark.parametrize("n_blank", [N // 2, N], ids=["half", "all"])
def test_a_night_of_blank_closes_is_filled_from_tonights_file(db, monkeypatch, basket, n_blank):
    tid, cos = basket
    tickers = [t for t, _ in cos]
    _walk(db, monkeypatch, tid, WED)
    bars = _count(db, "fact_price_eod")
    assert bars == 2 * N and _count(db, "price_bar_fill") == 0

    blank = tickers[:n_blank]
    walked = _walk(db, monkeypatch, tid, THU, blank=blank, file=_file(THU, tickers))
    assert _count(db, "fact_price_eod") == bars + N
    assert _count(db, "price_bar_fill") == n_blank
    for tk, sid in cos:  # every company's newest bar is tonight's, Yahoo's wherever it had one
        newest = max(stored_bars(db, sid, tenant_id=DATA_TENANT_ID).items())
        assert (newest[0], newest[1]["close"]) == (THU, Decimal("11.5" if tk in blank else "10"))
    db.commit()
    assert {r.ticker for r in walked if r.price_bars_filled == (THU,)} == set(blank)

    out = _check(walked, THU)
    assert out.missing == () and mc.short_night_line(out) is None and out.judged == N
    assert [t for _, t in out.filled] == blank
    line = mc.filled_night_line(out)
    assert line == (
        f"Yahoo had no close for Dec 17 for {n_blank} of {N} companies at the night's run; Massive.com's "
        "was stored, and that night's calls used it"
    )
    assert f"CLOSES FROM MASSIVE.COM — {line}" in mc.report_lines(out)
    assert mc.standing_filled_night([_doc(out)]) == line

    # the cross-check judges Yahoo's own answers (10 against the file's 11.5), never the file with itself
    cross = _cross(walked, THU, _file(THU, tickers))
    assert (cross.judged, cross.compared, cross.one_source) == (N, N - n_blank, n_blank)
    assert [r.ticker for r in cross.disagree] == tickers[n_blank:]
    assert tc.quiet_line(cross) == (
        f"Massive.com cross-check · Dec 17: 0 agree with Yahoo's close, {N - n_blank} disagree; "
        f"{n_blank} from Massive.com alone (no Yahoo price for that day)"
    )

    # the same night again: the tables do not grow, and the night still says what filled it
    again = _walk(db, monkeypatch, tid, THU, blank=blank, file=_file(THU, tickers))
    assert _count(db, "fact_price_eod") == bars + N and _count(db, "price_bar_fill") == n_blank
    assert _check(again, THU, [_doc(out)]).filled == out.filled
    # a catch-up that walks only one company keeps the night's count
    one = _check([r for r in again if r.ticker == tickers[-1]], THU, [_doc(out)])
    assert one.filled == out.filled and one.judged == N

    # the next night Yahoo serves the blank session: a new version each, the fill rows stay
    later = _walk(db, monkeypatch, tid, FRI, file=_file(FRI, tickers))
    assert _count(db, "fact_price_eod") == bars + 2 * N + n_blank
    assert _count(db, "price_bar_fill") == n_blank
    replaced = _cross(later, THU, _file(THU, tickers))  # Yahoo's close is the newest version again
    assert (replaced.compared, replaced.one_source) == (N, 0)
    clean = _check(later, FRI, [_doc(out)])
    assert clean.filled == () and mc.filled_line(clean) is None
    assert mc.standing_filled_night([_doc(clean), _doc(out)]) is None


def test_with_no_file_or_the_split_scope_the_night_stays_short(db, monkeypatch, basket):
    tid, cos = basket
    tickers = [t for t, _ in cos]
    _walk(db, monkeypatch, tid, WED)
    for kw in ({"file": None}, {"file": _file(THU, tickers), "scope": SCOPE_SPLIT}):
        walked = _walk(db, monkeypatch, tid, THU, blank=tickers, **kw)
        out = _check(walked, THU)
        assert len(out.missing) == N and out.filled == ()
        assert f"{N} of {N} companies had no close for Dec 17" in mc.short_night_line(out)
    assert _count(db, "price_bar_fill") == 0


def test_a_company_the_file_shows_no_trade_for_stays_missing(db, monkeypatch, basket):
    tid, cos = basket
    tickers = [t for t, _ in cos]
    _walk(db, monkeypatch, tid, WED)
    walked = _walk(db, monkeypatch, tid, THU, blank=tickers, file=_file(THU, tickers[1:]))
    out = _check(walked, THU)
    assert [m.ticker for m in out.missing] == tickers[:1] and len(out.filled) == N - 1


def _artifact(out: tc.TapeCrossCheck) -> dict:
    return {"status": "finished", "mode": "live", **out.payload()}


def test_a_half_blank_night_is_checked_by_Yahoos_last_price(db, monkeypatch, basket):
    """Half the closes blank: most last prices agree, one of them from a morning trade; one is yesterday's and
    one disagrees, which stays open past the fill until Yahoo's own close arrives."""
    tid, cos = basket
    tickers = [t for t, _ in cos]
    blank, (stale, wrong, early) = tickers[: N // 2], tickers[:3]
    four = datetime.combine(THU, time(16, 0, 2), tzinfo=timezone(timedelta(hours=-5)))
    last = {t: (10.0, four) for t in tickers}
    last |= {
        stale: (10.0, four - timedelta(days=1)),
        wrong: (12.0, four),
        early: (10.0, four.replace(hour=10)),
    }
    _walk(db, monkeypatch, tid, WED)
    file = _file(THU, tickers, close=10.0)
    walked = _walk(db, monkeypatch, tid, THU, blank=blank, file=file, last=last)
    bars, fills = _count(db, "fact_price_eod"), _count(db, "price_bar_fill")
    assert fills == N // 2
    cross = _cross(walked, THU, file)
    assert (_count(db, "fact_price_eod"), _count(db, "price_bar_fill")) == (bars, fills)
    assert (tc.agree_count(cross), cross.by_quote, cross.one_source) == (6, 4, 1)
    assert [(r.ticker, r.ours, r.by_quote) for r in cross.disagree] == [(wrong, 12.0, True)]
    assert cross.vendor_gap == () and cross.judged == N
    assert tc.quiet_line(cross) == (
        "Massive.com cross-check · Dec 17: 6 agree with Yahoo's close, 4 with its last price that day (it "
        "sent no close), 1 disagree; 1 from Massive.com alone (no Yahoo price for that day)"
    )

    # the stored close is Massive.com's own, so it does not settle the disagreement
    off = _file(FRI, [])
    docs = [_artifact(cross)]
    later = _cross([], FRI, off, docs)
    assert [(f.ticker, f.ours, f.session) for f in later.carried] == [(wrong, 12.0, THU)]
    docs.insert(0, _artifact(later))
    # Yahoo sends the close the next night, and it agrees
    _walk(db, monkeypatch, tid, FRI)
    assert _cross([], FRI, off, docs).carried == ()


# --- the benchmarks: the nightly's own leg, the same fill ----------------------------------------------------


def _bench_night(db, session, *, blank=(), file=None, scope=SCOPE_TONIGHT):
    """One night's benchmark leg: ``blank`` = the benchmarks Yahoo serves no close for tonight."""
    days = [d for d in (TUE, WED, THU, FRI) if d <= session]
    out = ingest_benchmarks(
        db,
        allow_live=True,
        force_refresh=True,
        source=_FakePriceSource(lambda tk: _chart(days, session if tk in blank else None)),
        window_sessions=10,
        now=_night(session),
        gap_source=GapSource(_NoRanges(), tonight=file, scope=scope),
    )
    assert [r.error for r in out] == [None, None]
    return {r.ticker: r for r in out}


def _bench_close(db, ticker):
    sid = benchmark_ids(db, tenant_id=DATA_TENANT_ID)[ticker]
    newest = max(stored_bars(db, sid, tenant_id=DATA_TENANT_ID).items())
    db.commit()
    return newest[0], newest[1]["close"]


def test_a_benchmarks_blank_close_is_filled_from_tonights_file(db):
    _bench_night(db, WED)
    assert _count(db, "fact_price_eod") == 4
    file = _file(THU, ["SPY", "IWM"])

    got = _bench_night(db, THU, blank=("SPY", "IWM"), file=file)
    assert all(r.filled_dates == (THU,) and r.bars_appended == 1 for r in got.values())
    assert _count(db, "fact_price_eod") == 6 and _count(db, "price_bar_fill") == 2
    for tk in BENCHMARKS:
        assert _bench_close(db, tk) == (THU, Decimal("11.5"))
    with db.cursor() as cur:  # each row names the version it explains
        cur.execute(
            "SELECT f.vendor_symbol, f.source, f.reason, f.raw_close, f.factor, p.close "
            "FROM price_bar_fill f JOIN fact_price_eod p ON p.security_id = f.security_id "
            "AND p.d = f.d AND p.recorded_at = f.bar_recorded_at ORDER BY 1"
        )
        rows = [tuple(r.values()) for r in cur.fetchall()]
    db.commit()
    close = Decimal("11.5")
    assert rows == [(t, "massive", "tonight", close, 1, close) for t in ("IWM", "SPY")]

    out = _check([], THU)
    assert out.benchmarks == out.benchmarks_filled == ("IWM", "SPY")
    assert mc.quiet_line(out).endswith(
        " · the SPY and IWM close came from Massive.com, because Yahoo had none"
    )

    # the same night again: nothing is added
    again = _bench_night(db, THU, blank=("SPY", "IWM"), file=file)
    assert all(r.filled_dates == () and r.bars_appended == 0 for r in again.values())
    assert _count(db, "fact_price_eod") == 6 and _count(db, "price_bar_fill") == 2

    # the next night Yahoo serves the blank session: its close is the newest version, the fill rows stay
    later = _bench_night(db, FRI, file=_file(FRI, ["SPY", "IWM"]))
    assert all((r.bars_appended, r.bars_restated) == (1, 1) for r in later.values())
    assert _count(db, "fact_price_eod") == 10 and _count(db, "price_bar_fill") == 2
    assert "Massive.com" not in mc.quiet_line(_check([], FRI))


@pytest.mark.parametrize("why", ["no_file", "not_in_file", "split_scope"])
def test_a_benchmark_the_file_cannot_fill_stays_missing_and_the_line_says_so(db, why):
    _bench_night(db, WED)
    file = None if why == "no_file" else _file(THU, [] if why == "not_in_file" else ["SPY", "IWM"])
    scope = SCOPE_SPLIT if why == "split_scope" else SCOPE_TONIGHT

    _bench_night(db, THU, blank=("SPY", "IWM"), file=file, scope=scope)
    assert _count(db, "fact_price_eod") == 4 and _count(db, "price_bar_fill") == 0
    assert mc.quiet_line(_check([], THU)).endswith(" · neither SPY nor IWM had one")


@pytest.mark.parametrize(
    ("case", "code", "words"),
    [
        ("no_row", "no_trade", "Massive.com's file shows no trade"),
        ("garbled", "unreadable", "the row in Massive.com's file could not be read"),
        ("stopped", "stopped_tape", "not filled: the stored prices had already stopped"),
        ("splits_only", "no_split", "the Massive.com fill is on for splits only"),
        ("no_tape", "no_tape", "not filled: no earlier price is stored"),
        ("fault", "fill_failed", "the Massive.com fill failed"),
        ("yahoo_down", "pull_failed", "the pull from Yahoo failed"),
        ("store_down", "store_failed", "storing the prices failed"),
        ("not_served", "file_not_served", "Massive.com had not served the night's file"),
        ("empty_file", "file_failed", "Massive.com's file could not be read"),
    ],
)
def test_the_line_says_why_a_benchmark_has_no_close(db, monkeypatch, case, code, words):
    """The real leg, the record and the line. A fault's own text never reaches the record."""
    if case != "no_tape":
        _bench_night(db, WED)
    file, status = _file(THU, [] if case in ("no_row", "garbled") else ["SPY", "IWM"]), "on"
    if case == "not_served":
        file, status = None, "not_served"
    if case == "empty_file":
        empty = SimpleNamespace(day=lambda d, **k: _file(d, []))
        got = tc.fetch_grouped(asof=THU, allow_live=True, enabled=True, source=empty)
        file, status = got.day, got.status
    if case == "garbled":
        file.unread.update(("SPY", "IWM"))
    gap = GapSource(
        _NoRanges(),
        tonight=file,
        scope=SCOPE_SPLIT if case == "splits_only" else SCOPE_TONIGHT,
        stale_days=1 if case == "stopped" else 5,
    )

    def _boom(*a, **k):
        raise RuntimeError("https://vendor.example/?apiKey=SECRET")

    if case == "fault":
        monkeypatch.setattr(GapSource, "plan", _boom)
    if case == "store_down":
        monkeypatch.setattr("pipeline.ingest_benchmarks.ingest_prices", _boom)
    days = [THU] if case == "no_tape" else [TUE, WED, THU]
    source = _FakePriceSource(_boom if case == "yahoo_down" else lambda tk: _chart(days, THU))
    results = ingest_benchmarks(
        db, source=source, window_sessions=10, now=_night(THU), gap_source=gap
    )
    why = mc.benchmark_reasons(results, no_fill=None, file_status=status)
    out = _check([], THU, why=why)
    assert out.benchmark_reasons == {"SPY": code, "IWM": code}
    assert mc.quiet_line(out).endswith(f" · neither SPY nor IWM had one ({words})")
    assert "SECRET" not in json.dumps(out.payload())
    assert _count(db, "price_bar_fill") == 0


def test_a_leg_that_raised_or_a_pass_with_no_fill_is_the_reason_for_both(monkeypatch):
    reasons = mc.benchmark_reasons
    assert set(reasons([], no_fill=None, file_status="on").values()) == {"refresh_failed"}
    ok = [BenchmarkResult(t, uuid.uuid4(), 0) for t in BENCHMARKS]
    assert reasons(ok, no_fill="no_key", file_status="on") == {"SPY": "no_key", "IWM": "no_key"}
    assert reasons(ok, no_fill=None, file_status="on") == {}

    settings = SimpleNamespace(price_gap_fill="off", price_session_source="yahoo")
    monkeypatch.setattr(gf, "get_settings", lambda: settings)
    assert gf.why_no_source() == gf.WHY_OFF
    settings.price_gap_fill = SCOPE_TONIGHT
    monkeypatch.setattr(gf, "default_bar_source", lambda: None)
    assert gf.why_no_source() == gf.WHY_NO_KEY
    monkeypatch.setattr(gf, "get_settings", lambda: SimpleNamespace())
    assert gf.why_no_source() == gf.WHY_NOT_STARTED


def test_one_benchmark_filled_and_the_other_missing_are_each_named(db):
    _bench_night(db, WED)
    _bench_night(db, THU, blank=("SPY", "IWM"), file=_file(THU, ["IWM"]))
    assert mc.quiet_line(_check([], THU)).endswith(
        " · SPY had none · the IWM close came from Massive.com, because Yahoo had none"
    )


def test_a_normal_night_leaves_the_benchmarks_on_yahoos_close(db):
    _bench_night(db, WED)
    _bench_night(db, THU, file=_file(THU, ["SPY", "IWM"]))
    assert _count(db, "fact_price_eod") == 6 and _count(db, "price_bar_fill") == 0
    assert _bench_close(db, "SPY") == (THU, Decimal("10"))
    assert mc.quiet_line(_check([], THU)) == (
        "Closing prices · all 0 companies had a close for Dec 17 at the night's run"
    )


def test_a_benchmark_is_not_filled_past_a_split_still_under_review(db):
    """The companies' refusal holds for a benchmark; the other one is still filled."""
    _bench_night(db, WED)
    split_repo.append_version(
        db,
        tenant_id=DATA_TENANT_ID,
        security_id=benchmark_ids(db, tenant_id=DATA_TENANT_ID)["SPY"],
        key_date=THU,
        values={
            "effective_date": THU,
            "ratio_from": Decimal(1),
            "ratio_to": Decimal(2),
            "status": "needs_review",
            "value_source": "both",
            "valid_from": THU,
        },
        action="detect",
        author="system:detect_splits",
    )
    db.commit()
    got = _bench_night(db, THU, blank=("SPY", "IWM"), file=_file(THU, ["SPY", "IWM"]))
    assert (got["SPY"].filled_dates, got["IWM"].filled_dates) == ((), (THU,))
    why = mc.benchmark_reasons(got.values(), no_fill=None, file_status="on")
    assert mc.quiet_line(_check([], THU, why=why)).endswith(
        " · SPY had none (not filled: a split is still under review)"
        " · the IWM close came from Massive.com, because Yahoo had none"
    )
    assert _count(db, "price_bar_fill") == 1


def test_a_late_fill_is_counted_apart_from_its_own_nights_fills(db, monkeypatch, basket):
    tid, cos = basket
    blank = cos[0][0]
    _walk(db, monkeypatch, tid, THU, blank=(blank,))
    out = IT.ingest_thesis(
        db,
        tid,
        allow_live=True,
        force_refresh=True,
        edgar_client=_FakeClient(),
        price_source=_FakePriceSource(
            lambda tk: _chart([TUE, WED, THU, FRI], THU if tk == blank else None)
        ),
        now=_night(FRI),
        gap_source=GapSource(
            _NoRanges(), reread=_file(THU, [t for t, _ in cos]), scope=SCOPE_TONIGHT
        ),
    )
    db.commit()
    assert {r.ticker: r.price_reread for r in out if r.price_reread} == {blank: gf.REREAD_FILLED}
    assert _count(db, "price_bar_fill") == 1 and IT.fills_of(out) == {}
    assert _check(out, THU).filled == ()


def test_a_failed_price_step_counts_its_update_as_skipped(db, monkeypatch, basket):
    tid, cos = basket
    blank = cos[0][0]
    _walk(db, monkeypatch, tid, THU, blank=(blank,), file=_file(THU, [t for t, _ in cos]))
    assert _count(db, "price_bar_fill") == 1

    def down(ticker):
        raise RuntimeError("yahoo 502")

    out = IT.ingest_thesis(
        db,
        tid,
        allow_live=True,
        force_refresh=True,
        edgar_client=_FakeClient(),
        price_source=_FakePriceSource(down),
        now=_night(FRI),
        gap_source=GapSource(_NoRanges(), reread=_file(THU, [t for t, _ in cos])),
    )
    db.commit()
    assert {r.ticker: r.price_reread for r in out if r.price_reread} == {blank: gf.REREAD_SKIPPED}
