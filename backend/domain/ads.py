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

**Which day the ratio was read on** (migration 0229): ``ads_ratio_read_on`` is the filing date of the filing that
stated the ratio. A 6-K count carries the annual report's ratio, so a live split after that day and on or before the
count's date (the list carries a ratio change as the ADS's own split: TRIB, 20 to 600 ordinary shares per ADS on
2026-07-24) WITHHOLDS a ``known`` row: the ratio on file may not be the one in force on the count's date. NULL keeps
the rule above.

**Which share basis the count is on** (``count_scale``, 0229): ``count_basis_date`` says the count is stated on the
share basis of that day, so the splits are applied from it, not from ``valid_from``. A filing made after a split
often states a count dated before it already on the post-split basis (SMX's 20-F cover). NULL scales from
``valid_from``, and WITHHOLDS the cap when a live split it would apply falls after ``valid_from`` and on or before
the market day of ``filing_accepted``: which basis the count is on has not been settled. The row's own stated ADS
ratio change (``ads_ratio_changes_on``, BWAY's) is exempt: it changes the ratio, not the ordinary count. NULL
``filing_accepted`` keeps today's rule.

**A basis just before a listed split** (``basis_before_split``): the split list carries a split's FIRST TRADING
SESSION, while a filing's "post-split" words usually name the legal effective date, one to three sessions earlier
(a Friday legal date, a Monday first session; a Monday legal date, a Thursday first session). A basis set later
than the count's own date and up to ``BASIS_WINDOW_SESSIONS`` (5) sessions before a listed split says "post-split" about that split, yet ``scale_after`` would
apply it again: the cap is WITHHELD (``basis_unsettled``) until the basis is the split's listed date. A basis equal
to the count's own date says "pre-split" and is never withheld by this rule. The writers store the listed date in
the first place (``platform_values.basis``).

**A count past the close with a split between** (``close_before_split``): ``scale_after`` only scales a count down
to a LATER close; it never scales one back. When a live split (any status but rejected or revoked: in force, announced
ahead, or in review) has its first session after the close and on or before the count's basis day
(``count_basis_date``, else ``valid_from``), the count is post-split and the close pre-split, so the cap is WITHHELD
(``basis_unsettled``). It is never scaled back by inverting the split. The tape can be behind for several reasons:
the gap fill fills no bar on or after a pending split's first session, the vendor may be silent, the name may be
delisted, or the read may be intraday. The other two basis rules read these splits ahead of the close too (``live_ahead``):
a basis a few sessions before one is withheld (the window), and so is a count with no basis filed after one's first
session. Without that, the same row would be withheld at a later close but priced at an earlier one.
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
        # 0229: a count stated on a later day's share basis already holds the splits up to that day, so only the
        # splits after its basis can fall after the termination (the same basis rule as ``count_scale``)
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
    """The splits that leave a count's share basis open: in force on ``on`` (``applicable``) with a first session
    after the count's date (``valid_from``) and on or before ``through``. The row's own stated ADS ratio change
    (``ads_ratio_changes_on``, a ``known`` row, within ``SESSION_TOLERANCE``) is listed as the ADS's split and
    changes the ratio, never the ordinary count's basis (BWAY): it settles nothing and is exempt. ``count_scale``
    reads it through the filing's day; the steward's writer through today (a count it would store unfiled).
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
    """The first of ``splits`` (the caller picks which: in force on the close for a reader, every live split for a
    writer) whose listed first session is strictly after the row's ``count_basis_date`` and at most
    ``BASIS_WINDOW_SESSIONS`` sessions after it, when that basis is later than the count's own date (``valid_from``);
    else None. A basis on the count's own date says "pre-split" and never matches; neither does a basis ON a listed
    split's first session (it names that split: a second split listed within the window after it is a separate
    split, applied). The row's own stated ADS ratio change is exempt (it is the ADS's split, ``basis_splits``).

    A NET, not a proof: a legal date more than ``BASIS_WINDOW_SESSIONS`` sessions before the listed first session
    is not caught, and that split is then applied again."""
    basis, counted = _day(fact.get("count_basis_date")), _day(fact.get("valid_from"))
    if basis is None or counted is None or basis <= counted:
        return None
    if any(s.effective_date == basis for s in splits):
        return None
    own = _own_change(fact)
    for s in sorted(splits, key=lambda s: (s.effective_date, s.key_date)):
        if s.effective_date <= basis:
            continue
        if session_distance(basis, s.effective_date) > BASIS_WINDOW_SESSIONS:
            break
        if own is not None and abs(session_distance(s.effective_date, own)) <= SESSION_TOLERANCE:
            continue
        return s
    return None


def close_before_split(
    fact: Mapping[str, Any], splits: Sequence[ListedSplit], close_date: date
) -> ListedSplit | None:
    """The first live split (status not ``rejected`` or ``revoked``, in force or not) whose listed first session is
    after ``close_date`` and on or before the count's basis day (``count_basis_date``, else ``valid_from``); else
    None. Such a count is already on the split's basis while the close is not. No exemption for the row's own stated
    ADS ratio change: a count past the close is withheld whichever line the split is on."""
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
    """THE rule (module docstring, "Which share basis") for the split factor between one shares row and a close on
    ``close_date``: ``scale_after`` from ``count_basis_date`` when set, else from ``valid_from``; with no basis set,
    WITHHELD when a split it would apply has its first session on or before the market day of the row's
    ``filing_accepted`` (the filing came after the split, so the count may already be on its basis); with a basis
    set, WITHHELD when it sits just before a split in force (``basis_before_split``). The row's own
    stated ADS ratio change is exempt from those two (it is the ADS's split, not the ordinary count's). Either way,
    WITHHELD when a live split falls after the close and on or before the count's basis day
    (``close_before_split``: a post-split count against a pre-split close). The window and the filing rule also read
    the live splits the tape has not reached (``live_ahead``), so a row is not priced before a split and withheld
    after it. A row with no date scales by 1, as every reader did before.

    WHAT THIS RULE CANNOT SEE: a row with NO basis whose filing was accepted BEFORE a split's first session (after
    its legal date, or while the split was only announced) but that states a POST-split count. Nothing stored tells
    it from an ordinary pre-split count, so the split is applied to it, unwithheld. The writers are meant to close
    that door (``platform_values.machine``'s ``count-basis-unread`` / ``count-basis-open`` holds, Approve's refusal
    of a held candidate, ``platform_values.basis.split_ahead`` for a count with no basis while a split is not yet in
    force, and ``platform_values.basis.split_listed_at_acceptance`` for one whose filing was accepted when its split
    was already listed); which counts each writer holds is that module's rule, not this one's. Of the rows stored
    before those holds, the audit finds one kind: a count whose split was already listed at its filing's acceptance
    (``split-listed-at-acceptance``).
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
