"""The ADS ratio's words (steward platform plan W4: S16, S17, S4) — ``ingest/edgar/ads_ratio.py`` and the annual-cover
reading built on it, on REAL filing text: the sentences below are quoted from the 20-Fs and 6-K named beside them, and
the ``w4-2026-11-30`` fixtures are cleaned cuts of those filings (cover through the count, plus the sentences read).
Rule zero: a value marked right that is wrong is the worst outcome, so every phrase the reader cannot place reads
``None`` / ``unread``, never a default."""

from __future__ import annotations

from datetime import date
from fractions import Fraction
from pathlib import Path

import pytest

from ingest.edgar import ads_ratio
from ingest.edgar.annual_shares import ads_reading_at, extract_annual_shares

_FX = Path(__file__).resolve().parent.parent / "fixtures" / "sec_extractor" / "annual"
_W4 = _FX / "w4-2026-11-30"
TODAY = date(2026, 11, 30)

# LGHL 20-F (0001213900-26-050410), the cover's footnote
LGHL_CHANGE = (
    "Effective from November 26, 2025, the ratio of ADSs representing the Class A ordinary shares changed from one (1) "
    "ADS representing one (1) Class A ordinary shares to one (1) ADS representing thirty two thousand and five "
    "hundred (32,500) Class A ordinary shares."
)
# ZEPP 20-F (0001104659-26-048127), the cover's footnote
ZEPP_CHANGE = (
    "*Effective on September 16, 2024, the ratio of ADSs to our Class A ordinary shares was changed from one ADS "
    "representing four Class A ordinary shares to one ADS representing 16 Class A ordinary shares."
)
# BWAY 20-F (0001171843-26-002568)
BWAY_CHANGE = (
    "Effective as of March 3, 2026, we effected a change in the ratio of ordinary shares to each ADS, such that the "
    "ratio of ADSs to ordinary shares changed from one ADS representing two ordinary shares to a new ratio of one ADS "
    "representing one ordinary share."
)
BWAY_ANNOUNCED = (
    "On February 17, 2026, the Company announced that its Board of Directors approved a change in the ratio of its "
    "American Depositary Shares (ADSs) to its ordinary shares from one ADS representing two ordinary shares to one "
    "ADS representing one ordinary share."
)
# AZN 20-F (0001104659-26-019130) and 6-K (0001654954-26-000464)
AZN_ENDED = (
    "The delisting became effective on January 30, 2026, and the American Depositary Receipt (ADR) programme was "
    "terminated on February 2, 2026."
)
AZN_BASIS = (
    'AstraZeneca PLC ("AstraZeneca") today provided notice of the voluntary withdrawal from listing on The Nasdaq '
    'Stock Market LLC ("Nasdaq") of (i) its American Depositary Shares (the "ADSs"), representing AstraZeneca\'s '
    'ordinary shares of $0.25 each (the "Ordinary Shares") on a two-for-one basis and (ii) debt securities.'
)
# the deposit agreement's boilerplate (LGHL's and GMAB's 20-Fs): never a termination
BOILERPLATE = (
    "Under the circumstances that we decide to make an amendment to the deposit agreement that is disadvantageous to "
    "ADS holders or terminate the deposit agreement, the ADS holders may choose to sell their ADSs. Furthermore, we may "
    "decide to terminate the ADS facility at any time for any reason. Holders' obligations under this paragraph shall "
    "survive any transfer of ADRs, any surrender of ADRs and withdrawal of deposited securities or the termination of "
    "the deposit agreement."
)


@pytest.mark.parametrize(
    ("chunk", "value", "both"),
    [
        ("five (5)", Fraction(5), True),
        ("20", Fraction(20), False),
        ("four hundred ( 400 )", Fraction(400), True),
        ("one hundred and twenty", Fraction(120), False),
        ("thirty two thousand and five hundred (32,500)", Fraction(32500), True),
        ("two thousand and five hundred (2,500)", Fraction(2500), True),
        ("one-tenth of one", Fraction(1, 10), False),  # Genmab: was 1 (S16)
        ("one-half of one", Fraction(1, 2), False),
        ("1/10th of one", Fraction(1, 10), False),
        ("one of our", Fraction(1), False),  # TLX's "one of our ordinary shares"
    ],
)
def test_a_number_phrase_reads_exactly(chunk, value, both):
    p = ads_ratio.parse_ratio_phrase(chunk)
    assert p is not None and p.value == value and p.both_forms is both


