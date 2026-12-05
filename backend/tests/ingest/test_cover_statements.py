"""An annual cover's count checked against the same filing's financial statements (steward W2, S21).

Every case is a real 20-F from the EDGAR cache, cut down (``fixtures/sec_extractor/annual/steward-w2/``, its README
lists each cache key and what it pins); each cut was checked to give the same result as its full document. The
expected values are the steward's verified ones (GRFS 680,575,312, BULL 523,450,709, TOYO 36,712,040) or the
filing's own figures, read by hand from the passages these tests also assert. OFFLINE: no network, no database.
"""

from __future__ import annotations

import json
import re
from datetime import date
from functools import cache
from pathlib import Path

import pytest

from domain.extraction import Tier
from ingest.edgar import annual_shares
from ingest.edgar import class_economics as ce
from ingest.edgar import cover_statements as cs
from ingest.edgar import inline_xbrl as ix
from ingest.edgar.annual_shares import (
    _COVER_INSTRUCTION_ALT_RE,
    _COVER_INSTRUCTION_RE,
    extract_annual_shares,
)
from ingest.edgar.converts import clean_filing_text

_ANNUAL = Path(__file__).resolve().parent.parent / "fixtures" / "sec_extractor" / "annual"
_FX = _ANNUAL / "steward-w2"


@cache
def _raw(name: str) -> str:
    return (_FX / f"{name}-20f-shares.htm").read_text(encoding="utf-8")


def _segment(text: str) -> str:
    """The cover's count segment, cut the way the annual path cuts it (after the instruction, before the next
    check-mark question)."""
    m = _COVER_INSTRUCTION_RE.search(text) or _COVER_INSTRUCTION_ALT_RE.search(text)
    assert m is not None
    seg = text[m.end() : m.end() + 1500]
    cut = re.search(r"Indicate by check mark", seg, re.I)
    return seg[: cut.start()] if cut else seg


@cache
def _run(name: str, asof: date = date(2025, 12, 31)):
    raw = _raw(name)
    cover = cs.read_cover_classes(raw, asof)
    assert cover is not None, name
    counts = cs.read_statement_counts(raw, asof, f"https://example.invalid/{name}")
    check = cs.cross_check(cover, counts)
    wording = cs.cover_wording(_segment(clean_filing_text(raw)))
    return cover, counts, check, wording, cs.decide(check, wording)


_TM_ASOF = date(2026, 3, 31)

# (name, period end, outcome, flags, offer)
_CASES = [
    ("GRFS", None, "reconciled", (cs.STATEMENT_NET_OFFERED,), "net"),
    ("BULL", None, "reconciled", (cs.STATEMENT_NET_OFFERED,), "net"),
    (
        "TOYO",
        None,
        "reconciled",
        (cs.STATEMENT_NET_OFFERED, cs.COVER_INCLUDES_NONOUTSTANDING),
        "net",
    ),
    ("TIGR", None, "disagree", (cs.STATEMENTS_DISAGREE,), None),
    ("XP", None, "disagree", (cs.STATEMENTS_DISAGREE,), None),
    ("TM", _TM_ASOF, "disagree", (cs.STATEMENTS_DISAGREE,), None),
    ("VIK", None, "agree", (cs.STATEMENTS_AGREE,), "cover"),
    ("ZEPP", None, "agree", (cs.STATEMENTS_AGREE,), "cover"),
    ("SRAD", None, "agree", (cs.STATEMENTS_AGREE, cs.COVER_INCLUDES_NONOUTSTANDING), None),
    ("ASND", None, "unconfirmed", (cs.COVER_UNCONFIRMED, cs.COVER_INCLUDES_NONOUTSTANDING), None),
    ("LZM", None, "unconfirmed", (cs.COVER_UNCONFIRMED, cs.COVER_INCLUDES_NONOUTSTANDING), None),
    ("ETOR", None, "unconfirmed", (cs.COVER_UNCONFIRMED,), "cover"),
    ("PRE", None, "unconfirmed", (cs.COVER_UNCONFIRMED,), "cover"),
]


def _go(name: str, asof: date | None):
    return _run(name, asof) if asof else _run(name)


