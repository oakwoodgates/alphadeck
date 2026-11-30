"""Build Studio's candidate-row market cap when the Workbench score gave none (``build_studio.fallback_market_cap``):
the same ADS rule as every other cap path (``domain.ads.ads_divisor``, steward platform plan W4). Before W4 a
``known`` row with a missing or bad ratio was priced 1:1 here (fail-open) while every other path withheld it. Pure.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from app.routers.build_studio import fallback_market_cap
from domain.splits import STATUS_CONFIRMED, ListedSplit

CLOSE_DAY = date(2026, 11, 27)


def row(status=None, ratio=None, exact=None, changes_on=None):
    return {
        "shares": 10_000_000,
        "valid_from": date(2025, 12, 31),
        "ads_ratio": ratio,
        "ads_ratio_status": status,
        "ads_shares_per_ads": exact,
        "ads_ratio_changes_on": changes_on,
    }


@pytest.mark.parametrize(
    "sh",
    [
        row("known"),  # known with no ratio: was priced 1:1 here
        row("known", ratio=0),  # was priced 1:1 here
        row("unread"),
        row("known", ratio=2, changes_on=date(2026, 3, 3)),  # a change the list does not carry
        row("terminated", changes_on=date(2026, 12, 1)),  # a close before the termination
    ],
)
def test_whatever_the_ads_rule_withholds_is_withheld_here_too(sh):
    assert fallback_market_cap(sh, 25.0, CLOSE_DAY, []) is None


def test_no_close_date_prices_only_a_row_with_no_ads_status():
    assert fallback_market_cap(row(), 25.0, None, []) == 250_000_000.0
    assert fallback_market_cap(row("known", ratio=5), 25.0, None, []) is None


def test_a_known_ratio_a_fraction_and_a_split_price_as_the_other_paths_do():
    assert fallback_market_cap(row("known", ratio=5), 25.0, CLOSE_DAY, []) == 50_000_000.0
    assert (
        fallback_market_cap(row("known", exact=Decimal("0.1")), 25.0, CLOSE_DAY, [])
        == 2_500_000_000.0
    )
    bway = row("known", ratio=2, exact=Decimal(2), changes_on=date(2026, 3, 3))
    adss = ListedSplit(
        key_date=date(2026, 3, 3),
        effective_date=date(2026, 3, 3),
        ratio_from=Decimal(1),
        ratio_to=Decimal(2),
        status=STATUS_CONFIRMED,
    )
    # 10M ordinary / 2 per ADS on the count's date, x2 ADSs after the 2026-03-03 change: 10M ADSs x 25.0
    assert fallback_market_cap(bway, 25.0, CLOSE_DAY, [adss]) == 250_000_000.0