@pytest.mark.parametrize(
    "chunk",
    [
        "one-seventieth of one",  # a fraction word not read: never "one"
        "five (6)",  # words and digits disagree
        "the right to receive",
        "one (2)",
    ],
)
def test_a_phrase_it_cannot_place_is_none_never_a_default(chunk):
    assert ads_ratio.parse_ratio_phrase(chunk) is None


def test_a_change_sentence_reads_old_new_and_its_one_date():
    lghl = ads_ratio.read_changes(LGHL_CHANGE)
    assert [(c.old, c.new, c.effective, c.both_forms) for c in lghl.changes] == [
        (Fraction(1), Fraction(32500), date(2025, 11, 26), True)
    ]
    zepp = ads_ratio.read_changes(ZEPP_CHANGE)
    assert [(c.old, c.new, c.effective) for c in zepp.changes] == [
        (Fraction(4), Fraction(16), date(2024, 9, 16))
    ]
    bway = ads_ratio.read_changes(BWAY_CHANGE)
    assert [(c.old, c.new, c.effective) for c in bway.changes] == [
        (Fraction(2), Fraction(1), date(2026, 3, 3))
    ]


def test_a_may_date_is_a_date_never_the_modal_may():
    """PDC's 20-F (0001213900-26-100218): a case-blind "may" read "On May 16, 2024" as a conditional, so the change was
    loose and the cap withheld (the dev compare, 2026-11-30)."""
    read = ads_ratio.read_changes(
        "On May 16, 2024, we effected the change to the ratio of our ADSs to Ordinary Shares, from one (1) ADS "
        "representing one (1) Ordinary Share to one (1) ADS representing five (5) Ordinary Shares."
    )
    assert [(c.old, c.new, c.effective) for c in read.changes] == [
        (Fraction(1), Fraction(5), date(2024, 5, 16))
    ]


def test_a_change_dated_by_its_month_is_placed_by_the_months_last_day():
    """ATHM's 20-F (0001193125-26-155932): "In February 2021 we effected ... upon the approval of our shareholders" —
    a month and year, and an approval that is no announcement. Read as of 2021-02-28, the latest it can be; a count in
    that same month cannot be placed against it, so that reading withholds."""
    athm = (
        "In February 2021 we effected a 4-for-1 share split and an ADS-to-ordinary share ratio adjustment from one ADS "
        "representing one Class A ordinary share to one ADS representing four ordinary shares upon the approval of "
        "our shareholders, which applies to all share numbers in this annual report retrospectively."
    )
    (c,) = ads_ratio.read_changes(athm).changes
    assert (c.old, c.new, c.effective, c.month_only) == (
        Fraction(1),
        Fraction(4),
        date(2021, 2, 28),
        True,
    )
    # the real cut (its cover through the count, and that sentence): 4 on the 2025-12-31 count, as the steward approved
    text = (_W4 / "ATHM-20f.txt").read_text(encoding="utf-8")
    year_end = ads_reading_at(text, date(2025, 12, 31), has_f6_filing=True)
    assert (year_end.status, year_end.ratio) == ("known", Fraction(4))
    inside = ads_reading_at(text, date(2021, 2, 15), has_f6_filing=True)
    assert inside.status == "unread" and "February 2021" in inside.why


def test_an_announcement_dates_the_news_never_the_change():
    """BWAY's own 20-F also states the change on its ANNOUNCEMENT day (2026-02-17): its amounts are loose (plain
    statements), never a second change on another date."""
    read = ads_ratio.read_changes(BWAY_ANNOUNCED)
    assert read.changes == ()
    assert sorted(v for v, *_ in read.loose) == [Fraction(1), Fraction(2)]


def test_a_termination_reads_the_date_its_verb_names():
    (t,) = ads_ratio.read_terminations(AZN_ENDED)
    assert t.effective == date(2026, 2, 2)  # never the delisting's January 30
    assert "programme was terminated" in t.sentence


def test_the_deposit_agreement_boilerplate_is_never_a_termination():
    assert ads_ratio.read_terminations(BOILERPLATE) == []
    # an undated termination is no reading either (AZN's "In 2026, the Company terminated its ... programme")
    assert (
        ads_ratio.read_terminations(
            "In 2026, the Company terminated its American Depositary Receipt (“ADR”) programme and directly listed "
            "all of its Ordinary Shares on the New York Stock Exchange."
        )
        == []
    )


def test_an_n_for_m_basis_is_an_unordered_pair():
    exact, pairs = ads_ratio.stated_magnitudes(AZN_BASIS)
    assert exact == set() and pairs == {frozenset({1, 2})}


# --- the annual-cover reading over the real cuts --------------------------------------------------------------


