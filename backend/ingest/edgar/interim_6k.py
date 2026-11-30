"""A foreign filer's newer share count, from the financial statements a 6-K tags (steward W3, S22).

A 20-F filer's only share count used to be its year-end cover, up to a year old: LAES's 20-F says 191,525,129
ordinary shares at 2025-12-31, while its half-year statements, filed as 6-K Exhibit 99.1 (0001213900-26-099476,
2026-09-14), say "Issued and outstanding - 223,430,764" at 2026-06-30. This module finds such a 6-K and reads its
tagged counts. What it offers is only ever a candidate (FLAG), held to the same class and treasury rules as a 20-F by
the caller; nothing here sets a tier or weighs a class.

WHICH 6-K (``newest_tagged_6k``, no request: the submissions JSON already fetched). A 6-K whose submissions row says
``isXBRL`` carries tagged financial statements; a press release is never tagged (LAES: one of about 60 6-Ks in a year
is, the half-year report). Its ``reportDate`` is the statements' period end, which must be after the date of the count
it would replace. An untagged 6-K is never read: its counts sit under a column header, with no date of their own in
the row (rule zero), so those filers keep their year-end count, visibly stale.

WHAT IS READ (``read_interim``). Only tagged statement facts: the outstanding and issued counts
(``CommonStockSharesOutstanding`` / ``NumberOfSharesOutstanding``, ``...Issued``) at the document's own period end
(``dei:DocumentPeriodEndDate``), undimensioned or one class member each, each with the place it is printed. Never a
narrative number, never a hidden fact (one inside ``ix:header``), never a comparative column (another instant), never
an equity-statement column (another axis). A class with an issued count and no outstanding one is ``interim-issued-only``
(issued can include treasury); a class tagged with two figures is ``statement-count-conflict``; a period end after the
6-K's filing date is ``interim-after-filing``. The caller offers no value while any of these stands.

COST (``fetch_interim``). The index headers (one request: which documents the filing holds), then its EX-99 exhibits
and the 6-K document in that order, at most ``ExtractorConfig.interim_scan_max`` (2), stopping at the first that tags
a count. Every document of an accession is cached for good (``forms/``), so a 6-K is fetched once.

THE STAND-IN. The statement reader is steward W2's ``cover_statements.read_statement_counts`` (outstanding and issued
per class at an instant, each with its passage). Until W2 lands, ``_statement_counts`` below is a marked local stand-in
with the same rules; the wiring replaces it with W2's reader. Pure and deterministic apart from ``fetch_interim``:
regular expressions and the inline facts, no model (invariant 3), every figure with its passage (invariant 6).
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass
from datetime import date
from typing import Any

from domain.config import DEFAULT_EXTRACTOR_CONFIG, ExtractorConfig
from domain.extraction import LocatedPassage
from domain.settings import get_settings
from ingest.edgar import inline_xbrl as ix
from ingest.edgar.client import EdgarClient
from ingest.edgar.converts import clean_filing_text

INTERIM_SOURCE = "interim-6k"
INTERIM_6K = "interim-6k"
INTERIM_ISSUED_ONLY = "interim-issued-only"
INTERIM_AFTER_FILING = "interim-after-filing"
STATEMENT_COUNT_CONFLICT = "statement-count-conflict"  # steward W2's flag, the same meaning

OUTSTANDING_CONCEPTS = frozenset({"CommonStockSharesOutstanding", "NumberOfSharesOutstanding"})
ISSUED_CONCEPTS = frozenset({"CommonStockSharesIssued", "NumberOfSharesIssued"})
_CLASS_AXES = frozenset({"StatementClassOfStockAxis", "ClassesOfShareCapitalAxis"})
# members never read as a class: an ADR line, warrants, a fully diluted figure, exchangeable units. A preferred or
# preference member stays (GRFS tags its Class B common shares ``ifrs-full:PreferenceSharesMember``), as in W2.
_NOT_A_CLASS = frozenset(
    {
        "an ADR line, a subset of the ordinary shares",
        "warrants",
        "a fully diluted figure",
        "exchangeable units",
    }
)
# one <DOCUMENT> of an accession's SGML header (the index headers, or a full submission): TYPE, SEQUENCE, FILENAME
_SGML_DOC_RE = re.compile(r"<TYPE>([^<\s]+)\s*<SEQUENCE>[^<]*<FILENAME>([^<\s]+)", re.I)
_HTM = (".htm", ".html")
_IX_HEADER_RE = re.compile(r"(?is)<ix:header\b.*?</ix:header\s*>")


@dataclass(frozen=True)
class TaggedSixK:
    """A 6-K whose submissions row says it carries XBRL: its accession, primary document, filing date, period end
    (``reportDate``) and SEC acceptance as listed."""

    accession: str
    primary_doc: str
    filed: date
    report_date: date
    accepted: str = ""


@dataclass(frozen=True)
class InterimCount:
    """One tagged count at the period end: its class key (``inline_xbrl.class_key``; "" for an undimensioned count),
    the member, the value, the figure as printed and the passage that shows it."""

    key: str
    member: str | None
    value: float
    shown: str
    passage: LocatedPassage

    @property
    def label(self) -> str:
        return ix.member_label(self.member)


@dataclass(frozen=True)
class InterimReading:
    """What one 6-K's statements tag at their period end. ``flags`` always holds ``interim-6k``; any other flag means
    the caller offers no value. ``outstanding`` and ``issued`` are per class, in document order."""

    filing: TaggedSixK
    source_ref: str
    period_end: date
    outstanding: tuple[InterimCount, ...]
    issued: tuple[InterimCount, ...]
    flags: tuple[str, ...]

    @property
    def readable(self) -> bool:
        return bool(self.outstanding) and self.flags == (INTERIM_6K,)


# ---------------------------------------------------------------------------------------------------------------
# which 6-K
# ---------------------------------------------------------------------------------------------------------------


def _iso(v: object) -> date | None:
    try:
        return date.fromisoformat(str(v)[:10])
    except ValueError:
        return None


def tagged_6ks(submissions: dict[str, Any]) -> list[TaggedSixK]:
    """Every 6-K in the submissions ``recent`` arrays whose row says ``isXBRL``, with a readable filing date and
    period end, newest period end first (then newest filing). A 6-K/A is not read."""
    recent = submissions.get("filings", {}).get("recent", {})
    forms = recent.get("form", []) or []

    def at(key: str, i: int) -> Any:
        arr = recent.get(key, []) or []
        return arr[i] if i < len(arr) else None

    out: list[TaggedSixK] = []
    for i, form in enumerate(forms):
        if form != "6-K" or not at("isXBRL", i):
            continue
        filed, report = _iso(at("filingDate", i)), _iso(at("reportDate", i))
        if filed is None or report is None or not at("accessionNumber", i):
            continue
        out.append(
            TaggedSixK(
                accession=str(at("accessionNumber", i)),
                primary_doc=str(at("primaryDocument", i) or ""),
                filed=filed,
                report_date=report,
                accepted=str(at("acceptanceDateTime", i) or ""),
            )
        )
    return sorted(out, key=lambda f: (f.report_date, f.filed), reverse=True)


def newest_tagged_6k(submissions: dict[str, Any], *, after: date) -> TaggedSixK | None:
    """The tagged 6-K with the newest period end strictly after ``after`` (the date of the count it would replace),
    and not after its own filing date; None when there is none."""
    for f in tagged_6ks(submissions):
        if f.report_date <= after:
            return None
        if f.report_date <= f.filed:
            return f
    return None


def document_candidates(header: str, primary_doc: str) -> list[str]:
    """The HTML documents to try, from the accession's SGML header (the ``-index-headers.html`` page, or a full
    submission's header): its EX-99 exhibits in the header's order, then the 6-K document itself. The header is read
    unescaped (the index page serves its tags HTML-escaped)."""
    docs = _SGML_DOC_RE.findall(html.unescape(header))
    ex99 = [n for t, n in docs if t.upper().startswith("EX-99") and n.lower().endswith(_HTM)]
    main = [n for t, n in docs if t.upper() == "6-K" and n.lower().endswith(_HTM)]
    if not main and primary_doc.lower().endswith(_HTM):
        main = [primary_doc]
    return list(dict.fromkeys([*ex99, *main]))


# ---------------------------------------------------------------------------------------------------------------
# reading (the W2 stand-in)
# ---------------------------------------------------------------------------------------------------------------

_RAW_BEFORE = 6_000
_RAW_AFTER = 3_000
_EXCERPT_BEFORE = 240
_EXCERPT_AFTER = 160


def _class_member(c: ix.Context) -> tuple[bool, str | None]:
    """(usable, member): undimensioned, or one member of a class axis that is a class."""
    if c.other_axis:
        return False, None
    if not c.members:
        return True, None
    if len(c.members) != 1 or c.members[0][0] not in _CLASS_AXES:
        return False, None
    member = c.members[0][1]
    return ix.set_aside_reason(member) not in _NOT_A_CLASS, member


def _passage(raw: str, f: ix.InlineFact, source_ref: str) -> LocatedPassage | None:
    """The printed text around the fact, cleaned from a raw window snapped to tag edges; None when the figure is not
    printed where the fact sits. STAND-IN for W2's ``_statement_passage``."""
    if not f.shown:
        return None
    lo = max(0, f.offset - _RAW_BEFORE)
    start = raw.rfind(">", 0, lo) + 1 if lo else 0
    end = raw.find("<", min(len(raw), f.offset + _RAW_AFTER))
    end = len(raw) if end < 0 else end
    before = clean_filing_text(raw[start : f.offset])
    text = clean_filing_text(raw[start:end])
    hit = re.compile(rf"(?<![\d.,]){re.escape(f.shown)}(?![\d]|[.,]\d)").search(
        text, max(0, len(before) - 5)
    )
    if hit is None or hit.start() > len(before) + 200:
        return None
    excerpt = text[max(0, hit.start() - _EXCERPT_BEFORE) : hit.end() + _EXCERPT_AFTER].strip()
    return LocatedPassage(
        kind="statements", source_ref=source_ref, anchor=f.shown, excerpt=f"… {excerpt} …"
    )


