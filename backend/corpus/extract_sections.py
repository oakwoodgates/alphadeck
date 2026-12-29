"""Deterministic SEC filing business-section & segment extractor (`backend/corpus/`).

Pure, zero-LLM extraction over EDGAR filing text (reusing ``clean_filing_text`` and
``ingest.edgar.extract._segment_passages``) so every active US issuer's core business
description (10-K Item 1, 20-F Item 4, 40-F Business Overview, S-1/F-1 Business /
Prospectus Summary) and segment revenue footnote can be indexed in Postgres.

Honest absence: when an issuer has no qualifying filing, ``extract_profile_for_cik``
returns ``extract_status='no_filing'``; when a filing exists but no business section
is locatable, it returns ``extract_status='section_not_found'``. Never fabricates.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from domain.settings import get_settings
from ingest.edgar.acceptance import parse_filing_date, resolve_public_acceptance
from ingest.edgar.client import EdgarClient
from ingest.edgar.converts import clean_filing_text
from ingest.edgar.extract import _segment_passages
from ingest.edgar.submissions import fetch_submissions, filings_of, parse_acceptance
from skips.dates import filed_or_report
from skips.tally import SkipReporter

# Hard character ceiling for one extracted business section (~10k tokens).
MAX_SECTION_CHARS = 40_000

# Minimum prose length required between a start heading and the next section heading
# to treat a candidate as real body text rather than a Table-of-Contents row.
_MIN_SECTION_CHARS = 200
_MIN_SECTION_WORDS = 30

# Segment footnote retrieval parameters (aligned with ingest.edgar.extract._PURITY_WINDOW).
_SEGMENT_ANCHORS = [
    "reportable segment",
    "operating segment",
    "segment information",
    "disaggregation of revenue",
    "segment",
    "revenue by",
]
_SEGMENT_WINDOW = 1500
_SEGMENT_KEEP = 3

# Forms eligible for business-profile extraction.
ANNUAL_FORMS: tuple[str, ...] = ("10-K", "20-F", "40-F")
IPO_FORMS: tuple[str, ...] = ("S-1", "F-1")
CORPUS_FORMS: frozenset[str] = frozenset(ANNUAL_FORMS + IPO_FORMS)

# Words that immediately precede an inline cross-reference ("see Item 1A. Risk Factors",
# "discussed in Item 1. Business") so cross-references neither start nor prematurely end a section.
_CROSS_REF_PREFIX = re.compile(
    r"(?:\b(?:see|in|under|to|of|per|refer\s+to|referred\s+to\s+in|described\s+in|"
    r"discussed\s+in|identified\s+in|contained\s+in|included\s+in|set\s+forth\s+in|"
    r"disclosed\s+in|detailed\s+in|below\s+in|above\s+in|as\s+part\s+of|within|for)\s+"
    r"(?:part\s+[ivx]+[,\s]+)?)$",
    re.IGNORECASE,
)

# 10-K headings.
_10K_ITEM1_START = re.compile(
    r"\bITEM\s+1\b\s*[.:\-–—]?\s*(?:BUSINESS\b|DESCRIPTION\s+OF\s+BUSINESS\b)",
    re.IGNORECASE,
)
_10K_ITEM1_END = re.compile(
    r"\bITEM\s+(?:1A\b\s*[.:\-–—]?\s*(?:RISK\s+FACTORS\b)?|"
    r"1B\b\s*[.:\-–—]?\s*(?:UNRESOLVED\s+STAFF\s+COMMENTS\b)?|"
    r"1C\b\s*[.:\-–—]?\s*(?:CYBERSECURITY\b)?|"
    r"2\b\s*[.:\-–—]?\s*PROPERTIES\b)",
    re.IGNORECASE,
)

# 20-F / 40-F headings.
_20F_ITEM4_START = re.compile(
    r"\bITEM\s+4\b\s*[.:\-–—]?\s*INFORMATION\s+ON\s+THE\s+COMPANY\b",
    re.IGNORECASE,
)
_40F_BUSINESS_START = re.compile(
    r"\b(?:GENERAL\s+DEVELOPMENT\s+OF\s+THE\s+BUSINESS|"
    r"DESCRIPTION\s+OF\s+THE\s+BUSINESS|"
    r"BUSINESS\s+OVERVIEW|"
    r"OVERVIEW\s+OF\s+THE\s+BUSINESS)\b",
    re.IGNORECASE,
)
_ANNUAL_FOREIGN_END = re.compile(
    r"\b(?:ITEM\s+4A\b\s*[.:\-–—]?\s*(?:UNRESOLVED\s+STAFF\s+COMMENTS\b)?|"
    r"ITEM\s+5\b\s*[.:\-–—]?\s*(?:OPERATING\s+AND\s+FINANCIAL\s+REVIEW\b)?|"
    r"RISK\s+FACTORS\b|"
    r"DIVIDENDS\s+AND\s+DISTRIBUTIONS\b|"
    r"DESCRIPTION\s+OF\s+CAPITAL\s+STRUCTURE\b)",
    re.IGNORECASE,
)

# S-1 / F-1 headings.
_S1_BUSINESS_START = re.compile(
    r"(?:^|(?<=[.:\s]))(?:OUR\s+BUSINESS|BUSINESS\s+OVERVIEW|BUSINESS)\b(?=\s+(?:Overview|General|We\s|Our\s|The\s+Company|Introduction|[A-Z][a-z]+))",
    re.IGNORECASE,
)
_S1_SUMMARY_START = re.compile(
    r"\bPROSPECTUS\s+SUMMARY\b",
    re.IGNORECASE,
)
_S1_END = re.compile(
    r"\b(?:RISK\s+FACTORS|"
    r"MANAGEMENT['\u2019]?S\s+DISCUSSION\s+AND\s+ANALYSIS|"
    r"USE\s+OF\s+PROCEEDS|"
    r"DIVIDEND\s+POLICY|"
    r"CAPITALIZATION|"
    r"DILUTION|"
    r"SELECTED\s+(?:CONSOLIDATED\s+)?FINANCIAL\s+DATA|"
    r"EXECUTIVE\s+COMPENSATION|"
    r"PRINCIPAL\s+(?:AND\s+SELLING\s+)?STOCKHOLDERS)\b",
    re.IGNORECASE,
)

# Detect a Table-of-Contents row immediately after a heading: e.g. ".... 4 Item 1A" or "12 Item 1A".
_TOC_TAIL = re.compile(r"^\s*(?:\.{2,}\s*)?(?:page\s+)?\d{1,4}\s*$", re.IGNORECASE)

# Sentence boundary for clean capping and chunking.
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(])")


@dataclass(frozen=True)
class ExtractedBusinessProfile:
    """One company's deterministically extracted SEC business profile and chunks."""

    cik: str
    form: str | None
    filing_accession: str | None
    filing_date: date | None
    accepted_at: datetime | None
    source_url: str | None
    item1_text: str | None
    segment_text: str | None
    chunks: tuple[tuple[str, int, str], ...]  # (section, chunk_idx, chunk_text)
    extract_status: str  # "ok" | "no_filing" | "section_not_found"


