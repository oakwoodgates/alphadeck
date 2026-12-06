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


# --- a row, and a candidate through the adapter --------------------------------------------------------------------


def test_compare_is_compare_row_over_the_count_shown():
    state = _state(2_680_110_496)
    assert _check(state, _reading("PCG")) == vc.compare_row(
        state.meter_value, [], _reading("PCG"), today=TODAY, threshold_pct=THRESHOLD
    )
    none = vc.compare_row(None, [], _reading("PCG"), today=TODAY, threshold_pct=THRESHOLD)
    assert (none.outcome, none.kind) == (vc.NOT_COMPARABLE, vc.KIND_NO_STORED_COUNT)


def test_candidate_row_maps_exactly_the_keys_the_cap_rules_read():
    """Every key ``ads_divisor`` and ``count_scale`` read (``ads.SHARE_KEYS``), each from the candidate column of
    the same name except the count's date: a candidate's ``event_date`` is a fact's ``valid_from``. Every source
    is a real candidate column (``CANDIDATE_COLUMNS``)."""
    from domain import ads
    from repositories.platform_value_repo import CANDIDATE_COLUMNS

    assert set(vc._CANDIDATE_KEY) == set(ads.SHARE_KEYS)
    assert vc._CANDIDATE_KEY["valid_from"] == "event_date"
    assert {k: v for k, v in vc._CANDIDATE_KEY.items() if k != v} == {"valid_from": "event_date"}
    assert set(vc._CANDIDATE_KEY.values()) <= set(CANDIDATE_COLUMNS)
    candidate = (
        {  # shaped as ``extraction_candidate`` returns one (the columns a share-count flag carries)
            "id": "c-1",
            "security_id": "s-1",
            "fact_type": "shares_outstanding",
            "outcome": "flag",
            "flags": ["dual-class"],
            "source": "cover",
            "source_ref": "https://www.sec.gov/Archives/edgar/data/7/0001.htm",
            "event_date": COUNTED,
            "shares": Decimal(349_264_771),
            "ads_ratio": 4,
            "ads_ratio_status": "known",
            "ads_shares_per_ads": Decimal("4"),
            "ads_ratio_changes_on": None,
            "ads_ratio_read_on": date(2026, 4, 1),
            "count_basis_date": None,
            "filing_accession": "0001-26-000001",
            "filing_accepted": datetime(2026, 10, 5, 21, 0, tzinfo=timezone.utc),
            "note": None,
            "located_passages": [],
            "recorded_at": datetime(2026, 10, 6, tzinfo=timezone.utc),
        }
    )
    assert vc.candidate_row(candidate) == {
        "shares": Decimal(349_264_771),
        "valid_from": COUNTED,
        "ads_ratio": 4,
        "ads_ratio_status": "known",
        "ads_shares_per_ads": Decimal("4"),
        "ads_ratio_changes_on": None,
        "ads_ratio_read_on": date(2026, 4, 1),
        "count_basis_date": None,
        "filing_accepted": datetime(2026, 10, 5, 21, 0, tzinfo=timezone.utc),
    }
    assert set(vc.candidate_row({})) == set(
        ads.SHARE_KEYS
    )  # a missing key reads None, never a KeyError


def _both_shapes(shares, **cols):
    """The same count as a fact row (``valid_from``) and as a candidate (``event_date``)."""
    fact = {"shares": shares, "valid_from": COUNTED, "ratified_by": "auto", **cols}
    candidate = {
        "shares": shares,
        "event_date": COUNTED,
        "outcome": "flag",
        "fact_type": "shares_outstanding",
        **cols,
    }
    return fact, candidate