@pytest.mark.parametrize("name,asof,outcome,flags,offer", _CASES, ids=[c[0] for c in _CASES])
def test_every_real_cover_gets_its_outcome_flags_and_offer(name, asof, outcome, flags, offer):
    _cover, _counts, check, _wording, verdict = _go(name, asof)
    assert check.outcome == outcome
    assert verdict.flags == flags
    assert verdict.offer == offer
    # a net figure exists only where it is offered, and every statement figure read is shown by a passage
    assert (check.net is not None) == (offer == "net")
    read = [
        part
        for p in check.pairs
        for s in (p.outstanding, p.issued)
        if s is not None
        for part in (s.parts or (s,))
    ]
    assert bool(verdict.passages) == bool(read)
    assert all(any(s.shown in ps.excerpt for ps in verdict.passages) for s in read)


@pytest.mark.parametrize(
    "name,net",
    [
        ("GRFS", {"OrdinaryShares": 422_351_576, "PreferenceShares": 258_223_736}),
        ("BULL", {"A": 439_591_704, "B": 83_859_005}),
        ("TOYO", {"": 36_712_040}),
    ],
)
def test_the_offered_net_is_the_statements_outstanding_count_per_class(name, net):
    """The steward's verified values: GRFS 680,575,312, BULL 523,450,709, TOYO 36,712,040, each the filing's own
    outstanding figure, never a subtraction."""
    _cover, _counts, check, _wording, _verdict = _run(name)
    assert {c.key: c.value for c in check.net} == net
    # each class that differs: the cover is the filing's issued count
    for p in check.pairs:
        assert p.agrees or (p.explained and p.issued.value == p.cover.value)


def test_grfs_passage_shows_the_equity_notes_outstanding_balance():
    _cover, _counts, check, _wording, verdict = _run("GRFS")
    out = check.pairs[0].outstanding
    assert out.passage.kind == "statements" and out.passage.anchor == "422,351,576"
    assert "Balance at 31 December 2025" in out.passage.excerpt
    assert "Movement in outstanding shares" in out.passage.excerpt
    assert "gap 3,778,222 (the cover is higher)" in verdict.note
    assert "gap 3,201,374 (the cover is higher)" in verdict.note


def test_bull_issued_and_outstanding_class_a_come_from_one_sentence():
    _cover, _counts, check, _wording, verdict = _run("BULL")
    a = next(p for p in check.pairs if p.cover.key == "A")
    assert (a.cover.value, a.issued.value, a.outstanding.value) == (
        440_715_769,
        440_715_769,
        439_591_704,
    )
    assert (
        "440,715,769 and 439,591,704 shares issued and outstanding" in a.outstanding.passage.excerpt
    )
    # one passage per place: the issued figure sits in the outstanding figure's excerpt
    assert sum("440,715,769 and 439,591,704" in p.excerpt for p in verdict.passages) == 1


def test_tigr_is_shown_with_its_gap_and_never_offered():
    """TIGR's balance sheet tags 2,580,205,825 Class A as both issued and outstanding; the cover's extra 167,672,496
    is not explained by any figure the filing gives, so the steward decides (the verified 2,677,817,547 is in the
    note, not offered)."""
    _cover, _counts, check, _wording, verdict = _run("TIGR")
    assert check.net is None and verdict.offer is None
    assert (
        "Common Class A: cover 2,747,878,321, statements outstanding 2,580,205,825" in verdict.note
    )
    assert "gap 167,672,496 (the cover is higher)" in verdict.note
    assert sum(p.outstanding.value for p in check.pairs) == 2_677_817_547


def test_pre_mistagged_balance_sheet_is_never_offered():
    """The trap: PRE's balance sheet tags last year's Class A count (11,403,872) at 2025-12-31; its share-capital
    note and its cover say 15,293,117. The statement count is read, never offered."""
    _cover, counts, check, _wording, verdict = _run("PRE")
    assert counts.outstanding["A"].value == 11_403_872
    assert "11,403,872 and 15,293,117 shares issued and outstanding" in (
        counts.outstanding["A"].passage.excerpt
    )
    assert check.net is None
    assert verdict.offer != "net"


def test_xp_statements_above_the_cover_are_not_a_net_figure():
    """XP's statements tag its issued capital (415,456,973 A, 104,432,034 B) as outstanding and its 'issued' as the
    designated 2,000,000,000 and 1,000,000,000: above the cover, explained by nothing, so no value.
    """
    _cover, _counts, check, _wording, verdict = _run("XP")
    by = {p.cover.key: p for p in check.pairs}
    assert (by["A"].cover.value, by["A"].outstanding.value) == (415_368_323, 415_456_973)
    assert (by["B"].cover.value, by["B"].outstanding.value) == (103_375_726, 104_432_034)
    assert "gap 88,650 (the statements are higher)" in verdict.note
    assert verdict.offer is None


