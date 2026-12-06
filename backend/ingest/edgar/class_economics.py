"""Which share classes count toward a company's share count, and at what weight: read from the filing's own words.

THE RULE (operator 2026-11-30, "it's all about market cap and float"; ``docs/SHARE_CLASSES.md``): a company's share
count is the classes that share in the listed company's earnings. Up-C voting stock paired with partnership units,
and voting-only stock, never count; a class with a fraction of the economics counts at that fraction (SES S.A.'s
B-share, 40%); a class convertible at a ratio counts as converted (a Canadian multiple voting share, x100). The
filing's own words are the evidence, so a weight is never assumed:

- **0**: the sentence names the class and says it has no economic rights, is not a participating security, does not
  share in earnings, dividends or distributions, or is vote-only (SPIR: "Class B common stock has no economic rights"),
  or denies it both dividends and a share of the assets on a liquidation in one sentence (ANIP, AGMH: three explicit
  shapes, no carve-out; such a 0 is never AUTO, ``Weighting.zero_by_denial``). A joined run of
  classes before the statement is each its subject (ARES: "Class B ... and Class C ... are non-economic").
- **1**: a sentence names two or more classes and says they share equally, rank pari passu, or have identical (or the
  same, or equal) dividend, liquidation or economic rights (GOOGL, META, STDN, FHI); or the filing's per-class basic
  EPS is the same for every counted class (``eps_per_share``, the caller's reading: every class has its own fact,
  equal as reported). A sentence that defers its exceptions ("except as described below", BCCQ) reads equal only when
  the exception it names is not about economics. A sentence that negates the phrase ("do not have equal rights to
  dividends", "are not identical"), carves it out ("until", "unless", "in excess of", "for so long as") or excepts an
  economic right ("identical, except that Class B ... receives no dividends", "other than dividend rights") leaves the
  classes it names undecided, whatever another sentence says (a voting-only exception, VIK's "other than voting
  rights", and a proviso for the affected class's own vote, TEM's, keep them equal).
- **a ratio**: "N% of the economic rights of" (fraction), "N times greater than ... dividend" (multiple), or
  "convertible into / exchangeable for N <class>" and "on a N:1 basis" (as converted, one for one included: a weight
  of 1 that rests only on a conversion is ``ratio``, GPUS). A conversion sentence about units, an LLC or a partnership
  is an Up-C exchange, never a ratio.
- **the only class**: when every other class is stated to be outside earnings, the one class left is the unit (a
  weight is relative: with one economic class there is nothing to compare it to).

A class no sentence decides is ``unread``; two different readings of one class are a ``conflict``. Either way the
weighted figure is None: the candidate offers no value and names the class (rule zero, "a flag is always better").
A token class (at most ``token_class_max_shares`` shares and under ``token_class_max_fraction`` of the weighted total,
CHTR's single Class B and Class C shares) whose economics are not stated is left out and named, never weighted.

Pure and deterministic: regular expressions over the cleaned filing text (``converts.clean_filing_text``), no model
(invariant 3). Every weight carries the sentence it came from (invariant 6). The caller decides the tier.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from domain.config import DEFAULT_EXTRACTOR_CONFIG, ExtractorConfig
from domain.extraction import LocatedPassage

# ---------------------------------------------------------------------------------------------------------------
# number words (shared with the annual ADS-ratio reader, ``annual_shares._parse_ratio_phrase``)
# ---------------------------------------------------------------------------------------------------------------

NUMBER_WORDS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
    "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15,
    "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19, "twenty": 20, "thirty": 30,
    "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90,
}  # fmt: skip
NUMBER_MULTIPLIERS = {"hundred": 100, "thousand": 1000}

_NUM = (
    r"(\d[\d,]*(?:\.\d+)?|(?:(?:"
    + "|".join(sorted([*NUMBER_WORDS, *NUMBER_MULTIPLIERS], key=len, reverse=True))
    + r")\b[\s-]*(?:and\s+)?)+)"
)


def parse_number(phrase: str) -> float | None:
    """``'100'`` -> 100 · ``'1,000'`` -> 1000 · ``'one hundred'`` -> 100 · ``'five'`` -> 5; None when not a number."""
    s = phrase.strip().lower().replace("-", " ")
    if re.fullmatch(r"\d[\d,]*(?:\.\d+)?", s):
        return float(s.replace(",", ""))
    cur, seen = 0, False
    for t in re.findall(r"[a-z]+", s):
        if t == "and":
            continue
        if t in NUMBER_WORDS:
            cur += NUMBER_WORDS[t]
            seen = True
        elif t in NUMBER_MULTIPLIERS:
            cur = max(cur, 1) * NUMBER_MULTIPLIERS[t]
            seen = True
        else:
            return None
    return float(cur) if seen and cur > 0 else None


# ---------------------------------------------------------------------------------------------------------------
# a class and how the text names it
# ---------------------------------------------------------------------------------------------------------------

# The words that name a class without a letter (Canadian multiple and subordinate voting shares, SDGR's limited common
# stock, BCYC's non-voting ordinary shares). "voting" alone never names one.
QUALIFIERS = (
    "subordinate",
    "multiple",
    "super",
    "proportionate",
    "special",
    "restricted",
    "limited",
    "nonvoting",
    "voting",
    "convertible",
)
_QUAL_RE = r"(?:subordinate|multiple|super|proportionate|special|restricted|limited|non-?\s?voting|voting|convertible)"
_GENERIC_MEMBERS = frozenset({"CommonStockMember", "OrdinarySharesMember", "CommonSharesMember"})


def _norm_words(words: list[str]) -> frozenset[str]:
    out: list[str] = []
    i = 0
    while i < len(words):
        w = words[i].lower().replace("-", "")
        if w == "non" and i + 1 < len(words) and words[i + 1].lower() == "voting":
            out.append("nonvoting")
            i += 2
            continue
        if w in QUALIFIERS:
            out.append(w)
        i += 1
    named = frozenset(out)
    return named if named - {"voting"} else frozenset()


@dataclass(frozen=True)
class ShareClass:
    """One class on the cover: its label and count, and how the text names it: ``letter`` ("A", "B1"), ``words``
    (the qualifiers of a named class: {"multiple", "voting"}), ``generic`` (the plain common or ordinary class).
    """

    label: str
    value: float
    letter: str | None = None
    words: frozenset[str] = frozenset()
    generic: bool = False


_LETTER_IN_RE = re.compile(r"Class([A-Z]\d?)(?![a-z])")


def class_from_member(
    member: str | None, label: str, value: float, printed: str | None = None
) -> ShareClass:
    """A cover class from its XBRL member (None: the undimensioned count), with ``printed``, the words the cover prints
    right after the count, as an alias when they name the same class (VPG's ``CommonClassAMember`` is printed "common
    stock")."""
    letter: str | None = None
    words: frozenset[str] = frozenset()
    generic = member is None
    if member is not None:
        local = member.rsplit(":", 1)[-1]
        name = local[: -len("Member")] if local.endswith("Member") else local
        m = _LETTER_IN_RE.search(name)
        letter = m.group(1) if m else None
        words = _norm_words(re.findall(r"[A-Z][a-z]+|[A-Z]+(?![a-z])", name))
        # the plain common class under the filer's own name ("HeicoCommonStockMember", which HEI's text calls
        # "Common Stock" beside its "Class A Common Stock"): no letter, no qualifier
        if local in _GENERIC_MEMBERS or (letter is None and not words and "Common" in name):
            generic = True
    alias = class_from_phrase(printed) if printed else None
    if alias is not None and (alias.letter is None or alias.letter == letter):
        words = words or alias.words
        generic = generic or alias.generic
        letter = letter or alias.letter
    return ShareClass(label, value, letter, words, generic)


_PHRASE_LETTER_RE = re.compile(r"^(?:[Cc]lass\s+([A-Z]\d?)\b|([A-Z]\d?)[- ](?=shares?\b))")
_GENERIC_PHRASE_RE = re.compile(
    r"^(?:(?:the\s+)?(?:common|ordinary)(?:\s+(?:shares?|stock))?|capital stock)$", re.I
)


def class_from_phrase(phrase: str | None, label: str = "", value: float = 0.0) -> ShareClass | None:
    """A class from the words a cover prints beside a count ("Class F Shares", "Multiple Voting Shares", "Ordinary
    Shares"), or None when they name no class."""
    if not phrase:
        return None
    p = re.sub(r"\s+", " ", phrase).strip(" ,")
    p = re.sub(
        r"^(?:shares? of )?(?:the (?:registrant|issuer|company)['’]s |its |our )?",
        "",
        p,
        flags=re.I,
    )
    if not p or re.search(r"[;:–—()$\d]", p):
        return None
    head = re.sub(r"\s+(?:shares?|stock)$", "", p, flags=re.I)
    m = _PHRASE_LETTER_RE.match(p)
    words = _norm_words(re.findall(r"[A-Za-z-]+", head))
    if m:
        return ShareClass(label or p, value, m.group(1) or m.group(2), words)
    if words:
        return ShareClass(label or p, value, None, words)
    if _GENERIC_PHRASE_RE.match(head) or _GENERIC_PHRASE_RE.match(p):
        return ShareClass(label or p, value, None, frozenset(), True)
    return None


# ---------------------------------------------------------------------------------------------------------------
# mentions of a class in a sentence
# ---------------------------------------------------------------------------------------------------------------

_FOREIGN = -1
# case-insensitive: "Class A Common Stock" (DELL) as well as "class A common stock" (MSTR)
_TAIL_QUAL = (
    r"(?i:(?:[\s,]+(?:"
    + _QUAL_RE
    + r"|convertible|common|ordinary|capital))*(?:\s+(?:shares?|stock|stoc\s?k))?)"
)
# "Class B-1" is its own class (B1), never "Class B" (IPFX's 10-Q names the post-combination company's B-1 shares)
_LETTER_RE = re.compile(r"\b(?:[Cc]lass|[Ss]eries)\s+([A-Z](?:-?\d)?)\b" + _TAIL_QUAL)
# "Class A, C and D Common Stock" (UHS): one mention per letter, grouped, so a statement about the list is about each
_LETTER_LIST_RE = re.compile(
    r"\b(?:[Cc]lass(?:es)?|[Ss]eries)\s+(?P<list>[A-Z](?:-?\d)?(?:\s*,\s*[A-Z](?:-?\d)?)*\s*,?\s*(?:and|or)\s+"
    r"[A-Z](?:-?\d)?)\b" + _TAIL_QUAL
)
_LIST_LETTER_RE = re.compile(r"\b[A-Z](?:-?\d)?\b")
# A class of another entity's stock: "... shares of Class B-1 common stock of New Quantum Space" (IPFX, a SPAC
# describing the company after its combination), "of the combined company". Such a mention never names the
# registrant's own class.
_OTHER_ENTITY_RE = re.compile(
    r"^(?:[^.;]|\.(?=\d)){0,80}?\bof\s+(?:New\s+[A-Z]|the\s+(?:combined|post-combination|surviving|target)\b)",
    re.I,
)
_LETTER_SHARE_RE = re.compile(r"(?<![\w-])([A-Z]\d?)(?:-shares?\b|\s+shares\b)")
_NAMED_RE = re.compile(
    r"\b((?:"
    + _QUAL_RE
    + r"\b[\s,]+(?:and\s+)?){1,6})(?:common\s+|ordinary\s+)?(?:shares?|stock)\b",
    re.I,
)
_GENERIC_RE = re.compile(r"\b(?:common stock|common shares|ordinary shares?)\b", re.I)
# The next word after a class mention that makes it something other than stock: an Up-C's units, an LLC's
# interests, preferred stock, warrants, notes (GLXY's "GDH LP Class A Units", LAES's "Class A Warrants").
_BLOCKER_RE = re.compile(
    r"^[\s,]*(?:units?|llc|lp\b|l\.p\.|preferred|preference|warrants?|interests?|holdco|holdings|notes?|"
    r"rights|redeemable preferred)\b",
    re.I,
)
# A series of preferred stock a few words on ("6.75% Series B mandatory convertible preferred stock", ARES's cover):
# never the cover's Class B.
_SERIES_PREFERRED_RE = re.compile(
    r"^(?:[\s,]+[\w%.-]+){0,4}?[\s,]+(?:preferred|preference)\b", re.I
)


@dataclass(frozen=True)
class _Mention:
    start: int
    end: int
    target: int  # the index of a cover class, or _FOREIGN
    group: int = -1  # the start of the "Class A, C and D" list it belongs to, -1 for none


def _mentions(s: str, classes: tuple[ShareClass, ...]) -> list[_Mention]:
    letters = {c.letter: i for i, c in enumerate(classes) if c.letter}
    taken: list[tuple[int, int]] = []
    out: list[_Mention] = []

    def free(a: int, b: int) -> bool:
        return all(b <= x or a >= y for x, y in taken)

    def blocked(end: int, start: int | None = None) -> bool:
        if _BLOCKER_RE.match(s[end : end + 30]):
            return True
        series = start is not None and s[start : start + 6].lower() == "series"
        return series and bool(_SERIES_PREFERRED_RE.match(s[end : end + 80]))

    def own(target: int, end: int) -> int:
        return _FOREIGN if _OTHER_ENTITY_RE.match(s[end : end + 120]) else target

    for m in _LETTER_LIST_RE.finditer(s):
        taken.append(m.span())
        if blocked(m.end(), m.start()):
            continue
        for x in _LIST_LETTER_RE.finditer(m.group("list")):
            at = m.start("list") + x.start()
            out.append(
                _Mention(
                    at,
                    at + len(x.group(0)),
                    own(letters.get(x.group(0).replace("-", ""), _FOREIGN), m.end()),
                    m.start(),
                )
            )
    for m in _LETTER_RE.finditer(s):
        if not free(*m.span()):
            continue
        taken.append(m.span())
        if blocked(m.end(), m.start()):
            continue
        out.append(
            _Mention(
                m.start(), m.end(), own(letters.get(m.group(1).replace("-", ""), _FOREIGN), m.end())
            )
        )
    for m in _LETTER_SHARE_RE.finditer(s):
        if m.group(1) in letters and free(*m.span()):
            taken.append(m.span())
            out.append(_Mention(m.start(), m.end(), letters[m.group(1)]))
    for m in _NAMED_RE.finditer(s):
        if not free(*m.span()) or blocked(m.end()):
            continue
        words = _norm_words(re.findall(r"[A-Za-z-]+", m.group(1)))
        if not words:
            continue
        taken.append(m.span())
        out.append(_Mention(m.start(), m.end(), _named_target(words, classes)))
    generic = [i for i, c in enumerate(classes) if c.generic]
    if len(generic) == 1:
        for m in _GENERIC_RE.finditer(s):
            if free(*m.span()):
                taken.append(m.span())
                out.append(_Mention(m.start(), m.end(), generic[0]))
    return sorted(out, key=lambda x: x.start)


def _members(ms: list[_Mention], m: _Mention) -> list[_Mention]:
    """``m`` with the rest of its "Class A, C and D" list."""
    return [x for x in ms if x.group == m.group] if m.group >= 0 else [m]


def _named_target(words: frozenset[str], classes: tuple[ShareClass, ...]) -> int:
    exact = [i for i, c in enumerate(classes) if c.words and c.words == words]
    if len(exact) == 1:
        return exact[0]
    wider = [i for i, c in enumerate(classes) if c.words and words <= c.words]
    if len(wider) == 1:
        return wider[0]
    if wider:
        least = min(len(classes[i].words) for i in wider)
        best = [i for i in wider if len(classes[i].words) == least]
        if len(best) == 1:
            return best[0]
    return _FOREIGN


def _before(ms: list[_Mention], at: int) -> _Mention | None:
    prior = [m for m in ms if m.end <= at]
    return prior[-1] if prior else None


def _after(ms: list[_Mention], at: int) -> _Mention | None:
    nxt = [m for m in ms if m.start >= at]
    return nxt[0] if nxt else None


# ---------------------------------------------------------------------------------------------------------------
# the wording
# ---------------------------------------------------------------------------------------------------------------

# EXPLICIT zero evidence: the class has no economics at all. Only this keeps a zero AUTO-eligible.
_ZERO_RE = re.compile(
    r"\bno economic (?:rights?|interests?|value)\b"
    r"|\bnot (?:any )?economic (?:rights?|interests?|returns?)\b"
    r"|\bnon-?economic\b"
    r"|\bvot(?:e|ing)[- ]only\b"
    r"|\bnot participating securities\b"
    r"|\bdo(?:es)? not (?:share|participate) in (?:the )?(?:\w+[’']s? )?(?:net )?"
    r"(?:earnings|income|loss(?:es)?|profits?|economic)\b"
    r"|\bdo(?:es)? not entitle (?:its |their |the )?holders?(?: thereof)? to (?:receive )?(?:any )?economic\b",
    re.I,
)
# A DIVIDEND DENIAL THAT ALSO DENIES THE LIQUIDATION RIGHT (the wording review of 2026-12-05): weight 0, but never
# AUTO (``Weighting.zero_by_denial``, flag ``class-zero-by-denial``): wording like this always has a hole somewhere,
# so a steward confirms it with the sentence quoted. The liquidation right must sit grammatically inside the denial,
# in one of three shapes, and the rest of the sentence must carry no carve-out (``_DENIAL_VETO_RE``). Any other sentence
# that denies dividends and mentions liquidation leaves the class undecided.
_LIQ = r"(?:liquidat\w*(?!\s+preferences?\b)|winding[- ]up|dissolution)"
# what may follow the liquidation words in shapes (a) and (c): more of the same list and the company, then the end
_LIQ_TAIL = (
    r"(?:,?\s+(?:or\s+|and\s+)?(?:dissolution|liquidation|winding[- ]up)\b)*"
    r"(?:\s+(?:of\s+)?(?:the|our|its)\s+(?:Company|Corporation|Partnership|Trust)(?:[’']s)?)?\s*(?=[.;]|$)"
)
_DENIAL_ZERO_RE = re.compile(
    # the older denials (on main before 2026-12-05): dividends or distributions denied
    r"\bdo(?:es)? not (?:share|participate) in (?:the )?(?:\w+[’']s? )?(?:dividends?|distributions?)\b"
    r"|\bdo(?:es)? not entitle (?:its |their |the )?holders?(?: thereof)? to (?:receive )?(?:any )?"
    r"(?:distributions?|dividends?)\b"
    r"|\b(?:do(?:es)?|will) not have any right to receive (?:any )?dividends\b"
    r"|\bnot entitled to (?:receive )?(?:any )?dividends\b(?=[^.]{0,80}\bnot convertible\b)"
    # (a) one negative over a coordinated list (ANIP: "not entitled to receive dividends or to participate in the
    #     distribution of the Company's assets upon liquidation"; "... dividends or liquidation proceeds")
    r"|\bnot entitled to\s+(?:receive\s+)?(?:any\s+)?dividends?(?:\s+from\s+the\s+\w+)?,?\s+(?:or|nor)\s+(?:to\s+)?"
    r"(?:(?:participate|share)\s+in\s+|receive\s+)?(?:the\s+|any\s+)?"
    r"(?:(?:distributions?|assets|proceeds)\b(?:(?!;|\band\b|\b(?:but|however|whereas|while|although)\b)[^.])"
    r"{0,120}?\b" + _LIQ + r"|" + _LIQ + r"(?:\s+(?:proceeds|distributions?))?)" + _LIQ_TAIL +
    # (b) enumerated under one "shall not" (AGMH: "shall not (a) receive the right to any dividend paid by the Company;
    #     and (b) receive the right to any distribution of the surplus assets")
    r"|\bshall not\s+\(a\)\s+receive[^.;]{0,80}?\bdividends?\b[^.;]{0,80};\s*(?:and|or)\s+\(b\)\s+receive"
    r"[^.;]{0,80}?\b(?:surplus assets|" + _LIQ + r")"
    r"(?:\s+of\s+(?:the|our|its)\s+(?:Company|Corporation)(?:[’']s)?)?"
    r"(?:\s+(?:on|upon|in)\s+(?:its|a|any|the)\s+" + _LIQ + r")?" + _LIQ_TAIL +
    # (c) a second negative on the liquidation right ("no right to dividends and no right to participate in any
    #     liquidation", "not entitled to dividends and not entitled to any distribution upon liquidation")
    r"|\b(?:not entitled to|no right to)\s+(?:receive\s+)?(?:any\s+)?dividends?\b[^.;]{0,40}?\band\s+(?:are\s+|is\s+)?"
    r"(?:not entitled to|no right to)\s+(?:receive\s+|participate in\s+|share in\s+)?(?:any\s+|the\s+)?"
    r"(?:(?:distributions?|assets|proceeds)\s+(?:upon|on|in)\s+(?:any\s+|a\s+|the\s+)?)?"
    + _LIQ
    + _LIQ_TAIL,
    re.I,
)
# a carve-out anywhere in the denial's sentence: the class keeps some economics, or the denial holds only for a time or
# a case ("other than upon liquidation", "in excess of that paid on Class A", "Until the fifth anniversary")
_DENIAL_VETO_RE = re.compile(
    r"\b(?:unless|until|except|other than|in excess|prior to|before|provided that|subject to|save for|pro rata|"
    r"ratabl\w*|same amount|identical|equal\w*|for so long as|during|if|unvested|ahead of|in priority to|"
    r"apart from|beyond|otherwise than|notwithstanding|share and share alike|on a par with|on the same basis|"
    r"only upon|solely)\b",
    re.I,
)
# the charter a denial is "subject to" (AGMH: "Subject to our second amended and restated memorandum and articles of
# association, shareholder(s) of Class B ..."): a reference to the governing document, not a carve-out
_CHARTER_REF_RE = re.compile(
    r"\bsubject to (?:the |our |its )?[^,;.]{0,80}?(?:memorandum|articles|certificate|charter|by-?laws)\b[^,;.]*",
    re.I,
)
# a different subject between the class named and its denial ("... ten votes per share; the deferred shares are not
# entitled", "Holders of Series A Preferred Stock, unlike holders of common stock, are not entitled")
_OTHER_SUBJECT_RE = re.compile(r";|\b(?:unlike|preferred|deferred)\b", re.I)


def _denial_vetoed(sent: str) -> bool:
    """A carve-out anywhere in the sentence (the charter reference set aside)."""
    return bool(_DENIAL_VETO_RE.search(_CHARTER_REF_RE.sub(" ", sent)))


_DIVIDEND_DENIAL_RE = re.compile(
    r"\b(?:not entitled to|shall not|no right to|(?:do(?:es)?|will) not have any right to)\s+(?:\([a-z]\)\s+)?"
    r"(?:receive\s+)?(?:the right to\s+)?(?:any\s+)?dividends?\b",
    re.I,
)
_EQUAL_RE = re.compile(
    r"\bshare (?:equally|ratably)\b|\bparticipate (?:equally|ratably)\b|\bpari passu\b|\branks? equally\b"
    # FHI's 10-K: "have equal rights to dividends and distributions"
    r"|\bequal rights (?:with respect to|to) (?:dividends|distributions|liquidation)\b"
    r"|\bidentical\b|\b(?:the )?same (?:rights|economic rights|dividend rights)\b"
    r"|\b(?:substantially )?(?:similar|equal|equivalent) (?:dividend and other )?economic rights\b",
    re.I,
)
# a negation governing the equal phrase ("do not have equal rights to dividends", "are not identical", "does not share
# equally", "do not, in any respect, have equal rights"): a negative right before it, or with at most three words
# between that carry it (a verb, "in any respect", "necessarily"), in the same clause once a comma-bounded aside is set
# aside. A "not" that governs another word ("not subject to vesting share equally") is not one (PR #769 review).
_NEG_CARRY = (
    r"(?:have|has|had|having|be|been|being|is|are|was|were|in|any|all|every|respects?|each|the|to|entitled|"
    r"necessarily|always|fully|entirely|exactly|substantially|materially|treated|considered|deemed|share|"
    r"participate|rank|receive)"
)
_EQUAL_NEG_RE = re.compile(
    r"(?:\b(?:not|never|nor|no longer|without)|n[’']t)\s+(?:" + _NEG_CARRY + r"\s+){0,3}$", re.I
)
# a comma-bounded aside between a negation and what it governs (", in any respect,", ", however,")
_ASIDE_RE = re.compile(r",[^,;]{0,40},")
# a carve-out in an equal sentence: the classes are equal only for a time, in a case or up to an amount ("share
# equally ... unless", "until the fifth anniversary", "in excess of"), like a denial's carve-outs (``_DENIAL_VETO_RE``).
# "except" and "other than" are read by ``_economic_exception`` (VIK's "substantially identical, other than voting
# rights" keeps its classes equal). "unless" a different treatment is approved by the affected class's own vote (TEM's
# liquidation sentence) is the charter's protective provision, not a carve-out.
_EQUAL_CARVE_RE = re.compile(
    r"\b(?:unless(?![^.;]{0,80}\b(?:approv|consent)\w*[^.;]{0,80}\b(?:vote|holders)\b)|until|in excess of"
    r"|for so long as|provided,? however|only upon|solely)\b",
    re.I,
)


def _equal_undecided(sent: str, q: re.Match[str]) -> bool:
    """An equal statement that does not say the classes are equal: negated ("do not have equal rights to dividends"),
    carved out, or excepting an economic right ("identical, except that Class B common stock receives no
    dividends")."""
    before = _ASIDE_RE.sub(" ", sent[sent.rfind(";", 0, q.start()) + 1 : q.start()])
    if _EQUAL_NEG_RE.search(before[before.rfind(",") + 1 :]):
        return True
    if _carved_equal(sent):
        return True
    return _economic_exception(sent)


# a clause about conversion or voting alone: a carve-out word inside it ("convertible ... until the tenth anniversary",
# "ten votes per share unless the sunset provision applies") limits that right, not the equal economics
_CARVE_ELSEWHERE_RE = re.compile(
    r"convert|exchang|\bvot(?:e|es|ing)\b|\belect|director|transfer|sunset", re.I
)


def _carved_equal(sent: str) -> bool:
    """A carve-out word (``_EQUAL_CARVE_RE``) in the equal sentence, unless its clause (between commas or semicolons)
    is about conversion or voting and names no economic right. Anything else, anywhere in the sentence, counts: the
    guard stays broad where narrowing could read a carved-out pair as equal."""
    for m in _EQUAL_CARVE_RE.finditer(sent):
        lo = max(sent.rfind(",", 0, m.start()), sent.rfind(";", 0, m.start())) + 1
        nxt = re.search(r"[,;]", sent[m.end() :])
        clause = sent[lo : m.end() + nxt.start()] if nxt else sent[lo:]
        if _CARVE_ELSEWHERE_RE.search(clause) and not _EXCEPT_ECON_RE.search(clause):
            continue
        return True
    return False


# an equal sentence must be about economics (or carve out what differs: "except with respect to voting")
_ECON_RE = re.compile(
    r"dividend|econom|liquidat|distribut|earnings|\bexcept\b|differing only", re.I
)
_AS_CONVERTED_RE = re.compile(r"\bas[- ](?:if )?converted\b", re.I)
_FRACTION_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s?(?:%|per\s?cent)\s+of the (?:economic|dividend|financial) rights?\s+of\b",
    re.I,
)
_MULTIPLE_RE = re.compile(
    _NUM + r"\s+times\s+(?:greater than|as (?:much|great|large) as|the)\b", re.I
)
_MULTIPLE_ECON_RE = re.compile(r"dividend|distribut|surplus|econom", re.I)
_CONVERT_RE = re.compile(
    r"\b(?:convertible|exchangeable|right to convert|may be converted|can be converted)\b", re.I
)
_CONVERT_TAIL_RE = re.compile(
    r"^.{0,60}?\b(?:into|to|for)\s+" + _NUM + r"\s*(?:\(\s*[\d,]+\s*\)\s*)?", re.I | re.S
)
_BASIS_RE = re.compile(
    r"\bon an? (\d[\d,]*)\s*(?::|-for-|\s+for\s+)\s*(?:1|one)\b(?:\s+basis)?", re.I
)
# "share for share" (CMCSA, UHS) and "one-to-one" (DELL) are the same 1:1
_ONE_FOR_ONE_RE = re.compile(
    r"\b(?:share[- ]for[- ]share|one[- ](?:for|to)[- ]one|1[- ](?:for|to)[- ]1|1:1)\b", re.I
)
# a conversion that is an Up-C exchange (a unit paired with voting stock), never a ratio
_UPC_RE = re.compile(
    r"\bunits?\b|\bLLC\b|\bL\.?P\.?\b|partnership|together with|paired|exchangeco", re.I
)


