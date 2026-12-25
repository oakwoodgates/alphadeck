"""The previous session's Massive.com file read again: the cache's two copies, the price leg and the benchmark
leg on the test database, and the counts. Every company and price is made up; rows are counted in the tables.
"""

from __future__ import annotations

import json
import uuid
from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest

from db.session import connect
from domain.scopes import DATA_TENANT_ID
from ingest import CacheMiss
from ingest import massive_bars as mb
from ingest.massive_bars import parse_grouped
from ingest.prices import gap_fill as gf
from ingest.prices import ingest_security as isec
from ingest.prices import vendor_read as vr
from ingest.prices.eod_loader import ingest_prices
from pipeline import massive_reread as mr
from pipeline import tape_crosscheck as tc
from pipeline.ingest_benchmarks import ingest_benchmarks
from securities.benchmarks import benchmark_ids
from tests.ingest.test_vendor_read import (
    DAYS,
    FRI,
    LATER,
    THU,
    TK,
    WED,
    _bars,
    _list_split,
    _night,
    _reads,
    _rows,
    _stored,
    _Yahoo,
    sec,
)

__all__ = ["sec"]  # the fixture

MON = LATER[0]


def _file(session: date, close=10.5, volume=5000, symbols=(TK,)):
    rows = [{"T": s, "o": close, "h": close, "l": close, "c": close, "v": volume} for s in symbols]
    return parse_grouped(json.dumps({"status": "OK", "results": rows}), session=session)


class _NoRanges:
    def bars(self, *a, **k):
        raise AssertionError("the re-read costs no range read")


def _pull(db, sec, session, *, file=None, reread=None, scope=gf.SCOPE_TONIGHT, bars=None, **kw):
    got = isec.ingest_bars_for_security(
        db,
        sec,
        tenant_id=DATA_TENANT_ID,
        force_refresh=True,
        source=_Yahoo(_bars(session, **kw) if bars is None else bars),
        now=_night(session),
        gap_source=gf.GapSource(_NoRanges(), tonight=file, reread=reread, scope=scope),
    )
    db.commit()
    return got


def _filled_thursday(db, sec):
    _pull(db, sec, WED)
    assert _pull(db, sec, THU, closes={THU: None}, file=_file(THU)).filled_dates == (THU,)


def _counts(db, sid):
    return tuple(len(_rows(db, t, sid)) for t in ("fact_price_eod", "price_bar_fill"))


@pytest.fixture(params=[True, False], ids=["protected", "unprotected"])
def protect(request, monkeypatch):
    monkeypatch.setattr(vr, "protecting", lambda: request.param)
    return request.param


@pytest.fixture
def protected(monkeypatch):
    monkeypatch.setattr(vr, "protecting", lambda: True)


# --- a stored Massive.com bar ---------------------------------------------------------------------------------


@pytest.mark.parametrize(("close", "volume"), [(10.5, 4990), (10.6, 5000)], ids=["volume", "close"])
def test_a_changed_bar_is_one_new_version_with_its_own_fill_row(db, sec, protect, close, volume):
    _filled_thursday(db, sec)
    bars, fills = _counts(db, sec.id)
    again = _file(THU, close, volume)

    got = _pull(db, sec, FRI, closes={THU: None}, reread=again)
    assert (got.reread, got.appended, got.reversioned) == (gf.REREAD_UPDATED, 1, 1)
    assert got.filled_dates == ()
    assert _counts(db, sec.id) == (bars + 2, fills + 1)  # Friday's own bar and the update
    row, fill = _stored(db, sec.id, THU), _rows(db, "price_bar_fill", sec.id)[-1]
    assert (row["close"], row["volume"]) == (Decimal(str(close)), volume)
    assert (fill["raw_close"], fill["raw_volume"], fill["factor"]) == (row["close"], volume, 1)
    assert (fill["bar_recorded_at"], fill["reason"]) == (row["recorded_at"], gf.REASON_TONIGHT)
    held = vr.protected_closes(db, sec.id, tenant_id=DATA_TENANT_ID)
    assert held == ({THU: row["close"]} if protect else {})

    rerun = _pull(db, sec, FRI, closes={THU: None}, reread=again)
    assert (rerun.reread, rerun.total) == (gf.REREAD_UNCHANGED, 0)
    assert _counts(db, sec.id) == (bars + 2, fills + 1)


