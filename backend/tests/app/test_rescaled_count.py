"""``app.routers.admin_splits.rescaled_count``: the Splits panel's hint of the share count a confirm would rescale reads
the market cap's own basis rule (``domain.ads.count_scale``, migration 0229). Pure: no database.

SMX-shaped (20-F 0001493152-26-011985): a 2025-12-31 count of 1,795,943 stated on the post-split basis of the
1-for-4.8828125 reverse split effective 2026-02-17. The filing's acceptance below is a TEST instant after that day.
"""

from __future__ import annotations

from datetime import date, datetime, timezone

from app.routers.admin_splits import AdminSplitListEntryOut, AdminSplitSharesOut, rescaled_count

COUNTED = date(2025, 12, 31)
SPLIT_DAY = date(2026, 2, 17)
ACCEPTED = datetime(2026, 3, 31, 20, 0, tzinfo=timezone.utc)


def _entry(effective: date = SPLIT_DAY) -> AdminSplitListEntryOut:
    # only the four fields the hint reads; the rest of the panel's entry is not this rule's
    return AdminSplitListEntryOut.model_construct(
        key_date=effective, effective_date=effective, ratio_from="4.8828125", ratio_to="1"
    )


def _shares(**cols) -> dict:
    return {"shares": 1_795_943, "valid_from": COUNTED, **cols}


def test_a_count_before_the_split_with_no_filing_is_rescaled_as_before():
    assert rescaled_count(_entry(), _shares()) == AdminSplitSharesOut(count=1_795_943, date=COUNTED)


def test_a_count_already_on_the_post_split_basis_is_not_rescaled():
    """``count_basis_date`` on the split's first session: the split is already in the count."""
    assert rescaled_count(_entry(), _shares(count_basis_date=SPLIT_DAY)) is None


def test_a_count_whose_basis_is_unsettled_is_not_named():
    """Filed after the split with no basis set: the cap withholds it, so the hint names no count to rescale."""
    assert rescaled_count(_entry(), _shares(filing_accepted=ACCEPTED)) is None


def test_a_basis_on_the_counts_own_date_says_pre_split_and_is_rescaled():
    assert rescaled_count(
        _entry(), _shares(filing_accepted=ACCEPTED, count_basis_date=COUNTED)
    ) == AdminSplitSharesOut(count=1_795_943, date=COUNTED)


def test_a_count_dated_after_the_split_is_never_rescaled():
    assert rescaled_count(_entry(), {"shares": 1_000, "valid_from": date(2026, 3, 2)}) is None
    assert rescaled_count(_entry(), None) is None
