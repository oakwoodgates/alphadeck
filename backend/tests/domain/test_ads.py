"""``domain/ads.py`` — the ONE ADS rule every cap path reads (steward platform plan W4). Pure: rows in, divisor out.

Rule zero: a cap marked right that is wrong is the worst outcome, so every case the rule cannot price exactly is
WITHHELD with its reason, never 1:1. The BWAY case is prod's (2026-11-30, Ticker Lookup): a 2025-12-31 count with the
post-change ratio 1 and the 2026-03-03 ADS change listed as a split read 755,116,767 at x2.0, twice the cap.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal
from fractions import Fraction

import pytest

from domain import ads
from domain.splits import (
    STATUS_ANNOUNCED,
    STATUS_CONFIRMED,
    STATUS_NEEDS_REVIEW,
    STATUS_REJECTED,
    STATUS_REVOKED,
    ListedSplit,
    scale_after,
)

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


def test_a_terminated_programme_reads_the_splits_after_the_counts_basis_only():
    """0229: a count stated on the basis of a day after the post-termination split already holds it, so the split
    no longer withholds the row; a split after that basis still does."""
    s = split(date(2026, 2, 2), 2, 1)
    row = {**fact("terminated", changes_on=date(2026, 2, 2)), "count_basis_date": date(2026, 2, 10)}
    assert ads.ads_divisor(row, [s], date(2026, 11, 27)).divisor == 1
    later = split(date(2026, 3, 2), 2, 1)
    after = ads.ads_divisor(row, [s, later], date(2026, 11, 27))
    assert after.withheld and after.kind == "split_after_termination"


# --- 0229: the share basis a count is stated on, and the day its ratio was read ----------------------------------
#
# SMX (20-F 0001493152-26-011985): "On December 31, 2025, the issuer had 1,795,943 Ordinary Shares … (post-4.8828125:1
# reverse stock split effective February 17, 2026)", then three more reverse splits of 20, 2.285 and 2.8. The later
# three splits' days, the filing's acceptance and the TRIB 20-F's filing day below are TEST days (the rule reads only
# their order); the counts, ratios and split factors are the filings'.

SMX_COUNT = 1_795_943
SMX_CLOSE = date(2026, 11, 27)
SMX_ACCEPTED = datetime(2026, 3, 31, 20, 0, tzinfo=timezone.utc)  # a test instant after 2026-02-17


def reverse(first: date, old: str, status: str = STATUS_CONFIRMED) -> ListedSplit:
    """A 1-for-``old`` reverse split (k = old, exact)."""
    return ListedSplit(
        key_date=first,
        effective_date=first,
        ratio_from=Decimal(old),
        ratio_to=Decimal(1),
        status=status,
    )


# 4.8828125 x 20 x 2.285 x 2.8 = 624.8046875 exactly ("/ 624.8", rounded); the last three alone, 127.96 exactly
SMX_ALL = Fraction("624.8046875")
SMX_SPLITS = [
    reverse(date(2026, 2, 17), "4.8828125"),
    reverse(date(2026, 5, 4), "20"),
    reverse(date(2026, 7, 27), "2.285"),
    reverse(date(2026, 10, 5), "2.8"),
]


def smx(**cols):
    return {"shares": SMX_COUNT, "valid_from": COUNTED, **cols}


def test_smx_with_no_filing_on_file_scales_from_the_counts_date_as_before():
    """NULL ``filing_accepted`` and NULL basis: today's rule, all four splits (about 624.8)."""
    s = ads.count_scale(smx(), SMX_SPLITS, SMX_CLOSE)
    assert not s.withheld and s.k == SMX_ALL and s.basis == COUNTED
    assert s.k == scale_after(SMX_SPLITS, COUNTED, through=SMX_CLOSE)


def test_smx_filed_after_the_split_with_no_basis_is_withheld():
    s = ads.count_scale(smx(filing_accepted=SMX_ACCEPTED), SMX_SPLITS, SMX_CLOSE)
    assert s.withheld and s.kind == "basis_unsettled"
    assert "2026-02-17" in s.reason and "has not been settled" in s.reason