def test_classes_pair_by_letter_across_member_names():
    """XP's cover member ``ClassACommonShareMember`` pairs with the statements' ``ClassACommonSharesMember``; SRAD's
    ``ClassAOrdinarySharesMember`` with ``ClassACommonStockMember``."""
    for name in ("XP", "SRAD"):
        cover, counts, check, _wording, _verdict = _run(name)
        assert {c.key for c in cover} == {"A", "B"}
        assert all(p.outstanding is not None for p in check.pairs), name


def test_printed_precision_decides_agreement():
    """VIK's statements print to the thousand and equal its cover there; TM's, also in thousands, are 547,974
    shares from its cover and do not."""
    _cover, counts, check, _wording, _verdict = _run("VIK")
    ordinary = counts.outstanding["OrdinaryShares"]
    assert (ordinary.value, ordinary.decimals) == (317_907_000, -3)
    assert cs.same_at_precision(317_907_301, ordinary)
    assert not cs.same_at_precision(317_908_301, ordinary)
    _cover, counts, check, _wording, verdict = _run("TM", _TM_ASOF)
    total = counts.outstanding[""]
    assert (total.value, total.decimals) == (13_033_384_000, -3)
    assert check.pairs[0].cover.value == 13_033_931_974
    assert "gap 547,974 (the cover is higher)" in verdict.note


def test_srad_wording_outranks_agreeing_tags():
    """SRAD's tags equal its cover, but the cover says its counts are 'inclusive of ... treasury': no value."""
    _cover, _counts, check, wording, verdict = _run("SRAD")
    assert check.outcome == "agree"
    assert [(w.category, w.quote) for w in wording] == [
        ("treasury", "inclusive of Class A and Class B shares held in treasury")
    ]
    assert verdict.offer is None
    assert '"inclusive of Class A and Class B shares held in treasury"' in verdict.note


def test_asnd_own_shares_on_the_cover_and_a_mistagged_class_never_pair():
    """ASND tags its 597,096 own shares as ``NumberOfSharesOutstanding`` on the ordinary-shares member. A one-count
    cover pairs only with an undimensioned figure (or two or more lettered classes), so it stays unconfirmed, and
    the cover's own words flag it."""
    _cover, counts, check, wording, verdict = _run("ASND")
    assert counts.outstanding["OrdinaryShares"].value == 597_096
    assert check.pairs[0].outstanding is None
    assert [w.category for w in wording] == ["held by the company"]
    assert verdict.offer is None


@pytest.mark.parametrize(
    "name,category,quote",
    [
        ("TOYO", "unvested", "unvested restricted shares subject to forfeiture"),
        ("LZM", "escrow", "includes 1,725,000 ordinary shares issued and held in escrow"),
        ("ASND", "held by the company", "held by the registrant and its consolidated subsidiaries"),
    ],
)
def test_inclusion_wording_is_read_from_the_cover(name, category, quote):
    _cover, _counts, _check, wording, _verdict = _run(name)
    assert [w.category for w in wording] == [category]
    assert quote in wording[0].quote


def test_excluding_wording_and_plain_covers_never_flag():
    """ZEPP's "excluding ... reserved for future issuances ... and treasury" is the net form. Every other annual
    cover fixture (CAJPY's "including 17,371,450 ADSs", CRLBF's "issued and outstanding", NVS, the 40-Fs) reads
    clean too, except W1's text cut of SRAD's cover, the same treasury wording."""
    assert _run("ZEPP")[3] == ()
    covers = 0
    for p in sorted(_ANNUAL.rglob("*")):
        if p.parent == _FX or p.suffix not in (".txt", ".htm"):
            continue
        text = p.read_text(encoding="utf-8")
        text = clean_filing_text(text) if p.suffix == ".htm" else text
        if not (_COVER_INSTRUCTION_RE.search(text) or _COVER_INSTRUCTION_ALT_RE.search(text)):
            continue
        covers += 1
        expected = ["treasury"] if p.name == "SRAD-20f.txt" else []
        assert [w.category for w in cs.cover_wording(_segment(text))] == expected, p.name
    assert covers >= 20  # the fixture set the claim rests on is really there


