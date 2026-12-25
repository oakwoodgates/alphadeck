"""When a protected bar follows its history onto a split's scale, and when it is left and counted. Pure."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from fractions import Fraction

import pytest

from domain.splits import ListedSplit
from ingest.prices.protected_scale import (
    YahooRead,
    answer_scales,
    lacking,
    neighbors,
    plan_rescale,
)

D = [date(2026, 3, 2) + timedelta(days=i) for i in range(12)]
OLD, NEW = datetime(2026, 3, 5, tzinfo=timezone.utc), datetime(2026, 3, 20, tzinfo=timezone.utc)


def _split(first: date, k) -> ListedSplit:
    return ListedSplit(first, first, Decimal(str(k)), Decimal(1), "confirmed")


def _bar(close=10.0, factor=1, at=OLD):
    return {"close": close, "factor": Decimal(str(factor)), "recorded_at": at}


def _plan(protected, splits, *, beside=None, served=None, first=None, first_night=()):
    """``beside``: unprotected date -> (its close when the protected bars were stored, its close now)."""
    beside = beside or {}
    return plan_rescale(
        protected,
        splits,
        first_night=first_night,
        near=neighbors(protected, beside, splits),
        versions={d: [{"close": was, "recorded_at": OLD}] for d, (was, _) in beside.items()},
        after={d: {"close": now} for d, (_, now) in beside.items()} | dict(protected),
        served={d: {"close": c} for d, c in (served or {}).items()},
        first=first or {},
    )


def _said(plan):
    return plan.factors, plan.unlisted, plan.unclear


def test_a_small_split_moves_the_bar_by_the_listed_factor_not_the_measured_one():
    splits = [_split(D[8], 1.05)]
    got = _plan({D[3]: _bar()}, splits, beside={D[i]: (10.0, 10.49) for i in (1, 2, 4)})
    assert _said(got) == ({D[3]: Fraction(21, 20)}, 0, 0)


def test_a_bar_that_already_carries_the_split_is_never_moved_again():
    splits = [_split(D[8], 2)]
    carried = {D[3]: _bar(20.0, factor=2)}
    # Yahoo serving the split twice, and neighbors that only now reach the list's scale
    got = _plan(carried, splits, beside={D[2]: (10.0, 20.0)}, served={D[3]: 40.0})
    assert _said(got) == ({}, 0, 0)


def test_only_the_split_a_bar_lacks_is_applied():
    splits = [_split(D[6], 2), _split(D[9], 5)]
    assert lacking(D[3], Decimal(2), splits) == (splits[1],)
    both = {D[3]: _bar(20.0, factor=2), D[7]: _bar(20.0)}
    got = _plan(both, splits, first_night=(splits[1],))
    assert _said(got) == ({D[3]: Fraction(5), D[7]: Fraction(5)}, 0, 0)
    assert _plan({D[3]: _bar(100.0, factor=10)}, splits, first_night=(splits[1],)).factors == {}


def test_a_bar_the_list_was_revised_under_is_counted_apart_and_only_a_newer_split_moves_it():
    """Rescaled x3, then the list says x2: no listed factor puts that right."""
    was = _split(D[2], 2)
    assert lacking(D[1], Decimal(3), [was]) is None
    stranded = {D[1]: _bar(30.0, factor=3)}
    got = _plan(stranded, [was], beside={D[0]: (20.0, 20.0)}, served={D[1]: 20.0})
    assert (_said(got), got.revised) == (({}, 0, 0), 1)
    newer = _split(D[8], 4)  # first session after the bar was stored: its factor cannot hold it
    moved = _plan(stranded, [was, newer], beside={D[0]: (20.0, 80.0)})
    assert (_said(moved), moved.revised) == (({D[1]: Fraction(4)}, 0, 0), 1)
    # a first night moves the whole company, this bar with it
    night = _plan(stranded, [was, newer], first_night=(newer,))
    assert (night.factors, night.revised) == ({D[1]: Fraction(4)}, 1)


def _late(versions, served=None):
    """A session before a x2 split, filled as traded after the split's first session."""
    bar = {D[3]: _bar(at=NEW)}
    near = {D[3]: tuple(versions)}
    held = {d: [{"close": c, "recorded_at": at} for c, at in vs] for d, vs in versions.items()}
    return plan_rescale(
        bar,
        [_split(D[8], 2)],
        near=near,
        versions=held,
        after={d: vs[-1] for d, vs in held.items()} | bar,
        served=served or {},
        first={},
    )


def test_a_late_fill_beside_a_history_already_rebased_follows_it():
    rebased = [(10.0, OLD), (20.0, NEW - timedelta(days=1))]
    assert _said(_late({D[2]: rebased, D[4]: rebased})) == ({D[3]: Fraction(2)}, 0, 0)
    waiting = [(10.0, OLD)]
    assert _said(_late({D[2]: waiting})) == ({}, 0, 0)


