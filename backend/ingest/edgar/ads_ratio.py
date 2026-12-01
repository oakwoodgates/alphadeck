"""The ADS ratio's words (steward platform plan W4: S16, S17, S4) — pure readers over a filing's text.

Three readings the annual-cover path (``ingest/edgar/annual_shares``) and the split list's ADR-termination rule
(``pipeline/backfill_splits``) share. Each returns the filing's own words beside what it read, and reads nothing it
cannot place: a phrase it cannot parse is ``None`` (the caller then withholds), never a default.

- ``parse_ratio_phrase``: the number phrase of one statement ("five (5)", "one-tenth of one", "thirty two thousand
  and five hundred (32,500)") as an EXACT ``Fraction`` of ordinary shares per ADS. A fraction word it does not know
  ("one-seventh"?) is ``None``, never the whole number before it: Genmab's "one-tenth of one ordinary share" read as
  1 until W4 (``_FRACTION_WORD``).
- ``read_changes``: the sentences stating an ADS RATIO CHANGE ("Effective from November 26, 2025, the ratio ...
  changed from one (1) ADS representing one (1) Class A ordinary shares to one (1) ADS representing thirty two
  thousand and five hundred (32,500) ..."), each read as old -> new with its one date. The amounts are read by the
  split reader's own grammar (``split_filing._ADS_FIRST`` / ``_SHARES_FIRST`` / ``_shares_per_ads``), imported and
  never changed, so the split list's readings stay byte-identical. A change sentence it cannot order or date is
  LOOSE: its amounts still count as plain statements (and a value no change explains then conflicts: unread).
- ``read_terminations``: a dated, past-tense sentence ending the ADR program ("the American Depositary Receipt
  (ADR) programme was terminated on February 2, 2026", AZN's 20-F). Modal or conditional wording never counts, so
  the deposit agreement's "the depositary may terminate" boilerplate in every ADR filing reads nothing.
- ``stated_magnitudes``: the ADS-to-share ratios a filing states, as exact ratios and as the unordered pair of an
  "on a two-for-one basis" (AZN's 6-K of 2026-01-20). Evidence for the split list's termination rule only
  (``domain.splits.adr_termination_reason``), which needs the magnitude to equal Massive.com's, never a direction.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from fractions import Fraction

from ingest.edgar.split_filing import (
    _ADS_FIRST,
    _ADS_MENTION,
    _DATE,
    _FROM,
    _MONTH_YEAR,
    _MONTHS,
    _NEW_FIRST,
    _SHARES_FIRST,
    _parse_date,
    _shares_per_ads,
)

# --- one number phrase ------------------------------------------------------------------------------------------

_UNITS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
    "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15,
    "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19, "twenty": 20, "thirty": 30,
    "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90,
}  # fmt: skip
# the denominators a fraction phrase may name ("one-tenth of one", "one-half of a")
_DENOMINATORS = {
    "half": 2, "halves": 2, "third": 3, "thirds": 3, "quarter": 4, "quarters": 4, "fourth": 4,
    "fourths": 4, "fifth": 5, "fifths": 5, "sixth": 6, "sixths": 6, "seventh": 7, "sevenths": 7,
    "eighth": 8, "eighths": 8, "ninth": 9, "ninths": 9, "tenth": 10, "tenths": 10, "twentieth": 20,
    "twentieths": 20, "fiftieth": 50, "fiftieths": 50, "hundredth": 100, "hundredths": 100,
    "thousandth": 1000, "thousandths": 1000,
}  # fmt: skip
# ANY ordinal-shaped word after a number: a fraction this module does not read must never leave the number before
# it standing as a whole ratio (the S16 bug: "one-tenth" read as "one")
_FRACTION_WORD = re.compile(
    r"^(?:half|halves|thirds?|quarters?|(?:four|fif|six|seven|eigh|nin|ten|eleven|twelf|\w+teen|\w+tie|hundred|"
    r"thousand|million)ths?)$"
)
_FRACTION = re.compile(
    r"^\s*(?P<num>one|two|three|four|five|six|seven|eight|nine|a|\d+)[\s-]+(?P<den>[a-z]+)"
    r"(?:\s+of)?(?:\s+(?:one|a|an))?(?:\s*\(\s*1\s*\))?\b",
    re.IGNORECASE,
)
_SLASH = re.compile(
    r"^\s*(?P<num>\d+)\s*/\s*(?P<den>\d+)(?:st|nd|rd|th)?(?:\s+of)?(?:\s+(?:one|a|an))?\b",
    re.IGNORECASE,
)
_PAREN = re.compile(r"^\s*\(\s*(?P<v>[\d,]+(?:\.\d+)?|\d+\s*/\s*\d+)\s*\)")


@dataclass(frozen=True)
class Parsed:
    """One phrase's reading: the exact ratio and whether its words AND digits both stated it (``both_forms``;
    "thirty two thousand and five hundred (32,500)") — a large ratio needs both to agree."""

    value: Fraction
    both_forms: bool


def _paren_value(s: str) -> Fraction | None:
    s = s.replace(",", "").strip()
    if "/" in s:
        n, d = (int(x) for x in s.split("/"))
        return Fraction(n, d) if d else None
    try:
        return Fraction(s)
    except ValueError:
        return None


def parse_ratio_phrase(chunk: str) -> Parsed | None:
    """The ordinary shares one ADS represents, from the number phrase of one statement, EXACT: ``'five (5)'`` 5 ·
    ``'20'`` 20 · ``'four hundred ( 400 )'`` 400 · ``'one hundred and twenty'`` 120 · ``'thirty two thousand and
    five hundred (32,500)'`` 32500 · ``'one-tenth of one'`` 1/10 · ``'1/10th of one'`` 1/10. ``None`` (never a
    guess) for junk, a fraction word it does not know, or digits that disagree with the words."""
    f = _FRACTION.match(chunk)
    if f and f.group("den").lower() in _DENOMINATORS:
        num = f.group("num").lower()
        n = 1 if num == "a" else (int(num) if num.isdigit() else _UNITS[num])
        value = Fraction(n, _DENOMINATORS[f.group("den").lower()])
        return _with_paren(chunk[f.end() :], value, words=True)
    s = _SLASH.match(chunk)
    if s:
        if int(s.group("den")) == 0:
            return None
        value = Fraction(int(s.group("num")), int(s.group("den")))
        return _with_paren(chunk[s.end() :], value, words=False)
    tokens = re.findall(r"\(|[a-z]+|\d[\d,]*(?:\.\d+)?", chunk.lower().replace("-", " "))
    total, current, seen, words, digits = 0, 0, False, False, False
    used = 0
    for i, t in enumerate(tokens):
        if t == "and" and seen:
            used = i + 1
            continue
        if t[0].isdigit() and not words:
            if seen:
                break
            try:
                current = Fraction(t.replace(",", ""))  # type: ignore[assignment]
            except ValueError:
                return None
            seen = digits = True
        elif t in _UNITS:
            current += _UNITS[t]
            seen = words = True
        elif t == "hundred":
            current = (current or 1) * 100
            seen = words = True
        elif t == "thousand":
            total += (current or 1) * 1000
            current = 0
            seen = words = True
        elif seen and _FRACTION_WORD.match(t):
            return None  # "one-seventh": a fraction this module does not read is no ratio at all
        else:
            break
        used = i + 1
    if not seen:
        return None
    value = Fraction(total + current)
    rest = _after_tokens(chunk, used)
    return _with_paren(rest, value, words=words and not digits)


def _after_tokens(chunk: str, n: int) -> str:
    """``chunk`` after its first ``n`` tokens (the tokenizer of ``parse_ratio_phrase``)."""
    norm = chunk.replace("-", " ")
    pos = 0
    for i, m in enumerate(re.finditer(r"\(|[A-Za-z]+|\d[\d,]*(?:\.\d+)?", norm)):
        if i == n:
            return chunk[m.start() :]
        pos = m.end()
    return chunk[pos:]


def _with_paren(rest: str, value: Fraction, *, words: bool) -> Parsed | None:
    """A ``(digits)`` restatement right after the number must AGREE with it (a disagreement is unparseable, never
    a choice); words and agreeing digits are ``both_forms``."""
    p = _PAREN.match(rest)
    if p is None:
        return Parsed(value, False)
    pv = _paren_value(p.group("v"))
    if pv is None or pv != value:
        return None
    return Parsed(value, words)


@dataclass(frozen=True)
class AdsReading:
    """What the ADS reader made of one annual filing (``annual_shares._detect_ads_ratio``).

    ``status``: ``known`` (one defensible ratio IN FORCE ON THE COUNT'S DATE) · ``unread`` (ADR evidence but no
    defensible ratio: none, an unknown fraction, a non-terminating one, a conflict, an unreadable change) ·
    ``terminated`` (a dated sentence ends the ADR program and the cover lists no ADS) · ``None`` (no ADR evidence:
    1:1). ``ratio`` = ordinary shares per ADS, exact (``known`` only). ``changes_on`` = the effective date of a
    change the filing states after the count's date (``known``) or of the termination (``terminated``). ``flags``
    are the ADS flags the candidate carries (each keeps it from the machine: ``domain.platform_values``); ``why``
    the note's sentence; ``hits`` every statement read (text, offset, value or None); ``evidence`` = the (text,
    offset) that set the reading, shown as its located passage."""

    status: str | None
    ratio: Fraction | None
    changes_on: date | None
    flags: tuple[str, ...]
    why: str
    hits: list[tuple[str, int, Fraction | None]]
    evidence: tuple[str, int] | None


# --- ratio changes ----------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Amount:
    """One "N ADS(s) representing M shares" amount in a change sentence: M / N exactly (``None`` = its words and
    digits disagree), and whether words and digits both stated it."""

    value: Fraction | None
    both_forms: bool
    start: int
    end: int


@dataclass(frozen=True)
class RatioChange:
    """A readable ratio change: ``old`` -> ``new`` shares per ADS (``old`` ``None`` when the sentence states only
    the new one: "adjusting it to one (1) ADS representing ..."), effective ``effective``; the sentence's span in
    the text and its words."""

    old: Fraction | None
    new: Fraction
    effective: date
    start: int
    end: int
    sentence: str
    both_forms: bool
    month_only: bool = (
        False  # dated by a month and year alone: ``effective`` is that month's last day
    )


@dataclass(frozen=True)
class ChangeRead:
    """Every change sentence of a text: the readable ones; the LOOSE amounts (from a change sentence that could
    not be ordered or dated: they count as plain statements); ``unparseable`` = a change sentence held an amount
    whose words and digits disagree (the caller withholds); ``spans`` = every change sentence's span.
    """

    changes: tuple[RatioChange, ...]
    loose: tuple[tuple[Fraction, bool, int, str], ...]
    unparseable: tuple[str, ...]
    spans: tuple[tuple[int, int], ...]

    def covers(self, offset: int) -> bool:
        """Is ``offset`` inside a READABLE change sentence (its statements belong to the change)?"""
        return any(c.start <= offset < c.end for c in self.changes)


_RATIO_WORD = re.compile(r"\bratio\b", re.IGNORECASE)
# a conditional or hypothetical sentence never dates a change: "may" only in lower case ("On May 16, 2024, we
# effected the change ..." is PDC's dated change, which split_filing's case-blind ``_CONDITIONAL`` read as the modal)
_CONDITIONAL = re.compile(
    r"\b(?:if|might|could|whether|in\s+the\s+event)\b|(?-i:\bmay\b)", re.IGNORECASE
)
_CHANGE_WORD = re.compile(r"\b(?:chang\w*|adjust\w*|revis\w*|amend\w*|modif\w*)\b", re.IGNORECASE)
_TO = re.compile(r"\bto\b", re.IGNORECASE)
# the NEW ratio alone: an amount right after "to" ("adjusting it to one (1) ADS representing ...", "to a new ratio of")
_TO_NEW = re.compile(r"\bto\s+(?:(?:a|the)\s+(?:new\s+)?ratio\s+of\s+)?$", re.IGNORECASE)
# an announcement or a plan dates the news, never the change's effect ("On February 17, 2026, the Company announced
# that its Board of Directors approved a change in the ratio ...", BWAY's 20-F): its amounts are loose. An approval
# alone is not one ("... effected ... upon the approval of our shareholders", ATHM's 20-F)
_ANNOUNCED = re.compile(
    r"\b(?:announc\w*|intend\w*|plans?|planned|propos\w*|expect\w*)\b", re.IGNORECASE
)
# a sentence ends at a period (or a footnote marker) followed by a space and a capital, a quote, a bracket, a
# digit or another marker — never inside a number ("$0.0001") or an abbreviation in lower case ("U.S. holders")
_BOUNDARY = re.compile(r"(?:[.!?;][”\"’']?\s+(?=[A-Z0-9“\"(\[*•●…])|\s[*•●…]+\s|\n)")
_MAX_BACK = 400  # a sentence starts at most this far before its cue (a cover table has no periods)
_MAX_FORWARD = 700  # and ends at most this far after it


def sentence_at(text: str, pos: int) -> tuple[int, int]:
    """The span of the sentence holding ``pos`` (bounded by ``_MAX_BACK`` / ``_MAX_FORWARD``)."""
    lo = max(0, pos - _MAX_BACK)
    start = lo
    for m in _BOUNDARY.finditer(text, lo, pos):
        start = m.end()
    hi = min(len(text), pos + _MAX_FORWARD)
    m = _BOUNDARY.search(text, pos, hi)
    end = m.start() + 1 if m else hi
    return start, end


def _amounts(sentence: str) -> list[Amount]:
    found: list[tuple[int, int, re.Match]] = []
    for rx in (_ADS_FIRST, _SHARES_FIRST):
        found.extend((m.start(), m.end(), m) for m in rx.finditer(sentence))
    found.sort(key=lambda x: (x[0], -x[1]))
    out: list[Amount] = []
    end = -1
    for start, stop, m in found:
        if start < end:
            continue  # overlaps the amount before it ("... shares to one (1) ADS" inside a from/to pair)
        end = stop
        v = _shares_per_ads(m)
        g = m.groupdict()
        both = bool(g.get("sw") and g.get("sp"))
        out.append(Amount(None if v is None else Fraction(v), both, start, stop))
    return out


def _dates(sentence: str) -> set[date]:
    out: set[date] = set()
    for m in _DATE.finditer(sentence):
        d = _parse_date(m)
        if d is not None:
            out.add(d)
    return out


def _month_end(sentence: str) -> date | None:
    """The one month-and-year a sentence names ("In February 2021"), as that month's last day; ``None`` for none or
    two."""
    found: set[date] = set()
    for m in _MONTH_YEAR.finditer(sentence):
        month, year = _MONTHS[m.group("m")[:3].lower()], int(m.group("y"))
        nxt = date(year + (month == 12), month % 12 + 1, 1)
        found.add(date.fromordinal(nxt.toordinal() - 1))
    return next(iter(found)) if len(found) == 1 else None


def read_changes(text: str) -> ChangeRead:
    """Every ADS ratio-change sentence of ``text`` (module docstring). A sentence counts when it names an ADS, the
    word "ratio" and a change verb. Readable when it states exactly two distinct amounts in "from" OLD "to" NEW order
    (never "instead of" / "rather than", which put the new one first), or one amount after a "to" with no "from"
    before it (the new one alone), is not conditional, and carries exactly ONE date. Anything else is loose.
    """
    spans: list[tuple[int, int]] = []
    changes: list[RatioChange] = []
    loose: list[tuple[Fraction, bool, int, str]] = []
    unparseable: list[str] = []
    for cue in _RATIO_WORD.finditer(text):
        s, e = sentence_at(text, cue.start())
        if any(a <= cue.start() < b for a, b in spans):
            continue
        sentence = text[s:e]
        if not _ADS_MENTION.search(sentence) or not _CHANGE_WORD.search(sentence):
            continue
        amounts = _amounts(sentence)
        if not amounts:
            continue
        spans.append((s, e))
        words = re.sub(r"\s+", " ", sentence).strip()
        if any(a.value is None for a in amounts):
            unparseable.append(words[:300])
            continue
        readable = _order(sentence, amounts)
        when = _dates(sentence)
        month_only = False
        if not when:
            end_of_month = _month_end(sentence)
            if end_of_month is not None:
                when, month_only = {end_of_month}, True
        if (
            readable is not None
            and len(when) == 1
            and not _CONDITIONAL.search(sentence)
            and not _ANNOUNCED.search(sentence)
        ):
            old, new, both = readable
            changes.append(
                RatioChange(
                    old=old,
                    new=new,
                    effective=next(iter(when)),
                    start=s,
                    end=e,
                    sentence=words[:400],
                    both_forms=both,
                    month_only=month_only,
                )
            )
            continue
        for a in amounts:
            loose.append((a.value, a.both_forms, s + a.start, words[:300]))  # type: ignore[arg-type]
    return ChangeRead(tuple(changes), tuple(loose), tuple(unparseable), tuple(spans))


def _order(sentence: str, amounts: list[Amount]) -> tuple[Fraction | None, Fraction, bool] | None:
    """(old, new, new's both_forms) when the amounts read in order, else ``None`` (loose)."""
    if _NEW_FIRST.search(sentence):
        return None
    distinct: list[Amount] = []
    for a in amounts:
        if all(a.value != b.value for b in distinct):
            distinct.append(a)
    if len(distinct) == 2:
        first, second = distinct
        if not _FROM.search(sentence, 0, first.start):
            return None
        if not _TO.search(sentence, first.end, second.start):
            return None
        return first.value, second.value, second.both_forms  # type: ignore[return-value]
    if len(distinct) == 1 and len(amounts) == 1:
        a = amounts[0]
        if _TO_NEW.search(sentence[max(0, a.start - 40) : a.start]) and not _FROM.search(
            sentence, 0, a.start
        ):
            return None, a.value, a.both_forms  # type: ignore[return-value]
    return None


# --- ADR termination --------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class AdrTermination:
    """A dated sentence stating the ADR program ended: its effective date, its words and offset."""

    effective: date
    sentence: str
    offset: int


_PROGRAMME = r"(?:ADR|ADS|American\s+Depositary\s+(?:Receipts?|Shares?))(?:\s*\(\s*\W?(?:ADRs?|ADSs?)\W?\s*\))?\s+(?:programme|program|facility)"
_TERMINATED = re.compile(
    rf"\b{_PROGRAMME}\s+(?:was|were|has\s+been|had\s+been)\s+terminated\b|"
    rf"\bterminated\s+(?:its|our|the)\s+{_PROGRAMME}|"
    r"\bdeposit\s+agreement\s+(?:was|has\s+been|had\s+been)\s+terminated\b",
    re.IGNORECASE,
)
# never a hypothetical or a future: the boilerplate "the depositary may terminate the deposit agreement"
_NOT_DONE = re.compile(
    r"(?-i:\bmay\b)|\b(?:if|might|could|would|should|shall|will|whether|unless|upon|in\s+the\s+event|expects?|"
    r"intends?|plans?)\b",
    re.IGNORECASE,
)


_ITS_DATE = re.compile(
    r"\s*(?:,\s*)?(?:(?:with\s+)?effect(?:ive)?\s+(?:from\s+|as\s+of\s+|on\s+)?|as\s+of\s+|on\s+)",
    re.IGNORECASE,
)


def _termination_date(sentence: str, verb_end: int) -> date | None:
    """The termination's OWN date: the date right after its verb ("was terminated on February 2, 2026",
    "terminated effective ..."), else the sentence's only date. ``None`` when neither (two dates and none attached:
    AZN's "The delisting became effective on January 30, 2026, and the ... programme was terminated on February 2,
    2026" reads the second, the one its verb names)."""
    lead = _ITS_DATE.match(sentence, verb_end)
    if lead is not None:
        m = _DATE.match(sentence, lead.end())
        if m is not None:
            return _parse_date(m)
    when = _dates(sentence)
    return next(iter(when)) if len(when) == 1 else None


def read_terminations(text: str) -> list[AdrTermination]:
    """Every sentence of ``text`` stating, in the past tense, that the ADR program (or the deposit agreement) was
    terminated, with its date (``_termination_date``). A sentence with modal or conditional wording, or with no
    date it can place, reads nothing."""
    out: list[AdrTermination] = []
    seen: set[tuple[int, int, date]] = set()
    for m in _TERMINATED.finditer(text):
        # each statement dates itself: two in one run of text ("In 2026, the Company terminated its ... programme"
        # beside "... the ... programme was terminated on February 2, 2026") are read one by one
        s, e = sentence_at(text, m.start())
        sentence = text[s:e]
        if _NOT_DONE.search(sentence):
            continue
        when = _termination_date(sentence, m.end() - s)
        if when is None or (s, e, when) in seen:
            continue
        seen.add((s, e, when))
        out.append(
            AdrTermination(
                effective=when,
                sentence=re.sub(r"\s+", " ", sentence).strip()[:400],
                offset=s,
            )
        )
    return out


# --- stated magnitudes (the split list's termination rule) --------------------------------------------------------

# "ADSs ... representing ... ordinary shares ... on a two-for-one basis": the pair's ORDER is not read (which side
# is the ADS is not certain), only its two numbers
_BASIS = re.compile(
    r"\bon\s+an?\s+(?P<a>one|two|three|four|five|six|seven|eight|nine|ten|\d+)[\s-]+for[\s-]+"
    r"(?P<b>one|two|three|four|five|six|seven|eight|nine|ten|\d+)\s+basis\b",
    re.IGNORECASE,
)


def _small(word: str) -> int:
    return int(word) if word.isdigit() else _UNITS[word.lower()]


def stated_magnitudes(text: str) -> tuple[set[Fraction], set[frozenset[int]]]:
    """The ADS ratios ``text`` states: exact shares per ADS (``_ADS_FIRST`` / ``_SHARES_FIRST`` amounts in a
    sentence naming an ADS) and the unordered number pairs of an "on a N-for-M basis" in such a sentence.
    """
    exact: set[Fraction] = set()
    pairs: set[frozenset[int]] = set()
    for rx in (_ADS_FIRST, _SHARES_FIRST):
        for m in rx.finditer(text):
            v = _shares_per_ads(m)
            if v is not None and v > 0:
                exact.add(Fraction(v))
    for m in _BASIS.finditer(text):
        s, e = sentence_at(text, m.start())
        if _ADS_MENTION.search(text[s:e]):
            pairs.add(frozenset({_small(m.group("a")), _small(m.group("b"))}))
    return exact, pairs
