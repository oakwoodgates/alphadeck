"""The SEC split extractor: a filing's split ratio, its first session at the new price, and the
verbatim passage that states them. Pure and deterministic: fixed patterns over the filing's own
words, no model (invariant #3). It locates; ``domain/splits.py`` and the operator decide what the
split list holds.

Ranges, past, known, superseded, called-off and pre-listing ratios are set aside; exactly one
distinct ratio must remain, or it abstains and says why; it never picks between two. Rules:
``docs/FILINGS.md``.
"""

from __future__ import annotations

import calendar
import html
import re
from collections.abc import Collection, Iterable
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from fractions import Fraction

from domain.splits import PAST_RATIO_ONLY
from domain.trading_days import is_scheduled_day
from ingest.edgar import split_calloff
from ingest.edgar.submission import FilingDocument as FilingDocument
from ingest.edgar.submission import submission_documents as submission_documents

# what makes a sentence ABOUT a split (``_SPLIT_CUE``) and its DIRECTION cues (``_REVERSE_CUE``, ``_FORWARD_CUE``,
# ``_FORWARD_SENTENCE_CUE``) follow the number words

# a ratio this close after one of these words is an authorized RANGE, a ceiling or a HYPOTHETICAL
# ("exceeds 1-for-12", "assuming ... a Ratio of 1:200"), not the ratio set
_RANGE_LOOKBACK = 80
_RANGE_CUE = re.compile(
    r"\b(?:range|ranging|between|up\s+to|not\s+(?:less|more|greater|fewer)\s+than|"
    r"no\s+(?:less|more|greater|fewer)\s+than|maximum|minimum|any\s+whole\s+number|at\s+least|"
    r"as\s+(?:low|high)\s+as|exceed(?:s|ed|ing)?|assum(?:e|es|ed|ing)|hypothetical(?:ly)?|illustrat\w*|"
    r"for\s+example)\b",
    re.I,
)

# a ratio whose sentence's every date is this far before the filing's effective date is a PAST split
HISTORICAL_GAP_DAYS = 90

_UNITS = {
    "zero": 0,
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
    "thirteen": 13,
    "fourteen": 14,
    "fifteen": 15,
    "sixteen": 16,
    "seventeen": 17,
    "eighteen": 18,
    "nineteen": 19,
    "twenty": 20,
    "thirty": 30,
    "forty": 40,
    "fifty": 50,
    "sixty": 60,
    "seventy": 70,
    "eighty": 80,
    "ninety": 90,
}
_WORD = (
    r"(?:zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|"
    r"sixteen|seventeen|eighteen|nineteen|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|hundred|"
    r"thousand)"
)
# "and" joins only after hundred/thousand ("two hundred and fifty") — so "one-for-five and one-for-fifty"
# never reads "five and one" as a single number
_WORDNUM = rf"{_WORD}(?:[\s-]+{_WORD}|(?:(?<=hundred)|(?<=thousand))\s+and\s+{_WORD})*"
_DIGNUM = r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?"


# "twenty-eight and one-half (28.5)": a word number may end "and one half"
_HALF = r"\s+and\s+(?:one|a)[\s-]+half"


def _num(name: str) -> str:
    """One number: words (with an optional "and one half") and an optional ``(digits)`` restatement, or
    digits."""
    return (
        rf"(?:(?P<{name}w>{_WORDNUM}(?:{_HALF})?)(?:\s*\(\s*(?P<{name}p>{_DIGNUM})\s*\))?|"
        rf"(?P<{name}d>{_DIGNUM}))"
    )


_REVERSE_CUE_CORE = (
    r"reverse\s+(?:[\w-]+\s+)?split|reverse-split|(?:share|stock)\s+consolidat|"
    r"combined\s+into|combine\s+into"
)
# "consolidat…" is a reverse split only in its SHARE sense ("a consolidation of its common shares",
# "consolidated into one (1)", "post-consolidation", "the Consolidation"), never the accounting one
# ("consolidated financial statements", "eliminated upon consolidation"); "reclassified into" is a
# reverse cue only before a number ("reclassified into one (1) share")
_SHARE_WORD = r"(?:shares?|stock|ADSs?|ADRs?)\b"
# the words between "consolidat…" and the shares it consolidates: "a consolidation of its common
# shares", "consolidated all of its issued and outstanding Class A Multiple Voting Shares"
_SHARE_QUALIFIER = (
    r"(?:the|its|our|their|all|every|each|of|issued|and|outstanding|existing|common|ordinary|class\s+\w|\w+['’]s|"
    rf"(?-i:[A-Z][\w-]*)|[\d,.]+|\(\s*[\d,.]+\s*\)|{_WORD})"
)
_ACCOUNTING_NOUN = (
    r"(?:condensed\s+)?(?:financial|statements?|balance|results|interim|net|income|subsidiar\w*)\b"
)
_CONSOLIDATION_OF_SHARES = (
    rf"\bconsolidat\w*\s+(?:into\b|at\s+(?:a|the)\s+ratio\b|on\s+an?\s+(?:{_WORD}|\d)|"
    rf"(?!{_ACCOUNTING_NOUN})(?:{_SHARE_QUALIFIER}\s+){{0,8}}?{_SHARE_WORD})|"
    rf"\b{_SHARE_WORD}\s+"
    r"(?:(?:will|would|shall|to|be|been|being|is|are|was|were|has|have|had|then|automatically)\s+){0,4}"
    r"consolidat|\b(?:pre|post)[\s-]*consolidat|\bconsolidation\s+ratio\b|"
    # a ratio right before it: "completed a 201:1 consolidation", "a 1-for-10 consolidation"
    rf"(?:\d\s*:\s*\d+|\bfor[\s-]+(?:[\d.]+|{_WORD}))\s*\)?\s*(?:-\s*)?consolidat|"
    # the defined term: (the "Consolidation"), "the 2024 Consolidation"
    r"(?-i:\b[Tt]he\s+[“\"]?\s*(?:\d{4}\s+)?Consolidation\b)"
)
_REVERSE_CUE = re.compile(
    rf"{_REVERSE_CUE_CORE}|{_CONSOLIDATION_OF_SHARES}|reclassified\s+into\s+(?:{_WORD}|\d|a\s+single)\b",
    re.I,
)
_FORWARD_CUE = re.compile(
    r"forward\s+(?:[\w-]+\s+)?split|stock\s+dividend|share\s+subdivision|subdivi", re.I
)
# In the ratio's OWN sentence only (never the document's direction), and only when that sentence
# names no direction itself: a split "with a proportionate increase in the number of shares of
# authorized common stock" (or "a proportional increase"), or one paid as "additional shares", is a
# forward split; never "without a proportionate increase"
_FORWARD_SENTENCE_CUE = re.compile(
    r"\bproportion(?:ate|al)(?:ly)?\s+increase[sd]?\b[^.;]{0,60}?\bauthori[sz]ed\b|"
    r"\badditional\s+(?:shares|ADSs)\b",
    re.I,
)
_NEGATED_BEFORE = re.compile(r"\b(?:without|no|not|never)\s+(?:an?\s+|any\s+)?$", re.I)

# A ratio's sentence must have this much of a split in it, or the "N for M" is something else; and
# only a sentence about the split dates it (``_cued_dates``). An ADS RATIO CHANGE is a split of the
# ADS ("the same effect as a one-for-thirty reverse ADS split"). Each word counts in its SHARE sense
# only, so "consolidating entities", "the combined company", "reverse osmosis" and "tectonic
# subdivisions" never qualify:
# - "consolidat…": a consolidation OF SHARES (``_CONSOLIDATION_OF_SHARES``; and, for this test only,
#   "a consolidation of the Company's authorised, issued and outstanding shares", commas between);
# - "combin…": shares combined INTO fewer ("every 300 shares … were combined into one"), a "share
#   combination", a "combination of … shares"; never a company, entity or business combined, nor a
#   "business combination";
# - "subdivi…": a share subdivision, a subdivision of (or shares subdivided into) shares; "unissued"
#   / "authorised" may sit among the qualifiers;
# - "revers…": a reverse split or consolidation, "pre-/post-reverse".
_COMBINATION_OF_SHARES = (
    r"(?<!business\s)\bcombin(?:e|es|ed|ing)\b"
    r"(?:(?!\b(?:compan\w*|entit\w*|business\w*|group|operations|results|financial)\b)[^.;]){0,60}?\binto\b|"
    r"\b(?:share|stock)\s+combinations?\b|"
    rf"(?<!business\s)\bcombination\s+of\s+(?:{_SHARE_QUALIFIER}\s+){{0,8}}?{_SHARE_WORD}"
)
_SUBDIVISION_OF_SHARES = (
    r"\b(?:share|stock)\s+subdivi\w*|"
    r"\bsubdivi(?:de|des|ded|ding|sion|sions)\b(?:\s+(?:of|into))?\s+"
    rf"(?:(?:{_SHARE_QUALIFIER}|unissued|authori[sz]ed),?\s+){{0,8}}?{_SHARE_WORD}|"
    rf"\b{_SHARE_WORD}\s+(?:(?:will|would|shall|to|be|been|being|is|are|was|were|has|have|had)\s+){{0,4}}subdivided"
)
_CONSOLIDATION_OF_ISSUED_SHARES = (
    r"\bconsolidat\w*\s+of\s+"
    rf"(?:(?:{_SHARE_QUALIFIER}|unissued|authori[sz]ed),?\s+){{0,8}}?{_SHARE_WORD}"
)
_REVERSE_SENSE = (
    r"\breverse[\s-]+(?:[\w-]+[\s-]+){0,2}?(?:split|consolidat)|\b(?:pre|post)[\s-]*reverse\b"
)
_SPLIT_CUE = re.compile(
    rf"split|{_CONSOLIDATION_OF_SHARES}|{_CONSOLIDATION_OF_ISSUED_SHARES}|{_COMBINATION_OF_SHARES}|"
    rf"{_SUBDIVISION_OF_SHARES}|{_REVERSE_SENSE}|"
    r"reclassif|ratio\s+change|ADS\s+ratio",
    re.I,
)