def test_smx_on_the_post_split_basis_applies_only_the_three_later_splits():
    """With ``count_basis_date`` 2026-02-17 the first split is already in the count: 20 x 2.285 x 2.8 = 127.96."""
    s = ads.count_scale(
        smx(filing_accepted=SMX_ACCEPTED, count_basis_date=date(2026, 2, 17)), SMX_SPLITS, SMX_CLOSE
    )
    assert not s.withheld and s.k == Fraction("127.96") and s.basis == date(2026, 2, 17)
    assert SMX_COUNT / float(s.k) == pytest.approx(SMX_COUNT / 127.96)


def test_a_basis_on_the_counts_own_date_says_pre_split_and_settles_the_withhold():
    """The steward's Fix with ``count_basis_date`` = ``valid_from``: the count is on its own date's basis, all four
    splits apply, nothing is withheld."""
    s = ads.count_scale(
        smx(filing_accepted=SMX_ACCEPTED, count_basis_date=COUNTED), SMX_SPLITS, SMX_CLOSE
    )
    assert not s.withheld and s.k == SMX_ALL


def test_a_filing_before_the_split_or_a_split_after_the_close_keeps_todays_rule():
    early = datetime(
        2026, 2, 10, 21, 0, tzinfo=timezone.utc
    )  # filed before the first split's session
    s = ads.count_scale(smx(filing_accepted=early), SMX_SPLITS, SMX_CLOSE)
    assert not s.withheld and s.k == SMX_ALL
    # a close before the first split, the filing after it: the basis is as unsettled as at a later close (review
    # round 2; this line asserted k 1 before)
    assert ads.count_scale(
        smx(filing_accepted=SMX_ACCEPTED), SMX_SPLITS, date(2026, 2, 13)
    ).withheld
    # filed before the first split, a close before it too: nothing applies, nothing to settle
    assert ads.count_scale(smx(filing_accepted=early), SMX_SPLITS, date(2026, 2, 13)).k == 1
    # a split in review is not applied, so it settles nothing either
    held = [reverse(date(2026, 2, 17), "4.8828125", STATUS_NEEDS_REVIEW)]
    assert ads.count_scale(smx(filing_accepted=SMX_ACCEPTED), held, SMX_CLOSE).k == 1


def test_the_filing_day_is_the_market_day_of_its_acceptance():
    """Accepted 2026-02-17 00:30 UTC is 2026-02-16 19:30 in New York: the market day before the split's session."""
    late_evening = datetime(2026, 2, 17, 0, 30, tzinfo=timezone.utc)
    assert not ads.count_scale(smx(filing_accepted=late_evening), SMX_SPLITS, SMX_CLOSE).withheld
    same_day = datetime(2026, 2, 17, 15, 0, tzinfo=timezone.utc)
    assert ads.count_scale(smx(filing_accepted=same_day), SMX_SPLITS, SMX_CLOSE).withheld


def test_bway_its_own_stated_ratio_change_settles_nothing_and_is_priced():
    """BWAY: the 2025-12-31 count 39,165,806 at ratio 2, the 2-for-1 ADS split of 2026-03-03 its stated change; the
    20-F (test acceptance 2026-04-15) came after it. The change is the ADS's split, not the count's basis: priced,
    39,165,806 / 2 / (1/2) x 9.61 = about $376.4M."""
    row = {
        **fact("known", ratio=2, exact=Decimal(2), changes_on=date(2026, 3, 3)),
        "filing_accepted": datetime(2026, 4, 15, 20, 0, tzinfo=timezone.utc),
    }
    listed = [split(date(2026, 3, 3), 1, 2)]
    close = date(2026, 11, 27)
    div, s = ads.ads_divisor(row, listed, close), ads.count_scale(row, listed, close)
    assert not div.withheld and not s.withheld and s.k == Fraction(1, 2)
    cap = row["shares"] / float(div.divisor) / float(s.k) * 9.61
    assert cap == pytest.approx(376_383_395.66, abs=1)
    # an unstated ADS split filed before is still a basis question
    other = {**row, "ads_ratio_changes_on": None}
    assert ads.count_scale(other, listed, close).withheld