def _is_cross_reference(text: str, pos: int) -> bool:
    """True when ``pos`` is immediately preceded by an inline cross-reference cue ('see Item 1A')."""
    prefix = text[max(0, pos - 40) : pos]
    return _CROSS_REF_PREFIX.search(prefix) is not None


def _looks_like_toc_span(span: str) -> bool:
    """True when a candidate span between two headings looks like a Table of Contents snippet."""
    stripped = span.strip()
    if len(stripped) < _MIN_SECTION_CHARS:
        return True
    if _TOC_TAIL.match(stripped):
        return True
    words = stripped.split()
    if len(words) < _MIN_SECTION_WORDS:
        return True
    # Dense "Item X ... page_num" pattern indicates a TOC block spanning multiple items.
    toc_hits = len(re.findall(r"\bItem\s+\d+[A-Z]?\b", stripped[:1200], re.IGNORECASE))
    if toc_hits >= 5 and len(stripped) < 1200:
        return True
    return False


def _cap_cleanly(text: str, max_chars: int = MAX_SECTION_CHARS) -> str:
    """Trim ``text`` to at most ``max_chars`` on a sentence or word boundary."""
    s = text.strip()
    if len(s) <= max_chars:
        return s
    window = s[:max_chars]
    # Prefer cutting at the last sentence boundary in the final 20% of the window.
    floor = int(max_chars * 0.8)
    last_sent = None
    for m in _SENTENCE_END.finditer(window):
        if m.start() >= floor:
            last_sent = m.start()
    if last_sent is not None:
        return window[:last_sent].strip()
    # Fall back to last whitespace boundary.
    ws = window.rfind(" ")
    if ws >= floor:
        return window[:ws].strip()
    return window.strip()


