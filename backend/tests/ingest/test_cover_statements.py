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
    # the cover is the statements' count less the treasury shares the filing tags, exactly: no disagreement
    ("XP", None, "unconfirmed", (cs.COVER_UNCONFIRMED,), "cover"),
    ("TM", _TM_ASOF, "disagree", (cs.STATEMENTS_DISAGREE,), None),
    ("VIK", None, "agree", (cs.STATEMENTS_AGREE,), "cover"),
    ("ZEPP", None, "agree", (cs.STATEMENTS_AGREE,), "cover"),
    ("SRAD", None, "agree", (cs.STATEMENTS_AGREE, cs.COVER_INCLUDES_NONOUTSTANDING), None),
    (
        "ASND",
        None,
        "unconfirmed",
        (cs.COVER_UNCONFIRMED, cs.OWN_SHARES_HELD, cs.COVER_INCLUDES_NONOUTSTANDING),
        None,
    ),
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


def test_xp_cover_ties_out_to_its_statements_less_its_treasury_shares():
    """XP's statements tag its issued capital (415,456,973 A, 104,432,034 B) as outstanding and its 'issued' as the
    designated 2,000,000,000 and 1,000,000,000. The cover is above neither: each class is the statements' count less
    the treasury shares the filing tags for it (88,650 A, 1,056,308 B), exactly. Not a disagreement: the cover stays
    unconfirmed, the arithmetic in the note, and no computed net is ever a figure (``check.net`` None).
    """
    _cover, _counts, check, _wording, verdict = _run("XP")
    by = {p.cover.key: p for p in check.pairs}
    assert (by["A"].cover.value, by["A"].outstanding.value) == (415_368_323, 415_456_973)
    assert (by["B"].cover.value, by["B"].outstanding.value) == (103_375_726, 104_432_034)
    assert "gap 88,650 (the statements are higher)" in verdict.note
    assert {(t.pair.cover.key, t.held.value) for t in check.tie_outs} == {
        ("A", 88_650),
        ("B", 1_056_308),
    }
    assert (
        "cover 415,368,323 = NumberOfSharesOutstanding 415,456,973 less NumberOfSharesHeldInTreasury 88,650"
        in verdict.note
    )
    assert (
        "cover 103,375,726 = NumberOfSharesOutstanding 104,432,034 less "
        "SharesInEntityHeldByEntityOrByItsSubsidiariesOrAssociates 1,056,308" in verdict.note
    )
    assert check.net is None and verdict.offer == "cover"
    assert verdict.flags == (cs.COVER_UNCONFIRMED,)
    # both held passages are shown
    assert any("88,650" in p.excerpt for p in verdict.passages)
    assert any("1,056,308" in p.excerpt for p in verdict.passages)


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
        # the broad equal guard leaves the classes of GRFS, ETOR, XP, PRE, VNET and XNDU undecided: no value (GRFS
        # offered 680,575,312, ETOR 82,851,422, XP 518,744,049, PRE 16,874,089, XNDU 298,511,364)
        ("GRFS", None, None, ["class-economics-unread", cs.STATEMENT_NET_OFFERED]),
        # its classes at 1 only by "Each Webull Class B Ordinary Share is convertible into one ... Class A": as converted
        ("BULL", None, 523_450_709, ["class-weighted", cs.STATEMENT_NET_OFFERED]),
        ("TOYO", None, 36_712_040, [cs.STATEMENT_NET_OFFERED, cs.COVER_INCLUDES_NONOUTSTANDING]),
        ("VIK", None, 445_678_425, [cs.STATEMENTS_AGREE]),
        # W4: ZEPP's ratio (16) is read from its dated 2024-09-16 change, so it carries ``ads-ratio-changed``
        ("ZEPP", None, 234_886_003, [cs.STATEMENTS_AGREE, "ads-ratio-changed"]),
        ("ETOR", None, None, ["class-economics-unread", cs.COVER_UNCONFIRMED]),
        (
            "SRAD",
            None,
            None,
            ["class-weighted", cs.STATEMENTS_AGREE, cs.COVER_INCLUDES_NONOUTSTANDING],
        ),
        ("TIGR", None, None, [cs.STATEMENTS_DISAGREE]),
        ("XP", None, None, ["class-economics-unread", cs.COVER_UNCONFIRMED]),
        ("TM", _TM_ASOF, None, [cs.STATEMENTS_DISAGREE]),
        (
            "ASND",
            None,
            None,
            [cs.COVER_UNCONFIRMED, cs.OWN_SHARES_HELD, cs.COVER_INCLUDES_NONOUTSTANDING],
        ),
        ("LZM", None, None, [cs.COVER_UNCONFIRMED, cs.COVER_INCLUDES_NONOUTSTANDING]),
        ("PRE", None, None, ["class-economics-unread", cs.COVER_UNCONFIRMED]),
        # the dev compare's statements-disagree review (2026-11-30)
        ("FUTU", None, 1_121_341_021, [cs.COVER_UNCONFIRMED]),
        ("VNET", None, None, ["class-economics-unread", cs.STATEMENTS_DISAGREE]),
        ("DCX", None, 19_560_821, [cs.STATEMENT_NET_OFFERED, cs.STATEMENT_CLASS_NOT_ON_COVER]),
        ("WSHP", None, 10_963_783, [cs.STATEMENTS_AGREE]),
        ("XNDU", None, None, ["class-economics-unread", cs.COVER_UNCONFIRMED]),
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