@dataclass(frozen=True)
class Evidence:
    """The sentence a reading came from: its text (whitespace folded), its offset in the cleaned text, the anchor."""

    sentence: str
    offset: int
    anchor: str


@dataclass(frozen=True)
class _Edge:
    a: int  # weight(a) = k * weight(b)
    b: int
    k: float
    kind: str  # "equal" | "fraction" | "multiple" | "converted"
    ev: Evidence


@dataclass(frozen=True)
class ClassWeight:
    """One class's reading: ``weight`` (None: unread, conflict, or a token left out) and ``how``:
    ``equal`` · ``none`` (0) · ``ratio`` (a fraction or as converted, one for one included) · ``only`` (the one
    class not stated outside earnings) · ``token`` (left out, economics not stated) · ``unread`` · ``conflict``.
    ``by_denial``: a 0 that only a dividend-and-liquidation denial states (``_DENIAL_ZERO_RE``).
    """

    cls: ShareClass
    weight: float | None
    how: str
    evidence: tuple[Evidence, ...] = ()
    by_denial: bool = False


@dataclass(frozen=True)
class Weighting:
    classes: tuple[ClassWeight, ...]

    @property
    def raw(self) -> float:
        return sum(c.cls.value for c in self.classes)

    @property
    def unresolved(self) -> tuple[ClassWeight, ...]:
        return tuple(c for c in self.classes if c.how in ("unread", "conflict"))

    @property
    def conflict(self) -> bool:
        return any(c.how == "conflict" for c in self.classes)

    @property
    def figure(self) -> float | None:
        if self.unresolved:
            return None
        return sum(c.cls.value * c.weight for c in self.classes if c.weight is not None)

    @property
    def ratio(self) -> bool:
        """A fraction, a multiple or a conversion applied (a one-for-one conversion included)."""
        return any(c.how == "ratio" for c in self.classes)

    @property
    def zero_by_denial(self) -> bool:
        """A class weighted 0 only by a dividend-and-liquidation denial: offered, never AUTO."""
        return any(c.how == "none" and c.by_denial for c in self.classes)

    @property
    def zero(self) -> tuple[ClassWeight, ...]:
        return tuple(c for c in self.classes if c.how == "none")

    @property
    def tokens(self) -> tuple[ClassWeight, ...]:
        return tuple(c for c in self.classes if c.how == "token")