def _extract_between(
    text: str,
    start_re: re.Pattern[str],
    end_re: re.Pattern[str],
    *,
    max_chars: int = MAX_SECTION_CHARS,
) -> str | None:
    """Locate the first substantial (non-TOC, non-cross-reference) body section between
    ``start_re`` and ``end_re``. Pure and deterministic."""
    if not text or len(text) < _MIN_SECTION_CHARS:
        return None

    best_fallback: str | None = None
    for start_match in start_re.finditer(text):
        start_pos = start_match.start()
        if _is_cross_reference(text, start_pos):
            continue  # quiet: a mention of the section inside a sentence, not its heading

        search_from = start_match.end()
        end_pos: int | None = None
        for end_match in end_re.finditer(text, search_from):
            if _is_cross_reference(text, end_match.start()):
                continue  # quiet: a mention of the next section, not where this one ends
            # If the very first next heading is only a handful of characters away,
            # this start heading is almost certainly a Table-of-Contents line.
            end_pos = end_match.start()
            break

        if end_pos is None:
            candidate = text[start_pos : start_pos + max_chars]
        else:
            candidate = text[start_pos:end_pos]

        if _looks_like_toc_span(candidate):
            continue  # quiet: a table-of-contents line; the search goes on to the body heading

        # Strong match: bounded cleanly by an end heading (or substantial prose to EOF).
        capped = _cap_cleanly(candidate, max_chars=max_chars)
        if end_pos is not None:
            return capped
        if best_fallback is None or len(capped) > len(best_fallback):
            best_fallback = capped

    return best_fallback


def extract_item1_10k(text: str) -> str | None:
    """Extract Item 1 (Business) from cleaned 10-K text, stopping cleanly before Item 1A / 1B / 1C / 2.

    Skips Table-of-Contents matches and inline cross-references; caps at ~40,000 chars.
    Returns ``None`` when no substantial Item 1 business section is found.
    """
    return _extract_between(text, _10K_ITEM1_START, _10K_ITEM1_END, max_chars=MAX_SECTION_CHARS)


def extract_item4_annual(text: str) -> str | None:
    """Extract Item 4 (Information on the Company) from a 20-F or Business Overview from a 40-F/AIF.

    Stops cleanly before Item 4A / Item 5 (20-F) or Risk Factors / Capital Structure (40-F).
    Skips Table-of-Contents matches; caps at ~40,000 chars.
    """
    hit = _extract_between(text, _20F_ITEM4_START, _ANNUAL_FOREIGN_END, max_chars=MAX_SECTION_CHARS)
    if hit is not None:
        return hit
    return _extract_between(
        text, _40F_BUSINESS_START, _ANNUAL_FOREIGN_END, max_chars=MAX_SECTION_CHARS
    )


def extract_s1_business(text: str) -> str | None:
    """Extract the Business or Prospectus Summary section from an S-1 / F-1 registration statement.

    Prefers the dedicated Business section when substantial; falls back to Prospectus Summary.
    Stops before Risk Factors / MD&A / Use of Proceeds; caps at ~40,000 chars.
    """
    hit = _extract_between(text, _S1_BUSINESS_START, _S1_END, max_chars=MAX_SECTION_CHARS)
    if hit is not None:
        return hit
    return _extract_between(text, _S1_SUMMARY_START, _S1_END, max_chars=MAX_SECTION_CHARS)


def extract_segment_text(text: str, source_ref: str) -> str | None:
    """Extract the highest-signal segment revenue footnote windows via ``ingest.edgar.extract._segment_passages``.

    Returns the located passage excerpts joined cleanly, or ``None`` when no segment anchors match.
    """
    if not text or not text.strip():
        return None
    passages = _segment_passages(
        text,
        source_ref,
        _SEGMENT_ANCHORS,
        _SEGMENT_WINDOW,
        keep=_SEGMENT_KEEP,
    )
    if not passages:
        return None
    joined = "\n\n".join(p.excerpt.strip() for p in passages if p.excerpt.strip())
    return joined or None