def test_grfs_net_is_not_offered_when_its_classes_are_undecided():
    """GRFS's Class A and B "share pari passu", but each of its equal sentences carries a negation or carve-out word
    (its liquidation sentence: "Upon our winding-up", "after the payment of our debts"): the broad equal guard leaves
    them undecided, so neither the cover's 687,554,908 nor the statements' 680,575,312 is
    offered (680,575,312 was). The statements' outstanding counts are still cited beside the cover's.
    """
    f = _candidate("GRFS")
    assert f.value is None
    assert "raw sum of the classes 687,554,908, not offered" in f.note
    assert "statements outstanding 422,351,576 (issued 426,129,798)" in f.note
    assert (
        "No value offered: the outstanding counts could not be weighed like the cover's classes."
        in f.note
    )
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
    # the broad equal guard leaves its classes undecided: no value (16,874,089 was offered)
    assert f.value is None and "class-economics-unread" in f.flags
    # the statements' classes include a treasury member, so they are never summed into a total to compare
    assert "No financial-statement outstanding count to confirm the cover" in f.note


def test_futu_cover_is_net_and_its_balance_sheet_is_not_a_real_disagreement():
    """FUTU's cover: "765,788,970 Class A ordinary shares (excluding treasury shares and Class A ordinary shares issued
    to the depositary bank ...)". Its balance sheet tags 910,287,362 Class A "issued and outstanding" and prints
    "Treasury stock (144,498,392 ... shares ...)" separately: 910,287,362 - 144,498,392 = 765,788,970. The tie-out is
    exact, so it is not a disagreement: the cover is offered unconfirmed, the arithmetic in the note, and the
    difference is never a figure; "excluding" is the net form, so no wording flag.
    """
    f = _candidate("FUTU")
    assert "Common Class A: cover 765,788,970, statements outstanding 910,287,362" in f.note
    assert "gap 144,498,392 (the statements are higher)" in f.note
    assert (
        "Common Class A: cover 765,788,970 = CommonStockSharesOutstanding 910,287,362 less "
        "TreasuryStockCommonShares 144,498,392" in f.note
    )
    assert cs.COVER_INCLUDES_NONOUTSTANDING not in f.flags
    assert cs.STATEMENTS_DISAGREE not in f.flags and cs.COVER_UNCONFIRMED in f.flags
    assert (
        f.value == 765_788_970 + 355_552_051
    )  # the cover's own classes, never 910,287,362 less anything
    assert any("144,498,392" in p.excerpt for p in f.located_passages)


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


# --- own-held shares, the sole class figure and the tie-out (S38, S42, S43) -----------------------------------------