def test_etor_has_no_statement_count_and_keeps_its_cover_flagged():
    cover, counts, check, wording, verdict = _run("ETOR")
    assert [(c.key, c.value) for c in cover] == [("A", 68_647_904), ("B", 14_203_518)]
    assert counts.outstanding == {}
    assert wording == ()
    assert verdict.offer == "cover" and verdict.flags == (cs.COVER_UNCONFIRMED,)
    assert "no statement figure" in verdict.note


def test_inline_facts_carry_their_printed_precision():
    vik = [
        f
        for f in ix.read_facts(_raw("VIK"), frozenset({"NumberOfSharesOutstanding"}))
        if f.context.instant == date(2025, 12, 31)
    ]
    assert vik and {f.decimals for f in vik} == {-3}
    grfs = [
        f
        for f in ix.read_facts(_raw("GRFS"), frozenset({"NumberOfSharesOutstanding"}))
        if f.context.instant == date(2025, 12, 31)
    ]
    assert grfs and {f.decimals for f in grfs} == {None}  # INF: exact


def test_the_module_names_no_prefill_tier():
    """The caller sets the tier; this module never names the pre-fill one (the annual path's source-scan idiom)."""
    src = Path(cs.__file__).read_text(encoding="utf-8")
    assert "AUTO" not in src and "Tier" not in src


# --- the annual candidate, wired (steward W2 on W1) -----------------------------------------------------------------

_BASE = ["annual-cover", "stale-cover", "multi-value-cover"]


def _candidate(name: str, asof: date = date(2025, 12, 31), cf: dict | None = None):
    raw = _raw(name)
    (f,) = extract_annual_shares(
        cf,
        clean_filing_text(raw),
        annual_ref=f"https://example.invalid/{name}",
        annual_form="20-F",
        report_date=asof,
        today=date(2026, 11, 30),
        raw=raw,
    )
    assert f.tier is Tier.FLAG and f.source == "annual-cover"
    return f


@pytest.mark.parametrize(
    "name,asof,value,flags",
    [
        ("GRFS", None, 680_575_312, [cs.STATEMENT_NET_OFFERED]),
        # its classes at 1 only by "Each Webull Class B Ordinary Share is convertible into one ... Class A": as converted
        ("BULL", None, 523_450_709, ["class-weighted", cs.STATEMENT_NET_OFFERED]),
        ("TOYO", None, 36_712_040, [cs.STATEMENT_NET_OFFERED, cs.COVER_INCLUDES_NONOUTSTANDING]),
        ("VIK", None, 445_678_425, [cs.STATEMENTS_AGREE]),
        # W4: ZEPP's ratio (16) is read from its dated 2024-09-16 change, so it carries ``ads-ratio-changed``
        ("ZEPP", None, 234_886_003, [cs.STATEMENTS_AGREE, "ads-ratio-changed"]),
        ("ETOR", None, 82_851_422, [cs.COVER_UNCONFIRMED]),
        (
            "SRAD",
            None,
            None,
            ["class-weighted", cs.STATEMENTS_AGREE, cs.COVER_INCLUDES_NONOUTSTANDING],
        ),
        ("TIGR", None, None, [cs.STATEMENTS_DISAGREE]),
        ("XP", None, None, [cs.STATEMENTS_DISAGREE]),
        ("TM", _TM_ASOF, None, [cs.STATEMENTS_DISAGREE]),
        ("ASND", None, None, [cs.COVER_UNCONFIRMED, cs.COVER_INCLUDES_NONOUTSTANDING]),
        ("LZM", None, None, [cs.COVER_UNCONFIRMED, cs.COVER_INCLUDES_NONOUTSTANDING]),
        ("PRE", None, 16_874_089, [cs.COVER_UNCONFIRMED]),
        # the dev compare's statements-disagree review (2026-11-30)
        ("FUTU", None, None, [cs.STATEMENTS_DISAGREE]),
        ("VNET", None, None, [cs.STATEMENTS_DISAGREE]),
        ("DCX", None, 19_560_821, [cs.STATEMENT_NET_OFFERED, cs.STATEMENT_CLASS_NOT_ON_COVER]),
        ("WSHP", None, 10_963_783, [cs.STATEMENTS_AGREE]),
        ("XNDU", None, 298_511_364, [cs.COVER_UNCONFIRMED]),
        ("FUFU", None, 166_613_948, [cs.STATEMENTS_AGREE]),
    ],
    ids=lambda v: v if isinstance(v, str) else "",
)
def test_the_annual_candidate_offers_what_the_statements_support(name, asof, value, flags):
    """The whole annual candidate on each real 20-F (W1's class weighing, then W2's statements check). GRFS, BULL and
    TOYO give the steward's verified counts; a gap the filing does not explain, or cover wording that includes shares
    not outstanding, gives no value; only VIK and ZEPP carry ``statements-agree`` without a doubt beside it.
    """
    f = _candidate(name, asof or date(2025, 12, 31))
    assert f.value == value
    assert f.flags == [*_BASE, *flags]