def _snap_end(text: str, start: int, target_end: int) -> int:
    """Find a clean paragraph, sentence, or word break at or before ``target_end``."""
    if target_end >= len(text):
        return len(text)
    floor = start + max(1, int((target_end - start) * 0.6))
    window = text[start:target_end]

    # 1. Paragraph break.
    para = window.rfind("\n\n")
    if para != -1 and start + para >= floor:
        return start + para

    # 2. Sentence break.
    last_sent = None
    for m in _SENTENCE_END.finditer(window):
        if start + m.start() >= floor:
            last_sent = start + m.start()
    if last_sent is not None:
        return last_sent

    # 3. Whitespace break.
    ws = window.rfind(" ")
    if ws != -1 and start + ws >= floor:
        return start + ws

    return target_end


def _snap_start(text: str, raw_start: int, limit_end: int) -> int:
    """Advance ``raw_start`` slightly to the next sentence or word start so overlaps read cleanly."""
    if raw_start <= 0:
        return 0
    window = text[raw_start : min(len(text), raw_start + 240, limit_end)]
    m = _SENTENCE_END.search(window)
    if m is not None:
        return raw_start + m.end()
    ws = window.find(" ")
    if ws != -1 and raw_start + ws + 1 < limit_end:
        return raw_start + ws + 1
    return raw_start