def test_null_0229_columns_give_exactly_todays_result():
    """A row with NULL basis and no filing (every row before 0229) scales and divides exactly as before."""
    for row in (
        fact(),
        fact("known", ratio=5, exact=Decimal(5)),
        fact("known", ratio=2, exact=Decimal(2), changes_on=date(2026, 3, 3)),
        smx(),
    ):
        for listed in ([], [split(date(2026, 3, 3), 1, 2)], SMX_SPLITS):
            s = ads.count_scale(row, listed, SMX_CLOSE)
            assert s.k == scale_after(listed, row["valid_from"], through=SMX_CLOSE)
            assert ads.ads_divisor({**row, "ads_ratio_read_on": None}, listed, SMX_CLOSE) == (
                ads.ads_divisor(row, listed, SMX_CLOSE)
            )
    # and a filing with no split between the count's date and it changes nothing
    plain = {**fact(), "filing_accepted": datetime(2026, 2, 20, 21, 0, tzinfo=timezone.utc)}
    assert ads.count_scale(plain, [split(date(2026, 3, 3), 1, 2)], SMX_CLOSE).k == Fraction(1, 2)


# TRIB: 20 ordinary shares per ADS on its 20-F, then 600 from 2026-07-24, listed as a 1-for-30 split of the ADS. Its
# 6-K 0001554855-26-001851 states 487,879,340 ordinary shares as of 2026-08-13.
TRIB_COUNT = 487_879_340
TRIB_SPLIT = reverse(date(2026, 7, 24), "30")
TRIB_20F_FILED = date(2026, 4, 30)  # a test day before the change


def trib(valid_from: date, read_on: date | None = TRIB_20F_FILED):
    return {
        "shares": TRIB_COUNT,
        "valid_from": valid_from,
        "ads_ratio": 20,
        "ads_shares_per_ads": Decimal(20),
        "ads_ratio_status": "known",
        "ads_ratio_read_on": read_on,
    }


def test_trib_a_count_after_a_listed_ratio_change_with_the_20fs_ratio_is_withheld():
    d = ads.ads_divisor(trib(date(2026, 8, 13)), [TRIB_SPLIT], date(2026, 11, 27))
    assert d.withheld and d.kind == "ratio_stale"
    assert "2026-04-30" in d.reason and "2026-07-24" in d.reason
    # NULL read day: today's rule (priced at 20, 30x too high: what 0229 stops for rows that carry the day)
    assert (
        ads.ads_divisor(trib(date(2026, 8, 13), None), [TRIB_SPLIT], date(2026, 11, 27)).divisor
        == 20
    )


def test_trib_a_count_before_the_change_keeps_its_ratio_and_the_list_scales_it():
    """A count dated 2026-06-30 had 20 per ADS on its date; the 1-for-30 split puts it on the ADS's new scale: 600."""
    row = trib(date(2026, 6, 30))
    d = ads.ads_divisor(row, [TRIB_SPLIT], date(2026, 11, 27))
    s = ads.count_scale(row, [TRIB_SPLIT], date(2026, 11, 27))
    assert d.divisor == 20 and s.k == 30 and d.divisor * s.k == 600


def test_trib_a_ratio_read_after_the_change_is_in_force():
    """The 6-K states 600 itself (read on its own filing day): nothing withheld."""
    row = {**trib(date(2026, 8, 13), date(2026, 8, 14)), "ads_ratio": 600}
    row["ads_shares_per_ads"] = Decimal(600)
    assert ads.ads_divisor(row, [TRIB_SPLIT], date(2026, 11, 27)).divisor == 600


def test_share_keys_carry_the_0229_columns():
    assert {"count_basis_date", "ads_ratio_read_on", "filing_accepted"} <= set(ads.SHARE_KEYS)


# --- a basis just before a listed split (the legal date, not the first session) ----------------------------------
#
# The split list carries a split's FIRST TRADING SESSION; a filing's "post-split" words usually name its legal date.
# Shapes from real filings (the counts and the 1-for-10 factor below are test values: the rule reads only the dates):
# SMX's 20-F names 2026-02-17 and the list carries 2026-02-17 (equal: nothing withheld, ``test_smx_on_the_post_...``);
# a filing that says the split "effected on August 17, 2026" (a Monday) is listed 2026-08-20 (a Thursday, three
# sessions later); a 10-Q split legally effective Friday 2026-09-11 is listed Monday 2026-09-14.