@pytest.mark.parametrize(
    "ticker,shares,cols,splits,outcome",
    [
        ("NKE", 1_485_308_829, {}, [], vc.AGREES),
        ("PCG", 2_680_110_496, {}, [], vc.DIFFERS),
        (
            "FMS",
            259_509_365,
            {"ads_ratio_status": "known", "ads_shares_per_ads": Decimal("0.5")},
            [],
            vc.AGREES,
        ),
        (
            "API",
            349_264_771,
            {"ads_ratio_status": "known", "ads_shares_per_ads": Decimal("4")},
            [],
            vc.DIFFERS,
        ),
        ("API", 84_549_786, {"ads_ratio_status": "unread"}, [], vc.NOT_COMPARABLE),
        (  # the count's DATE matters here: a split after it, the filing accepted before the split
            "PCG",
            22_024_297_030,
            {"filing_accepted": datetime(2026, 10, 5, 21, 0, tzinfo=timezone.utc)},
            "split",
            vc.AGREES,
        ),
        (  # ... and the filing accepted after it: the basis is unsettled
            "PCG",
            22_024_297_030,
            {"filing_accepted": datetime(2026, 11, 5, 21, 0, tzinfo=timezone.utc)},
            "split",
            vc.NOT_COMPARABLE,
        ),
        ("ATEYY", 50_000_000, {}, [], vc.NO_READING),
    ],
)
def test_a_candidate_through_the_adapter_answers_exactly_as_a_fact_row_with_the_same_count(
    ticker, shares, cols, splits, outcome
):
    listed = [_split(date(2026, 10, 20), 10, 1)] if splits == "split" else []
    fact, candidate = _both_shapes(shares, **cols)
    kw = dict(today=TODAY, threshold_pct=THRESHOLD)
    as_fact = vc.compare_row(fact, listed, _reading(ticker), **kw)
    as_candidate = vc.compare_row(vc.candidate_row(candidate), listed, _reading(ticker), **kw)
    assert as_candidate == as_fact and as_fact.outcome == outcome
    # a raw candidate, unadapted, has no ``valid_from``: the split would not be applied (why the adapter exists)
    if splits == "split" and outcome == vc.AGREES:
        assert vc.compare_row(candidate, listed, _reading(ticker), **kw).outcome == vc.DIFFERS


def test_a_candidate_with_no_value_is_not_comparable_never_an_error():
    nothing = {"outcome": "nothing", "reason": "nothing_found", "event_date": None, "shares": None}
    for candidate in (nothing, {}, {"shares": 0, "event_date": COUNTED}):
        k = vc.compare_row(
            vc.candidate_row(candidate), [], _reading("NKE"), today=TODAY, threshold_pct=THRESHOLD
        )
        assert (k.outcome, k.kind) == (vc.NOT_COMPARABLE, vc.KIND_NO_STORED_COUNT)
    # with no reading at all, that comes first
    none = vc.compare_row(vc.candidate_row(nothing), [], None, today=TODAY, threshold_pct=1.0)
    assert none.outcome == vc.NO_READING


# --- the conversion's terms (what a reader needs to show a converted count as converted) ------------------------


def test_a_compared_answer_carries_the_count_as_stored_and_both_factors():
    """``stored`` is a CONVERTED count. The answer also carries the count as stored and the two factors it was
    divided by, from the same rule results the comparison used, so no reader recomputes them or labels the
    converted count as the count on file."""
    plain = _check(_state(1_485_308_829), _reading("NKE"))
    assert (plain.count, plain.ads_divisor, plain.split_factor) == (1_485_308_829, 1, 1)
    assert plain.stored == plain.count

    fms = _check(
        _state(259_509_365, ads_ratio_status="known", ads_shares_per_ads=Decimal("0.5")),
        _reading("FMS"),
    )
    assert (fms.count, fms.ads_divisor, fms.split_factor) == (259_509_365, Fraction(1, 2), 1)
    assert fms.stored == 519_018_730 == fms.count / fms.ads_divisor / fms.split_factor

    split = _split(date(2026, 10, 20), 10, 1)  # a 1-for-10 reverse split, before the reading
    scaled = _check(
        _state(22_024_297_030, filing_accepted=datetime(2026, 10, 5, 21, 0, tzinfo=timezone.utc)),
        _reading("PCG"),
        [split],
    )
    assert (scaled.count, scaled.ads_divisor, scaled.split_factor) == (22_024_297_030, 1, 10)
    assert scaled.stored == 2_202_429_703

    both = _check(
        _state(
            2_595_093_650,
            ads_ratio_status="known",
            ads_shares_per_ads=Decimal("0.5"),
            filing_accepted=datetime(2026, 10, 5, 21, 0, tzinfo=timezone.utc),
        ),
        _reading("FMS"),
        [split],
    )
    assert (both.count, both.ads_divisor, both.split_factor) == (2_595_093_650, Fraction(1, 2), 10)
    assert (both.outcome, both.stored) == (vc.AGREES, 519_018_730)


def test_an_answer_that_was_not_compared_carries_no_term():
    for k in (
        _check(_state(84_549_786, ads_ratio_status="unread"), _reading("API")),
        _check(_state(50_000_000), _reading("ATEYY")),
        _check(_state(50_000_000), None),
    ):
        assert (k.count, k.ads_divisor, k.split_factor, k.stored) == (None, None, None, None)


# --- a reading is on the share basis of the day it was read ------------------------------------------------------


def _read(shares: int, read_on: date) -> dict:
    return {
        "symbol": "ZZ",
        "read_on": read_on,
        "listed": True,
        "type": "CS",
        "active": True,
        "weighted_shares": Decimal(shares),
    }


def _on(state, reading, splits, today):
    return vc.compare(state, list(splits), reading, today=today, threshold_pct=THRESHOLD)