def test_a_late_fill_beside_a_history_first_stored_after_the_split_is_counted():
    """No version from before the split says whether those bars ever moved."""
    loaded = [(20.0, NEW - timedelta(days=1))]
    assert _said(_late({D[2]: loaded, D[4]: loaded})) == ({}, 0, 1)


def test_one_or_two_sessions_level_alone_decide_nothing():
    """No earlier answer and no neighbor: two sources 20% apart are not a 6-for-5 split."""
    splits = [_split(D[8], 1.2)]
    for n, want in (
        (1, ({}, 0, 1)),
        (2, ({}, 0, 2)),
        (3, ({D[i]: Fraction(6, 5) for i in range(3)}, 0, 0)),
    ):
        bars = {D[i]: _bar() for i in range(n)}
        assert _said(_plan(bars, splits, served={d: 12.0 for d in bars})) == want


@pytest.mark.parametrize("move", [1.05, 1.2, 1.5, 0.5, 4.0])
def test_an_unlisted_move_is_counted_from_five_percent_up_on_three_readings(move):
    def beside(n, k=move):
        return {D[i]: (10.0, round(10.0 * k, 2)) for i in range(n)}

    for splits in ([], [_split(D[8], 10)]):
        assert _said(_plan({D[5]: _bar()}, splits, beside=beside(3))) == ({}, 1, 0)
    assert _said(_plan({D[5]: _bar()}, [], beside=beside(2))) == ({}, 0, 0)
    assert _said(_plan({D[5]: _bar()}, [], beside=beside(3, 1.03))) == ({}, 0, 0)
    bars = {D[i]: _bar() for i in range(3)}
    assert _said(_plan(bars, [], served={d: 10.0 * move for d in bars})) == ({}, 3, 0)


def test_neighbors_that_have_not_moved_outweigh_yahoos_own_rebase():
    """Their new bars were held or refused: moving the protected bar alone would be the step."""
    got = _plan(
        {D[3]: _bar()},
        [_split(D[8], 2)],
        beside={D[2]: (10.0, 10.0), D[4]: (10.0, 10.0)},
        served={D[3]: 20.0},
        first={D[3]: YahooRead(10.0, 10.0)},
    )
    assert _said(got) == ({}, 0, 1)


def test_waiting_for_yahoo_is_quiet_and_no_evidence_at_all_is_counted():
    splits = [_split(D[8], 2)]
    assert _said(_plan({D[3]: _bar()}, splits, served={D[3]: 10.0})) == ({}, 0, 0)
    assert _said(_plan({D[3]: _bar()}, splits)) == ({}, 0, 1)


def test_one_session_that_was_always_a_split_apart_is_not_a_rebase():
    """Yahoo was at twice the bar when it first answered and still is: alone, that names no move."""
    first = {D[3]: YahooRead(20.0, 10.0)}
    alone = _plan({D[3]: _bar()}, [_split(D[8], 2)], served={D[3]: 20.0}, first=first)
    assert _said(alone) == ({}, 0, 1)
    # Yahoo moving by the split since names it, whatever the standing gap
    gone = _plan(
        {D[3]: _bar()}, [_split(D[8], 2)], served={D[3]: 26.0}, first={D[3]: YahooRead(13.0, 10.0)}
    )
    assert gone.factors == {D[3]: Fraction(2)}


def test_yahoos_correction_of_one_answer_is_not_a_rebase():
    first = {D[3]: YahooRead(5.0, 10.0)}
    got = _plan({D[3]: _bar()}, [_split(D[8], 2)], served={D[3]: 10.0}, first=first)
    assert _said(got) == ({}, 0, 0)


def test_the_scale_yahoo_answered_on():
    splits = [_split(D[8], 4)]
    bar = {D[3]: _bar(42.0, factor=4)}
    plain = {D[2]: {"close": 40.0}, D[4]: {"close": 40.0}}

    def scale(served, after=plain, first=None):
        return answer_scales(bar, splits, after=after, served=served, first=first or {})[D[3]]

    raw = {D[2]: {"close": 10.0}, D[3]: {"close": 14.0}, D[4]: {"close": 10.0}}
    assert scale(raw) == Fraction(1, 4)
    assert scale({d: {"close": b["close"] * 4} for d, b in raw.items()}) == 1
    assert scale({D[3]: {"close": 14.0}}, after={}) is None  # nothing to read it against
    assert scale(
        {D[3]: {"close": 14.0}}, after={}, first={D[3]: YahooRead(14.0, 10.5)}
    ) == Fraction(1, 4)