# "1-for-16", "one-for-sixteen", "one (1) for nine (9)", "twenty five (25) -for- one (1)", "15 for 1"
_FOR = re.compile(
    rf"(?<![\w$.,]){_num('a')}\s*(?P<sep>-\s*for\s*-|-\s*for\s+|\s+for\s*-|\s+for\s+)\s*{_num('b')}"
    r"(?![\w]|[.,]\d)",
    re.I,
)
# "8:1", "1:300": only beside the WORD "ratio" (never the one inside "exploration") or a split word,
# never a clock time; a year (1900-2100) is never a side of one (``_plausible``)
_COLON_CUE_BEFORE = re.compile(r"\bratio\b", re.I)
_COLON = re.compile(
    r"(?<![\w$.:])(?P<ad>\d+(?:\.\d+)?)\s*:\s*(?P<bd>\d+(?:\.\d+)?)(?![\w:]|\.\d)(?!\s*[ap]\.?\s*m\b)",
    re.I,
)
_COLON_AFTER = re.compile(
    r"\s*\)?\s*(?:reverse|forward|stock\s+split|share\s+split|split|share\s+consolidation|consolidation|"
    r"basis)",
    re.I,
)
# "one (1) share for every sixteen (16)": NEW shares first, then OLD. The words between the two
# numbers are never a number themselves: "… on September 28, 2026 received two additional shares for
# every one pre-split share" reads "two … for every one", never "2026 … for every one".
_FOR_EVERY = re.compile(
    rf"(?<![\w$.,]){_num('a')}\s+(?:(?!{_WORD}\b)[A-Za-z][\w'-]*\s+){{0,6}}?for\s+(?:each|every)\s+"
    rf"{_num('b')}(?![\w]|[.,]\d)",
    re.I,
)
# "one additional share of common stock for every two shares owned" (a three-for-two paid as a stock
# dividend), "two additional shares for every one pre-split share" (a 3-for-1): the shares a holder
# RECEIVES on top of the ones held; B old shares become A + B
_ADDITIONAL = re.compile(r"\badditional\b", re.I)
# … and with NO number after "for each / every": "will receive four additional shares for each share
# of Common Stock held" (a 5-for-1), "three additional ADSs for every ADS held on the record date"
# (an ADS ratio change): one old share becomes 1 + A. The words themselves state a split, so the
# sentence is read with no split word in it.
_ADS_WORD = r"(?:ADSs?|ADRs?|American\s+Depositary\s+(?:Shares?|Receipts?))"
_HELD_UNIT = rf"(?:shares?|{_ADS_WORD})\b"
_ADDITIONAL_EACH = re.compile(
    rf"(?<![\w$.,]){_num('a')}\s+additional\s+(?:(?!for\b)[A-Za-z][\w'-]*\s+){{0,3}}?{_HELD_UNIT}"
    rf"(?:\s+(?!for\b)(?!{_WORD}\b)[A-Za-z][\w'-]*){{0,6}}?\s+for\s+(?:each|every)\s+"
    rf"(?:(?!{_WORD}\b)[A-Za-z][\w'-]*\s+){{0,2}}?{_HELD_UNIT}",
    re.I,
)
# … but with no split word in the sentence only for the shares a holder HOLDS: "held" ("for each
# then-held share"), "owned" or "of record", in the phrase or right after it (``_HELD_REACH``
# characters); a warrant's "3 Additional Shares for each Ordinary Share that the PIPE Investor
# purchases upon exercise" is no split
_HELD = re.compile(r"\bheld\b|\bowned\b|\bof\s+record\b", re.I)
_HELD_REACH = 40
# "a consolidation of its common shares on a 9-to-1 basis": "N-to-M" is read only right before
# "basis" (elsewhere "1-to-5 to 1-to-50" is a range); oriented like "N-for-M"
_TO_BASIS = re.compile(
    rf"(?<![\w$.,]){_num('a')}(?P<sep>\s*-\s*to\s*-\s*|\s+to\s+){_num('b')}(?=\s+basis\b)",
    re.I,
)
# "every fifteen (15) ... consolidated into one (1)" — OLD shares first, then NEW
_EVERY_INTO = re.compile(
    rf"\b(?:each|every)\s+{_num('a')}(?![\w]|[.,]\d)(?P<fill>[^;]{{0,250}}?)\b(?:into|become|becomes)\s+"
    rf"(?:and\s+(?:\w+\s+)?become\s+)?{_num('b')}(?![\w]|[.,]\d)",
    re.I,
)
# "a share consolidation of every ten shares ... into one share": the combining verb sits in the
# NOUN before "every", not between "every" and "into"
_CONSOLIDATION_OF = re.compile(r"\bconsolidation\s+of\s+$", re.I)
# "on the basis that 4 (four) such shares of common stock shall become 1 (one) share", read only in
# a sentence carrying a reverse-split cue: OLD shares first, then NEW. The words between are the
# shares' own class ("of common stock"; no number, no other verb), the verb is "shall / will become"
# or "be converted / combined / consolidated into", the NEW side names a share ("1 (one) share"),
# and it reads only as a REVERSE split (old > new): "the holders of 10 such shares will become
# entitled to 2 votes" or "up to 5 such shares will become exercisable for 20" is no ratio
_SUCH_SHARES = re.compile(
    rf"(?<![\w$.,]){_num('a')}(?![\w]|[.,]\d)(?:\s*\([A-Za-z][A-Za-z\s-]*\))?\s+such\s+shares\b"
    r"(?:\s+of\s+(?:(?!shall\b|will\b|be\b)[A-Za-z][\w'-]*\s+){0,4}?(?:stock|shares?))?\s+"
    rf"(?:(?:shall|will)\s+become|(?:shall|will)\s+be\s+(?:converted|combined|consolidated)\s+into)\s+"
    rf"{_num('b')}(?![\w]|[.,]\d)(?:\s*\([A-Za-z][A-Za-z\s-]*\))?\s+(?:new\s+)?"
    r"(?:(?:ordinary|common|class\s+\w+)\s+)?(?:shares?|stock)\b(?!\s+of\s+(?:\w+\s+){0,2}?preferred)",
    re.I,
)
# … and only as the terms of a basis: "on the basis that 4 (four) such shares", "whereby every 10 such shares" —
# never "the remaining 2,000 such shares will be converted into 400 shares" (a conversion of a holding)
_SUCH_LEAD = re.compile(
    r"\b(?:basis\s+(?:that|of|whereby)|such\s+that|so\s+that|whereby|pursuant\s+to\s+which)\s+"
    r"(?:(?:each|every)\s+)?$",
    re.I,
)
# a rights offering is no split: "Three Rights Shares For Every One Consolidated Share Held on the
# Record Date"
_RIGHTS_SHARES = re.compile(r"\brights?\s+(?:issue\s+)?shares?\b|\bnil[\s-]paid\b", re.I)
# "the consolidation of every ten shares into one share and the subsequent subdivision of each share into ten
# shares": a subdivision INTO a number beside a consolidation OF SHARES, in the same sentence or the next, nets the two
# (often to no change), so neither is read alone (``CONSOLIDATED_AND_SUBDIVIDED``)
_SUBDIVIDED_INTO = re.compile(
    rf"\bsubdivi\w*\b[^.;]{{0,120}}?\binto\s+(?:{_DIGNUM}|{_WORD})\b",
    re.I,
)
# … the consolidation a SHARE action: a consolidation or combination of shares, never the adjective
# in "the consolidated financial statements"
_SHARE_CONSOLIDATION = re.compile(
    rf"{_CONSOLIDATION_OF_SHARES}|{_CONSOLIDATION_OF_ISSUED_SHARES}|{_COMBINATION_OF_SHARES}|"
    r"\b(?:consolidat|combin)\w*\s+of\s+(?:each|every)\b",
    re.I,
)
_STANDALONE_ISSUED = re.compile(r"\bissued\b", re.I)
_UNISSUED = re.compile(r"\bunissued\b", re.I)
# how far back the subject of "be subdivided" may start
_SUBDIVIDED_SUBJECT_REACH = 150


def _subdivides_issued(sent: str) -> bool:
    """Does ``sent`` subdivide shares a holder HOLDS into a number (``_SUBDIVIDED_INTO``)? Not when
    "unissued" modifies the subdivided shares themselves (in "subdivision of ... into", or the
    subject of "subdivided") and no share in that phrase is plain "issued". In doubt, it subdivides
    issued shares."""
    for m in _SUBDIVIDED_INTO.finditer(sent):
        phrase = m.group(0)
        if not phrase.lower().startswith("subdivision"):
            subject = sent[max(0, m.start() - _SUBDIVIDED_SUBJECT_REACH) : m.start()]
            cut = max(subject.rfind(";"), subject.lower().rfind(", and"))
            phrase = subject[cut + 1 :] + phrase
        if _UNISSUED.search(phrase) and not _STANDALONE_ISSUED.search(phrase):
            continue  # quiet: subdivides unissued shares only
        return True
    return False


def _paired_sentences(d: "_Doc") -> set[tuple[int, int]]:
    """The sentences of ``d`` whose ratios are read with a subdivision (``CONSOLIDATED_AND_SUBDIVIDED``): a share
    consolidation and a subdivision of issued shares in the same sentence, or in two sentences side by side.
    """
    sents = [d.match[s:e] for s, e in d.spans]
    cons = [_SHARE_CONSOLIDATION.search(x) is not None for x in sents]
    sub = [_SUBDIVIDED_INTO.search(x) is not None and _subdivides_issued(x) for x in sents]
    out: set[tuple[int, int]] = set()
    for i, span in enumerate(d.spans):
        nxt = i + 1 < len(sents) and sub[i + 1]
        prev = i > 0 and cons[i - 1]
        if (cons[i] and (sub[i] or nxt)) or (sub[i] and prev):
            out.add(span)
    return out


_COMBINE_VERB = re.compile(r"combin|consolidat|reclassif|convert|chang|exchang|become", re.I)
# "every two (2) TO two hundred and fifty (250) … into one (1)": the "every" number opens a RANGE
_EVERY_RANGE = re.compile(rf"\s*(?:to|through|-)\s+(?:{_DIGNUM}|{_WORD})", re.I)

_MONTHS = {
    "jan": 1,
    "feb": 2,
    "mar": 3,
    "apr": 4,
    "may": 5,
    "jun": 6,
    "jul": 7,
    "aug": 8,
    "sep": 9,
    "oct": 10,
    "nov": 11,
    "dec": 12,
}
_MONTH = (
    r"(?:January|February|March|April|May|June|July|August|September|October|November|December|"
    r"Jan\.?|Feb\.?|Mar\.?|Apr\.?|Jun\.?|Jul\.?|Aug\.?|Sept?\.?|Oct\.?|Nov\.?|Dec\.?)"
)
# "August 31 , 2026" and "December 15 th , 2025" are dates too: a space may sit before the comma or
# the ordinal suffix
_DATE = re.compile(
    rf"\b(?P<m1>{_MONTH})\s+(?P<d1>\d{{1,2}})(?:\s?(?:st|nd|rd|th))?\s?,?\s+(?P<y1>(?:19|20)\d\d)\b|"
    rf"\b(?P<d2>\d{{1,2}})(?:st|nd|rd|th)?\s+(?P<m2>{_MONTH}),?\s+(?P<y2>(?:19|20)\d\d)\b|"
    r"\b(?P<y3>(?:19|20)\d\d)-(?P<m3>\d\d)-(?P<d3>\d\d)\b",
    re.I,
)

# A MONTH AND YEAR ("In June 2022", "our February 2023 1-for-400 share consolidation") dates a ratio only as its
# OWN date, to say it is a PAST split's (``_own_clause``) — never a split's date: it names no day. Read as the
# month's LAST day, the latest it can be. Capitalized only (never the verb "may").
_MONTH_YEAR = re.compile(
    r"\b(?P<m>January|February|March|April|May|June|July|August|September|October|November|December)\s+"
    r"(?P<y>(?:19|20)\d\d)\b"
)
# a ratio's OWN date is its sentence's nearest date at most this many characters from it; its clause reaches this
# far before the two (never past another date or ratio)
_OWN_DATE_REACH = 150
_CLAUSE_LEAD = 120

_TRADING_WORD = re.compile(r"\btrad(?:e|es|ed|ing)\b", re.I)
# A SESSION cue names the first session's own moment, so in a sentence about the split it is a
# trading date without the word "trade": "the Reverse Stock Split, which was effective on the OTC
# Markets at the open of business on December 15, 2025"
_SESSION = (
    r"market\s+opens?\b|markets\s+open|market\s+opening|opening\s+of\s+(?:the\s+)?(?:market|trading|business)|"
    r"open\s+of\s+(?:the\s+)?(?:market|business|trading)|commencement\s+of\s+trading"
)
_SESSION_CUE = re.compile(_SESSION, re.I)
# … but never a plan the sentence says was changed: "… a reverse stock split …, which was intended
# to become effective at the opening of the market on January 20, 2026, however, … the Company …
# elected to delay the effectiveness …"
_PLAN_CHANGED = re.compile(
    r"\b(?:delay(?:s|ed|ing)?|postpon\w*|intended\s+to|originally\s+(?:scheduled|expected|planned|intended))\b",
    re.I,
)
# "The first day of trading under the new ratio is expected to be October 29, 2025"
_FIRST_SESSION = (
    r"\bfirst\s+(?:trading\s+)?(?:day|date|session)\s+of\s+trading\b(?=[^.;]{0,160}?\b(?:(?:is|are)\s+"
    r"(?:expected|anticipated|scheduled|planned)\s+to\s+be|will\s+be)\b)"
)
_TRADING_CUE = re.compile(
    r"split[\s-]*adjusted|adjusted\s+basis|post[\s-]+(?:reverse[\s-]+)?(?:stock[\s-]+)?split|"
    rf"post[\s-]+consolidat\w*|consolidated\s+basis|split\s+basis|{_SESSION}|{_FIRST_SESSION}",
    re.I,
)
# … but a trading date comes only from a sentence ABOUT the split (``_SPLIT_CUE``) or one carrying a
# cue only a split has: a new ticker, a new name or a listing "at the opening of trading" names no
# split's first session. The cues: shares trading under their NEW CUSIP / ISIN or a NEW (ADS) ratio
# ("under the new CUSIP … when markets open on August 25, 2026"), on a split- /
# consolidation-ADJUSTED basis, and ADSs under their ADS-to-share ratio ("The new 1-to-1 ADS to
# ordinary share ratio will take effect prior to the commencement of trading …")
_SPLIT_TRADING_CUE = re.compile(
    r"(?:split|consolidation|combination|subdivision)[\s-]*adjusted|"
    r"post[\s-]+(?:reverse[\s-]+)?(?:stock[\s-]+)?split|post[\s-]+consolidat\w*|"
    r"consolidated\s+basis|\bnew\s+(?:CUSIP|ISIN)\b|\bnew\s+(?:ADS\s+|ADR\s+)?ratio\b|"
    r"\bAD[SR]s?[\s-]+to[\s-]+(?:ordinary[\s-]+|common[\s-]+)?shares?[\s-]+ratio\b|"
    r"\b(?:ordinary[\s-]+|common[\s-]+)?shares?[\s-]+to[\s-]+AD[SR]s?[\s-]+ratio\b",
    re.I,
)
# The LAST session at the old price is never the first at the new one: "The last day of trading of
# the pre-split shares … is planned to be Tuesday, January 28, 2025", "… (the “Effective Date” and
# the last trading day of the prior ISIN / CUSIP / WKN)"; a sentence naming it gives no trading date
_LAST_SESSION = re.compile(
    r"\b(?:last|final)\s+(?:trading\s+(?:day|date|session)|(?:day|date|session)\s+(?:of|for)\s+trading)\b",
    re.I,
)
# "the first date when the Company's ordinary shares will begin trading … after implementation of
# the reverse split will be Monday, October 5, 2026": a start-of-trading phrase, only in a sentence
# about a split
_TRADING_START = re.compile(r"\b(?:begin|commence|start)s?\s+(?:to\s+)?trad(?:e|ing)\b", re.I)
# "... when markets open on the next business trading day": the first session is the day after the date stated
_NEXT_DAY = re.compile(r"\b(?:next|following)\s+(?:(?:business|trading|market)\s+)+day\b", re.I)
# "effective as of 5:00 p.m. … on …", "will take effect on …", "Effective June 12, 2025, … filed …",
# the British "with effect from 27 July 2026 (the “Effective Date”)" and "This is equivalent to a
# 1-for-40 reverse stock split, and will go into effect on January 30, 2025.": the "go" family in
# every tense (go / goes / going / went / gone into effect), as broad as "take(s) / took effect"
_LEGAL_CUE = re.compile(
    r"\beffective\b|takes?\s+effect|took\s+effect|with\s+effect\s+from|effected\b[^.;]{0,120}?\bon\b|"
    r"\b(?:go|goes|going|went|gone)\s+into\s+effect\b",
    re.I,
)