def _statement_counts(
    raw: str, asof: date, source_ref: str
) -> tuple[dict[str, InterimCount], dict[str, InterimCount], tuple[str, ...]]:
    """(outstanding, issued, conflicts) at ``asof``, by class key. STAND-IN for steward W2's
    ``cover_statements.read_statement_counts`` (same concepts, members and rules); replaced at the wiring. A fact in
    the hidden header or one whose figure is not printed where it sits is never read."""
    ctx = ix.read_contexts(raw)
    hidden = [(m.start(), m.end()) for m in _IX_HEADER_RE.finditer(raw)]
    values: dict[tuple[str, str], set[float]] = {}
    first: dict[tuple[str, str], ix.InlineFact] = {}
    for f in ix.read_facts(raw, OUTSTANDING_CONCEPTS | ISSUED_CONCEPTS, ctx):
        if f.context.instant != asof or f.value is None:
            continue
        if any(a <= f.offset < b for a, b in hidden):
            continue
        usable, member = _class_member(f.context)
        if not usable:
            continue
        kind = "outstanding" if f.concept in OUTSTANDING_CONCEPTS else "issued"
        k = (kind, ix.class_key(member))
        values.setdefault(k, set()).add(f.value)
        first.setdefault(k, f)
    conflicts = sorted({key for (_, key), vals in values.items() if len(vals) > 1})
    out: dict[str, InterimCount] = {}
    iss: dict[str, InterimCount] = {}
    for (kind, key), f in first.items():
        if key in conflicts:
            continue
        passage = _passage(raw, f, source_ref)
        if passage is None:
            continue
        member = next((m for _, m in f.context.members), None)
        count = InterimCount(key, member, float(f.value or 0.0), f.shown, passage)
        (out if kind == "outstanding" else iss)[key] = count
    return out, iss, tuple(conflicts)


