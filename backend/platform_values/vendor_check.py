"""THE VENDOR SHARE CHECK: the share count the platform shows, beside a second source's count. Pure.

Every platform share count is read from SEC filings by one reader; Massive.com's ticker overview states a count of
its own (``weighted_shares_outstanding``, ``ingest/massive_reference.py``). ``compare`` puts the two side by side.

- **Evidence only.** The answer never writes, changes or approves a platform value, never reaches a call card, a
  replay or an edition, and never says which side is right: the vendor can be the stale one (MEASURED 2026-12-06:
  API's vendor figure was two quarters old). A reading carries no as-of date, so it cannot sit on the public clock.
- **One units rule: the market cap's.** Massive.com reports an ADS ticker in ADS units and every ticker on today's
  share basis (MEASURED on 25 tickers: FMS, 0.5 ordinary share per ADS, vendor 519,018,730 = 259,509,365 / 0.5).
  The stored count is the filing's ordinary count on its own date's basis, so it is put in the vendor's units
  exactly as a cap puts it on a close: divided by ``domain.ads.ads_divisor`` (ordinary shares per ADS) and by
  ``domain.ads.count_scale`` (the listed splits between the count's basis and today). No other conversion exists.
- **Withheld is never agreement.** When either rule withholds (an unread ADS ratio, a ratio change the split list
  does not carry, an unsettled share basis ...), the answer is ``not_comparable`` with the rule's own reason.
- **No count is never zero.** A vendor that lists no count, does not list the symbol, or was never read answers
  ``no_reading``.

No database, network or clock: "today" and the threshold are parameters (``Settings.vendor_share_check_threshold_pct``
is the caller's to read).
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
    """Whether the share basis or the ADS ratio changed between the reading and ``today``. A stored reading is the
    vendor's count on the basis of the day it was read (``read_on``), while the platform's count is scaled to
    ``today``. True when a split in force on ``today`` (``domain.splits.applicable``, the set the two cap rules
    read) has its first session on or after ``read_on`` and on or before ``today``, or the row's stated ADS ratio
    change (or ADR termination) falls in that span. ON the day counts: the vendor's count on a split's first day
    may be on either basis. A split in force is counted whether or not the count's own basis already holds it: the
    reading does not hold it either way. A reading with no read day is not judged (a stored one always has it).
    The vendor's count is never rescaled. PURE."""
    read_on = _day(reading.get("read_on"))
    if read_on is None:
        return False
    if any(read_on <= s.effective_date <= today for s in applicable(splits, on=today)):
        return True
    changes_on = _day(row.get("ads_ratio_changes_on"))
    return changes_on is not None and read_on <= changes_on <= today


@dataclass(frozen=True)
class VendorCheck:
    """``compare``'s answer. ``outcome`` is one of ``OUTCOMES``. ``stored`` (the count shown, converted to the
    vendor's units), ``vendor`` (the vendor's count) and ``gap_pct`` (signed: the stored count above the vendor's is
    positive, as a percent of the vendor's) are set for ``agrees`` and ``differs`` only, and so are the three terms
    ``stored`` was made from, so a reader can show the conversion and never label the converted count as the count
    on file: ``count`` (the count as stored, the filing's own), ``ads_divisor`` (ordinary shares per ADS, 1 = not
    an ADS) and ``split_factor`` (the listed splits since the count's basis, 1 = none);
    ``stored == count / ads_divisor / split_factor``. ``kind`` / ``reason`` say why for ``not_comparable`` and
    ``no_reading``."""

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
        return None
    return f if f > 0 else None


def _without(kind: str) -> VendorCheck:
    return VendorCheck(NO_READING, kind=kind, reason=_REASONS[kind])


# The keys ``domain.ads.ads_divisor`` and ``domain.ads.count_scale`` read off a share-count row (``ads.SHARE_KEYS``),
# and where ``candidate_row`` takes each from on a candidate. ``valid_from`` (the count's date) is the one key a
# candidate names differently: ``event_date``.
_CANDIDATE_KEY = {key: ("event_date" if key == "valid_from" else key) for key in ads.SHARE_KEYS}


def candidate_row(candidate: Mapping[str, Any]) -> dict[str, Any]:
    """A share-count CANDIDATE (an ``extraction_candidate`` row, as ``platform_value_repo`` and
    ``platform_values.state`` return it) shaped like a ``fact_shares_outstanding`` row for ``compare_row``. PURE.

    The keys the two ``domain.ads`` rules read off a row, and the candidate key each is mapped from:

    =========================  ==========================  ====================================================
    row key (a fact's)         candidate key               read by
    =========================  ==========================  ====================================================
    ``shares``                 ``shares``                  ``compare_row`` (the count)
    ``valid_from``             ``event_date``              ``ads_divisor``, ``count_scale`` (the count's date)
    ``ads_ratio``              ``ads_ratio``               ``ads_divisor`` (``ratio_of``: the integer fallback)
    ``ads_shares_per_ads``     ``ads_shares_per_ads``      ``ads_divisor`` (``ratio_of``: the exact ratio)
    ``ads_ratio_status``       ``ads_ratio_status``        ``ads_divisor``, ``count_scale``
    ``ads_ratio_changes_on``   ``ads_ratio_changes_on``    ``ads_divisor``, ``count_scale``
    ``ads_ratio_read_on``      ``ads_ratio_read_on``       ``ads_divisor``
    ``count_basis_date``       ``count_basis_date``        ``ads_divisor`` (a terminated program), ``count_scale``
    ``filing_accepted``        ``filing_accepted``         ``count_scale``
    =========================  ==========================  ====================================================

    Exactly ``domain.ads.SHARE_KEYS`` (pinned by test); a key the candidate lacks reads ``None``, as on a fact. A
    candidate with no ``shares`` maps to a row with none, which ``compare_row`` answers ``not_comparable``
    (``no_stored_count``). Nothing else of the candidate (its flags, passages, note) is carried."""
    return {key: candidate.get(source) for key, source in _CANDIDATE_KEY.items()}


def compare_row(
    row: Mapping[str, Any] | None,
    splits: Sequence[ListedSplit],
    reading: Mapping[str, Any] | None,
    *,
    today: date,
    threshold_pct: float,
) -> VendorCheck:
    """One share-count ROW against a reading. ``row`` = a row carrying the keys the two ``domain.ads`` rules read
    (``ads.SHARE_KEYS``: a ``fact_shares_outstanding`` row, or a candidate through ``candidate_row``), or ``None``
    for no count; ``splits`` = the company's listed splits; ``reading`` = its latest stored reading (a
    ``vendor_share_reading`` row: ``listed``, ``weighted_shares``) or ``None``; ``today`` = the market day the count
    is scaled to; ``threshold_pct`` = the gap, in percent of the vendor's count, at or under which the two agree.

    Order: no usable reading -> ``no_reading``; no row, or a row with no count above zero, or a cap rule
    withholds, or the share basis or ADS ratio changed since the reading was taken (``reading_predates_change``)
    -> ``not_comparable``; else ``agrees`` when ``|gap| <= threshold_pct``, ``differs`` otherwise.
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
    """One company's check against the count SHOWN: ``compare_row`` over ``state.meter_value``, the count the
    meters show (``state`` as ``platform_values.state.read_states`` gives it). A candidate is never compared here
    (a caller that wants one passes ``candidate_row(candidate)`` to ``compare_row``); a company showing no count is
    ``not_comparable`` (``no_stored_count``)."""
    return compare_row(state.meter_value, splits, reading, today=today, threshold_pct=threshold_pct)