# A date a MEETING was held on dates the meeting, never a split: "… adopted by special resolution
# passed at extraordinary general meeting of shareholders of the Company held on 10 September 2026
# …", "Announcement of Notice Convening Extraordinary General Meeting on September 10, 2026". The
# words between "meeting" and the date never name the split's own event (an effect, trading, the
# split itself): "at the meeting, … the reverse split, which will become effective on March 2" keeps
# March 2.
#
# A CLOCK TIME ("A.M.", "p.m.": the periods end the plain form's reach) is passed only where the
# meeting noun governs the date through "held" / "convened": "the Company's Annual General Meeting
# ("AGM") held at 10 A.M. on October 23, 2024, Beijing time (10 P.M., October 22, 2024, U.S. Eastern
# time)" (both dates are the meeting's). Never a time after any other verb: "Following the meeting,
# the change becomes operative at 12:01 a.m. on March 3, 2025" keeps March 3. Any words may sit
# between "held" and the time, as between "meeting" and "held": "held virtually at 10:00 a.m. on".
_MEETING_FILL = r"(?:(?!\b(?:effect\w*|trad\w*|split\w*|consolidat\w*)\b)[^.;])"
_CLOCK = r"\d{1,2}(?::\d\d)?\s*[ap]\.m\."
_MEETING_DATE = (
    rf"(?:{_MONTH}\s+\d{{1,2}}(?:\s?(?:st|nd|rd|th))?\s?,?\s+(?:19|20)\d\d|"
    rf"\d{{1,2}}(?:st|nd|rd|th)?\s+{_MONTH},?\s+(?:19|20)\d\d)"
)
# … and a time ZONE may follow the time: "held at 10:00 a.m. Eastern Time on", "… a.m. ET on", "…
# local time", "… Hong Kong time", "(Eastern Time)"
_ZONE = (
    r"(?:,?\s*\(?\s*(?:(?:[A-Za-z.]+\s+){0,3}?time|"
    r"(?-i:ET|EST|EDT|CT|CST|CDT|MT|PT|PST|PDT|GMT|UTC|BST|HKT|SGT|CET|CEST|JST))\s*\)?)?"
)
_MEETING_BEFORE = re.compile(
    rf"\b(?:meeting|EGM|AGM)\b{_MEETING_FILL}{{0,80}}?\b(?:held\s+|convened\s+)?on\s+(?:the\s+)?$|"
    rf"\b(?:meeting|EGM|AGM)\b{_MEETING_FILL}{{0,60}}?\b(?:held|convened)\b{_MEETING_FILL}{{0,60}}?{_CLOCK}{_ZONE}\s*"
    rf"(?:,?\s+on\s+(?:the\s+)?"
    rf"|,?\s+on\s+{_MEETING_DATE},?\s+(?:[A-Za-z.]+\s+){{0,4}}?time\s*\(\s*{_CLOCK},?\s*(?:on\s+)?)$",
    re.I,
)
_MEETING_LOOKBACK = 120

# A date that NAMES SOMETHING ELSE never dates a split (``_dates(dating=True)``):
# - a period end: "… annual report for the year ended December 31, 2025", "not yet effective for the
#   period ended September 30, 2026", each date of "the three months ended September 30, 2026 and
#   September 30, 2025";
_DATE_WORDS = (
    rf"(?:{_MONTH}\s+\d{{1,2}}(?:\s?(?:st|nd|rd|th))?\s?,?\s+(?:19|20)\d\d|"
    rf"\d{{1,2}}(?:st|nd|rd|th)?\s+{_MONTH},?\s+(?:19|20)\d\d)"
)
_PERIOD_END_BEFORE = re.compile(
    r"\b(?:years?|quarters?|periods?|months|weeks|half[\s-]years?)\s+(?:then\s+)?(?:ended|ending)\s+(?:on\s+)?"
    rf"(?:{_DATE_WORDS}\s*,?\s*(?:and\s+)?)*$",
    re.I,
)
# - the release's own date: its dateline (a place, the date, then a wire service and/or a dash
#   before the issuer's name: "<City>, <State>, May 14, 2026 /PRNewswire/ --"), "On August 26, 2026,
#   the Company issued a press release", "Press Release dated December 16, 2025";
_DATELINE_BEFORE = re.compile(r"(?:,|\s[-–—]{1,2})\s*$")
_WEEKDAY_BEFORE = re.compile(r"\b(?:Mon|Tues|Wednes|Thurs|Fri|Satur|Sun)day,?\s*$", re.I)
_WIRE = r"[(/]\s*(?:[A-Z][A-Za-z]*\s+)*?(?:[A-Za-z]*(?:WIRE|[Ww]ire)|Newsfile|CNW|EQS[\w-]*)(?:[-\s][A-Za-z]+)?\s*[)/]"
_DATELINE_AFTER = re.compile(
    rf"\s*(?:{_WIRE}|[-–—]{{1,2}}\s*(?:{_WIRE}\s*[-–—]{{0,2}}\s*)?(?=[A-Z]))"
)
_PRESS_RELEASE_DATED = re.compile(r"\bpress\s+release\b[^;]{0,80}?\bdated\s+(?:as\s+of\s+)?$", re.I)
_ON_BEFORE = re.compile(r"\b[Oo]n\s+$")
_ISSUED_A_RELEASE = re.compile(
    r",?\s+[^;]{0,120}?\b(?:issued|released|published|disseminated|distributed)\s+(?:a|its|the)\s+press\s+release\b",
    re.I,
)
# - a deadline: "… prior to the June 10, 2026 compliance deadline";
_DEADLINE_AFTER = re.compile(r"\s*(?:[\w-]+\s+){0,2}?deadline\b", re.I)
_DEADLINE_BEFORE = re.compile(r"\bdeadline\s+(?:of|on|is|was|date\s+(?:of|is))\s+$", re.I)
# - an accounting standard NOT YET EFFECTIVE, whose whole sentence dates nothing: "Accounting
#   Standards Issued But Not Yet Effective … are not yet effective for the period ended September
#   30, 2026";
_NOT_YET_EFFECTIVE = re.compile(r"\bnot\s+yet\s+effective\b", re.I)
# - a trading SUSPENSION, delisting or halt: "… trading in the Company's securities is expected to
#   be suspended at the opening of business on July 21, 2026". Only when the words between name no
#   split, no resumption and no other date: "halted on March 2, 2026 and resumed on a split-adjusted
#   basis at the market open on March 4, 2026" still dates March 4;
_SUSPENDED_BEFORE = re.compile(
    r"\b(?:suspen(?:d|ds|ded|ding|sion)|delist(?:s|ed|ing)?|halt(?:s|ed|ing)?)\b"
    r"(?:(?!\b(?:split\w*|consolidat\w*|resum\w*|(?:19|20)\d\d)\b)[^.;]){0,100}$",
    re.I,
)
# - a RESOLUTION's own date: "the authority granted by the special resolution passed on 19 June 2025
#   be hereby extended";
_RESOLUTION_BEFORE = re.compile(
    r"\bresolutions?\b(?:(?!\b(?:effect\w*|trad\w*|split\w*|consolidat\w*)\b)[^.;]){0,60}?"
    r"\b(?:passed|adopted)\b(?:(?!\b(?:effect\w*|trad\w*|split\w*|consolidat\w*)\b)[^.;]){0,60}?"
    r"\bon\s+(?:the\s+)?$",
    re.I,
)
# - a COUNT's date: "the following securities issued and outstanding as of April 18, 2025 Prior to
#   Reverse Split …": "outstanding as of", never "effective as of".
_OUTSTANDING_AS_OF = re.compile(r"\boutstanding\s+as\s+(?:of|at)\s+$", re.I)
_STANDARD = re.compile(
    r"\b(?:accounting|standards?|pronouncements?|ASUs?|IFRSs?|IAS|GAAP|ASC|interpretations?)\b",
    re.I,
)

# The SUPERSEDED ratio: a filing that REVISES a ratio it disclosed before restates the old one
# beside the new: "approved a reverse stock split … at a ratio of 1-for-50 as disclosed on the
# Current Report on Form 8-K filed …" then "has determined to increase the amount of the reverse
# stock split … at a ratio of 1-for-125". Only when EXACTLY ONE ratio is stated in a sentence that
# revises one (and cites no earlier disclosure), and EVERY other ratio only in sentences citing an
# earlier disclosure, is the revised ratio the split's; anything else is still two ratios (abstain).
_REVISION_CUE = re.compile(
    r"\b(?:increas|decreas|chang|amend|revis|modif)(?:e|es|ed|ing|y|ies|ied)?\s+(?:the\s+)?"
    r"(?:(?:amount|ratio|size)\s+of|(?:reverse\s+)?(?:stock\s+|share\s+)?split\s+ratio)\b",
    re.I,
)
_PRIOR_DISCLOSURE = re.compile(
    r"\b(?:as\s+(?:previously\s+|earlier\s+|initially\s+)?(?:disclosed|reported|announced)|"
    r"previously\s+(?:disclosed|reported|announced))\b",
    re.I,
)

# A sentence that says the split WILL happen cannot be a past split's, whatever date it carries:
# "The Reverse Stock Split will become effective … on May 26, 2025" in a filing of 2026 is a
# mistyped year.
_FUTURE = re.compile(
    r"\b(?:will|shall)\b|\bexpect(?:s|ed)?\s+to\b|\banticipat\w*\s+to\b|\bintends?\s+to\b", re.I
)

# A KNOWN split: one the caller holds as CONFIRMED on the split list for this security, in effect by
# the filing's date (``KnownSplit``). A filing restating it is no news, however recent ("On August
# 28, 2026, the Company implemented a 1-for-15 reverse stock split" beside a new 1-for-2). So a
# mention of a known ratio (exactly, either way round), in a sentence (a run-on one: the window
# around the ratio) that states it as DONE, is that past split's. Never when the sentence dates it
# more than ``KNOWN_DATE_TOLERANCE_DAYS`` from the known split's first session (another split of the
# same ratio), nor when the filing's own date is within that of it (the filing IS that split's
# evidence).
KNOWN_DATE_TOLERANCE_DAYS = 10
_DONE = re.compile(
    r"\b(?:implemented|effected|effectuated|completed|consummated|became\s+effective|took\s+effect|"
    r"(?<!\bnot\s)(?<!\bnot\syet\s)occurred|"
    r"restated\s+to\s+reflect|(?:retroactively|retrospectively)\s+(?:adjusted|restated|applied)|"
    r"adjusted\s+to\s+reflect|as\s+adjusted\s+for|"
    r"giving\s+(?:retroactive\s+|retrospective\s+)?effect\s+to|"
    r"giv(?:e|es|en)\s+(?:retroactive|retrospective)\s+effect\s+to|"
    r"(?:as\s+)?(?:previously|earlier)\s+(?:disclosed|reported|announced))\b",
    re.I,
)
# … never what is still to come: "to be effected through the filing of an amendment", "will be
# implemented", "being effected", "will be proportionately adjusted"; nor any clause that says what
# WILL happen (``_FUTURE``: "after giving effect to the reverse split, the Company will have …"
# announces one)
_NOT_YET_BEFORE = re.compile(
    r"\b(?:(?:to|will|shall|would|may|might|can|could|must)\s+(?:not\s+)?be|being)\s+(?:\w+ly\s+)?$",
    re.I,
)

# An ADS TERMINATION: the depositary cancels the ADSs and hands each holder ordinary shares ("each
# holder of ten (10) ADSs will receive three (3) post-Share Consolidation Class A ordinary shares").
# The listed price then moves by the EXCHANGE's factor (10/3), never the ordinary shares' ratio, so
# a filing that terminates its ADR program abstains: the operator confirms the ADS factor from cited
# values. A termination stated only as a possibility ("if we terminate our ADR program") is not one.
ADS_TERMINATION = (
    "ADS termination: the exchange sets the ADS price factor — confirm it with cited values"
)
_ADS_PROGRAM_ENDS = re.compile(
    r"\bterminat(?:e|es|ed|ing|ion)\s+(?:of\s+)?(?:the\s+|its\s+|our\s+|their\s+)?"
    rf"(?:(?:sponsored|related)\s+)?{_ADS_WORD}\s+(?:program|programme|facility)\b",
    re.I,
)
_ADS_EXCHANGE = re.compile(
    rf"\beach\s+holder\s+of\s+{_num('a')}\s+{_ADS_WORD}\s+(?:will|shall|would)\s+receive\s+"
    rf"{_num('b')}(?![\w]|[.,]\d)",
    re.I,
)
# the defined term, in a sentence about ADSs
_MANDATORY_EXCHANGE = re.compile(r"\bMandatory\s+Exchange\b")
_ADS_MENTION = re.compile(r"\bADSs?\b|\bADRs?\b|\bAmerican\s+Depositary\b", re.I)
_CONDITIONAL = re.compile(r"\b(?:if|may|might|could|whether|in\s+the\s+event)\b", re.I)