LEGAL_AUG, FIRST_AUG = date(2026, 8, 17), date(2026, 8, 20)
COUNT_JUN = date(2026, 6, 30)
CLOSE_NOV = date(2026, 11, 27)


def _post_split(basis: date, counted: date = COUNT_JUN, **cols) -> dict:
    return {
        "shares": 1_000_000,
        "valid_from": counted,
        "count_basis_date": basis,
        "filing_accepted": datetime(2026, 9, 30, 20, 0, tzinfo=timezone.utc),
        **cols,
    }


def test_a_basis_on_the_legal_date_before_the_listed_first_session_is_withheld():
    """Basis 2026-08-17 (the legal date), split listed 2026-08-20: before, scale_after applied the split AGAIN (the
    cap ten times too low, shown). Now withheld, naming both dates."""
    listed = [reverse(FIRST_AUG, "10")]
    assert scale_after(listed, LEGAL_AUG, through=CLOSE_NOV) == 10  # what the old rule applied
    s = ads.count_scale(_post_split(LEGAL_AUG), listed, CLOSE_NOV)
    assert s.withheld and s.kind == "basis_unsettled"
    assert "2026-08-17" in s.reason and "2026-08-20" in s.reason
    # the listed date as the basis: the split is in the count, never applied again
    ok = ads.count_scale(_post_split(FIRST_AUG), listed, CLOSE_NOV)
    assert not ok.withheld and ok.k == 1


def test_a_friday_legal_date_and_a_monday_first_session_is_withheld():
    s = ads.count_scale(
        _post_split(date(2026, 9, 11)), [reverse(date(2026, 9, 14), "10")], CLOSE_NOV
    )
    assert s.withheld and s.kind == "basis_unsettled"


def test_a_basis_on_the_counts_own_date_is_never_withheld_by_the_window():
    """The 10-Q shape: the count dated 2026-09-11 itself, split listed 2026-09-14. A basis equal to the count's date
    is the documented "pre-split": the split applies, nothing withheld."""
    counted = date(2026, 9, 11)
    s = ads.count_scale(
        _post_split(counted, counted), [reverse(date(2026, 9, 14), "10")], CLOSE_NOV
    )
    assert not s.withheld and s.k == 10


def test_the_window_ends_five_sessions_out_and_reads_splits_in_force_or_ahead():
    basis = date(2026, 8, 3)  # a Monday
    far = [reverse(date(2026, 8, 11), "10")]  # six sessions later: a separate split, applied
    assert ads.count_scale(_post_split(basis), far, CLOSE_NOV).k == 10
    near = [reverse(date(2026, 8, 10), "10")]  # five sessions: inside the window
    assert ads.count_scale(_post_split(basis), near, CLOSE_NOV).withheld
    # a split in review before the close is not applied, so it is not read either
    held = [reverse(date(2026, 8, 10), "10", STATUS_NEEDS_REVIEW)]
    assert ads.count_scale(_post_split(basis), held, CLOSE_NOV).k == 1
    # a close before the split: the window reads it all the same (review round 2; this line asserted k 1 before)
    assert ads.count_scale(_post_split(basis), near, date(2026, 8, 7)).withheld
    assert ads.count_scale(_post_split(basis), far, date(2026, 8, 7)).k == 1


def test_the_rows_own_stated_ads_change_is_exempt_from_the_window():
    row = _post_split(
        date(2026, 3, 2),
        COUNTED,
        ads_ratio=2,
        ads_shares_per_ads=Decimal(2),
        ads_ratio_status="known",
        ads_ratio_changes_on=date(2026, 3, 3),
    )
    s = ads.count_scale(row, [split(date(2026, 3, 3), 1, 2)], CLOSE_NOV)
    assert not s.withheld and s.k == Fraction(1, 2)


def test_basis_before_split_reads_the_list_it_is_given():
    """A writer passes every live split (in review too); the function itself filters nothing by status."""
    held = reverse(FIRST_AUG, "10", STATUS_NEEDS_REVIEW)
    assert ads.basis_before_split(_post_split(LEGAL_AUG), [held]) == held
    assert ads.basis_before_split(_post_split(FIRST_AUG), [held]) is None
    assert ads.basis_before_split(_post_split(COUNT_JUN), [reverse(date(2026, 7, 1), "10")]) is None


