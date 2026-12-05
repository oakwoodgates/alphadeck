"""Each count on a filing's cover, paired with its own date (steward W3, S18 and S10).

A 20-F cover can print more than one count, each as of a different date: the period end and a later day (SHMD: "On
December 31, 2025, the issuer had 43,062,427 ordinary shares ... As of the day of the filing of this annual report, the
issuer had 57,800,864"; XNDU's "As of April 2, 2026"; SGBAF's "On 19 March 2026"). Before this module the annual reader
offered the FIRST count and dated it to the period of report, so a later count was skipped or paired with the wrong
date. ``date_cover`` reads the cleaned cover segment and pairs every count with the date its own sentence states;
``CoverDating.newest`` is the reading to offer.

THE RULE (rule zero): a count is dated only by a date in its own sentence or table row, never by the document's date.

- A date counts when "as of" or "as at" introduces it anywhere, or "On" / "At" opens the sentence (or follows a colon).
  "effective on April 21,2025" (DDC's reverse split) is not a count date. A list after the cue ("as of December 31, 2025
  and March 25, 2026", PRZO) gives each listed date.
- "the day of the filing" / "the date of this (annual) report" / "the date hereof" resolve to the filing date, marked
  ``filing-day`` so the caller flags it.
- One distinct date in a sentence dates all of its counts (TIGR and GDS repeat it per row; CDRO per item).
- Two or more distinct dates: "respectively" pairs them by position when the numbers of dates and counts match (PRZO);
  otherwise each count takes the date that follows it, or each the date before it, when exactly one of the two orders
  dates every count (BOSC: "7,028,934 ... as of December 31, 2025 and 7,049,810 ... as of March 15, 2026"). Anything
  else is AMBIGUOUS: its counts get no date.
- A sentence with counts and no date leaves them UNDATED (VIK, LAES: the cover answers the SEC instruction with a bare
  count). The caller dates them only from a second source that states the date (the financial statements), else
  flags them.
- A reading dated after its filing is refused (``after_filing``): a count is never public before its filing.

Sentences split at "." or ";" followed by a capital letter, a digit or "(", never after an abbreviation ("No.",
"Inc.", "U.S.") nor after a month's abbreviation before its day (TAC's "At Dec. 31, 2025"). The segment is cut before "Indicate by check mark", and the SEC instruction's own tail ("... covered by
the annual report:") is dropped so its "as of the close of the period" is never read as a date. Pure and deterministic:
regular expressions only, no model (invariant 3), every reading with its text span (invariant 6).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from typing import Literal

# A share count with grouped thousands, both separators (``385,417,665`` and NVS's ``1 908 151 679``); the same shape
# as ``annual_shares._COUNT_RE``. A four-digit year never matches: ``\d{1,3}`` cannot span it and no digit triplet
# follows its separator.
COUNT_RE = re.compile(r"\b\d{1,3}(?:[,\s\u00a0]\d{3})+\b")

_MONTHS = {
    "january": 1,
    "february": 2,
    "march": 3,
    "april": 4,
    "may": 5,
    "june": 6,
    "july": 7,
    "august": 8,
    "september": 9,
    "october": 10,
    "november": 11,
    "december": 12,
    "jan": 1,
    "feb": 2,
    "mar": 3,
    "apr": 4,
    "jun": 6,
    "jul": 7,
    "aug": 8,
    "sep": 9,
    "sept": 9,
    "oct": 10,
    "nov": 11,
    "dec": 12,
}
_MONTH = r"(?:" + "|".join(sorted(_MONTHS, key=len, reverse=True)) + r")\.?"
# "December 31, 2025", "December 31 , 2025" (XP), "April 21,2025"; "19 March 2026" (SGBAF), "31st of March, 2026"
_MDY = rf"(?P<m1>{_MONTH})\s+(?P<d1>\d{{1,2}})(?:st|nd|rd|th)?\s*,?\s*(?P<y1>\d{{4}})"
_DMY = rf"(?P<d2>\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?(?P<m2>{_MONTH})\s*,?\s*(?P<y2>\d{{4}})"
_DATE = rf"(?:{_MDY}|{_DMY})"
_DATE_RE = re.compile(_DATE, re.I)
_RELATIVE = (
    r"(?:the\s+)?(?:day|date)\s+of\s+(?:the\s+)?filing(?:\s+of\s+this\s+(?:annual\s+)?report)?"
    r"|(?:the\s+)?date\s+of\s+this\s+(?:annual\s+)?report|the\s+date\s+hereof"
)
# the date list after a cue: "December 31, 2025 and March 25, 2026" (each list member is its own date, re-read by
# ``_DATE_RE``; the list's own pattern carries no group names, which a repetition cannot)
_PLAIN = re.sub(r"\(\?P<\w+>", "(?:", _DATE)
_LIST = rf"{_PLAIN}(?:\s*(?:,\s*and|,|and)\s*{_PLAIN})*"
_CUE_ANYWHERE_RE = re.compile(rf"\bas\s+(?:of|at)\s+(?P<what>{_LIST}|{_RELATIVE})", re.I)
_CUE_OPENING_RE = re.compile(
    rf"(?:^|(?<=:))\W{{0,3}}(?:On|At)\s+(?P<what>{_LIST}|{_RELATIVE})", re.I
)
_RELATIVE_RE = re.compile(_RELATIVE, re.I)

_CHECK_MARK_RE = re.compile(r"Indicate\s+by\s+check\s+mark", re.I)
# the SEC instruction's tail before the answer: "... as of the close of the period covered by the annual report:"
_INSTRUCTION_TAIL_RE = re.compile(
    r"^.{0,240}?\bcovered\s+by\s+(?:the|this)\s+(?:[\w-]+\s+){0,3}?report\s*[:.]?", re.I | re.S
)
_BOUNDARY_RE = re.compile(r"[.;]\s+(?=[A-Z0-9(])")
_ABBREVIATIONS = frozenset(
    {
        "no",
        "nos",
        "inc",
        "ltd",
        "corp",
        "co",
        "plc",
        "ag",
        "mr",
        "ms",
        "dr",
        "st",
        "vs",
        "etc",
        "jr",
        "approx",
    }
)
# A month's abbreviation ("Dec.", "Sept."): a period after one is no sentence end when a digit follows (the day)
_MONTH_ABBREVIATIONS = frozenset(
    {"jan", "feb", "mar", "apr", "jun", "jul", "aug", "sep", "sept", "oct", "nov", "dec"}
)
# a day of the month after the abbreviation: one or two digits, not part of a longer or comma-grouped number ("Dec. 31,
# 2025" joins; "ended Jun. 12,345,678 shares" does not)
_DAY_AFTER_RE = re.compile(r"\d{1,2}(?!\d|,\d)")
_DOTTED_ABBR_RE = re.compile(r"(?:[A-Za-z]\.)+[A-Za-z]$")
_INVISIBLE_RE = re.compile("[\u200b-\u200d\u2060\ufeff]")
_RESPECTIVELY_RE = re.compile(r"\brespectively\b", re.I)

How = Literal["printed", "filing-day"]

# The flags a dated reading can raise (the callers: ``annual_shares`` and the 10-Q reader in ``extract``).
COUNT_UNDATED = (
    "count-undated"  # no date of its own, and no statement count at the period end agrees
)
COUNT_DATE_AMBIGUOUS = "count-date-ambiguous"  # a sentence's dates cannot be paired with its counts
DATE_FROM_FILING_DAY = (
    "date-from-filing-day"  # "as of the day of the filing": dated by the filing date
)
COVER_DATE_DISAGREES = (
    "cover-date-disagrees"  # the printed date and a tag's date for the count differ
)


@dataclass(frozen=True)
class CoverCount:
    """One count as printed: its value, the text as shown and its span in the segment."""

    value: float
    shown: str
    start: int
    end: int


@dataclass(frozen=True)
class CoverDate:
    """One date a sentence states for its counts: the day, the words, the span and how it was read (``printed``, or
    ``filing-day`` for "the day of the filing", resolved to the filing date)."""

    day: date
    text: str
    start: int
    end: int
    how: How


@dataclass(frozen=True)
class DatedReading:
    """Every count the cover dates to one day, with the dates that state it and the text that holds them."""

    asof: date
    counts: tuple[CoverCount, ...]
    dates: tuple[CoverDate, ...]
    start: int
    end: int

    @property
    def how(self) -> How:
        return "filing-day" if all(d.how == "filing-day" for d in self.dates) else "printed"

    @property
    def values(self) -> tuple[float, ...]:
        return tuple(c.value for c in self.counts)


@dataclass(frozen=True)
class CoverDating:
    """The cover's counts by date. ``readings`` oldest first; ``undated`` the counts in sentences that state no date;
    ``ambiguous`` the (start, end) spans of sentences whose dates cannot be paired with their counts; ``after_filing``
    the readings refused for a date after the filing."""

    text: str
    readings: tuple[DatedReading, ...] = ()
    undated: tuple[CoverCount, ...] = ()
    ambiguous: tuple[tuple[int, int], ...] = ()
    after_filing: tuple[DatedReading, ...] = field(default=())

    @property
    def newest(self) -> DatedReading | None:
        return self.readings[-1] if self.readings else None

    @property
    def older(self) -> tuple[DatedReading, ...]:
        return self.readings[:-1]


def _clean(text: str) -> str:
    return _INVISIBLE_RE.sub(" ", text)


def cover_body(segment: str) -> tuple[str, int]:
    """The answer part of an annual cover segment and its offset in it: cut before "Indicate by check mark", the SEC
    instruction's tail ("... covered by the annual report:") dropped."""
    end = _CHECK_MARK_RE.search(segment)
    body = segment[: end.start()] if end else segment
    tail = _INSTRUCTION_TAIL_RE.match(body)
    start = tail.end() if tail else 0
    return body[start:], start


