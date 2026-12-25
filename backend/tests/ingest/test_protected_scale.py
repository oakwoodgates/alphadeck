"""When a protected bar follows its history onto a split's scale, and when it is left and counted. Pure."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from fractions import Fraction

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


def test_a_factor_that_is_no_product_of_listed_splits_is_counted_and_left():
    assert lacking(D[3], Decimal(3), [_split(D[8], 2)]) is None
    got = _plan({D[3]: _bar(30.0, factor=3)}, [_split(D[8], 2)], beside={D[2]: (10.0, 20.0)})
    assert _said(got) == ({}, 0, 1)


def test_neighbors_that_have_not_moved_outweigh_yahoos_own_rebase():
    """Their new bars were held or refused: moving the protected bar alone would be the step."""
    got = _plan(
        {D[3]: _bar()},
        [_split(D[8], 2)],
        beside={D[2]: (10.0, 10.0), D[4]: (10.0, 10.0)},
        served={D[3]: 20.0},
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
