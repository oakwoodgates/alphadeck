"""The nights around a listed split's first session while Massive.com is asked first (``split_undo``), through the
real price legs on the test database. Every company and price is made up.

``THU`` is the night before, ``FRI`` the first session, ``MON`` the night after.
"""

from __future__ import annotations

import inspect
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest

from domain.scopes import DATA_TENANT_ID
from domain.split_hold import hold_for
from domain.trading_days import is_scheduled_day
from ingest.prices import gap_fill as gf
from ingest.prices import ingest_security as isec
from ingest.prices import split_undo as su
from ingest.prices.eod_loader import stored_rows
from ingest.prices.session_pick import AGREED, HELD, ONE_SOURCE
from ingest.prices.source import VendorAnswer
from pipeline import detect_splits as ds
from pipeline import tape_crosscheck as tc
from pipeline.ingest_thesis import NameResult, price_skips
from repositories import split_repo
from securities.benchmarks import benchmark_ids
from skips.kinds import PRICE_SESSION_HELD
from tests.ingest.test_session_pick import (  # noqa: F401  (fixtures)
    M,
    Y,
    _bench,
    _close,
    _counts,
    _file,
    _gap,
    _Last,
    _night_of,
    _split,
    _waiting,
    source,
)
from tests.ingest.test_vendor_read import (  # noqa: F401  (fixtures)
    FRI,
    LATER,
    THU,
    TK,
    WED,
    _reads,
    _rows,
    _Yahoo,
    sec,
)

MON, TUE = LATER[0], LATER[1]
DAYS = [
    d for d in (date(2026, 11, 30) + timedelta(days=i) for i in range(45)) if is_scheduled_day(d)
]
NIGHTS = [THU, FRI, MON]
TUE_BEFORE = DAYS[DAYS.index(WED) - 1]


def _traded(d, k, first=FRI):
    """The price and volume a session really traded at: 10 before the split, 10 x ``k`` from it on."""
    wiggle = 1 + 0.002 * (DAYS.index(d) % 3)
    return (10 * wiggle * k, 1000 / k) if d >= first else (10 * wiggle, 1000.0)


def _yahoo(through, k, *, moved, first=FRI):
    """Yahoo's pull: as traded, or with everything before ``first`` already put on the split's scale."""
    out = []
    for d in (d for d in DAYS if d <= through):
        c, v = _traded(d, k, first)
        if moved and d < first:
            c, v = c * k, v / k
        out.append({"d": d, "open": c, "high": c, "low": c, "close": c, "volume": v})
    return _Yahoo(out)


def _run(db, sec, night, k, *, moved, first=FRI, file=True, yahoo=None):  # noqa: F811
    at = _file(night, _traded(night, k, first)[0], 1000 / k if night >= first else 1000)
    return _night_of(
        db,
        sec,
        night,
        file=at if file else None,
        yahoo=yahoo or _yahoo(night, k, moved=moved, first=first),
    )


def _start(db, sec, source, through=WED, *, protected=True):  # noqa: F811
    """The history before the split: Yahoo's, its last two sessions Massive.com's when ``protected``."""
    source(Y)
    _night_of(db, sec, TUE_BEFORE, yahoo=_yahoo(TUE_BEFORE, 1.0, moved=False))
    source(M)
    for d in (d for d in DAYS if TUE_BEFORE <= d <= through):
        file = _file(d, _traded(d, 1.0)[0]) if protected else None
        _night_of(db, sec, d, file=file, yahoo=_yahoo(d, 1.0, moved=False))


def _dated(db, sec, key, first):  # noqa: F811
    """The list corrects the first session of the 10:1 split it keeps under ``key``."""
    split_repo.append_version(
        db,
        tenant_id=DATA_TENANT_ID,
        security_id=sec.id,
        key_date=key,
        values={
            "effective_date": first,
            "ratio_from": Decimal(10),
            "ratio_to": Decimal(1),
            "status": "announced",
            "value_source": "both",
            "valid_from": first,
        },
        action="detect",
        author="test",
    )
    db.commit()


