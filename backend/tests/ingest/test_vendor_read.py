"""A protected Massive.com bar, through the real price legs on the test database: Yahoo's answer is kept beside it
and never replaces it. Every company and price is made up; rows are counted in the tables.
"""

from __future__ import annotations

import json
import uuid
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from fractions import Fraction

import pytest

from db.session import connect
from domain.scopes import DATA_TENANT_ID
from domain.security import Security
from domain.trading_days import is_scheduled_day
from ingest.massive_bars import parse_grouped
from ingest.prices import ingest_security as isec
from ingest.prices import vendor_read as vr
from ingest.prices.eod_loader import ingest_prices, stored_rows
from ingest.prices.gap_fill import SCOPE_TONIGHT, FillBar, GapSource
from pipeline import detect_splits as ds
from pipeline import repair_split_basis as rsb
from pipeline import tape_crosscheck as tc
from pipeline.backfill_splits import tapes_at
from pipeline.ingest_benchmarks import ingest_benchmarks
from pipeline.repair_benchmark_bars import PROTECTED, repair_bars
from repositories import split_repo
from securities.benchmarks import benchmark_ids

TK = "ZQPB"
WED, THU, FRI = (date(2026, 12, d) for d in (16, 17, 18))
DAYS = [
    d for d in (date(2026, 11, 30) + timedelta(days=i) for i in range(23)) if is_scheduled_day(d)
]
LATER = [d for d in DAYS if d > FRI]


def _night(d: date) -> datetime:
    return datetime.combine(d, time(22, 30), tzinfo=timezone(timedelta(hours=-5)))


class _Yahoo:
    def __init__(self, bars):
        self.bars = bars

    def get_bars(self, ticker, *, allow_live=False, force_refresh=False):
        return [dict(b) for b in self.bars]


def _bars(through: date, closes=None, volumes=None, base=10.0):
    """Yahoo's pull through ``through``: ``base`` unless ``closes`` says otherwise (None = no bar)."""
    out = []
    for d in (d for d in DAYS if d <= through):
        c = (closes or {}).get(d, base)
        if c is not None:
            v = (volumes or {}).get(d, 1000.0)
            out.append({"d": d, "open": c, "high": c, "low": c, "close": c, "volume": v})
    return out


def _file(session: date, close: float, symbols=(TK,)):
    rows = [
        {"T": s, "o": close, "h": close + 1, "l": close - 1, "c": close, "v": 5000} for s in symbols
    ]
    return parse_grouped(json.dumps({"status": "DELAYED", "results": rows}), session=session)


@pytest.fixture
def sec(db):
    s = Security(id=uuid.uuid4(), tenant_id=DATA_TENANT_ID, ticker=TK)
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, valid_from) VALUES (%s, %s, %s, %s)",
            (s.id, DATA_TENANT_ID, TK, date(2020, 1, 1)),
        )
        # on a card: the cross-check follows no finding of a company that is on none
        tid = uuid.uuid4()
        cur.execute(
            "INSERT INTO thesis (id, tenant_id, name, narrative) VALUES (%s, %s, %s, %s)",
            (tid, DATA_TENANT_ID, "T", "n"),
        )
        cur.execute(
            "INSERT INTO basket_member (id, tenant_id, thesis_id, ordinal, ticker, role, security_id) "
            "VALUES (%s, %s, %s, 0, %s, %s, %s)",
            (uuid.uuid4(), DATA_TENANT_ID, tid, TK, "x", s.id),
        )
    db.commit()
    return s


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setattr(vr, "protecting", lambda: True)


def _pull(db, sec, session, *, live=True, file=None, **kw):
    got = isec.ingest_bars_for_security(
        db,
        sec,
        tenant_id=DATA_TENANT_ID,
        force_refresh=live,
        source=_Yahoo(_bars(session, **kw)),
        now=_night(session),
        gap_source=GapSource(None, tonight=file, scope=SCOPE_TONIGHT) if file else None,
    )
    db.commit()
    return got


def _rows(db, table, sid):
    by = "bar_recorded_at" if table == "price_bar_fill" else "recorded_at"
    with db.cursor() as cur:
        cur.execute(f"SELECT * FROM {table} WHERE security_id = %s ORDER BY {by}", (sid,))
        rows = cur.fetchall()
    db.commit()
    return rows


def _reads(db, sid):
    return [
        (r["d"], None if r["close"] is None else float(r["close"]))
        for r in _rows(db, "price_bar_vendor_read", sid)
    ]


def _stored(db, sid, d):
    row = next(r for r in stored_rows(db, sid, tenant_id=DATA_TENANT_ID) if r["d"] == d)
    db.commit()
    return row


