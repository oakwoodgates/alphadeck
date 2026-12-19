"""Build Studio's candidate-row market cap goes through the owner (``platform_values.market_cap.cap_of``): the same
ADS rule as every other cap path (``domain.ads.ads_divisor``), and the five bands of ``domain.market_cap``. Pure.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from app.routers import build_studio
from domain.splits import STATUS_CONFIRMED, ListedSplit
from platform_values.market_cap import cap_of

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


def cap(sh, splits=()):
    return cap_of(close=(CLOSE_DAY, 25.0), shares=sh, splits=tuple(splits)).value


@pytest.mark.parametrize(
    "sh",
    [
        row("known"),
        row("known", ratio=0),
        row("unread"),
        row("known", ratio=2, changes_on=date(2026, 3, 3)),  # a change the list does not carry
        row("terminated", changes_on=date(2026, 12, 1)),  # a close before the termination
    ],
)
def test_whatever_the_ads_rule_withholds_is_withheld_here_too(sh):
    assert cap(sh) is None


def test_a_known_ratio_a_fraction_and_a_split_price_as_the_other_paths_do():
    assert cap(row()) == 250_000_000.0
    assert cap(row("known", ratio=5)) == 50_000_000.0
    assert cap(row("known", exact=Decimal("0.1"))) == 2_500_000_000.0
    bway = row("known", ratio=2, exact=Decimal(2), changes_on=date(2026, 3, 3))
    adss = ListedSplit(
        key_date=date(2026, 3, 3),
        effective_date=date(2026, 3, 3),
        ratio_from=Decimal(1),
        ratio_to=Decimal(2),
        status=STATUS_CONFIRMED,
    )
    # 10M ordinary / 2 per ADS on the count's date, x2 ADSs after the 2026-03-03 change: 10M ADSs x 25.0
    assert cap(bway, [adss]) == 250_000_000.0


def test_the_router_keeps_no_cap_rule_or_band_of_its_own():
    assert not hasattr(build_studio, "fallback_market_cap")
    assert not hasattr(build_studio, "_cap_tier")
    assert "mega" not in build_studio.CapTier.__args__


def _bar(db, security_id, d: date, close: float, volume: float) -> None:
    from db.bitemporal import append_fact
    from db.session import DEFAULT_TENANT_ID

    append_fact(
        db,
        "fact_price_eod",
        {
            "tenant_id": DEFAULT_TENANT_ID,
            "security_id": security_id,
            "d": d,
            "close": close,
            "volume": volume,
            "valid_from": d,
        },
    )


def test_the_20_day_dollar_volume_is_the_volume_regime_member_s(db, security_id):
    """Under 20 volume bars there is no 20-day figure, and the note says why; at 20 it is the member's mean."""
    from datetime import timedelta

    asof = date(2026, 7, 1)
    span = (asof - timedelta(days=n) for n in range(1, 40))
    # weekdays before the as-of, Juneteenth left out (a market holiday)
    days = sorted(d for d in span if d.weekday() < 5 and d != date(2026, 6, 19))[-20:]
    for d in days[:5]:
        _bar(db, security_id, d, 10.0, 1_000.0)
    db.commit()
    read = build_studio._batch_price_and_adv(db, [security_id], asof)[security_id]
    assert read["adv_20d_usd"] is None and read["adv_20d_note"] == "n/a: 5/20 volume bars"
    for d in days[5:]:
        _bar(db, security_id, d, 10.0, 1_000.0)
    db.commit()
    read = build_studio._batch_price_and_adv(db, [security_id], asof)[security_id]
    assert read["adv_20d_usd"] == 10_000.0 and read["adv_20d_note"] is None