_EV_BEFORE = 240
_EV_AFTER = 160


# A period that ends an abbreviation, not a sentence ("Quantinuum Inc. on a one-to-one basis").
# (A single capital letter is not one: "two classes of common stock, Class A and Class B. Class B common stock has no
# economic rights", SPIR.)
_ABBREV_RE = re.compile(
    r"\b(?:Inc|Corp|Co|Ltd|No|Nos|Mr|Ms|Dr|St|vs|etc|U\.S|S\.A|N\.V|L\.P|N\.A)$"
)
_SENTENCE_REACH = 700


def _stop(text: str, k: int) -> bool:
    """Whether the ". " at ``k`` ends a sentence (not an abbreviation)."""
    return not _ABBREV_RE.search(text[max(0, k - 6) : k])


def _sentence(text: str, i: int, j: int) -> tuple[int, int]:
    lo = max(i - _SENTENCE_REACH, 0)
    k = text.rfind(". ", lo, i)
    while k >= 0 and not _stop(text, k):
        k = text.rfind(". ", lo, k)
    s = k + 2 if k >= 0 else lo
    hi = min(j + _SENTENCE_REACH, len(text))
    k = text.find(". ", j, hi)
    while k >= 0 and not _stop(text, k):
        k = text.find(". ", k + 2, hi)
    return s, (k + 1 if k >= 0 else hi)


