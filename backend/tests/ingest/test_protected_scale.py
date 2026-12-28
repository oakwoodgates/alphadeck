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


TWO_THIRDS = Fraction(2, 3)


def _split(first: date, k) -> ListedSplit:
    k = Fraction(str(k))
    return ListedSplit(first, first, Decimal(k.numerator), Decimal(k.denominator), "confirmed")


def _bar(close=10.0, factor=1, at=OLD):
    return {"close": close, "factor": Decimal(str(float(factor))), "recorded_at": at}


def _plan(protected, splits, *, beside=None, served=None, last=None, first_night=()):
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
        last=last or {},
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


def test_a_bar_the_list_was_revised_under_moves_only_with_a_first_night():
    """Rescaled x3, then the list says x2: no listed factor puts that right."""
    was, newer = _split(D[2], 2), _split(D[8], 4)
    assert lacking(D[1], Decimal(3), [was]) is None
    stranded = {D[1]: _bar(30.0, factor=3)}
    # a split dated after the bar was stored, or one whose date was corrected to then: it may carry either
    got = _plan(stranded, [was, newer], beside={D[0]: (20.0, 80.0)})
    assert (_said(got), got.revised) == (({}, 0, 0), 1)
    night = _plan(stranded, [was, newer], first_night=(newer,))
    assert (night.factors, night.revised) == ({D[1]: Fraction(4)}, 1)


def _seen(bar, splits, neighbor):
    """One protected session beside three that share ``neighbor``'s versions, ``(close, stored)`` oldest first."""
    near = D[:3]
    return plan_rescale(
        {D[3]: bar},
        splits,
        near={D[3]: tuple(near)},
        versions={x: [{"close": c, "recorded_at": at} for c, at in neighbor] for x in near},
        after={x: {"close": neighbor[-1][0]} for x in near} | {D[3]: bar},
        served={},
        last={},
    )


def test_one_rebase_is_never_applied_twice_when_two_splits_share_a_ratio():
    """Two 3-for-2 splits, Yahoo re-based for one: the bar follows once, then waits, counted, for the other."""
    splits = [_split(D[5], Fraction(2, 3)), _split(D[9], Fraction(2, 3))]
    night = [NEW + timedelta(days=i) for i in range(3)]
    raw = [(90.0, OLD)]
    assert _said(_seen(_bar(90.0), splits, [*raw, (60.0, night[0])])) == ({D[3]: TWO_THIRDS}, 0, 0)
    bar = _bar(60.0, factor=TWO_THIRDS, at=night[0])
    for rebased in ([*raw, (60.0, night[0])], [*raw, (60.0, night[0]), (60.0, night[1])]):
        assert _said(_seen(bar, splits, rebased)) == ({}, 0, 1)
    assert _said(_seen(bar, splits, [*raw, (60.0, night[0]), (40.0, night[2])])) == (
        {D[3]: TWO_THIRDS},
        0,
        0,
    )
    both = _seen(_bar(90.0), splits, [*raw, (40.0, night[0])])
    assert _said(both) == ({D[3]: TWO_THIRDS**2}, 0, 0)


@pytest.mark.parametrize("split, moved", [(Fraction(10, 11), 0.94), (2, 1.9), (2, 2.1)])
def test_a_move_near_a_listed_factor_is_not_that_split(split, moved):
    """Neighbors restated by 6% beside a 10-for-11, or moved x1.9 beside a x2."""
    beside = {D[i]: (10.0, 10.0 * moved) for i in (1, 2, 4)}
    got = _plan({D[3]: _bar()}, [_split(D[8], split)], beside=beside)
    assert got.factors == {} and got.unlisted + got.unclear == 1


def test_a_bar_filled_after_its_neighbors_were_rebased_is_counted_not_inferred():
    before = NEW - timedelta(days=1)
    for held in ([(10.0, OLD), (20.0, before)], [(20.0, before)]):
        assert _said(_seen(_bar(at=NEW), [_split(D[8], 2)], held)) == ({}, 0, 1)
    assert _said(_seen(_bar(at=OLD), [_split(D[8], 2)], [(20.0, before)])) == ({}, 0, 1)


@pytest.mark.parametrize("n", [1, 3, 6])
def test_a_level_alone_never_rescales(n):
    """Yahoo a split apart from every protected bar, with no earlier answer or always so: counted."""
    bars = {D[i]: _bar() for i in range(n)}
    served = {d: 20.0 for d in bars}
    for last in ({}, {d: YahooRead(20.0, 10.0) for d in bars}):
        assert _said(_plan(bars, [_split(D[8], 2)], served=served, last=last)) == ({}, 0, n)