def _tape(db, sec):  # noqa: F811
    rows = {r["d"]: float(r["close"]) for r in stored_rows(db, sec.id, tenant_id=DATA_TENANT_ID)}
    db.commit()
    return rows


def _on(tape, k, first=FRI):
    """Which scale each session before ``first`` is on: ``"old"``, ``"new"`` or ``"mixed"``."""
    said = {
        "new" if abs(c / (_traded(d, k)[0] * k) - 1) < 0.01 else "old" if d < first else "?"
        for d, c in tape.items()
        if d < first
    }
    assert all(
        min(abs(c / _traded(d, k)[0] - 1), abs(c / (_traded(d, k)[0] * k) - 1)) < 0.01
        for d, c in tape.items()
        if d < first
    )
    return said.pop() if len(said) == 1 else "mixed"


def _held_rows(got, sec):  # noqa: F811
    return [s.reason for s in price_skips(got, sec) if s.kind == PRICE_SESSION_HELD]


def _call_side(db, sec, night):  # noqa: F811
    """The split-night hold the card would put on this tape."""
    rows = sorted(stored_rows(db, sec.id, tenant_id=DATA_TENANT_ID), key=lambda r: r["d"])
    listed = split_repo.latest_versions(db, tenant_id=DATA_TENANT_ID, security_ids=[sec.id])
    db.commit()
    return hold_for(rows, [v.model_dump() for v in listed], asof=night)


RATIOS = [(10, 1), (1, 10), (2, 1), (1, 2), (3, 2)]
ratios = pytest.mark.parametrize(("frm", "to"), RATIOS, ids=[f"{t}-for-{f}" for f, t in RATIOS])


# --- the nights -----------------------------------------------------------------------------------------------


@ratios
@pytest.mark.parametrize("protected", [True, False], ids=["protected", "plain"])
@pytest.mark.parametrize("status", ["needs_review", "announced", "confirmed"])
def test_yahoo_early_moves_no_stored_bar_and_stores_massives(
    db, sec, source, frm, to, protected, status  # noqa: F811
):
    k = frm / to
    _start(db, sec, source, protected=protected)
    _waiting(db, sec, FRI, frm, to, status)
    before = _tape(db, sec)
    got = _run(db, sec, THU, k, moved=True)
    assert (got.session.label, got.session.source, got.appended) == (AGREED, M, 1)
    assert got.reversioned == 0 and got.protected_unlisted == 0
    after = _tape(db, sec)
    assert {d: c for d, c in after.items() if d != THU} == before
    assert after[THU] == pytest.approx(_traded(THU, k)[0])
    assert _held_rows(got, sec) == [] and _call_side(db, sec, THU) is None
    counts = _counts(db, sec.id)
    assert _run(db, sec, THU, k, moved=True).total == 0 and _counts(db, sec.id) == counts


@ratios
@pytest.mark.parametrize("when", ["early", "on_time"])
def test_the_first_session_moves_the_whole_company_once(
    db, sec, source, frm, to, when  # noqa: F811
):
    k = frm / to
    _start(db, sec, source)
    _waiting(db, sec, FRI, frm, to, "announced")
    _run(db, sec, THU, k, moved=when == "early")
    assert _on(_tape(db, sec), k) == "old"
    got = _run(db, sec, FRI, k, moved=True)
    assert (got.session.label, got.session.source, got.split_refused) == (AGREED, M, ())
    assert _on(_tape(db, sec), k) == "new" and _call_side(db, sec, FRI) is None
    bars = len(_rows(db, "fact_price_eod", sec.id))
    got = _run(db, sec, MON, k, moved=True)
    assert (got.appended, got.reversioned) == (1, 0)
    assert len(_rows(db, "fact_price_eod", sec.id)) == bars + 1
    assert _on(_tape(db, sec), k) == "new" and _held_rows(got, sec) == []