# An ADS RATIO CHANGE BESIDE A SPLIT OF THE SHARES: the ordinary shares are consolidated (or split)
# AND the ADS-to-share ratio changes, so the listed ADS moves by its OWN factor (the old ADS's
# shares × the shares' ratio ÷ the new ADS's shares), never the shares' ratio the filing states
# ("every two (2) … ordinary shares … consolidated into one (1)" beside "a change in the ADS ratio …
# from one (1) ADS representing two (2) ordinary shares to … one (1) ADS representing one (1)
# ordinary share": the ADS keeps its price). Such a filing abstains; the operator reads the ADS's
# factor from cited values. An ADS ratio change with NO split of the shares beside it is the ADS's
# own split and is read as one, and so is a filing that keeps the ratio ("unchanged", "will continue
# to represent") or says the change leaves the underlying shares untouched ("no impact on …
# underlying ordinary shares", "no ordinary shares will be issued or cancelled"). Only a sentence
# that states the change counts, never one that supposes it (``_CONDITIONAL``); "a split of the
# shares" is a sentence with no ADS in it (and no ratio change) that names one in the share sense,
# or holds a ratio the filing reads.
ADS_RATIO_CHANGE = (
    "ADS ratio change beside a share split: the ADS's factor is not the shares' ratio"
    " — confirm it with cited values"
)
_ADS_RATIO_WORDS = re.compile(
    r"\b(?:ADSs?|ADRs?)[\s-]+(?:to[\s-]+(?:[\w-]+[\s-]+){0,2}?shares?[\s-]+)?ratio\b|"
    rf"\bratio\s+(?:of|between)\s+(?:its\s+|the\s+|our\s+)?{_ADS_WORD}\s+(?:to|and)\b|"
    rf"\bratio\s+between\s+(?:[\w-]+\s+)?shares\s+and\s+{_ADS_WORD}|"
    rf"\bratio\s+change\s+to\s+(?:its|the|our)\s+(?:sponsored\s+)?{_ADS_WORD}|"
    rf"\beach\s+(?:outstanding\s+)?{_ADS_WORD}\s+(?:will|shall|would)\s+(?:then\s+|thereafter\s+)?represent\b",
    re.I,
)
# … with a change in the sentence ("ADS Ratio Change" counts: the defined term names one); the passage prefers a
# sentence whose change is a verb (``_CHANGE_VERB``, never the defined term)
_RATIO_CHANGED = re.compile(r"\bchang\w*|\badjust\w*|\binstead\s+of\b|\brather\s+than\b", re.I)
_CHANGE_VERB = re.compile(
    r"(?<!ratio\s)\bchang(?:e|es|ed|ing)\b|\badjust\w*|\binstead\s+of\b|\brather\s+than\b", re.I
)
_RATIO_KEPT = re.compile(
    r"\bunchanged\b|\bremains?\s+(?:the\s+same|unchanged)\b|\bno\s+change\b|\bnot\s+(?:be\s+)?chang\w*|"
    r"\bcontinue\s+to\s+represent\b",
    re.I,
)
_SHARES_UNTOUCHED = re.compile(
    r"\bno\s+(?:effect|impact|change)\s+(?:on|to)\s+(?:the\s+)?(?:number\s+of\s+)?(?:(?:[\w-]+\s+){0,2}?[\w-]+['’]s\s+)?"
    r"(?:underlying|outstanding)\s+(?:ordinary\s+|common\s+)?shares\b|"
    r"\bno\s+(?:ordinary|common)\s+shares\s+will\s+be\s+(?:issued|cancell?ed)\b",
    re.I,
)
_RATIO_CHANGE_WORDS = re.compile(r"\bratio\s+change", re.I)
_SHARE_SPLIT = re.compile(
    r"\b(?:share|stock)\s+(?:split|consolidat\w*|combination|subdivi\w*)|"
    rf"{_REVERSE_SENSE}|{_CONSOLIDATION_OF_SHARES}|{_CONSOLIDATION_OF_ISSUED_SHARES}|{_COMBINATION_OF_SHARES}|"
    rf"{_SUBDIVISION_OF_SHARES}",
    re.I,
)
# Two narrowings:
# - a sentence that EQUATES the ADS change to a split is that change, never a split of the shares
#   beside it: "… from 15 ordinary shares per ADS to 600 ordinary shares per ADS. This is equivalent
#   to a 1-for-40 reverse stock split …";
_EQUATES = re.compile(r"\bequivalent\s+(?:to|of)\b|\bsame\s+effect\s+as\b|\banalogous\s+to\b", re.I)
# - the ADS change IS the split when its own factor (the shares one ADS represents after ÷ before,
#   both stated in a sentence stating the change, "from" the old one "to" the new) equals the split
#   ratio the filing states: "from the previous ratio of one (1) ADS to eight (8) Class B ordinary
#   shares to a new ratio of one (1) ADS to two hundred and forty (240) Class B ordinary shares"
#   beside a 1-for-30 reverse share split (240 / 8 = 30). A factor that differs, or one not stated
#   both ways in that order ("each ADS will represent one Share, instead of … (275)"), still
#   abstains. An amount is "N ADS(s) representing / to / for / : M … shares" or "M … shares per / to
#   / for (N) ADS" (M / N shares per ADS; a share UNIT is not a share).
_PER_ADS_SHARES = r"(?:[\w-]+\s+){0,3}?shares?\b(?!\s+units?\b)"
_ADS_FIRST = re.compile(
    rf"\b{_num('a')}\s+(?:new\s+|existing\s+)?{_ADS_WORD}"
    r"(?:\s*[:=]\s*|\s+(?:representing|represents?|to|for)\s+)(?:the\s+right\s+to\s+receive\s+)?"
    rf"{_num('s')}\s+{_PER_ADS_SHARES}",
    re.I,
)
_SHARES_FIRST = re.compile(
    rf"\b{_num('s')}\s+{_PER_ADS_SHARES}(?:\s*:|\s+(?:per|to|for))\s+(?:{_num('a')}\s+)?"
    rf"(?:new\s+|existing\s+)?{_ADS_WORD}",
    re.I,
)
_FROM = re.compile(r"\bfrom\b", re.I)
_NEW_FIRST = re.compile(r"\binstead\s+of\b|\brather\s+than\b", re.I)

# A split made FOR THE IPO: a ratio whose sentence says it was made "in connection with the IPO" /
# "initial public offering", or names an "IPO Recapitalization", came before any public price: no
# listed price moves by it. When every ratio the filing reads is one (the same numbers either way
# round), it abstains; beside another ratio it abstains on the two ("more than one ratio"). "In
# connection with the Merger" is no listing.
PRE_LISTING = "a split made for the IPO: before any public price, no listed price moves by it"
_FOR_THE_IPO = re.compile(
    r"\bin\s+connection\s+with\s+(?:the\s+|its\s+|our\s+|their\s+)?"
    r"(?:(?:closing|consummation|completion)\s+of\s+(?:the\s+|its\s+|our\s+)?)?(?:[\w-]+['’]s\s+)?"
    r"(?:IPO|initial\s+public\s+offering)\b|\bIPO\s+Recapitali[sz]ation\b",
    re.I,
)

# ANOTHER ISSUER'S RELEASE: the form's own document says an exhibit is the release of a listed
# subsidiary or affiliate ("<Name>, Inc. (Nasdaq: <TICKER>), a publicly traded subsidiary of
# <Filer>, issued a press release …, incorporated by reference as Exhibit 99.1"): that exhibit is
# not read (``relevant_documents``). The exhibit is the one the sentence names by number right after
# it (within ``_EXHIBIT_REACH`` characters: a run-on cover's exhibit index lists the filer's own
# releases too), else each whose lead (``_LEAD_CHARS``) names that ticker before any other.
_LISTED_AFFILIATE = re.compile(
    r"\(\s*(?:[A-Z][A-Za-z]*\s*){1,3}:\s*(?P<ticker>[A-Z][A-Z0-9.-]{0,9})\s*\)\s*,\s*an?\s+"
    r"(?i:publicly[\s-]+(?:traded|listed)|listed)\s+(?i:(?:majority|wholly)[\s-]+owned\s+)?"
    r"(?i:subsidiary|affiliate)\s+of\b"
)
_EXHIBIT_REF = re.compile(r"\bExhibits?\s+99\.\d+(?:\s*(?:,|and|&)\s*(?:99\.)?\d+)*", re.I)
_TICKER = re.compile(r"\(\s*(?:[A-Z][A-Za-z]*\s*){1,3}:\s*(?P<ticker>[A-Z][A-Z0-9.-]{0,9})\s*[),]")
_LEAD_CHARS = 1500
_EXHIBIT_REACH = 300

# sentence ends that are NOT sentence ends: clock times, corporate suffixes, initials, the usual abbreviations
_ABBREV = re.compile(
    r"(?:\b[ap]\.m|\bInc|\bCorp|\bLtd|\bCo|\bNo|\bNos|\bU\.S|\bU\.K|\bMr|\bMs|\bMrs|\bDr|\bSt|\bJr|\bSr|\bvs|"
    r"\be\.g|\bi\.e|\bapprox|\bExh|\bInt|\bPlc|\bS\.A|\bN\.V|\bL\.P|\bL\.L\.C|\b[A-Z])$"
)
_SENTENCE_END = re.compile(r"[.;!?](?=\s+[\"“(A-Z0-9])")

# a sentence longer than this (a 6-K cover page runs on with no full stop) is shown as a verbatim WINDOW
# around what it states, marked […]
_LONG_SENTENCE = 500
_WINDOW_BEFORE = 220
_WINDOW_AFTER = 280

# the document types a split is announced in (the form's own document, a 1-A's offering circular, press
# releases); everything else in a submission is skipped
_KEEP_TYPES = ("8-K", "6-K", "1-A", "1-U", "PART II", "EX-99")
# THE WIDE FORMS (``relevant_documents(wide=True)``): periodic reports, ADR registrations,
# prospectuses and information statements, which may state a split no 8-K / 6-K announced. They
# restate old splits, so read them through the past-date screen (``extract_split_screened``).
WIDE_KEEP_TYPES = (
    "10-Q",
    "10-K",
    "20-F",
    "40-F",
    "F-6",
    "424B3",
    "424B4",
    "DEF 14C",
    "PRE 14C",
)

# 1:1 character map for MATCHING only (same length, so every position maps back to the verbatim text)
_MATCH_MAP = str.maketrans(
    {
        0x2010: "-",  # hyphen
        0x2011: "-",  # non-breaking hyphen
        0x2012: "-",  # figure dash
        0x2013: "-",  # en dash
        0x2014: "-",  # em dash
        0x2212: "-",  # minus sign
        0x00A0: " ",  # no-break space
    }
)


@dataclass(frozen=True)
class CallOffReading:
    """The call-off a filing states: ``kind`` is the call-off reader's (``split_calloff``),
    ``ratio_from`` -> ``ratio_to`` the ONE distinct ratio its call-off sentences state (old -> new
    shares), else ``None``; ``passage`` is its strongest call-off sentence, verbatim, and
    ``document`` names the document it came from.
    """

    kind: str
    ratio_from: Decimal | None = None
    ratio_to: Decimal | None = None
    passage: str = ""
    document: str | None = None


@dataclass(frozen=True)
class SplitExtraction:
    """What one filing states about a split.

    ``ratio_from`` -> ``ratio_to`` is OLD -> NEW shares (16 -> 1 for a 1-for-16); ``None`` with
    ``abstain_reason`` when no single ratio is stated. ``effective_date`` is the first session at
    the new price (``date_kind`` ``trading``) or a legal date (``legal``); ``None`` with
    ``date_note`` when not one. ``calloff``: the call-off it states, else ``None``.
    """

    ratio_from: Decimal | None = None
    ratio_to: Decimal | None = None
    effective_date: date | None = None
    date_kind: str | None = None
    passage: str = ""
    document: str | None = None
    abstain_reason: str | None = None
    date_note: str | None = None
    mentions: tuple[str, ...] = field(default_factory=tuple)
    calloff: CallOffReading | None = None

    @property
    def has_ratio(self) -> bool:
        return self.ratio_from is not None and self.ratio_to is not None

    @property
    def about_a_split(self) -> bool:
        """Did the filing talk about a split at all (any ratio mention, operative or not, or a call-off)?"""
        return bool(self.mentions) or self.has_ratio or self.calloff is not None


@dataclass(frozen=True)
class KnownSplit:
    """A split the caller holds as CONFIRMED on the split list for the filing's security, its first session on or
    before the filing's date (``extract_split(known=...)``; the module docstring's KNOWN split). ``ratio_from`` ->
    ``ratio_to`` is old -> new shares, as the list stores it."""

    ratio_from: Decimal
    ratio_to: Decimal
    first_session: date


# --- documents ----------------------------------------------------------------------------------------------
# ``FilingDocument`` and ``submission_documents`` (the complete-submission splitter) live in
# ``ingest.edgar.submission``, which the share-count audit reads too; they are re-exported here, unchanged.


def relevant_documents(docs: list[FilingDocument], *, wide: bool = False) -> list[FilingDocument]:
    """The documents a split is announced in: the form's own (8-K / 6-K / 1-A / 1-U, a 1-A's ``PART II AND
    III``), the ``EX-99.x`` press releases, and a lone untyped document. ``wide`` (the targeted reader only)
    also keeps the WIDE forms' own documents (``WIDE_KEEP_TYPES``: a 10-Q, a 20-F, an F-6 POS, a 424B4 …).
    """
    types = _KEEP_TYPES + WIDE_KEEP_TYPES if wide else _KEEP_TYPES
    keep = [d for d in docs if d.type.upper().startswith(types) or d.type == "HTML"]
    other = _other_issuers_releases(keep)
    return [d for i, d in enumerate(keep) if i not in other]


def _exhibit_number(doc_type: str) -> int | None:
    """``EX-99.1`` -> 1 (``EX-99`` alone -> 0); None for any other type."""
    m = re.match(r"EX-99(?:\.(\d+))?\b", doc_type.strip().upper())
    if m is None:
        return None
    return int(m.group(1) or 0)