def sentences(text: str) -> list[tuple[int, int]]:
    """(start, end) of each sentence: split at "." or ";" followed by a capital, a digit or "(", never after an
    abbreviation, nor after a month's abbreviation followed by a day of the month ("Dec. 31")."""
    spans: list[tuple[int, int]] = []
    start = 0
    for m in _BOUNDARY_RE.finditer(text):
        word = re.search(r"([\w.]+)$", text[start : m.start()])
        token = word.group(1) if word else ""
        if text[m.start()] == "." and (
            token.lower().rstrip(".") in _ABBREVIATIONS or _DOTTED_ABBR_RE.fullmatch(token)
        ):
            continue
        if (
            text[m.start()] == "."
            and token.lower().rstrip(".") in _MONTH_ABBREVIATIONS
            and _DAY_AFTER_RE.match(text, m.end())
        ):
            continue  # "At Dec. 31, 2025" (TAC): a month's abbreviation before its day
        spans.append((start, m.start() + 1))
        start = m.end()
    if start < len(text):
        spans.append((start, len(text)))
    return [(a, b) for a, b in spans if text[a:b].strip()]


def _day(m: re.Match[str]) -> date | None:
    month = m.group("m1") or m.group("m2")
    day = m.group("d1") or m.group("d2")
    year = m.group("y1") or m.group("y2")
    try:
        return date(int(year), _MONTHS[month.lower().rstrip(".")], int(day))
    except (KeyError, ValueError):
        return None