def _ev(text: str, s: int, e: int, a0: int, a1: int, anchor: str) -> Evidence:
    """The sentence around an anchor at [a0, a1): at most ``_EV_BEFORE`` characters before it and ``_EV_AFTER`` after
    it, so a sentence that runs into a table still shows its own words."""
    lo, hi = max(s, a0 - _EV_BEFORE), min(e, a1 + _EV_AFTER)
    body = re.sub(r"\s+", " ", text[lo:hi]).strip()
    return Evidence(f"{'…' if lo > s else ''}{body}{'…' if hi < e else ''}", lo, anchor)


def _read(text: str, classes: tuple[ShareClass, ...]) -> tuple[
    dict[int, list[Evidence]],
    list[_Edge],
    dict[int, list[Evidence]],
    dict[int, list[Evidence]],
    set[int],
    dict[int, list[Evidence]],
]:
    """Every zero statement (by class), every relation between two classes the text states, the classes whose
    terms a sentence states without a weight read from it (``stated``: "entitled to receive dividends ... on an
    as-converted basis", a conversion into a number of shares the sentence does not give), and every zero read from a
    dividend-and-liquidation denial (``denied``, ``_DENIAL_ZERO_RE``), and the classes an equal statement names
    without saying they are equal (``undecided``: negated, carved out or excepting an economic right).
    """
    zero: dict[int, list[Evidence]] = {}
    undecided: dict[int, list[Evidence]] = {}
    denied: dict[int, list[Evidence]] = {}
    carved: set[int] = set()
    stated: dict[int, list[Evidence]] = {}
    edges: list[_Edge] = []
    spans: set[tuple[int, int]] = set()
    trig = re.compile(
        "|".join(
            f"(?:{r.pattern})"
            for r in (
                _ZERO_RE,
                _DENIAL_ZERO_RE,
                _DIVIDEND_DENIAL_RE,
                _EQUAL_RE,
                _FRACTION_RE,
                _MULTIPLE_RE,
                _CONVERT_RE,
            )
        ),
        re.I,
    )
    for t in trig.finditer(text):
        s, e = _sentence(text, t.start(), t.end())
        if (s, e) in spans:
            continue
        spans.add((s, e))
        sent = text[s:e]
        ms = _mentions(sent, classes)
        if not ms:
            continue
        zeros = list(_ZERO_RE.finditer(sent))
        denials = list(_DENIAL_ZERO_RE.finditer(sent))
        vetoed = bool(denials) and _denial_vetoed(sent)
        for z, into in [*((z, zero) for z in zeros), *((d, denied) for d in denials)]:
            subjects = _zero_subject(sent, ms, z)
            if into is denied and subjects:
                # the denial is about the class named in its own clause, with no other subject between
                last = max(x.end for x in subjects)
                if last > z.start() or _OTHER_SUBJECT_RE.search(sent, last, z.start()):
                    subjects = []
                if vetoed or not subjects:
                    # a carve-out (or another subject): the class is not denied its economics; any other denial of
                    # it in the filing is not read either (``carved``)
                    for subj in subjects or _zero_subject(sent, ms, z):
                        for one in _members(ms, subj):
                            if one.target != _FOREIGN and vetoed:
                                carved.add(one.target)
                    continue
            for one in dict.fromkeys(x for subj in subjects for x in _members(ms, subj)):
                if one.target != _FOREIGN:
                    into.setdefault(one.target, []).append(
                        _ev(text, s, e, s + z.start(), s + z.end(), z.group(0))
                    )
        if not denials and _denial_vetoed(sent):
            # a carved-out dividend denial that is no zero by itself ("... winding-up the Company, except pro rata
            # in a sale"): the class keeps some economics, so a bare denial of it elsewhere is not read either
            for d in _DIVIDEND_DENIAL_RE.finditer(sent):
                for subj in _zero_subject(sent, ms, d):
                    if subj.end <= d.start() and not _OTHER_SUBJECT_RE.search(
                        sent, subj.end, d.start()
                    ):
                        carved.update(x.target for x in _members(ms, subj) if x.target != _FOREIGN)
        zeros += denials
        if (
            not zeros
            and not _AS_CONVERTED_RE.search(sent)
            and not _deferred_exception(sent)
            # a class denied dividends but sharing equally on a liquidation is neither 0 nor 1: undecided
            and not _DIVIDEND_DENIAL_RE.search(sent)
        ):
            for q in _EQUAL_RE.finditer(sent):
                if not _ECON_RE.search(sent):
                    break
                idx = _equal_classes(sent, ms, q)
                if (idx is None or len(idx) < 2) and _GENERIC_SUBJECT_RE.search(sent[: q.start()]):
                    # the subject is the classes in general: "The rights are identical, including liquidation and
                    # dividend rights" (HIMS), "The Company has two classes of common stock that are virtually
                    # identical in all economic respects" (HEI): the classes named before it in this sentence, else
                    # in the sentence before
                    named = {m.target for m in ms if m.end <= q.start() and m.target != _FOREIGN}
                    if len(named) < 2:
                        ps, _ = _sentence(text, max(s - 2, 0), max(s - 2, 0))
                        prev = _mentions(text[ps:s], classes)
                        named |= {m.target for m in prev if m.target != _FOREIGN}
                    idx = sorted(named)
                if idx is not None and len(idx) >= 2:
                    ev = _ev(text, s, e, s + q.start(), s + q.end(), q.group(0))
                    if _equal_undecided(sent, q):
                        # negated, carved out or excepting an economic right: the classes it names are not read
                        # as equal, and no other sentence makes them so (``weigh``)
                        for i in idx:
                            undecided.setdefault(i, []).append(ev)
                    else:
                        edges.extend(_Edge(a, idx[0], 1.0, "equal", ev) for a in idx[1:])
                    break
                # else the sentence's next equal phrase may name its classes ("has the same rights, powers ... and
                # ranks equally in all matters with the Class A Common Stock", LEU)
        for f in _FRACTION_RE.finditer(sent):
            subj, ref = _before(ms, f.start()), _after(ms, f.end())
            if subj and ref and _FOREIGN not in (subj.target, ref.target):
                k = float(f.group(1)) / 100
                ev = _ev(text, s, e, s + f.start(), s + f.end(), f.group(0))
                edges.append(_Edge(subj.target, ref.target, k, "fraction", ev))
        if _MULTIPLE_ECON_RE.search(sent):
            for x in _MULTIPLE_RE.finditer(sent):
                k = parse_number(x.group(1))
                subj, ref = _before(ms, x.start()), _after(ms, x.end())
                if k and subj and ref and _FOREIGN not in (subj.target, ref.target):
                    ev = _ev(text, s, e, s + x.start(), s + x.end(), x.group(0))
                    edges.append(_Edge(subj.target, ref.target, k, "multiple", ev))
        for a in _AS_CONVERTED_RE.finditer(sent):
            for m in ms:
                if m.target != _FOREIGN:
                    stated.setdefault(m.target, []).append(
                        _ev(text, s, e, s + a.start(), s + a.end(), a.group(0))
                    )
        if not _UPC_RE.search(sent):
            for c in _CONVERT_RE.finditer(sent):
                got = _conversion(sent, c, ms)
                if got is None:
                    subj = _before(ms, c.start())
                    if subj is not None and subj.target != _FOREIGN:
                        stated.setdefault(subj.target, []).append(
                            _ev(text, s, e, s + c.start(), s + c.end(), c.group(0))
                        )
                if got is not None:
                    subj, ref, k = got
                    ev = _ev(text, s, e, s + c.start(), s + c.end(), c.group(0))
                    edges.extend(
                        _Edge(one.target, ref, k, "converted", ev)
                        for one in _members(ms, subj)
                        if one.target != _FOREIGN
                    )
    return zero, [x for x in edges if x.a != x.b], stated, denied, carved, undecided