@pytest.mark.parametrize(("frm", "to"), [(10, 1), (1, 10)])
@pytest.mark.parametrize("moves", [MON, None], ids=["late", "never"])
def test_a_large_split_moves_on_its_first_session_when_yahoo_is_late_or_never(
    db, sec, source, frm, to, moves  # noqa: F811
):
    k = frm / to
    _start(db, sec, source)
    _waiting(db, sec, FRI, frm, to, "announced")
    want = {THU: "old", FRI: "new", MON: "new"}
    for d in NIGHTS:
        got = _run(db, sec, d, k, moved=moves is not None and d >= moves)
        assert (got.session.label, got.session.source) == (AGREED, M)
        assert _on(_tape(db, sec), k) == want[d]


@pytest.mark.parametrize(("frm", "to"), [(2, 1), (1, 2), (3, 2)])
@pytest.mark.parametrize("moves", [MON, None], ids=["late", "never"])
def test_a_split_under_three_waits_for_yahoo(db, sec, source, frm, to, moves):  # noqa: F811
    k = frm / to
    _start(db, sec, source)
    _waiting(db, sec, FRI, frm, to, "announced")
    want = {THU: "old", FRI: "old", MON: "new" if moves else "old"}
    for d in NIGHTS:
        _run(db, sec, d, k, moved=moves is not None and d >= moves)
        assert _on(_tape(db, sec), k) == want[d]


# --- a split the list does not trust yet (``traded_untrusted``) -----------------------------------------------


@ratios
def test_needs_review_keeps_the_real_step_until_confirmed(db, sec, source, frm, to):  # noqa: F811
    k = frm / to
    _start(db, sec, source)
    _waiting(db, sec, FRI, frm, to, "needs_review")
    _run(db, sec, THU, k, moved=True)
    for d in (FRI, MON):
        got = _run(db, sec, d, k, moved=True)
        assert (got.session.label, got.session.source, got.reversioned) == (AGREED, M, 0)
        assert _on(_tape(db, sec), k) == "old"
        assert _held_rows(got, sec) == [
            "a listed split has traded and still needs review: its price step stays in the stored history"
        ]
        assert (_call_side(db, sec, d) is not None) == (max(k, 1 / k) >= 3)
    _waiting(db, sec, FRI, frm, to, "confirmed")
    got = _run(db, sec, TUE, k, moved=True)
    assert _on(_tape(db, sec), k) == "new"
    assert got.split_refused == () and _held_rows(got, sec) == []


def test_needs_review_is_quiet_while_yahoo_has_not_moved(db, sec, source):  # noqa: F811
    _start(db, sec, source)
    _waiting(db, sec, FRI, 10, 1, "needs_review")
    for d in NIGHTS:
        got = _run(db, sec, d, 10.0, moved=False)
        assert (got.session.label, _held_rows(got, sec)) == (AGREED, [])


@ratios
def test_a_first_session_moved_earlier_stores_the_traded_bar(
    db, sec, source, frm, to  # noqa: F811
):
    """The list says Friday and the split trades on Thursday."""
    k = frm / to
    _start(db, sec, source)
    _waiting(db, sec, FRI, frm, to, "announced")
    got = _run(db, sec, THU, k, moved=True, first=THU)
    assert (got.session.label, got.session.source, got.reversioned) == (AGREED, M, 0)
    tape = _tape(db, sec)
    assert _on(tape, k, first=THU) == "old"
    assert tape[THU] == pytest.approx(_traded(THU, k, first=THU)[0])
    assert _held_rows(got, sec) == [
        "both sources show a listed split trading before its listed first session: check its date"
    ]


def test_a_split_that_traded_early_moves_once_the_list_has_its_date(db, sec, source):  # noqa: F811
    k = 10.0
    _start(db, sec, source)
    _waiting(db, sec, FRI, 10, 1, "announced")
    _run(db, sec, THU, k, moved=True, first=THU)
    # in force on the wrong day: the guard refuses to leave two scales, and says so
    got = _run(db, sec, FRI, k, moved=True, first=THU)
    assert got.split_refused and got.reversioned == 0
    assert _on(_tape(db, sec), k, first=THU) == "old"
    _dated(db, sec, FRI, THU)
    got = _run(db, sec, MON, k, moved=True, first=THU)
    assert got.split_refused == () and _on(_tape(db, sec), k, first=THU) == "new"


