"""The ADS ratio on a share count, read one way. Pure: no I/O, no clock.

A foreign filer's cover states ordinary shares while the price feed carries the listed line's price
(an ADS's, or the ordinary share's once an ADR program ends). The count is never changed; the ratio
and the count's share basis scale the market cap. Every cap path asks ``ads_divisor``; nothing else
divides by a ratio, the one in force on the count's date.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal
from fractions import Fraction
from typing import Any

from domain.market_time import market_date_of
from domain.splits import (
    SESSION_TOLERANCE,
    SET_ASIDE,
    ListedSplit,
    applicable,
    scale_after,
    session_distance,
)

# How many sessions before a listed split's first session a "post-split" basis may sit and still be read as that
# split's legal date (``basis_before_split``). Wider than ``SESSION_TOLERANCE`` (2): a filing's legal date has been
# seen three sessions before the listed first session (a Monday legal date, a Thursday first session).
BASIS_WINDOW_SESSIONS = 5

STATUS_KNOWN = "known"
STATUS_UNREAD = "unread"
STATUS_TERMINATED = "terminated"
STATUSES = (STATUS_KNOWN, STATUS_UNREAD, STATUS_TERMINATED)
# the keys a cap reader takes off a shares row (the count, its date, every ADS column ``ads_divisor`` reads, and
# the basis columns ``count_scale`` reads)
SHARE_KEYS = (
    "shares",
    "valid_from",
    "ads_ratio",
    "ads_ratio_status",
    "ads_shares_per_ads",
    "ads_ratio_changes_on",
    "ads_ratio_read_on",
    "count_basis_date",
    "filing_accepted",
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
WITHHELD_RATIO_STALE = (
    "the ADS ratio was read from a filing made on {read_on}, and the split list has a live split on {d}, before "
    "the count's date, so the ratio in force on the count's date is not on file"
)
WITHHELD_BASIS_UNSETTLED = (
    "the filing was made after a split dated after the count ({d}); which basis the count is on has not been "
    "settled"
)
WITHHELD_BASIS_BEFORE_SPLIT = (
    "the count is stated on the share basis of {basis}, a few sessions before the split the list carries on {d}: "
    "the filing likely names the split's legal date, so whether that split is already in the count has not been "
    "settled (set the basis to {d} when it is)"
)
WITHHELD_CLOSE_BEFORE_SPLIT = (
    "the last close ({close}) is before the split the list carries on {d}, and the count is on the share basis of "
    "{basis}, on or after it: the count is post-split and the close pre-split, so the cap is not put on one scale "
    "until the price tape reaches the split"
)
# the fixed words a ``WITHHELD_CLOSE_BEFORE_SPLIT`` reason starts with (``waits_for_tape``)
_CLOSE_BEFORE_SPLIT_LEAD = WITHHELD_CLOSE_BEFORE_SPLIT.split("{", 1)[0]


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
    ``change_unlisted`` · ``before_termination`` · ``split_after_termination`` · ``unknown_status`` ·
    ``ratio_stale``).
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
    """The divisor that puts one shares row's ordinary count on the price of a close on
    ``close_date``. No status: 1. Withheld for ``unread``, a ``known`` row without a usable ratio, a
    stale ratio read, or a stated ratio change the split list lacks. Terminated: 1 on or after its
    date with no split since the count's basis, else withheld."""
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
        read_on = _day(fact.get("ads_ratio_read_on"))
        if read_on is not None and counted is not None:
            stale = [
                s
                for s in applicable(splits, on=close_date)
                if read_on < s.effective_date <= counted
            ]
            if stale:
                return AdsDivisor(
                    None,
                    "ratio_stale",
                    WITHHELD_RATIO_STALE.format(
                        read_on=read_on.isoformat(), d=stale[-1].effective_date.isoformat()
                    ),
                )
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
        # a count stated on a later day's share basis already holds the splits up to that day, so
        # only the splits after its basis can fall after the termination (the same basis rule as
        # ``count_scale``)
        since = _day(fact.get("count_basis_date")) or counted
        if since is not None and scale_after(splits, since, through=close_date) != 1:
            return AdsDivisor(
                None,
                "split_after_termination",
                WITHHELD_SPLIT_AFTER_TERMINATION.format(d=changes_on.isoformat()),
            )
        return AdsDivisor(Fraction(1))
    return AdsDivisor(None, "unknown_status", WITHHELD_UNKNOWN.format(s=status))