def _list_split(db, sec, first: date, factor):
    """A confirmed ``factor``-for-1 reverse split with its first session on ``first``."""
    split_repo.append_version(
        db,
        tenant_id=DATA_TENANT_ID,
        security_id=sec.id,
        key_date=first,
        values={
            "effective_date": first,
            "ratio_from": Decimal(str(factor)),
            "ratio_to": Decimal(1),
            "status": "confirmed",
            "confirmed_via": "operator",
            "value_source": "both",
            "valid_from": first,
        },
        action="confirm",
        author="test",
    )
    db.commit()


def _filled_thursday(db, sec, massive=10.5):
    """Thursday stored from Massive.com, Yahoo blank that night."""
    _pull(db, sec, WED)
    got = _pull(db, sec, THU, closes={THU: None}, file=_file(THU, massive))
    assert got.filled_dates == (THU,)


# --- the price leg --------------------------------------------------------------------------------------------


@pytest.mark.parametrize("late", [FRI, LATER[1]], ids=["next_night", "past_the_window"])
@pytest.mark.parametrize("yahoo", [10.5, 14.0], ids=["agrees", "disagrees"])
def test_yahoos_later_answer_is_kept_beside_the_bar_and_never_replaces_it(db, sec, on, yahoo, late):
    _filled_thursday(db, sec)
    assert _reads(db, sec.id) == [(THU, None)]
    for d in [d for d in DAYS if THU < d < late]:
        _pull(db, sec, d, closes={THU: None})
    bars = len(_rows(db, "fact_price_eod", sec.id))

    _pull(db, sec, late, closes={THU: yahoo})
    assert len(_rows(db, "fact_price_eod", sec.id)) == bars + 1  # tonight's own bar
    row = _stored(db, sec.id, THU)
    assert [float(row[f]) for f in ("open", "high", "low", "close", "volume")] == [
        10.5,
        11.5,
        9.5,
        10.5,
        5000.0,
    ]
    assert _reads(db, sec.id) == [(THU, None), (THU, yahoo)]
    last = _rows(db, "price_bar_vendor_read", sec.id)[-1]
    assert (last["volume"], last["massive_close"]) == (1000, Decimal("10.5"))

    again = _pull(db, sec, late, closes={THU: yahoo})
    assert again.total == 0 and len(_rows(db, "fact_price_eod", sec.id)) == bars + 1
    assert len(_reads(db, sec.id)) == 2


def test_a_blank_answer_is_one_row_and_a_later_blank_is_no_change(db, sec, on):
    _filled_thursday(db, sec)
    _pull(db, sec, THU, closes={THU: None}, file=_file(THU, 10.5))
    _pull(db, sec, FRI, closes={THU: None})
    assert _reads(db, sec.id) == [(THU, None)]
    _pull(db, sec, FRI, closes={THU: 14.0})
    _pull(db, sec, FRI, closes={THU: None})
    assert _reads(db, sec.id) == [(THU, None), (THU, 14.0)]


def test_a_changed_answer_is_a_new_row_and_noise_or_a_cached_pull_is_none(db, sec, on):
    _filled_thursday(db, sec)
    _pull(db, sec, FRI, closes={THU: 14.0})
    _pull(db, sec, FRI, closes={THU: 14.0001}, volumes={THU: 1010.0})
    _pull(db, sec, FRI, closes={THU: 12.0}, live=False)
    assert _reads(db, sec.id)[1:] == [(THU, 14.0)]
    _pull(db, sec, FRI, closes={THU: 14.0}, volumes={THU: 2000.0})  # the volume alone moved
    _pull(db, sec, FRI, closes={THU: 10.5}, volumes={THU: 2000.0})
    assert _reads(db, sec.id)[1:] == [(THU, 14.0), (THU, 14.0), (THU, 10.5)]


def test_the_exact_window_still_counts_yahoos_own_sessions(db, sec, on):
    """The kept session stays in the newest-three count: a small move on the fourth-newest is not re-versioned."""
    _filled_thursday(db, sec)
    _pull(db, sec, FRI)
    tue = date(2026, 12, 15)
    assert _pull(db, sec, FRI, closes={tue: 10.01}).total == 0
    assert _pull(db, sec, FRI, closes={WED: 10.01}).reversioned == 1


def test_switched_off_yahoo_replaces_the_bar_and_nothing_is_kept(db, sec):
    assert vr.protecting() is False
    _filled_thursday(db, sec)
    got = _pull(db, sec, FRI, closes={THU: 14.0})
    assert (got.appended, got.reversioned) == (1, 1)
    assert float(_stored(db, sec.id, THU)["close"]) == 14.0
    assert _reads(db, sec.id) == []


