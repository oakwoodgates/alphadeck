"""The reads made beside protected bars ask for part of what is stored and must answer as the whole would. Every
company and price is made up.
"""

from __future__ import annotations

import random
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from fractions import Fraction

import pytest

from db.session import connect
from domain.scopes import DATA_TENANT_ID
from domain.settings import get_settings
from domain.splits import ListedSplit
from domain.trading_days import is_scheduled_day
from ingest.prices import ingest_security as isec
from ingest.prices import vendor_read as vr
from ingest.prices.eod_loader import bar_versions, ingest_prices, stored_bars
from ingest.prices.gap_fill import FillBar
from ingest.prices.protected_scale import NEIGHBORS, neighbors
from pipeline import tape_crosscheck as tc
from tests.ingest.test_vendor_read import (  # noqa: F401  (fixtures)
    DAYS,
    FRI,
    LATER,
    THU,
    WED,
    _bars,
    _doc,
    _file,
    _filled_thursday,
    _list_split,
    _night,
    _pull,
    _Yahoo,
    on,
    sec,
)

T0 = datetime(2026, 1, 5, tzinfo=timezone.utc)


# --- the bars beside a protected one ---------------------------------------------------------------------------


@pytest.mark.parametrize("seed", range(40))
def test_neighbors_read_in_part_are_the_neighbors_of_the_whole_history(seed):
    rnd = random.Random(seed)
    days = [date(2026, 1, 5) + timedelta(days=i) for i in range(90)]
    kept = set(rnd.sample(days, rnd.choice([1, 10, 60])))
    late = rnd.choice([0.0, 0.3, 0.95])  # the share of dates first stored after the protected bars
    full = {
        d: [{"recorded_at": T0 + timedelta(days=100 if rnd.random() < late else rnd.randrange(50))}]
        for d in days
        if d not in kept
    }
    protected = {d: {"recorded_at": T0 + timedelta(days=rnd.randrange(40, 60))} for d in kept}
    splits = [
        ListedSplit(d, d, Decimal(2), Decimal(1), "confirmed")
        for d in rnd.sample(days, rnd.randrange(3))
    ]
    asked: set[date] = set()

    def part(ds):
        asked.update(ds)
        return {d: full[d] for d in asked}

    got = neighbors(protected, full, splits, part)
    firsts = [s.effective_date for s in splits]

    def by_hand(d):  # the rule itself, over the whole history
        same = [x for x in full if all((x < f) == (d < f) for f in firsts)]
        known = sorted(x for x in same if full[x][0]["recorded_at"] <= protected[d]["recorded_at"])
        sides = [x for x in known if x < d][-NEIGHBORS:] + [x for x in known if x > d][:NEIGHBORS]
        return tuple(sorted(sides, key=lambda x: (abs((x - d).days), x))[:NEIGHBORS])

    assert got == {d: by_hand(d) for d in protected}
    near = {x for n in got.values() for x in n}
    assert near <= asked


def test_neighbors_all_known_are_asked_for_once():
    days = [date(2026, 1, 5) + timedelta(days=i) for i in range(90)]
    calls = []

    def part(ds):
        calls.append(set(ds))
        return {d: [{"recorded_at": T0}] for d in ds}

    neighbors({days[40]: {"recorded_at": T0}}, days[:40] + days[41:], [], part)
    assert calls == [{*days[35:40], *days[41:46]}]


def _compared(monkeypatch):
    """Every ``neighbors`` and ``last_reads`` answer of the price leg checked against the whole read."""
    seen = {"near": 0, "last": 0}
    near, last = isec.neighbors, isec.last_reads

    def checked_near(protected, plain, in_force, versions_of):
        got = near(protected, plain, in_force, versions_of)
        with connect() as c:
            whole = bar_versions(c, checked_near.sid, plain, tenant_id=DATA_TENANT_ID)
        assert got == near(protected, plain, in_force, lambda _: whole)
        seen["near"] += 1
        return got

    def checked_last(conn, sid, *, tenant_id, since):
        got = last(conn, sid, tenant_id=tenant_id, since=since)
        whole = last(conn, sid, tenant_id=tenant_id)
        assert got == {d: r for d, r in whole.items() if d >= since}
        seen["last"] += 1
        return got

    monkeypatch.setattr(isec, "neighbors", checked_near)
    monkeypatch.setattr(isec, "last_reads", checked_last)
    return checked_near, seen