def test_grfs_net_is_weighed_by_the_same_words_as_its_cover():
    """W1 weighs GRFS's Class A and B at 1 ("share pari passu"), 687,554,908 on the cover; the same weights on the
    statements' outstanding counts give 680,575,312, every figure cited."""
    f = _candidate("GRFS")
    assert "Weighted count 687,554,908" in f.note
    assert "Offered: the statements' outstanding count, 680,575,312." in f.note
    kinds = [p.kind for p in f.located_passages]
    assert kinds[0] == "cover" and "class-economics" in kinds and "statements" in kinds
    assert any("Balance at 31 December 2025" in p.excerpt for p in f.located_passages)


def test_an_included_count_is_never_read_as_a_class():
    """TOYO's "37,758,997 ordinary shares ... (including 1,046,957 unvested restricted shares ...)": the second count
    is part of the first, so W1's printed-class reader sees one class and nothing is left unweighed.
    """
    f = _candidate("TOYO")
    assert "class-economics-unread" not in f.flags
    assert "the FIRST is the cover count" in f.note  # not offered: the statements' net is


def test_pre_offers_its_printed_total_and_never_the_mistagged_statement():
    """PRE prints "16,874,089 ordinary shares ..., being the sum of 15,293,117 Class A ..., 1,580,972 Class B ...".
    W1 reads the total beside its parts (their sum, 16,874,089, the cover's own tag); the statements tag last year's
    Class A count at this year's date, so nothing confirms it: the cover is offered, unconfirmed."""
    f = _candidate("PRE")
    assert f.value == 16_874_089
    # the statements' classes include a treasury member, so they are never summed into a total to compare
    assert "No financial-statement outstanding count to confirm the cover" in f.note


def test_futu_cover_is_net_and_its_balance_sheet_is_not_a_real_disagreement():
    """FUTU's cover: "765,788,970 Class A ordinary shares (excluding treasury shares and Class A ordinary shares issued
    to the depositary bank ...)". Its balance sheet tags 910,287,362 Class A "issued and outstanding" and prints
    "Treasury stock (144,498,392 ... shares ...)" separately: 910,287,362 - 144,498,392 = 765,788,970. The tags
    disagree with the cover for a real reason; "excluding" is the net form, so no wording flag, and no value.
    """
    f = _candidate("FUTU")
    assert "Common Class A: cover 765,788,970, statements outstanding 910,287,362" in f.note
    assert "gap 144,498,392 (the statements are higher)" in f.note
    assert cs.COVER_INCLUDES_NONOUTSTANDING not in f.flags and f.value is None


def test_a_class_tagged_only_in_the_hidden_header_has_no_figure():
    """VNET tags its 60,000 Class C outstanding only in the hidden inline-XBRL header: no printed place, so no
    passage and no figure (its A count still disagrees: 1,592,152,601 on the cover, excluding treasury and reserved
    ADSs, against 1,609,260,305)."""
    f = _candidate("VNET")
    assert "Common Class C: cover 60,000, no statement figure" in f.note
    assert not any("xbrl.sec.gov" in p.excerpt for p in f.located_passages)
    assert "gap 17,107,704 (the statements are higher)" in f.note


def test_a_cover_naming_one_class_pairs_with_that_class():
    """DCX prints "19,560,823 class A ordinary shares issued and 19,560,821 class A ordinary shares outstanding", one
    undimensioned cover tag: the count is Class A's (issued), never Class A and B summed. Its balance sheet: Class A
    19,560,823 issued, 19,560,821 outstanding (2 treasury shares), and 1,334 Class B the cover does not name.
    """
    f = _candidate("DCX")
    assert f.value == 19_560_821
    assert (
        "Class A: cover 19,560,823, statements outstanding 19,560,821 (issued 19,560,823)" in f.note
    )
    assert "a class the cover does not name: Class B 1,334" in f.note