def test_switched_off_the_overlap_plan_is_the_one_yahoos_own_bars_give(db, sec, monkeypatch):
    """A split in force and a fill tonight: the window counted over the pull is the window counted over the
    normalized bars less the fill, and the plan is the same."""
    assert vr.protecting() is False
    _pull(db, sec, WED)
    first = date(2026, 12, 14)
    _list_split(db, sec, first, 4)
    raw = {
        d: 2.5 for d in DAYS if d < first
    }  # Yahoo serves the history before the split unadjusted
    tue = date(2026, 12, 15)
    seen = []
    plan_overlap = isec.plan_overlap

    def spy(fresh, stored, *, last, window_rows, undone):
        assert not undone
        got = plan_overlap(fresh, stored, last=last, window_rows=window_rows)
        own = [r for r in fresh if r["d"] != THU]
        seen.append(
            (got, plan_overlap(fresh, stored, last=last, window_rows=own), window_rows, own)
        )
        return got

    monkeypatch.setattr(isec, "plan_overlap", spy)
    got = _pull(
        db,
        sec,
        THU,
        closes=raw | {tue: 10.01, THU: None},
        volumes={d: 4000.0 for d in raw},
        file=_file(THU, 10.5),
    )
    assert got.filled_dates == (THU,) and got.normalized == len(raw)
    [(plan, main, window_rows, own)] = seen
    assert plan == main and [r["d"] for r in plan.recent] == [tue]
    assert [r["d"] for r in window_rows] == [r["d"] for r in own]


def test_a_bar_yahoo_already_replaced_is_not_protected(db, sec, monkeypatch):
    _filled_thursday(db, sec)
    _pull(db, sec, FRI, closes={THU: 14.0})
    monkeypatch.setattr(vr, "protecting", lambda: True)
    assert _pull(db, sec, FRI, closes={THU: 15.0}).reversioned == 1
    assert _reads(db, sec.id) == []


# --- the other writers ---------------------------------------------------------------------------------------


def test_the_shared_writer_refuses_a_protected_bar_unless_it_is_a_rescale(db, sec, on):
    _filled_thursday(db, sec)
    bar = _bars(THU)[-1]
    with pytest.raises(vr.ProtectedBar) as refused:
        ingest_prices(db, sec.id, [bar], tenant_id=DATA_TENANT_ID)
    # the run record and Admin store the text: no company, no date
    assert str(refused.value) == "refused: would replace protected Massive.com bars (1)"
    assert ingest_prices(db, sec.id, [bar], tenant_id=DATA_TENANT_ID, rescale=True) == 1
    db.rollback()


def test_the_bar_repair_keeps_a_protected_bar_and_says_so(db, sec, on, capsys):
    from pipeline.repair_benchmark_bars import report

    _filled_thursday(db, sec)
    n = len(_rows(db, "fact_price_eod", sec.id))
    got = repair_bars(
        db, [(TK, THU)], apply=True, source=_Yahoo(_bars(FRI)), now=_night(FRI) + timedelta(days=3)
    )
    assert [b.action for b in got.bars] == [PROTECTED] and got.appended == 0
    assert len(_rows(db, "fact_price_eod", sec.id)) == n
    report(got)
    assert "protected 1" in capsys.readouterr().out


@pytest.mark.parametrize("protect", [True, False])
def test_the_benchmark_leg_keeps_a_protected_bar(db, monkeypatch, protect):
    monkeypatch.setattr(vr, "protecting", lambda: protect)

    def night(session, closes=None, file=None):
        out = ingest_benchmarks(
            db,
            force_refresh=True,
            source=_Yahoo(_bars(session, closes)),
            window_sessions=10,
            now=_night(session),
            gap_source=GapSource(None, tonight=file, scope=SCOPE_TONIGHT) if file else None,
        )
        assert [r.error for r in out] == [None, None]
        return out

    night(WED)
    night(THU, {THU: None}, _file(THU, 10.5, ("SPY", "IWM")))
    later = night(FRI, {THU: 14.0})
    assert [r.bars_restated for r in later] == ([0, 0] if protect else [1, 1])
    spy = benchmark_ids(db, tenant_id=DATA_TENANT_ID)["SPY"]
    assert float(_stored(db, spy, THU)["close"]) == (10.5 if protect else 14.0)
    n = len(_reads(db, spy))
    assert n == (2 if protect else 0)
    night(FRI + timedelta(days=3), {THU: 14.0})
    assert len(_reads(db, spy)) == n


# --- the split evidence --------------------------------------------------------------------------------------


def _tape(db, sec, d):
    got = ds.tape_at(db, tenant_id=DATA_TENANT_ID, security_id=sec.id, session=d)
    db.commit()
    return got