# "except as described below, are identical to the Class A ordinary shares" (BCCQ, a SPAC whose founder shares waive
# their trust liquidation rights): the exceptions are stated elsewhere, so the sentence reads equal only when it names
# its exception and that exception is about voting alone, never economics.
_DEFERRED_EXCEPT_RE = re.compile(
    r"\bexcept as (?:described|set forth|provided|noted|discussed)\s+(?:below|herein(?:after)?|hereafter)\b",
    re.I,
)
_NAMED_EXCEPT_RE = re.compile(
    r"\bexcept\s+(?:that|for|with respect to|as to|in respect of)\b(?P<what>.*)", re.I | re.S
)
_EXCEPT_ECON_RE = re.compile(
    r"dividend|distribut|liquidat|econom|earnings|redemption|redeem|trust|assets", re.I
)


_EQUAL_EXCEPT_RE = re.compile(
    r"\b(?:except\s+(?:that|for|with respect to|as to|in respect of)|other than)\b", re.I
)
# where an exception's words end: a semicolon, a closing parenthesis (a table heading's "(in thousands, except for
# share and per share amounts)"), the sentence's end, or a comma that starts a new clause (", and the classes share
# equally"); a comma inside the exception (", with respect to dividends,") does not end it
_EXCEPT_END_RE = re.compile(
    r";|\)|\.\s|,\s+(?:and|but|while|whereas|which|provided|however|including)\b", re.I
)


