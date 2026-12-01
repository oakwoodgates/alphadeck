"""The ADS ratio on a share count, read ONE way (steward platform plan W4: S16, S17, S4). Pure: no I/O, no clock.

A foreign filer's cover states ORDINARY shares while the price feed carries the listed line's price (an ADS's, or
the ordinary share's once an ADR program ends). The count is never changed; the ratio modulates the market cap's
derivation. Every cap path (``workbench/scoring._market_cap``, ``dashboards/market_cap.cap_cell``, Build Studio's
row, ``pipeline/data_flags``) asks ``ads_divisor``; nothing else divides by a ratio.

**Storage** (migrations 0025, 0222): ``ads_shares_per_ads`` (numeric, exact, > 0, a fraction allowed: Genmab's ADS
is one-tenth of one ordinary share, 0.1) beside 0025's integer ``ads_ratio`` (kept, and still written when the ratio
is a whole number >= 1). ``ratio_of`` reads the exact column and falls back to the integer, so a row stored before
0222 reads exactly as it did. ``ads_ratio_status``: NULL (no ADR evidence: 1:1) · ``known`` · ``unread`` (withhold) ·
``terminated`` (the program ended). ``ads_ratio_changes_on``: the effective date of a ratio change the filing
states after the count's date (``known``) or of the termination (``terminated``).

**The ratio is the one IN FORCE ON THE COUNT'S DATE.** The cap is count / ratio / k x close, k the listed splits
in force between the count's date and the close (``domain.splits.scale_after``), and the split list carries an ADS
ratio change as the ADS's own split. A later change (BWAY: 2:1 on its 2025-12-31 count, 1:1 from 2026-03-03) is
therefore applied by the split list, and ``ads_divisor`` WITHHOLDS the cap when the close is on or after the change
and no live split sits within ``SESSION_TOLERANCE`` sessions of its date between the count and the close: a ratio
the list does not carry would leave the cap off by the change's factor, silently.

**A terminated program** prices 1:1 against the ordinary line for a close on or after its date, and only when no
listed split sits between the count's date and the close (a split listed on the termination day is the steward's
to settle on Splits: until then the cap is withheld). Before its date the cap is withheld.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from fractions import Fraction
from typing import Any

from domain.splits import SESSION_TOLERANCE, ListedSplit, applicable, scale_after, session_distance

STATUS_KNOWN = "known"
STATUS_UNREAD = "unread"
STATUS_TERMINATED = "terminated"
STATUSES = (STATUS_KNOWN, STATUS_UNREAD, STATUS_TERMINATED)
# the keys a cap reader takes off a shares row (the count, its date, and every ADS column ``ads_divisor`` reads)
SHARE_KEYS = (
    "shares",
    "valid_from",
    "ads_ratio",
    "ads_ratio_status",
    "ads_shares_per_ads",
    "ads_ratio_changes_on",
)

# Why a cap is withheld (``AdsDivisor.reason``), in the words the cell and the provenance show.
WITHHELD_UNREAD = (
    "this name trades as an ADR and the ordinary shares per ADS could not be read from its filing, so the cap "
    "is not guessed at 1:1"
)
WITHHELD_CHANGE_UNLISTED = (
    "the filing states an ADS ratio change effective {d}, after the count's date, and the split list has no live "
    "split on that day, so the count cannot be put on the close's scale"
)
WITHHELD_BEFORE_TERMINATION = (
    "the ADR program ended on {d}; a close before that day priced an ADS whose ratio is not on file"
)
WITHHELD_SPLIT_AFTER_TERMINATION = (
    "the ADR program ended on {d}, and the split list has a live split between the count's date and the close: "
    "settle it on Splits before the count is priced 1:1"
)
WITHHELD_UNKNOWN = "the ADS ratio status {s!r} is not one this platform reads"


def _fraction(v: Any) -> Fraction | None:
    if v is None:
        return None
    if isinstance(v, Fraction):
        return v
    if isinstance(v, float):
        return Fraction(Decimal(repr(v)))
    return Fraction(Decimal(str(v)))


def ratio_of(row: Mapping[str, Any]) -> Fraction | None:
    """The ordinary shares per ADS on a shares row, EXACT: ``ads_shares_per_ads`` (0222), else 0025's integer
    ``ads_ratio``, else ``None``. A row stored before 0222 reads its integer exactly as before."""
    exact = _fraction(row.get("ads_shares_per_ads"))
    if exact is not None:
        return exact
    return _fraction(row.get("ads_ratio"))


def ratio_float(row: Mapping[str, Any]) -> int | float | None:
    """``ratio_of`` as the number the wire carries (``ads_ratio``: 5, 0.1, 32500) — an ``int`` when whole, so a row
    stored before 0222 serializes exactly as it did (5, never 5.0)."""
    r = ratio_of(row)
    if r is None:
        return None
    return int(r) if r.denominator == 1 else float(r)


def exact_decimal(v: Fraction) -> Decimal | None:
    """``v`` as an exact ``Decimal`` (0.1 for 1/10), or ``None`` when it has no finite decimal form (1/3)."""
    den = v.denominator
    twos = fives = 0
    while den % 2 == 0:
        den //= 2
        twos += 1
    while den % 5 == 0:
        den //= 5
        fives += 1
    if den != 1:
        return None
    if v.denominator == 1:
        return Decimal(v.numerator)  # 120, never 1.2E+2
    digits = max(twos, fives)
    scaled = v * (10**digits)
    return Decimal(scaled.numerator).scaleb(-digits)


def storage(ratio: Fraction | Decimal | float | int | None) -> tuple[int | None, Decimal | None]:
    """The two columns a writer stores for a ratio: (0025's integer — only a whole number >= 1, else ``None`` —,
    0222's exact numeric). ``(None, None)`` for no ratio. ``ValueError`` for a ratio with no exact decimal form or
    not above zero (the readers never produce one; a body is bounded before it gets here)."""
    if ratio is None:
        return None, None
    fr = _fraction(ratio)
    assert fr is not None
    if fr <= 0:
        raise ValueError(f"an ADS ratio must be above zero, not {ratio}")
    exact = exact_decimal(fr)
    if exact is None:
        raise ValueError(f"an ADS ratio of {fr} has no exact decimal form")
    whole = int(fr) if fr.denominator == 1 and fr >= 1 else None
    return whole, exact


@dataclass(frozen=True)
class AdsDivisor:
    """``ads_divisor``'s answer: the divisor to put the ordinary count on the listed line's price (1 for no ADR or a
    terminated program), or ``None`` with the ``reason`` the cap is withheld and its short ``kind`` (``unread`` ·
    ``change_unlisted`` · ``before_termination`` · ``split_after_termination`` · ``unknown_status``).
    """

    divisor: Fraction | None
    kind: str | None = None
    reason: str | None = None

    @property
    def withheld(self) -> bool:
        return self.divisor is None


def _day(v: Any) -> date | None:
    return v if isinstance(v, date) and not isinstance(v, datetime) else None


def ads_divisor(
    fact: Mapping[str, Any], splits: Sequence[ListedSplit], close_date: date
) -> AdsDivisor:
    """THE rule (module docstring) for one shares row (``valid_from`` = the count's date) priced against a close on
    ``close_date``, given the security's listed splits. A ``known`` row with no ratio or one not above zero is a
    corrupt pairing no writer produces: withheld (fail closed), never 1:1."""
    status = fact.get("ads_ratio_status")
    if status is None:
        return AdsDivisor(Fraction(1))
    if status == STATUS_UNREAD:
        return AdsDivisor(None, "unread", WITHHELD_UNREAD)
    changes_on = _day(fact.get("ads_ratio_changes_on"))
    counted = _day(fact.get("valid_from"))
    if status == STATUS_KNOWN:
        r = ratio_of(fact)
        if r is None or r <= 0:
            return AdsDivisor(None, "unread", WITHHELD_UNREAD)
        if changes_on is not None and changes_on <= close_date:
            live = [
                s
                for s in applicable(splits, on=close_date)
                if (counted is None or counted < s.effective_date)
                and s.effective_date <= close_date
                and abs(session_distance(s.effective_date, changes_on)) <= SESSION_TOLERANCE
            ]
            if not live:
                return AdsDivisor(
                    None,
                    "change_unlisted",
                    WITHHELD_CHANGE_UNLISTED.format(d=changes_on.isoformat()),
                )
        return AdsDivisor(r)
    if status == STATUS_TERMINATED:
        if changes_on is None or close_date < changes_on:
            d = changes_on.isoformat() if changes_on else "an unstated day"
            return AdsDivisor(None, "before_termination", WITHHELD_BEFORE_TERMINATION.format(d=d))
        if counted is not None and scale_after(splits, counted, through=close_date) != 1:
            return AdsDivisor(
                None,
                "split_after_termination",
                WITHHELD_SPLIT_AFTER_TERMINATION.format(d=changes_on.isoformat()),
            )
        return AdsDivisor(Fraction(1))
    return AdsDivisor(None, "unknown_status", WITHHELD_UNKNOWN.format(s=status))
