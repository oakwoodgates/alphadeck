"""``platform_values.vendor_check.compare`` — the share count shown beside Massive.com's. PURE (no database).

The vendor counts are the REAL ones of ``tests/fixtures/massive/share_check/massive.json`` (25 overview answers
read 2026-12-06, the kept fields only). The stored counts and ADS ratios of FMS, API, PCG and NKE are the values
prod showed that day (``facts-drafter-pilot`` RESULTS, "Massive.com as a cross-check"). The count DATES below are
direct inputs (no listed split sits near them, so the date does not move the answer); the split, basis and ratio
cases at the end are direct-input contracts over the market cap's own rules.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timezone
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

import pytest

from domain.platform_values import ValueState, derive_state
from domain.splits import ListedSplit
from platform_values import vendor_check as vc

MEASURED = json.loads(
    (
        Path(__file__).resolve().parents[1]
        / "fixtures"
        / "massive"
        / "share_check"
        / "massive.json"
    ).read_text(encoding="utf-8")
)
TODAY = date(2026, 12, 6)
COUNTED = date(2026, 9, 30)
THRESHOLD = 1.0


def _state(shares, *, valid_from=COUNTED, **cols):
    row = {"shares": shares, "valid_from": valid_from, "ratified_by": "auto", **cols}
    return derive_state(picked=row, candidate=None, candidate_decision=None, pinned=False)


def _reading(ticker: str) -> dict:
    m = MEASURED[ticker]
    return {
        "symbol": ticker,
        "read_on": TODAY,
        "listed": True,
        "type": m["type"],
        "active": m["active"],
        "weighted_shares": (
            Decimal(m["weighted_shares_outstanding"])
            if m["weighted_shares_outstanding"] is not None
            else None
        ),
    }


def _check(state, reading, splits=(), threshold=THRESHOLD):
    return vc.compare(state, list(splits), reading, today=TODAY, threshold_pct=threshold)


# --- the measured rows ---------------------------------------------------------------------------------------


def test_NKE_agrees_to_the_share():
    k = _check(_state(1_485_308_829), _reading("NKE"))
    assert (k.outcome, k.stored, k.vendor, k.gap_pct) == (
        vc.AGREES,
        1_485_308_829,
        1_485_308_829,
        0.0,
    )


def test_PCG_differs_by_about_plus_21_7_percent_and_neither_side_is_called_right():
    k = _check(_state(2_680_110_496), _reading("PCG"))
    assert k.outcome == vc.DIFFERS
    assert (k.stored, k.vendor) == (2_680_110_496, 2_202_429_703)
    assert k.gap_pct == pytest.approx(
        21.69, abs=0.01
    )  # the count shown is ABOVE the vendor's: positive
    assert (
        k.kind is None and k.reason is None
    )  # both numbers and the gap; no verdict on which is right


def test_FMS_an_ADS_ticker_is_compared_in_ADS_units_and_agrees():
    """FMS: 259,509,365 ordinary shares at 0.5 ordinary share per ADS = 519,018,730 ADS, the vendor's figure."""
    state = _state(
        259_509_365, ads_ratio_status="known", ads_shares_per_ads=Decimal("0.5"), ads_ratio=None
    )
    k = _check(state, _reading("FMS"))
    assert (k.outcome, k.stored, k.vendor, k.gap_pct) == (
        vc.AGREES,
        519_018_730,
        519_018_730,
        0.0,
    )
    # read 1:1 (the ratio ignored) the same pair would differ by half: the conversion is what agrees
    assert _check(_state(259_509_365), _reading("FMS")).outcome == vc.DIFFERS


def test_API_an_ADS_ticker_differs_by_about_3_percent_after_the_conversion():
    """API: 349,264,771 ordinary shares at 4 per ADS = 87,316,192.75 ADS against the vendor's 84,549,786."""
    state = _state(349_264_771, ads_ratio_status="known", ads_shares_per_ads=Decimal("4"))
    k = _check(state, _reading("API"))
    assert k.outcome == vc.DIFFERS
    assert k.stored == Fraction(349_264_771, 4) and k.vendor == 84_549_786
    assert k.gap_pct == pytest.approx(3.27, abs=0.01)
    # the integer column alone (a row stored before the exact column) reads the same
    old = _state(349_264_771, ads_ratio_status="known", ads_ratio=4)
    assert _check(old, _reading("API")).gap_pct == k.gap_pct


@pytest.mark.parametrize("ticker", ["ATEYY", "CURLF"])
def test_a_listed_symbol_with_no_count_is_no_reading_never_a_zero(ticker):
    assert MEASURED[ticker]["weighted_shares_outstanding"] is None
    k = _check(_state(50_000_000), _reading(ticker))
    assert (k.outcome, k.kind) == (vc.NO_READING, vc.KIND_NO_COUNT)
    assert (k.stored, k.vendor, k.gap_pct) == (None, None, None)


def test_every_measured_count_is_usable_or_no_reading():
    """All 25 answers: 23 state a count, ATEYY and CURLF none (the measurement's own tally)."""
    counts = {t: _reading(t)["weighted_shares"] for t in MEASURED}
    assert len(counts) == 25
    assert sorted(t for t, c in counts.items() if c is None) == ["ATEYY", "CURLF"]