def _fact(name: str, report_date: date = date(2025, 12, 31)):
    text = (_W4 / name).read_text(encoding="utf-8")
    (f,) = extract_annual_shares(
        None,
        text,
        annual_ref=f"https://www.sec.gov/{name}",
        annual_form="20-F",
        report_date=report_date,
        today=TODAY,
        has_f6_filing=True,
    )
    return f


def test_gmab_one_tenth_of_one_share_reads_0_1_never_1():
    """S16: "American Depositary Shares, each representing one-tenth of one ordinary share" — read 1 (known) until W4,
    a cap 10x too small. Now exactly 0.1, no integer, flagged so the steward approves it."""
    f = _fact("GMAB-20f.txt")
    assert (f.ads_ratio_status, f.ads_ratio, f.ads_shares_per_ads) == ("known", None, 0.1)
    assert f.ads_ratio_changes_on is None
    assert "ads-ratio-fraction" in f.flags
    assert any("one-tenth of one ordinary share" in p.excerpt for p in f.located_passages)


def test_lghl_the_dated_change_beats_the_stale_registration_row():
    """S17: the cover's footnote changes the ratio to 32,500 effective 2025-11-26 (on or before the 2025-12-31
    count), while the registration row and the definitions still say one. The stale ones are history (a side of a
    stated change), the change sets the ratio; two older changes (1 -> 50, 50 -> 2,500) are explained too.
    """
    f = _fact("LGHL-20f.txt")
    assert (f.ads_ratio_status, f.ads_ratio, f.ads_shares_per_ads) == ("known", 32500, 32500.0)
    assert f.ads_ratio_changes_on is None
    assert "ads-ratio-changed" in f.flags and "ads-ratio-unread" not in f.flags
    assert "2025-11-26" in f.note
    assert any("thirty two thousand" in p.excerpt for p in f.located_passages)


def test_zepp_still_reads_16_now_from_its_dated_change():
    f = _fact("ZEPP-20f.txt")
    assert (f.ads_ratio_status, f.ads_ratio, f.ads_ratio_changes_on) == ("known", 16, None)
    assert "ads-ratio-changed" in f.flags


def test_azn_the_adr_termination_is_read_and_the_count_waits_for_the_steward():
    """S4: AZN's 20-F lists only ordinary shares on its cover and states the ADR program was terminated on February
    2, 2026. Was ``unread`` (cap withheld forever); now ``terminated`` with that day, no ratio, flagged.
    """
    f = _fact("AZN-20f.txt")
    assert (f.ads_ratio_status, f.ads_ratio, f.ads_shares_per_ads) == ("terminated", None, None)
    assert f.ads_ratio_changes_on == date(2026, 2, 2)
    assert "ads-terminated" in f.flags and "ads-ratio-unread" not in f.flags
    assert f.value == 1_550_907_927  # the ordinary count, unchanged
    assert any("programme was terminated" in p.excerpt for p in f.located_passages)


def test_a_termination_beside_a_listed_ads_is_unread_never_terminated():
    """A termination sentence about an older program while the cover still registers an ADS is a conflict."""
    text = (_FX / "SIMO-20f.txt").read_text(encoding="utf-8") + "\n" + AZN_ENDED + "\n"
    (f,) = extract_annual_shares(
        None,
        text,
        annual_ref="https://www.sec.gov/simo",
        annual_form="20-F",
        report_date=date(2025, 12, 31),
        today=TODAY,
        has_f6_filing=True,
    )
    assert (f.ads_ratio_status, f.ads_ratio_changes_on) == ("unread", None)
    assert "ads-ratio-unread" in f.flags and "still lists an ADS" in f.note


def test_a_6k_count_takes_the_20f_ratio_in_force_on_its_own_date():
    """W3's 6-K count (dated by its period end) takes the 20-F's ADS ratio IN FORCE ON THE 6-K'S DATE: BWAY's 20-F
    states 2 until the change of 2026-03-03, then 1, so a 6-K before the change keeps 2 and the change's date, one after
    it reads 1 from the change."""
    text = (_FX / "BWAY-20f.txt").read_text(encoding="utf-8")
    before = ads_reading_at(text, date(2026, 1, 31), has_f6_filing=True)
    assert (before.status, before.ratio, before.changes_on) == (
        "known",
        Fraction(2),
        date(2026, 3, 3),
    )
    after = ads_reading_at(text, date(2026, 6, 30), has_f6_filing=True)
    assert (after.status, after.ratio, after.changes_on) == ("known", Fraction(1), None)
    assert "ads-ratio-changed" in after.flags