def _economic_exception(sent: str) -> bool:
    """Whether an equal statement names an exception about economics in its own words ("except that Class B ...
    receives no dividends"); a voting-only exception ("except with respect to voting") keeps the classes equal. Every
    exception in the sentence is read ("except with respect to voting, and except that Class B receives no
    dividends"), each to the end of its clause (``_EXCEPT_END_RE``)."""
    for named in _EQUAL_EXCEPT_RE.finditer(sent):
        rest = sent[named.end() :]
        end = _EXCEPT_END_RE.search(rest)
        if _EXCEPT_ECON_RE.search(rest[: end.start()] if end else rest):
            return True
    return False


def _deferred_exception(sent: str) -> bool:
    """Whether an equal statement defers its exceptions ("except as described below") without naming a voting-only
    one in the same sentence."""
    if not _DEFERRED_EXCEPT_RE.search(sent):
        return False
    named = _NAMED_EXCEPT_RE.search(sent)
    return named is None or bool(_EXCEPT_ECON_RE.search(named.group("what")))


# The classes an equal statement is about: the run of classes named just before it in its clause, joined only by
# "and", "or", commas, "the", "our" or "holders of" (GOOGL's "Class A, Class B, and Class C stock are identical"),
# plus one compared right after it ("the same rights ... as holders of class B common stock", MSTR; "identical to the
# Class A ordinary shares", SAAQ). A class named earlier in another phrase is not part of it (FLYX's liquidation
# sentence, where only Class A is "entitled to share ratably").
_JOIN_RE = re.compile(r"^[\s,]*(?:(?:and|or|&)\s+)?(?:(?:the|our|holders of)\s+)*$", re.I)
_COMPARED_RE = re.compile(
    r"^[^.;]{0,60}?\b(?:as|to|with)\s+(?:(?:that|those) of\s+)?(?:(?:the|our|other|each|holders? of)\s+)*",
    re.I,
)


# An equal statement whose subject is the classes in general ("The rights are identical", "the rights of the two
# classes ... are identical"): only then do the classes named in the sentence before count.
_GENERIC_SUBJECT_RE = re.compile(r"^\s*the rights\b|\b(?:the|these|both|two) classes\b", re.I)


def _equal_classes(sent: str, ms: list[_Mention], q: re.Match[str]) -> list[int] | None:
    """The cover classes an equal statement names, or None when it names none before it (look at the sentence before)."""
    clause = max(sent.rfind(";", 0, q.start()), sent.rfind(":", 0, q.start())) + 1
    before = [m for m in ms if clause <= m.start and m.end <= q.start()]
    if not before:
        return None
    run = [before[-1]]
    for m in reversed(before[:-1]):
        if not _JOIN_RE.match(sent[m.end : run[-1].start]):
            break
        run.append(m)
    cmp = _COMPARED_RE.match(sent[q.end() :])
    if cmp:
        nxt = _after(ms, q.end() + cmp.end())
        if nxt is not None and nxt.start == q.end() + cmp.end():
            run.append(nxt)
    return sorted({m.target for m in run if m.target != _FOREIGN})


# Where a statement that a class is outside earnings finds its subject. An adjective ("vote-only Class B common
# stock", FUBO) names the class right after it; otherwise the subject is the first class named in the trigger's
# clause (clauses end at ";" or ":", and a "because"/"since"/"as"/"while"/"whereas"/"although" clause starts anew:
# ENHA's "computed on Class A common stock only, because Class B common stock does not participate"; a bullet "•"
# too: SMR's glossary), or, when that clause names no class (a pronoun or a predicate joined by "and"), the clause
# before it. A clause that names two different classes before the statement leaves it unread: never a guess.
_ADJECTIVE_ZERO_RE = re.compile(r"non-?economic|vot(?:e|ing)[- ]only", re.I)
_CLAUSE_RE = re.compile(
    r"[;:•]|,?\s+(?:because|since|as|while|whereas|although)\s+"
    r"|\s+and\s+(?=(?:has|have|is|are|does|do|will|carr(?:y|ies))\b)",
    re.I,
)


# A table that runs into prose with no period ("... $ 0.28 $ 0.23 The Company's Class V Common Stock does not
# participate", RSI): a figure followed by a capitalized word starts a new clause.
_TABLE_RUN_RE = re.compile(r"\d[\d,.)]*\s+(?=[A-Z][a-z])")


