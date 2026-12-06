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
from datetime import date
from decimal import Decimal
from fractions import Fraction
from typing import Any

from domain import ads
from domain.platform_values import DerivedState
from domain.splits import ListedSplit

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

_REASONS = {
    KIND_NOT_READ: "no vendor reading is stored for this company",
    KIND_NOT_LISTED: "the vendor does not list the symbol",
    KIND_NO_COUNT: "the vendor lists the symbol and states no share count",
    KIND_NO_STORED_COUNT: "the platform shows no share count for this company",
}


@dataclass(frozen=True)
class VendorCheck:
    """``compare``'s answer. ``outcome`` is one of ``OUTCOMES``. ``stored`` (the count shown, converted to the
    vendor's units), ``vendor`` (the vendor's count) and ``gap_pct`` (signed: the stored count above the vendor's is
    positive, as a percent of the vendor's) are set for ``agrees`` and ``differs`` only. ``kind`` / ``reason`` say
    why for ``not_comparable`` and ``no_reading``."""

    outcome: str
    stored: Fraction | None = None
    vendor: Fraction | None = None
    gap_pct: float | None = None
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


def compare(
    state: DerivedState,
    splits: Sequence[ListedSplit],
    reading: Mapping[str, Any] | None,
    *,
    today: date,
    threshold_pct: float,
) -> VendorCheck:
    """One company's check. ``state`` = its share-count state as ``platform_values.state.read_states`` gives it
    (the count compared is ``meter_value``, the one the meters show; a candidate is never compared); ``splits`` =
    its listed splits; ``reading`` = its latest stored reading (a ``vendor_share_reading`` row: ``listed``,
    ``weighted_shares``) or ``None``; ``today`` = the market day the count is scaled to; ``threshold_pct`` = the
    gap, in percent of the vendor's count, at or under which the two agree.

    Order: no usable reading -> ``no_reading``; no count shown, or a cap rule withholds -> ``not_comparable``; else
    ``agrees`` when ``|gap| <= threshold_pct``, ``differs`` otherwise."""
    if reading is None:
        return _without(KIND_NOT_READ)
    if reading.get("listed") is not True:
        return _without(KIND_NOT_LISTED)
    vendor = _count(reading.get("weighted_shares"))
    if vendor is None:
        return _without(KIND_NO_COUNT)
    shown = state.meter_value
    count = _count(shown.get("shares")) if shown is not None else None
    if shown is None or count is None:
        return VendorCheck(
            NOT_COMPARABLE, kind=KIND_NO_STORED_COUNT, reason=_REASONS[KIND_NO_STORED_COUNT]
        )
    listed = list(splits)
    divisor = ads.ads_divisor(shown, listed, today)  # THE one ADS rule (the market cap's)
    if divisor.divisor is None:
        return VendorCheck(NOT_COMPARABLE, kind=divisor.kind, reason=divisor.reason)
    scale = ads.count_scale(shown, listed, today)  # THE one basis rule (the market cap's)
    if scale.k is None:
        return VendorCheck(NOT_COMPARABLE, kind=scale.kind, reason=scale.reason)
    if (
        divisor.divisor <= 0 or scale.k <= 0
    ):  # no rule produces one; fail closed, never a false "agrees"
        return VendorCheck(
            NOT_COMPARABLE, kind="bad_scale", reason="the ADS ratio or split factor is not positive"
        )
    stored = count / divisor.divisor / scale.k
    gap = float((stored - vendor) / vendor * 100)
    return VendorCheck(
        AGREES if abs(gap) <= threshold_pct else DIFFERS, stored=stored, vendor=vendor, gap_pct=gap
    )