def test_the_open_choice_is_one_function(db, sec, source, monkeypatch):  # noqa: F811
    """Returning the split from ``traded_untrusted`` moves the whole company, protected bars too."""
    k = 10.0
    _start(db, sec, source)
    _waiting(db, sec, FRI, 10, 1, "needs_review")
    _run(db, sec, THU, k, moved=True)
    now = su.traded_untrusted
    monkeypatch.setattr(su, "traded_untrusted", lambda s, first: (now(s, first)[0], s))
    got = _run(db, sec, FRI, k, moved=True)
    assert got.split_refused == () and _on(_tape(db, sec), k) == "new"
    assert _call_side(db, sec, FRI) is None


# --- what is not undone ---------------------------------------------------------------------------------------

UNLISTED_ROW = (
    "Yahoo moved its history by the size of a split that is not listed: the stored history was kept"
)


@pytest.mark.parametrize("status", ["rejected", "revoked", None])
def test_an_unlisted_rebase_is_held_counted_and_named(db, sec, source, status):  # noqa: F811
    _start(db, sec, source)
    if status:
        _waiting(db, sec, FRI, 10, 1, status)
    before = _tape(db, sec)
    for d in (THU, FRI):  # night after night; the real price never moves
        got = _run(db, sec, d, 10.0, moved=True, first=TUE)
        assert (got.session.label, got.session.source, got.reversioned) == (HELD, M, 0)
        assert _held_rows(got, sec) == [UNLISTED_ROW]
    tape = _tape(db, sec)
    assert {d: tape[d] for d in before} == before and _on(tape, 10.0) == "old"


def test_an_unlisted_split_that_really_trades_is_stored_as_traded(db, sec, source):  # noqa: F811
    _start(db, sec, source, THU)
    got = _run(db, sec, FRI, 10.0, moved=True)
    assert (got.session.label, got.session.source, got.reversioned) == (AGREED, M, 0)
    assert _held_rows(got, sec) == [UNLISTED_ROW]
    # once it is listed the history follows
    _waiting(db, sec, FRI, 10, 1, "confirmed")
    got = _run(db, sec, MON, 10.0, moved=True)
    assert _on(_tape(db, sec), 10.0) == "new" and _held_rows(got, sec) == []


def _cross(db, sec, got, d, k):  # noqa: F811
    """The night's cross-check over this one company."""
    name = NameResult(TK, sec.id, 0, 0, None, 0, tape_edge=d)
    name.price_answer, name.price_session = got.answer, got.session
    judged, _, _ = tc.names_of([type("R", (), {"ingested": [name], "tape_stale": ()})])
    out = tc.judge(
        session=d,
        asof=d,
        judged=judged,
        stale=(),
        stored={sec.id: _traded(d, k)[0]},
        massive=_file(d, _traded(d, k)[0]),
        listed={sec.id: isec.listed_splits(db, sec.id, tenant_id=DATA_TENANT_ID)},
        tolerance=0.02,
        filled={sec.id},
    )
    db.commit()
    return out


@pytest.mark.parametrize(("frm", "to"), [(10, 1), (1, 10), (2, 1)])
@pytest.mark.parametrize("protected", [True, False], ids=["protected", "plain"])
def test_an_unlisted_split_is_held_until_it_is_listed(
    db, sec, source, frm, to, protected  # noqa: F811
):
    k = frm / to
    _start(db, sec, source, protected=protected)
    before = _tape(db, sec)
    nights = DAYS[DAYS.index(THU) :][:12]  # the night before, the first session, then ten more
    for d in nights:
        got = _run(db, sec, d, k, moved=True)
        want = (HELD if d == THU else AGREED, M, 1, 0)
        assert (got.session.label, got.session.source, got.appended, got.reversioned) == want
        assert [s.kind for s in price_skips(got, sec)] == [PRICE_SESSION_HELD]
        assert _held_rows(got, sec) == [UNLISTED_ROW]
        assert (got.protected_unlisted, got.protected_unclear, got.protected_revised) == (0, 0, 0)
        cross = _cross(db, sec, got, d, k)
        assert (cross.compared, len(cross.disagree)) == (1, d == THU)
        tape = _tape(db, sec)
        assert {x: tape[x] for x in before} == before
        assert tape[d] == pytest.approx(_traded(d, k)[0])
    _waiting(db, sec, FRI, frm, to, "confirmed")
    late = DAYS[DAYS.index(nights[-1]) + 1]
    got = _run(db, sec, late, k, moved=True)
    assert got.split_refused == () and price_skips(got, sec) == ()
    assert _on(_tape(db, sec), k) == "new"
    bars = len(_rows(db, "fact_price_eod", sec.id))
    got = _run(db, sec, DAYS[DAYS.index(late) + 1], k, moved=True)
    assert (got.appended, got.reversioned) == (1, 0) and price_skips(got, sec) == ()
    assert len(_rows(db, "fact_price_eod", sec.id)) == bars + 1