def _other_issuers_releases(docs: list[FilingDocument]) -> set[int]:
    """The indexes of the ``EX-99`` exhibits the form's own document says are ANOTHER issuer's release (a listed
    subsidiary's or affiliate's, ``_LISTED_AFFILIATE``): the exhibits its sentence names by number right after it,
    else each whose lead names that ticker first."""
    exhibits = {i: n for i, d in enumerate(docs) if (n := _exhibit_number(d.type)) is not None}
    if not exhibits:
        return set()
    out: set[int] = set()
    for d in docs:
        if _exhibit_number(d.type) is not None:
            continue  # quiet: only the form's own document speaks for the filer
        text = document_text(d.raw).translate(_MATCH_MAP)
        for s, e in _sentences(text):
            sent = text[s:e]
            for m in _LISTED_AFFILIATE.finditer(sent):
                ref = _EXHIBIT_REF.search(sent, m.end(), m.end() + _EXHIBIT_REACH)
                named = (
                    {int(n) for n in re.findall(r"(?:99\.)?(\d+)", ref.group(0).split("99.", 1)[1])}
                    if ref is not None
                    else set()
                )
                for i, n in exhibits.items():
                    if named:
                        if n in named:
                            out.add(i)
                        continue  # quiet: the sentence names other exhibits by number
                    lead = _TICKER.search(document_text(docs[i].raw)[:_LEAD_CHARS])
                    if lead is not None and lead.group("ticker") == m.group("ticker"):
                        out.add(i)
    return out


def document_text(raw: str) -> str:
    """The document's words as a reader sees them: tags removed, entities decoded, whitespace collapsed. The
    passage is a slice of THIS text (verbatim)."""
    t = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", raw)
    t = re.sub(r"<[^>]+>", " ", t)
    t = html.unescape(t)
    return re.sub(r"\s+", " ", t).strip()


# --- numbers / dates ----------------------------------------------------------------------------------------


def _words_value(words: str) -> Decimal | None:
    half = re.search(_HALF + r"$", words, re.I)
    if half:
        words = words[: half.start()]
    total = 0
    current = 0
    seen = False
    for w in re.split(r"[\s-]+", words.lower()):
        if not w or w == "and":
            continue  # quiet: the "and" that joins number words
        if w in _UNITS:
            current += _UNITS[w]
            seen = True
        elif w == "hundred":
            current = (current or 1) * 100
            seen = True
        elif w == "thousand":
            total += (current or 1) * 1000
            current = 0
            seen = True
        else:
            return None
    if not seen:
        return None
    return Decimal(total + current) + (Decimal("0.5") if half else Decimal(0))


def _digits(s: str) -> Decimal | None:
    try:
        return Decimal(s.replace(",", ""))
    except (InvalidOperation, ValueError):
        return None  # quiet: the patterns pass digits only, so each one reads as a number


def _side(m: re.Match, prefix: str) -> tuple[Decimal | None, bool]:
    """``(value, conflict)`` for one side of a ratio match: the digit restatement wins over the words and a
    disagreement between them is a CONFLICT (never resolved by picking one)."""
    d = m.groupdict().get(f"{prefix}d")
    if d:
        return _digits(d), False
    w = m.groupdict().get(f"{prefix}w")
    p = m.groupdict().get(f"{prefix}p")
    wv = _words_value(w) if w else None
    if p:
        pv = _digits(p)
        if wv is not None and pv is not None and Decimal(wv) != pv:
            return pv, True
        return pv, False
    return (Decimal(wv) if wv is not None else None), False


def _parse_date(m: re.Match) -> date | None:
    g = m.groupdict()
    try:
        if g.get("y3"):
            return date(int(g["y3"]), int(g["m3"]), int(g["d3"]))
        mon = g.get("m1") or g.get("m2")
        day = g.get("d1") or g.get("d2")
        year = g.get("y1") or g.get("y2")
        if mon is None or day is None or year is None:
            return None
        if mon == "may":  # the verb, not the month (filings capitalize the month)
            return None
        return date(int(year), _MONTHS[mon[:3].lower()], int(day))
    except (ValueError, KeyError):
        return None  # quiet: not a real date; a split left undated is listed on Splits as unplaced


def _dates(text: str, *, dating: bool = False) -> list[tuple[int, date]]:
    """``(where, date)`` for every date in ``text`` — except a date a MEETING was held on (``_MEETING_BEFORE``),
    which never dates a split. ``dating`` (the dates a cued sentence may give the split) also drops a date that
    names something else (``_names_something_else``)."""
    out = []
    for m in _DATE.finditer(text):
        d = _parse_date(m)
        if d is None:
            continue  # quiet: not a real date, so it dates nothing here
        before = text[max(0, m.start() - _MEETING_LOOKBACK) : m.start()]
        if _MEETING_BEFORE.search(before):
            continue  # quiet: the day of a meeting, not of the split
        if dating and _names_something_else(before, text[m.end() : m.end() + 160]):
            continue  # quiet: the date belongs to something else the sentence names
        out.append((m.start(), d))
    return out


def _date_spans(text: str) -> list[tuple[int, int, date]]:
    """``(start, end, date)`` for every date in ``text`` that may date a split (as ``_dates(dating=True)``) and every
    MONTH-YEAR one (``_MONTH_YEAR``, read as the month's last day; never part of a full date: "28 February 2023").
    """
    out: list[tuple[int, int, date]] = []
    full: list[tuple[int, int]] = []
    for m in _DATE.finditer(text):
        full.append((m.start(), m.end()))
        d = _parse_date(m)
        before = text[max(0, m.start() - _MEETING_LOOKBACK) : m.start()]
        if d is None or _MEETING_BEFORE.search(before):
            continue  # quiet: not a real date, or a meeting's
        if not _names_something_else(before, text[m.end() : m.end() + 160]):
            out.append((m.start(), m.end(), d))
    for m in _MONTH_YEAR.finditer(text):
        if any(s < m.end() and m.start() < e for s, e in full):
            continue  # quiet: part of a full date already read
        before = text[max(0, m.start() - _MEETING_LOOKBACK) : m.start()]
        if _MEETING_BEFORE.search(before) or _names_something_else(
            before, text[m.end() : m.end() + 160]
        ):
            continue  # quiet: a meeting's day, or one that belongs to something else
        y, mo = int(m.group("y")), _MONTHS[m.group("m")[:3].lower()]
        out.append((m.start(), m.end(), date(y, mo, calendar.monthrange(y, mo)[1])))
    return sorted(out)


def _own_clause(
    sent: str, start: int, end: int, others: list[tuple[int, int]]
) -> tuple[date, str] | None:
    """The ratio at ``sent[start:end]``'s OWN date and clause: its sentence's NEAREST date
    (``_date_spans``), at most ``_OWN_DATE_REACH`` characters away with no other ratio (``others``)
    between, else None. The clause runs from the earlier of the two back to the previous date or
    ratio (at most ``_CLAUSE_LEAD`` characters) to the later one's end."""
    spans = _date_spans(sent)
    best: tuple[int, int, int, date] | None = None
    for ds, de, d in spans:
        gap = ds - end if ds >= end else start - de
        if gap < 0 or gap > _OWN_DATE_REACH:
            continue  # quiet: too far from the ratio, or overlaps it
        if best is None or gap < best[0]:
            best = (gap, ds, de, d)
    if best is None:
        return None
    _, ds, de, d = best
    lo, hi = (end, ds) if ds >= end else (de, start)
    if any(lo <= rs < hi for rs, _ in others):
        return None  # another ratio sits between: the date is that one's
    a, b = min(start, ds), max(end, de)
    bounds = [e for _, e, _ in spans if e <= a] + [re_ for _, re_ in others if re_ <= a]
    return d, sent[max([0, a - _CLAUSE_LEAD, *bounds]) : b]


def _names_something_else(before: str, after: str) -> bool:
    """Is the date between ``before`` and ``after`` a period end, the release's own date, a deadline, a trading
    suspension's, a resolution's or a share count's — never a split's date?"""
    if _PERIOD_END_BEFORE.search(before) or _PRESS_RELEASE_DATED.search(before):
        return True
    if (
        _SUSPENDED_BEFORE.search(before)
        or _RESOLUTION_BEFORE.search(before)
        or _OUTSTANDING_AS_OF.search(before)
    ):
        return True
    if _DEADLINE_BEFORE.search(before) or _DEADLINE_AFTER.match(after):
        return True
    if _ON_BEFORE.search(before) and _ISSUED_A_RELEASE.match(after):
        return True
    return bool(
        _DATELINE_BEFORE.search(before)
        and not _WEEKDAY_BEFORE.search(before)
        and _DATELINE_AFTER.match(after)
    )


# --- sentences ----------------------------------------------------------------------------------------------


def _sentences(text: str) -> list[tuple[int, int]]:
    """Sentence spans over the normalized text; an abbreviation's period ("5:00 p.m.", "Inc.") never ends
    one."""
    spans: list[tuple[int, int]] = []
    start = 0
    for m in _SENTENCE_END.finditer(text):
        end = m.end()
        if text[m.start()] == "." and _ABBREV.search(text[max(start, m.start() - 12) : m.start()]):
            continue  # quiet: an abbreviation's period, not a sentence's end
        if end - start > 1:
            spans.append((start, end))
        start = end
        while start < len(text) and text[start] == " ":
            start += 1
    if start < len(text):
        spans.append((start, len(text)))
    return spans


# --- the extraction -----------------------------------------------------------------------------------------


@dataclass
class _Mention:
    old: Decimal | None
    new: Decimal | None
    kind: str  # operative | range | historical | conflict | undirected | superseded | called_off
    doc: int
    sentence: tuple[int, int]
    raw: str
    pos: int = 0  # where the ratio starts in the document (absolute)

    def key(self) -> Fraction | None:
        if self.old is None or self.new is None or self.new == 0:
            return None
        return Fraction(self.old) / Fraction(self.new)


@dataclass
class _Doc:
    label: str
    text: str  # verbatim (passage source)
    match: str  # same length, for matching
    spans: list[tuple[int, int]]


def _direction(sentence: str, doc_direction: str | None) -> str | None:
    rev = bool(_REVERSE_CUE.search(sentence))
    fwd = bool(_FORWARD_CUE.search(sentence))
    if rev and not fwd:
        return "reverse"
    if fwd and not rev:
        return "forward"
    if not rev and _forward_in_sentence(sentence):
        return "forward"  # "… with a proportionate increase in … authorized"
    return doc_direction


def _forward_in_sentence(sentence: str) -> bool:
    """Does the sentence say its split is a forward one without the words "forward split"
    (``_FORWARD_SENTENCE_CUE``, never negated: "without a proportionate increase")?"""
    return any(
        not _NEGATED_BEFORE.search(sentence[max(0, m.start() - 30) : m.start()])
        for m in _FORWARD_SENTENCE_CUE.finditer(sentence)
    )


def _doc_direction(texts: list[str]) -> str | None:
    rev = any(_REVERSE_CUE.search(t) for t in texts)
    fwd = any(_FORWARD_CUE.search(t) for t in texts)
    if rev and not fwd:
        return "reverse"
    if fwd and not rev:
        return "forward"
    return None


def _oriented(a: Decimal, b: Decimal, direction: str | None) -> tuple[Decimal, Decimal] | None:
    if direction == "reverse":
        return (max(a, b), min(a, b))
    if direction == "forward":
        return (min(a, b), max(a, b))
    return None


_OLD_SIDE = re.compile(r"\bpre[\s-]|\bold\b|\bexisting\b|\bcurrent\b|\boutstanding\b", re.I)
_NEW_SIDE = re.compile(r"\bpost[\s-]|\bnew\b", re.I)


def _for_every_oriented(
    m: re.Match, sent: str, a: Decimal, b: Decimal, direction: str | None
) -> tuple[Decimal, Decimal] | None:
    """``(old, new)`` for "A … for every B": filings write it both ways ("one (1) share for every
    sixteen (16)", "four (4) pre-Reverse Split shares for every one (1) post-Reverse Split share"),
    so the words around each number decide (pre / old / outstanding vs post / new), and only without
    them the split's direction."""
    whole = m.group(0)
    lead = whole[: whole.lower().rfind("for")]  # A and the words after it
    tail = sent[m.end() : m.end() + 40]  # the words after B
    if _OLD_SIDE.search(lead) and not _NEW_SIDE.search(lead):
        return (a, b)
    if _NEW_SIDE.search(lead):
        return (b, a)
    if _NEW_SIDE.search(tail) and not _OLD_SIDE.search(tail):
        return (a, b)
    if _OLD_SIDE.search(tail):
        return (b, a)
    return _oriented(a, b, direction)


def _plausible(v: Decimal | None, *, no_year: bool) -> bool:
    """Can ``v`` be one side of a split ratio? ``no_year``: a year (1900-2100) is not — a bare "2025
    for 2026" is years, and so is the "2013" of "Figure 9-2: 2013" (a colon ratio)."""
    if v is None or v <= 0 or v > 100000:
        return False
    return not (no_year and v == v.to_integral_value() and 1900 <= v <= 2100)