@pytest.mark.parametrize(
    ("reread", "want"),
    [
        (_file(THU), gf.REREAD_UNCHANGED),
        (_file(THU, symbols=("ZQOTHER",)), gf.REREAD_NO_BAR),
        (_file(THU, volume=0), gf.REREAD_NO_BAR),
        (None, None),  # the re-read failed
    ],
    ids=["no_change", "not_in_the_file", "no_volume", "failed"],
)
def test_nothing_is_written_when_the_re_read_brings_nothing(db, sec, protect, reread, want):
    _filled_thursday(db, sec)
    bars, fills = _counts(db, sec.id)
    got = _pull(db, sec, FRI, closes={THU: None}, reread=reread)
    assert (got.reread, got.reversioned) == (want, 0)
    assert _counts(db, sec.id) == (bars + 1, fills)


def test_a_session_with_a_split_after_it_is_left_alone(db, sec, protect):
    _filled_thursday(db, sec)
    _list_split(db, sec, FRI, 2)
    bars, fills = _counts(db, sec.id)
    # Yahoo has not re-based yet: nothing but the count and tonight's bar
    got = _pull(db, sec, FRI, closes={THU: None, FRI: 20.0}, reread=_file(THU, volume=9000))
    assert got.reread == gf.REREAD_SPLIT
    assert _counts(db, sec.id) == (bars + 1, fills)
    assert _stored(db, sec.id, THU)["volume"] == 5000


def test_a_history_that_moved_by_an_unlisted_factor_keeps_the_bars_stamp(db, sec, protected):
    """The kept bar is rescaled later by how far its neighbors moved since it was stored: a new version tonight
    would hide that move."""
    _filled_thursday(db, sec)
    before = _stored(db, sec.id, THU)
    doubled = {d: 20.0 for d in DAYS if d < THU}
    got = _pull(
        db, sec, FRI, closes=doubled | {THU: None, FRI: 20.0}, reread=_file(THU, volume=9000)
    )
    assert got.protected_unlisted == 1 and got.reread == gf.REREAD_SPLIT
    assert _stored(db, sec.id, THU) == before


def test_yahoos_own_bar_is_never_touched(db, sec, protect):
    """Yahoo's close replaced the fill, tonight or before; or the bar was Yahoo's all along."""
    _filled_thursday(db, sec)
    if protect:
        ingest_prices(db, sec.id, _bars(THU)[-1:], tenant_id=DATA_TENANT_ID, rescale=True)
        db.commit()
    got = _pull(db, sec, FRI, closes={THU: 10.0}, reread=_file(THU, 99.0))
    assert got.reread is None and float(_stored(db, sec.id, THU)["close"]) == 10.0
    got = _pull(db, sec, MON, reread=_file(FRI, 99.0))
    assert got.reread is None and float(_stored(db, sec.id, FRI)["close"]) == 10.0


def test_a_protected_bars_update_is_the_close_yahoos_answer_is_kept_beside(db, sec, protected):
    _filled_thursday(db, sec)
    got = _pull(db, sec, FRI, closes={THU: 14.0}, reread=_file(THU, 11.0))
    assert got.reread == gf.REREAD_UPDATED
    assert _reads(db, sec.id) == [(THU, None), (THU, 14.0)]
    last = _rows(db, "price_bar_vendor_read", sec.id)[-1]
    assert (last["close"], last["massive_close"]) == (14, 11)
    assert float(_stored(db, sec.id, THU)["close"]) == 11.0


# --- a late symbol --------------------------------------------------------------------------------------------


@pytest.mark.parametrize("scope", gf.SCOPES)
def test_a_late_symbol_is_filled_under_tonight_and_all_only(db, sec, protect, scope):
    _pull(db, sec, WED)
    _pull(db, sec, THU, closes={THU: None}, file=_file(THU, symbols=("ZQOTHER",)))
    bars, fills = _counts(db, sec.id)
    n = 1 if scope in (gf.SCOPE_TONIGHT, gf.SCOPE_ALL) else 0

    blank = [b for b in _bars(FRI) if b["d"] != THU]
    got = _pull(db, sec, FRI, bars=blank, reread=_file(THU), scope=scope)
    assert (got.reread, got.filled_dates) == (gf.REREAD_FILLED if n else None, ())
    assert _counts(db, sec.id) == (bars + 1 + n, fills + n)
    if n:
        assert _rows(db, "price_bar_fill", sec.id)[-1]["reason"] == gf.REASON_REREAD
        assert _pull(db, sec, FRI, bars=blank, reread=_file(THU), scope=scope).total == 0
        assert _counts(db, sec.id) == (bars + 1 + n, fills + n)