def test_split_evidence_reads_yahoos_FIRST_print_for_a_protected_bar(db, sec, on):
    _filled_thursday(db, sec, massive=5.0)
    assert _tape(db, sec, THU) is None  # Massive.com's own bar is never evidence
    _pull(db, sec, FRI, closes={THU: 5.1, FRI: 5.2})
    _pull(db, sec, FRI, closes={THU: 5.6, FRI: 5.2})
    assert float(_stored(db, sec.id, THU)["close"]) == 5.0

    got = _tape(db, sec, THU)
    assert (got.prior, got.prior_close, got.close, got.volume) == (WED, 10.0, 5.1, 1000.0)
    assert _tape(db, sec, FRI).prior_close == 5.1
    near = ds.tapes_near(db, tenant_id=DATA_TENANT_ID, security_id=sec.id, session=THU, through=FRI)
    assert near[THU] == got
    first, stored = tapes_at(db, tenant_id=DATA_TENANT_ID, security_id=sec.id, session=THU)
    assert (first, stored.close) == (got, 5.0)
    win = ds.tape_window(db, tenant_id=DATA_TENANT_ID, security_id=sec.id, around=THU, sessions=1)
    assert [(b.d, b.close, b.newest_close, b.filled, b.restated) for b in win] == [
        (WED, 10.0, 10.0, False, False),
        (THU, 5.1, 5.0, False, False),
    ]


FACTORS = pytest.mark.parametrize("factor", [4, 2, 1.5, 0.1], ids=["x4", "x2", "x1.5", "x0.1"])


def _rebased(factor, **thu):
    """Yahoo's closes and volumes with its whole history on the split's scale; ``thu``: its close for
    Thursday, when another one."""
    closes = {d: 10.0 * factor for d in DAYS} | ({THU: thu["thu"]} if thu else {})
    return {"closes": closes, "volumes": {d: 1000.0 / factor for d in DAYS}}


def _fill_factors(db, sid, d):
    """The factor on the fill row of each stored version of ``d``, oldest first (``None`` = no fill row)."""
    with db.cursor() as cur:
        cur.execute(
            "SELECT f.factor, f.source, f.raw_close FROM fact_price_eod p LEFT JOIN price_bar_fill f "
            "ON f.security_id = p.security_id AND f.d = p.d AND f.bar_recorded_at = p.recorded_at "
            "WHERE p.security_id = %s AND p.d = %s ORDER BY p.recorded_at",
            (sid, d),
        )
        rows = cur.fetchall()
    db.commit()
    assert {(r["source"], r["raw_close"]) for r in rows if r["factor"] is not None} <= {
        ("massive", Decimal("10.5"))
    }
    return [None if r["factor"] is None else float(r["factor"]) for r in rows]


def _counts(db, sid):
    return tuple(
        len(_rows(db, t, sid))
        for t in ("fact_price_eod", "price_bar_fill", "price_bar_vendor_read")
    )


def _tape_closes(db, sec, days=(WED, THU, FRI)):
    return [pytest.approx(float(_stored(db, sec.id, d)["close"])) for d in days]


def _kept(db, sec):
    out = set(vr.protected_closes(db, sec.id, tenant_id=DATA_TENANT_ID))
    db.commit()
    return out


@FACTORS
@pytest.mark.parametrize("yahoo", ["agrees", "disagrees"])
def test_a_protected_bar_follows_yahoos_rebase_and_stays_protected(db, sec, on, factor, yahoo):
    """A split's first night, Yahoo's history already re-based."""
    ours = 10.5 if yahoo == "agrees" else 14.0
    _filled_thursday(db, sec)
    _list_split(db, sec, FRI, factor)
    pull = _rebased(factor, thu=ours * factor)
    got = _pull(db, sec, FRI, **pull)
    assert not got.split_refused and got.split_normalized["protected"] == 1
    assert _tape_closes(db, sec) == [10 * factor, 10.5 * factor, 10 * factor]
    assert float(_stored(db, sec.id, THU)["volume"]) == pytest.approx(5000 / factor)
    assert _fill_factors(db, sec.id, THU) == [1.0, pytest.approx(factor)]
    assert _kept(db, sec) == {THU}
    last = _rows(db, "price_bar_vendor_read", sec.id)[-1]
    assert (float(last["close"]), float(last["massive_close"])) == (
        pytest.approx(ours * factor),
        pytest.approx(10.5 * factor),
    )
    carried = _cross(FRI).carried
    if yahoo == "agrees":
        assert carried == ()
    else:
        assert [(f.ours, f.massive) for f in carried] == [
            (pytest.approx(14 * factor), pytest.approx(10.5 * factor))
        ]
    n = _counts(db, sec.id)
    assert _pull(db, sec, FRI, **pull).total == 0 and _counts(db, sec.id) == n

    later = _rebased(factor, thu=12.0 * factor)
    assert _pull(db, sec, LATER[0], **later).total == 1  # that night's own bar
    assert _tape_closes(db, sec, [THU]) == [10.5 * factor] and _kept(db, sec) == {THU}
    assert len(_cross(LATER[0], [_doc(_cross(FRI))]).carried) == 1
    _pull(db, sec, LATER[0], **_rebased(factor, thu=10.5 * factor))
    assert _cross(LATER[0], [_doc(_cross(FRI))]).carried == ()