def _mentions(docs: list[_Doc], doc_direction: str | None) -> list[_Mention]:
    out: list[_Mention] = []
    for di, d in enumerate(docs):
        paired_spans = _paired_sentences(d)
        for s, e in d.spans:
            sent = d.match[s:e]
            about = _SPLIT_CUE.search(sent) is not None
            extra = [
                m
                for m in _ADDITIONAL_EACH.finditer(sent)
                if about or _HELD.search(sent, m.start(), m.end() + _HELD_REACH)
            ]
            if not about and not extra:
                continue  # quiet: the sentence is not about a split
            direction = _direction(sent, doc_direction)
            found: list[tuple[int, int, Decimal | None, Decimal | None, str, str]] = []
            for m in extra:
                # "A additional shares for each share": one old share -> 1 + A new (a forward split)
                a, ca = _side(m, "a")
                if not _plausible(a, no_year=False):
                    continue  # quiet: no shares, or over 100,000 for one, is not a stock dividend's size
                kind = "conflict" if ca else "explicit"
                found.append((m.start(), m.end(), Decimal(1), a + 1, kind, m.group(0)))  # type: ignore[operator]
            scan = sent if about else ""  # a sentence with no split word states only that form
            for m in _EVERY_INTO.finditer(scan):
                if not _COMBINE_VERB.search(m.group("fill")) and not _CONSOLIDATION_OF.search(
                    scan[max(0, m.start() - 20) : m.start()]
                ):
                    continue  # quiet: no combining verb between the numbers: not a consolidation
                (a, ca), (b, cb) = _side(m, "a"), _side(m, "b")
                if not (_plausible(a, no_year=False) and _plausible(b, no_year=False)):
                    continue  # quiet: zero or over 100,000 is no side of a consolidation
                kind = "conflict" if ca or cb else "explicit"
                if kind == "explicit" and _EVERY_RANGE.match(m.group("fill")):
                    # "every two (2) to two hundred and fifty (250) Ordinary Shares shall be
                    # converted into one (1)": the low end of an authorized range, not the ratio set
                    kind = "range"
                found.append((m.start(), m.end(), a, b, kind, m.group(0)))
            for m in _SUCH_SHARES.finditer(scan if _REVERSE_CUE.search(scan) else ""):
                if not _SUCH_LEAD.search(scan[max(0, m.start() - 40) : m.start()]):
                    continue  # quiet: the lead-in is not the terms of a reverse split
                (a, ca), (b, cb) = _side(m, "a"), _side(m, "b")
                if not (_plausible(a, no_year=False) and _plausible(b, no_year=False)):
                    continue  # quiet: zero or over 100,000 "such shares" is no split ratio
                if not (ca or cb) and not a > b:  # type: ignore[operator]
                    continue  # quiet: a reverse split's wording: more old shares than new
                kind = "conflict" if ca or cb else "explicit"
                found.append((m.start(), m.end(), a, b, kind, m.group(0)))
            for m in _FOR_EVERY.finditer(scan):
                if _RIGHTS_SHARES.search(m.group(0)):
                    continue  # quiet: a rights offering's "Rights Shares for every ... Share", not a split
                (a, ca), (b, cb) = _side(m, "a"), _side(m, "b")
                if not (_plausible(a, no_year=False) and _plausible(b, no_year=False)):
                    continue  # quiet: zero or over 100,000 for every share is no split ratio
                if ca or cb:
                    found.append((m.start(), m.end(), a, b, "conflict", m.group(0)))
                    continue  # quiet: kept as a conflict, which abstains
                whole = m.group(0)
                if _ADDITIONAL.search(whole[: whole.lower().rfind("for")]):
                    # "A additional shares for every B": B old shares -> A + B new (a forward split)
                    found.append((m.start(), m.end(), b, a + b, "explicit", whole))  # type: ignore[operator]
                    continue  # quiet: kept as a forward split
                o = _for_every_oriented(m, sent, a, b, direction)  # type: ignore[arg-type]
                if o is None:
                    found.append((m.start(), m.end(), a, b, "undirected", m.group(0)))
                else:
                    found.append((m.start(), m.end(), o[0], o[1], "explicit", m.group(0)))
            for m in [*_FOR.finditer(scan), *_TO_BASIS.finditer(scan)]:
                if any(fs <= m.start() < fe for fs, fe, *_ in found):
                    continue  # quiet: already read as "N share for every M"
                plain = m.group("sep").strip().lower() in ("for", "to")
                (a, ca), (b, cb) = _side(m, "a"), _side(m, "b")
                if not (_plausible(a, no_year=plain) and _plausible(b, no_year=plain)):
                    continue  # quiet: a pair of years, zero or over 100,000: not a ratio
                if ca or cb:
                    found.append((m.start(), m.end(), a, b, "conflict", m.group(0)))
                    continue  # quiet: words and digits disagree: kept as a conflict, which abstains
                o = _oriented(a, b, direction)  # type: ignore[arg-type]
                if o is None:
                    found.append((m.start(), m.end(), a, b, "undirected", m.group(0)))
                else:
                    found.append((m.start(), m.end(), o[0], o[1], "explicit", m.group(0)))
            for m in _COLON.finditer(scan):
                before = sent[max(0, m.start() - 40) : m.start()]
                after = sent[m.end() : m.end() + 30]
                if not (_COLON_CUE_BEFORE.search(before) or _COLON_AFTER.match(after)):
                    continue  # quiet: no ratio word beside the colon, such as a clock time
                a, b = _digits(m.group("ad")), _digits(m.group("bd"))
                if not (_plausible(a, no_year=True) and _plausible(b, no_year=True)):
                    continue  # quiet: a year, zero or over 100,000 beside a colon: not a ratio
                o = _oriented(a, b, direction)  # type: ignore[arg-type]
                if o is None:
                    found.append((m.start(), m.end(), a, b, "undirected", m.group(0)))
                else:
                    found.append((m.start(), m.end(), o[0], o[1], "explicit", m.group(0)))
            paired = (s, e) in paired_spans
            for start, _end, old, new, kind, raw in sorted(found, key=lambda f: f[0]):
                if old is None or new is None or old == new:
                    continue  # quiet: "one-for-one" is an exchange, not a split
                look = sent[max(0, start - _RANGE_LOOKBACK) : start]
                if kind in ("explicit", "undirected") and _RANGE_CUE.search(look):
                    # a ceiling is one whichever way it points ("no more than 4.0:1.0")
                    kind = "range"
                elif kind in ("explicit", "undirected") and paired:
                    kind = "paired"  # read with its subdivision, never alone (``CONSOLIDATED_AND_SUBDIVIDED``)
                elif kind == "explicit":
                    kind = "operative"
                out.append(
                    _Mention(
                        old=old,
                        new=new,
                        kind=kind,
                        doc=di,
                        sentence=(s, e),
                        raw=raw.strip(),
                        pos=s + start,
                    )
                )
    return out


def _cued_dates(
    docs: list[_Doc],
    cue: re.Pattern,
    *,
    need_trading: bool,
    skip: Collection[tuple[int, tuple[int, int]]] = (),
) -> list[tuple[date, int, tuple[int, int], int]]:
    """``(date, doc, sentence, where)`` for every sentence carrying ``cue``: its only date, or the
    first date after the cue when it has several. With ``need_trading`` the sentence must also be
    about the split or carry ``_SPLIT_TRADING_CUE``, and speak of trading (or, about the split,
    carry a SESSION cue). The sentences in ``skip`` (``(doc, sentence)``: the call-off sentences)
    date nothing.
    """
    out = []
    for di, d in enumerate(docs):
        for s, e in d.spans:
            if (di, (s, e)) in skip:
                continue  # quiet: a call-off sentence dates nothing; the call-off itself is reported
            sent = d.match[s:e]
            about = _SPLIT_CUE.search(sent) is not None
            cm = cue.search(sent)
            if cm is None and need_trading and about:
                cm = _TRADING_START.search(sent)  # "begin trading … after … the reverse split"
            if cm is None:
                continue  # quiet: nothing in the sentence says what the date is for
            if need_trading and not (about or _SPLIT_TRADING_CUE.search(sent)):
                continue  # quiet: a ticker change or a listing: trading, but no split's
            if need_trading and not (
                _TRADING_WORD.search(sent)
                or (about and _SESSION_CUE.search(sent) and not _PLAN_CHANGED.search(sent))
            ):
                continue  # quiet: no trading or session words, so no first split-adjusted session
            if need_trading and _LAST_SESSION.search(sent):
                continue  # quiet: the last session at the old price
            if not need_trading and not about:
                continue  # quiet: a legal date for something other than a split
            if _NOT_YET_EFFECTIVE.search(sent) and _STANDARD.search(sent):
                continue  # quiet: an accounting standard's effective date
            ds = _dates(sent, dating=True)
            if not ds:
                continue  # quiet: no date in the sentence; an undated split is listed on Splits as unplaced
            if len({x for _, x in ds}) == 1:
                out.append((ds[0][1], di, (s, e), s + ds[0][0]))
                continue  # quiet: the sentence's one date is kept
            after = [(pos, x) for pos, x in ds if pos >= cm.start()]
            if after:
                out.append((after[0][1], di, (s, e), s + after[0][0]))
    return out


_Cued = tuple[date, int, tuple[int, int], int]


def _next_day_to_legal(
    docs: list[_Doc], legal: list[_Cued], trading: list[_Cued]
) -> tuple[list[_Cued], list[_Cued]]:
    """Move a trading sentence's date to the LEGAL ones when a "next" or "following" business /
    trading / market day phrase (``_NEXT_DAY``) follows that date: the first session is then the day
    after it. LEGAL fails closed: a date wrongly labeled trading can confirm a split one session
    early.
    """
    keep = []
    for c in trading:
        s, e = c[2]
        sent = docs[c[1]].match[s:e]
        firsts = [m.start() for m in _DATE.finditer(sent) if _parse_date(m) == c[0]]
        if firsts and any(n.start() > firsts[0] for n in _NEXT_DAY.finditer(sent)):
            legal = [*legal, c]
        else:
            keep.append(c)
    return legal, keep


def _past(d: date, filed: date) -> bool:
    """Is ``d`` a PAST split's date for a filing filed on ``filed`` (more than ``HISTORICAL_GAP_DAYS``
    before it)?"""
    return (filed - d).days > HISTORICAL_GAP_DAYS


def _fmt(v: Decimal) -> str:
    s = format(v.normalize(), "f")
    return s


def _label(old: Decimal, new: Decimal) -> str:
    return f"{_fmt(old)}->{_fmt(new)}"


def _passage(
    docs: list[_Doc], parts: list[tuple[int, tuple[int, int], int]]
) -> tuple[str, str | None]:
    """The verbatim passage: each part's sentence — or, for a run-on sentence, a window of it around
    what it states (``pos``) — joined with " … ". The label names the first part's document. Two
    parts in the SAME run-on sentence each get their window when they are too far apart for one to
    show the other."""

    def same(p: tuple[int, tuple[int, int], int], q: tuple[int, tuple[int, int], int]) -> bool:
        if (p[0], p[1]) != (q[0], q[1]):
            return False
        s, e = p[1]
        return e - s <= _LONG_SENTENCE or abs(p[2] - q[2]) <= _WINDOW_AFTER

    seen: list[tuple[int, tuple[int, int], int]] = []
    for p in parts:
        if not any(same(p, q) for q in seen):
            seen.append(p)
    texts = []
    for di, (s, e), pos in seen:
        text = docs[di].text
        lo, hi = s, e
        if e - s > _LONG_SENTENCE:
            lo = max(s, pos - _WINDOW_BEFORE)
            hi = min(e, pos + _WINDOW_AFTER)
            if lo > s:
                cut = text.find(" ", lo, pos)
                lo = cut + 1 if cut != -1 else lo
            if hi < e:
                cut = text.rfind(" ", pos, hi)
                hi = cut if cut != -1 else hi
        t = text[lo:hi].strip()
        texts.append(("[…] " if lo > s else "") + t + (" […]" if hi < e else ""))
    label = docs[seen[0][0]].label if seen else None
    return " … ".join(texts), label


# ``PAST_RATIO_ONLY`` (``domain.splits``) is the abstain reason for a filing whose every ratio is a
# PAST split's (it restates them).
# the start of the abstain reason for a filing that states only an authorized range
RANGE_ONLY = "only an authorized range of ratios"
# the start of the abstain reason for a filing whose every ratio is in a sentence calling a split
# off, or that states a call-off and no ratio: "called off: <kind> (<old->new> stated | no ratio
# stated)"
CALLED_OFF = "called off"
# the start of the abstain reason for a filing that consolidates AND subdivides in one sentence or
# two side by side (a par-value restructuring): the consolidation alone is never its ratio
CONSOLIDATED_AND_SUBDIVIDED = "a consolidation and a subdivision are stated together"

_Part = tuple[
    int, tuple[int, int], int
]  # (document, sentence span, where) — one piece of the passage


@dataclass
class _Read:
    """One reading with what the screen needs to combine two of them: the documents, the passage parts of
    what it states (the ratio, or what it abstained on) apart from its date's, the date's part, and how many
    distinct operative ratios were left (0 = every ratio was set aside: past, a range, unreadable).
    """

    x: SplitExtraction
    docs: list[_Doc]
    parts: list[_Part]
    date_at: _Part | None
    operative: int


# what the reader leaves out, named for the steward
DOCUMENT_NO_TEXT = "a document with no text"


def _documents(
    documents: list[FilingDocument], *, wide: bool, dropped: list[str] | None = None
) -> list[_Doc]:
    docs: list[_Doc] = []
    for fd in relevant_documents(documents, wide=wide):
        text = document_text(fd.raw)
        if not text:
            if dropped is not None:
                dropped.append(DOCUMENT_NO_TEXT)
            continue
        match = text.translate(_MATCH_MAP)
        docs.append(
            _Doc(
                label=" ".join(x for x in (fd.type, fd.filename) if x),
                text=text,
                match=match,
                spans=_sentences(match),
            )
        )
    return docs