def test_a_late_fill_keeps_every_refusal(db, sec):
    late = _file(FRI)
    # no earlier price
    got = _pull(db, sec, MON, bars=_bars(MON)[-1:], reread=late)
    assert (got.reread, got.appended) == (None, 1)
    sessions = {"fresh": [], "sessions": [FRI, MON], "symbol": TK, "split_window": 20}
    kw = sessions | {"scope": gf.SCOPE_TONIGHT, "massive": late_bars(late), "tonight": MON}

    def why(stored, in_force=(), **more):
        plan = gf.plan_fill(
            stored=stored, in_force=list(in_force), late=FRI, stale_days=5, **(kw | more)
        )
        assert not plan.fills
        return {r.d: r.why for r in plan.refused}[FRI]

    near, old = {THU: {}}, {date(2026, 12, 1): {}}
    assert why(old) == gf.WHY_STOPPED_TAPE
    split = SimpleNamespace(effective_date=MON)
    assert why(near, [split]) == gf.WHY_BEFORE_SPLIT
    assert why(near, pending=[SimpleNamespace(effective_date=FRI)]) == gf.WHY_PENDING_SPLIT


def late_bars(day):
    return {day.session: day.get(TK)}


# --- the benchmarks -------------------------------------------------------------------------------------------


def test_the_benchmarks_follow_the_re_read_from_the_files_alone(db, monkeypatch):
    monkeypatch.setattr(vr, "protecting", lambda: False)

    def night(session, blank=(), **files):
        out = ingest_benchmarks(
            db,
            force_refresh=True,
            source=_Yahoo(_bars(session, {d: None for d in blank})),
            window_sessions=10,
            now=_night(session),
            gap_source=gf.GapSource(_NoRanges(), scope=gf.SCOPE_TONIGHT, **files),
        )
        assert [(r.error, r.fill_error) for r in out] == [(None, None)] * 2
        return {r.reread for r in out}, {r.filled_dates for r in out}

    both = ("SPY", "IWM")
    night(WED)
    assert night(THU, [THU], tonight=_file(THU, symbols=both)) == ({None}, {(THU,)})
    spy = benchmark_ids(db, tenant_id=DATA_TENANT_ID)["SPY"]
    changed = _file(THU, volume=4000, symbols=both)
    bars, fills = _counts(db, spy)
    assert night(FRI, [THU, FRI], reread=changed) == ({gf.REREAD_UPDATED}, {()})
    assert _counts(db, spy) == (bars + 1, fills + 1)
    assert night(FRI, [THU, FRI], reread=changed) == ({gf.REREAD_UNCHANGED}, {()})
    assert _counts(db, spy) == (bars + 1, fills + 1)
    # Friday's hole is filled from its re-read on Monday
    assert night(MON, [THU, FRI], reread=_file(FRI, symbols=both)) == ({gf.REREAD_FILLED}, {()})
    assert _rows(db, "price_bar_fill", spy)[-1]["reason"] == gf.REASON_REREAD


class _Down:
    def get_bars(self, *a, **k):
        raise RuntimeError("yahoo 502")


def test_a_failed_benchmark_pull_counts_its_update_as_skipped(db, monkeypatch):
    monkeypatch.setattr(vr, "protecting", lambda: False)
    both = ("SPY", "IWM")

    def night(session, source, **files):
        gaps = gf.GapSource(_NoRanges(), scope=gf.SCOPE_TONIGHT, **files)
        out = ingest_benchmarks(
            db, force_refresh=True, source=source, now=_night(session), gap_source=gaps
        )
        return {r.reread for r in out}

    night(WED, _Yahoo(_bars(WED)))
    night(THU, _Yahoo(_bars(THU, {THU: None})), tonight=_file(THU, symbols=both))
    assert night(FRI, _Down(), reread=_file(THU, volume=1, symbols=both)) == {gf.REREAD_SKIPPED}
    assert night(FRI, _Down(), reread=_file(WED, symbols=both)) == {None}  # Yahoo's own bar


# --- the file and its two copies ------------------------------------------------------------------------------