@FACTORS
def test_a_split_listed_after_the_rebase_landed_rescales_the_bar_then(db, sec, on, factor):
    """Not a first night: the store carries the re-base before the list does. Until it is listed nothing is
    rescaled, and the company is counted."""
    _filled_thursday(db, sec)
    pull = _rebased(factor, thu=10.5 * factor)
    got = _pull(db, sec, FRI, **pull)
    assert (got.protected_unlisted, got.protected_unclear) == (1, 0)
    assert _tape_closes(db, sec) == [10 * factor, 10.5, 10 * factor]
    [found] = _cross(FRI).carried  # the step shows as a disagreement meanwhile
    assert found.ratio == pytest.approx(factor)

    _list_split(db, sec, FRI, factor)
    got = _pull(db, sec, LATER[0], **pull)
    assert (got.protected_unlisted, got.protected_unclear) == (0, 0)
    assert _tape_closes(db, sec) == [10 * factor, 10.5 * factor, 10 * factor]
    assert _kept(db, sec) == {THU}
    assert _cross(LATER[0], [_doc(_cross(FRI))]).carried == ()
    n = _counts(db, sec.id)
    assert _pull(db, sec, LATER[0], **pull).total == 0 and _counts(db, sec.id) == n


def test_a_monday_fill_reads_the_sessions_stored_before_it(db, sec, on):
    """The bars of the days after it were first stored later and say nothing about a move since."""
    monday, before = date(2026, 12, 14), date(2026, 12, 11)
    _pull(db, sec, before)
    _pull(db, sec, monday, closes={monday: None}, file=_file(monday, 10.5))
    for d in [d for d in DAYS if monday < d <= FRI]:
        _pull(db, sec, d, closes={monday: None})
    _list_split(db, sec, LATER[0], 1.5)
    got = _pull(
        db, sec, LATER[0], closes={monday: None}, base=15.0, volumes={d: 1000 / 1.5 for d in DAYS}
    )
    assert not got.split_refused and got.protected_unclear == 0
    assert _tape_closes(db, sec, [before, monday, FRI]) == [15.0, 15.75, 15.0]


def test_a_first_night_yahoo_has_not_rebased_keeps_the_pair_on_yahoos_scale(db, sec, on):
    """x3 or more: our own rescale moves the history while Yahoo still serves it as traded."""
    _filled_thursday(db, sec)
    _pull(db, sec, THU, closes={THU: 14.0})
    _list_split(db, sec, FRI, 4)
    raw = {"closes": {d: 40.0 for d in DAYS if d >= FRI} | {THU: 14.0}}
    raw["volumes"] = {d: 250.0 for d in DAYS if d >= FRI}
    got = _pull(db, sec, FRI, **raw)
    assert got.split_first_night and not got.split_refused
    assert _tape_closes(db, sec) == [40.0, 42.0, 40.0] and _kept(db, sec) == {THU}
    assert _reads(db, sec.id) == [(THU, None), (THU, 14.0)]  # the same answer, still like for like
    [f] = _cross(FRI).carried
    assert (f.ours, f.massive) == (pytest.approx(56.0), pytest.approx(42.0))
    _pull(db, sec, FRI, **(raw | {"closes": raw["closes"] | {THU: 10.5}}))
    assert _cross(FRI, [_doc(_cross(FRI))]).carried == ()


def test_a_split_revised_after_the_rescale_is_counted_until_the_rescale_is_revoked(db, sec, on):
    _filled_thursday(db, sec)
    _list_split(db, sec, FRI, 4)
    got = _pull(db, sec, FRI, **_rebased(4))
    _list_split(db, sec, FRI, 5)  # the same split, its ratio corrected
    n = len(_rows(db, "fact_price_eod", sec.id))
    again = _pull(db, sec, FRI, **_rebased(4))
    assert (again.protected_revised, again.protected_unclear) == (1, 0)
    assert len(_rows(db, "fact_price_eod", sec.id)) == n and _kept(db, sec) == {THU}

    _, blob = rsb.find_provenance(got.split_stamp, isec.PROVENANCE_DIR)
    rsb.revoke(db, blob)
    later = _pull(db, sec, FRI, **_rebased(5))
    assert later.protected_revised == 0 and not later.split_refused
    assert _tape_closes(db, sec) == [50.0, 52.5, 50.0] and _kept(db, sec) == {THU}


def test_a_step_that_matches_no_listed_split_rescales_nothing(db, sec, on):
    _filled_thursday(db, sec)
    _list_split(db, sec, FRI, 1.5)
    got = _pull(db, sec, FRI, **_rebased(3))
    assert (got.protected_unlisted, got.protected_unclear) == (1, 0)
    assert _tape_closes(db, sec, [THU]) == [10.5] and _kept(db, sec) == {THU}


