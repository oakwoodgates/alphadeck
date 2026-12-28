"""Whose bar is stored for tonight's session: the pure rule (``session_pick``), then the same cases through the
company and benchmark price legs on the test database. Every company and price is made up; rows are counted in
the tables.
"""

from __future__ import annotations

import json
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal

import pytest

from domain.scopes import DATA_TENANT_ID
from domain.settings import get_settings
from domain.splits import ListedSplit
from ingest import CacheMiss
from ingest.massive_bars import parse_grouped
from ingest.prices import gap_fill as gf
from ingest.prices import ingest_security as isec
from ingest.prices import session_pick as sp
from ingest.prices import session_plan as plan_mod
from ingest.prices import vendor_read as vr
from ingest.prices.eod_loader import LastPrice, YahooBars
from ingest.prices.session_pick import AGREED, DISAGREED, HELD, ONE_SOURCE, Answer, Scales, pick
from pipeline import tape_crosscheck as tc
from pipeline.ingest_benchmarks import ingest_benchmarks
from pipeline.ingest_thesis import NameResult, price_skips
from pipeline.missing_closes import read_facts
from pipeline.price_session import price_session_run
from repositories import split_repo
from securities.benchmarks import benchmark_ids
from skips.kinds import PRICE_SESSION_HELD
from tests.ingest.test_vendor_read import (  # noqa: F401  (fixtures)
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

Y, M = sp.SOURCE_YAHOO, sp.SOURCE_MASSIVE
TOL = 0.02


# --- the rule -------------------------------------------------------------------------------------------------


def _split(frm, to=1, first=THU, status="confirmed"):
    return ListedSplit(
        key_date=first,
        effective_date=first,
        ratio_from=Decimal(str(frm)),
        ratio_to=Decimal(str(to)),
        status=status,
        sec_accession=None,
        version_id=1,
    )


def _pick(yahoo, massive, *, order=M, last=None, doubt=None, **scales):
    answers = {
        Y: (
            Answer(Y, "yahoo bar", yahoo, resends=True)
            if yahoo is not None
            else Answer(Y, price=last, resends=True)
        ),
        M: Answer(M, "massive bar" if massive is not None else None, massive, doubt=doubt),
    }
    got = pick([answers[s] for s in sp.ORDERS[order]], Scales(**scales), tolerance=TOL)
    assert (got.bar is None) == (got.source is None)
    return got.label, got.source


@pytest.mark.parametrize(
    ("yahoo", "massive", "scales", "label", "by_massive", "by_yahoo"),
    [
        (10.0, 10.1, {}, AGREED, M, Y),
        (10.0, 11.2, {}, DISAGREED, M, Y),  # 12%: first source's, whole
        (10.0, 14.4, {}, DISAGREED, M, Y),  # 44%: still under the size of a split
        (11.8, 1.18, {}, HELD, Y, Y),  # 10x, nothing listed
        (1.18, 11.8, {}, HELD, Y, Y),
        # 1:10 reverse: a listed factor turns the old price (1.18) into the new one (11.80)
        (11.8, 1.18, {"in_force": [_split(10)]}, AGREED, Y, Y),  # the file lacks it
        (1.18, 11.8, {"in_force": [_split(10)]}, AGREED, M, Y),  # Yahoo lacks it
        (11.8, 1.05, {"in_force": [_split(10)]}, HELD, Y, Y),  # 10x and 12% more
        (11.8, 1.151, {"in_force": [_split(10)]}, DISAGREED, Y, Y),  # 10x and 2.5% more
        # 3:2 forward: 15 becomes 10
        (10.0, 15.0, {"in_force": [_split(2, 3)]}, AGREED, Y, Y),
        (15.0, 10.0, {"in_force": [_split(2, 3)]}, AGREED, M, Y),
        (10.0, 15.0, {"waiting": [_split(2, 3)]}, HELD, Y, Y),
        (15.0, 10.0, {"waiting": [_split(2, 3)]}, HELD, Y, Y),
        (10.0, 15.0, {"moved": lambda: 1 / 1.5}, HELD, Y, Y),
        (15.0, 10.0, {"moved": lambda: 1.5}, HELD, Y, Y),
        (10.0, 15.0, {}, DISAGREED, M, Y),
        (10.0, 11.2, {"moved": lambda: 1.5}, DISAGREED, M, Y),  # nearer 1 than the move
        # 2x is the size of a split whether or not one is waiting
        (10.0, 20.0, {"in_force": [_split(1, 2)]}, AGREED, Y, Y),
        (20.0, 10.0, {"in_force": [_split(1, 2)]}, AGREED, M, Y),
        (10.0, 20.0, {}, HELD, Y, Y),
        (20.0, 10.0, {}, HELD, Y, Y),
        # two listed splits that undo each other cannot say who lacks which
        (11.8, 1.18, {"in_force": [_split(10), _split(1, 10)]}, HELD, Y, Y),
        # under a cent apart is no disagreement, but a split's size is asked first
        (0.01, 0.011, {}, AGREED, M, Y),
        (0.001, 0.002, {}, HELD, Y, Y),
    ],
)
def test_two_answers(yahoo, massive, scales, label, by_massive, by_yahoo):
    assert _pick(yahoo, massive, **scales) == (label, by_massive)
    assert _pick(yahoo, massive, order=Y, **scales) == (label, by_yahoo)


def test_one_answer_or_none():
    assert _pick(None, None) == (None, None)
    assert _pick(10.0, None) == (ONE_SOURCE, Y)
    assert _pick(None, 10.0) == (ONE_SOURCE, M)
    assert _pick(None, 10.0, doubt=gf.WHY_STOPPED_TAPE) == (None, None)
    assert _pick(10.0, 10.0, doubt=gf.WHY_STOPPED_TAPE) == (AGREED, M)  # with both it is no matter


def test_a_last_price_checks_and_is_never_stored():
    assert _pick(None, 10.0, last=10.1) == (AGREED, M)
    assert _pick(None, 10.0, last=11.2) == (DISAGREED, M)
    assert _pick(None, 10.0, last=100.0) == (HELD, None)
    assert _pick(None, None, last=10.0) == (None, None)
    # a listed split says which of the two is old: only Massive.com's own scale may be stored
    assert _pick(None, 11.8, last=1.18, in_force=[_split(10)]) == (AGREED, M)
    assert _pick(None, 1.18, last=11.8, in_force=[_split(10)]) == (HELD, None)


def test_a_third_source_is_one_more_entry():
    third = Answer("third", "third bar", 10.05)
    yahoo, massive = Answer(Y, "yahoo bar", 10.0, resends=True), Answer(M, "massive bar", 10.1)
    assert pick([third, massive, yahoo], Scales(), tolerance=TOL).source == "third"
    got = pick([Answer(M), third, yahoo], Scales(), tolerance=TOL)
    assert (got.label, got.source) == (AGREED, "third")
    # the first source lacks a listed split both others have
    new = [Answer(M, "massive bar", 100.0), Answer(Y, "yahoo bar", 100.0, resends=True)]
    got = pick([Answer("third", "third bar", 10.0), *new], Scales([_split(10)]), tolerance=TOL)
    assert (got.label, got.source, got.factors) == (AGREED, M, {"third": 10, M: 1, Y: 1})
    far = Answer(Y, "yahoo bar", 100.0, resends=True)
    got = pick([third, massive, far], Scales(), tolerance=TOL)
    assert (got.label, got.source) == (HELD, Y)


def test_the_history_is_asked_only_when_nothing_else_explains_the_gap():
    def never():
        raise AssertionError("read for nothing")

    for y, m in ((10.0, 10.1), (10.0, 100.0)):
        _pick(y, m, moved=never)
    _pick(11.8, 1.18, in_force=[_split(10)], moved=never)
    _pick(10.0, 15.0, waiting=[_split(2, 3)], moved=never)


# --- the price leg --------------------------------------------------------------------------------------------


@pytest.fixture
def source(monkeypatch):
    def use(name):
        monkeypatch.setenv("ALPHADECK_PRICE_SESSION_SOURCE", name)
        monkeypatch.delenv("ALPHADECK_PRICE_PROTECT_MASSIVE", raising=False)
        get_settings.cache_clear()

    use(M)
    yield use
    monkeypatch.undo()
    get_settings.cache_clear()


def _file(session, close, volume=5000, symbols=(TK,)):
    rows = [
        {"T": s, "o": close, "h": close + 1, "l": close / 2, "c": close, "v": volume}
        for s in symbols
    ]
    return parse_grouped(json.dumps({"status": "OK", "results": rows}), session=session)


class _Raises:
    def __init__(self, e):
        self.e = e

    def get_bars(self, *a, **k):
        raise self.e


class _Last(_Yahoo):
    """Yahoo with no close but a last price, traded at noon on ``on``."""

    def __init__(self, bars, price, on):
        super().__init__(bars)
        at = datetime.combine(on, time(12), tzinfo=timezone(timedelta(hours=-5)))
        self.last = LastPrice(price, at)

    def get_bars(self, *a, **k):
        return YahooBars(super().get_bars("x"), last_price=self.last)


def _gap(**kw):
    first = gf.massive_first()
    return gf.GapSource(None, scope=kw.pop("scope", gf.SCOPE_TONIGHT), session_first=first, **kw)


def _night_of(db, sec, session, *, file=None, yahoo=None, reread=None, **kw):  # noqa: F811
    got = isec.ingest_bars_for_security(
        db,
        sec,
        tenant_id=DATA_TENANT_ID,
        force_refresh=True,
        source=yahoo or _Yahoo(_bars(session, **kw)),
        now=_night(session),
        gap_source=_gap(tonight=file, reread=reread),
    )
    db.commit()
    return got


def _thursday(db, sec, massive, **kw):  # noqa: F811
    _night_of(db, sec, WED, file=_file(WED, 10.0))
    file = None if massive is None else _file(THU, massive)
    got = _night_of(db, sec, THU, file=file, **kw)
    return (got.session.label, got.session.source), got


def _close(db, sid, d=THU):
    try:
        return float(_stored(db, sid, d)["close"])
    except StopIteration:
        return None


def _counts(db, sid):
    tables = ("fact_price_eod", "price_bar_fill", "price_bar_vendor_read")
    return tuple(len(_rows(db, t, sid)) for t in tables)


def _again(db, sec, massive, **kw):  # noqa: F811
    """The same night run a second time stores nothing."""
    before = _counts(db, sec.id)
    got = _night_of(db, sec, THU, file=_file(THU, massive), **kw)
    assert got.total == 0 and _counts(db, sec.id) == before
    return got


def test_massives_bar_is_taken_whole_and_yahoos_answer_kept_beside_it(
    db, sec, source  # noqa: F811
):
    out, got = _thursday(db, sec, 10.1)
    assert out == (AGREED, M) and got.appended == 1
    row = _stored(db, sec.id, THU)
    assert [float(row[f]) for f in ("open", "high", "low", "close", "volume")] == [
        10.1,
        11.1,
        5.05,
        10.1,
        5000,
    ]
    fill = _rows(db, "price_bar_fill", sec.id)[-1]
    assert (fill["reason"], fill["factor"]) == (gf.REASON_SESSION, 1)
    assert _reads(db, sec.id)[-1] == (THU, 10.0)
    assert got.filled_dates == ()  # Yahoo had a close: no gap was filled
    facts = read_facts(
        db, session=THU, tenant_id=DATA_TENANT_ID, carried=(), listed=(), judged=[sec.id]
    )
    assert facts.filled == set()
    _again(db, sec, 10.1)


def test_a_disagreement_stores_the_first_sources_bar(db, sec, source):  # noqa: F811
    out, _ = _thursday(db, sec, 11.2)
    assert out == (DISAGREED, M) and _close(db, sec.id) == 11.2
    _again(db, sec, 11.2)


def test_an_unlisted_10x_gap_is_held_and_yahoos_bar_kept(db, sec, source):  # noqa: F811
    out, got = _thursday(db, sec, 100.0)
    assert out == (HELD, Y) and _close(db, sec.id) == 10.0
    (row,) = [s for s in price_skips(got, sec) if s.kind == PRICE_SESSION_HELD]
    assert row.accession == f"price of {TK} for 2026-12-17"
    assert row.reason == (
        "Yahoo's and Massive.com's prices are a split apart: Yahoo's price was kept"
    )
    assert _again(db, sec, 100.0).session.label == HELD


def test_a_listed_10x_split_yahoo_has_and_the_file_lacks_stores_yahoos(
    db, sec, source  # noqa: F811
):
    _night_of(db, sec, WED, file=_file(WED, 1.0), base=1.0)
    _list_split(db, sec, THU, 10)
    before = {d: 10.0 for d in DAYS}
    got = _night_of(db, sec, THU, file=_file(THU, 1.18), closes={**before, THU: 11.8})
    assert (got.session.label, got.session.source) == (AGREED, Y)
    assert _close(db, sec.id) == 11.8
    assert all(f["d"] != THU for f in _rows(db, "price_bar_fill", sec.id))


def test_a_listed_10x_split_yahoo_lacks_stores_massives_as_served(db, sec, source):  # noqa: F811
    _night_of(db, sec, WED, file=_file(WED, 1.0), base=1.0)
    _list_split(db, sec, THU, 10)
    got = _night_of(db, sec, THU, file=_file(THU, 11.8), base=1.0, closes={THU: 1.18})
    assert (got.session.label, got.session.source, got.session.factor) == (AGREED, M, 10)
    assert _close(db, sec.id) == 11.8
    fill = _rows(db, "price_bar_fill", sec.id)[-1]
    assert (fill["d"], fill["factor"]) == (THU, 1)
    # the two closes on record are on one scale
    kept = [r for r in _rows(db, "price_bar_vendor_read", sec.id) if r["d"] == THU][-1]
    assert (float(kept["close"]), float(kept["massive_close"])) == (1.18, 1.18)
    # and the cross-check reads them as agreeing
    name = NameResult(TK, sec.id, 0, 0, None, 0, tape_edge=THU)
    name.price_answer, name.price_session = got.answer, got.session
    run = type("R", (), {"ingested": [name], "tape_stale": ()})
    judged, _, _ = tc.names_of([run])
    listed = isec.listed_splits(db, sec.id, tenant_id=DATA_TENANT_ID)
    cross = tc.judge(
        session=THU,
        asof=THU,
        judged=judged,
        stale=(),
        stored={sec.id: 11.8},
        massive=_file(THU, 11.8),
        listed={sec.id: listed},
        tolerance=TOL,
        filled={sec.id},
    )
    assert (cross.compared, cross.disagree) == (1, ())


def _waiting(db, sec, first, frm, to, status):  # noqa: F811
    split_repo.append_version(
        db,
        tenant_id=DATA_TENANT_ID,
        security_id=sec.id,
        key_date=first,
        values={
            "effective_date": first,
            "ratio_from": Decimal(frm),
            "ratio_to": Decimal(to),
            "status": status,
            "value_source": "both",
            "valid_from": first,
        },
        action="detect",
        author="test",
    )
    db.commit()


@pytest.mark.parametrize("status", ["needs_review", "announced"])
def test_a_split_not_in_force_holds_a_gap_its_size(db, sec, source, status):  # noqa: F811
    _night_of(db, sec, WED, file=_file(WED, 10.0))
    _waiting(db, sec, FRI, 2, 3, status)
    got = _night_of(db, sec, THU, file=_file(THU, 15.0))
    assert (got.session.label, got.session.source) == (HELD, Y)


@pytest.mark.parametrize("status", ["needs_review", "announced"])
def test_the_evening_before_a_listed_split_yahoo_is_on_the_new_scale_already(
    db, sec, source, status  # noqa: F811
):
    """The open choice (``session_pick.on_one_scale``): Yahoo re-bases its close and its history an evening early
    and the file has the as-traded close. The night is held and the store follows Yahoo."""
    source(Y)
    _night_of(db, sec, WED, base=1.0)
    source(M)
    _waiting(db, sec, FRI, 10, 1, status)
    got = _night_of(db, sec, THU, file=_file(THU, 1.0), base=10.0)
    assert (got.session.label, got.session.source) == (HELD, Y)
    assert (_close(db, sec.id, WED), _close(db, sec.id)) == (10.0, 10.0)
    assert _again(db, sec, 1.0, base=10.0).session.label == HELD
    # on the first session's own night the two are on one scale
    got = _night_of(db, sec, FRI, file=_file(FRI, 10.0), base=10.0)
    assert (got.session.label, got.session.source) == (AGREED, M)


def test_a_history_yahoo_just_moved_holds_a_gap_its_size_on_both_runs(
    db, sec, source  # noqa: F811
):
    _night_of(db, sec, WED, file=None)
    moved = _bars(THU, base=15.0)
    for _ in range(2):
        got = _night_of(db, sec, THU, file=_file(THU, 10.0), yahoo=_Yahoo(moved))
        assert (got.session.label, got.session.source) == (HELD, Y)
        assert got.version_rows > 0
    assert _close(db, sec.id) == 15.0


def test_yahoo_blank_is_one_source_and_counts_as_a_filled_gap(db, sec, source):  # noqa: F811
    out, got = _thursday(db, sec, 11.0, closes={THU: None})
    assert out == (ONE_SOURCE, M) and got.filled_dates == (THU,)
    assert _rows(db, "price_bar_fill", sec.id)[-1]["reason"] == gf.REASON_TONIGHT
    _again(db, sec, 11.0, closes={THU: None})


@pytest.mark.parametrize(
    ("last", "on_day", "want"),
    [
        (11.1, THU, (AGREED, M)),
        (12.5, THU, (DISAGREED, M)),
        (110.0, THU, (HELD, None)),
        (110.0, WED, (ONE_SOURCE, M)),  # another day's trade is no answer
    ],
)
def test_yahoos_last_price_is_the_check_when_it_has_no_close(
    db, sec, source, last, on_day, want  # noqa: F811
):
    yahoo = _Last(_bars(THU, {THU: None}), last, on_day)
    out, got = _thursday(db, sec, 11.0, yahoo=yahoo)
    assert out == want
    assert _close(db, sec.id) == (11.0 if want[1] else None)
    held = [s for s in price_skips(got, sec) if s.kind == PRICE_SESSION_HELD]
    assert len(held) == (want[0] == HELD)
    assert all(s.reason.endswith("no price was stored") for s in held)
    _again(db, sec, 11.0, yahoo=yahoo)


@pytest.mark.parametrize("why", [gf.WHY_NO_FILE, gf.WHY_NO_TRADE, gf.WHY_UNREADABLE])
def test_no_answer_from_massive_stores_yahoos_and_counts_why(db, sec, source, why):  # noqa: F811
    _night_of(db, sec, WED, file=_file(WED, 10.0))
    bad = json.dumps({"status": "OK", "results": [{"T": TK, "c": "x", "v": 1}, {"T": "ZQOK", "o": 1, "h": 1, "l": 1, "c": 1, "v": 1}]})  # fmt: skip
    file = {
        gf.WHY_NO_FILE: None,
        gf.WHY_NO_TRADE: _file(THU, 11.0, volume=0),
        gf.WHY_UNREADABLE: parse_grouped(bad, session=THU),
    }[why]
    got = _night_of(db, sec, THU, file=file)
    assert (got.session.label, got.session.source, got.session.why) == (ONE_SOURCE, Y, why)
    assert _close(db, sec.id) == 10.0


def test_neither_source_stores_nothing(db, sec, source):  # noqa: F811
    out, got = _thursday(db, sec, None, closes={THU: None})
    assert out == (None, None) and got.total == 0 and _close(db, sec.id) is None


def test_a_lone_massive_bar_needs_a_live_tape_and_a_settled_scale(db, sec, source):  # noqa: F811
    _night_of(db, sec, DAYS[5], file=None)
    stopped = _bars(DAYS[5])
    got = _night_of(db, sec, THU, file=_file(THU, 11.0), yahoo=_Yahoo(stopped))
    assert (got.session.source, got.session.why) == (None, gf.WHY_STOPPED_TAPE)
    # with Yahoo's own bar beside it the tape restarts
    got = _night_of(db, sec, THU, file=_file(THU, 10.1))
    assert (got.session.label, got.session.source) == (AGREED, M)


def test_a_session_before_a_split_in_force_never_takes_massives_bar(db, sec, source):  # noqa: F811
    """After midnight the pass's day is the split's first session, and the store is on its scale."""
    _night_of(db, sec, WED, file=_file(WED, 1.0), base=1.0)
    _list_split(db, sec, FRI, 10)
    got = isec.ingest_bars_for_security(
        db,
        sec,
        tenant_id=DATA_TENANT_ID,
        force_refresh=True,
        source=_Yahoo(_bars(THU, base=10.0)),
        now=datetime.combine(FRI, time(0, 30), tzinfo=timezone(timedelta(hours=-5))),
        gap_source=_gap(tonight=_file(THU, 1.0)),
    )
    db.commit()
    assert (got.session.session, got.session.label, got.session.source) == (THU, AGREED, Y)
    assert _close(db, sec.id) == 10.0


class _Http(RuntimeError):
    def __init__(self, status):
        super().__init__(f"HTTP {status} for a url")
        self.response = type("R", (), {"status_code": status})


def test_a_yahoo_outage_loses_only_the_check(db, sec, source):  # noqa: F811
    _night_of(db, sec, WED, file=_file(WED, 10.0))
    down = _Raises(_Http(503))
    got = _night_of(db, sec, THU, file=_file(THU, 11.0), yahoo=down)
    assert (got.session.label, got.session.source, got.session.fault) == (ONE_SOURCE, M, "_Http")
    assert _close(db, sec.id) == 11.0 and got.filled_dates == ()
    assert _rows(db, "price_bar_fill", sec.id)[-1]["reason"] == gf.REASON_SESSION
    _again(db, sec, 11.0, yahoo=down)
    for file in (None, _file(FRI, 11.0, volume=0)):  # nothing stands in: the leg fails as before
        with pytest.raises(_Http):
            _night_of(db, sec, FRI, file=file, yahoo=down)
        db.rollback()


@pytest.mark.parametrize("fault", [_Http(404), CacheMiss("not cached")], ids=["404", "uncached"])
def test_a_symbol_yahoo_does_not_list_still_fails_the_leg(db, sec, source, fault):  # noqa: F811
    _night_of(db, sec, WED, file=_file(WED, 10.0))
    with pytest.raises(type(fault)):
        _night_of(db, sec, THU, file=_file(THU, 11.0), yahoo=_Raises(fault))
    db.rollback()


def test_with_yahoo_first_any_yahoo_fault_fails_the_leg(db, sec, source):  # noqa: F811
    source(Y)
    for status in (404, 503):
        with pytest.raises(_Http):
            _night_of(db, sec, THU, file=_file(THU, 11.0), yahoo=_Raises(_Http(status)))
        db.rollback()


def test_a_stored_yahoo_bar_is_replaced_once_even_by_an_equal_one(db, sec, source):  # noqa: F811
    source(Y)
    _night_of(db, sec, THU, file=_file(THU, 10.0))
    bars = _counts(db, sec.id)[0]
    source(M)
    got = _night_of(db, sec, THU, file=_file(THU, 10.0))
    assert (got.session.source, _counts(db, sec.id)[:2]) == (M, (bars + 1, 1))
    _again(db, sec, 10.0)


def test_back_on_yahoo_its_next_pull_replaces_the_bar(db, sec, source):  # noqa: F811
    _thursday(db, sec, 11.2)
    source(Y)
    got = _night_of(db, sec, FRI, file=_file(FRI, 11.2))
    assert (got.session.label, got.session.source) == (DISAGREED, Y)
    assert (_close(db, sec.id), _close(db, sec.id, FRI)) == (10.0, 10.0)
    assert not [s for s in price_skips(got, sec) if s.kind == PRICE_SESSION_HELD]


def test_a_held_night_with_yahoo_first_is_labeled_and_is_no_admin_row(
    db, sec, source  # noqa: F811
):
    source(Y)
    out, got = _thursday(db, sec, 100.0)
    assert out == (HELD, Y) and price_skips(got, sec) == ()


@pytest.mark.parametrize(
    ("again", "yahoo", "want", "close"),
    [
        (10.2, 10.0, gf.REREAD_UPDATED, 10.2),
        (101.0, 10.0, gf.REREAD_SPLIT, 10.1),
        (10.2, 101.0, gf.REREAD_SPLIT, 10.1),
    ],
    ids=["a_correction", "a_split_away", "yahoo_a_split_away"],
)
def test_the_re_read_leaves_a_bar_a_split_away_alone(
    db, sec, source, again, yahoo, want, close  # noqa: F811
):
    _thursday(db, sec, 10.1)
    got = _night_of(
        db, sec, FRI, file=_file(FRI, 10.0), reread=_file(THU, again), closes={THU: yahoo}
    )
    assert (got.reread, _close(db, sec.id)) == (want, close)


# --- the benchmarks, the reads and the run record -------------------------------------------------------------


def _bench(db, session, massive, yahoo=None, **kw):
    out = ingest_benchmarks(
        db,
        force_refresh=True,
        source=yahoo or _Yahoo(_bars(session, **kw)),
        window_sessions=10,
        now=_night(session),
        gap_source=_gap(tonight=_file(session, massive, symbols=("SPY", "IWM"))),
    )
    db.commit()
    return out


def test_the_benchmarks_follow_the_same_rule(db, source):
    _bench(db, WED, 10.0)
    ids = benchmark_ids(db, tenant_id=DATA_TENANT_ID)
    out = _bench(db, THU, 10.1)
    assert [(r.error, r.session.label, r.session.source, r.filled_dates, r.why) for r in out] == [
        (None, AGREED, M, (), None)
    ] * 2
    assert {_close(db, i) for i in ids.values()} == {10.1}
    before = _counts(db, ids["SPY"])
    _bench(db, THU, 10.1)
    assert _counts(db, ids["SPY"]) == before

    out = _bench(db, FRI, 100.0)
    assert {(r.session.label, r.session.source) for r in out} == {(HELD, Y)}
    assert {s.kind for r in out for s in r.ingest_skips} == {PRICE_SESSION_HELD}

    out = _bench(db, LATER[0], 10.3, yahoo=_Raises(_Http(503)))
    assert {(r.error, r.session.source, r.session.fault) for r in out} == {(None, M, "_Http")}
    out = _bench(db, LATER[1], 10.3, yahoo=_Raises(_Http(404)))
    assert {r.why for r in out} == {"pull_failed"}


def test_a_benchmark_whose_only_prices_are_a_split_apart_says_so(db, source):
    _bench(db, WED, 10.0)
    out = _bench(db, THU, 10.0, yahoo=_Last(_bars(THU, {THU: None}), 100.0, THU))
    assert {(r.why, r.bars_appended) for r in out} == {(sp.HELD_SPLIT_SIZED, 0)}


def test_the_files_are_read_for_the_rule_even_with_the_fill_and_the_check_off(monkeypatch, source):
    monkeypatch.setenv("ALPHADECK_PRICE_GAP_FILL", "off")
    monkeypatch.setenv("ALPHADECK_TAPE_CROSSCHECK", "false")
    monkeypatch.setattr(gf, "default_bar_source", lambda: object())

    class Files:
        def day(self, session, **k):
            return _file(session, 10.0)

        reread = day

    for name, status in ((M, tc.STATUS_ON), (Y, tc.STATUS_OFF)):
        source(name)
        got = tc.fetch_grouped(asof=THU, allow_live=True, source=Files())
        again = tc.fetch_reread(asof=THU, allow_live=True, source=Files())
        assert (got.status, again.status) == (status, status)
        gap = gf.default_gap_source(tonight=got.day, allow_live=True, reread=again.day)
        assert (gap is not None and gap.session_first) is (name == M)


def test_the_record_counts_each_company_once_and_names_only_the_held(db, sec, source):  # noqa: F811
    _, held = _thursday(db, sec, 100.0)
    a = NameResult(TK, sec.id, 0, 0, None, 0, price_seconds=0.1, price_session=held.session)
    run = price_session_run(
        [type("R", (), {"ingested": [a, a]})],
        tc.TapeCrossCheck(),
        _bench(db, THU, 10.1),
        session=THU,
        source=M,
        protecting=True,
    )
    block = run.payload()["price_session"]
    assert block["labels"] == {AGREED: 2, HELD: 1}
    assert block["stored"] == {M: 2, Y: 1}
    assert (block["reasons"], block["yahoo_faults"]) == ({sp.HELD_SPLIT_SIZED: 1}, {})
    assert block["held"] == [{"security_id": str(sec.id), "ticker": TK, "stored": Y}]


class _Unbounded:
    """The connection, with ``record_vendor_reads``'s read of the answers on record asked for all of them."""

    def __init__(self, conn):
        self.conn, self.hits = conn, 0

    def cursor(self):
        outer, cur = self, self.conn.cursor()

        class Cursor:
            def __enter__(self):
                cur.__enter__()
                return self

            def __exit__(self, *a):
                return cur.__exit__(*a)

            def execute(self, sql, params=None):
                if "FROM price_bar_vendor_read" in sql and "AND d >= %s" in sql:
                    outer.hits += 1
                    params = (*params[:-1], date(1900, 1, 1))
                return cur.execute(sql, params)

            def __getattr__(self, name):
                return getattr(cur, name)

        return Cursor()


def test_yahoos_answers_are_recorded_the_same_from_the_bounded_read(db, sec, source):  # noqa: F811
    for d, yahoo in ((WED, 10.0), (THU, None), (FRI, 10.0)):
        _night_of(db, sec, d, file=_file(d, 10.1), closes={d: yahoo, THU: None})
    # answers on record on both sides of the pull's first day, and a changed, a new and a blank one in it
    pull = [b for b in _bars(LATER[0], {THU: 12.0, FRI: 10.5}) if b["d"] >= THU]
    out = []
    for conn in (db, _Unbounded(db)):
        vr.record_vendor_reads(conn, sec.id, pull, tenant_id=DATA_TENANT_ID)
        with db.cursor() as cur:
            cur.execute(
                "SELECT d, close, volume, massive_close FROM price_bar_vendor_read "
                "WHERE security_id = %s ORDER BY d, recorded_at, close",
                (sec.id,),
            )
            out.append(cur.fetchall())
        db.rollback()
    assert conn.hits == 1
    assert out[0] == out[1]
    assert {r["d"] for r in out[0]} >= {WED, THU, FRI} and len(out[0]) > 3


def test_the_thresholds_are_the_ones_the_split_checks_already_use():
    import inspect

    text = inspect.getsource(sp) + inspect.getsource(plan_mod)
    for number in ("1.8", "0.03", "1.03", "0.02", "1.045", "0.8"):
        assert number not in text