def first_date(text: str) -> date | None:
    """The first full calendar date ``text`` prints ("February 17, 2026", "17 February 2026"), or None."""
    for m in _DATE_RE.finditer(text):
        d = _day(m)
        if d is not None:
            return d
    return None


def _dates_in(sentence: str, base: int, filed: date) -> list[CoverDate]:
    """Every count date a sentence states, in text order (a span read by both cues once)."""
    found: dict[int, CoverDate] = {}
    for cue in (_CUE_ANYWHERE_RE, _CUE_OPENING_RE):
        for m in cue.finditer(sentence):
            what, at = m.group("what"), m.start("what")
            if _RELATIVE_RE.fullmatch(what):
                found.setdefault(
                    base + at,
                    CoverDate(filed, what, base + at, base + m.end("what"), "filing-day"),
                )
                continue
            for d in _DATE_RE.finditer(what):
                day = _day(d)
                if day is not None:
                    s = base + at + d.start()
                    found.setdefault(
                        s, CoverDate(day, d.group(0), s, s + len(d.group(0)), "printed")
                    )
    return [found[k] for k in sorted(found)]


def _counts_in(sentence: str, base: int, dates: list[CoverDate]) -> list[CoverCount]:
    out = []
    for m in COUNT_RE.finditer(sentence):
        s, e = base + m.start(), base + m.end()
        if any(d.start <= s < d.end for d in dates):
            continue
        out.append(CoverCount(float(re.sub(r"[,\s\u00a0]", "", m.group(0))), m.group(0), s, e))
    return out