def _old_difference(scale, listed=(), session=THU):
    """Yahoo's pull over a store that stands ``scale(i)`` from it on its ``i``-th session."""
    bars = _yahoo(session, 1.0, moved=False).bars
    stored = {b["d"]: b | {"close": b["close"] / scale(i)} for i, b in enumerate(bars[:-1])}
    return su.on_store_scale(bars, VendorAnswer(), stored, listed, session, theirs=None).unlisted


def test_an_old_difference_is_not_held():
    # Yahoo repairs a stretch inside its history: sessions before it never moved
    assert _old_difference(lambda i: 10 if 3 <= i < 8 else 1) is None
    # a split in force that Yahoo lacks, or has twice, before its first session
    split = [_split(10, first=DAYS[6])]
    for off in (10, 0.1):
        assert _old_difference(lambda i, off=off: off if i < 6 else 1, split) is None
        # the same step is held when that split is not what explains it
        assert _old_difference(lambda i, off=off: off if i < 6 else 1) == pytest.approx(off)
    # an earlier split of the same size explains nothing after it
    first = [_split(10, first=DAYS[2])]
    assert _old_difference(lambda i: 10 if i < 8 else 1, first) == pytest.approx(10)
    # one bad session since the step does not end the hold
    assert _old_difference(lambda i: 10 if i < 6 else 5 if i == 10 else 1) == pytest.approx(10)


@pytest.mark.parametrize("alone", ["yahoo", "massive"])
def test_a_lone_bar_an_unlisted_move_away_is_not_stored(db, sec, source, alone):  # noqa: F811
    _start(db, sec, source)
    if alone == "yahoo":
        got = _run(db, sec, THU, 10.0, moved=True, file=False)
    else:
        pull = _yahoo(THU, 10.0, moved=True).bars
        got = _night_of(db, sec, THU, file=_file(THU, 100.0), yahoo=_Yahoo(pull[:-1]))
    assert (got.session.source, _close(db, sec.id)) == (None, None)
    assert _held_rows(got, sec) == [UNLISTED_ROW]


def test_a_small_unlisted_move_is_stored_as_before(db, sec, source):  # noqa: F811
    """A spin-off's size: under a split's, so Yahoo's history is followed."""
    _start(db, sec, source, protected=False)
    got = _run(db, sec, THU, 1.2, moved=True)
    assert got.reversioned > 0 and got.session.note is None


def _series(k, listed, *, theirs=None, stored_through=WED, session=THU, moved=True, first=FRI):
    stored = {b["d"]: b for b in _yahoo(stored_through, k, moved=False).bars}
    bars = _yahoo(session, k, moved=moved, first=first).bars
    return su.on_store_scale(bars, VendorAnswer(), stored, listed, session, theirs=theirs)


def test_a_split_beyond_the_window_is_not_undone():
    near = _series(10.0, [_split(10, first=MON, status="announced")])
    assert near.undone and near.unlisted is None
    far = _series(10.0, [_split(10, first=TUE, status="announced")])
    assert not far.undone and far.unlisted == pytest.approx(10.0)


