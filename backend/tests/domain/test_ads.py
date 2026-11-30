"""``domain/ads.py`` — the ONE ADS rule every cap path reads (steward platform plan W4). Pure: rows in, divisor out.

Rule zero: a cap marked right that is wrong is the worst outcome, so every case the rule cannot price exactly is
WITHHELD with its reason, never 1:1. The BWAY case is prod's (2026-11-30, Ticker Lookup): a 2025-12-31 count with the
post-change ratio 1 and the 2026-03-03 ADS change listed as a split read 755,116,767 at x2.0, twice the cap.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from fractions import Fraction

import pytest

from domain import ads
from domain.splits import STATUS_CONFIRMED, STATUS_NEEDS_REVIEW, ListedSplit

COUNTED = date(2025, 12, 31)


def fact(status=None, ratio=None, exact=None, changes_on=None, valid_from=COUNTED):
    return {
        "shares": 39_165_806,
        "valid_from": valid_from,
        "ads_ratio": ratio,
        "ads_ratio_status": status,
        "ads_shares_per_ads": exact,
        "ads_ratio_changes_on": changes_on,
    }


def split(first: date, old: int, new: int, status: str = STATUS_CONFIRMED) -> ListedSplit:
    return ListedSplit(
        key_date=first,
        effective_date=first,
        ratio_from=Decimal(old),
        ratio_to=Decimal(new),
        status=status,
    )


# --- storage: the exact column first, the 0025 integer as before -------------------------------------------------


def test_a_row_stored_before_0222_reads_its_integer_exactly_as_before():
    assert ads.ratio_of({"ads_ratio": 5, "ads_ratio_status": "known"}) == Fraction(5)
    assert ads.ratio_float({"ads_ratio": 5}) == 5 and isinstance(
        ads.ratio_float({"ads_ratio": 5}), int
    )
    assert ads.ratio_of({}) is None


def test_the_exact_column_wins_and_reads_a_fraction_exactly():
    assert ads.ratio_of({"ads_ratio": None, "ads_shares_per_ads": Decimal("0.1")}) == Fraction(
        1, 10
    )
    assert ads.ratio_of({"ads_shares_per_ads": 0.1}) == Fraction(
        1, 10
    )  # a float from a mirror, by its repr
    assert ads.ratio_float({"ads_shares_per_ads": Decimal("0.1")}) == 0.1


@pytest.mark.parametrize(
    ("ratio", "stored"),
    [
        (Fraction(5), (5, Decimal(5))),
        (Fraction(1, 10), (None, Decimal("0.1"))),
        (Fraction(32500), (32500, Decimal(32500))),
        (Fraction(1, 2), (None, Decimal("0.5"))),
        (None, (None, None)),
    ],
)
def test_a_writer_stores_the_integer_only_for_a_whole_ratio(ratio, stored):
    assert ads.storage(ratio) == stored


@pytest.mark.parametrize("bad", [Fraction(1, 3), Fraction(0), Fraction(-2)])
def test_a_ratio_with_no_exact_decimal_or_not_above_zero_is_refused(bad):
    with pytest.raises(ValueError):
        ads.storage(bad)


# --- the divisor --------------------------------------------------------------------------------------------------


def test_no_status_is_not_applicable_and_counts_one_to_one():
    assert ads.ads_divisor(fact(), [], date(2026, 11, 27)).divisor == 1


@pytest.mark.parametrize(
    "row",
    [
        fact("unread"),
        fact("known"),  # a known row with no ratio: corrupt, never 1:1
        fact("known", ratio=0),
        fact("known", exact=Decimal("-1")),
        fact("bogus", ratio=2),
    ],
)
def test_what_it_cannot_price_is_withheld(row):
    read = ads.ads_divisor(row, [], date(2026, 11, 27))
    assert read.withheld and read.reason


def test_a_known_fraction_divides():
    assert ads.ads_divisor(
        fact("known", exact=Decimal("0.1")), [], date(2026, 11, 27)
    ).divisor == Fraction(1, 10)


def test_bway_a_change_after_the_count_needs_its_live_split_on_the_list():
    """BWAY: 2 in force on 2025-12-31, the change to 1 effective 2026-03-03 (a 2-for-1 of the ADS)."""
    row = fact("known", ratio=2, exact=Decimal(2), changes_on=date(2026, 3, 3))
    close = date(2026, 11, 27)
    listed = ads.ads_divisor(row, [split(date(2026, 3, 3), 1, 2)], close)
    assert (
        listed.divisor == 2
    )  # with k = 1/2 from the list: 39.2M / 2 / (1/2) = 39.2M ADSs, the right cap
    missing = ads.ads_divisor(row, [], close)
    assert missing.withheld and missing.kind == "change_unlisted" and "2026-03-03" in missing.reason
    in_review = ads.ads_divisor(row, [split(date(2026, 3, 3), 1, 2, STATUS_NEEDS_REVIEW)], close)
    assert in_review.withheld  # a split in review is not applied, so the cap is not priced
    before = ads.ads_divisor(
        row, [], date(2026, 2, 27)
    )  # a close before the change: the old ratio stands
    assert before.divisor == 2


def test_a_terminated_programme_counts_one_to_one_from_its_day_only():
    row = fact("terminated", changes_on=date(2026, 2, 2))
    assert ads.ads_divisor(row, [], date(2026, 11, 27)).divisor == 1
    assert ads.ads_divisor(row, [], date(2026, 2, 2)).divisor == 1
    before = ads.ads_divisor(row, [], date(2026, 1, 30))
    assert before.withheld and before.kind == "before_termination"
    # the Massive.com "1-for-2 reverse" on the termination day, if it were confirmed, is the steward's to settle
    confirmed = ads.ads_divisor(row, [split(date(2026, 2, 2), 2, 1)], date(2026, 11, 27))
    assert confirmed.withheld and confirmed.kind == "split_after_termination"
    assert ads.ads_divisor(
        fact("terminated"), [], date(2026, 11, 27)
    ).withheld  # no date: never 1:1