@FACTORS
def test_switched_off_yahoos_rebased_bars_all_land(db, sec, factor):
    assert vr.protecting() is False
    _filled_thursday(db, sec)
    _list_split(db, sec, FRI, factor)
    got = _pull(db, sec, FRI, **_rebased(factor))
    assert not got.split_refused and "protected" not in got.split_normalized
    assert _tape_closes(db, sec) == [10 * factor] * 3
    assert _fill_factors(db, sec.id, THU) == [1.0, None]  # Yahoo's own bar is not Massive.com's


def test_switched_off_a_rescaled_fill_is_still_massives_in_the_evidence(db, sec):
    """Live whatever the switch says: Yahoo stays blank for the session, so the first night rescales the fill
    from the store. The bar is today's; its fill row is what keeps it out of the split evidence."""
    assert vr.protecting() is False
    _filled_thursday(db, sec)
    _list_split(db, sec, FRI, 4)
    row = {"security_id": str(sec.id), "ticker": TK, "symbol": TK, "ours": 14.0, "massive": 10.5}
    row |= {"ratio": 14 / 10.5, "by_quote": True}
    doc = {
        "status": "finished",
        "mode": "live",
        "tape_crosscheck": {"session": THU.isoformat(), "disagree": [row]},
    }
    pull = _rebased(4, thu=None)
    _pull(db, sec, FRI, **pull)
    assert _tape_closes(db, sec) == [40.0, 42.0, 40.0]
    assert _fill_factors(db, sec.id, THU) == [1.0, 4.0]
    assert _tape(db, sec, THU) is None
    first, stored = tapes_at(db, tenant_id=DATA_TENANT_ID, security_id=sec.id, session=THU)
    assert first is None and stored.close == 42.0
    win = ds.tape_window(db, tenant_id=DATA_TENANT_ID, security_id=sec.id, around=THU, sessions=1)
    assert [(b.close, b.newest_close, b.filled, b.restated) for b in win][-1] == (
        10.5,
        42.0,
        True,
        True,
    )
    [f] = _cross(FRI, [doc], protecting=False).carried  # Massive.com never settles its own finding
    assert (f.by_quote, f.massive) == (True, 42.0)
    n = _counts(db, sec.id)
    assert _pull(db, sec, FRI, **pull).total == 0 and _counts(db, sec.id) == n


# --- a tape that is Massive.com's from end to end --------------------------------------------------------------


def _all_massive(db, sec, through=THU):
    days = [d for d in DAYS if d <= through]
    for i, d in enumerate(days):
        c = 10.0 + 0.1 * (i % 3)
        bar = _bars(THU)[0] | {"d": d, "open": c, "high": c, "low": c, "close": c, "volume": 5000.0}
        ingest_prices(db, sec.id, [bar], tenant_id=DATA_TENANT_ID)
        fill = FillBar(
            d=d,
            **{f: Decimal(str(bar[f])) for f in ("open", "high", "low", "close", "volume")},
            raw_close=Decimal(str(c)),
            raw_volume=Decimal(5000),
            vendor_symbol=TK,
            factor=Fraction(1),
            reason="all",
        )
        isec.record_fills(db, sec.id, [fill], tenant_id=DATA_TENANT_ID)
    db.commit()
    return {d: 10.0 + 0.1 * (i % 3) for i, d in enumerate(days)}


def _split_pull(raw, factor):
    return {
        "closes": {d: c * factor for d, c in raw.items()}
        | {d: 10 * factor for d in DAYS if d >= FRI},
        "volumes": {d: 5000 / factor for d in DAYS},
    }


@FACTORS
def test_a_tape_protected_end_to_end_moves_with_the_split(db, sec, on, factor):
    """Every session has an answer recorded before the split, so Yahoo's own move is seen."""
    raw = _all_massive(db, sec)
    # Yahoo a little off on every session, and 40% off on one
    yahoo = {d: c * 1.002 for d, c in raw.items()} | {WED: raw[WED] * 1.4}
    _pull(db, sec, THU, closes=yahoo)
    _list_split(db, sec, FRI, factor)
    pull = _split_pull(yahoo, factor)
    got = _pull(db, sec, FRI, **pull)
    assert not got.split_refused and got.split_normalized["protected"] == len(raw)
    assert (got.protected_unlisted, got.protected_unclear, got.answers_unscaled) == (0, 0, 0)
    assert _tape_closes(db, sec, raw) == [c * factor for c in raw.values()]
    assert _kept(db, sec) == set(raw)
    factors = {
        r["d"]: float(r["factor"]) for r in _rows(db, "price_bar_fill", sec.id)
    }  # the newest
    assert factors == {d: pytest.approx(factor) for d in raw}
    assert [f.session for f in _cross(FRI).carried] == [WED]
    n = _counts(db, sec.id)
    assert _pull(db, sec, FRI, **pull).total == 0 and _counts(db, sec.id) == n
    _pull(db, sec, LATER[0], **(pull | {"closes": pull["closes"] | {THU: 99.0}}))
    assert _tape_closes(db, sec, [THU]) == [raw[THU] * factor]