def test_too_few_sessions_undo_nothing():
    split = [_split(10, first=FRI, status="announced")]
    two = {b["d"]: b for b in _yahoo(WED, 10.0, moved=False).bars[-2:]}
    bars = _yahoo(THU, 10.0, moved=True).bars
    got = su.on_store_scale(bars, VendorAnswer(), two, split, THU, theirs=None)
    assert (got.bars, got.undone, got.unlisted) == (bars, frozenset(), None)


def test_a_store_that_took_the_split_early_goes_back_as_any_restatement():
    listed = [_split(10, first=TUE, status="announced")]
    stored = {b["d"]: b for b in _yahoo(WED, 10.0, moved=True).bars}
    bars = _yahoo(THU, 10.0, moved=False).bars
    got = su.on_store_scale(bars, VendorAnswer(), stored, listed, THU, theirs=None)
    assert (got.bars, got.unlisted) == (bars, None)


def test_a_first_session_moved_later(db, sec, source):  # noqa: F811
    """Yahoo moves for Friday; on Friday the list says Tuesday, and the split trades then."""
    k = 10.0
    _start(db, sec, source)
    _waiting(db, sec, FRI, 10, 1, "announced")
    _run(db, sec, THU, k, moved=True, first=TUE)
    _dated(db, sec, FRI, TUE)
    for d in (FRI, MON):
        got = _run(db, sec, d, k, moved=True, first=TUE)
        assert (got.session.label, got.session.source, got.reversioned) == (AGREED, M, 0)
    got = _run(db, sec, TUE, k, moved=True, first=TUE)
    tape = _tape(db, sec)
    assert max(tape.values()) / min(tape.values()) < 1.01 and tape[TUE] > 90


# --- the session, a lone bar, rounding and what else reads Yahoo ----------------------------------------------


def test_a_run_after_midnight_is_still_the_evening_before(db, sec, source):  # noqa: F811
    _start(db, sec, source)
    _waiting(db, sec, FRI, 10, 1, "announced")
    before = _tape(db, sec)
    got = isec.ingest_bars_for_security(
        db,
        sec,
        tenant_id=DATA_TENANT_ID,
        force_refresh=True,
        source=_yahoo(THU, 10.0, moved=True),
        now=datetime.combine(FRI, time(0, 30), tzinfo=timezone(timedelta(hours=-5))),
        gap_source=_gap(tonight=_file(THU, _traded(THU, 10.0)[0])),
    )
    db.commit()
    assert (got.session.session, got.session.label, got.session.source) == (THU, AGREED, M)
    assert {d: c for d, c in _tape(db, sec).items() if d != THU} == before


@pytest.mark.parametrize("status", ["needs_review", "announced"])
def test_a_lone_bar_that_does_not_fit_the_history_is_refused(db, sec, source, status):  # noqa: F811
    """The store took the split early, before the switch: the as-traded bar would be a step."""
    source(Y)
    _night_of(db, sec, WED, yahoo=_yahoo(WED, 10.0, moved=True))
    source(M)
    _waiting(db, sec, FRI, 10, 1, status)
    blank = _Yahoo(_yahoo(WED, 10.0, moved=True).bars)
    got = _night_of(db, sec, THU, file=_file(THU, _traded(THU, 10.0)[0]), yahoo=blank)
    assert (got.session.source, got.session.why) == (None, gf.WHY_PENDING_SPLIT)
    assert _close(db, sec.id) is None


@pytest.mark.parametrize("status", ["needs_review", "announced"])
def test_a_lone_bar_that_fits_the_history_is_stored(db, sec, source, status):  # noqa: F811
    _start(db, sec, source)
    _waiting(db, sec, FRI, 10, 1, status)
    blank = _Yahoo(_yahoo(WED, 10.0, moved=True).bars)
    got = _night_of(db, sec, THU, file=_file(THU, _traded(THU, 10.0)[0]), yahoo=blank)
    assert (got.session.label, got.session.source) == (ONE_SOURCE, M)


def test_yahoos_last_price_is_undone_with_its_history(db, sec, source):  # noqa: F811
    _start(db, sec, source)
    _waiting(db, sec, FRI, 10, 1, "announced")
    pull = _Last(_yahoo(WED, 10.0, moved=True).bars, _traded(THU, 10.0)[0] * 10, THU)
    got = _run(db, sec, THU, 10.0, moved=True, yahoo=pull)
    assert (got.session.label, got.session.source) == (AGREED, M)