# --- no reading ----------------------------------------------------------------------------------------------


def test_no_stored_reading_and_an_unlisted_symbol_are_no_reading():
    state = _state(10_000_000)
    assert (_check(state, None).outcome, _check(state, None).kind) == (
        vc.NO_READING,
        vc.KIND_NOT_READ,
    )
    unlisted = {"symbol": "TMRC", "read_on": TODAY, "listed": False, "weighted_shares": None}
    k = _check(state, unlisted)
    assert (k.outcome, k.kind) == (vc.NO_READING, vc.KIND_NOT_LISTED)
    for bad in (0, -1, None, "x"):
        zero = {**_reading("NKE"), "weighted_shares": bad}
        assert _check(state, zero).outcome == vc.NO_READING, bad


# --- not comparable: the market cap's rules withhold ---------------------------------------------------------------


def test_an_unread_ADS_ratio_is_not_comparable_never_agreement():
    """Even with a vendor figure EQUAL to the stored count: the units are unknown, so nothing is concluded."""
    state = _state(84_549_786, ads_ratio_status="unread")
    k = _check(state, _reading("API"))
    assert (k.outcome, k.kind) == (vc.NOT_COMPARABLE, "unread")
    assert k.reason and (k.stored, k.vendor, k.gap_pct) == (None, None, None)
    corrupt = _state(84_549_786, ads_ratio_status="known")  # known, with no ratio on file
    assert _check(corrupt, _reading("API")).outcome == vc.NOT_COMPARABLE


def _split(effective: date, ratio_from: int, ratio_to: int) -> ListedSplit:
    return ListedSplit(
        key_date=effective,
        effective_date=effective,
        ratio_from=Decimal(ratio_from),
        ratio_to=Decimal(ratio_to),
        status="confirmed",
    )


def test_a_withheld_share_basis_is_not_comparable_never_agreement():
    """A count dated before a split, in a filing accepted after it, with no basis set: which basis the count is
    on is unsettled (``count_scale`` withholds the cap), so the check withholds too, whatever the vendor says.
    """
    split = _split(date(2026, 10, 20), 10, 1)  # a 1-for-10 reverse split
    state = _state(
        22_024_297_030, filing_accepted=datetime(2026, 11, 5, 21, 0, tzinfo=timezone.utc)
    )
    k = _check(state, _reading("PCG"), [split])
    assert (k.outcome, k.kind) == (vc.NOT_COMPARABLE, "basis_unsettled")
    assert k.reason and k.gap_pct is None
    # the same row with its basis settled on the split's day is compared as stated (already post-split)
    settled = _state(
        2_202_429_703,
        filing_accepted=datetime(2026, 11, 5, 21, 0, tzinfo=timezone.utc),
        count_basis_date=date(2026, 10, 20),
    )
    assert _check(settled, _reading("PCG"), [split]).outcome == vc.AGREES


def test_a_listed_split_after_the_count_puts_it_on_todays_basis_before_comparing():
    """A count from before a 1-for-10 reverse split in force (its filing accepted before the split): divided by
    the split factor, exactly as a cap would be, then compared with the vendor's post-split figure.
    """
    split = _split(date(2026, 10, 20), 10, 1)
    state = _state(
        22_024_297_030, filing_accepted=datetime(2026, 10, 5, 21, 0, tzinfo=timezone.utc)
    )
    k = _check(state, _reading("PCG"), [split])
    assert (k.outcome, k.stored, k.gap_pct) == (vc.AGREES, 2_202_429_703, 0.0)
    assert _check(state, _reading("PCG")).outcome == vc.DIFFERS  # without the split on the list


def test_no_count_shown_is_not_comparable():
    none = derive_state(picked=None, candidate=None, candidate_decision=None, pinned=False)
    assert none.state is ValueState.NO_VALUE
    k = _check(none, _reading("NKE"))
    assert (k.outcome, k.kind) == (vc.NOT_COMPARABLE, vc.KIND_NO_STORED_COUNT)
    awaiting = derive_state(
        picked=None,
        candidate={"outcome": "flag", "shares": 1_485_308_829, "event_date": COUNTED},
        candidate_decision=None,
        pinned=False,
    )
    assert (
        _check(awaiting, _reading("NKE")).outcome == vc.NOT_COMPARABLE
    )  # a candidate is never compared


# --- the threshold -------------------------------------------------------------------------------------------


def test_the_threshold_is_inclusive_and_signed_gaps_are_judged_by_size():
    vendor = {**_reading("NKE"), "weighted_shares": Decimal(1_000_000)}
    assert _check(_state(1_010_000), vendor).outcome == vc.AGREES  # exactly 1.0%
    assert _check(_state(1_010_001), vendor).outcome == vc.DIFFERS
    below = _check(_state(980_000), vendor)
    assert (below.outcome, below.gap_pct) == (vc.DIFFERS, -2.0)
    assert _check(_state(980_000), vendor, threshold=2.0).outcome == vc.AGREES
    # BOSC (measured 7,103,434): a stored count 0.5% under it agrees at 1% and differs at 0.25%
    bosc = _state(7_067_917)
    assert _check(bosc, _reading("BOSC")).outcome == vc.AGREES
    assert _check(bosc, _reading("BOSC"), threshold=0.25).outcome == vc.DIFFERS