@FACTORS
def test_a_protected_tape_yahoo_first_prices_after_the_rebase_is_counted(db, sec, on, factor):
    """No session has an earlier answer: Yahoo a split apart is a level, and only a first night moves the
    bars."""
    raw = _all_massive(db, sec)
    _list_split(db, sec, FRI, factor)
    pull = _split_pull(raw, factor)
    for night in (FRI, LATER[0]):
        got = _pull(db, sec, night, **pull)
        if factor in (4, 0.1):
            assert _tape_closes(db, sec, raw) == [c * factor for c in raw.values()]
            assert got.protected_unclear == 0
        else:
            assert _tape_closes(db, sec, raw) == list(raw.values())
            assert (got.protected_unclear, got.answers_unscaled) == (len(raw), len(raw))
    assert _kept(db, sec) == set(raw)


@pytest.mark.parametrize("factor", [2, 1.5])
def test_a_protected_tape_waits_for_yahoo_to_rebase_and_is_counted_meanwhile(db, sec, on, factor):
    """Under x3 no history moves before Yahoo's does. Yahoo answered for every session before the split."""
    raw = _all_massive(db, sec)
    _pull(db, sec, THU, closes=raw)
    _list_split(db, sec, FRI, factor)
    tail = {d: 10 * factor for d in DAYS if d >= FRI}
    vols = {d: 5000 / (factor if d >= FRI else 1) for d in DAYS}
    got = _pull(db, sec, FRI, closes=raw | tail, volumes=vols)
    assert (got.protected_unlisted, got.protected_unclear) == (0, len(raw))
    assert got.answers_unscaled == 0
    assert _tape_closes(db, sec, raw) == list(raw.values())
    moved = {d: c * factor for d, c in raw.items()}
    # a night later, on a pull that brings no new bar
    got = _pull(db, sec, FRI, closes=moved | tail, volumes={d: 5000 / factor for d in DAYS})
    assert not got.split_refused and got.split_normalized["protected"] == len(raw)
    assert _tape_closes(db, sec, raw) == list(moved.values()) and _kept(db, sec) == set(raw)


def test_a_protected_tape_s_unlisted_rebase_is_counted_nightly_and_a_listing_settles_it(
    db, sec, on
):
    raw = _all_massive(db, sec)
    _pull(db, sec, THU, closes=raw)
    pull = _split_pull(raw, 2)
    for night in (FRI, FRI):
        got = _pull(db, sec, night, **pull)
        assert (got.protected_unlisted, got.answers_unscaled) == (len(raw), len(raw))
    assert _tape_closes(db, sec, raw) == list(raw.values())
    _list_split(db, sec, FRI, 2)
    got = _pull(db, sec, LATER[0], **pull)
    assert not got.split_refused and got.protected_unlisted == 0
    assert _tape_closes(db, sec, raw) == [c * 2 for c in raw.values()]
    assert _cross(LATER[0], [_doc(_cross(FRI))]).carried == ()


# --- the split repair ----------------------------------------------------------------------------------------


@FACTORS
def test_the_split_repair_clears_a_bar_filled_late_beside_a_rebased_history(db, sec, on, factor):
    """No nightly evidence moves it. A small split is too close to call for the repair, which refuses."""
    base = {"base": 10.0 * factor, "volumes": {d: 1000.0 / factor for d in DAYS}}
    _list_split(db, sec, FRI, factor)
    _pull(db, sec, LATER[-2], closes={THU: None}, **base)
    bar = _bars(THU)[-1] | {"close": 10.5, "high": 10.5}
    ingest_prices(db, sec.id, [bar], tenant_id=DATA_TENANT_ID)
    dec = {f: Decimal(str(bar[f])) for f in ("open", "high", "low", "close", "volume")}
    fill = FillBar(
        d=THU,
        **dec,
        raw_close=dec["close"],
        raw_volume=dec["volume"],
        vendor_symbol=TK,
        factor=Fraction(1),
        reason="late",
    )
    isec.record_fills(db, sec.id, [fill], tenant_id=DATA_TENANT_ID)
    db.commit()
    got = _pull(db, sec, LATER[-1], closes={THU: None}, **base)
    assert (got.protected_unclear, got.split_refused) == (1, ())
    assert _tape_closes(db, sec, [THU]) == [10.5]
    plans = rsb.plan_all(db, tickers=[TK], today=LATER[-1])
    if factor == 1.5:
        assert [p.status for p in plans] == [rsb.REFUSED] and "ambiguous" in plans[0].refusals[0]
        return
    rsb.apply_plans(db, plans)
    assert _tape_closes(db, sec) == [10 * factor, 10.5 * factor, 10 * factor]
    assert _fill_factors(db, sec.id, THU) == [1.0, pytest.approx(factor)]
    assert _kept(db, sec) == {THU}
    assert _pull(db, sec, LATER[-1], closes={THU: None}, **base).protected_unclear == 0