@cache
def _own(name: str, asof: date = date(2025, 12, 31)):
    """The statements check on a real cut (``steward-w2/README.md``), without the cover's wording: what these tests pin
    is the statements' side."""
    raw = _raw(name)
    cover = cs.read_cover_classes(raw, asof)
    assert cover is not None, name
    counts = cs.read_statement_counts(raw, asof, f"https://example.invalid/{name}")
    check = cs.cross_check(cover, counts)
    return cover, counts, check, cs.decide(check, ())


_FY26 = date(2026, 3, 31)

# (name, as of, outcome, flags, offer); the expected values are the filings' own figures, read by hand
_OWN_CASES = [
    ("PHG", None, "reconciled", (cs.STATEMENT_NET_OFFERED,), "net"),
    ("ELVR", date(2026, 6, 30), "reconciled", (cs.STATEMENT_NET_OFFERED,), "net"),
    ("MOLN", None, "unconfirmed", (cs.COVER_UNCONFIRMED, cs.OWN_SHARES_HELD), None),
    ("STVN", None, "unconfirmed", (cs.COVER_UNCONFIRMED, cs.OWN_SHARES_HELD), None),
    ("BTI", None, "unconfirmed", (cs.COVER_UNCONFIRMED, cs.OWN_SHARES_HELD), None),
    ("GSK", None, "unconfirmed", (cs.COVER_UNCONFIRMED, cs.OWN_SHARES_HELD), None),
    ("MNSO", None, "unconfirmed", (cs.COVER_UNCONFIRMED, cs.OWN_SHARES_HELD), None),
    ("RDY", _FY26, "disagree", (cs.STATEMENTS_DISAGREE,), None),
    ("MATH", _FY26, "unconfirmed", (cs.COVER_UNCONFIRMED,), "cover"),
    ("ASX", None, "unconfirmed", (cs.COVER_UNCONFIRMED,), "cover"),
    ("HCM", None, "unconfirmed", (cs.COVER_UNCONFIRMED,), "cover"),
    ("NVO", None, "unconfirmed", (cs.COVER_UNCONFIRMED,), "cover"),
]


@pytest.mark.parametrize(
    "name,asof,outcome,flags,offer", _OWN_CASES, ids=[c[0] for c in _OWN_CASES]
)
def test_own_held_shares_and_the_sole_class_figure_on_real_covers(
    name, asof, outcome, flags, offer
):
    _cover, _counts, check, verdict = _own(name, asof or date(2025, 12, 31))
    assert check.outcome == outcome
    assert verdict.flags == flags
    assert verdict.offer == offer
    assert (check.net is not None) == (offer == "net")
    # every figure the note leans on is shown by a passage
    shown = [*check.held, *([check.issued_seen] if check.issued_seen else []), *check.evidence]
    assert all(any(s.shown in p.excerpt for p in verdict.passages) for s in shown)


@pytest.mark.parametrize(
    "name,asof,net,issued",
    [
        ("PHG", date(2025, 12, 31), 951_288_934, 962_920_132),
        ("ELVR", date(2026, 6, 30), 193_020_849, 194_016_029),
    ],
)
def test_a_one_count_cover_pairs_with_the_sole_class_member(name, asof, net, issued):
    """PHG and ELVR tag ``NumberOfSharesOutstanding`` on ``OrdinarySharesMember`` alone, and their cover is the issued
    count: the statements' outstanding figure is offered, never issued less anything."""
    _cover, _counts, check, _verdict = _own(name, asof)
    (p,) = check.pairs
    assert (p.cover.value, p.issued.value, p.outstanding.value) == (issued, issued, net)
    assert [c.value for c in check.net] == [net]
    assert f"{net:,.0f}" in p.outstanding.passage.excerpt


def test_phg_equity_issued_count_explains_the_gap_only_with_a_tagged_held_count():
    """PHG tags its issued 962,920,132 only on the equity statement's ordinary-shares column. That column alone never
    explains a gap (RDY); here the filing also tags 11,631,198 own shares held for its share plans, the gap exactly.
    """
    _cover, _counts, check, verdict = _own("PHG")
    (p,) = check.pairs
    assert p.explained and p.gap_held is not None and p.gap_held.value == 11_631_198
    assert (
        "the gap is the tagged SharesInEntityHeldByEntityOrByItsSubsidiariesOrAssociates"
        in verdict.note
    )
    assert any("11,631,198" in ps.excerpt for ps in verdict.passages)