def test_a_basis_on_one_splits_listed_day_is_not_withheld_by_a_second_split_close_after():
    """Round 2: the basis names split A's first session (2026-08-03); split B is listed three sessions later. The
    basis is A's, not B's legal date: B applies once, nothing withheld."""
    a, b = reverse(date(2026, 8, 3), "10"), reverse(date(2026, 8, 6), "2")
    s = ads.count_scale(_post_split(date(2026, 8, 3)), [a, b], CLOSE_NOV)
    assert not s.withheld and s.k == 2


# --- a count dated past the close with a split between (the price tape behind the count) ------------------------
#
# The cap is the last close times the count scaled to that close. ``scale_after`` only scales a count DOWN to a later
# close; a count dated after the close is never scaled back. When a live split's first session falls after the close
# and on or before the count's basis day, the count is already post-split and the close pre-split: the cap would be
# off by the split's factor with nothing withheld. The tape is behind exactly here, because the gap fill fills no
# bar on or after a pending split's first session. Dates and the 1-for-10 factor are test values: the rule reads
# only the dates and statuses.

CLOSE_BEHIND = date(2026, 8, 14)  # a Friday: the last bar on the tape
SPLIT_AHEAD = date(2026, 8, 17)  # the next Monday: the split's listed first session
COUNT_AFTER = date(2026, 9, 30)  # the count's date, after the split


def _behind(counted: date = COUNT_AFTER, **cols) -> dict:
    return {"shares": 1_000_000, "valid_from": counted, **cols}


@pytest.mark.parametrize("status", [STATUS_CONFIRMED, STATUS_ANNOUNCED, STATUS_NEEDS_REVIEW])
def test_a_count_past_the_close_with_a_live_split_between_is_withheld(status):
    """Before this rule: k came out 1 (``scale_after`` reads no split after the count), so a post-split count was
    priced at a pre-split close, ten times off, unflagged. Every live status withholds (a split in review is
    exactly the one whose first session the gap fill leaves unfilled)."""
    listed = [reverse(SPLIT_AHEAD, "10", status)]
    assert scale_after(listed, COUNT_AFTER, through=CLOSE_BEHIND) == 1  # what the old rule applied
    for row in (
        _behind(),
        _behind(filing_accepted=datetime(2026, 10, 30, 20, 0, tzinfo=timezone.utc)),
    ):
        s = ads.count_scale(row, listed, CLOSE_BEHIND)
        assert s.withheld and s.kind == "basis_unsettled" and s.k is None
        assert "2026-08-14" in s.reason and "2026-08-17" in s.reason


@pytest.mark.parametrize("status", [STATUS_REJECTED, STATUS_REVOKED])
def test_a_set_aside_split_between_the_close_and_a_later_count_withholds_nothing(status):
    s = ads.count_scale(_behind(), [reverse(SPLIT_AHEAD, "10", status)], CLOSE_BEHIND)
    assert not s.withheld and s.k == 1


def test_a_count_before_the_close_with_a_split_between_is_still_scaled():
    """The ordinary case, unchanged: a pre-split count put on a post-split close."""
    close = date(2026, 11, 27)
    s = ads.count_scale(_behind(date(2026, 6, 30)), [reverse(SPLIT_AHEAD, "10")], close)
    assert not s.withheld and s.k == 10 and s.basis == date(2026, 6, 30)


def test_a_count_past_the_close_with_no_split_is_unchanged():
    s = ads.count_scale(_behind(), [], CLOSE_BEHIND)
    assert not s.withheld and s.k == 1 and s.basis == COUNT_AFTER


def test_a_split_after_the_counts_basis_day_is_unchanged():
    """The count is pre-split and so is the close: nothing between them, nothing withheld."""
    later = [reverse(date(2026, 10, 5), "10", STATUS_ANNOUNCED)]
    s = ads.count_scale(_behind(), later, CLOSE_BEHIND)
    assert not s.withheld and s.k == 1