# The adjective as a predicate ("The Class B common stock and Class C common stock are non-economic", ARES): its
# subject is before it, found like any other statement's.
_PREDICATE_RE = re.compile(r"\b(?:is|are|was|were|be)\s+(?:each\s+|both\s+)?$", re.I)


def _zero_subject(sent: str, ms: list[_Mention], z: re.Match[str]) -> list[_Mention]:
    """The classes a statement that a class is outside earnings is about: one class, or a joined run of classes before
    it in its clause ("Class B common stock and Class C common stock are non-economic"); empty when not read.
    """
    if _ADJECTIVE_ZERO_RE.fullmatch(z.group(0)) and not _PREDICATE_RE.search(
        sent[max(0, z.start() - 20) : z.start()]
    ):
        nxt = _after(ms, z.end())
        return [nxt] if nxt is not None and nxt.start - z.end() <= 60 else []
    cuts = sorted(
        {
            0,
            *(m.end() for m in _CLAUSE_RE.finditer(sent, 0, z.start())),
            *(m.end() for m in _TABLE_RUN_RE.finditer(sent, 0, z.start())),
        }
    )
    ends = [*cuts[1:], z.start()]
    # the trigger's own clause first, then each clause before it ("Multiple Voting Shares, as defined herein, are
    # excluded ... as they do not participate in earnings", GLAS: the subject is a pronoun's antecedent)
    for lo, hi in reversed(list(zip(cuts, ends, strict=True))):
        inside = [m for m in ms if m.start >= lo and m.end <= hi]
        if inside:
            # two different classes named before the statement in its clause: which one it is about is not read
            # (QNT: "Each share of Class B ... for ... one share of Class A common stock and has no economic rights"),
            # unless they are one joined run ("Class B ... and Class C ..."): then the statement is about each
            units = {("g", m.group) if m.group >= 0 else ("t", m.target) for m in inside}
            if len(units) == 1:
                return [inside[0]]
            joins = [sent[a.end : b.start] for a, b in zip(inside, inside[1:])]
            joined = all(_JOIN_RE.match(j) for j in joins)
            # a list has an "and" or "or" in it: two classes with only a comma between them are a contrast or a
            # preamble ("Unlike the Class A common stock, the Class B common stock has no economic rights"), and
            # which one the statement is about is not read (PR #769 review)
            listed = any(re.search(r"\b(?:and|or)\b|&", j, re.I) for j in joins)
            return inside if joined and listed else []
    nxt = _after(ms, z.end())
    return [nxt] if nxt is not None else []


_EACH_N_RE = re.compile(
    r"\b(?:each|every)\s+" + _NUM + r"\s+(?:\w+\s+){0,2}?(?:shares?\s+of\s+)?(?:the\s+|our\s+)?$",
    re.I,
)
# An aggregate holding block ("COH owns 845,385 shares of our Class A common stock, which are convertible into 1,127
# shares of Common Stock", MBIO): a share count before the subject without "each"/"every" is a block of shares, never
# a per-share ratio (reading it as 1 -> 1,127 overstated MBIO by ~130x).
_HOLDING_COUNT_RE = re.compile(
    r"\b(\d[\d,]*(?:\.\d+)?)\s+(?:(?:thousand|million|billion)\s+)?(?:\w+\s+){0,2}?shares\s+of\s+(?:the\s+|our\s+)?$"
    r"|\b(\d{1,3}(?:,\d{3})+)\s+(?:the\s+|our\s+)?$",
    re.I,
)


def _conversion(
    sent: str, c: re.Match[str], ms: list[_Mention]
) -> tuple[_Mention, int, float] | None:
    """(subject, target, ratio) of "<subject> ... convertible into N <target>", "... to <target> on a N:1 basis" or
    "... into <target> on a one-for-one basis"; None when the sentence does not say all three."""
    subj = _before(ms, c.start())
    if subj is None or subj.target == _FOREIGN:
        return None
    rest = sent[c.end() : c.end() + 200]
    # "Each ten shares of Class B ordinary shares are convertible ... into one share of Class A" (SRAD): N of the
    # subject convert into M of the target, so one subject share is M/N
    prefix = sent[max(0, subj.start - 60) : subj.start]
    per = _EACH_N_RE.search(prefix)
    each = parse_number(per.group(1)) if per else 1.0
    if not each:
        return None
    block = _HOLDING_COUNT_RE.search(prefix) if per is None else None
    is_holding_block = (
        block is not None and float((block.group(1) or block.group(2)).replace(",", "")) != 1.0
    )
    tail = _CONVERT_TAIL_RE.match(rest) if not is_holding_block else None
    if tail:
        k = parse_number(tail.group(1))
        k = k / each if k else k
        ref = _after(ms, c.end() + tail.end())
        if k and ref and ref.start - (c.end() + tail.end()) <= 25 and ref.target != _FOREIGN:
            gap = sent[c.end() + tail.end() : ref.start]
            if not re.search(r"million|billion|%|\$", gap, re.I):
                return subj, ref.target, k
    basis = _BASIS_RE.search(rest)
    one = _ONE_FOR_ONE_RE.search(rest)
    for hit, k in ((basis, None), (one, 1.0)):
        if hit is None:
            continue
        # the target is the first class after the verb, before the basis ("convertible to Class A shares on a 100:1
        # basis", TRLV) or after it ("convertible, share for share, into Class A common stock", CMCSA)
        ref = _after(ms, c.end())
        if ref is None or ref.target == _FOREIGN or ref.start > c.end() + len(rest):
            continue
        ratio = k if k is not None else parse_number(hit.group(1))
        if ratio:
            return subj, ref.target, ratio / each
    return None