def test_rdy_opening_figure_stays_a_disagreement():
    """RDY's undimensioned outstanding tag is the opening-of-year 832,003,105 at the year-end date; its equity
    statement's issued 834,656,970 equals the cover, but no held count equals the gap, so nothing is reconciled.
    """
    _cover, counts, check, verdict = _own("RDY", _FY26)
    assert counts.outstanding[""].value == 832_003_105
    assert counts.equity_issued is not None and counts.equity_issued.value == 834_656_970
    assert check.net is None and verdict.offer is None
    assert "gap 2,653,865 (the cover is higher)" in verdict.note


def test_moln_outstanding_tag_that_is_its_issued_count_does_not_confirm():
    """MOLN's undimensioned ``NumberOfSharesOutstanding`` 40,374,641 equals its cover and read as ``statements-agree``
    before; the equity statement shows it is the issued count, with 2,962,973 treasury shares beside it.
    """
    _cover, _counts, check, verdict = _own("MOLN")
    assert cs.STATEMENTS_AGREE not in verdict.flags
    assert [h.value for h in check.held] == [2_962_973]
    assert check.issued_seen.value == 40_374_641
    assert "(TreasurySharesMember) 2,962,973" in verdict.note
    assert "no net figure is computed" in verdict.note


_FY25_JUNE = date(2025, 6, 30)


def test_treasury_tagged_on_the_sole_class_member_withdraws_the_agreement():
    """ELVR's 20-F for the year to 2025-06-30: one cover count, 11,543,296,014, equal to the outstanding tag on
    ``OrdinarySharesMember`` alone (the sole class the one count pairs with), and 250,000,000 treasury shares tagged on
    the same member, with no issued count. The filing's own table sums "Shares held by the public" 11,293,296,014 and
    the treasury to the cover: the count includes them. Read only beside an undimensioned held count before, it was
    ``statements-agree`` and could be applied automatically; it is now ``own-shares-held``, no value, nothing netted.
    """
    cover, counts, check, verdict = _own("ELVR25", _FY25_JUNE)
    (p,) = check.pairs
    assert p.cover.key == "" and p.outstanding is not None
    assert p.outstanding.key != "" and p.outstanding.value == cover[0].value == 11_543_296_014
    assert [(h.key, h.value) for h in check.held] == [(p.outstanding.key, 250_000_000)]
    assert check.outcome == "unconfirmed" and check.issued_seen is None
    assert verdict.flags == (cs.COVER_UNCONFIRMED, cs.OWN_SHARES_HELD) and verdict.offer is None
    assert cs.STATEMENTS_AGREE not in verdict.flags
    assert "250,000,000" in verdict.note and "no net figure is computed" in verdict.note
    assert f"{11_543_296_014 - 250_000_000:,.0f}" not in verdict.note
    assert any("250,000,000" in ps.excerpt for ps in verdict.passages)
    f = _candidate("ELVR25", _FY25_JUNE)
    assert f.value is None
    assert f.flags == ["annual-cover", "stale-cover", cs.COVER_UNCONFIRMED, cs.OWN_SHARES_HELD]


def test_a_held_count_on_the_sole_class_is_read_by_the_tie_out():
    """CONTRACT (direct inputs, stated): a one-count cover paired with a sole class member whose outstanding figure is
    the issued count, and the cover equal to it less a held count tagged on that member exactly, ties out (like XP and
    FUTU) instead of reading as a bare disagreement. ELVR 2025's figures, with the cover set to the public's count.
    """
    _cover, counts, _check, _verdict = _own("ELVR25", _FY25_JUNE)
    cover = (cs.CoverClass("", "common stock", 11_293_296_014),)
    check = cs.cross_check(cover, counts)
    assert check.outcome == "unconfirmed" and len(check.tie_outs) == 1
    assert check.tie_outs[0].held.value == 250_000_000