@pytest.mark.parametrize("factor", [None, 1.5, 4])
def test_the_price_leg_decides_the_same_from_the_bounded_reads(
    db, sec, on, monkeypatch, factor  # noqa: F811
):
    checked, seen = _compared(monkeypatch)
    checked.sid = sec.id
    _filled_thursday(db, sec)
    k = factor or 1
    if factor:
        _list_split(db, sec, FRI, factor)
    got = _pull(
        db,
        sec,
        FRI,
        closes={d: 10.0 * k for d in DAYS} | {THU: 10.5 * k},
        volumes={d: 1000 / k for d in DAYS},
    )
    assert got.split_normalized.get("protected", 0) == (1 if factor else 0)
    assert 0 < got.version_rows <= 2 * NEIGHBORS
    _pull(db, sec, LATER[0], closes={THU: 12.0 * k, FRI: 10.0 * k}, base=10.0 * k)
    assert seen["near"] >= 2 and seen["last"] >= 2


def _year(db, sid, n):
    """``n`` protected sessions up to Friday, and 20 of Yahoo's before them, each with an answer on record."""
    days, d = [], FRI
    while len(days) < n + 20:
        if is_scheduled_day(d):
            days.append(d)
        d -= timedelta(days=1)
    days.sort()
    row = {f: Decimal(10) for f in ("open", "high", "low", "close")} | {"volume": Decimal(1000)}
    ingest_prices(db, sid, [{"d": d, **row} for d in days], tenant_id=DATA_TENANT_ID)
    isec.record_fills(
        db,
        sid,
        [
            FillBar(d, **row, raw_close=Decimal(10), raw_volume=Decimal(1000), vendor_symbol="ZQPB",
                    factor=Fraction(1), reason="tonight")  # fmt: skip
            for d in days[20:]
        ],
        tenant_id=DATA_TENANT_ID,
    )
    pull = [{"d": d, **{f: float(v) for f, v in row.items()}} for d in days]
    vr.record_vendor_reads(db, sid, pull, tenant_id=DATA_TENANT_ID)
    db.commit()
    return pull


def test_a_year_of_protected_sessions_reads_no_more_history_than_a_month(db, sec, on):  # noqa: F811
    rows = []
    for n in (20, 230):
        with db.cursor() as cur:
            for t in ("price_bar_vendor_read", "price_bar_fill", "fact_price_eod"):
                cur.execute(f"DELETE FROM {t} WHERE security_id = %s", (sec.id,))
        db.commit()
        pull = _year(db, sec.id, n)
        d = LATER[0]
        got = isec.ingest_bars_for_security(
            db,
            sec,
            tenant_id=DATA_TENANT_ID,
            force_refresh=True,
            source=_Yahoo([*pull, {**pull[-1], "d": d}]),
            now=_night(d),
        )
        db.commit()
        assert got.total == 1
        assert len(stored_bars(db, sec.id, tenant_id=DATA_TENANT_ID)) == n + 21
        rows.append(got.version_rows)
    assert rows[0] == rows[1] <= 2 * NEIGHBORS


def test_a_writer_checks_only_the_days_it_writes(db, sec, on):  # noqa: F811
    _filled_thursday(db, sec)
    kept = vr.protected_bars(db, sec.id, tenant_id=DATA_TENANT_ID)
    assert set(kept) == {THU}
    for days in ([THU], [WED, THU], [WED], []):
        got = vr.protected_bars(db, sec.id, tenant_id=DATA_TENANT_ID, days=days)
        assert got == {d: r for d, r in kept.items() if d in days}
    with pytest.raises(vr.ProtectedBar):
        vr.refuse_protected(db, sec.id, [WED, THU], tenant_id=DATA_TENANT_ID)
    vr.refuse_protected(db, sec.id, [WED], tenant_id=DATA_TENANT_ID)


# --- the answers kept beside protected bars -------------------------------------------------------------------


def _cross(session, docs=(), *, tolerance=0.02, protecting=True):
    out = tc.run_tape_crosscheck(
        results=[],
        asof=session,
        allow_live=True,
        grouped=tc.GroupedFetch(session, tc.STATUS_FAILED, "no file"),
        tenant_id=DATA_TENANT_ID,
        connect=connect,
        payloads=lambda: list(docs),
        clock=lambda: 0.0,
        tolerance=tolerance,
        protecting=protecting,
    )
    assert out.carried_error is None and out.carried_ok
    return out