def test_undone_bars_are_not_rewritten_for_rounding(db, sec, source):  # noqa: F811
    _start(db, sec, source, protected=False)
    _waiting(db, sec, FRI, 1, 10, "announced")
    pull = _yahoo(THU, 0.1, moved=True).bars
    for b in pull:
        b["close"] = round(b["close"], 2)
    assert _run(db, sec, THU, 0.1, moved=True, yahoo=_Yahoo(pull)).reversioned == 0
    # a real correction in the newest sessions still lands
    pull[-2]["close"] *= 1.05
    assert _run(db, sec, THU, 0.1, moved=True, yahoo=_Yahoo(pull)).reversioned == 1


def test_yahoos_recorded_answer_is_the_undone_one(db, sec, source):  # noqa: F811
    _start(db, sec, source)
    _waiting(db, sec, FRI, 10, 1, "needs_review")
    _run(db, sec, THU, 10.0, moved=True)
    assert _reads(db, sec.id)[-1] == (THU, pytest.approx(_traded(THU, 10.0)[0]))
    # so the split evidence sees the split where it traded, and the list can confirm it from the tape
    _run(db, sec, FRI, 10.0, moved=True)
    rows = ds._first_served(db, DATA_TENANT_ID, sec.id, WED, FRI)
    db.commit()
    assert float(rows[FRI]["close"]) / float(rows[THU]["close"]) == pytest.approx(10, rel=0.01)


def test_the_cross_check_agrees_on_each_night(db, sec, source):  # noqa: F811
    k = 10.0
    _start(db, sec, source)
    _waiting(db, sec, FRI, 10, 1, "announced")
    for d in NIGHTS:
        got = _run(db, sec, d, k, moved=True)
        name = NameResult(TK, sec.id, 0, 0, None, 0, tape_edge=d)
        name.price_answer, name.price_session = got.answer, got.session
        judged, _, _ = tc.names_of([type("R", (), {"ingested": [name], "tape_stale": ()})])
        cross = tc.judge(
            session=d,
            asof=d,
            judged=judged,
            stale=(),
            stored={sec.id: _traded(d, k)[0]},
            massive=_file(d, _traded(d, k)[0]),
            listed={sec.id: isec.listed_splits(db, sec.id, tenant_id=DATA_TENANT_ID)},
            tolerance=0.02,
            filled={sec.id},
        )
        db.commit()
        assert (cross.compared, cross.disagree) == (1, ())


@pytest.mark.parametrize("listed", [True, False])
def test_a_benchmark_follows_the_same_undo(db, source, listed):  # noqa: F811
    source(Y)
    _bench(db, WED, 10.0, yahoo=_yahoo(WED, 10.0, moved=False))
    source(M)
    if listed:
        for sid in benchmark_ids(db, tenant_id=DATA_TENANT_ID).values():
            _waiting(db, SimpleNamespace(id=sid), FRI, 10, 1, "announced")
    out = _bench(db, THU, _traded(THU, 10.0)[0], yahoo=_yahoo(THU, 10.0, moved=True))
    want = (None, AGREED if listed else HELD, M, 0)
    assert {(r.error, r.session.label, r.session.source, r.bars_restated) for r in out} == {want}
    rows = {s.reason for r in out for s in r.ingest_skips}
    assert rows == (set() if listed else {UNLISTED_ROW})


def test_with_yahoo_first_nothing_is_undone(db, sec, source):  # noqa: F811
    source(Y)
    _night_of(db, sec, WED, yahoo=_yahoo(WED, 10.0, moved=False))
    _waiting(db, sec, FRI, 10, 1, "announced")
    got = _run(db, sec, THU, 10.0, moved=True)
    assert got.session.source == Y and _on(_tape(db, sec), 10.0) == "new"


def test_the_undo_copies_no_number():
    text = inspect.getsource(su)
    for number in ("0.03", "1.03", "0.8", "1.8", "1.045", "= 3", "= 5", "= 2"):
        assert number not in text