@pytest.mark.parametrize(
    "name,held",
    [
        ("STVN", {29_838_842}),  # stvn:NumberOfTreasuryShares
        ("BTI", {132_988_352, 6_132_171}),  # bti: treasury, and treasury held in trust
        ("GSK", {240_019_489}),  # the equity statement's treasury column
        ("MNSO", {18_428_520}),
    ],
)
def test_own_held_counts_are_quoted_and_never_netted(name, held):
    cover, _counts, check, verdict = _own(name)
    assert {h.value for h in check.held} == held
    assert check.net is None and verdict.offer is None
    for v in held:
        assert f"{v:,.0f}" in verdict.note
        # no computed figure anywhere: the cover less a held count is never written
        assert f"{cover[0].value - v:,.0f}" not in verdict.note


def test_math_money_tagged_as_treasury_shares_is_never_used():
    """MATH tags 454,283 as ``ifrs-full:TreasuryShares`` in dollars, and as a NEGATIVE share count on the equity
    statement's treasury column: neither is read as held shares."""
    _cover, counts, check, verdict = _own("MATH", _FY26)
    assert counts.held == ()
    assert "454,283" not in verdict.note
    assert check.outcome == "unconfirmed"


def test_asx_adr_member_is_set_aside_and_its_issued_and_held_figures_are_quoted():
    """ASX tags ``AmericanDepositorySharesMember`` (the "depository" spelling) beside ``OrdinarySharesMember``; the ADR
    line is set aside, and the lone ordinary member (314,328,000, the ADSs' underlying shares) is never the class
    figure. The cover equals neither the issued count nor issued less held: unconfirmed, both quoted.
    """
    assert ix.set_aside_reason("asx:AmericanDepositorySharesMember") == ix.set_aside_reason(
        "us-gaap:AmericanDepositarySharesMember"
    )
    _cover, counts, check, verdict = _own("ASX")
    assert counts.adr_line
    assert check.pairs[0].outstanding is None
    assert "4,447,977,000" in verdict.note and "72,941,000" in verdict.note
    assert "no figure is computed" in verdict.note


def test_hcm_and_nvo_stay_unconfirmed():
    """HCM's outstanding count is on the equity statement only (never a confirmation) and its trustee-held shares are
    not tagged; NVO tags no statement share count: both covers are offered unconfirmed, for the steward.
    """
    for name in ("HCM", "NVO"):
        _cover, _counts, check, verdict = _own(name)
        assert check.held == () and verdict.flags == (cs.COVER_UNCONFIRMED,), name


def test_a_rounded_companyfacts_row_agrees_only_as_rounded():
    """TECK's 40-F document tags no outstanding count; companyfacts' row from the same filing is 488,500,000 against
    the cover's 488,476,203 (7,599,532 A + 480,876,671 B). Equal at the hundred thousand the row looks rounded at: the
    cover is offered, flagged ``statements-agree-rounded``, never ``statements-agree``."""
    cf = json.loads((_FX / "cf-TECK.json").read_text(encoding="utf-8"))
    _cover, _counts, check, _verdict = _own("TECK")
    row = cs.companyfacts_outstanding(cf, date(2025, 12, 31), "0000886986-26-000004")
    assert row is not None and row.value == 488_500_000
    checked = cs.by_companyfacts(check, row)
    assert checked.outcome == "agree" and checked.rounded == 100_000
    verdict = cs.decide(checked, ())
    assert verdict.flags == (cs.STATEMENTS_AGREE_ROUNDED,) and verdict.offer == "cover"
    assert "looks rounded at 100,000" in verdict.note
    # an exact row is still exact; a row off at its own precision still disagrees
    exact = cs.CompanyfactsRow(row.concept, 488_476_203, row.accession)
    assert cs.decide(cs.by_companyfacts(check, exact), ()).flags == (cs.STATEMENTS_AGREE,)
    off = cs.CompanyfactsRow(row.concept, 488_600_000, row.accession)
    assert cs.by_companyfacts(check, off).outcome == "disagree"
    assert cs.companyfacts_precision(488_500_000) == 100_000
    assert cs.companyfacts_precision(488_476_203) == 1