@pytest.mark.parametrize("protect", [True, False])
def test_the_split_repair_and_its_revoke_keep_the_bar_massives(db, sec, monkeypatch, protect):
    """The history before the split was never re-based and Yahoo still serves it so: the repair rescales it."""
    monkeypatch.setattr(vr, "protecting", lambda: protect)
    _filled_thursday(db, sec)
    for d in [FRI, *LATER]:  # the split is not listed yet
        _pull(
            db,
            sec,
            d,
            closes={THU: None} | {x: 40.0 for x in DAYS if x >= FRI},
            volumes={x: 250.0 for x in DAYS if x >= FRI},
        )
    _list_split(db, sec, FRI, 4)
    today = LATER[-1]
    plans = rsb.plan_all(db, tickers=[TK], today=today)
    assert [p.status for p in plans] == [rsb.REPAIR], plans[0].refusals
    res = rsb.apply_plans(db, plans)
    assert _tape_closes(db, sec) == [40.0, 42.0, 40.0]
    assert _fill_factors(db, sec.id, THU) == [1.0, 4.0]
    assert _tape(db, sec, THU) is None
    n = _counts(db, sec.id)
    assert rsb.apply_plans(db, rsb.plan_all(db, tickers=[TK], today=today)).appended == 0
    assert _counts(db, sec.id) == n
    if protect:
        assert _kept(db, sec) == {THU}
        _pull(
            db,
            sec,
            today,
            closes={x: 40.0 for x in DAYS} | {THU: 56.0},
            volumes={x: 250.0 for x in DAYS},
        )
        assert _tape_closes(db, sec) == [40.0, 42.0, 40.0]
        assert len(_cross(today).carried) == 1

    rsb.revoke(db, json.loads(json.dumps(rsb.build_payload(plans, res, spot_file=None))))
    assert _tape_closes(db, sec) == [10.0, 10.5, 40.0]
    assert _fill_factors(db, sec.id, THU) == [1.0, 4.0, 1.0]
    if protect:
        assert _kept(db, sec) == {THU}


# --- the cross-check -----------------------------------------------------------------------------------------


def _cross(session, payloads=(), protecting=True):
    out = tc.run_tape_crosscheck(
        results=[],
        asof=session,
        allow_live=True,
        grouped=tc.GroupedFetch(session, tc.STATUS_FAILED, "no file"),
        tenant_id=DATA_TENANT_ID,
        connect=connect,
        payloads=lambda: list(payloads),
        clock=lambda: 0.0,
        tolerance=0.02,
        protecting=protecting,
    )
    assert out.carried_error is None and out.carried_ok
    return out


def _doc(out):
    return {"status": "finished", "mode": "live", **out.payload()}


def test_a_disagreement_is_carried_until_yahoos_newest_answer_agrees(db, sec, on):
    _filled_thursday(db, sec)
    assert _cross(THU).carried == ()  # a blank is not a disagreement
    _pull(db, sec, FRI, closes={THU: 14.0})
    first = _cross(FRI)
    assert [(f.ticker, f.session, f.ours, f.massive, f.kind) for f in first.carried] == [
        (TK, THU, 14.0, 10.5, tc.KIND_DISAGREE)
    ]
    assert _cross(FRI, protecting=False).carried == ()
    second = _cross(LATER[0], [_doc(first)])
    assert len(second.carried) == 1
    _pull(db, sec, FRI, closes={THU: 13.0})
    assert [f.ours for f in _cross(LATER[0], [_doc(second)]).carried] == [13.0]
    _pull(db, sec, FRI, closes={THU: 10.5})
    assert _cross(LATER[0], [_doc(second)]).carried == ()


def test_a_last_price_disagreement_is_settled_by_yahoos_recorded_close(db, sec, on):
    _filled_thursday(db, sec)
    row = {
        "security_id": str(sec.id),
        "ticker": TK,
        "symbol": TK,
        "ours": 14.0,
        "massive": 10.5,
        "ratio": 14 / 10.5,
        "by_quote": True,
    }
    doc = {
        "status": "finished",
        "mode": "live",
        "tape_crosscheck": {"session": THU.isoformat(), "disagree": [row]},
    }
    assert [f.by_quote for f in _cross(FRI, [doc]).carried] == [True]
    _pull(db, sec, FRI, closes={THU: 14.5})
    assert [(f.by_quote, f.ours) for f in _cross(FRI, [doc]).carried] == [(False, 14.5)]
    _pull(db, sec, FRI, closes={THU: 10.5})
    assert _cross(FRI, [doc]).carried == ()