def read_interim(raw: str, filing: TaggedSixK, source_ref: str) -> InterimReading | None:
    """The tagged counts of one 6-K document at its period end (the module docstring), or None when it tags no
    outstanding or issued count there. The period end is the document's own ``dei:DocumentPeriodEndDate``, else the
    submissions ``reportDate``."""
    ctx = ix.read_contexts(raw)
    period = ix.document_period_end(raw, ctx) or filing.report_date
    out, iss, conflicts = _statement_counts(raw, period, source_ref)
    if not out and not iss and not conflicts:
        return None
    flags = [INTERIM_6K]
    if any(k not in out for k in iss):
        flags.append(INTERIM_ISSUED_ONLY)
    if conflicts:
        flags.append(STATEMENT_COUNT_CONFLICT)
    if period > filing.filed:
        flags.append(INTERIM_AFTER_FILING)
    return InterimReading(
        filing=filing,
        source_ref=source_ref,
        period_end=period,
        outstanding=tuple(out.values()),
        issued=tuple(iss.values()),
        flags=tuple(flags),
    )


# ---------------------------------------------------------------------------------------------------------------
# fetching
# ---------------------------------------------------------------------------------------------------------------


def _archives(cik: int, accession: str) -> str:
    return f"{get_settings().sec_archives_base}/{int(cik)}/{accession.replace('-', '')}"


def fetch_interim(
    client: EdgarClient,
    cik: int,
    filing: TaggedSixK,
    cfg: ExtractorConfig = DEFAULT_EXTRACTOR_CONFIG,
) -> tuple[InterimReading | None, str]:
    """(reading, why) for one tagged 6-K: the index headers, then each candidate document (``document_candidates``)
    up to ``cfg.interim_scan_max``, cache-first, the first that tags a count. ``why`` names the outcome:
    ``read``, ``no-document`` (the header lists no HTML document) or ``no-share-count`` (none of the documents
    fetched tags one)."""
    base = _archives(cik, filing.accession)
    headers_name = f"{filing.accession}-index-headers.html"
    header = client.get_text(f"{base}/{headers_name}", f"forms/{filing.accession}/{headers_name}")
    docs = document_candidates(header, filing.primary_doc)
    if not docs:
        return None, "no-document"
    for doc in docs[: cfg.interim_scan_max]:
        url = f"{base}/{doc}"
        raw = client.get_text(url, f"forms/{filing.accession}/{doc}")
        if "nonfraction" not in raw.lower():
            continue
        reading = read_interim(raw, filing, url)
        if reading is not None:
            return reading, "read"
    return None, "no-share-count"


__all__ = [
    "INTERIM_6K",
    "INTERIM_AFTER_FILING",
    "INTERIM_ISSUED_ONLY",
    "INTERIM_SOURCE",
    "STATEMENT_COUNT_CONFLICT",
    "InterimCount",
    "InterimReading",
    "TaggedSixK",
    "document_candidates",
    "fetch_interim",
    "newest_tagged_6k",
    "read_interim",
    "tagged_6ks",
]