@pytest.mark.parametrize("value", [500_000_000, 490_000_000, 489_000_000])
def test_a_round_companyfacts_row_far_from_the_cover_is_a_disagreement(value):
    """CONTRACT (direct inputs, stated: TECK's real cover beside invented companyfacts rows): the trailing zeros of an
    exact round row read as its precision, so 500,000,000 looked rounded at the hundred million and TECK's 488,476,203
    (2.4% below it) "agreed, rounded". A rounded match is now also within 0.1% of the cover
    (``CF_ROUNDED_MAX_GAP``): these rows disagree, and no value is offered; TECK's real row still agrees as rounded.
    """
    _cover, _counts, check, _verdict = _own("TECK")
    row = cs.CompanyfactsRow("ifrs-full:NumberOfSharesOutstanding", value, "0000886986-26-000004")
    checked = cs.by_companyfacts(check, row)
    assert checked.outcome == "disagree" and checked.rounded is None
    verdict = cs.decide(checked, ())
    assert verdict.flags == (cs.STATEMENTS_DISAGREE,) and verdict.offer is None
    real = cs.CompanyfactsRow(row.concept, 488_500_000, row.accession)
    assert cs.by_companyfacts(check, real).rounded == 100_000


@pytest.mark.parametrize(
    "name,asof,value,flags",
    [
        ("PHG", date(2025, 12, 31), 951_288_934, ["stale-cover", cs.STATEMENT_NET_OFFERED]),
        ("ELVR", date(2026, 6, 30), 193_020_849, [cs.STATEMENT_NET_OFFERED]),
        (
            "MOLN",
            date(2025, 12, 31),
            None,
            ["stale-cover", cs.COVER_UNCONFIRMED, cs.OWN_SHARES_HELD],
        ),
        (
            "MNSO",
            date(2025, 12, 31),
            None,
            ["stale-cover", cs.COVER_UNCONFIRMED, cs.OWN_SHARES_HELD],
        ),
        ("MATH", _FY26, 47_113_236, ["stale-cover", cs.COVER_UNCONFIRMED]),
    ],
    ids=lambda v: v if isinstance(v, str) else "",
)
def test_the_annual_candidate_on_the_own_held_covers(name, asof, value, flags):
    """The whole annual candidate (each of these cuts gives the same candidate as its full document)."""
    f = _candidate(name, asof)
    assert f.value == value
    assert f.flags == ["annual-cover", *flags]


# --- held shares beside a summed or lettered cover, and beside a companyfacts row (PR #769 review) --------------------
#
# CONTRACT (direct inputs, stated): no real instance of these shapes was found in the dev cache (the scan is in the
# report). Each figure is a statement count with a passage of its own; the shapes are the reviewer's.

_ASOF = date(2025, 12, 31)
_OUT = "CommonStockSharesOutstanding"
_ISS = "CommonStockSharesIssued"
_TSY = "TreasuryStockCommonShares"


def _sc(key: str, concept: str, value: float, decimals: int | None = None) -> cs.StatementCount:
    member = f"us-gaap:CommonClass{key}Member" if key else None
    shown = f"{value:,.0f}"
    passage = cs.LocatedPassage(
        kind="balance-sheet",
        source_ref="https://example.invalid/contract",
        anchor=concept,
        excerpt=f"{concept} {key or 'total'} {shown}",
    )
    return cs.StatementCount(key, member, concept, value, shown, decimals, passage)


def _counts(out: dict, iss: dict | None = None, held: tuple = ()) -> cs.StatementCounts:
    return cs.StatementCounts(
        _ASOF,
        {k: _sc(k, _OUT, v) for k, v in out.items()},
        {k: _sc(k, _ISS, v) for k, v in (iss or {}).items()},
        held=tuple(_sc(k, _TSY, v) for k, v in held),
    )


_ONE = (cs.CoverClass("", "common stock", 100_000_000),)
_AB = (cs.CoverClass("A", "Class A", 90_000_000), cs.CoverClass("B", "Class B", 10_000_000))
_WITHHELD = (cs.COVER_UNCONFIRMED, cs.OWN_SHARES_HELD)


_EQUAL_ISSUED = {"A": 90_000_000, "B": 10_000_000}