def _superseded(docs: list[_Doc], distinct: dict[Fraction, list[_Mention]]) -> Fraction | None:
    """The one ratio a filing REVISES, when every other ratio it states sits only in sentences citing an
    earlier disclosure (``_REVISION_CUE`` / ``_PRIOR_DISCLOSURE``) — else ``None`` (still two ratios).
    """

    def sentence(m: _Mention) -> str:
        s, e = m.sentence
        return docs[m.doc].match[s:e]

    revised = [
        k
        for k, ms in distinct.items()
        if any(
            _REVISION_CUE.search(sentence(m)) and not _PRIOR_DISCLOSURE.search(sentence(m))
            for m in ms
        )
    ]
    if len(revised) != 1:
        return None
    others = [ms for k, ms in distinct.items() if k != revised[0]]
    if all(_PRIOR_DISCLOSURE.search(sentence(m)) for ms in others for m in ms):
        return revised[0]
    return None


def _ads_termination(docs: list[_Doc]) -> _Part | None:
    """Where a filing states that its ADR program ENDS (``ADS_TERMINATION``): the exchange sentence ("each holder
    of N ADSs will receive M …") when it has one, else the first sentence terminating the program or naming the
    "Mandatory Exchange" of ADSs — never one that only supposes it ("if", "may")."""
    first: _Part | None = None
    for di, d in enumerate(docs):
        for s, e in d.spans:
            sent = d.match[s:e]
            m = _ADS_EXCHANGE.search(sent)
            if m:
                return (di, (s, e), s + m.start())
            if first is not None or _CONDITIONAL.search(sent):
                continue  # quiet: only supposes an ending, or one is already found
            m = _ADS_PROGRAM_ENDS.search(sent) or (
                _MANDATORY_EXCHANGE.search(sent) if _ADS_MENTION.search(sent) else None
            )
            if m:
                first = (di, (s, e), s + m.start())
    return first


def _shares_per_ads(m: re.Match) -> Decimal | None:
    """The shares one ADS represents in one amount (``_ADS_FIRST`` / ``_SHARES_FIRST``): M / N; None when a side's
    words and digits disagree or a side is zero."""
    shares, s_conflict = _side(m, "s")
    if m.groupdict().get("aw") or m.groupdict().get("ad"):
        ads, a_conflict = _side(m, "a")
    else:
        ads, a_conflict = Decimal(1), False
    if s_conflict or a_conflict or not shares or not ads:
        return None
    return shares / ads


def _own_factor(sentence: str) -> Fraction | None:
    """The ADS change's own factor in one sentence stating it: the shares one ADS represents after ÷ before, read
    as exactly two amounts "from" the old "to" the new (the first amount after a "from"; never with "instead of" /
    "rather than", which put the new one first). None when not stated so."""
    if _NEW_FIRST.search(sentence):
        return None
    found: list[tuple[int, int, Decimal | None]] = []
    for rx in (_ADS_FIRST, _SHARES_FIRST):
        found.extend((m.start(), m.end(), _shares_per_ads(m)) for m in rx.finditer(sentence))
    found.sort()
    amounts: list[Decimal] = []
    end = -1
    for start, stop, v in found:
        if start < end:
            continue  # quiet: overlaps the amount before it
        if v is None:
            return None
        end = stop
        if v not in amounts:
            amounts.append(v)
    if len(amounts) != 2:
        return None
    if not _FROM.search(sentence, 0, found[0][0]):
        return None
    return Fraction(amounts[1]) / Fraction(amounts[0])


def _ads_ratio_change(
    docs: list[_Doc], current: list[_Mention]
) -> tuple[_Part, Fraction | None] | None:
    """Where a filing states an ADS RATIO CHANGE BESIDE A SPLIT OF THE SHARES
    (``ADS_RATIO_CHANGE``): its first sentence stating the change and its own factor
    (``_own_factor``; None unless all agree). None when no sentence without an ADS names a split of
    the shares or holds a ratio read (``current``), or one says the underlying shares are untouched.
    """
    stated: list[tuple[bool, _Part]] = []
    factors: set[Fraction] = set()
    shares = False
    for di, d in enumerate(docs):
        for s, e in d.spans:
            sent = d.match[s:e]
            if _SHARES_UNTOUCHED.search(sent):
                return None
            if _CONDITIONAL.search(sent):
                continue  # quiet: only supposes the change
            m = _ADS_RATIO_WORDS.search(sent)
            if m and _RATIO_CHANGED.search(sent) and not _RATIO_KEPT.search(sent):
                stated.append((bool(_CHANGE_VERB.search(sent)), (di, (s, e), s + m.start())))
                f = _own_factor(sent)
                if f is not None:
                    factors.add(f)
            elif (
                not _ADS_MENTION.search(sent)
                and not _RATIO_CHANGE_WORDS.search(sent)
                and not _EQUATES.search(sent)
                and _SHARE_SPLIT.search(sent)
            ):
                shares = True
    if not stated:
        return None
    if not shares:
        shares = any(
            not _ADS_MENTION.search(sent)
            and not _RATIO_CHANGE_WORDS.search(sent)
            and not _EQUATES.search(sent)
            for sent in (docs[m.doc].match[m.sentence[0] : m.sentence[1]] for m in current)
        )
    if not shares:
        return None
    first = next((p for verb, p in stated if verb), stated[0][1])
    return first, (next(iter(factors)) if len(factors) == 1 else None)


def _states_done(clause: str) -> bool:
    """Does the clause state a split as DONE (``_DONE``; never "to be effected", ``_NOT_YET_BEFORE``, and never in
    a clause about what WILL happen, ``_FUTURE``)?"""
    if _FUTURE.search(clause):
        return False
    return any(
        not _NOT_YET_BEFORE.search(clause[max(0, m.start() - 40) : m.start()])
        for m in _DONE.finditer(clause)
    )


def _set_known_aside(
    docs: list[_Doc],
    mentions: list[_Mention],
    known: tuple[KnownSplit, ...],
    effective: date | None,
) -> None:
    """Mark ``historical`` the mentions of a KNOWN split's ratio the filing states as DONE
    (``_states_done``) and, when the filing dates nothing current (``effective`` is None), every
    other mention of it not about what WILL happen. Never a mention dated away from the known split,
    nor any when the filing's date is the known split's (``KNOWN_DATE_TOLERANCE_DAYS``).
    """

    def near(a: date, b: date) -> bool:
        return abs((a - b).days) <= KNOWN_DATE_TOLERANCE_DAYS

    def clause(mt: _Mention) -> str:
        s, e = mt.sentence
        if e - s > _LONG_SENTENCE:
            s, e = max(s, mt.pos - _WINDOW_BEFORE), min(e, mt.pos + _WINDOW_AFTER)
        return docs[mt.doc].match[s:e]

    for k in known:
        if Decimal(k.ratio_from) <= 0 or Decimal(k.ratio_to) <= 0 or k.ratio_from == k.ratio_to:
            continue  # quiet: no usable ratio to match with a known split
        if effective is not None and near(effective, k.first_session):
            continue  # quiet: the filing dates this split as its own event: evidence, not a restatement
        factor = Fraction(k.ratio_from) / Fraction(k.ratio_to)
        same: list[tuple[_Mention, str]] = []
        for mt in mentions:
            if mt.kind not in ("operative", "undirected") or mt.key() not in (factor, 1 / factor):
                continue  # quiet: another ratio, or a mention already set aside
            c = clause(mt)
            ds = [x for _, x in _dates(c)]
            if ds and not any(near(x, k.first_session) for x in ds):
                continue  # quiet: dated away from the known split: another split of the same ratio
            same.append((mt, c))
        if not any(_states_done(c) for _, c in same):
            continue  # quiet: the filing never says the known split is done, so it is not restating it
        for mt, c in same:
            if _states_done(c) or (effective is None and not _FUTURE.search(c)):
                mt.kind = "historical"


_Sentence = tuple[int, tuple[int, int]]  # (document, sentence span)


def _calloff_sentences(docs: list[_Doc]) -> dict[_Sentence, split_calloff.CallOffCue]:
    """The sentences that call a split off, each with its cue: the call-off reader's (``split_calloff.read_sentence``,
    looked up on this module at each read, so a replay can swap it), never wording kept here."""
    out: dict[_Sentence, split_calloff.CallOffCue] = {}
    for di, d in enumerate(docs):
        for s, e in d.spans:
            cue = split_calloff.read_sentence(d.match[s:e])
            if cue is not None:
                out[(di, (s, e))] = cue
    return out


def _calloff_of(
    docs: list[_Doc], called: dict[_Sentence, split_calloff.CallOffCue], stated: list[_Mention]
) -> tuple[CallOffReading, _Part] | None:
    """The filing's call-off and its passage part, from its call-off sentences (``called``) and the ratios they state
    (``stated``: each read as a directed ratio, no range): the ONE distinct ratio, else none; the passage is a
    sentence of the strongest kind (the call-off reader's order), one stating that ratio first, then the first.
    """
    if not called:
        return None
    by_ratio = {k: m for m in stated if (k := m.key()) is not None}
    one = next(iter(by_ratio.values())) if len(by_ratio) == 1 else None
    order = [kind for kind, _ in split_calloff.WORDING.kinds]
    with_ratio = {(m.doc, m.sentence) for m in stated}

    def rank(item: tuple[_Sentence, split_calloff.CallOffCue]) -> tuple[int, bool, _Sentence]:
        at, cue = item
        strength = order.index(cue.kind) if cue.kind in order else len(order)
        return strength, one is not None and at not in with_ratio, at

    (di, span), cue = min(called.items(), key=rank)
    part = (di, span, span[0] + cue.span[0])
    passage, label = _passage(docs, [part])
    reading = CallOffReading(
        kind=cue.kind,
        ratio_from=one.old if one is not None else None,
        ratio_to=one.new if one is not None else None,
        passage=passage,
        document=label,
    )
    return reading, part