@dataclass(frozen=True)
class CountScale:
    """``count_scale``'s answer: ``k``, the split factor the count is divided by to put it on the close's scale
    (1 when none), and ``basis`` the day it was scaled from; or ``k`` ``None`` with the ``reason`` the cap is
    withheld (``kind`` ``basis_unsettled``)."""

    k: Fraction | None
    basis: date | None = None
    kind: str | None = None
    reason: str | None = None

    @property
    def withheld(self) -> bool:
        return self.k is None


def accepted_day(v: Any) -> date | None:
    """The market day of a ``filing_accepted`` instant (aware from Postgres; a naive one is UTC, as stored)."""
    if v is None:
        return None
    if isinstance(v, str):
        v = datetime.fromisoformat(v)
    if not isinstance(v, datetime):
        return None
    if v.tzinfo is None:
        v = v.replace(tzinfo=timezone.utc)
    return market_date_of(v)


def basis_splits(
    fact: Mapping[str, Any], splits: Sequence[ListedSplit], *, through: date, on: date
) -> list[ListedSplit]:
    """The splits in force on ``on`` whose first session is after the count's date (``valid_from``)
    and on or before ``through``, except the row's own stated ADS ratio change (within
    ``SESSION_TOLERANCE``): that changes the ratio, never the ordinary count's basis.
    """
    counted = _day(fact.get("valid_from"))
    if counted is None:
        return []
    changes_on = (
        _day(fact.get("ads_ratio_changes_on"))
        if fact.get("ads_ratio_status") == STATUS_KNOWN
        else None
    )
    return [
        s
        for s in applicable(splits, on=on)
        if counted < s.effective_date <= through
        and not (
            changes_on is not None
            and abs(session_distance(s.effective_date, changes_on)) <= SESSION_TOLERANCE
        )
    ]


def _own_change(fact: Mapping[str, Any]) -> date | None:
    """The row's own stated ADS ratio change (a ``known`` row's ``ads_ratio_changes_on``), else None."""
    if fact.get("ads_ratio_status") != STATUS_KNOWN:
        return None
    return _day(fact.get("ads_ratio_changes_on"))


def basis_before_split(
    fact: Mapping[str, Any], splits: Sequence[ListedSplit]
) -> ListedSplit | None:
    """The first of ``splits`` whose first session is 1 to ``BASIS_WINDOW_SESSIONS`` sessions after
    the row's ``count_basis_date``, when that basis is later than ``valid_from`` and is not itself a
    listed split's first session; else None. Such a basis likely names the split's legal date. The
    row's own ADS ratio change is exempt."""
    basis, counted = _day(fact.get("count_basis_date")), _day(fact.get("valid_from"))
    if basis is None or counted is None or basis <= counted:
        return None
    if any(s.effective_date == basis for s in splits):
        return None
    own = _own_change(fact)
    for s in sorted(splits, key=lambda s: (s.effective_date, s.key_date)):
        if s.effective_date <= basis:
            continue  # quiet: effective on or before the basis date, so the count is already on its scale
        if session_distance(basis, s.effective_date) > BASIS_WINDOW_SESSIONS:
            break
        if own is not None and abs(session_distance(s.effective_date, own)) <= SESSION_TOLERANCE:
            continue  # quiet: the row's own ADS ratio change, not a split it missed
        return s
    return None