def _pair(
    sentence: str, counts: list[CoverCount], dates: list[CoverDate]
) -> list[tuple[CoverCount, CoverDate]] | None:
    """Each count with its date (the module docstring's rules), or None when the sentence is ambiguous."""
    if len({d.day for d in dates}) == 1:
        return [(c, dates[0]) for c in counts]
    if _RESPECTIVELY_RE.search(sentence):
        if len(dates) == len(counts) and all(d.end <= counts[0].start for d in dates):
            return list(zip(counts, dates, strict=True))
        return None
    after = [next((d for d in dates if d.start >= c.end), None) for c in counts]
    before = [next((d for d in reversed(dates) if d.end <= c.start), None) for c in counts]
    ok_after, ok_before = all(after), all(before)
    if ok_after and ok_before and [d.day for d in after] != [d.day for d in before]:  # type: ignore[union-attr]
        return None
    if ok_after:
        return list(zip(counts, after, strict=True))  # type: ignore[arg-type]
    if ok_before:
        return list(zip(counts, before, strict=True))  # type: ignore[arg-type]
    return None


def date_cover(segment: str, filed: date, *, annual: bool = True) -> CoverDating:
    """Pair every count on a cover segment with its own date. ``segment`` is the cleaned text after the SEC cover
    instruction (``annual``: cut by ``cover_body``), or any cleaned cover text with ``annual=False`` (a 10-Q passage,
    read whole). ``filed`` is the filing date: what "the day of the filing" means, and the bound no reading may pass.
    Spans are offsets in ``segment``."""
    text = _clean(segment)
    body, offset = cover_body(text) if annual else (text, 0)
    by_day: dict[date, list[tuple[CoverCount, CoverDate, int, int]]] = {}
    undated: list[CoverCount] = []
    ambiguous: list[tuple[int, int]] = []
    for a, b in sentences(body):
        sentence, base = body[a:b], offset + a
        dates = _dates_in(sentence, base, filed)
        counts = _counts_in(sentence, base, dates)
        if not counts:
            continue
        if not dates:
            undated.extend(counts)
            continue
        pairs = _pair(sentence, counts, dates)
        if pairs is None:
            ambiguous.append((base, base + len(sentence)))
            continue
        for c, d in pairs:
            by_day.setdefault(d.day, []).append((c, d, base, base + len(sentence)))
    readings: list[DatedReading] = []
    refused: list[DatedReading] = []
    for day in sorted(by_day):
        rows = by_day[day]
        r = DatedReading(
            asof=day,
            counts=tuple(c for c, _, _, _ in rows),
            dates=tuple(dict.fromkeys(d for _, d, _, _ in rows)),
            start=min(s for _, _, s, _ in rows),
            end=max(e for _, _, _, e in rows),
        )
        (refused if day > filed else readings).append(r)
    return CoverDating(text, tuple(readings), tuple(undated), tuple(ambiguous), tuple(refused))


def date_of_count(text: str, shown: str, filed: date) -> CoverDate | None:
    """The date the sentence holding the first printed ``shown`` count states for it (a 10-Q cover's printed "as of"
    date, S10), or None when that count is not printed, its sentence states no date or is ambiguous. ``text`` is the
    located cover passage or the cleaned cover."""
    dating = date_cover(text, filed, annual=False)
    for r in (*dating.readings, *dating.after_filing):
        for c in r.counts:
            if c.shown == shown:
                return next(d for d in r.dates if d.day == r.asof)
    return None


__all__ = [
    "COUNT_DATE_AMBIGUOUS",
    "COUNT_RE",
    "COUNT_UNDATED",
    "COVER_DATE_DISAGREES",
    "DATE_FROM_FILING_DAY",
    "CoverCount",
    "CoverDate",
    "CoverDating",
    "DatedReading",
    "cover_body",
    "date_cover",
    "date_of_count",
    "sentences",
]