def _marked(out, *, aged=timedelta(days=1)):
    """The pass's run record, as the next night finds it: written ``aged`` ago."""
    read = out.beside.to_json() | {"at": (out.beside.at - aged).isoformat()} if out.beside else None
    return _doc(out) | {tc.BESIDE_BLOCK: {"beside": read}}


def _age(db, by=timedelta(days=3)):
    """Every answer on record moved back, as if it had been read on an earlier night."""
    with db.cursor() as cur:
        cur.execute("ALTER TABLE price_bar_vendor_read DISABLE TRIGGER no_update")
        cur.execute("UPDATE price_bar_vendor_read SET recorded_at = recorded_at - %s", (by,))
        cur.execute("ALTER TABLE price_bar_vendor_read ENABLE TRIGGER no_update")
    db.commit()


def _both(session, docs):
    """The bounded read's findings, checked against a full read of the same record."""
    got = _cross(session, docs)
    bare = [{k: v for k, v in d.items() if k != tc.BESIDE_BLOCK} for d in docs]
    whole = _cross(session, bare)
    assert whole.beside.full and got.carried == whole.carried
    return got


def test_the_kept_answers_are_read_from_the_last_pass_on_and_find_the_same(
    db, sec, on  # noqa: F811
):
    _filled_thursday(db, sec)
    _pull(db, sec, FRI)  # Yahoo's 10 beside 10.5
    first = _cross(FRI)
    assert first.beside.full and first.beside.rows == 1 and len(first.carried) == 1
    _age(db)

    # nothing new: the open pair is still read, and still open
    second = _both(LATER[0], [_marked(first)])
    assert not second.beside.full and second.beside.rows == 1 and len(second.carried) == 1

    # Yahoo corrects the old session: the pair closes
    _pull(db, sec, LATER[0], closes={THU: 10.5})
    third = _both(LATER[0], [_marked(second), _marked(first)])
    assert third.carried == ()
    _age(db)

    # with nothing open and nothing new, no row is read
    fourth = _both(LATER[1], [_marked(third)])
    assert fourth.beside.rows == 0 and fourth.carried == ()

    # and a late correction to that old session, away from ours, is found by when it was read
    _pull(db, sec, LATER[1], closes={THU: 14.0})
    fifth = _both(LATER[1], [_marked(fourth), _marked(third)])
    assert not fifth.beside.full
    assert [(f.session, f.ours) for f in fifth.carried] == [(THU, 14.0)]


def test_every_answer_is_read_when_the_last_pass_cannot_vouch_for_them(db, sec, on):  # noqa: F811
    _filled_thursday(db, sec)
    _pull(db, sec, FRI)
    first = _cross(FRI)
    _age(db)
    good = _marked(first)
    assert not _cross(LATER[0], [good]).beside.full
    assert _cross(LATER[0], [good], tolerance=0.03).beside.full  # judged by another tolerance
    unread = {**good, "tape_crosscheck": {**good["tape_crosscheck"], "carried_error": "X"}}
    odd = {**good, "tape_crosscheck": {**good["tape_crosscheck"], "carried": [{"kind": "?"}]}}
    for bad in (unread, odd, _doc(first), {**good, tc.BESIDE_BLOCK: {"beside": {"at": "?"}}}):
        assert _cross(LATER[0], [bad]).beside.full
    assert _cross(LATER[0], [], protecting=True).beside.full
    # a night with the protection off closes the finding against our own bar; the next one with it on finds it
    off = _cross(LATER[0], [good], protecting=False)
    assert off.carried == () and off.beside is None
    back = _cross(LATER[1], [_marked(off), good])
    assert back.beside.full and len(back.carried) == 1


# --- the switch -----------------------------------------------------------------------------------------------


def test_the_massive_source_alone_protects_the_bar(db, sec, monkeypatch):  # noqa: F811
    monkeypatch.delenv("ALPHADECK_PRICE_PROTECT_MASSIVE", raising=False)
    try:
        for source, kept in (("massive", 10.5), ("yahoo", 14.0)):
            monkeypatch.setenv("ALPHADECK_PRICE_SESSION_SOURCE", source)
            get_settings.cache_clear()
            if source == "massive":
                _filled_thursday(db, sec)
            assert vr.protecting() is (source == "massive")
            _pull(db, sec, FRI, closes={THU: 14.0})
            row = stored_bars(db, sec.id, tenant_id=DATA_TENANT_ID)[THU]
            assert float(row["close"]) == kept  # switched back alone, Yahoo's replaces it
            db.commit()
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()