@pytest.mark.parametrize(
    "cover,iss",
    [
        # the reviewer's shape: one count = A 90M + B 10M, 5M treasury on A, no issued count
        (_ONE, None),
        (_AB, None),  # the same held count beside a lettered cover
        # the outstanding tag is the issued count itself (MOLN's shape, on a class)
        (_ONE, _EQUAL_ISSUED),
        (_AB, _EQUAL_ISSUED),
    ],
    ids=["summed-no-issued", "lettered-no-issued", "summed-issued-equal", "lettered-issued-equal"],
)
def test_held_shares_on_a_class_inside_the_cover_withhold_the_agreement(cover, iss):
    """Treasury tagged on Class A, a class the cover's count is made of: the agreeing outstanding figure may include
    it, and nothing printed shows it does not, so the cover is not confirmed (no value, nothing netted).
    """
    counts = _counts({"A": 90_000_000, "B": 10_000_000}, iss, held=(("A", 5_000_000),))
    check = cs.cross_check(cover, counts)
    verdict = cs.decide(check, ())
    assert check.outcome == "unconfirmed"
    assert verdict.flags == _WITHHELD and verdict.offer is None
    assert "5,000,000" in verdict.note and "85,000,000" not in verdict.note
    assert any("5,000,000" in p.excerpt for p in verdict.passages)


@pytest.mark.parametrize("cover", [_ONE, _AB], ids=["summed", "lettered"])
@pytest.mark.parametrize("issued_a", [95_000_000, 97_000_000], ids=["exact-net", "net"])
def test_an_issued_count_above_the_outstanding_one_keeps_the_agreement(cover, issued_a):
    """Issued A above outstanding A: the filing prints a net outstanding count, so the agreement stands. The difference
    need not be the held count (CPA's 10-K: 4,029,373 issued less outstanding beside 3,919,559 treasury shares).
    """
    counts = _counts(
        {"A": 90_000_000, "B": 10_000_000},
        {"A": issued_a, "B": 10_000_000},
        held=(("A", 5_000_000),),
    )
    check = cs.cross_check(cover, counts)
    assert check.outcome == "agree"
    assert cs.decide(check, ()).flags == (cs.STATEMENTS_AGREE,)


@pytest.mark.parametrize(
    "iss", [None, {"A": 97_000_000}], ids=["no-issued", "a-class-without-issued"]
)
def test_undimensioned_treasury_beside_a_lettered_cover_withholds_the_agreement(iss):
    """Treasury tagged with no class beside a lettered cover whose classes agree: which class holds it is not said, and
    nothing shows the agreeing figures are net of it (no issued count for some class)."""
    counts = _counts({"A": 90_000_000, "B": 10_000_000}, iss, held=(("", 5_000_000),))
    check = cs.cross_check(_AB, counts)
    verdict = cs.decide(check, ())
    assert check.outcome == "unconfirmed" and verdict.flags == _WITHHELD and verdict.offer is None
    assert "5,000,000" in verdict.note


@pytest.mark.parametrize(
    "iss",
    [
        _EQUAL_ISSUED,  # TIGR's shape: each class's issued count equals its outstanding one
        {"A": 95_000_000, "B": 10_000_000},  # issued above outstanding: a net count
        {"A": 97_000_000, "B": 10_000_000},
    ],
    ids=["issued-equals-outstanding", "issued-exact-net", "issued-net"],
)
def test_undimensioned_treasury_keeps_the_agreement_where_the_statements_show_it_outside(iss):
    """The exemption TIGR's and SRAD's filings rest on, kept only where the statements show it: every class has an
    issued count, equal to its outstanding count (the held shares are in neither) or above it (a net count).
    """
    counts = _counts({"A": 90_000_000, "B": 10_000_000}, iss, held=(("", 5_000_000),))
    check = cs.cross_check(_AB, counts)
    assert check.outcome == "agree"
    assert cs.decide(check, ()).flags == (cs.STATEMENTS_AGREE,)