def test_a_class_outside_the_count_is_not_compared():
    """WSHP's cover tags 12,500,000 Class B, held by its trust; the balance sheet shows "nil" Class B and W1 weighs it
    0 ("do not participate in dividends or distributions"). Only the counted Class A is compared, and it agrees.
    """
    f = _candidate("WSHP")
    assert "Common Class A: cover 10,963,783, statements outstanding 10,963,783" in f.note
    assert (
        "Not compared, being outside the count by the weighing: Common Class B 12,500,000."
        in f.note
    )


def test_a_cover_dated_after_the_period_is_checked_at_its_own_date():
    """XNDU's 20-F for 2025 tags its listed classes at 2026-04-02; at 2025-12-31 its statements show the shell's
    single share. The statements are read at the cover's date (none there): unconfirmed, never a disagreement with
    the shell. Steward W3: the count is also dated there (its sentence prints "As of April 2, 2026"), and the statements
    are read at the offered count's own date."""
    f = _candidate("XNDU")
    assert f.event_date == date(2026, 4, 2)
    assert "The count offered is dated 2026-04-02, after the period of report" in f.note
    assert "statements outstanding 1," not in f.note


def test_classes_that_do_not_sum_to_the_cover_tag_give_no_value():
    """The guard behind W1's printed-total rule: PRE's cover read the way W1 first read it (the total as a third class:
    16,874,089 + 15,293,117 + 1,580,972 = 33,748,178) against the cover's own tag, 16,874,089. Direct input to the
    pairing step, with the filing's printed figures."""
    misread = [
        ce.ShareClass("ordinary shares", 16_874_089, generic=True),
        ce.ShareClass("Class A Ordinary Shares", 15_293_117, letter="A"),
        ce.ShareClass("Class B Ordinary Shares", 1_580_972, letter="B"),
    ]
    cover, keys, tagged = annual_shares._w2_cover(
        _raw("PRE"), date(2025, 12, 31), misread, 33_748_178
    )
    assert keys is None and cover[0].value == 33_748_178 and tagged == 16_874_089


def _cf_toyo() -> dict:
    return json.loads((_FX / "cf-TOYO.json").read_text(encoding="utf-8"))


def test_companyfacts_row_is_read_only_from_this_filing():
    cf = _cf_toyo()
    row = cs.companyfacts_outstanding(cf, date(2025, 12, 31), "0001213900-26-037921")
    assert row == cs.CompanyfactsRow(
        "us-gaap:CommonStockSharesOutstanding", 36_712_040, "0001213900-26-037921"
    )
    assert cs.companyfacts_outstanding(cf, date(2025, 12, 31), "0001213900-25-086967") is None
    assert cs.companyfacts_outstanding(cf, date(2025, 6, 30), "0001213900-26-037921") is None
    assert cs.companyfacts_outstanding(cf, date(2025, 12, 31), None) is None


def test_companyfacts_confirms_or_contradicts_only_an_unread_cover():
    """TOYO's companyfacts row (36,712,040, from its own 20-F) against its cover (37,758,997): with no statement
    figure read it contradicts the cover, and no value is offered; where the document's statements were read, the
    row changes nothing."""
    row = cs.companyfacts_outstanding(_cf_toyo(), date(2025, 12, 31), "0001213900-26-037921")
    cover = cs.read_cover_classes(_raw("TOYO"), date(2025, 12, 31))
    blind = cs.cross_check(cover, cs.StatementCounts(date(2025, 12, 31), {}, {}))
    assert blind.outcome == "unconfirmed"
    checked = cs.by_companyfacts(blind, row)
    assert checked.outcome == "disagree" and checked.companyfacts == row
    verdict = cs.decide(checked, ())
    assert verdict.flags == (cs.STATEMENTS_DISAGREE,) and verdict.offer is None
    assert "(0001213900-26-037921), 36,712,040, differs from the cover's 37,758,997" in verdict.note
    read = _run("TOYO")[2]
    assert cs.by_companyfacts(read, row) is read
    # the wired candidate with companyfacts and the accession: the document's own statements decide
    (f,) = extract_annual_shares(
        _cf_toyo(),
        clean_filing_text(_raw("TOYO")),
        annual_ref="https://example.invalid/TOYO",
        annual_form="20-F",
        report_date=date(2025, 12, 31),
        today=date(2026, 11, 30),
        raw=_raw("TOYO"),
        annual_accession="0001213900-26-037921",
    )
    assert f.value == 36_712_040