def _source(tmp_path, bodies):
    asked = []

    def fetch(url):
        asked.append(url)
        got = bodies.pop(0)
        if isinstance(got, Exception):
            raise got
        return json.dumps({"status": "OK", "results": got})

    src = mb.MassiveBarSource(api_key="k", cache_dir=tmp_path, fetch=fetch, today=lambda: FRI)
    return src, asked


def _row(v, sym=TK):
    return {"T": sym, "o": 1, "h": 1, "l": 1, "c": 1, "v": v}


def test_the_re_read_is_one_request_kept_beside_the_first_and_every_reader_then_gets_it(tmp_path):
    src, asked = _source(tmp_path, [[_row(100)], [_row(90)]])
    assert src.day(THU, allow_live=True).get(TK).volume == 100
    again = src.reread(THU, allow_live=True)
    assert (again.get(TK).volume, again.live, again.first_read) == (90, True, False)
    assert sorted(p.name for p in tmp_path.iterdir()) == [f"{THU}.json", f"{THU}.reread.json"]
    kept = src.reread(THU, allow_live=True)
    assert (kept.get(TK).volume, kept.live, len(asked)) == (90, False, 2)
    assert src.day(THU, allow_live=False).get(TK).volume == 90
    (tmp_path / f"{THU}.reread.json").write_text("not json", encoding="utf-8")
    assert src.day(THU, allow_live=False).get(TK).volume == 100


def test_a_file_never_read_on_its_night_says_so_and_a_failed_or_empty_one_keeps_nothing(tmp_path):
    src, asked = _source(tmp_path, [mb.MassiveBarsError("HTTP 500"), [], [_row(90)]])
    with pytest.raises(mb.MassiveBarsError):
        src.reread(THU, allow_live=True)
    assert src.reread(THU, allow_live=True).bars == {} and list(tmp_path.iterdir()) == []
    with pytest.raises(CacheMiss):
        src.reread(THU, allow_live=False)
    assert src.reread(THU, allow_live=True).first_read is True
    assert src.reread(THU, allow_live=True).first_read is True and len(asked) == 3


def test_an_old_re_read_is_pruned(tmp_path):
    old = tmp_path / f"{FRI - timedelta(days=31)}.reread.json"
    old.write_text("{}", encoding="utf-8")
    src, _ = _source(tmp_path, [[_row(1)]])
    src.day(FRI, allow_live=True)
    assert not old.exists()


@pytest.mark.parametrize(
    ("asof", "want"),
    [
        (date(2026, 12, 21), date(2026, 12, 18)),  # a Monday reads Friday's
        (date(2026, 12, 28), date(2026, 12, 24)),  # past Christmas and a weekend
        (date(2026, 12, 18), date(2026, 12, 17)),
    ],
)
def test_the_previous_session_is_the_market_calendars(monkeypatch, asof, want):
    monkeypatch.setattr(tc, "get_settings", lambda: SimpleNamespace(price_gap_fill="tonight"))
    asked = []

    class Src:
        def reread(self, session, *, allow_live):
            asked.append(session)
            return _file(session)

    got = tc.fetch_reread(asof=asof, allow_live=True, source=Src())
    assert asked == [want] and (got.session, got.status) == (want, tc.STATUS_ON)


@pytest.mark.parametrize(
    ("answer", "status"),
    [
        (mb.MassiveBarsError("HTTP 500"), tc.STATUS_FAILED),
        (mb.NotServedYet("not yet"), tc.STATUS_NOT_SERVED),
        (CacheMiss("none"), tc.STATUS_UNCACHED),
        (_file(THU, symbols=()), tc.STATUS_FAILED),
    ],
)
def test_a_re_read_that_brings_nothing_is_a_status_and_a_quiet_line(monkeypatch, answer, status):
    monkeypatch.setattr(tc, "get_settings", lambda: SimpleNamespace(price_gap_fill="tonight"))

    class Src:
        def reread(self, session, *, allow_live):
            if isinstance(answer, Exception):
                raise answer
            return answer

    got = tc.fetch_reread(asof=FRI, allow_live=True, source=Src())
    assert (got.status, got.day) == (status, None)
    run = mr.reread_run(got, [], [], tc.TapeCrossCheck())
    assert mr.reread_line(run.payload()[mr.KEY]) == (
        "Massive.com re-read · the file for Dec 17 could not be read again; no stored close was changed by it"
    )