@pytest.mark.parametrize(
    "accession,out,iss,held",
    [
        # a 10-K's balance sheet: "Class A common stock - 34,229,801 ... shares issued 30,200,428 ... outstanding",
        # "Class B ... 10,938,125 ... shares issued and outstanding"; 3,919,559 treasury shares tagged with no class
        (
            "0001345105-26-000019",
            {"A": 30_200_428, "B": 10_938_125},
            {"A": 34_229_801, "B": 10_938_125},
            3_919_559,
        ),
        # a 20-F: Class A "issued: ... 566,452,058 ... outstanding: ... 565,506,375", Class B "issued and outstanding:
        # ... 45,527,793"; 116,234 repurchased shares tagged on the equity statement's treasury column
        (
            "0001140361-26-015366",
            {"A": 565_506_375, "B": 45_527_793},
            {"A": 566_452_058, "B": 45_527_793},
            116_234,
        ),
    ],
)
def test_real_lettered_covers_beside_unclassed_treasury_keep_their_agreement(
    accession, out, iss, held
):
    """The two real filings in the dev cache this rule touches (the scan is in the report), their figures as tagged:
    each prints a net outstanding count below its issued count, so the agreement stands. A first cut of the rule
    (issued = outstanding + held, exactly) withheld both."""
    cover = tuple(cs.CoverClass(k, f"Class {k}", v) for k, v in out.items())
    check = cs.cross_check(cover, _counts(out, iss, held=(("", held),)))
    assert check.outcome == "agree", accession
    assert cs.decide(check, ()).flags == (cs.STATEMENTS_AGREE,)


def test_tigr_and_srad_keep_their_readings():
    """The real filings behind the exemption: TIGR's lettered cover beside its undimensioned 10,429,305 treasury stays a
    disagreement (its cover is above the statements), and SRAD (no held count) still agrees, its wording withholding
    the value."""
    assert _run("TIGR")[2].outcome == "disagree"
    _cover, counts, check, _wording, verdict = _run("SRAD")
    assert counts.held == () and check.outcome == "agree"
    assert verdict.flags == (cs.STATEMENTS_AGREE, cs.COVER_INCLUDES_NONOUTSTANDING)


@pytest.mark.parametrize("cover_value", [100_000_000, 99_996_203], ids=["exact", "rounded"])
def test_held_shares_stop_a_companyfacts_agreement(cover_value):
    """The document tags no outstanding count, only 5M treasury shares; companyfacts' row from the same filing equals
    the cover (exactly, or as rounded). Before, the row confirmed the cover and dropped the held evidence: the same
    wrong outcome by another route. Now it is ``own-shares-held``: no value, the row and the held count quoted.
    """
    cover = (cs.CoverClass("", "common stock", cover_value),)
    blind = cs.cross_check(cover, _counts({}, held=(("", 5_000_000),)))
    assert blind.outcome == "unconfirmed" and blind.evidence
    row = cs.CompanyfactsRow(
        "us-gaap:CommonStockSharesOutstanding", 100_000_000, "0000000000-26-000001"
    )
    # without the held count the row confirms the cover (exactly, or as rounded)
    assert cs.by_companyfacts(cs.cross_check(cover, _counts({})), row).outcome == "agree"
    checked = cs.by_companyfacts(blind, row)
    verdict = cs.decide(checked, ())
    assert checked.outcome == "unconfirmed" and checked.companyfacts == row
    assert verdict.flags == _WITHHELD and verdict.offer is None
    assert "0000000000-26-000001" in verdict.note and "5,000,000" in verdict.note
    # a contradicting row still disagrees
    off = cs.CompanyfactsRow(row.concept, 120_000_000, row.accession)
    assert cs.by_companyfacts(blind, off).outcome == "disagree"


def test_a_disagreeing_companyfacts_row_keeps_the_held_evidence():
    """CONTRACT (direct inputs, stated; the review's nit): a companyfacts row that contradicts the cover dropped the
    held counts the document tags, so the steward saw the disagreement without them. They stay quoted.
    """
    blind = cs.cross_check(_ONE, _counts({}, held=(("", 5_000_000),)))
    row = cs.CompanyfactsRow(
        "us-gaap:CommonStockSharesOutstanding", 120_000_000, "0000000000-26-000001"
    )
    checked = cs.by_companyfacts(blind, row)
    verdict = cs.decide(checked, ())
    assert checked.outcome == "disagree" and verdict.offer is None
    assert "5,000,000" in verdict.note
    assert any("5,000,000" in p.excerpt for p in verdict.passages)