def weigh(
    classes: tuple[ShareClass, ...] | list[ShareClass],
    text: str,
    *,
    eps_per_share: Evidence | None = None,
    eps_classes: frozenset[int] = frozenset(),
    cfg: ExtractorConfig = DEFAULT_EXTRACTOR_CONFIG,
) -> Weighting:
    """Each class's weight, read from ``text`` (see the module docstring). ``eps_per_share``: the caller found the
    same basic EPS for every class (weight-1 evidence for all). ``eps_classes``: the classes with a per-class EPS share
    count of their own (a class stated outside earnings that has one is a conflict)."""
    cl = tuple(classes)
    n = len(cl)
    zero, edges, stated, denied, carved, undecided = _read(text, cl)
    # a denial carved out anywhere (a carve-out sentence about the class) leaves every denial of it unread
    denied = {i: evs for i, evs in denied.items() if i not in carved}
    # a zero only a dividend-and-liquidation denial states: weighted 0, never AUTO (``zero_by_denial``)
    by_denial = {i for i in denied if i not in zero}
    for i, evs in denied.items():
        zero.setdefault(i, []).extend(evs)
    if eps_per_share is not None and n >= 2:
        edges.extend(_Edge(i, 0, 1.0, "equal", eps_per_share) for i in range(1, n))
    conflict: dict[int, list[Evidence]] = {}
    for i, evs in zero.items():
        clash = [x for x in edges if i in (x.a, x.b) and x.kind != "converted"]
        if clash or i in eps_classes:
            conflict[i] = [*evs, *(x.ev for x in clash)]
    edges = [x for x in edges if x.a not in zero and x.b not in zero]  # zero overrides a conversion
    touched = {x.a for x in edges} | {x.b for x in edges}
    tokens = {
        i
        for i, c in enumerate(cl)
        if c.value <= cfg.token_class_max_shares
        and i not in zero
        and i not in touched
        and i
        not in stated  # its terms are stated but give no weight: never a token (ARXS's convertible share)
    }
    nonzero = [i for i in range(n) if i not in zero and i not in tokens]
    weights: dict[int, float] = {}
    how: dict[int, str] = {}
    evid: dict[int, list[Evidence]] = {i: list(zero.get(i, [])) for i in range(n)}
    for x in edges:
        evid[x.a].append(x.ev)
        evid[x.b].append(x.ev)
    for i, evs in stated.items():
        if (
            cl[i].value <= cfg.token_class_max_shares
        ):  # shown only where it kept a class from being a token
            evid[i].extend(evs)
    if not nonzero and not tokens:
        # every class stated outside earnings: no class is the unit, so nothing can be counted
        for i in zero:
            conflict.setdefault(i, list(zero[i]))
    if len(nonzero) == 1:
        weights[nonzero[0]] = 1.0
        how[nonzero[0]] = "only"
    elif nonzero:
        comps = _components(nonzero, edges)
        biggest = max(len(c) for c in comps)
        main = [c for c in comps if len(c) == biggest]
        for comp in comps:
            if len(main) != 1 or comp is not main[0]:
                for i in comp:
                    how[i] = "unread"
        if len(main) == 1:
            w, bad = _solve(main[0], edges)
            weights.update(w)
            for i in bad:
                how[i] = "conflict"
    for i, evs in undecided.items():
        # a class an equal-looking sentence leaves undecided keeps no weight from equality (the one class not stated
        # outside earnings, ``only``, is not read from equality and stands)
        if i in weights and how.get(i) is None:
            how[i] = "unread"
            evid[i].extend(evs)
    out: list[ClassWeight] = []
    figure_wo_tokens = sum(cl[i].value * w for i, w in weights.items())
    base = figure_wo_tokens or sum(c.value for c in cl)
    for i, c in enumerate(cl):
        evs = tuple(dict.fromkeys(evid[i]))
        if i in conflict:
            out.append(ClassWeight(c, None, "conflict", tuple(dict.fromkeys(conflict[i]))))
        elif i in zero:
            out.append(ClassWeight(c, 0.0, "none", evs, by_denial=i in by_denial))
        elif i in tokens:
            small = c.value < cfg.token_class_max_fraction * base
            out.append(ClassWeight(c, None, "token" if small else "unread", evs))
        elif how.get(i) in ("unread", "conflict"):
            out.append(ClassWeight(c, None, how[i], evs))
        elif i in weights:
            w = weights[i]
            mine = [x for x in edges if i in (x.a, x.b)]
            # a weight of 1 that rests only on a one-for-one conversion is as converted, not stated equal (GPUS:
            # "convertible ... into Class A common stock on a one-for-one basis"): ``class-weighted``, never AUTO
            kind = how.get(i) or (
                "equal"
                if w == 1.0
                and all(x.k == 1.0 for x in mine)
                and any(x.kind != "converted" for x in mine)
                else "ratio"
            )
            out.append(ClassWeight(c, w, kind, evs))
        else:
            out.append(ClassWeight(c, None, "unread", evs))
    return Weighting(tuple(out))


def _components(nodes: list[int], edges: list[_Edge]) -> list[list[int]]:
    parent = {i: i for i in nodes}

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for x in edges:
        if x.a in parent and x.b in parent:
            parent[find(x.a)] = find(x.b)
    groups: dict[int, list[int]] = {}
    for i in nodes:
        groups.setdefault(find(i), []).append(i)
    return list(groups.values())


def _solve(comp: list[int], edges: list[_Edge]) -> tuple[dict[int, float], set[int]]:
    """Weights within one connected group, relative to its unit: the target of a ratio that is never itself the
    subject of one (GTBIF's subordinate voting share), else the first class; inconsistent readings are a conflict.
    """
    inside = [x for x in edges if x.a in comp and x.b in comp]
    subjects = {x.a for x in inside if x.k != 1.0}
    targets = [x.b for x in inside if x.k != 1.0 and x.b not in subjects]
    root = targets[0] if targets else min(comp)
    w: dict[int, float] = {root: 1.0}
    bad: set[int] = set()
    changed = True
    while changed:
        changed = False
        for x in inside:
            if x.b in w and x.a not in w:
                w[x.a] = x.k * w[x.b]
                changed = True
            elif x.a in w and x.b not in w:
                w[x.b] = w[x.a] / x.k
                changed = True
            elif x.a in w and x.b in w and abs(w[x.a] - x.k * w[x.b]) > 1e-9 * max(w[x.a], 1.0):
                bad.update((x.a, x.b))
    return w, bad


# ---------------------------------------------------------------------------------------------------------------
# what the steward reads
# ---------------------------------------------------------------------------------------------------------------

_QUOTE = 420
# Two documents read as one text for class terms (a filing and its annual report or exhibit): a sentence never
# runs from one into the other.
TEXT_JOIN = ". \n"


def _q(ev: Evidence) -> str:
    s = ev.sentence
    return f"“{s[:_QUOTE]}{'…' if len(s) > _QUOTE else ''}”"


def _w(x: float) -> str:
    return f"{x:g}"


def describe(w: Weighting) -> str:
    """The note's sentences on the classes: each class's count and weight with the words behind it, the weighted
    figure and the raw sum beside it (marked not offered when it differs), or, with no figure, what is missing.
    """
    parts: list[str] = []
    quoted: set[str] = set()
    for c in w.classes:
        v = f"{c.cls.label} {c.cls.value:,.0f}"
        if c.how == "only":
            why = "the only class the filing does not place outside earnings"
            parts.append(f"{v} x1 ({why})")
        elif c.how in ("equal", "ratio", "none"):
            x = f"{v} x{_w(c.weight or 0.0)}"
            if c.evidence:
                s = c.evidence[0].sentence
                x += " (the same sentence)" if s in quoted else f" ({_q(c.evidence[0])})"
                quoted.add(s)
            parts.append(x)
        elif c.how == "token":
            parts.append(f"{v} left out (a token class whose economics the filing does not state)")
        elif c.how == "conflict":
            quotes = "; ".join(_q(e) for e in c.evidence[:2])
            parts.append(f"{v}: the filing's readings disagree ({quotes})")
        elif c.evidence:
            parts.append(
                f"{v}: its terms are stated without a weight that can be read ({_q(c.evidence[0])})"
            )
        else:
            parts.append(
                f"{v}: no sentence stating its share of earnings, dividends or liquidation was located"
            )
    fig = w.figure
    head = "Share classes, each weighted by the filing's own words: " + "; ".join(parts) + "."
    if fig is None:
        missing = ", ".join(c.cls.label for c in w.unresolved)
        return (
            f"{head} No value offered: the economics of {missing} are not established (raw sum of the classes "
            f"{w.raw:,.0f}, not offered). Enter the count with Fix… once the filing shows which classes share in "
            "earnings."
        )
    raw = (
        ""
        if abs(fig - w.raw) < 0.5
        else f" The raw sum of the classes, {w.raw:,.0f}, is not offered."
    )
    return f"{head} Weighted count {fig:,.0f}.{raw}"


def passages(w: Weighting, source_ref: str, limit: int = 4) -> list[LocatedPassage]:
    """One located passage per distinct sentence behind a weight (kind ``class-economics``), at most ``limit``."""
    seen: dict[int, Evidence] = {}
    for c in w.classes:
        for e in c.evidence:
            seen.setdefault(e.offset, e)
    return [
        LocatedPassage(
            kind="class-economics",
            source_ref=source_ref,
            anchor=e.anchor[:80],
            excerpt=f"… {e.sentence} …",
            offset=(
                e.offset if e.offset >= 0 else None
            ),  # -1: the filing's tagged facts, not its text
        )
        for e in list(seen.values())[:limit]
    ]


__all__ = [
    "NUMBER_MULTIPLIERS",
    "NUMBER_WORDS",
    "ClassWeight",
    "Evidence",
    "TEXT_JOIN",
    "ShareClass",
    "Weighting",
    "class_from_member",
    "class_from_phrase",
    "describe",
    "parse_number",
    "passages",
    "weigh",
]