def test_a_split_after_the_reading_is_not_comparable_until_the_next_read():
    """Saturday's reading equals the count. A 1-for-10 reverse split has its first session the next Wednesday:
    from that day the count scales to a tenth while the stored reading is still pre-split. Never "differs, 90%
    below": both sources agree. The vendor's count is not rescaled."""
    saturday, wednesday = date(2026, 12, 5), date(2026, 12, 9)
    split = _split(wednesday, 10, 1)
    state = _state(100_000_000, filing_accepted=datetime(2026, 11, 2, 21, 0, tzinfo=timezone.utc))
    reading = _read(100_000_000, saturday)
    for day in (saturday, date(2026, 12, 8)):  # the split is listed but not yet in force
        assert _on(state, reading, [split], day).outcome == vc.AGREES
    for day in (wednesday, date(2026, 12, 20)):
        k = _on(state, reading, [split], day)
        assert (k.outcome, k.kind) == (vc.NOT_COMPARABLE, vc.KIND_READING_PREDATES_CHANGE)
        assert k.reason == (
            "a split or ADS ratio change took effect on or after the day this reading was taken; it is compared "
            "again after the next read"
        )
        assert (k.stored, k.gap_pct, k.split_factor) == (None, None, None)
    # read again after the split: compared, on the new basis
    again = _on(state, _read(10_000_000, date(2026, 12, 12)), [split], date(2026, 12, 20))
    assert (again.outcome, again.split_factor, again.stored) == (vc.AGREES, 10, 10_000_000)


def test_a_split_on_the_day_of_the_reading_is_not_comparable():
    """On its first session the vendor's count may be on either basis."""
    day = date(2026, 12, 9)
    state = _state(100_000_000, filing_accepted=datetime(2026, 11, 2, 21, 0, tzinfo=timezone.utc))
    for vendor in (100_000_000, 10_000_000):
        k = _on(state, _read(vendor, day), [_split(day, 10, 1)], day)
        assert (k.outcome, k.kind) == (vc.NOT_COMPARABLE, vc.KIND_READING_PREDATES_CHANGE)


def test_a_split_before_the_reading_is_still_compared():
    state = _state(100_000_000, filing_accepted=datetime(2026, 11, 2, 21, 0, tzinfo=timezone.utc))
    split = _split(date(2026, 12, 4), 10, 1)  # the session before the read
    k = _on(state, _read(10_000_000, date(2026, 12, 5)), [split], date(2026, 12, 20))
    assert (k.outcome, k.stored) == (vc.AGREES, 10_000_000)
    # a split the list holds but that is not in force (needs review) changes nothing
    unsettled = ListedSplit(
        key_date=date(2026, 12, 9),
        effective_date=date(2026, 12, 9),
        ratio_from=Decimal(10),
        ratio_to=Decimal(1),
        status="needs_review",
    )
    k = _on(state, _read(100_000_000, date(2026, 12, 5)), [unsettled], date(2026, 12, 20))
    assert k.outcome == vc.AGREES


def test_a_count_filed_after_the_split_is_not_compared_with_a_reading_from_before_it():
    """The count already holds the split (its basis is the split's day), so no rule scales it; the reading from
    before the split still does not hold it."""
    split_day = date(2026, 12, 9)
    state = _state(
        10_000_000,
        valid_from=date(2026, 12, 10),
        filing_accepted=datetime(2026, 12, 11, 21, 0, tzinfo=timezone.utc),
    )
    k = _on(
        state, _read(100_000_000, date(2026, 12, 5)), [_split(split_day, 10, 1)], date(2026, 12, 20)
    )
    assert (k.outcome, k.kind) == (vc.NOT_COMPARABLE, vc.KIND_READING_PREDATES_CHANGE)


def test_an_ads_ratio_change_between_the_reading_and_today_is_not_comparable():
    """The row states its ratio changes on a day after the reading: the vendor's ADS count was read under the old
    ratio. Before that day it is compared; from that day it is not."""
    change = date(2026, 12, 9)
    state = _state(
        400_000_000,
        ads_ratio_status="known",
        ads_shares_per_ads=Decimal("4"),
        ads_ratio_changes_on=change,
    )
    reading = _read(100_000_000, date(2026, 12, 5))
    assert _on(state, reading, [], date(2026, 12, 8)).outcome == vc.AGREES
    k = _on(state, reading, [], date(2026, 12, 10))
    assert k.outcome == vc.NOT_COMPARABLE
    # the ADS rule's own withholding (the change is not on the split list) is said first when it applies; with the
    # change listed, the reading's own reason is the one given
    listed = [_split(change, 2, 1)]
    k = _on(state, reading, listed, date(2026, 12, 10))
    assert (k.outcome, k.kind) == (vc.NOT_COMPARABLE, vc.KIND_READING_PREDATES_CHANGE)