@pytest.mark.parametrize("move", [1.05, 1.2, 1.5, 0.5, 4.0])
def test_an_unlisted_move_is_counted_from_five_percent_up_on_three_sessions(move):
    def beside(n, k=move):
        return {D[i]: (10.0, round(10.0 * k, 2)) for i in range(n)}

    for splits in ([], [_split(D[8], 10)]):
        assert _said(_plan({D[5]: _bar()}, splits, beside=beside(3))) == ({}, 1, 0)
    # two bars reading the same two neighbors is four moves and two sessions
    assert _said(_plan({D[5]: _bar(), D[6]: _bar()}, [], beside=beside(2))) == ({}, 0, 0)
    assert _said(_plan({D[5]: _bar()}, [], beside=beside(3, 1.03))) == ({}, 0, 0)
    bars = {D[i]: _bar() for i in range(3)}
    served, last = {d: 10.0 * move for d in bars}, {d: YahooRead(10.0, 10.0) for d in bars}
    assert _said(_plan(bars, [], served=served, last=last)) == ({}, 3, 0)
    # left off the record, so the move stays readable once its split is listed
    kept = answer_scales(
        bars, [], after=bars, served={d: {"close": c} for d, c in served.items()}, last=last
    )
    assert set(kept.values()) == {None}


def test_one_or_two_sessions_moving_by_a_lacked_factor_rescale_nothing():
    """One neighbor restated, or one Yahoo correction, by about a 3-for-2: three sessions must agree."""
    splits = [_split(D[8], 1.5)]
    for n in (1, 2, 3):
        moved = {D[4]: Fraction(3, 2)} if n == 3 else {}
        got = _plan({D[4]: _bar()}, splits, beside={D[i]: (10.0, 15.0) for i in range(n)})
        assert _said(got) == (moved, 0, 0 if moved else 1)
        bars = {D[i]: _bar() for i in range(n)}
        served, last = dict.fromkeys(bars, 15.0), dict.fromkeys(bars, YahooRead(10.0, 10.0))
        got = _plan(bars, splits, served=served, last=last)
        assert _said(got) == ((dict.fromkeys(bars, Fraction(3, 2)), 0, 0) if moved else ({}, 0, n))
    # two bars reading the same two neighbors is still two sessions
    got = _plan({D[4]: _bar(), D[5]: _bar()}, splits, beside={D[i]: (10.0, 15.0) for i in range(2)})
    assert _said(got) == ({}, 0, 2)


def test_only_dates_stored_by_the_bars_own_time_are_its_neighbors():
    held = {d: [{"close": 10.0, "recorded_at": OLD if d < D[6] else NEW}] for d in D if d != D[6]}
    assert neighbors({D[6]: _bar()}, held, [], lambda _: held) == {D[6]: tuple(D[5:0:-1])}
    assert D[7] in neighbors({D[6]: _bar()}, held, [])[D[6]]


def test_neighbors_that_have_not_moved_outweigh_yahoos_own_rebase():
    """Their new bars were held or refused: moving the protected bar alone would be the step."""
    got = _plan(
        {D[3]: _bar()},
        [_split(D[8], 2)],
        beside={D[2]: (10.0, 10.0), D[4]: (10.0, 10.0)},
        served={D[3]: 20.0},
        last={D[3]: YahooRead(10.0, 10.0)},
    )
    assert _said(got) == ({}, 0, 1)


def test_a_bar_that_lacks_a_split_and_has_seen_no_move_is_always_counted():
    splits = [_split(D[8], 2)]
    waiting = _plan({D[3]: _bar()}, splits, served={D[3]: 10.0}, last={D[3]: YahooRead(10.0, 10.0)})
    assert _said(waiting) == ({}, 0, 1)
    assert _said(_plan({D[3]: _bar()}, splits, beside={D[2]: (10.0, 10.0)})) == ({}, 0, 1)
    assert _said(_plan({D[3]: _bar()}, splits)) == ({}, 0, 1)


def test_yahoos_own_move_is_read_across_a_standing_gap():
    """Yahoo 30% above the bars before and after: only the split moved it."""
    bars, twice = {d: _bar() for d in D[:3]}, dict.fromkeys(D[:3], Fraction(2))
    served = dict.fromkeys(bars, 26.0)
    last = dict.fromkeys(bars, YahooRead(13.0, 10.0))
    assert _said(_plan(bars, [_split(D[8], 2)], served=served, last=last)) == (twice, 0, 0)
    # the pair on record already on the new scale, the bars not moved that night: still the same move
    last = dict.fromkeys(bars, YahooRead(26.0, 20.0))
    assert _plan(bars, [_split(D[8], 2)], served=served, last=last).factors == twice


def test_the_scale_yahoo_answered_on():
    splits = [_split(D[8], 4)]
    bar = {D[3]: _bar(42.0, factor=4)}
    plain = {D[2]: {"close": 40.0}, D[4]: {"close": 40.0}}

    def scale(served, after=plain, last=None):
        return answer_scales(bar, splits, after=after, served=served, last=last or {})[D[3]]

    raw = {D[2]: {"close": 10.0}, D[3]: {"close": 14.0}, D[4]: {"close": 10.0}}
    assert scale(raw) == Fraction(1, 4)
    assert scale({d: {"close": b["close"] * 4} for d, b in raw.items()}) == 1
    assert scale({D[3]: {"close": 14.0}}, after={}) is None  # nothing to read it against
    assert scale({D[3]: {"close": 14.0}}, after={}, last={D[3]: YahooRead(14.0, 10.5)}) == Fraction(
        1, 4
    )