def test_with_the_fill_off_nothing_is_asked_for_or_said(monkeypatch):
    monkeypatch.setattr(tc, "get_settings", lambda: SimpleNamespace(price_gap_fill="off"))
    got = tc.fetch_reread(asof=FRI, allow_live=True, source=object())
    run = mr.reread_run(got, [], [], tc.TapeCrossCheck())
    assert got.status == tc.STATUS_OFF and mr.reread_line(run.payload()[mr.KEY]) is None
    assert mr.reread_line(None) is None


# --- the cross-check ------------------------------------------------------------------------------------------


def _finding(sid, session=THU, *, kind="disagree", ours=14.0, massive=10.5, by_quote=False):
    return tc.OpenFinding(
        sid,
        TK,
        TK,
        ours=ours,
        massive=massive,
        ratio=None if ours is None else ours / massive,
        by_quote=by_quote,
        kind=kind,
        session=session,
        raw=massive,
    )


def _carried(finding, reread):
    """The finding through the next pass's re-check on the test database, off a real run record."""
    first = tc.TapeCrossCheck(carried=(finding,), carried_ok=True)
    doc = json.loads(json.dumps({"status": "finished", "mode": "live", **first.payload()}))
    out = tc.run_tape_crosscheck(
        results=[],
        asof=FRI,
        allow_live=True,
        grouped=tc.GroupedFetch(FRI, tc.STATUS_FAILED),
        tenant_id=DATA_TENANT_ID,
        connect=connect,
        payloads=lambda: [doc],
        clock=lambda: 0.0,
        tolerance=0.02,
        protecting=vr.protecting(),
        reread=reread,
    )
    assert out.carried_error is None
    return out


def _judged(out):
    return out.reread_changed, out.reread_closed, [(f.raw, f.first_raw) for f in out.carried]


def test_yahoos_stored_close_is_judged_again_on_the_changed_close(db, sec):
    _pull(db, sec, THU, closes={THU: 14.0})
    f = _finding(sec.id)
    assert _judged(_carried(f, None)) == (0, 0, [(10.5, None)])
    assert _judged(_carried(f, _file(THU, 10.5, 9000))) == (0, 0, [(10.5, None)])
    still = _carried(f, _file(THU, 11.0))
    assert _judged(still) == (1, 0, [(11.0, 10.5)])
    assert still.carried[0].ratio == pytest.approx(14 / 11)
    # the same file on a re-run changes nothing more, and the first close stays named
    assert _judged(_carried(still.carried[0], _file(THU, 11.0))) == (0, 0, [(11.0, 10.5)])
    assert _judged(_carried(f, _file(THU, 14.0))) == (1, 1, [])
    assert _judged(_carried(f, _file(WED, 14.0))) == (0, 0, [(10.5, None)])  # another session's


@pytest.mark.parametrize("close", [10.5, 12.0, 14.0])
def test_a_re_read_never_settles_a_finding_on_a_bar_that_is_massives_own(db, sec, protect, close):
    """The stored bar follows the re-read, so the two always agree: that is no answer from Yahoo."""
    _filled_thursday(db, sec)
    reread = _file(THU, close)
    _pull(db, sec, FRI, closes={THU: None}, reread=reread)
    assert float(_stored(db, sec.id, THU)["close"]) == close
    f = _finding(sec.id, by_quote=True)
    out = _carried(f, reread)
    assert _judged(out) == (0, 0, [(close, None if close == 10.5 else 10.5)])
    got = out.carried[0]
    assert (got.ours, got.massive) == (pytest.approx(14.0), close) and got.by_quote
    assert _judged(_carried(got, reread)) == _judged(out)


def test_a_last_price_never_closes_a_finding_yahoos_own_close_still_disagrees_with(db, sec):
    """Yahoo's close replaced the fill tonight and disagrees; its last price agrees with the re-read."""
    found = _finding(sec.id, by_quote=True)
    _filled_thursday(db, sec)
    _pull(db, sec, FRI, closes={THU: 12.0}, reread=_file(THU, 14.0))
    assert float(_stored(db, sec.id, THU)["close"]) == 12.0
    out = _carried(found, _file(THU, 14.0))
    assert _judged(out) == (1, 0, [(14.0, 10.5)])
    assert (out.carried[0].ours, out.carried[0].by_quote) == (12.0, False)
    # and Yahoo's close agreeing is what closes it, whatever the last price said
    assert _judged(_carried(found, _file(THU, 12.0))) == (1, 1, [])