def close_before_split(
    fact: Mapping[str, Any], splits: Sequence[ListedSplit], close_date: date
) -> ListedSplit | None:
    """The first live split (not ``rejected`` or ``revoked``) whose first session is after
    ``close_date`` and on or before the count's basis day (``count_basis_date``, else
    ``valid_from``); else None. Such a count is post-split while the close is not. The row's own ADS
    ratio change is not exempt."""
    day = _day(fact.get("count_basis_date")) or _day(fact.get("valid_from"))
    if day is None or day <= close_date:
        return None
    between = sorted(
        (s for s in splits if s.status not in SET_ASIDE and close_date < s.effective_date <= day),
        key=lambda s: (s.effective_date, s.key_date),
    )
    return between[0] if between else None


def live_ahead(splits: Sequence[ListedSplit], close_date: date) -> list[ListedSplit]:
    """The live splits (status not ``rejected`` or ``revoked``) whose listed first session is after ``close_date``:
    the splits the price tape has not reached, oldest first."""
    return sorted(
        (s for s in splits if s.status not in SET_ASIDE and s.effective_date > close_date),
        key=lambda s: (s.effective_date, s.key_date),
    )


def waits_for_tape(scale: CountScale) -> bool:
    """Is ``scale`` withheld only because the price tape has not reached a split the count is already past
    (``close_before_split``)? Such a withhold clears by itself once the tape reaches the split; every other
    ``basis_unsettled`` withhold waits for the steward's basis or a newer count."""
    return scale.withheld and (scale.reason or "").startswith(_CLOSE_BEFORE_SPLIT_LEAD)


def count_scale(
    fact: Mapping[str, Any], splits: Sequence[ListedSplit], close_date: date
) -> CountScale:
    """The split factor between one shares row and a close on ``close_date``: ``scale_after`` from
    ``count_basis_date``, else ``valid_from``. Withheld when ``close_before_split`` finds a split,
    when a set basis sits just before a split (``basis_before_split``), or when no basis is set and
    a split falls between the count's date and its filing's acceptance. A row with no date scales by
    1.
    """
    counted = _day(fact.get("valid_from"))
    basis = _day(fact.get("count_basis_date"))
    past = close_before_split(fact, splits, close_date)
    if past is not None:
        return CountScale(
            None,
            basis or counted,
            "basis_unsettled",
            WITHHELD_CLOSE_BEFORE_SPLIT.format(
                close=close_date.isoformat(),
                d=past.effective_date.isoformat(),
                basis=(basis or counted).isoformat(),  # type: ignore[union-attr]
            ),
        )
    # the splits the window and the filing rule read: in force on the close, and every live split the tape has not
    # reached yet (in review too), so a row withheld once the tape reaches a split is withheld before it as well
    ahead = live_ahead(splits, close_date)
    if basis is not None:
        near = basis_before_split(fact, [*applicable(splits, on=close_date), *ahead])
        if near is not None:
            d = near.effective_date.isoformat()
            return CountScale(
                None,
                basis,
                "basis_unsettled",
                WITHHELD_BASIS_BEFORE_SPLIT.format(basis=basis.isoformat(), d=d),
            )
        return CountScale(scale_after(splits, basis, through=close_date), basis)
    if counted is None:
        return CountScale(Fraction(1))
    filed = accepted_day(fact.get("filing_accepted"))
    if filed is not None:
        between = basis_splits(fact, splits, through=min(filed, close_date), on=close_date)
        own = _own_change(fact)
        between += [
            s
            for s in ahead
            if counted < s.effective_date <= filed
            and not (
                own is not None
                and abs(session_distance(s.effective_date, own)) <= SESSION_TOLERANCE
            )
        ]
        if between:
            return CountScale(
                None,
                counted,
                "basis_unsettled",
                WITHHELD_BASIS_UNSETTLED.format(d=between[0].effective_date.isoformat()),
            )
    return CountScale(scale_after(splits, counted, through=close_date), counted)
