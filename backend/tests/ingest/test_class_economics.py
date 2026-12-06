"""Which share classes count, read from the filing's own words (steward W1; ``ingest.edgar.class_economics``).

The operator's rule (2026-11-30): a company's share count is the classes that share in the listed company's earnings.
Every case below is a real filing: the 10-Q fixtures in ``tests/fixtures/sec_extractor/inline/`` (cut-down raw
documents; README there) and the annual cover cuts in ``tests/fixtures/sec_extractor/annual/steward-2026-11-30/``
(cleaned text, verbatim; README there). Rule zero: a class the words do not decide gets no weight and the candidate
no value; AUTO needs the weighted count and the company's own EPS share base to agree, and the base to tell the
weighting apart from every other choice of classes.

The new 10-Q fixtures are read through ``extract_facts`` with no companyfacts (``_NO_CF``): this exercises the filing's
own inline cover, which is where the classes are tagged; each filing date is the submissions index's.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from domain.config import DEFAULT_EXTRACTOR_CONFIG
from domain.extraction import ExtractedFact, Tier
from ingest.edgar import class_economics as ce
from ingest.edgar import extract as ex
from ingest.edgar import inline_xbrl as ix
from ingest.edgar.annual_shares import extract_annual_shares
from ingest.edgar.converts import clean_filing_text

_SEC = Path(__file__).resolve().parent.parent / "fixtures" / "sec_extractor"
_INLINE = _SEC / "inline"
_ANNUAL = _SEC / "annual" / "steward-2026-11-30"
_NO_CF: dict = {"facts": {}}

# (cik, accession, primary document, filed, period of report): the cached submissions index of each
FILINGS: dict[str, tuple[int, str, str, str, str]] = {
    "SPIR": (1816017, "0001628280-26-072823", "spir-20260930.htm", "2026-11-10", "2026-09-30"),
    "STDN": (2086716, "0001628280-26-073090", "nucl-20260930.htm", "2026-11-12", "2026-09-30"),
    "RSI": (1793659, "0001793659-26-000053", "rsi-20260930.htm", "2026-10-29", "2026-09-30"),
    "GTBIF": (1795139, "0001193125-26-447252", "gtbif-20260930.htm", "2026-11-04", "2026-09-30"),
    "TRLV": (1754195, "0001754195-26-000089", "tcnnf-20260930.htm", "2026-11-05", "2026-09-30"),
    "CHTR": (1091667, "0001091667-26-000073", "chtr-20260930.htm", "2026-11-06", "2026-09-30"),
    "FTRA": (
        2131853,
        "0001213900-26-115647",
        "ea0310053-10q_future1.htm",
        "2026-11-04",
        "2026-09-30",
    ),
    "SAAQ": (
        2091222,
        "0001213900-26-119711",
        "ea0310959-10q_space.htm",
        "2026-11-13",
        "2026-09-30",
    ),
    "IPFX": (
        2102041,
        "0001213900-26-119683",
        "ea0311752-10q_inflection6.htm",
        "2026-11-13",
        "2026-09-30",
    ),
    "ARXS": (2093536, "0001193125-26-437000", "arxs-20260930.htm", "2026-10-29", "2026-09-30"),
    # the wording review of 2026-12-05 (README)
    "ANIP": (1023024, "0001023024-26-000078", "anip-20260930.htm", "2026-11-05", "2026-09-30"),
    "ARES": (1176948, "0001628280-26-071628", "ares-20260930.htm", "2026-11-06", "2026-09-30"),
    "BCCQ": (
        2128045,
        "0001213900-26-119130",
        "ea0310869-10q_bleichroeder3.htm",
        "2026-11-13",
        "2026-09-30",
    ),
    "GPUS": (896493, "0001214659-26-014565", "hd111226110q.htm", "2026-11-18", "2026-09-30"),
    "VPG": (1487952, "0001437749-26-034772", "vpg20260805_10q.htm", "2026-11-04", "2026-10-03"),
}


def _raw(t: str) -> str:
    return (_INLINE / f"{t}-10q.htm").read_text(encoding="utf-8")


def _url(t: str) -> str:
    cik, acc, doc, _f, _p = FILINGS[t]
    return f"https://www.sec.gov/Archives/edgar/data/{cik}/{acc.replace('-', '')}/{doc}"


def _shares(t: str) -> ExtractedFact:
    _cik, _acc, _doc, filed, period = FILINGS[t]
    raw = _raw(t)
    text = clean_filing_text(raw)
    pe = date.fromisoformat(period)
    facts = ex.extract_facts(
        _NO_CF,
        text,
        text,
        tenq_ref=_url(t),
        tenk_ref=_url(t),
        tenq_date=pe,
        tenk_date=pe,
        tenq_raw=raw,
        tenq_filed=date.fromisoformat(filed),
    )
    return next(f for f in facts if f.fact_type == "shares_outstanding")


# --- the periodic path: every case ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "ticker, tier, value, flags",
    [
        # "Class B common stock has no economic rights": Class A alone, +0.24% from the EPS base, and the base picks
        # it out (the raw sum is 3.2% off): applied. The steward's verified value.
        ("SPIR", Tier.AUTO, 39_261_216, []),
        # a SPAC's per-class EPS facts list the shares twice (S7): counted once, the base agrees exactly
        ("FTRA", Tier.AUTO, 28_750_000, []),
        # Class A and B "share equally", but each such sentence carries "Subject to the preferential rights", "after
        # payment of all debts" or "does not change": the broad equal guard leaves both undecided (it offered the raw
        # 157,830,205 as FLAG, eps-base-disagrees)
        ("STDN", Tier.FLAG, None, ["dual-class", "class-economics-unread"]),
        # Class V outside earnings by the words, but Class A (114.9M) and Class V (115.7M) are each within 2% of the
        # 115.7M base: the base cannot confirm which class is in
        ("RSI", Tier.FLAG, 114_931_862, ["dual-class", "class-weight-unconfirmed"]),
        # multiple and super voting shares "exchangeable for 100 Subordinate Voting Shares" (S9): x100, never AUTO
        ("GTBIF", Tier.FLAG, 219_310_022, ["dual-class", "class-weighted"]),
        # Class B "convertible to Class A shares on a 100:1 basis" (the cover's own words)
        ("TRLV", Tier.FLAG, 192_813_955, ["dual-class", "class-weighted"]),
        # Class A, B and C "are identical except with respect to certain voting, transfer and conversion rights", but
        # the document's run-on contents header ("Page No.") is in the same sentence: the broad equal guard leaves the
        # classes undecided (it offered 114,454,222 as FLAG, eps-base-disagrees)
        ("CHTR", Tier.FLAG, None, ["dual-class", "class-economics-unread"]),
        # class C special stock "not entitled to receive dividends or to participate in the distribution of the
        # Company's assets upon liquidation": x0, though it is exchangeable one for one (its 10,864 was counted)
        (
            "ANIP",
            Tier.FLAG,
            22_718_931,
            ["dual-class", "class-zero-by-denial", "eps-base-disagrees"],
        ),
        # "The Class B common stock and Class C common stock are non-economic": both x0; the non-voting stock "has the
        # same economic rights as the Class A common stock". No EPS share base is tagged: never AUTO
        ("ARES", Tier.FLAG, 227_627_941, ["dual-class"]),
        # the classes weighted 1 only by "convertible ... on a one-for-one basis": as converted, never AUTO
        ("GPUS", Tier.FLAG, 260_555_388, ["dual-class", "class-weighted", "eps-base-disagrees"]),
        # its "except as described below, are identical" sentence is not read; the per-class basic EPS ($0.36 for
        # each class) is the weight-1 evidence, as for any filer
        ("BCCQ", Tier.FLAG, 46_000_000, ["dual-class", "eps-base-disagrees"]),
    ],
)
def test_the_periodic_candidate_weighs_each_class_by_the_filings_words(ticker, tier, value, flags):
    sh = _shares(ticker)
    assert (sh.tier, sh.value, sh.flags) == (tier, value, flags)
    assert "class-outside-eps" not in sh.flags
    assert any(p.kind == "class-economics" for p in sh.located_passages)


def test_spir_names_the_sentence_and_the_raw_sum():
    sh = _shares("SPIR")
    assert "Common Class B 1,169,753 x0" in sh.note
    assert "Class B common stock has no economic rights" in sh.note
    assert (
        "Common Class A 39,261,216 x1 (the only class the filing does not place outside earnings)"
        in sh.note
    )
    assert "The raw sum of the classes, 40,430,969, is not offered." in sh.note
    assert "applied automatically" in sh.note
    (p,) = [p for p in sh.located_passages if p.kind == "class-economics"]
    assert "Class B common stock has no economic rights" in p.excerpt and p.source_ref == _url(
        "SPIR"
    )


def test_gtbif_quotes_the_conversion_and_offers_the_as_converted_count():
    """The steward's correction (2026-11-30): 198,084,922 + 25,561 x 100 + 186,690 x 100 = 219,310,022; the EPS base
    218,624,002 agrees (0.31%), but a ratio is never AUTO in W1."""
    sh = _shares("GTBIF")
    assert "Multiple Converted Voting Shares 25,561 x100" in sh.note
    assert "Super Voting Shares 186,690 x100" in sh.note
    assert "exchangeable for 100 Subordinate Voting Shares" in sh.note
    assert "The raw sum of the classes, 198,297,173, is not offered." in sh.note


def test_rsi_says_why_the_base_cannot_confirm():
    sh = _shares("RSI")
    assert "but so is another choice of classes" in sh.note
    assert "does not participate in the Company’s earnings" in sh.note


def test_ftra_counts_the_spac_per_class_eps_once():
    """S7: FTRA's EPS share base is tagged under redemption-status members AND class members (57.5M summed). The
    tags pair exactly, so each is counted once (28.75M), and the per-class basic EPS ($0.07 each) is the weight-1
    evidence."""
    raw = _raw("FTRA")
    cfg = DEFAULT_EXTRACTOR_CONFIG
    eps = ix.eps_share_base(
        raw, date(2026, 9, 30), cfg.quarterly_span_min_days, cfg.pace_ytd_max_days
    )
    assert eps is not None and eps.figure == 28_750_000
    assert sorted(v for _, v in eps.doubled) == [5_750_000, 23_000_000]
    sh = _shares("FTRA")
    assert "the same for every class" in sh.note
    assert "The per-class facts list the same shares twice" in sh.note


def test_tem_is_undecided_by_its_no_allocation_sentence_and_its_unscaled_base_is_never_a_class_outside():
    """S8: TEM's EPS share base is tagged 181,311 (thousands, no ``scale``), never read as a class outside earnings.
    The broad equal guard: "share equally in distributed and undistributed earnings; therefore, no allocation to
    participating securities" carries "no", so the classes are undecided and no value is offered (it was FLAG
    182,401,637 with ``eps-base-unscaled``). The raw sum over 1,000 is still named as a hint."""
    from tests.ingest.test_extract_auto_cases import _shares as auto_shares

    sh = auto_shares("TEM")
    assert (sh.tier, sh.value, sh.flags) == (
        Tier.FLAG,
        None,
        ["dual-class", "class-economics-unread"],
    )
    assert "class-outside-eps" not in sh.flags
    assert (
        "the EPS share base 181,311 is the raw sum of the classes, 182,401,637, over 1,000"
        in sh.note
    )


def test_another_entitys_class_never_decides_the_registrants():
    """IPFX (a SPAC): "the paired non-economic voting shares of Class B-1 common stock of New Quantum Space" describes
    the company after its combination. "Class B-1" is not the cover's Class B, and a class "of New ..." is another
    entity's: its founder Class B is not weighted 0 (it was, offering Class A alone). The 10-Q states no class's
    economics of its own, so no value; the raw sum 33,733,333 (the steward's count) is in the note.
    """
    sh = _shares("IPFX")
    assert (sh.tier, sh.value, sh.flags) == (
        Tier.FLAG,
        None,
        ["dual-class", "class-economics-unread"],
    )
    assert " x0 " not in sh.note
    assert "raw sum of the classes 33,733,333, not offered" in sh.note


def test_a_one_share_class_whose_terms_are_stated_is_never_a_token():
    """ARXS: Class A and B "are identical, except with respect to voting" (each at 1), but its single convertible
    share "is entitled to receive dividends, if any, on an as-converted basis" (into 1.25% of the fully diluted
    shares): its terms are stated and give no weight, so it is not left out as a token (that offered 430,721,882)
    and not counted at 1 either: no value, its sentence quoted."""
    sh = _shares("ARXS")
    assert (sh.tier, sh.value, sh.flags) == (
        Tier.FLAG,
        None,
        ["dual-class", "class-economics-unread"],
    )
    assert (
        "Convertible Common Stock 1: its terms are stated without a weight that can be read"
        in sh.note
    )
    assert "on an as-converted basis" in sh.note
    # the broad equal guard: its equal sentence says "distributions upon liquidation", so Class A is undecided too
    # (it read "Common Class A 90,045,099 x1"); the sentence is quoted
    assert (
        "Common Class A 90,045,099: its terms are stated without a weight that can be read"
        in sh.note
    )
    assert any(
        p.kind == "class-economics" and "distributions upon liquidation" in p.excerpt
        for p in sh.located_passages
    )


# --- the wording review (2026-12-05) -------------------------------------------------------------------------------


def test_saaq_founder_shares_identical_except_as_described_below_are_not_read_equal():
    """SAAQ's "The Founder Shares ... except as described below, are identical to the Class A ordinary shares ...,
    except that ... (iii) ... waive their redemption rights": the exceptions it defers to include economic ones, so the
    sentence weighs nothing (it was read as equal: AUTO 31,311,667). The per-class EPS gives no weight either.
    """
    sh = _shares("SAAQ")
    assert (sh.tier, sh.value, sh.flags) == (
        Tier.FLAG,
        None,
        ["dual-class", "class-economics-unread"],
    )
    assert "raw sum of the classes 31,311,667, not offered" in sh.note


def test_anip_quotes_the_liquidation_sentence_and_drops_the_exchangeable_class():
    sh = _shares("ANIP")
    assert "Class C Special Stock 10,864 x0" in sh.note
    assert "not entitled to receive dividends or to participate in the distribution" in sh.note
    assert "The raw sum of the classes, 22,729,795, is not offered." in sh.note


def test_ares_reads_a_joined_run_before_non_economic_and_never_a_series_preferred_as_a_class():
    """ARES: both classes before "are non-economic" are its subject; the cover's "6.75% Series B mandatory convertible
    preferred stock" is not Class B (it was quoted as Class B's terms, leaving the candidate without a value).
    """
    sh = _shares("ARES")
    assert "Common Class B 1,000 x0" in sh.note and "Common Class C 102,689,992 x0" in sh.note
    assert "are non-economic" in sh.note
    assert "Nonvoting Common Stock 3,489,911 x1" in sh.note
    assert "Series B mandatory convertible preferred" not in sh.note
    assert "The raw sum of the classes, 330,318,933, is not offered." in sh.note


def test_gpus_conversion_alone_is_class_weighted():
    sh = _shares("GPUS")
    assert "on a one-for-one basis" in sh.note
    assert "Common Class B 24,541,961 x1" in sh.note


def test_vpg_eps_base_in_thousands_is_named_as_a_scale_not_a_sliver():
    """VPG tags its EPS share base as 13,320 beside a cover of 13,320,430: a base printed in thousands, not a base
    nearest Class B (the hint said so). No sentence states the classes' economics: no value, as before.
    """
    sh = _shares("VPG")
    assert (sh.tier, sh.value, sh.flags) == (
        Tier.FLAG,
        None,
        ["dual-class", "class-economics-unread"],
    )
    assert "an EPS base printed in thousands, not a class outside earnings" in sh.note
    assert "is nearer part of the cover" not in sh.note


# --- the weighting itself: real sentences, direct inputs ----------------------------------------------------------


def _w(text: str, *classes: ce.ShareClass, **kw) -> ce.Weighting:
    return ce.weigh(classes, text, **kw)


A = ce.ShareClass("Class A", 39_261_216, letter="A")
B = ce.ShareClass("Class B", 1_169_753, letter="B")
SPIR_ZERO = (
    "Class B common stock has no economic rights, and therefore, has been excluded from the computation of basic "
    "and diluted net loss per share."
)


def test_with_no_words_no_class_is_weighted():
    """Rule zero: a class whose economics the text does not state is never weighted 1 by default."""
    w = _w("", A, B)
    assert w.figure is None
    assert [c.how for c in w.classes] == ["unread", "unread"]
    assert "raw sum of the classes 40,430,969, not offered" in ce.describe(w)


def test_a_class_stated_outside_earnings_that_has_its_own_eps_count_is_a_conflict():
    """Direct-input contract: SPIR's zero sentence beside a per-class EPS share count for Class B (``eps_classes``)
    disagree, so nothing is offered."""
    w = _w(SPIR_ZERO, A, B, eps_classes=frozenset({1}))
    assert w.figure is None and w.conflict
    assert [c.how for c in w.classes] == ["only", "conflict"]


def test_a_class_named_with_units_is_not_the_stock_class():
    """GLXY's 10-Q: "The GDH LP Class A Units and GDH LP Class B Units ranked pari passu to all distributions from GDH
    LP." Units of the operating partnership are not the listed company's stock: no relation is read.
    """
    s = "The GDH LP Class A Units and GDH LP Class B Units ranked pari passu to all distributions from GDH LP."
    assert [c.how for c in _w(s, A, B).classes] == ["unread", "unread"]


def test_a_token_class_with_no_stated_economics_is_left_out_and_named():
    """Operator default (2026-11-30): CHTR's cover counts (114,454,220 Class A, 1 Class B, 1 Class C) with no words
    for the two single shares (a direct input: the text is only the Class A sentence) -> Class A alone, the tokens
    named. At most ``token_class_max_shares`` and under ``token_class_max_fraction`` of the weighted total.
    """
    a = ce.ShareClass("Common Class A", 114_454_220, letter="A")
    b = ce.ShareClass("Common Class B", 1, letter="B")
    c = ce.ShareClass("Common Class C", 1, letter="C")
    w = _w("", a, b, c)
    assert w.figure == 114_454_220
    assert [x.how for x in w.classes] == ["only", "token", "token"]
    assert "left out (a token class whose economics the filing does not state)" in ce.describe(w)


def test_a_fraction_of_the_economic_rights_is_applied():
    """SES S.A.'s 20-F: "Each B-share has 40% of the economic rights of an A-share." """
    a = ce.ShareClass("Class A shares", 371_457_600, letter="A")
    b = ce.ShareClass("Class B shares", 185_728_800, letter="B")
    w = _w("Each B-share has 40% of the economic rights of an A-share.", a, b)
    assert [x.weight for x in w.classes] == [1.0, 0.4]
    assert w.figure == 445_749_120 and w.ratio


def test_n_shares_converting_into_one_is_a_fraction():
    """Sportradar's 20-F: "Each ten shares of Class B ordinary shares are convertible at any time at the option of the
    holder into one share of Class A ordinary shares." One Class B share is a tenth of a Class A share.
    """
    s = (
        "Each ten shares of Class B ordinary shares are convertible at any time at the option of the holder into one "
        "share of Class A ordinary shares."
    )
    a = ce.ShareClass("Class A ordinary shares", 221_390_294, letter="A")
    b = ce.ShareClass("Class B ordinary shares", 903_670_701, letter="B")
    assert [x.weight for x in _w(s, a, b).classes] == [1.0, 0.1]


BIG_B = ce.ShareClass("Class B", 11_500_000, letter="B")
BIG_C = ce.ShareClass("Class C", 102_689_992, letter="C")


@pytest.mark.parametrize(
    "sentence",
    [
        # ANIP's 10-Q
        "Holders of class C special stock are not entitled to receive dividends or to participate in the "
        "distribution of the Company's assets upon liquidation, dissolution, or winding-up the Company.",
        # AGMH's 20-F, Item 10
        "Subject to our second amended and restated memorandum and articles of association, shareholder(s) of Class "
        "C Ordinary Share shall not (a) receive the right to any dividend paid by the Company; and (b) receive the "
        "right to any distribution of the surplus assets of the Company on its liquidation.",
        # a second negative on the liquidation right
        "Holders of class C common stock are not entitled to dividends and are not entitled to any distribution "
        "upon liquidation.",
    ],
)
def test_no_dividend_and_no_liquidation_share_in_one_sentence_is_zero(sentence):
    w = _w(sentence, A, BIG_C)
    assert [(c.weight, c.how) for c in w.classes] == [(1.0, "only"), (0.0, "none")]


@pytest.mark.parametrize(
    "sentence",
    [
        "Holders of Class B common stock are not entitled to receive dividends.",
        # a condition on the dividend, and a share on liquidation: not a zero
        "Holders of Class B common stock are not entitled to receive dividends unless declared on the Class A "
        "common stock, and upon liquidation share in the assets.",
        # the liquidation right is granted, not denied (the review of 2026-12-05): the class has economics
        "Holders of Class B common stock are not entitled to dividends and participate equally with holders of "
        "Class A common stock in the distribution of assets upon liquidation.",
        "Holders of Class B common stock are not entitled to receive dividends but are entitled to share ratably in "
        "liquidation.",
        # a grant after the liquidation words (the second review): the liquidation right is not inside the denial
        "Holders of Class B common stock are not entitled to receive dividends; upon liquidation, holders of Class B "
        "common stock receive the same per share amount as holders of Class A common stock.",
        "The Class B common stock shall not receive any dividends, and upon any liquidation, dissolution or winding "
        "up the holders of Class B and Class A common stock receive identical distributions per share.",
        "The Class B common stock is not entitled to dividends, and in a liquidation the Class B common stock "
        "participates with the Class A common stock on a share-for-share basis.",
        # a carve-out after the denial (the third review): the class keeps some economics
        "Holders of Class B common stock are not entitled to dividends or distributions other than upon "
        "liquidation.",
        "Holders of Class B common stock are not entitled to dividends or distributions except upon liquidation.",
        "Holders of Class B common stock are not entitled to dividends or distributions prior to a liquidation.",
        "Holders of Class B common stock are not entitled to receive dividends or any distributions unless and "
        "until a liquidation event occurs.",
        "Holders of Class B common stock are not entitled to dividends or distributions other than their pro rata "
        "share of assets upon dissolution.",
        "Holders of Class B common stock are not entitled to dividends or distributions and upon liquidation share "
        "ratably with holders of Class A common stock.",
        "Holders of Class B common stock are not entitled to dividends or distributions, provided that upon "
        "liquidation they receive the same amount per share as Class A common stock.",
        # no preference on liquidation is not no share in it
        "Holders of Class B common stock are not entitled to dividends or liquidation preferences.",
        "Holders of Class B common stock have no right to dividends and no right to participate in any liquidation "
        "other than pro rata with the Class A common stock.",
        "Holders of Class B common stock shall not (a) receive any dividend in excess of that paid on Class A; and "
        "(b) receive any amount on liquidation in excess of that paid on Class A common stock.",
    ],
)
def test_a_dividend_denial_without_liquidation_is_never_zero(sentence):
    """Undecided: neither 0 nor 1 (a dividend denial is never read as equal either)."""
    assert [c.how for c in _w(sentence, A, BIG_B).classes] == ["unread", "unread"]


def test_a_joined_run_of_classes_before_a_zero_predicate_is_each_its_subject():
    """ARES's 10-Q; two classes NOT joined before a zero statement (QNT's) are still not read as zero."""
    ares = (
        "The Class B common stock and Class C common stock are non-economic and holders are not entitled to "
        "dividends from the Company or to receive any assets of the Company in the event of any dissolution, "
        "liquidation or winding up of the Company."
    )
    assert [c.how for c in _w(ares, A, BIG_B, BIG_C).classes] == ["only", "none", "none"]
    qnt = (
        "Each share of Class B common stock is exchangeable for one share of Class A common stock and has no "
        "economic rights."
    )
    assert [c.how for c in _w(qnt, A, BIG_B).zero] == []


def test_a_series_of_preferred_stock_is_never_the_cover_class():
    s = (
        "Class A common stock, par value $0.01 per share ARES New York Stock Exchange 6.75% Series B mandatory "
        "convertible preferred stock, par value $0.01 per share ARES.PRB New York Stock Exchange."
    )
    assert [(c.how, c.evidence) for c in _w(s, A, BIG_B).classes] == [
        ("unread", ()),
        ("unread", ()),
    ]


def test_equal_rights_to_dividends_and_distributions_when_declared_is_undecided():
    """FHI's 10-K (0001056288-26-000007): "when declared" is a carve-out word, so the broad guard leaves the classes
    undecided (it read equal); the same sentence without it still reads equal."""
    s = (
        "The Class A common stock and Class B common stock of Federated Hermes have equal rights to dividends and "
        "distributions, when declared, whether in cash or stock."
    )
    assert [(c.weight, c.how) for c in _w(s, A, BIG_B).classes] == [
        (None, "unread"),
        (None, "unread"),
    ]
    plain = s.replace(", when declared,", ",")
    assert [(c.weight, c.how) for c in _w(plain, A, BIG_B).classes] == [
        (1.0, "equal"),
        (1.0, "equal"),
    ]


def test_identical_except_as_described_below_is_never_read_equal():
    """BCCQ's sentence defers its exceptions and the ones it names include economic ones (redemption rights): not read.
    The broad guard: one whose only named exception is voting is undecided too, for its "except as described below"
    (it read equal), and so is "Except as otherwise required by law" (no whole-phrase exemption for it).
    """
    bccq = (
        "The founder shares are designated as Class B ordinary shares and, except as described below, are identical "
        "to the Class A ordinary shares included in the Units being sold in the Initial Public Offering, and holders "
        "of founder shares have the same shareholder rights as public shareholders, except that (i) the founder "
        "shares are subject to certain transfer restrictions, as described in more detail below, (ii) the founder "
        "shares are entitled to registration rights; (iii) the Sponsor and the Company's officers and directors "
        "have entered into a letter agreement, pursuant to which they have agreed to (A) waive their redemption "
        "rights with respect to their founder shares."
    )
    assert [c.how for c in _w(bccq, A, BIG_B).classes] == ["unread", "unread"]
    assert [c.how for c in _w(bccq.split(", and holders")[0] + ".", A, BIG_B).classes] == [
        "unread",
        "unread",
    ]
    voting = (
        "The Class B ordinary shares, except as described below, are identical to the Class A ordinary shares, "
        "except with respect to voting."
    )
    assert [c.how for c in _w(voting, A, BIG_B).classes] == ["unread", "unread"]
    # without the deferral, the voting-only exception stands
    assert [
        c.how for c in _w(voting.replace(", except as described below,", ""), A, BIG_B).classes
    ] == [
        "equal",
        "equal",
    ]
    # legal boilerplate carries "except": undecided
    law = (
        "Except as otherwise required by law, the Class A common stock and Class B common stock share equally in "
        "dividends and liquidation."
    )
    assert [c.how for c in _w(law, A, BIG_B).classes] == ["unread", "unread"]


def test_a_weight_resting_only_on_a_one_for_one_conversion_is_class_weighted_never_auto():
    """GPUS: "The Class B common stock is convertible at any time into Class A common stock on a one-for-one basis":
    each class at 1 as converted, so the candidate carries ``class-weighted`` and ``_multi_class`` never applies it
    (AUTO needs the flags to be ``dual-class`` alone). A conversion beside an equal sentence stays equal (AMRC, AUTO
    from its 10-K, below)."""
    gpus = (
        "The Class B common stock is convertible at any time into Class A common stock on a one-for-one basis at the "
        "option of the holder of the Class B common stock."
    )
    w = _w(gpus, A, BIG_B)
    assert [(c.weight, c.how) for c in w.classes] == [(1.0, "ratio"), (1.0, "ratio")]
    assert w.ratio and ex._economics_flags(w) == ["class-weighted"]
    equal = (
        "Class A common stock and Class B common stock share equally in dividends and liquidation. "
        + gpus
    )
    w = _w(equal, A, BIG_B)
    assert [c.how for c in w.classes] == ["equal", "equal"] and ex._economics_flags(w) == []


# --- the annual cover path ------------------------------------------------------------------------------------------


def _annual(t: str, form: str = "20-F", notes: bool = False, report: date = date(2025, 12, 31)):
    suffix = "40f" if form == "40-F" else "20f"
    text = (_ANNUAL / f"{t}-{suffix}.txt").read_text(encoding="utf-8")
    nt = (_ANNUAL / f"{t}-{suffix}-notes.txt").read_text(encoding="utf-8") if notes else None
    (f,) = extract_annual_shares(
        None,
        text,
        annual_ref=f"https://sec.gov/{t}",
        annual_form=form,
        report_date=report,
        today=date(2026, 11, 30),
        notes_text=nt,
        notes_ref=f"https://sec.gov/{t}-notes" if notes else None,
    )
    assert f.tier is Tier.FLAG and f.source == "annual-cover"  # never AUTO on this path
    return f


@pytest.mark.parametrize(
    "ticker, value, extra",
    [
        # LAES: 191,525,129 Ordinary Shares + 1,499,800 Class F Shares, each F "five times greater than any amount
        # paid ... against each Ordinary Share" (it was the first class alone). Its 6-K count is W3's.
        # W3: its cover prints no date beside the counts and no statement agrees here, so "count-undated"
        ("LAES", 199_024_129, ["class-weighted", "cover-unconfirmed", "count-undated"]),
        # GRFS: Class A + Class B ("share pari passu"), but its liquidation sentence opens "Upon our winding-up" and
        # runs "after the payment of our debts": the broad equal guard leaves both undecided (it offered 687,554,908)
        ("GRFS", None, ["class-economics-unread", "cover-unconfirmed"]),
        # XNDU: Class A multiple + Class B subordinate voting shares "have the same rights and privileges except" votes,
        # but the cut runs on from the cover's "Yes ☐ No ☒" and its rank sentence carries "without": undecided (it
        # offered 298,511,364)
        ("XNDU", None, ["class-economics-unread", "cover-unconfirmed"]),
        # SGBAF: 371,457,600 A + 185,728,800 B x 0.4
        ("SGBAF", 445_749_120, ["class-weighted", "cover-unconfirmed"]),
        # SRAD: ten B convert into one A (weighted 311,757,364.1); the cover says it is "inclusive of ... treasury",
        # so no value is offered (W2)
        ("SRAD", None, ["class-weighted", "cover-unconfirmed", "cover-includes-nonoutstanding"]),
        # TIGR: each Class B "is convertible into one Class A ordinary share", "subject to certain conditions", while
        # Class A "are not convertible": the broad equal guard leaves both undecided (it offered 2,845,490,043)
        ("TIGR", None, ["class-economics-unread", "cover-unconfirmed"]),
    ],
)
def test_the_annual_cover_weighs_its_printed_classes(ticker, value, extra):
    f = _annual(ticker)
    assert f.value == value
    assert f.flags == ["annual-cover", "stale-cover", "multi-value-cover", *extra]
    assert any(p.kind == "class-economics" for p in f.located_passages)


def test_srad_is_still_weighed_though_its_cover_offers_no_value():
    """W2 withholds SRAD's value for its treasury wording; the weighing is still shown for the steward."""
    f = _annual("SRAD")
    assert f.value is None
    assert "Weighted count 311,757,364" in f.note
    assert '"inclusive of Class A and Class B shares held in treasury"' in f.note


@pytest.mark.parametrize(
    "ticker, total, parts",
    [
        # "156,145,167 ordinary shares outstanding ... being the sum of 129,146,306 Class B ordinary shares ... and
        # 26,998,861 Class A ordinary shares" (offered 312,290,334 before)
        ("HSAI", 156_145_167, "129,146,306"),
        # "16,874,089 ordinary shares issued and outstanding ... being the sum of 15,293,117 Class A Ordinary Shares,
        # 1,580,972 Class B Ordinary Shares, and 17,352,363 Warrants" (the warrants never a class)
        ("PRE", 16_874_089, "15,293,117"),
        # "166,613,948 ordinary shares issued and outstanding, being the sum of (i) 31,613,948 Class A ordinary shares
        # and (ii) 135,000,000 Class B ordinary shares": the steward's approved count
        ("FUFU", 166_613_948, "31,613,948"),
    ],
)
def test_a_printed_total_is_never_added_to_its_own_parts(ticker, total, parts):
    """A printed count equal, exactly, to the sum of the others is their total: the parts are weighed, the total kept
    beside them as a check. The broad equal guard: each cut's equal sentence shares its window with "are not
    convertible" or "except for voting and conversion rights" and a sentence naming dividends, so the parts are
    undecided and no value is offered (each offered its total before); the raw sum is still the total, not double.
    """
    f = _annual(ticker)
    assert f.value is None
    # W2: these text cuts carry no inline XBRL, so no statement confirms the cover
    assert f.flags == [
        "annual-cover",
        "stale-cover",
        "multi-value-cover",
        "class-economics-unread",
        "cover-unconfirmed",
    ]
    assert parts in f.note
    assert f"raw sum of the classes {total:,.0f}, not offered" in f.note
    assert f"their total, ordinary shares {total:,.0f}, not added again" in f.note


def test_glas_reads_its_class_terms_from_the_40f_financial_statements():
    """GLAS's 40-F cover document states no class's economics; its financial-statements exhibit says "Multiple Voting
    Shares are not entitled to dividends and are not convertible": the subordinate, restricted and limited voting
    shares alone, the sentence cited at the exhibit."""
    without = _annual("GLAS", "40-F")
    assert without.value is None and "class-economics-unread" in without.flags
    f = _annual("GLAS", "40-F", notes=True)
    assert f.value == 75_282_908
    assert f.flags == ["annual-cover", "stale-cover", "multi-value-cover", "cover-unconfirmed"]
    assert any(
        p.kind == "class-economics" and p.source_ref == "https://sec.gov/GLAS-notes"
        for p in f.located_passages
    )


def test_agmh_class_b_is_left_out_by_its_item_10_words_and_not_flagged_off_the_cover():
    """AGMH's 20-F (0001185185-26-003323; ``steward-w2/AGMH-20f-shares.htm``): Class B "shall not (a) receive the
    right to any dividend ...; and (b) receive the right to any distribution of the surplus assets": Class A alone.
    The statements' Class B is the class the weighing left out, never ``statement-class-not-on-cover``.
    """
    raw = (_SEC / "annual" / "steward-w2" / "AGMH-20f-shares.htm").read_text(encoding="utf-8")
    (f,) = extract_annual_shares(
        None,
        clean_filing_text(raw),
        annual_ref="https://sec.gov/AGMH",
        annual_form="20-F",
        report_date=date(2025, 12, 31),
        today=date(2026, 11, 30),
        raw=raw,
    )
    assert f.value == 2_547_191
    # its 0 rests on a dividend-and-liquidation denial: offered with the sentence, never applied by the machine
    assert f.flags == [
        "annual-cover",
        "stale-cover",
        "multi-value-cover",
        "class-zero-by-denial",
        "statements-agree",
    ]
    assert "class B ordinary shares 1,200,000 x0" in f.note
    assert "shall not (a) receive the right to any dividend paid by the Company" in f.note
    assert (
        "Not compared, being outside the count by the weighing: Common Class B 1,200,000." in f.note
    )


# --- the newest 10-K as a second source of class terms (the live wrapper) ------------------------------------------

AMRC_Q = ("10-Q", "0001628280-26-072337", "amrc-20260930.htm", "2026-11-09", "2026-09-30")
AMRC_K = ("10-K", "0001628280-26-013574", "amrc_20251231x10-k.htm", "2026-03-03", "2025-12-31")
DELL_Q = ("10-Q", "0001571996-26-000046", "dell-20260731.htm", "2026-09-08", "2026-07-31")
DELL_K = ("10-K", "0001571996-26-000008", "dell-20260130.htm", "2026-03-16", "2026-01-30")


FHI_Q = ("10-Q", "0001056288-26-000030", "fhi-20260930.htm", "2026-10-30", "2026-09-30")
FHI_K = ("10-K", "0001056288-26-000007", "fhi-20251231.htm", "2026-02-27", "2025-12-31")


def _live(ticker: str, cik: int, q: tuple, k: tuple, k_fixture: str | None, cf: dict | None = None):
    """``extract_for_security`` (values only, as background extraction runs it) over the cached submissions rows of
    the 10-Q and the 10-K, the 10-Q fixture and, when given, the 10-K cut; returns (shares, documents read). ``cf``:
    the companyfacts served (default: the ticker's fixture).
    """
    from tests.ingest.test_extract_auto_cases import _cf, _Client

    docs = {
        f"forms/{q[1]}/{q[2]}": (
            _raw(ticker)
            if ticker in FILINGS
            else (_INLINE / f"{ticker}-10q.htm").read_text(encoding="utf-8")
        )
    }
    if k_fixture:
        docs[f"forms/{k[1]}/{k[2]}"] = (_INLINE / k_fixture).read_text(encoding="utf-8")
    client = _Client(_cf("inline", ticker) if cf is None else cf, [q, k], docs)
    facts = ex.extract_for_security(client, cik, values_only=True)  # type: ignore[arg-type]
    return next(f for f in facts if f.fact_type == "shares_outstanding"), client.read


def test_a_10q_silent_on_class_terms_reads_them_from_the_newest_10k():
    """AMRC's 10-Q states no class's economics; its 10-K (0001628280-26-013574) does. One more document is read, the
    weights come from its sentences (cited at the 10-K's URL, named in the note), and the EPS share base confirms the
    sum: applied, as before W1."""
    sh, read = _live("AMRC", 1488139, AMRC_Q, AMRC_K, "AMRC-10k-classes.htm")
    assert (sh.tier, sh.value, sh.flags) == (Tier.AUTO, 53_111_375, [])
    assert read == [f"forms/{AMRC_Q[1]}/{AMRC_Q[2]}", f"forms/{AMRC_K[1]}/{AMRC_K[2]}"]
    assert "newest annual report (10-K 0001628280-26-013574)" in sh.note
    k_url = (
        "https://www.sec.gov/Archives/edgar/data/1488139/000162828026013574/amrc_20251231x10-k.htm"
    )
    assert any(p.kind == "class-economics" and p.source_ref == k_url for p in sh.located_passages)


def test_a_10q_that_states_its_class_terms_reads_no_10k():
    """DELL's 10-Q says its classes "share equally in dividends declared or accumulated and have equal participation
    rights in undistributed earnings": applied from the 10-Q alone, its 10-K never read (the fallback costs a document
    only when the current filing is silent)."""
    sh, read = _live("DELL", 1571996, DELL_Q, DELL_K, None)
    assert (sh.tier, sh.value, sh.flags) == (Tier.AUTO, 635_812_750, [])
    assert read == [f"forms/{DELL_Q[1]}/{DELL_Q[2]}"]
    assert "newest annual report" not in sh.note


def test_fhi_quotes_its_10ks_equal_sentence_but_leaves_the_classes_undecided():
    """FHI's 10-Q states no class's economics; its 10-K says "The Class A common stock and Class B common stock of
    Federated Hermes have equal rights to dividends and distributions, when declared": "when" is a carve-out word, so
    the broad equal guard leaves both undecided and no value is offered (it was FLAG 73,930,682, eps-base-disagrees).
    The sentence the guard held back is still quoted, cited at the 10-K."""
    sh, read = _live("FHI", 1056288, FHI_Q, FHI_K, "FHI-10k-classes.htm", cf=_NO_CF)
    assert (sh.tier, sh.value, sh.flags) == (
        Tier.FLAG,
        None,
        ["dual-class", "class-economics-unread"],
    )
    assert read == [f"forms/{FHI_Q[1]}/{FHI_Q[2]}", f"forms/{FHI_K[1]}/{FHI_K[2]}"]
    assert "have equal rights to dividends and distributions, when declared" in sh.note
    assert "newest annual report (10-K 0001056288-26-000007)" in sh.note
    assert any(p.kind == "class-economics" for p in sh.located_passages)


def test_aggregate_holding_conversion_is_not_read_as_a_per_share_ratio():
    """MBIO: "COH owns 845,385 shares of our Class A common stock, which are convertible into 1,127 shares of Common
    Stock" describes a block of shares, never a 1 -> 1,127 per-share ratio (which jumped MBIO to 959M).
    """
    a = ce.ShareClass("Common Class A", 845_385, letter="A")
    common = ce.ShareClass("Common Stock", 6_738_693, generic=True)
    text = (
        "As of March 2026, COH owns 845,385 shares of our Class A common stock, "
        "which are convertible into 1,127 shares of Common Stock."
    )
    w = _w(text, a, common)
    assert w.figure is None
    assert "Enter the count with Fix…" in ce.describe(w)


def test_zero_basic_eps_across_classes_is_not_equal_weight_evidence():
    """$0.00 basic EPS across all classes (a breakeven / pre-revenue quarter) does not prove 1:1 economic parity."""
    raw = (
        '<xbrli:context id="c_a"><xbrli:entity><xbrli:identifier>1</xbrli:identifier>'
        "<xbrli:segment><xbrldi:explicitMember dimension='us-gaap:StatementClassOfStockAxis'>"
        "us-gaap:CommonClassAMember</xbrldi:explicitMember></xbrli:segment></xbrli:entity>"
        "<xbrli:period><xbrli:startDate>2026-07-01</xbrli:startDate><xbrli:endDate>2026-09-30</xbrli:endDate>"
        "</xbrli:period></xbrli:context>"
        '<xbrli:context id="c_b"><xbrli:entity><xbrli:identifier>1</xbrli:identifier>'
        "<xbrli:segment><xbrldi:explicitMember dimension='us-gaap:StatementClassOfStockAxis'>"
        "us-gaap:CommonClassBMember</xbrldi:explicitMember></xbrli:segment></xbrli:entity>"
        "<xbrli:period><xbrli:startDate>2026-07-01</xbrli:startDate><xbrli:endDate>2026-09-30</xbrli:endDate>"
        "</xbrli:period></xbrli:context>"
        '<ix:nonFraction name="us-gaap:EarningsPerShareBasic" contextRef="c_a">0.00</ix:nonFraction>'
        '<ix:nonFraction name="us-gaap:EarningsPerShareBasic" contextRef="c_b">0.00</ix:nonFraction>'
    )
    cover = ix.CoverReading(
        asof=date(2026, 10, 30),
        counted=(
            ix.CoverCount("us-gaap:CommonClassAMember", 10_000_000, "10,000,000", 0),
            ix.CoverCount("us-gaap:CommonClassBMember", 5_000_000, "5,000,000", 10),
        ),
        figure=15_000_000,
        instants=(date(2026, 10, 30),),
    )
    eps = ix.EpsBase(date(2026, 7, 1), date(2026, 9, 30), 15_000_000)
    assert ex._eps_equal(cover, eps, raw, ix.read_contexts(raw)) is None


def _anip_shaped(sentence: str) -> ExtractedFact:
    """Direct inputs: a two-class cover (20,000,000 Class A, 5,000,000 Class C) whose EPS share base (20,100,000)
    agrees with Class A alone and with no other choice of classes, weighed by ``sentence``."""
    cover = ix.CoverReading(
        asof=date(2026, 10, 30),
        counted=(
            ix.CoverCount("us-gaap:CommonClassAMember", 20_000_000, "20,000,000", 0),
            ix.CoverCount("us-gaap:CommonClassCMember", 5_000_000, "5,000,000", 10),
        ),
        figure=25_000_000,
        instants=(date(2026, 10, 30),),
    )
    eps = ix.EpsBase(date(2026, 7, 1), date(2026, 9, 30), 20_100_000)
    fact = ExtractedFact(
        fact_type="shares_outstanding",
        tier=Tier.FLAG,
        source="10-q-cover",
        source_ref="https://example.invalid/10q",
        event_date=date(2026, 9, 30),
    )
    return ex._multi_class(
        fact,
        cover,
        eps,
        "",
        sentence,
        "https://example.invalid/10q",
        date(2026, 9, 30),
        date(2026, 11, 5),
        DEFAULT_EXTRACTOR_CONFIG,
        [],
        "companyfacts has no cover-shares row",
        {},
    )


def test_a_zero_resting_on_a_dividend_denial_never_reaches_auto():
    """The same cover and an agreeing EPS base: a Class C weighted 0 by "no economic rights" is applied; one weighted
    0 by ANIP's dividend-and-liquidation denial is offered with ``class-zero-by-denial`` and its sentence quoted.
    """
    plain = _anip_shaped("Class C common stock has no economic rights.")
    assert (plain.tier, plain.value, plain.flags) == (Tier.AUTO, 20_000_000, [])
    denial = _anip_shaped(
        "Holders of class C common stock are not entitled to receive dividends or to participate in the "
        "distribution of the Company's assets upon liquidation, dissolution, or winding-up the Company."
    )
    assert (denial.tier, denial.value, denial.flags) == (
        Tier.FLAG,
        20_000_000,
        ["dual-class", "class-zero-by-denial"],
    )
    assert "not entitled to receive dividends or to participate in the distribution" in denial.note


_ANIP_DENIAL = (
    "Holders of Class C common stock are not entitled to receive dividends or to participate in the distribution of "
    "the Company's assets upon liquidation, dissolution, or winding-up the Company"
)
_SEVERE = [
    # the older dividend alternatives with a liquidation grant beside them (the fourth review)
    "The Class C common stock is not entitled to dividends, is not convertible, and shares ratably with the Class A "
    "common stock in the distribution of assets upon liquidation.",
    "Holders of Class C common stock do not have any right to receive dividends but participate pro rata with Class "
    "A common stock upon liquidation.",
    # a carve-out in one sentence leaves a bare denial of the same class in the next unread too
    _ANIP_DENIAL
    + ", except pro rata in a sale. Class C common stock does not participate in dividends.",
]


@pytest.mark.parametrize("sentence", _SEVERE)
def test_an_older_dividend_denial_beside_a_carve_out_is_undecided_and_never_auto(sentence):
    assert [c.how for c in _w(sentence, A, BIG_C).classes] == ["unread", "unread"]
    assert _anip_shaped(sentence).tier != Tier.AUTO


@pytest.mark.parametrize(
    "sentence",
    [
        # a denial alone, by an older pattern or a new one, that slips every veto: offered, never applied
        "The Class C common stock is not entitled to dividends and is not convertible.",
        "Holders of Class C common stock do not have any right to receive dividends.",
        "Class C common stock does not participate in dividends.",
        _ANIP_DENIAL + ".",
        # two denial patterns on one class do not make it explicit
        "Class C common stock does not participate in dividends and is not entitled to receive dividends or to "
        "participate in the distribution of the Company's assets upon liquidation.",
    ],
)
def test_a_zero_resting_on_denial_evidence_alone_is_flagged_whichever_pattern_read_it(sentence):
    w = _w(sentence, A, BIG_C)
    assert [(c.weight, c.how, c.by_denial) for c in w.classes] == [
        (1.0, "only", False),
        (0.0, "none", True),
    ]
    fact = _anip_shaped(sentence)
    assert (fact.tier, fact.value, fact.flags) == (
        Tier.FLAG,
        20_000_000,
        ["dual-class", "class-zero-by-denial"],
    )


def test_explicit_no_economics_evidence_clears_a_denial_and_keeps_auto():
    sentence = (
        "Class C common stock has no economic rights and is not entitled to receive dividends."
    )
    assert [c.by_denial for c in _w(sentence, A, BIG_C).classes] == [False, False]
    fact = _anip_shaped(sentence)
    assert (fact.tier, fact.value, fact.flags) == (Tier.AUTO, 20_000_000, [])


_DENIED = (
    "are not entitled to receive dividends or to participate in any distribution upon liquidation."
)


@pytest.mark.parametrize(
    "sentence",
    [
        # a carve-out anywhere in the sentence, before the denial too
        "Until the fifth anniversary of the closing, holders of Class B common stock " + _DENIED,
        "For so long as the founder holds them, holders of Class B common stock " + _DENIED,
        "During the lock-up period, holders of Class B common stock " + _DENIED,
        "Except in connection with a sale of the Company, holders of Class B common stock "
        + _DENIED,
        "If a holder ceases to be an employee, holders of Class B common stock " + _DENIED,
        "Unvested shares of Class B common stock " + _DENIED,
        "Before the reorganization, holders of Class B common stock were not entitled to receive dividends or to "
        "participate in any distribution upon liquidation.",
        # shape (b) ends at the liquidation words, as (a) and (c) do
        "Holders of Class B ordinary shares shall not (a) receive any dividend paid by the Company; and (b) receive "
        "any distribution of surplus assets in priority to the Class A shares.",
        # another subject between the class and the denial
        "The Class B ordinary shares carry ten votes per share; the deferred shares " + _DENIED,
        "Holders of Series A Preferred Stock, unlike holders of common stock, " + _DENIED,
    ],
)
def test_a_carved_out_or_other_subject_denial_is_never_zero(sentence):
    assert [c.how for c in _w(sentence, A, BIG_B).classes] == ["unread", "unread"]
    assert _w("Holders of Class B common stock " + _DENIED, A, BIG_B).classes[1].how == "none"


# --- an equal-looking sentence that does not say the classes are equal (PR #767 review, readers 4) --------------------


@pytest.mark.parametrize(
    "sentence",
    [
        # a negation governing the equal phrase
        "Holders of Class A common stock and Class B common stock do not have equal rights to dividends.",
        "Class A common stock and Class B common stock are not identical in their dividend and liquidation rights.",
        "Class B common stock does not share equally with Class A common stock in dividends.",
        "Class A common stock and Class B common stock don't rank equally as to dividends.",
        # a carve-out: equal only for a time or in a case
        "Class A common stock and Class B common stock share equally in dividends until the fifth anniversary of "
        "the closing.",
        "Class A common stock and Class B common stock share equally in dividends, unless the board declares a "
        "different dividend on Class B common stock.",
        # an exception that names an economic right
        "Class A common stock and Class B common stock are identical, except that Class B common stock receives no "
        "dividends.",
        "The rights of Class A common stock and Class B common stock are identical, other than dividend rights.",
    ],
)
def test_a_negated_or_carved_out_equal_sentence_leaves_the_classes_undecided(sentence):
    """CONTRACT (direct inputs, stated; no real instance found in the dev cache): ``_EQUAL_RE`` matched inside a
    negated or carved-out sentence and weighted both classes 1, so a 10-Q multi-class count could be AUTO when the EPS
    base agreed. Such a sentence now leaves the classes it names undecided: no weight, no value."""
    w = _w(sentence, A, BIG_B)
    assert [c.how for c in w.classes] == ["unread", "unread"] and w.figure is None
    # and a plain equal sentence about the same classes still reads equal
    plain = "Class A common stock and Class B common stock share equally in dividends and distributions."
    assert [c.how for c in _w(plain, A, BIG_B).classes] == ["equal", "equal"]


@pytest.mark.parametrize(
    "sentence",
    [
        # a voting-only exception (VIK's annual wording, XNDU's, TIGR's) keeps the classes equal
        "The rights, including dividend rights, of Class A common stock and Class B common stock are substantially "
        "identical, other than voting rights.",
        "Class A common stock and Class B common stock have the same rights except for voting and conversion "
        "rights.",
    ],
)
def test_a_voting_only_exception_keeps_the_classes_equal(sentence):
    assert [c.how for c in _w(sentence, A, BIG_B).classes] == ["equal", "equal"]


def test_a_negated_equal_sentence_beside_a_zero_keeps_the_zero_and_the_only_class():
    """ "Do not share equally" beside a denial of the other class: the denial decides (0), and the one class left is
    the unit (``only``), not undecided."""
    text = (
        "Class A common stock and Class B common stock do not share equally in dividends. Holders of Class B common "
        "stock " + _DENIED
    )
    assert [c.how for c in _w(text, A, BIG_B).classes] == ["only", "none"]


# --- the equal guard's gaps and its over-breadth (PR #769 review) ----------------------------------------------------
#
# CONTRACT (direct inputs, stated; no real instance found in the dev cache: the guard over every equal-rights sentence
# that names a class in the cached annual texts is in the report).


@pytest.mark.parametrize(
    "sentence",
    [
        # a comma inside the exception
        "Class A common stock and Class B common stock are identical, except that, with respect to dividends, Class B "
        "common stock receives none.",
        # a second exception after a voting-only one
        "Class A common stock and Class B common stock are identical except with respect to voting, and except that "
        "Class B common stock receives no dividends.",
        # an aside between the negation and the equal phrase
        "Class A common stock and Class B common stock do not, in any respect, have equal rights to dividends.",
        "Class A common stock and Class B common stock are not, however, identical in their dividend rights.",
    ],
)
def test_an_exception_or_negation_split_by_commas_still_leaves_the_classes_undecided(sentence):
    """Each read equal before (both classes weight 1), so a 10-Q could AUTO the summed count when the EPS base agreed."""
    w = _w(sentence, A, BIG_B)
    assert [c.how for c in w.classes] == ["unread", "unread"] and w.figure is None


@pytest.mark.parametrize(
    "sentence",
    [
        # a "not" that governs something else in the sentence
        "Class A common stock and Class B common stock not subject to vesting share equally in dividends and "
        "distributions.",
        "Class A common stock and Class B common stock, whether or not listed, share equally in dividends.",
        # a carve-out word in a clause about conversion or voting, not about the equal rights
        "Class A common stock and Class B common stock share equally in dividends and distributions, and each share of "
        "Class B common stock is convertible at the holder's option until the tenth anniversary of the offering.",
        "Class A common stock and Class B common stock share ratably in dividends, and Class B common stock carries ten "
        "votes per share unless the sunset provision applies.",
    ],
)
def test_a_negation_or_carve_out_word_anywhere_in_the_sentence_leaves_the_classes_undecided(
    sentence,
):
    """The broad equal guard (operator decision, PR #769 review round 3): a negation or carve-out word anywhere in the
    sentence leaves the classes undecided, even where it governs something else (each read equal before). Over-breadth
    costs the steward an entry; narrowing reopened a fail-open hole three times."""
    w = _w(sentence, A, BIG_B)
    assert [c.how for c in w.classes] == ["unread", "unread"] and w.figure is None


@pytest.mark.parametrize(
    "sentence",
    [
        "Unlike the Class A common stock, the Class B common stock has no economic rights.",
        "In addition to the Class A common stock, Class B common stock has no economic rights.",
    ],
)
def test_a_class_named_only_beside_a_zero_is_never_its_subject(sentence):
    """``_zero_subject`` read two classes joined by a bare comma as one run, so a class the sentence contrasts with the
    zero ("Unlike Class A, ...") was weighted 0 too: beside a third class read as the unit (``only``) the figure was
    Class C's 2,000,000 alone, Class A's 39 million dropped. A bare comma between two classes is not a list: the
    statement is not read (no value), never a guess."""
    c = ce.ShareClass("Class C", 2_000_000, letter="C")
    w = _w(sentence, A, BIG_B, c)
    assert w.classes[0].how != "none" and w.figure is None
    # a real list is still each class's subject (ARES's joined run)
    listed = "Class B common stock, Class C common stock and Class D common stock have no economic rights."
    d = ce.ShareClass("Class D", 10, letter="D")
    assert [x.how for x in _w(listed, A, BIG_B, c, d).classes][1:] == ["none", "none", "none"]


@pytest.mark.parametrize(
    "accession,sentence",
    [
        (
            "0001213900-26-119954",
            "Except for such voting rights, dividend rights and other economic rights as described above, the Class A "
            "Ordinary Shares and the Class B Ordinary Shares rank pari passu with one another and have the same rights, "
            "preferences, privileges and restrictions.",
        ),
        (
            "0001493152-26-033093",
            "Holders of Class A Ordinary Shares and Class B Ordinary Shares have the same rights except for voting, "
            "transfer and dividends and distribution rights.",
        ),
    ],
)
def test_real_exceptions_with_a_comma_before_the_economic_right_leave_the_classes_undecided(
    accession, sentence
):
    """Two real filings in the dev cache (``accession``, the sentence verbatim): each excepts dividend rights after a
    comma, and the exception cut at the first comma read only "voting", so both classes were weighted equal.
    """
    oa = ce.ShareClass("Class A Ordinary Shares", 20_000_000, letter="A")
    ob = ce.ShareClass("Class B Ordinary Shares", 5_000_000, letter="B")
    w = _w(sentence, oa, ob)
    assert [c.how for c in w.classes] == ["unread", "unread"] and w.figure is None, accession


def test_a_table_headings_except_never_reaches_the_equal_sentence():
    """0001628280-26-017747 (real wording, the table cut short): the EPS table's "(Amounts in thousands, except for share
    and per share amounts)" runs into the sentence that says the classes are equal. The exception ends at its closing
    parenthesis, so the three classes stay equal."""
    text = (
        "Net Loss Per Share The computation of net loss per share and weighted average shares of the Company's common "
        "stock outstanding during the periods presented is as follows: Year Ended December 31, (Amounts in thousands, "
        "except for share and per share amounts) 2025 2024 Basic and diluted net loss per share: Net loss $ ( 165,872 ) "
        "$ ( 206,290 ) Basic and diluted loss per share are the same for each class of common stock (i.e., Class A, "
        "Class B and Class C) because they are entitled to the same dividend rights."
    )
    c = ce.ShareClass("Class C", 2_000_000, letter="C")
    assert [x.how for x in _w(text, A, BIG_B, c).classes] == ["equal", "equal", "equal"]


# --- the broad equal guard (PR #769 review round 3) ------------------------------------------------------------------


@pytest.mark.parametrize(
    "sentence",
    [
        # the reviewer's fail-open sentences (CONTRACT, direct inputs: no real instance found in the dev cache)
        "Class A common stock and Class B common stock does not currently share equally in dividends.",
        "Class A common stock and Class B common stock do not carry equal rights to dividends and are otherwise "
        "identical.",
        "Class A common stock and Class B common stock are identical, except that Class B common stock, which carries "
        "ten votes, receives no dividends.",
        "Class A common stock and Class B common stock share equally in dividends; Class B common stock is "
        "convertible until the Sunset Date, when it receives no dividends.",
        # a paraphrase of TEM's proviso: "Upon liquidation," is not TEM's whole phrase
        "Upon liquidation, holders of Class A common stock and Class B common stock will share equally in all "
        "assets, unless a different treatment is approved by the affirmative vote of the holders of a majority of "
        "the outstanding shares of such affected class.",
    ],
)
def test_the_reviewers_fail_open_sentences_leave_the_classes_undecided(sentence):
    w = _w(sentence, A, BIG_B)
    assert [c.how for c in w.classes] == ["unread", "unread"] and w.figure is None


@pytest.mark.parametrize(
    "sentence",
    [
        "Class B common stock does not currently share equally with Class A common stock in dividends.",
        "Holders of Class A common stock and Class B common stock do not carry equal rights to dividends.",
    ],
)
def test_a_negation_before_the_equal_phrase_leaves_the_classes_undecided(sentence):
    w = _w(sentence, A, BIG_B)
    assert [c.how for c in w.classes] == ["unread", "unread"] and w.figure is None


def test_a_voting_exception_whose_tail_names_an_economic_word_is_never_exempt():
    """ ", which carries ten votes," inside an exception does not end it: the tail names dividends, so the exception is
    not voting-only and the classes stay undecided; the same exception about votes alone stays equal.
    """
    econ = (
        "Class A common stock and Class B common stock have the same rights, except that Class B common stock, which "
        "carries ten votes, is paid half the dividends."
    )
    assert [c.how for c in _w(econ, A, BIG_B).classes] == ["unread", "unread"]
    votes = (
        "Class A common stock and Class B common stock have the same rights, except that Class B common stock, which "
        "carries ten votes, votes separately on its own matters."
    )
    assert [c.how for c in _w(votes, A, BIG_B).classes] == ["equal", "equal"]


def test_tems_real_liquidation_sentence_is_the_only_proviso_exempt():
    """TEM's 10-Q, verbatim (tests/fixtures/sec_extractor/inline/TEM-10q.htm): three of the four whole-phrase
    exemptions are its own ("upon any liquidation, dissolution, or winding-up,", "remaining after the payment of any
    liabilities", the class-vote proviso). With them the sentence reads equal; one word changed in any of them and it
    does not."""
    tem = (
        "Upon any liquidation, dissolution, or winding-up, the holders of Class A common stock and Class B common "
        "stock will be entitled to share equally, identically, and ratably in all assets remaining after the payment "
        "of any liabilities, liquidation preferences, and accrued or declared but unpaid dividends, if any, with "
        "respect to any outstanding preferred stock, unless a different treatment is approved by the affirmative vote "
        "of the holders of a majority of the outstanding shares of such affected class, voting separately as a class."
    )
    assert [c.how for c in _w(tem, A, BIG_B).classes] == ["equal", "equal"]
    for old, new in [
        ("Upon any liquidation, dissolution, or winding-up,", "Upon liquidation,"),
        (
            "remaining after the payment of any liabilities",
            "remaining after payment of liabilities",
        ),
        ("unless a different treatment is approved", "unless a different treatment is chosen"),
    ]:
        assert [c.how for c in _w(tem.replace(old, new), A, BIG_B).classes] == [
            "unread",
            "unread",
        ], old


def test_an_undecided_equal_sentence_is_quoted_for_the_steward():
    """A class the guard leaves undecided keeps the sentence it held back as evidence (it was dropped when no other
    sentence weighed the class, and the note said no sentence was located: XNDU)."""
    f = _annual("XNDU")
    assert f.value is None
    assert "no sentence stating its share of earnings" not in f.note
    assert "have the same rights and privileges except" in f.note
    assert any(p.kind == "class-economics" for p in f.located_passages)