def _read(
    documents: list[FilingDocument],
    *,
    filed: date | None,
    wide: bool,
    strict: bool,
    known: tuple[KnownSplit, ...] = (),
    dropped: list[str] | None = None,
) -> _Read:
    """The extraction (``extract_split`` / ``extract_split_screened``). ``filed`` screens dates against the
    filing date; ``strict`` (the restatement screen's second reading) also dates a ratio stated in an undated
    sentence by the date sentence beside it, and never reads a sentence about what WILL happen as a past
    split's. ``known``: the KNOWN splits (``_set_known_aside``).
    ``dropped`` collects ``DOCUMENT_NO_TEXT`` for each document that has none."""
    docs = _documents(documents, wide=wide, dropped=dropped)
    if not docs:
        return _Read(SplitExtraction(abstain_reason="no readable document"), [], [], None, 0)

    # the call-off sentences first: they state no split, and their dates date nothing
    called = _calloff_sentences(docs)
    # the date first — the past-split screen measures against it
    trading = _cued_dates(docs, _TRADING_CUE, need_trading=True, skip=called)
    legal = _cued_dates(docs, _LEGAL_CUE, need_trading=False, skip=called)
    # a trading date that is no session (a weekend, an NYSE holiday: ``domain.trading_days``) is no
    # first session: "effective at 11:59 p.m., Eastern Time, on April 27, 2025 and began trading on
    # a post-split basis" (a Sunday) dates the split's legal effect, and is read with those
    legal = legal + [c for c in trading if not is_scheduled_day(c[0])]
    trading = [c for c in trading if is_scheduled_day(c[0])]
    # "... effective at 5 P.M. on October 29, 2024 ... begin trading ... when markets open on the
    # next business trading day": the one date the sentence states is the LEGAL date; the first
    # session is the day after it, which the sentence does not name
    legal, trading = _next_day_to_legal(docs, legal, trading)
    cued_by_sentence: dict[tuple[int, tuple[int, int]], list[date]] = {}
    for c in trading + legal:
        cued_by_sentence.setdefault((c[1], c[2]), []).append(c[0])
    past: list[date] = []
    if filed is not None:
        # a PAST date (a catch-all filing restating an old split) dates nothing of its own
        past = sorted({c[0] for c in trading + legal if _past(c[0], filed)})
        trading = [c for c in trading if not _past(c[0], filed)]
        legal = [c for c in legal if not _past(c[0], filed)]
    effective: date | None = None
    kind: str | None = None
    date_note: str | None = None
    date_at: _Part | None = None
    for cand, k in ((trading, "trading"), (legal, "legal")):
        if not cand:
            continue  # quiet: no date of this kind; the next kind is tried
        distinct_dates = sorted({c[0] for c in cand})
        if len(distinct_dates) == 1:
            effective, kind = distinct_dates[0], k
            date_at = (cand[0][1], cand[0][2], cand[0][3])
        else:
            date_note = f"{len(distinct_dates)} different {k} dates stated: " + ", ".join(
                x.isoformat() for x in distinct_dates
            )
        break
    if effective is None and date_note is None:
        date_note = "no first-session or effective date stated"
        if past:
            date_note = (
                f"only a past date stated ({', '.join(x.isoformat() for x in past)}), more than "
                f"{HISTORICAL_GAP_DAYS} days before the filing"
            )

    direction = _doc_direction([d.match for d in docs])
    mentions = _mentions(docs, direction)
    # the ratios the call-off sentences state (directed, no range): the call-off's own (``_calloff_of``)
    called_stated = [m for m in mentions if m.kind == "operative" and (m.doc, m.sentence) in called]
    anchors = [a for a in (effective, filed) if a is not None]
    index = {(di, sp): i for di, d in enumerate(docs) for i, sp in enumerate(d.spans)}
    ratios_at: dict[tuple[int, tuple[int, int]], list[tuple[int, int]]] = {}
    for mt in mentions:
        span = (mt.pos - mt.sentence[0], mt.pos - mt.sentence[0] + len(mt.raw))
        ratios_at.setdefault((mt.doc, mt.sentence), []).append(span)
    for mt in mentions:
        if mt.kind not in ("operative", "undirected"):
            continue  # quiet: already read as a range, a past split or a conflict
        s, e = mt.sentence
        own = docs[mt.doc].match[s:e]
        if filed is not None:
            # a ratio stated as DONE whose OWN clause dates it more than ``HISTORICAL_GAP_DAYS``
            # before the filing is a past split's, whatever else its sentence dates: "Because the
            # Company effected a 1-for-30 reverse stock split on October 27, 2025, … trading … is
            # expected to be suspended … on July 21, 2026", "In June 2022, the Company implemented a
            # 1-for-10 stock split"
            at = mt.pos - s
            others = [sp for sp in ratios_at[(mt.doc, mt.sentence)] if sp[0] != at]
            oc = _own_clause(own, at, at + len(mt.raw), others)
            if oc is not None and _past(oc[0], filed) and _states_done(oc[1]):
                mt.kind = "historical"
                continue  # quiet: set aside as a past split's, and named in the abstain reason
        if strict and _FUTURE.search(own):
            continue  # quiet: what will happen is never a past split's
        ds = [x for _, x in _dates(own)]
        if not ds and strict:
            # "… had the same effect as a one-for-fifty reverse ADS split. The change in the ADS
            # ratio was effective on July 13, 2023.": the sentence beside an undated ratio dates it
            i = index[(mt.doc, mt.sentence)]
            spans = docs[mt.doc].spans
            for j in (i - 1, i + 1):
                if not 0 <= j < len(spans):
                    continue  # quiet: no sentence on that side
                near = cued_by_sentence.get((mt.doc, spans[j]))
                if near and not _FUTURE.search(docs[mt.doc].match[spans[j][0] : spans[j][1]]):
                    ds.extend(near)
        if ds and any(all((a - x).days > HISTORICAL_GAP_DAYS for x in ds) for a in anchors):
            mt.kind = "historical"
    _set_known_aside(docs, mentions, known, effective)
    if strict and not trading and not legal:
        # the filing dates NOTHING currently (every split date it states is a past one, or no cue
        # dates anything), so a ratio it also dates in the past somewhere is that past split's,
        # wherever else it is restated undated: "On October 25, 2024, the Group effected a share
        # consolidation at a ratio of one-for-sixty" beside an undated "(iii) share consolidation at
        # a ratio of one-for-sixty"
        dated_past = {m.key() for m in mentions if m.kind == "historical"}
        # an undirected mention by its two numbers, either way round (a 2-for-1 dated in one
        # sentence and undated in another, with no direction word)
        past_pairs = {frozenset((m.old, m.new)) for m in mentions if m.kind == "historical"}
        for mt in mentions:
            cs, ce = mt.sentence
            if ce - cs > _LONG_SENTENCE:
                cs, ce = max(cs, mt.pos - _WINDOW_BEFORE), min(ce, mt.pos + _WINDOW_AFTER)
            if not past and _FUTURE.search(docs[mt.doc].match[cs:ce]):
                # with no past CUED date a sentence about what WILL happen is a new split of the
                # same ratio, never the past one: a filing restating an old one-for-twenty beside
                # "the Board approved a 1-for-20 reverse stock split, which is expected to enable
                # the Company to regain compliance"
                continue  # quiet: a new split of the same ratio, not the past one
            if mt.kind == "operative" and mt.key() in dated_past:
                mt.kind = "historical"
            elif mt.kind == "undirected" and frozenset((mt.old, mt.new)) in past_pairs:
                mt.kind = "historical"

    def called_off(m: _Mention) -> bool:
        return (m.doc, m.sentence) in called

    # a ratio in a call-off sentence is the called-off split's, never the filing's, whatever it was read as
    conflicts = [m for m in mentions if m.kind == "conflict" and not called_off(m)]
    operative = [m for m in mentions if m.kind == "operative" and not called_off(m)]
    undirected = [m for m in mentions if m.kind == "undirected" and not called_off(m)]
    # a split made for the IPO (``PRE_LISTING``): only when EVERY ratio read is one (the same numbers either way round)
    for_ipo = [
        m
        for m in (*operative, *undirected)
        if _FOR_THE_IPO.search(docs[m.doc].match[m.sentence[0] : m.sentence[1]])
    ]
    ipo_pairs = {frozenset((m.old, m.new)) for m in for_ipo}
    pre_listing = bool(for_ipo) and all(
        frozenset((m.old, m.new)) in ipo_pairs for m in (*operative, *undirected)
    )
    # the distinct ratios the filing states BEFORE its call-off sentences are set aside (``stated``): two of them still
    # abstain, as an abstain is never resolved into a reading; ``distinct``: those left after
    by_ratio: dict[Fraction, list[_Mention]] = {}
    for m in mentions:
        k = m.key() if m.kind == "operative" else None
        if k is not None:
            by_ratio.setdefault(k, []).append(m)
    if len(by_ratio) > 1:
        keep = _superseded(docs, by_ratio)
        if keep is not None:
            for k, ms in by_ratio.items():
                if k != keep:
                    for m in ms:
                        m.kind = "superseded"
            by_ratio = {keep: by_ratio[keep]}
    stated: dict[Fraction, _Mention] = {k: ms[0] for k, ms in by_ratio.items()}
    distinct: dict[Fraction, _Mention] = {}
    for k, ms in by_ratio.items():
        left = [m for m in ms if not called_off(m)]
        if left:
            distinct[k] = left[0]
    for m in mentions:
        if called_off(m):
            m.kind = "called_off"
    calloff = _calloff_of(docs, called, called_stated)

    seen_labels = tuple(dict.fromkeys(f"{m.kind}:{m.raw}" for m in mentions))
    base = {
        "effective_date": effective,
        "date_kind": kind,
        "date_note": date_note,
        "mentions": seen_labels,
        "calloff": calloff[0] if calloff is not None else None,
    }

    def abstain(reason: str, at: list[_Mention], first: _Part | None = None) -> _Read:
        parts = ([first] if first is not None else []) + [
            (m.doc, m.sentence, m.pos) for m in at[: 1 if first is not None else 2]
        ]
        all_parts = parts + ([date_at] if date_at is not None else [])
        passage, label = _passage(docs, all_parts) if all_parts else ("", None)
        x = SplitExtraction(abstain_reason=reason, passage=passage, document=label, **base)
        return _Read(x, docs, parts, date_at, len(distinct))

    ended = _ads_termination(docs)
    if ended is not None:
        # the ADS's price factor is the exchange's, never the ordinary shares' ratio read here
        return abstain(ADS_TERMINATION, [*distinct.values(), *conflicts, *undirected], first=ended)
    current = [*operative, *undirected, *conflicts]
    changed = _ads_ratio_change(docs, current) if current else None
    if changed is not None:
        first, own = changed
        # the split ratio the filing states: one, directed, with no conflict
        one = len(distinct) == 1 and not conflicts and not undirected
        stated_ratio = next(iter(distinct)) if one else None
        if own is None or own != stated_ratio:
            # the ADS moves by its own factor, never the shares' ratio read here; the same factor is
            # one event described twice, read below
            return abstain(
                ADS_RATIO_CHANGE, [*distinct.values(), *conflicts, *undirected], first=first
            )
    paired = [m for m in mentions if m.kind == "paired" and not called_off(m)]
    if paired:
        return abstain(
            f"{CONSOLIDATED_AND_SUBDIVIDED}: "
            + "; ".join(dict.fromkeys(m.raw for m in paired[:3])),
            paired,
        )
    if conflicts:
        return abstain(
            "a ratio's words and its digits disagree: " + "; ".join(m.raw for m in conflicts[:3]),
            conflicts,
        )
    if pre_listing:
        return abstain(PRE_LISTING, for_ipo)  # before any public price
    if len(stated) > 1:
        return abstain(
            "more than one ratio stated: "
            + ", ".join(_label(m.old, m.new) for m in stated.values()),  # type: ignore[arg-type]
            list(stated.values()),
        )
    if not distinct:
        if undirected:
            return abstain(
                "a ratio is stated but not whether the split is reverse or forward", undirected
            )
        if calloff is not None:
            # every ratio left was called off (or none was stated): no split, and no past split's either
            c, at = calloff
            said = "no ratio stated"
            if c.ratio_from is not None and c.ratio_to is not None:
                said = f"{_label(c.ratio_from, c.ratio_to)} stated"
            return abstain(f"{CALLED_OFF}: {c.kind} ({said})", [], first=at)
        ranged = [m for m in mentions if m.kind == "range"]
        if ranged:
            return abstain(
                f"{RANGE_ONLY} ("
                + ", ".join(dict.fromkeys(m.raw for m in ranged))
                + ") — no ratio set",
                ranged,
            )
        historical = [m for m in mentions if m.kind == "historical"]
        if historical:
            return abstain(PAST_RATIO_ONLY, historical)
        return abstain("no split ratio found", [])
    if undirected:
        # a second, unoriented ratio — only harmless when it is the same numbers as the one we read
        only = next(iter(distinct.values()))
        pair = {only.old, only.new}
        if any({m.old, m.new} != pair for m in undirected):
            return abstain(
                "a second ratio is stated without a direction: "
                + "; ".join(m.raw for m in undirected),
                [only, *undirected],
            )
    chosen = next(iter(distinct.values()))
    parts = [(chosen.doc, chosen.sentence, chosen.pos)]
    passage, label = _passage(docs, parts + ([date_at] if date_at is not None else []))
    x = SplitExtraction(
        ratio_from=chosen.old,
        ratio_to=chosen.new,
        passage=passage,
        document=label,
        **base,
    )
    return _Read(x, docs, parts, date_at, 1)


def extract_split(
    documents: list[FilingDocument],
    *,
    filed: date | None = None,
    wide: bool = False,
    known: Iterable[KnownSplit] = (),
    dropped: list[str] | None = None,
) -> SplitExtraction:
    """Read one filing's split ratio, effective date and passage. Pure: an abstain is a result,
    never a raise.

    ``filed``: a date more than ``HISTORICAL_GAP_DAYS`` before it is a PAST split's. ``wide`` keeps
    the wide forms. ``known``: the security's confirmed splits in effect by the filing's date; a
    ratio equal to one, stated as done, is that past split's. ``dropped``: ``_read``'s.
    """
    return _read(
        documents, filed=filed, wide=wide, strict=False, known=tuple(known), dropped=dropped
    ).x


def extract_split_screened(
    documents: list[FilingDocument],
    *,
    filed: date,
    wide: bool = False,
    known: Iterable[KnownSplit] = (),
    dropped: list[str] | None = None,
) -> SplitExtraction:
    """The restatement screen, for a filing that may restate OLD splits. It only REMOVES from the
    unscreened reading: a current date stands as read; a past date is dropped, never replaced; a
    ratio dated in the past is set aside; an abstain is never resolved into a reading. ``known``
    applies to both readings. ``dropped``: ``_read``'s.
    """
    known = tuple(known)
    bare = _read(documents, filed=None, wide=wide, strict=False, known=known, dropped=dropped)
    b = bare.x
    if b.effective_date is not None and not _past(b.effective_date, filed):
        return b
    scr = _read(documents, filed=filed, wide=wide, strict=True, known=known)
    s = scr.x
    docs = scr.docs
    # the date: dropped, never replaced
    if b.effective_date is not None:
        gap = (filed - b.effective_date).days
        if s.effective_date is not None:
            date_note = (
                f"the stated {'first session' if b.date_kind == 'trading' else 'effective date'} "
                f"{b.effective_date.isoformat()} is {gap} days before the filing (a past split's, or a "
                f"mistyped date); the filing also states {s.effective_date.isoformat()} — no date is taken"
            )
        else:
            date_note = s.date_note or (
                f"only a past date stated ({b.effective_date.isoformat()}), more than "
                f"{HISTORICAL_GAP_DAYS} days before the filing"
            )
    else:
        date_note = b.date_note
    shown_date = [bare.date_at] if bare.date_at is not None else []

    def out(src: _Read, *, ratio: bool, reason: str | None = None) -> SplitExtraction:
        passage, label = (
            _passage(docs, src.parts + shown_date) if src.parts or shown_date else ("", None)
        )
        return SplitExtraction(
            ratio_from=src.x.ratio_from if ratio else None,
            ratio_to=src.x.ratio_to if ratio else None,
            effective_date=None,
            date_kind=None,
            passage=passage,
            document=label,
            abstain_reason=None if ratio else (reason or src.x.abstain_reason),
            date_note=date_note,
            mentions=s.mentions,
            calloff=src.x.calloff,
        )

    if b.has_ratio and s.has_ratio:
        if Fraction(b.ratio_from) / Fraction(b.ratio_to) != Fraction(s.ratio_from) / Fraction(  # type: ignore[arg-type]
            s.ratio_to  # type: ignore[arg-type]
        ):
            # cannot happen by the rules above (the screen only sets ratios aside); never pick one if it does
            two = f"{_label(b.ratio_from, b.ratio_to)}, {_label(s.ratio_from, s.ratio_to)}"  # type: ignore[arg-type]
            return out(scr, ratio=False, reason=f"more than one ratio stated: {two}")
        return out(scr, ratio=True)  # the same ratio (the screen only sets ratios aside)
    if b.has_ratio:
        return out(scr, ratio=False)  # the screen set it aside: a past split's
    if (
        not s.has_ratio
        and scr.operative == 0
        and (s.abstain_reason == PAST_RATIO_ONLY or (s.abstain_reason or "").startswith(RANGE_ONLY))
    ):
        return out(scr, ratio=False)  # every ratio was set aside: past (or only a range left)
    return out(bare, ratio=False)  # the unscreened abstain stands — never resolved by the screen
