"""An annual cover's "outstanding" count, checked against the same filing's financial statements (steward W2, S21).

A 20-F or 40-F cover often states ISSUED shares, treasury included, under the word "outstanding": GRFS's cover is its
issued capital (the equity note's "Movement in outstanding shares" nets 3,778,222 A and 3,201,374 B of treasury), BULL's
Class A cover is its issued count (the balance sheet nets 1,124,485 treasury), TOYO's includes 1,046,957 unvested
restricted shares. The financial statements are the second source rule zero asks for: a cover count is confirmed only
when they agree (``docs/EXTRACTOR.md``, "The annual-cover path").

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

OUTSTANDING_CONCEPTS = frozenset({"CommonStockSharesOutstanding", "NumberOfSharesOutstanding"})
ISSUED_CONCEPTS = frozenset({"CommonStockSharesIssued", "NumberOfSharesIssued"})
# the class axes a share count is tagged on (us-gaap, IFRS); the same set ``annual_shares`` reads the cover by
_CLASS_AXES = frozenset({"StatementClassOfStockAxis", "ClassesOfShareCapitalAxis"})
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


def read_statement_counts(raw: str, asof: date, source_ref: str) -> StatementCounts:
    """The statements' outstanding and issued figures at ``asof``, by class key (see the module docstring)."""
    ctx = ix.read_contexts(raw)
    values: dict[tuple[str, str], set[float]] = {}
    sites: dict[tuple[str, str], list[ix.InlineFact]] = {}
    for f in ix.read_facts(raw, OUTSTANDING_CONCEPTS | ISSUED_CONCEPTS, ctx):
        if f.context.instant != asof or f.value is None:
            continue
        usable, member = _class_member(f.context)
        if not usable:
            continue
        kind = "outstanding" if f.concept in OUTSTANDING_CONCEPTS else "issued"
        k = (kind, class_key(member))
        values.setdefault(k, set()).add(f.value)
        sites.setdefault(k, []).append(f)
    hidden = _hidden_spans(raw)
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
    return StatementCounts(asof, out, iss, tuple(sorted(conflicts)), tuple(sorted(unlocated)))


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
    check = _cross_check(cover, counts)
    if len(cover) == 1 and cover[0].key == "":
        return check
    named = {c.key for c in cover}
    extra = tuple(
        s
        for k, s in sorted(counts.outstanding.items())
        if k not in named and _LETTER_KEY_RE.fullmatch(k) and s.value > 0
    )
    return replace(check, extra=extra) if extra else check


def _cross_check(cover: Sequence[CoverClass], counts: StatementCounts) -> CrossCheck:
    conflicts = tuple(k for k in counts.conflicts if any(c.key == k for c in cover))
    if len(cover) == 1 and cover[0].key == "":
        out = counts.outstanding.get("") or _letter_total(counts.outstanding)
        iss = counts.issued.get("") or _letter_total(counts.issued)
        pairs: tuple[Pair, ...] = (_pair(cover[0], out, iss),)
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
    row is never offered, having no located passage."""
    if row is None or check.outcome != "unconfirmed" or any(p.outstanding for p in check.pairs):
        return check
    figure = sum(p.cover.value for p in check.pairs)
    outcome: Outcome = "agree" if figure == row.value else "disagree"
    return CrossCheck(
        outcome, check.pairs, None, check.conflicts, companyfacts=row, extra=check.extra
    )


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
    return s


def describe(check: CrossCheck, wording: Sequence[WordingHit]) -> str:
    """The note sentences for the cross-check and the wording: both figures and the gap per class."""
    parts = "; ".join(_pair_sentence(p) for p in check.pairs)
    cf = check.companyfacts
    if cf is not None:
        figure = _n(sum(p.cover.value for p in check.pairs))
        verb = "equals" if check.outcome == "agree" else "differs from"
        note = (
            f"The document tags no outstanding count; companyfacts' {cf.concept} row from this filing "
            f"({cf.accession}), {_n(cf.value)}, {verb} the cover's {figure}"
            + ("." if check.outcome == "agree" else "; no value is offered.")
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
    else:
        note = f"No financial-statement outstanding count to confirm the cover ({parts})."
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
    if check.outcome == "agree":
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
    if wording:
        flags.append(COVER_INCLUDES_NONOUTSTANDING)
        if offer == "cover":
            offer = None
    passages: list[LocatedPassage] = []
    figures = [s for p in check.pairs for s in (p.outstanding, p.issued) if s is not None]
    figures += [check.total] if check.total is not None else []
    figures += list(check.extra)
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
    "STATEMENT_CLASS_NOT_ON_COVER",
    "STATEMENTS_AGREE",
    "STATEMENTS_DISAGREE",
    "STATEMENT_COUNT_CONFLICT",
    "STATEMENT_NET_OFFERED",
    "CompanyfactsRow",
    "CoverClass",
    "CrossCheck",
    "Pair",
    "StatementCount",
    "StatementCounts",
    "Verdict",
    "WordingHit",
    "by_companyfacts",
    "class_key",
    "companyfacts_outstanding",
    "cover_wording",
    "cross_check",
    "decide",
    "describe",
    "read_cover_classes",
    "read_statement_counts",
    "same_at_precision",
]