def chunk_section(
    text: str,
    *,
    section: str,
    max_chars: int = 3200,
    overlap_chars: int = 400,
    max_chunks: int = 6,
) -> list[tuple[int, str]]:
    """Split a cleaned section into overlapping, sentence/paragraph-aware chunks.

    Returns ``[(chunk_idx, chunk_text), ...]`` (0-based), capped at ``max_chunks`` so
    multi-segment companies' smaller divisions are indexed cleanly without dilution.
    """
    _ = section  # retained in signature for caller clarity and future per-section tuning
    cleaned = text.strip()
    if not cleaned or max_chars <= 0 or max_chunks <= 0:
        return []
    if len(cleaned) <= max_chars:
        return [(0, cleaned)]

    eff_overlap = max(0, min(overlap_chars, max_chars // 2))
    chunks: list[tuple[int, str]] = []
    pos = 0
    n = len(cleaned)

    while pos < n and len(chunks) < max_chunks:
        end = _snap_end(cleaned, pos, pos + max_chars)
        chunk = cleaned[pos:end].strip()
        if chunk:
            chunks.append((len(chunks), chunk))
        if end >= n:
            break
        raw_next = max(pos + 1, end - eff_overlap)
        next_pos = _snap_start(cleaned, raw_next, end)
        # Always guarantee strictly forward progress.
        pos = next_pos if next_pos > pos else end

    return chunks


def _doc_url(cik: int, accession: str, primary_doc: str) -> str:
    doc = primary_doc.rsplit("/", 1)[-1]
    return f"{get_settings().sec_archives_base}/{cik}/{accession.replace('-', '')}/{doc}"


def _filed(form: str, row: dict[str, str], skips: SkipReporter | None) -> date | None:
    return filed_or_report(
        row.get("filed"), skips, accession=row.get("accession"), form=form, parse=parse_filing_date
    )


def _pick_best_filing(
    submissions: dict[str, Any], skips: SkipReporter | None = None
) -> tuple[str, dict[str, str]] | None:
    """Choose the best filing for a company's business profile.

    Newest filing wins, preferring annual reports (``10-K``, ``20-F``, ``40-F``) over older
    ``S-1`` / ``F-1`` filings (and over recent resale ``S-1`` filings when a current annual
    report exists within 365 days). Brand-new IPOs with no annual filing select ``S-1``/``F-1``.
    A filing passed over for an unreadable date goes to ``skips``.
    """
    best_annual: tuple[date, int, str, dict[str, str]] | None = None
    for priority, form in enumerate(ANNUAL_FORMS):
        for row in filings_of(submissions, form):
            if not row.get("primary_doc"):
                continue  # quiet: the filing lists no main document to read
            filed = _filed(form, row, skips)
            if filed is None:
                continue  # quiet: ``filed_or_report`` put it on the caller's tally
            key = (filed, -priority)
            if best_annual is None or key > (best_annual[0], best_annual[1]):
                best_annual = (filed, -priority, form, row)
            break  # filings_of is already newest-first

    best_ipo: tuple[date, int, str, dict[str, str]] | None = None
    for priority, form in enumerate(IPO_FORMS):
        for row in filings_of(submissions, form):
            if not row.get("primary_doc"):
                continue  # quiet: the filing lists no main document to read
            filed = _filed(form, row, skips)
            if filed is None:
                continue  # quiet: ``filed_or_report`` put it on the caller's tally
            key = (filed, -priority)
            if best_ipo is None or key > (best_ipo[0], best_ipo[1]):
                best_ipo = (filed, -priority, form, row)
            break

    if best_annual is None and best_ipo is None:
        return None
    if best_annual is None:
        assert best_ipo is not None
        return best_ipo[2], best_ipo[3]
    if best_ipo is None:
        return best_annual[2], best_annual[3]

    # Prefer the annual filing over an older/same-day S-1/F-1, and also over a secondary/resale
    # S-1 filed within a year of a current annual report. Only pick S-1/F-1 if the annual report
    # is strictly more than 365 days older (e.g. a re-IPO / shell transformation).
    if (best_ipo[0] - best_annual[0]).days > 365:
        return best_ipo[2], best_ipo[3]
    return best_annual[2], best_annual[3]


def _extract_business_for_form(form: str, cleaned_text: str) -> str | None:
    if form == "10-K":
        return extract_item1_10k(cleaned_text)
    if form in ("20-F", "40-F"):
        return extract_item4_annual(cleaned_text)
    if form in ("S-1", "F-1"):
        return extract_s1_business(cleaned_text)
    return None


def extract_profile_for_cik(
    client: EdgarClient, cik: str | int, *, skips: SkipReporter | None = None
) -> ExtractedBusinessProfile:
    """Fetch submissions + primary filing via ``client`` and extract the company's business profile.

    Uses immutable ``forms/<accession>/<doc>`` cache keys. Never fabricates: returns
    ``extract_status='no_filing'`` when no qualifying filing exists and
    ``extract_status='section_not_found'`` when the filing carries no locatable business section.
    """
    cik_int = int(cik)
    cik10 = f"{cik_int:010d}"
    submissions = fetch_submissions(client, cik_int)
    picked = _pick_best_filing(submissions, skips)
    if picked is None:
        return ExtractedBusinessProfile(
            cik=cik10,
            form=None,
            filing_accession=None,
            filing_date=None,
            accepted_at=None,
            source_url=None,
            item1_text=None,
            segment_text=None,
            chunks=(),
            extract_status="no_filing",
        )

    form, row = picked
    accession = row["accession"]
    primary_doc = row["primary_doc"]
    doc_name = primary_doc.rsplit("/", 1)[-1]
    source_url = _doc_url(cik_int, accession, primary_doc)
    filing_date = parse_filing_date(row.get("filed"))
    accepted = resolve_public_acceptance(row.get("accepted"), row.get("filed")).at
    if accepted is None and filing_date is None:
        accepted = parse_acceptance(row.get("accepted"))

    raw = client.get_text(source_url, f"forms/{accession}/{doc_name}")
    cleaned = clean_filing_text(raw)

    item1_text = _extract_business_for_form(form, cleaned)
    segment_text = extract_segment_text(cleaned, source_url)

    chunk_rows: list[tuple[str, int, str]] = []
    if item1_text:
        for idx, chunk_text in chunk_section(item1_text, section="item1"):
            chunk_rows.append(("item1", idx, chunk_text))
    if segment_text:
        for idx, chunk_text in chunk_section(segment_text, section="segment", max_chunks=2):
            chunk_rows.append(("segment", idx, chunk_text))

    status = "ok" if item1_text else "section_not_found"
    return ExtractedBusinessProfile(
        cik=cik10,
        form=form,
        filing_accession=accession,
        filing_date=filing_date,
        accepted_at=accepted,
        source_url=source_url,
        item1_text=item1_text,
        segment_text=segment_text,
        chunks=tuple(chunk_rows),
        extract_status=status,
    )


__all__ = [
    "ANNUAL_FORMS",
    "CORPUS_FORMS",
    "IPO_FORMS",
    "MAX_SECTION_CHARS",
    "ExtractedBusinessProfile",
    "chunk_section",
    "extract_item1_10k",
    "extract_item4_annual",
    "extract_profile_for_cik",
    "extract_s1_business",
    "extract_segment_text",
]