def test_the_counts_stated_basis_day_decides_not_its_date():
    """A count dated before the close but stated on a basis after the split is post-split: withheld. A basis on the
    count's own date before the split is pre-split: priced at the pre-split close, k 1."""
    june = date(2026, 6, 30)
    listed = [reverse(SPLIT_AHEAD, "10")]
    post = ads.count_scale(_behind(june, count_basis_date=COUNT_AFTER), listed, CLOSE_BEHIND)
    assert post.withheld and post.kind == "basis_unsettled" and post.basis == COUNT_AFTER
    on_split = ads.count_scale(_behind(june, count_basis_date=SPLIT_AHEAD), listed, CLOSE_BEHIND)
    assert on_split.withheld
    pre = ads.count_scale(_behind(june, count_basis_date=june), listed, CLOSE_BEHIND)
    assert not pre.withheld and pre.k == 1


# --- the tape behind, review round 2: the filing-after-split rule and the basis window read the splits AHEAD of
# the close too. Without it the same row reads withheld at a later close and k 1, priced, at an earlier one.

COUNT_AUG = date(2026, 8, 1)
FILED_AFTER = datetime(2026, 8, 20, 20, 0, tzinfo=timezone.utc)  # after the split's first session


@pytest.mark.parametrize("status", [STATUS_CONFIRMED, STATUS_ANNOUNCED, STATUS_NEEDS_REVIEW])
def test_no_basis_filed_after_a_split_the_tape_has_not_reached_is_withheld(status):
    """No basis, count 2026-08-01, filed 2026-08-20, split first trading 2026-08-17, close 2026-08-14: before, k 1
    and priced, while the same row at a close of 2026-08-21 was withheld. Now withheld at both."""
    listed = [reverse(SPLIT_AHEAD, "10", status)]
    row = _behind(COUNT_AUG, filing_accepted=FILED_AFTER)
    s = ads.count_scale(row, listed, CLOSE_BEHIND)
    assert s.withheld and s.kind == "basis_unsettled" and s.basis == COUNT_AUG
    assert "2026-08-17" in s.reason and "has not been settled" in s.reason
    if status == STATUS_CONFIRMED:
        assert ads.count_scale(row, listed, date(2026, 8, 21)).withheld


def test_no_basis_filed_before_a_split_ahead_of_the_close_is_unchanged():
    early = datetime(2026, 8, 12, 20, 0, tzinfo=timezone.utc)
    s = ads.count_scale(
        _behind(COUNT_AUG, filing_accepted=early), [reverse(SPLIT_AHEAD, "10")], CLOSE_BEHIND
    )
    assert not s.withheld and s.k == 1


@pytest.mark.parametrize("status", [STATUS_CONFIRMED, STATUS_ANNOUNCED, STATUS_NEEDS_REVIEW])
@pytest.mark.parametrize("close", [date(2026, 8, 14), date(2026, 8, 13)])
def test_a_basis_just_before_a_split_the_tape_has_not_reached_is_withheld(status, close):
    """Basis Fri 2026-08-14, split first trading Mon 2026-08-17, the close on or before the basis: before, k 1 and
    priced (``basis_before_split`` read only the splits in force on the close). The basis may be the split's legal
    date: withheld, as it is once the split is in force."""
    listed = [reverse(SPLIT_AHEAD, "10", status)]
    s = ads.count_scale(_post_split(date(2026, 8, 14)), listed, close)
    assert s.withheld and s.kind == "basis_unsettled"
    assert "2026-08-14" in s.reason and "2026-08-17" in s.reason


def test_a_healthy_basis_with_the_tape_behind_is_not_blanked():
    """A basis well before a split (outside the window), and a basis before a split far ahead: both stay k 1."""
    listed = [reverse(SPLIT_AHEAD, "10", STATUS_ANNOUNCED)]
    well_before = ads.count_scale(_post_split(date(2026, 8, 3)), listed, date(2026, 8, 7))
    assert not well_before.withheld and well_before.k == 1
    far = [reverse(date(2026, 12, 14), "10", STATUS_ANNOUNCED)]
    s = ads.count_scale(_post_split(date(2026, 8, 14)), far, CLOSE_BEHIND)
    assert not s.withheld and s.k == 1
    # a basis on the count's own date says pre-split, whatever is ahead
    own = ads.count_scale(_post_split(COUNT_JUN), listed, CLOSE_BEHIND)
    assert not own.withheld and own.k == 1
