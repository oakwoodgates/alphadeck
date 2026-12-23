"""The vendor share check: the share count the platform shows beside Massive.com's count. Pure: no database,
network or clock.

Evidence only: it never changes a platform value and never says which side is right. The stored count is put in
the vendor's units by the market cap's own rules (``domain.ads.ads_divisor`` and ``domain.ads.count_scale``) and no
other conversion. A withheld conversion is ``not_comparable``, never agreement; a missing vendor count is
``no_reading``, never zero.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from fractions import Fraction
from typing import Any

from domain import ads
from domain.platform_values import DerivedState
from domain.splits import ListedSplit, applicable

AGREES = "agrees"
DIFFERS = "differs"
NOT_COMPARABLE = "not_comparable"
NO_READING = "no_reading"
OUTCOMES = (AGREES, DIFFERS, NOT_COMPARABLE, NO_READING)

# why there is no reading (``VendorCheck.kind`` with ``no_reading``)
KIND_NOT_READ = "not_read"
KIND_NOT_LISTED = "not_listed"
KIND_NO_COUNT = "no_count"
# why the two cannot be compared, beyond the cap rules' own kinds (``AdsDivisor.kind``, ``CountScale.kind``)
KIND_NO_STORED_COUNT = "no_stored_count"
# a split or an ADS ratio change took force between the day the reading was taken and today: the stored reading is
# on the basis of its own day, and the platform's count is scaled to today's
KIND_READING_PREDATES_CHANGE = "reading_predates_change"

_REASONS = {
    KIND_NOT_READ: "no vendor reading is stored for this company",
    KIND_NOT_LISTED: "the vendor does not list the symbol",
    KIND_NO_COUNT: "the vendor lists the symbol and states no share count",
    KIND_NO_STORED_COUNT: "there is no share count to compare",
    KIND_READING_PREDATES_CHANGE: (
        "a split or ADS ratio change took effect on or after the day this reading was taken; it is compared again "
        "after the next read"
    ),
}


def _day(v: Any) -> date | None:
    return v if isinstance(v, date) and not isinstance(v, datetime) else None


def reading_predates_change(
    row: Mapping[str, Any],
    splits: Sequence[ListedSplit],
    reading: Mapping[str, Any],
    today: date,
) -> bool:
    """Whether a split in force on ``today``, or the row's ADS ratio change, falls on or after the reading's
    ``read_on`` and on or before ``today``: the reading is on its own day's basis and the platform's count on
    today's. On the day counts, since the vendor's count that day may be on either basis. No read day: False.
    """
    read_on = _day(reading.get("read_on"))
    if read_on is None:
        return False
    if any(read_on <= s.effective_date <= today for s in applicable(splits, on=today)):
        return True
    changes_on = _day(row.get("ads_ratio_changes_on"))
    return changes_on is not None and read_on <= changes_on <= today


@dataclass(frozen=True)
class VendorCheck:
    """``compare``'s answer. For ``agrees`` and ``differs`` only: ``stored == count / ads_divisor / split_factor``,
    ``vendor`` and ``gap_pct`` (signed, positive when the stored count is above the vendor's, as a percent of the
    vendor's), so a reader never labels the converted count as the count on file. Else ``kind`` and ``reason``.
    """

    outcome: str
    stored: Fraction | None = None
    vendor: Fraction | None = None
    gap_pct: float | None = None
    count: Fraction | None = None
    ads_divisor: Fraction | None = None
    split_factor: Fraction | None = None
    kind: str | None = None
    reason: str | None = None


def _count(v: Any) -> Fraction | None:
    """A count above zero as an exact fraction, else ``None`` (never zero, never guessed)."""
    if v is None or isinstance(v, bool):
        return None
    try:
        f = Fraction(Decimal(repr(v))) if isinstance(v, float) else Fraction(Decimal(str(v)))
    except (ArithmeticError, ValueError):
        return None  # quiet: the comparison then says the vendor or stored count is missing
    return f if f > 0 else None


def _without(kind: str) -> VendorCheck:
    return VendorCheck(NO_READING, kind=kind, reason=_REASONS[kind])


# Each key of ``ads.SHARE_KEYS`` and the candidate key it is taken from; only ``valid_from`` differs (``event_date``).
_CANDIDATE_KEY = {key: ("event_date" if key == "valid_from" else key) for key in ads.SHARE_KEYS}


def candidate_row(candidate: Mapping[str, Any]) -> dict[str, Any]:
    """A share-count candidate shaped like a ``fact_shares_outstanding`` row for ``compare_row``: exactly the keys
    of ``domain.ads.SHARE_KEYS``, ``valid_from`` taken from ``event_date``. A key the candidate lacks reads
    ``None``; nothing else of the candidate is carried. Pure."""
    return {key: candidate.get(source) for key, source in _CANDIDATE_KEY.items()}


def compare_row(
    row: Mapping[str, Any] | None,
    splits: Sequence[ListedSplit],
    reading: Mapping[str, Any] | None,
    *,
    today: date,
    threshold_pct: float,
) -> VendorCheck:
    """One share-count row (a fact, or a candidate through ``candidate_row``; ``None`` for no count) against a
    reading. ``today`` is the market day the count is scaled to; ``threshold_pct`` is the gap, in percent of the
    vendor's count, at or under which the two agree. No usable reading wins over every ``not_comparable`` reason.
    """
    if reading is None:
        return _without(KIND_NOT_READ)
    if reading.get("listed") is not True:
        return _without(KIND_NOT_LISTED)
    vendor = _count(reading.get("weighted_shares"))
    if vendor is None:
        return _without(KIND_NO_COUNT)
    count = _count(row.get("shares")) if row is not None else None
    if row is None or count is None:
        return VendorCheck(
            NOT_COMPARABLE, kind=KIND_NO_STORED_COUNT, reason=_REASONS[KIND_NO_STORED_COUNT]
        )
    listed = list(splits)
    divisor = ads.ads_divisor(row, listed, today)  # THE one ADS rule (the market cap's)
    if divisor.divisor is None:
        return VendorCheck(NOT_COMPARABLE, kind=divisor.kind, reason=divisor.reason)
    scale = ads.count_scale(row, listed, today)  # THE one basis rule (the market cap's)
    if scale.k is None:
        return VendorCheck(NOT_COMPARABLE, kind=scale.kind, reason=scale.reason)
    if (
        divisor.divisor <= 0 or scale.k <= 0
    ):  # no rule produces one; fail closed, never a false "agrees"
        return VendorCheck(
            NOT_COMPARABLE, kind="bad_scale", reason="the ADS ratio or split factor is not positive"
        )
    if reading_predates_change(row, listed, reading, today):
        return VendorCheck(
            NOT_COMPARABLE,
            kind=KIND_READING_PREDATES_CHANGE,
            reason=_REASONS[KIND_READING_PREDATES_CHANGE],
        )
    stored = count / divisor.divisor / scale.k
    gap = float((stored - vendor) / vendor * 100)
    return VendorCheck(
        AGREES if abs(gap) <= threshold_pct else DIFFERS,
        stored=stored,
        vendor=vendor,
        gap_pct=gap,
        count=count,
        ads_divisor=divisor.divisor,
        split_factor=scale.k,
    )


def compare(
    state: DerivedState,
    splits: Sequence[ListedSplit],
    reading: Mapping[str, Any] | None,
    *,
    today: date,
    threshold_pct: float,
) -> VendorCheck:
    """``compare_row`` over the count the meters show; never a candidate."""
    return compare_row(state.meter_value, splits, reading, today=today, threshold_pct=threshold_pct)