def test_nor_when_yahoos_close_is_only_recorded_beside_the_bar(db, sec, protected):
    _filled_thursday(db, sec)
    _pull(db, sec, FRI, closes={THU: 12.0}, reread=_file(THU, 14.0))
    out = _carried(_finding(sec.id, by_quote=True), _file(THU, 14.0))
    assert _judged(out) == (1, 0, [(14.0, 10.5)])
    assert out.carried[0].ours == pytest.approx(12.0) and not out.carried[0].by_quote


def test_a_bar_the_pass_did_not_update_leaves_its_finding_as_found(db, sec, protect):
    _filled_thursday(db, sec)
    f = _finding(sec.id, by_quote=True)
    assert _judged(_carried(f, _file(THU, 12.0))) == (0, 0, [(10.5, None)])


def test_a_last_price_with_no_stored_bar_is_judged_again(db, sec):
    _pull(db, sec, THU, closes={THU: None})
    f = _finding(sec.id, by_quote=True)
    still = _carried(f, _file(THU, 11.0))
    assert _judged(still) == (1, 0, [(11.0, 10.5)])
    assert still.carried[0].ours == pytest.approx(14.0)
    assert _judged(_carried(f, _file(THU, 14.0))) == (1, 1, [])


def test_yahoos_recorded_close_beside_the_bar_still_settles_it(db, sec, protected):
    _filled_thursday(db, sec)
    f = _finding(sec.id, by_quote=True)
    _pull(db, sec, FRI, closes={THU: 14.0}, reread=_file(THU, 11.0))
    out = _carried(f, _file(THU, 11.0))
    assert _judged(out) == (1, 0, [(11.0, 10.5)])
    assert out.carried[0].ours == pytest.approx(14.0) and not out.carried[0].by_quote


def test_a_missing_close_leaves_once_the_re_read_fills_it(db, sec):
    _pull(db, sec, THU, closes={THU: None})
    f = _finding(sec.id, kind="vendor_gap", ours=None)
    reread = _file(THU, 11.0)
    assert len(_carried(f, reread).carried) == 1
    _pull(db, sec, FRI, closes={THU: None}, reread=reread)
    assert _judged(_carried(f, reread)) == (0, 0, [])


# --- the counts -----------------------------------------------------------------------------------------------


def test_the_run_counts_each_company_once_and_the_line_says_what_changed():
    a, b, c, d, e = (uuid.uuid4() for _ in range(5))

    def walk(sid, got):
        return SimpleNamespace(security_id=sid, price_reread=got)

    theses = [
        SimpleNamespace(ingested=[walk(a, gf.REREAD_UPDATED), walk(b, gf.REREAD_FILLED)]),
        SimpleNamespace(ingested=[walk(a, gf.REREAD_UNCHANGED), walk(c, gf.REREAD_SPLIT)]),
        SimpleNamespace(
            ingested=[walk(d, None), walk(a, gf.REREAD_SKIPPED), walk(e, gf.REREAD_SKIPPED)]
        ),
    ]
    bench = [SimpleNamespace(security_id=d, reread=gf.REREAD_NO_BAR)]
    cross = tc.TapeCrossCheck(reread_changed=2, reread_closed=1)
    file = _file(THU)
    run = mr.reread_run(tc.GroupedFetch(THU, tc.STATUS_ON, day=file), theses, bench, cross)
    block = run.payload()[mr.KEY]
    assert [block[k] for k in ("updated", "filled", "split", "no_bar", "unchanged")] == [
        1,
        1,
        1,
        1,
        0,
    ]
    assert mr.reread_line(block) == (
        "Massive.com re-read · the file for Dec 17 was read again: 1 stored bar(s) updated, 1 late close(s) "
        "filled, 1 left alone (a split since, or a move no listed split explains), 1 left alone (no usable bar "
        "in the file), 1 skipped (the company's price step failed), 2 open disagreement(s) judged on a changed close, 1 closed"
    )
    file.first_read = True
    run = mr.reread_run(tc.GroupedFetch(THU, tc.STATUS_ON, day=file), [], [], tc.TapeCrossCheck())
    assert run.payload()[mr.KEY]["first_read"] is True
    assert "was read for the first time (it was not read on its own night)" in mr.reread_line(
        run.payload()[mr.KEY]
    )
