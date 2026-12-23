"""The market-cap bands, defined once (``docs/DASHBOARDS.md`` rule 6).

======  ======================
tier    market cap
======  ======================
nano    < $50M
micro   $50M - $300M
small   $300M - $2B
mid     $2B - $10B
large   >= $10B
======  ======================

A cap on a boundary belongs to the higher band. A tier is for display only, never a call input
(invariant 4). The reader measures the cap; an unknown cap is ``None`` and gets no tier.
"""

from __future__ import annotations

import math
from decimal import Decimal
from enum import StrEnum


class CapTier(StrEnum):
    """The five fixed market-cap bands, smallest first (the enum's order is the band order)."""

    NANO = "nano"
    MICRO = "micro"
    SMALL = "small"
    MID = "mid"
    LARGE = "large"


# Each band's lower bound in USD, ascending (nano has none: it is everything below micro's floor). A cap on a
# bound is in the band that STARTS there.
CAP_TIER_FLOORS: tuple[tuple[CapTier, float], ...] = (
    (CapTier.MICRO, 50_000_000.0),
    (CapTier.SMALL, 300_000_000.0),
    (CapTier.MID, 2_000_000_000.0),
    (CapTier.LARGE, 10_000_000_000.0),
)


def cap_tier(usd: float | int | Decimal | None) -> CapTier | None:
    """The band a market cap (USD) falls in, or ``None`` when there is no cap to band: ``None``, not a finite
    number, or not positive (a zero or negative cap is bad input, not a measurement; it is never "nano").
    """
    if usd is None:
        return None
    try:
        value = float(usd)
    except (TypeError, ValueError):  # quiet: no cap to band; the caller shows a blank tier
        return None
    if not math.isfinite(value) or value <= 0:
        return None
    tier = CapTier.NANO
    for band, floor in CAP_TIER_FLOORS:
        if value >= floor:
            tier = band
    return tier
