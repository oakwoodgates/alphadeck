"""An annual cover's "outstanding" count, checked against the same filing's financial statements (steward W2, S21).

A 20-F or 40-F cover often states ISSUED shares, treasury included, under the word "outstanding": GRFS's cover is its
issued capital (the equity note's "Movement in outstanding shares" nets 3,778,222 A and 3,201,374 B of treasury), BULL's
Class A cover is its issued count (the balance sheet nets 1,124,485 treasury), TOYO's includes 1,046,957 unvested
restricted shares. The financial statements are the second source rule zero asks for: a cover count is confirmed only
when they agree (``docs/EXTRACTOR_ANNUAL.md``, "The annual-cover path").

WHERE THE STATEMENT FIGURES COME FROM: the annual document's own inline XBRL, already fetched for the cover. The
statements tag the outstanding and issued counts at the period end (``us-gaap:CommonStockSharesOutstanding``,
``CommonStockSharesIssued``, ``ifrs-full:NumberOfSharesOutstanding``, ``NumberOfSharesIssued``), one per class member.
companyfacts drops dimensioned facts, so a multi-class filer looks untagged there; the document is read instead. Only
an undimensioned fact or one with a single member on a class axis counts (an equity-statement column, a parent-only
table or a second axis is another question), and only with its located passage (no passage, no figure).

THE OUTCOMES (``cross_check``), per cover class paired with the statement's class by its key (``class_key``):

- ``agree``: every class's outstanding figure equals the cover at the statement's printed precision (VIK's statements
  print to the thousand). The cover is confirmed, flagged ``statements-agree``: the only way an annual cover meets
  the annual share-count rule (``domain.platform_values.annual_shares_auto_eligible``).
- ``reconciled``: a class differs, and the filing explains it: the cover equals that class's tagged ISSUED count and
  the outstanding count is below it. The statements' outstanding figure per class is offered (``net``), flagged
  ``statement-net-offered``. Never computed: issued minus treasury is not subtracted here, the filing's own
  outstanding figure is read (rule zero).
- ``disagree``: a class differs and the issued count does not explain it, flagged ``statements-disagree``, no value
  offered. TIGR's cover is 167,672,496 Class A above a balance sheet whose issued and outstanding counts are equal;
  PRE's balance sheet tags last year's Class A count at this year's date (its share-capital note says otherwise), and
  the two look the same in the tags, so neither offers the statement figure.
- ``unconfirmed``: no statement figure for some class, flagged ``cover-unconfirmed``; the cover is offered as before,
  for the steward to confirm, never applied on its own. When the document tags no outstanding count at all,
  companyfacts' undimensioned row from the same accession may confirm or contradict it (``by_companyfacts``), never
  be offered.

A one-count cover pairs with an undimensioned figure, the sum of two or more lettered classes, or the SOLE class member
the statements tag (PHG and ELVR: ``OrdinarySharesMember`` alone), never beside an ADR line (ASX) or when that figure
equals a held count (ASND tags its own 597,096 shares as outstanding). ``NumberOfSharesIssuedAndFullyPaid`` is an issued
count.

OWN-HELD SHARES (S38, S42, S43; ``_own_shares``), EVIDENCE ONLY: held counts (treasury, subsidiaries, trusts, standard
or company tags such as ``stvn:NumberOfTreasuryShares``; a unit of shares and a positive value required, so MATH's
454,283 dollars is never one) and the equity statement's columns (``ComponentsOfEquityAxis``: issued and treasury,
which MATH, MOLN and HCM tag under outstanding-looking concepts). They never confirm a cover and never give a value:

- ``own-shares-held``: held shares above zero beside a cover equal to an issued figure, or beside an outstanding tag
  that is itself the issued figure (MOLN, whose ``statements-agree`` it withdraws). No value; nothing netted. A
  one-count cover reads the held counts tagged on the sole class member it pairs with too, and an agreeing outstanding
  figure with held shares on its own class and no issued count beside it is no confirmation either (ELVR's 20-F for
  June 2025: 250,000,000 treasury shares on ``OrdinarySharesMember``, inside its 11,543,296,014 cover).
- TIE-OUT: every class that differs equals a statement count less one held count EXACTLY (FUTU, XP): ``unconfirmed``
  with the arithmetic in the note, never ``statements-disagree``, and the difference is never offered.
- An equity-statement issued count explains a gap only when the filing also tags the gap as held shares (PHG); RDY's
  opening-of-year outstanding tag stays a disagreement.
- Employee-trust counts flag, never tie out (the filing's own outstanding figure may not leave them out: HCM, GSK).

``by_companyfacts`` gives companyfacts' row the printed-precision allowance a document figure gets, read from the
row's trailing zeros (TECK's 488,500,000); a rounded match flags ``statements-agree-rounded``, never the
confirmation, and only within ``CF_ROUNDED_MAX_GAP`` (0.1%) of the cover: an exact round row (500,000,000) is not
rounding at the hundred million, and a wider gap is a disagreement.

THE COVER'S OWN WORDS (``cover_wording``): "inclusive of ... treasury" (SRAD), "including ... held by the registrant
and its consolidated subsidiaries" (ASND), "including ... unvested restricted shares" (TOYO), "includes ... held in
escrow" (LZM) say the count is not all outstanding. They flag ``cover-includes-nonoutstanding`` even when the
statements agree (SRAD's tags equal its cover), and the cover is then not offered. "excluding ..." (ZEPP, GDS) is the
net form and never flags; neither does "issued and outstanding" (BULL, PRE).

``decide`` turns the outcome and the wording into flags, the value to offer and the note. Pure and deterministic:
regular expressions and the inline facts, no model (invariant 3), every figure with its passage (invariant 6). The
caller sets the tier.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import date
from typing import Literal

from domain.extraction import LocatedPassage
from ingest.edgar import inline_xbrl as ix
from ingest.edgar.converts import clean_filing_text

# the one flag that marks a confirmation, not a doubt: the annual share-count rule
# (``domain.platform_values.annual_shares_auto_eligible``) requires it
STATEMENTS_AGREE = "statements-agree"
COVER_UNCONFIRMED = "cover-unconfirmed"
STATEMENTS_DISAGREE = "statements-disagree"
STATEMENT_NET_OFFERED = "statement-net-offered"
COVER_INCLUDES_NONOUTSTANDING = "cover-includes-nonoutstanding"
STATEMENT_COUNT_CONFLICT = "statement-count-conflict"
# the classes read from the printed cover do not sum to what the cover's own inline XBRL tags (the caller's check)
COVER_TAGS_DISAGREE = "cover-tags-disagree"
# a lettered class the statements count as outstanding that the cover does not name: the count may leave it out
STATEMENT_CLASS_NOT_ON_COVER = "statement-class-not-on-cover"

# the filing tags shares it holds itself (treasury, subsidiaries, trusts) beside a cover equal to its issued count: the
# cover is not the outstanding count, and nothing is netted here (S38, S42, S43)
OWN_SHARES_HELD = "own-shares-held"
# companyfacts' row equals the cover only at the place the row looks rounded at (TECK's 488,500,000): not exact
# evidence, so never the flag the annual share-count rule reads
STATEMENTS_AGREE_ROUNDED = "statements-agree-rounded"

OUTSTANDING_CONCEPTS = frozenset({"CommonStockSharesOutstanding", "NumberOfSharesOutstanding"})
ISSUED_CONCEPTS = frozenset(
    {"CommonStockSharesIssued", "NumberOfSharesIssued", "NumberOfSharesIssuedAndFullyPaid"}
)
# the class axes a share count is tagged on (us-gaap, IFRS); the same set ``annual_shares`` reads the cover by
_CLASS_AXES = frozenset({"StatementClassOfStockAxis", "ClassesOfShareCapitalAxis"})
# The equity-statement axes. A column of them carries ISSUED counts under outstanding-looking tags (MATH, MOLN, HCM), so
# it is EVIDENCE only: its issued-capital or share column gives an issued figure, its treasury column a held one; it
# never confirms a cover and never reconciles one.
_EQUITY_AXES = frozenset({"ComponentsOfEquityAxis", "StatementEquityComponentsAxis"})
_EQUITY_ISSUED_MEMBERS = frozenset(
    {"IssuedCapitalMember", "OrdinarySharesMember", "CommonStockMember"}
)
_EQUITY_HELD_MEMBERS = frozenset(
    {"TreasurySharesMember", "TreasuryStockMember", "TreasuryStockCommonMember"}
)
# Own-held share counts, by the concept's local name (standard or a company's extension: ``stvn:NumberOfTreasuryShares``,
# ``bti:TreasurySharesRepurchasedAndNotCancelled``, ``xp:NumberOfSharesHeldInTreasury``). Read only with a unit of
# shares (``_is_shares_unit``): IFRS ``TreasuryShares`` is an amount of money, and MATH's 454,283 is one.
_HELD_CONCEPT_RE = re.compile(
    r"Treasury|SharesInEntityHeldBy|HeldByEmployeeBenefitTrust|HeldInTrust|EmployeeBenefitTrust"
)
# an amount, or a movement in the year (ASND's ``IncreaseDecreaseInTreasurySharesAcquiredFromThirdParties``)
_HELD_NOT_RE = re.compile(
    # BTI's ``TreasurySharesRepurchasedAndNotCancelled`` is a balance, so "repurchased" is not a movement word here
    r"Value|Amount|Cost|Price|Percentage|Ratio|Reserve|IncreaseDecrease|Acquired|(?<!re)Purchased|Sold|Reissued"
    r"|Granted|Transferred",
    re.I,
)
# a held count that sits with an employee trust: evidence for the flag, never a tie-out (the filing's own outstanding
# figure may or may not leave it out: HCM, GSK)
_TRUST_RE = re.compile(r"Trust|EmployeeBenefit|Esop|ShareOwnershipPlan", re.I)
# Members never compared: an ADR line, warrants, a fully diluted figure, exchangeable units. A preferred or preference
# member stays: GRFS tags its Class B common shares ``ifrs-full:PreferenceSharesMember``.
_NOT_COMPARED = frozenset(
    {
        "an ADR line, a subset of the ordinary shares",
        "warrants",
        "a fully diluted figure",
        "exchangeable units",
    }
)
_ADR_LINE = "an ADR line, a subset of the ordinary shares"
# the key of a held count tagged on an axis that is not a class or equity column
_OTHER_AXIS = "\x00other-axis"
_LETTER_KEY_RE = re.compile(r"[A-Z]\d*")

# the raw window a statement figure's passage is cleaned from, first size and how often it may double (a table's
# markup is mostly tags), and the excerpt shown around the figure
_RAW_BEFORE = 4_000
_RAW_AFTER = 2_000
_RAW_GROWTH = 8
_EXCERPT_BEFORE = 240
_EXCERPT_AFTER = 160

Outcome = Literal["agree", "reconciled", "disagree", "unconfirmed"]


@dataclass(frozen=True)
class CoverClass:
    """One count on the cover: ``key`` is its class key (``class_key``; the empty string for a single total count)."""

    key: str
    label: str
    value: float


@dataclass(frozen=True)
class StatementCount:
    """One outstanding or issued figure from the statements: its class key, the tagged concept and member, the value,
    the text as printed, its precision (``decimals``: None is exact) and the passage that shows it.
    """

    key: str
    member: str | None
    concept: str
    value: float
    shown: str
    decimals: int | None
    passage: LocatedPassage
    # the class figures a summed total is made of (``_letter_total``), each with its own passage
    parts: tuple[StatementCount, ...] = ()


@dataclass(frozen=True)
class StatementCounts:
    """Every usable statement figure at one instant, by class key. ``conflicts`` names the keys tagged with two
    different values (no reading for them); ``unlocated`` the keys whose figure has no passage."""

    asof: date
    outstanding: dict[str, StatementCount]
    issued: dict[str, StatementCount]
    conflicts: tuple[str, ...] = ()
    unlocated: tuple[str, ...] = ()
    # EVIDENCE ONLY (never a confirmation, never a value offered): the shares the company holds itself, by class key
    # ("" undimensioned or an equity statement's treasury column), each a positive count with a unit of shares and a
    # passage; and the equity statement's issued figure ("", ``_EQUITY_AXES``)
    held: tuple[StatementCount, ...] = ()
    equity_issued: StatementCount | None = None
    # the class axis carries an ADR line beside the ordinary member, so a lone ordinary member may be the ADSs'
    # underlying shares (ASX: 157,164,000 ADSs, 314,328,000 ordinary): never the sole class figure
    adr_line: bool = False


@dataclass(frozen=True)
class Pair:
    """One cover class beside the statements' figures for it. ``agrees`` is None when there is no outstanding
    figure; ``explained`` is True when the cover equals the issued figure and the outstanding one is below it.
    """

    cover: CoverClass
    outstanding: StatementCount | None
    issued: StatementCount | None
    agrees: bool | None
    explained: bool = False
    # the tagged own-held count that equals the gap, when the issued figure came from the equity statement
    # (``_equity_explains``)
    gap_held: StatementCount | None = None


@dataclass(frozen=True)
class CrossCheck:
    outcome: Outcome
    pairs: tuple[Pair, ...]
    # the per-class outstanding figures, offered on ``reconciled`` only
    net: tuple[CoverClass, ...] | None = None
    conflicts: tuple[str, ...] = ()
    # the statements' total when the cover classes were compared as a whole (a total-only statement)
    total: StatementCount | None = None
    # the companyfacts row that confirmed or contradicted the cover when the document tags no outstanding count
    # (``by_companyfacts``)
    companyfacts: CompanyfactsRow | None = None
    # lettered classes the statements count as outstanding that the cover does not name (DCX's 1,334 Class B)
    extra: tuple[StatementCount, ...] = ()
    # the own-held counts tagged beside a cover that equals the issued count (``OWN_SHARES_HELD``), the issued figure
    # it equals, and the classes whose cover equals a statement count less a held one EXACTLY (``TieOut``)
    held: tuple[StatementCount, ...] = ()
    issued_seen: StatementCount | None = None
    tie_outs: tuple[TieOut, ...] = ()
    # companyfacts' row agreed only at the place it looks rounded at (``by_companyfacts``)
    rounded: float | None = None
    # held and issued figures quoted for the steward when the cover equals neither (ASX), never used; the held ones
    # among them, which stop a companyfacts row from confirming the cover (``by_companyfacts``)
    evidence: tuple[StatementCount, ...] = ()
    evidence_held: tuple[StatementCount, ...] = ()


@dataclass(frozen=True)
class TieOut:
    """A class whose cover equals a statement count (``base``: its outstanding or issued figure) less a tagged held
    count EXACTLY (FUTU: 910,287,362 less 144,498,392 treasury is its cover's 765,788,970). The arithmetic is shown;
    the difference is never offered (rule zero: a net figure is offered only when the filing prints it).
    """

    pair: Pair
    base: StatementCount
    held: StatementCount


@dataclass(frozen=True)
class CompanyfactsRow:
    """An undimensioned outstanding-share row of companyfacts, filed with this very annual filing."""

    concept: str
    value: float
    accession: str


@dataclass(frozen=True)
class WordingHit:
    """Cover wording that says the count includes shares that are not outstanding: its category and the quote."""

    category: str
    quote: str


@dataclass(frozen=True)
class Verdict:
    """What the cover check decides: the flags to add, what to offer (``"cover"``, ``"net"`` or None for no value),
    the note sentences and the statement passages."""

    flags: tuple[str, ...]
    offer: Literal["cover", "net"] | None
    note: str
    passages: tuple[LocatedPassage, ...] = field(default=())


# ---------------------------------------------------------------------------------------------------------------
# reading
# ---------------------------------------------------------------------------------------------------------------


def class_key(member: str | None) -> str:
    """The key a cover class and a statement class are paired by: the class letter (A, B, A1) when the member names
    one, else the member's local name, and the empty string for an undimensioned count. XP tags its cover
    ``ClassACommonShareMember`` and its statements ``ClassACommonSharesMember``; both give A.

    TO BE REPLACED at the W1 wiring by the share-class match in ``ingest/edgar/class_economics.py``, so the cover's
    printed classes and its tagged ones are paired by one rule."""
    return ix.class_key(member)


def _class_member(c: ix.Context) -> tuple[bool, str | None]:
    """(usable, member): an undimensioned context, or one with a single member on a class axis that is compared."""
    if c.other_axis:
        return False, None
    if not c.members:
        return True, None
    if len(c.members) != 1 or c.members[0][0] not in _CLASS_AXES:
        return False, None
    member = c.members[0][1]
    return ix.set_aside_reason(member) not in _NOT_COMPARED, member


def read_cover_classes(raw: str, asof: date) -> tuple[CoverClass, ...] | None:
    """The cover's tagged counts at ``asof`` (``dei:EntityCommonStockSharesOutstanding``): one per class member when
    the cover tags classes, else the single undimensioned count. None when there is none, or a class is tagged twice
    with two figures."""
    ctx = ix.read_contexts(raw)
    by_key: dict[str, CoverClass] = {}
    total: CoverClass | None = None
    for f in ix.read_facts(raw, frozenset({ix.COVER_CONCEPT}), ctx):
        if f.context.instant != asof or f.value is None:
            continue
        usable, member = _class_member(f.context)
        if not usable:
            continue
        if member is None:
            if total is not None and total.value != f.value:
                return None
            total = CoverClass("", "common stock", f.value)
            continue
        key = class_key(member)
        seen = by_key.get(key)
        if seen is not None and seen.value != f.value:
            return None
        by_key[key] = CoverClass(key, ix.member_label(member), f.value)
    if by_key:
        return tuple(by_key.values())
    return (total,) if total is not None else None


def _statement_passage(raw: str, f: ix.InlineFact, source_ref: str) -> LocatedPassage | None:
    """The cleaned text around the fact, cut from a raw window snapped to tag boundaries; None when the printed
    figure is not found where the fact sits (a hidden fact, or text the cleaner drops)."""
    if not f.shown:
        return None
    pat = re.compile(rf"(?<![\d.,]){re.escape(f.shown)}(?![\d]|[.,]\d)")
    back, ahead = _RAW_BEFORE, _RAW_AFTER
    for _ in range(_RAW_GROWTH):
        lo = max(0, f.offset - back)
        start = raw.rfind(">", 0, lo) + 1 if lo else 0
        end = raw.find("<", min(len(raw), f.offset + ahead))
        end = len(raw) if end < 0 else end
        before = clean_filing_text(raw[start : f.offset])
        text = clean_filing_text(raw[start:end])
        hit = pat.search(text, max(0, len(before) - 5))
        if hit is None or hit.start() > len(before) + 200:
            return None
        # grow the window until the excerpt is whole on both sides (a table's markup is mostly tags), so the
        # excerpt depends on the text, never on how much markup surrounds it
        short_before = hit.start() < _EXCERPT_BEFORE and start > 0
        short_after = len(text) - hit.end() < _EXCERPT_AFTER and end < len(raw)
        if not (short_before or short_after):
            break
        back, ahead = back * 2 if short_before else back, ahead * 2 if short_after else ahead
    excerpt = text[max(0, hit.start() - _EXCERPT_BEFORE) : hit.end() + _EXCERPT_AFTER].strip()
    return LocatedPassage(
        kind="statements", source_ref=source_ref, anchor=f.shown, excerpt=f"… {excerpt} …"
    )


_HIDDEN_RE = re.compile(r"<(?:[\w-]+:)?hidden\b[^>]*>(.*?)</(?:[\w-]+:)?hidden\s*>", re.S | re.I)


def _hidden_spans(raw: str) -> list[tuple[int, int]]:
    """The ``ix:hidden`` blocks of the document: tagged facts the reader never sees printed there."""
    return [m.span() for m in _HIDDEN_RE.finditer(raw)]


def _in_spans(offset: int, spans: list[tuple[int, int]]) -> bool:
    return any(a <= offset < b for a, b in spans)


def _is_shares_unit(unit: str) -> bool:
    """A unit measured in shares alone (``xbrli:shares``), never money or a ratio."""
    return "/" not in unit and unit.rsplit(":", 1)[-1].lower() == "shares"


def _equity_column(c: ix.Context) -> str | None:
    """The member's local name when the context's only dimension is an equity-statement axis, else None."""
    if c.other_axis or len(c.members) != 1 or c.members[0][0] not in _EQUITY_AXES:
        return None
    return c.members[0][1].rsplit(":", 1)[-1]


def _evidence(
    raw: str, ctx: dict[str, ix.Context], asof: date, source_ref: str, hidden: list[tuple[int, int]]
) -> tuple[tuple[StatementCount, ...], StatementCount | None]:
    """The own-held counts and the equity statement's issued figure at ``asof`` (``StatementCounts``): positive,
    measured in shares, printed where tagged (a passage). An equity issued figure tagged with two values is not read.
    """
    units = ix.read_units(raw)
    held: dict[tuple[str, str, float], StatementCount] = {}
    issued: dict[float, StatementCount] = {}
    issued_values: set[float] = set()
    for f in ix.read_facts(raw, None, ctx):
        c = f.context
        if c.instant != asof or f.value is None or f.value <= 0:
            continue
        if not _is_shares_unit(units.get(f.unit, f.unit)):
            continue
        column = _equity_column(c)
        counting = f.concept in OUTSTANDING_CONCEPTS or f.concept in ISSUED_CONCEPTS
        is_held = bool(_HELD_CONCEPT_RE.search(f.concept)) and not _HELD_NOT_RE.search(f.concept)
        if column is not None and column in _EQUITY_HELD_MEMBERS and (counting or is_held):
            key = ""
        elif column is not None and column in _EQUITY_ISSUED_MEMBERS and counting:
            issued_values.add(f.value)
            if f.value not in issued and not _in_spans(f.offset, hidden):
                p = _statement_passage(raw, f, source_ref)
                if p is not None:
                    issued[f.value] = StatementCount(
                        "", c.members[0][1], f.concept, f.value, f.shown, f.decimals, p
                    )
            continue
        elif is_held:
            usable, member = _class_member(c)
            # a held count on another axis (PHG's treasury shares for share plans, on a repurchase-program axis) is
            # kept apart: it may only corroborate a gap (``_equity_explains``), never stand for a class
            key = class_key(member) if usable else _OTHER_AXIS
        else:
            continue
        slot = (key, f.concept, f.value)
        if slot in held or _in_spans(f.offset, hidden):
            continue
        p = _statement_passage(raw, f, source_ref)
        if p is not None:
            member = c.members[0][1] if c.members else None
            held[slot] = StatementCount(key, member, f.concept, f.value, f.shown, f.decimals, p)
    one = issued[next(iter(issued_values))] if len(issued_values) == 1 and issued else None
    return tuple(held.values()), one


def read_statement_counts(raw: str, asof: date, source_ref: str) -> StatementCounts:
    """The statements' outstanding and issued figures at ``asof``, by class key (see the module docstring), and the
    own-held and equity-statement evidence beside them (``StatementCounts``)."""
    ctx = ix.read_contexts(raw)
    values: dict[tuple[str, str], set[float]] = {}
    sites: dict[tuple[str, str], list[ix.InlineFact]] = {}
    adr_line = False
    for f in ix.read_facts(raw, OUTSTANDING_CONCEPTS | ISSUED_CONCEPTS, ctx):
        if f.context.instant != asof or f.value is None:
            continue
        usable, member = _class_member(f.context)
        if not usable:
            ms = f.context.members
            if len(ms) == 1 and ms[0][0] in _CLASS_AXES:
                adr_line = adr_line or ix.set_aside_reason(ms[0][1]) == _ADR_LINE
            continue
        kind = "outstanding" if f.concept in OUTSTANDING_CONCEPTS else "issued"
        k = (kind, class_key(member))
        values.setdefault(k, set()).add(f.value)
        sites.setdefault(k, []).append(f)
    hidden = _hidden_spans(raw)
    held, equity_issued = _evidence(raw, ctx, asof, source_ref, hidden)
    out: dict[str, StatementCount] = {}
    iss: dict[str, StatementCount] = {}
    conflicts: set[str] = set()
    unlocated: set[str] = set()
    for (kind, key), vals in values.items():
        if len(vals) > 1:
            conflicts.add(key)
            continue
        # the passage is where the filing prints the figure: a fact tagged only in the hidden header (VNET's Class C)
        # has no printed place, so no passage and no figure
        printed = [g for g in sites[(kind, key)] if not _in_spans(g.offset, hidden)]
        located = ((g, _statement_passage(raw, g, source_ref)) for g in printed)
        f, passage = next(((g, p) for g, p in located if p is not None), (None, None))
        if f is None or passage is None:
            unlocated.add(key)
            continue
        member = next((m for _, m in f.context.members), None)
        (out if kind == "outstanding" else iss)[key] = StatementCount(
            key, member, f.concept, float(f.value or 0.0), f.shown, f.decimals, passage
        )
    for key in conflicts:
        out.pop(key, None)
        iss.pop(key, None)
    return StatementCounts(
        asof,
        out,
        iss,
        tuple(sorted(conflicts)),
        tuple(sorted(unlocated)),
        held=held,
        equity_issued=equity_issued,
        adr_line=adr_line,
    )


# ---------------------------------------------------------------------------------------------------------------
# comparing
# ---------------------------------------------------------------------------------------------------------------


def same_at_precision(cover: float, s: StatementCount) -> bool:
    """Does the cover figure equal the statement figure at the precision the statement printed it at? Exact when the
    statement is exact; else the cover rounded half up to the statement's unit (VIK: 317,907,301 is 317,907,000 to
    the thousand)."""
    if s.decimals is None or s.decimals >= 0:
        return cover == s.value
    unit = 10 ** (-s.decimals)
    return int(cover + unit / 2) // unit * unit == int(s.value) // unit * unit


def _letter_total(counts: dict[str, StatementCount]) -> StatementCount | None:
    """The sum of two or more lettered classes (BGIN's A and B), exact figures only; None otherwise."""
    if len(counts) < 2 or not all(_LETTER_KEY_RE.fullmatch(k) for k in counts):
        return None
    if any(s.decimals is not None and s.decimals < 0 for s in counts.values()):
        return None
    parts = list(counts.values())
    return StatementCount(
        "",
        None,
        parts[0].concept,
        sum(s.value for s in parts),
        " + ".join(s.shown for s in parts),
        None,
        parts[0].passage,
        tuple(parts),
    )


def _pair(c: CoverClass, out: StatementCount | None, iss: StatementCount | None) -> Pair:
    if out is None:
        return Pair(c, None, iss, None)
    if same_at_precision(c.value, out):
        return Pair(c, out, iss, True)
    explained = iss is not None and same_at_precision(c.value, iss) and out.value < iss.value
    return Pair(c, out, iss, False, explained)


def cross_check(cover: Sequence[CoverClass], counts: StatementCounts) -> CrossCheck:
    """Pair each cover class with the statements' figures for its key and name the outcome (module docstring). A
    lettered class the statements count and the cover does not name rides as ``extra`` (flagged by ``decide``).
    """
    check = _own_shares(_cross_check(cover, counts), counts)
    if len(cover) == 1 and cover[0].key == "":
        return check
    named = {c.key for c in cover}
    extra = tuple(
        s
        for k, s in sorted(counts.outstanding.items())
        if k not in named and _LETTER_KEY_RE.fullmatch(k) and s.value > 0
    )
    return replace(check, extra=extra) if extra else check


def _held_for(counts: StatementCounts, p: Pair) -> list[StatementCount]:
    """The held counts that may belong to a class: its own (for a one-count cover, also its sole class member's,
    ``_held_keys``), then the undimensioned ones, each by concept name (XP tags its 88,650 Class A treasury shares under
    two concepts; the one shown does not depend on document order)."""
    keys = _held_keys(p)
    own = sorted((h for h in counts.held if h.key in keys), key=lambda h: (h.key, h.concept))
    return own + sorted(
        (h for h in counts.held if h.key == "" not in keys), key=lambda h: h.concept
    )


def _tie_out(p: Pair, counts: StatementCounts) -> TieOut | None:
    """The class's cover equals its outstanding or issued figure less one held count EXACTLY (no employee trust: the
    filing's own outstanding figure may not leave those out). Exact figures only."""
    for base in (p.outstanding, p.issued):
        if base is None or base.decimals is not None and base.decimals < 0:
            continue
        for h in _held_for(counts, p):
            if _TRUST_RE.search(h.concept) or (h.decimals is not None and h.decimals < 0):
                continue
            if base.value - h.value == p.cover.value:
                return TieOut(p, base, h)
    return None


def _own_shares(check: CrossCheck, counts: StatementCounts) -> CrossCheck:
    """The own-held evidence (``StatementCounts.held``), never a value:

    - TIE-OUT: a disagreement where every class that differs equals a statement count less a held one EXACTLY (FUTU,
      XP) is ``unconfirmed``, the arithmetic in the note, nothing computed offered.
    - OWN SHARES HELD: held shares above zero beside a cover equal to an issued figure (its class's, a sole class's,
      or the equity statement's), or beside an outstanding tag that itself equals the issued figure (MOLN: its
      undimensioned outstanding tag is its issued 40,374,641, with 2,962,973 treasury beside it). An ``agree`` on such
      a tag is not a confirmation: it becomes ``unconfirmed``. A ``reconciled`` cover already offers the filing's
      own outstanding figure, which leaves the held shares out, so it is not flagged.
    """
    if check.outcome == "disagree" and check.total is None and check.companyfacts is None:
        differs = [p for p in check.pairs if p.agrees is False and not p.explained]
        ties = [_tie_out(p, counts) for p in differs]
        if differs and all(t is not None for t in ties):
            check = replace(check, outcome="unconfirmed", tie_outs=tuple(t for t in ties if t))
    if check.outcome == "reconciled" or check.tie_outs:
        return check
    for p in check.pairs:
        # the held counts on the pair's own class (for a one-count cover, also on the classes its figure is made of)
        keys = _held_keys(p)
        held = sorted((h for h in counts.held if h.key in keys), key=lambda h: (h.concept, h.value))
        if not held:
            continue
        issued = [s for s in (p.issued, counts.equity_issued) if s is not None]
        if p.issued is None and p.cover.key == "":
            sole = _sole(counts.issued, counts.adr_line)
            issued = ([sole] if sole is not None else []) + issued
        hit = next((s for s in issued if same_at_precision(p.cover.value, s)), None)
        if hit is None and p.outstanding is not None and p.outstanding.key in keys:
            hit = next((s for s in issued if s.value == p.outstanding.value), None)
        outcome: Outcome = "unconfirmed" if check.outcome == "agree" else check.outcome
        if hit is not None:
            return replace(check, outcome=outcome, held=tuple(held), issued_seen=hit)
        # an equity statement's issued figure is the whole company's: it shows nothing about one class
        proof = issued if p.cover.key == "" else [s for s in (p.issued,) if s is not None]
        if (
            check.outcome == "agree"
            and p.outstanding is not None
            and p.outstanding.key in keys
            and not _net_shown(p.outstanding.value, held, proof)
        ):
            # ELVR's 20-F for June 2025: its one cover count 11,543,296,014 is the ordinary-shares outstanding tag,
            # with 250,000,000 treasury shares tagged on the same member and no issued count; its own table sums the
            # public's 11,293,296,014 and the treasury to the cover. Held shares on a class the agreeing figure counts
            # (its own, or one of the classes a summed figure is made of) and no issued count showing that figure is
            # net of them: no confirmation (a flag beats a wrong value marked correct)
            return replace(check, outcome=outcome, held=tuple(held))
    loose = sorted((h for h in counts.held if h.key == ""), key=lambda h: (h.concept, h.value))
    if (
        check.outcome == "agree"
        and loose
        and any(p.cover.key for p in check.pairs)
        and not _held_outside(check, counts, loose)
    ):
        # held shares tagged with no class beside a lettered cover: which class holds them is not said, and the
        # agreeing class figures may include them (PR #769 review). TIGR's filing shows each class's issued count equal
        # to its outstanding one, so its treasury sits in neither (``_held_outside``)
        return replace(check, outcome="unconfirmed", held=tuple(loose))
    held = sorted(
        (h for h in counts.held if h.key != _OTHER_AXIS), key=lambda h: (h.key, h.concept, h.value)
    )
    if check.outcome in ("unconfirmed", "disagree") and held:
        issued = [s for s in (counts.equity_issued,) if s is not None]
        return replace(check, evidence=tuple(issued + held), evidence_held=tuple(held))
    return check


def _net_shown(
    out: float, held: Sequence[StatementCount], issued: Sequence[StatementCount]
) -> bool:
    """Whether an issued count printed beside an agreeing outstanding figure shows it is net of the held shares: the
    issued count equals the outstanding figure plus one held count, or plus all of them (each distinct count once:
    XP tags the same 88,650 under two concepts), at the issued count's printed precision."""
    distinct = {(h.key, h.value) for h in held}
    adds = {h.value for h in held} | {sum(v for _, v in distinct)}
    return any(same_at_precision(out + v, s) for s in issued for v in adds)


def _held_outside(
    check: CrossCheck, counts: StatementCounts, held: Sequence[StatementCount]
) -> bool:
    """Whether the statements show that held shares tagged with no class sit outside a lettered cover's agreeing
    figures: every class's issued count equals its outstanding count (TIGR's balance sheet: the held shares are in
    neither), or the issued total is the outstanding total plus the held shares (``_net_shown``). With no issued count
    for some class, nothing shows it."""
    if check.total is not None:
        iss = counts.issued.get("")
        if iss is None:
            return False
        return iss.value == check.total.value or _net_shown(check.total.value, held, [iss])
    outs = [p.outstanding for p in check.pairs]
    isses = [p.issued for p in check.pairs]
    if any(o is None for o in outs) or any(i is None for i in isses):
        return False
    if all(o.value == i.value for o, i in zip(outs, isses, strict=True)):  # type: ignore[union-attr]
        return True
    total = sum(o.value for o in outs)  # type: ignore[union-attr]
    distinct = {(h.key, h.value) for h in held}
    adds = {h.value for h in held} | {sum(v for _, v in distinct)}
    return any(total + v == sum(i.value for i in isses) for v in adds)  # type: ignore[union-attr]


def _held_keys(p: Pair) -> set[str]:
    """The class keys whose held counts are read beside a pair: its own; for a one-count cover (key "") also the class
    member its figures came from (``_one_count_figures``: a sole class, whose held shares are tagged on that member),
    and each class a summed figure is made of (cover 100M = Class A 90M + Class B 10M, treasury tagged on Class A).
    """
    keys = {p.cover.key}
    if p.cover.key == "":
        figures = [s for s in (p.outstanding, p.issued) if s is not None]
        # a summed figure (``_letter_total``) is made of its classes: held shares on any of them count
        keys |= {x.key for s in figures for x in (s, *s.parts)}
    return keys - {_OTHER_AXIS}


def _sole(counts: dict[str, StatementCount], adr_line: bool) -> StatementCount | None:
    """The one class-member figure when the statements tag exactly one class with a count above zero (PHG and ELVR
    tag ``NumberOfSharesOutstanding`` on ``OrdinarySharesMember`` alone); None beside an ADR line (``adr_line``).
    """
    if adr_line:
        return None
    named = [s for k, s in counts.items() if k and s.value > 0]
    return named[0] if len(named) == 1 else None


def _one_count_figures(
    counts: StatementCounts,
) -> tuple[StatementCount | None, StatementCount | None]:
    """The outstanding and issued figures a one-count cover (key "") is paired with: the undimensioned figure, else
    the sum of two or more lettered classes (``_letter_total``), else the sole class member (``_sole``); the issued
    figure of a sole class is that class's."""
    out = counts.outstanding.get("") or _letter_total(counts.outstanding)
    if out is None:
        out = _sole(counts.outstanding, counts.adr_line)
        # ASND tags its 597,096 own shares as outstanding on the ordinary member, and the same figure as treasury: a
        # sole figure equal to a held count is the held shares, never the class
        if out is not None and any(h.value == out.value for h in counts.held):
            out = None
        if out is not None:
            return out, counts.issued.get(out.key)
    iss = (
        counts.issued.get("")
        or _letter_total(counts.issued)
        or _sole(counts.issued, counts.adr_line)
    )
    return out, iss


def _equity_explains(p: Pair, counts: StatementCounts) -> Pair | None:
    """An equity statement's issued figure explains a one-count cover's gap only when the filing ALSO tags the gap as
    shares it holds itself, exactly (PHG: cover 962,920,132 is its issued count, 951,288,934 outstanding, and
    11,631,198 treasury shares tagged for its share plans). Alone, the equity column never explains or confirms: RDY's
    issued 834,656,970 sits beside an outstanding tag that is the opening-of-year 832,003,105, and no held count equals
    that gap."""
    eq, out = counts.equity_issued, p.outstanding
    if eq is None or out is None or (out.decimals is not None and out.decimals < 0):
        return None
    if not same_at_precision(p.cover.value, eq) or out.value >= p.cover.value:
        return None
    gap = p.cover.value - out.value
    hit = next((h for h in counts.held if h.value == gap and h.decimals in (None, 0)), None)
    if hit is None:
        return None
    return Pair(p.cover, out, eq, False, True, gap_held=hit)


def _cross_check(cover: Sequence[CoverClass], counts: StatementCounts) -> CrossCheck:
    conflicts = tuple(k for k in counts.conflicts if any(c.key == k for c in cover))
    if len(cover) == 1 and cover[0].key == "":
        out, iss = _one_count_figures(counts)
        pair = _pair(cover[0], out, iss)
        if iss is None and pair.agrees is False:
            pair = _equity_explains(pair, counts) or pair
        pairs: tuple[Pair, ...] = (pair,)
    else:
        pairs = tuple(
            _pair(c, counts.outstanding.get(c.key), counts.issued.get(c.key)) for c in cover
        )
        whole = counts.outstanding.get("")
        if any(p.outstanding is None for p in pairs) and whole is not None:
            # the statements give only a total: the cover's classes are compared as a whole (agree or disagree;
            # the per-class net a reconciliation needs is not there)
            figure = sum(c.value for c in cover)
            agrees = same_at_precision(figure, whole)
            return CrossCheck(
                "agree" if agrees else "disagree", pairs, None, conflicts, total=whole
            )
    if any(p.agrees is False for p in pairs):
        if all(p.agrees is not False or p.explained for p in pairs) and all(
            p.outstanding is not None for p in pairs
        ):
            net = tuple(
                CoverClass(p.cover.key, p.cover.label, p.outstanding.value)
                for p in pairs
                if p.outstanding is not None
            )
            return CrossCheck("reconciled", pairs, net, conflicts)
        return CrossCheck("disagree", pairs, None, conflicts)
    if any(p.outstanding is None for p in pairs):
        return CrossCheck("unconfirmed", pairs, None, conflicts)
    return CrossCheck("agree", pairs, None, conflicts)


# the undimensioned outstanding-share concepts companyfacts carries, by taxonomy
_CF_OUTSTANDING = (
    ("us-gaap", "CommonStockSharesOutstanding"),
    ("ifrs-full", "NumberOfSharesOutstanding"),
)


def companyfacts_outstanding(
    companyfacts: dict | None, asof: date, accession: str | None
) -> CompanyfactsRow | None:
    """The undimensioned outstanding-share row companyfacts holds from THIS filing (its accession) at the cover's
    date: the fallback when the document read carries no outstanding tag (a 40-F whose statements sit in an exhibit).
    None when there is no such row, or the rows give two different values."""
    if not companyfacts or not accession:
        return None
    found: set[tuple[str, float]] = set()
    for ns, concept in _CF_OUTSTANDING:
        units = companyfacts.get("facts", {}).get(ns, {}).get(concept, {}).get("units", {})
        for r in units.get("shares", []):
            if r.get("end") == asof.isoformat() and r.get("accn") == accession:
                found.add((f"{ns}:{concept}", float(r["val"])))
    if len({v for _, v in found}) != 1:
        return None
    concept, value = sorted(found)[0]
    return CompanyfactsRow(concept, value, accession)


def by_companyfacts(check: CrossCheck, row: CompanyfactsRow | None) -> CrossCheck:
    """Confirm or contradict an ``unconfirmed`` cover that no statement figure was read for, with the filing's own
    companyfacts row (the cover's classes summed against its total). It only confirms or disagrees: a companyfacts
    row is never offered, having no located passage. Held shares on file (``evidence_held``) stop a confirmation: a
    matching row is then ``own-shares-held``, no value."""
    if (
        row is None
        or check.outcome != "unconfirmed"
        or any(p.outstanding for p in check.pairs)
        or check.held
    ):
        return check
    figure = sum(p.cover.value for p in check.pairs)
    unit = companyfacts_precision(row.value)
    rounded = (
        unit
        if figure != row.value
        and _rounds_to(figure, row.value, unit)
        and abs(figure - row.value) <= CF_ROUNDED_MAX_GAP * row.value
        else None
    )
    outcome: Outcome = "agree" if figure == row.value or rounded else "disagree"
    if outcome == "agree" and check.evidence_held:
        # held shares on file (PR #769 review): the row is the filer's own outstanding tag, and nothing shows it is net
        # of them, so it confirms nothing; the held counts are quoted (``own-shares-held``), no value
        return CrossCheck(
            "unconfirmed",
            check.pairs,
            None,
            check.conflicts,
            companyfacts=row,
            extra=check.extra,
            held=check.evidence_held,
            rounded=rounded,
        )
    return CrossCheck(
        outcome,
        check.pairs,
        None,
        check.conflicts,
        companyfacts=row,
        extra=check.extra,
        rounded=rounded,
    )


# A rounded companyfacts match is also bounded in size (PR #767 review): the trailing zeros of an EXACT round figure
# (500,000,000) read as rounding at the hundred million, which let a cover 9% away "agree, rounded". A row rounded
# to the thousand, the hundred thousand or the million (TECK's 488,500,000 is 0.005% from its cover; a million on any
# count of 500 million or more is within it) sits within 0.1% of the true count; a gap wider than that is a
# disagreement whatever the zeros suggest. Proposed for the operator's sign-off (docs/EXTRACTOR_ANNUAL.md).
CF_ROUNDED_MAX_GAP = 0.001


def companyfacts_precision(value: float) -> float:
    """The place a companyfacts row looks rounded at (its rows carry no ``decimals``): a whole figure ending in three or
    more zeros is read as rounded at its last nonzero place (TECK's 488,500,000: the hundred thousand), else exact (1).
    """
    if value != int(value):
        return 1.0
    n, zeros = int(abs(value)), 0
    while n and n % 10 == 0:
        n //= 10
        zeros += 1
    return float(10**zeros) if zeros >= 3 else 1.0


def _rounds_to(figure: float, value: float, unit: float) -> bool:
    """The printed-precision allowance ``same_at_precision`` gives a document figure: ``figure`` rounded half up to
    ``unit`` is ``value``."""
    if unit <= 1:
        return figure == value
    u = int(unit)
    return int(figure + u / 2) // u * u == int(value)


# ---------------------------------------------------------------------------------------------------------------
# the cover's own words
# ---------------------------------------------------------------------------------------------------------------

_INCLUSION_RE = re.compile(
    r"(?<!not )\b(?:including|includes|included|inclusive\s+of|together\s+with)\b", re.I
)
# how far an inclusion cue reaches: to the end of its clause (a semicolon, a closing parenthesis or a sentence end)
_CLAUSE_END_RE = re.compile(r";|\)|\.\s+(?=[A-Z])")
_CLAUSE_MAX = 260
_CATEGORIES = (
    ("treasury", re.compile(r"\btreasury\b", re.I)),
    (
        "held by the company",
        re.compile(
            r"\bheld\s+by\s+(?:the\s+)?(?:registrant|company|issuer|us|its\s+(?:consolidated\s+)?subsidiar)"
            r"|\b(?:registrant|company|issuer)\W{0,3}s?\s+(?:consolidated\s+)?subsidiar",
            re.I,
        ),
    ),
    (
        "unvested",
        re.compile(
            r"\bunvested\b|\brestricted\s+(?:shares|stock)\b|\bsubject\s+to\s+forfeiture", re.I
        ),
    ),
    ("escrow", re.compile(r"\bescrow\b", re.I)),
    (
        "reserved",
        re.compile(
            r"\bissued\s+to\s+(?:the\s+|our\s+|a\s+)?depositary|\breserved\s+for\s+(?:future\s+)?issuance",
            re.I,
        ),
    ),
)
_ISSUED_RE = re.compile(r"\bissued\b", re.I)
_OUTSTANDING_RE = re.compile(r"\boutstanding\b", re.I)


def cover_wording(segment: str) -> tuple[WordingHit, ...]:
    """Wording in the cover's count segment (the cleaned text after the instruction, cut before the next check-mark
    question) that says the count includes shares that are not outstanding: an inclusion cue whose clause names
    treasury, shares the company or its subsidiaries hold, unvested or restricted shares, escrow, or shares issued to
    a depositary or reserved for issuance. A segment that says "issued" and never "outstanding" flags too. "excluding"
    is the net form and never flags."""
    hits: list[WordingHit] = []
    for cue in _INCLUSION_RE.finditer(segment):
        stop = _CLAUSE_END_RE.search(segment, cue.end(), cue.end() + _CLAUSE_MAX)
        clause = segment[cue.start() : stop.start() if stop else cue.end() + _CLAUSE_MAX]
        quote = re.sub(r"\s+", " ", clause).strip()
        for category, pat in _CATEGORIES:
            if pat.search(clause):
                hits.append(WordingHit(category, quote))
    issued = _ISSUED_RE.search(segment)
    if not hits and issued is not None and not _OUTSTANDING_RE.search(segment):
        quote = re.sub(r"\s+", " ", segment[max(0, issued.start() - 80) : issued.end() + 40])
        hits.append(WordingHit("issued", quote.strip()))
    return tuple(hits)


# ---------------------------------------------------------------------------------------------------------------
# the verdict
# ---------------------------------------------------------------------------------------------------------------


def _n(v: float) -> str:
    return f"{v:,.0f}"


def _pair_sentence(p: Pair) -> str:
    c = p.cover
    label = c.label if c.key else "the cover count"
    if p.outstanding is None:
        return f"{label}: cover {_n(c.value)}, no statement figure"
    s = f"{label}: cover {_n(c.value)}, statements outstanding {_n(p.outstanding.value)}"
    if p.issued is not None:
        s += f" (issued {_n(p.issued.value)})"
    if not p.agrees:
        gap = c.value - p.outstanding.value
        side = "the cover is higher" if gap > 0 else "the statements are higher"
        s += f", gap {_n(abs(gap))} ({side})"
    if p.gap_held is not None and p.issued is not None:
        s += (
            f"; the issued count is the equity statement's {_tag(p.issued)} and the gap is the tagged "
            f"{_tag(p.gap_held)} {_n(p.gap_held.value)}"
        )
    return s


def _tag(s: StatementCount) -> str:
    """A figure's concept, with its member when it has one: ``NumberOfSharesIssued (TreasurySharesMember)``."""
    return f"{s.concept} ({s.member.rsplit(':', 1)[-1]})" if s.member else s.concept


def describe(check: CrossCheck, wording: Sequence[WordingHit]) -> str:
    """The note sentences for the cross-check and the wording: both figures and the gap per class."""
    parts = "; ".join(_pair_sentence(p) for p in check.pairs)
    cf = check.companyfacts
    if cf is not None:
        figure = _n(sum(p.cover.value for p in check.pairs))
        verb = "equals" if check.outcome == "agree" or check.held else "differs from"
        if check.rounded:
            verb = f"looks rounded at {_n(check.rounded)} and equals at that precision"
        note = (
            f"The document tags no outstanding count; companyfacts' {cf.concept} row from this filing "
            f"({cf.accession}), {_n(cf.value)}, {verb} the cover's {figure}"
            + (
                "; a rounded match is not exact evidence."
                if check.rounded and not check.held
                else "." if check.outcome == "agree" else "; no value is offered."
            )
        )
        if check.held:
            held = "; ".join(f"{_tag(h)} {_n(h.value)}" for h in check.held)
            note += (
                f" The filing tags shares the company holds itself ({held}) and nothing shows the row is net of them, "
                f"so it does not confirm the cover; no net figure is computed."
            )
    elif check.tie_outs:
        sums = "; ".join(
            f"{t.pair.cover.label if t.pair.cover.key else 'the cover count'}: cover {_n(t.pair.cover.value)} = "
            f"{t.base.concept} {_n(t.base.value)} less {t.held.concept} {_n(t.held.value)}"
            for t in check.tie_outs
        )
        note = (
            f"The cover ties out to the financial statements less the shares the company holds itself, exactly "
            f"({sums}); the filing prints no net outstanding count of its own, so the cover stays unconfirmed "
            f"({parts})."
        )
    elif check.outcome == "agree" and check.total is None:
        note = f"The financial statements' outstanding count agrees with the cover ({parts})."
    elif check.outcome == "agree" and check.total is not None:
        note = (
            f"The financial statements' total outstanding count {_n(check.total.value)} agrees with the cover's "
            f"classes summed."
        )
    elif check.outcome == "reconciled":
        note = (
            f"The cover counts issued shares: each class that differs equals its issued count in the financial "
            f"statements, and the statements' outstanding count is offered ({parts})."
        )
    elif check.outcome == "disagree" and check.total is not None:
        note = (
            f"The financial statements' total outstanding count {_n(check.total.value)} differs from the cover's "
            f"classes summed ({_n(sum(p.cover.value for p in check.pairs))}); no value is offered."
        )
    elif check.outcome == "disagree":
        note = (
            f"The financial statements' outstanding count differs from the cover and the issued count does not "
            f"explain the gap ({parts}); no value is offered."
        )
    elif check.held and check.issued_seen is None:
        held = "; ".join(f"{_tag(h)} {_n(h.value)}" for h in check.held)
        note = (
            f"The financial statements' outstanding count equals the cover, but the filing tags shares the company "
            f"holds itself ({held}) on a class that count may include, and no issued count shows that figure is net "
            f"of them, so it does not confirm the cover ({parts}); no net figure is computed."
        )
    elif check.held and all(p.outstanding is not None for p in check.pairs):
        note = (
            f"The financial statements' outstanding count equals the cover but is the issued count, so it does not "
            f"confirm it ({parts})."
        )
    else:
        note = f"No financial-statement outstanding count to confirm the cover ({parts})."
    if check.held and check.issued_seen is not None:
        held = "; ".join(f"{_tag(h)} {_n(h.value)}" for h in check.held)
        iss = check.issued_seen
        note += (
            f" The filing tags shares the company holds itself ({held}) beside a cover that equals its issued count "
            f"({_tag(iss)} {_n(iss.value)}): the cover is not the outstanding count, and no net figure is computed."
        )
    elif check.evidence:
        figures = "; ".join(f"{_tag(s)} {_n(s.value)}" for s in check.evidence)
        note += (
            f" The filing also tags, for the steward: {figures}; no figure is computed from them."
        )
    if check.conflicts:
        note += (
            f" The statements tag two different counts for {', '.join(check.conflicts)}; not read."
        )
    if check.extra:
        named = "; ".join(f"Class {s.key} {_n(s.value)}" for s in check.extra)
        note += f" The statements also count outstanding shares of a class the cover does not name: {named}."
    if wording:
        quotes = "; ".join(f'"{q}"' for q in dict.fromkeys(w.quote for w in wording))
        note += f" The cover says its count includes shares that are not outstanding: {quotes}."
    return note


def decide(check: CrossCheck, wording: Sequence[WordingHit]) -> Verdict:
    """The flags, the value to offer and the note (operator 2026-11-30, the W2 plan's Q1):

    - ``agree``: the cover, ``statements-agree`` (the second source the annual share-count rule requires);
      ``reconciled``: the statements' outstanding figures, ``statement-net-offered``.
    - ``disagree``: no value, ``statements-disagree``; ``unconfirmed``: the cover, ``cover-unconfirmed``.
    - cover wording (``cover-includes-nonoutstanding``): no value, unless the statements reconcile the cover and give
      the net figure (TOYO), which is then offered.
    - ``statement-count-conflict`` and ``statement-class-not-on-cover`` ride beside whichever applies.
    """
    flags: list[str] = []
    offer: Literal["cover", "net"] | None
    if check.outcome == "agree" and check.rounded:
        offer = "cover"
        flags.append(STATEMENTS_AGREE_ROUNDED)
    elif check.outcome == "agree":
        offer = "cover"
        flags.append(STATEMENTS_AGREE)
    elif check.outcome == "reconciled":
        offer = "net"
        flags.append(STATEMENT_NET_OFFERED)
    elif check.outcome == "disagree":
        offer = None
        flags.append(STATEMENTS_DISAGREE)
    else:
        offer = "cover"
        flags.append(COVER_UNCONFIRMED)
    if check.conflicts:
        flags.append(STATEMENT_COUNT_CONFLICT)
    if check.extra:
        flags.append(STATEMENT_CLASS_NOT_ON_COVER)
    if check.held:
        # the cover is the issued count with own-held shares inside it: never offered, and never a net computed
        flags.append(OWN_SHARES_HELD)
        if offer == "cover":
            offer = None
    if wording:
        flags.append(COVER_INCLUDES_NONOUTSTANDING)
        if offer == "cover":
            offer = None
    passages: list[LocatedPassage] = []
    figures = [s for p in check.pairs for s in (p.outstanding, p.issued) if s is not None]
    figures += [check.total] if check.total is not None else []
    figures += list(check.extra)
    figures += [t.held for t in check.tie_outs]
    figures += [check.issued_seen] if check.issued_seen is not None else []
    figures += list(check.held) + list(check.evidence)
    figures += [p.gap_held for p in check.pairs if p.gap_held is not None]
    for s in [part for s in figures for part in (s.parts or (s,))]:
        # one passage per place: a figure already shown in a kept excerpt (BULL's issued and outstanding Class A
        # counts sit in one sentence) adds nothing
        if not any(s.shown in kept.excerpt for kept in passages):
            passages.append(s.passage)
    return Verdict(tuple(flags), offer, describe(check, wording), tuple(passages))


__all__ = [
    "COVER_INCLUDES_NONOUTSTANDING",
    "COVER_TAGS_DISAGREE",
    "COVER_UNCONFIRMED",
    "OWN_SHARES_HELD",
    "STATEMENT_CLASS_NOT_ON_COVER",
    "STATEMENTS_AGREE",
    "STATEMENTS_AGREE_ROUNDED",
    "STATEMENTS_DISAGREE",
    "STATEMENT_COUNT_CONFLICT",
    "STATEMENT_NET_OFFERED",
    "CompanyfactsRow",
    "CoverClass",
    "CrossCheck",
    "Pair",
    "StatementCount",
    "StatementCounts",
    "TieOut",
    "Verdict",
    "WordingHit",
    "by_companyfacts",
    "class_key",
    "companyfacts_precision",
    "companyfacts_outstanding",
    "cover_wording",
    "cross_check",
    "decide",
    "describe",
    "read_cover_classes",
    "read_statement_counts",
    "same_at_precision",
]
