"""An annual cover's count checked against the same filing's financial statements (steward W2, S21).

Every case is a real 20-F from the EDGAR cache, cut down (``fixtures/sec_extractor/annual/steward-w2/``, its README
lists each cache key and what it pins); each cut was checked to give the same result as its full document. The
expected values are the steward's verified ones (GRFS 680,575,312, BULL 523,450,709, TOYO 36,712,040) or the
filing's own figures, read by hand from the passages these tests also assert. OFFLINE: no network, no database.
"""

from __future__ import annotations

import re
from datetime import date
from functools import cache
from pathlib import Path

import pytest

from ingest.edgar import cover_statements as cs
from ingest.edgar import inline_xbrl as ix
from ingest.edgar.annual_shares import _COVER_INSTRUCTION_ALT_RE, _COVER_INSTRUCTION_RE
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
    ("VIK", None, "agree", (), "cover"),
    ("ZEPP", None, "agree", (), "cover"),
    ("SRAD", None, "agree", (cs.COVER_INCLUDES_NONOUTSTANDING,), None),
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
    """ZEPP's "excluding ... reserved for future issuances ... and treasury" is the net form. Every earlier annual
    cover fixture (CAJPY's "including 17,371,450 ADSs", CRLBF's "issued and outstanding", NVS, the 40-Fs) reads
    clean too."""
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
        assert cs.cover_wording(_segment(text)) == (), p.name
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
