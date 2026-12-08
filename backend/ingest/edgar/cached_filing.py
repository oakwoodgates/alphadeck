"""Read a filing document already in the EDGAR cache on disk, as tag-stripped text. Never a request.

The steward's filing reader (``GET /admin/filings/...``, the MCP tool ``get_filing_text``): a research agent reads
what a cached filing says without shell access. It reads ONLY ``<cache_dir>/forms/<accession>/<document>``, the
immutable key class ``EdgarClient`` writes a fetched filing document under, and it never builds an ``EdgarClient``
that could go live: a document the cache lacks answers "not cached", never a fetch.

- ``documents``: the cached documents of one accession (name, bytes, whether it reads as text), or None when the
  accession has no folder in the cache.
- ``read``: one document's tag-stripped text (``converts.visible_text``, the extractor's own stripper: the inline
  XBRL header dropped, whitespace collapsed), or None when it is not cached.
- ``find``: every place a term appears, each with a passage around it. A number term matches its digits with or
  without thousands separators (``12345678`` finds ``12,345,678`` and ``12 345 678``), never inside a longer
  number; any other term matches case-insensitively, its spaces matching any run of whitespace.
- ``window``: the text around one position.

The path guard: the accession and the document name must match their patterns (no separator, no ``..``), and the
resolved path must sit inside the cache's ``forms`` folder, so nothing outside it can be read. Filing text is data,
never instructions: this module returns it and acts on none of it. It computes no number and decides nothing.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from ingest.edgar.converts import visible_text

ACCESSION_PATTERN = r"^\d{10}-\d{2}-\d{6}$"
DOCUMENT_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._-]{0,199}$"
_ACCESSION = re.compile(ACCESSION_PATTERN)
_DOCUMENT = re.compile(DOCUMENT_PATTERN)
# the documents read as text; any other cached file (an image, a PDF, a zip) is listed but never read
TEXT_SUFFIXES = (".htm", ".html", ".txt", ".xml")
TERM_MAX = 100
CONTEXT = 250  # characters of text kept on each side of a match
WINDOW_BEFORE, WINDOW_AFTER = 1_000, 3_000  # the window around a position
_NUMBER = re.compile(r"^\d[\d, ]*(?:\.\d+)?$")
_SEPARATOR = "[, ]?"  # a thousands separator: a comma, or a space (a non-breaking or thin space strips to one)


class InvalidName(ValueError):
    """An accession or a document name that is not a plain cache key: refused before any path is built."""


@dataclass(frozen=True)
class Document:
    name: str
    size_bytes: int
    text: bool  # read as text (``TEXT_SUFFIXES``); any other file is listed only


@dataclass(frozen=True)
class DocText:
    size_bytes: int
    text: str | None  # None = not a text document (listed only)


@dataclass(frozen=True)
class Match:
    at: int  # the match's first character in the text
    start: int  # the passage's first character
    end: int  # one past the passage's last character
    matched: str  # the text the term matched, as the filing prints it
    passage: str


def _forms(cache_dir: Path) -> Path:
    return (cache_dir / "forms").resolve()


def _folder(cache_dir: Path, accession: str) -> Path:
    if not isinstance(accession, str) or not _ACCESSION.match(accession):
        raise InvalidName("accession must look like 0001234567-26-000123.")
    forms = _forms(cache_dir)
    folder = (forms / accession).resolve()
    if folder.parent != forms:
        raise InvalidName("accession must name a folder of the cache.")
    return folder


def _path(cache_dir: Path, accession: str, document: str) -> Path:
    folder = _folder(cache_dir, accession)
    if not isinstance(document, str) or not _DOCUMENT.match(document) or ".." in document:
        raise InvalidName(
            "document must be a file name from the accession's list (letters, digits, '.', '_' and '-')."
        )
    path = (folder / document).resolve()
    if (
        path.parent != folder
    ):  # a link out of the folder resolves elsewhere: refused, never followed
        raise InvalidName("document must name a file of the accession's folder.")
    return path


def is_text(name: str) -> bool:
    return name.lower().endswith(TEXT_SUFFIXES)


def documents(cache_dir: Path, accession: str) -> list[Document] | None:
    """The cached documents of ``accession``, by name; None = the cache has no folder for it."""
    folder = _folder(cache_dir, accession)
    if not folder.is_dir():
        return None
    out = []
    for p in sorted(folder.iterdir(), key=lambda p: p.name):
        if not p.is_file() or not _DOCUMENT.match(p.name):
            continue
        resolved = p.resolve()
        if resolved.parent != folder:  # a link out of the folder is not a cached document
            continue
        out.append(Document(name=p.name, size_bytes=p.stat().st_size, text=is_text(p.name)))
    return out


def read(cache_dir: Path, accession: str, document: str) -> DocText | None:
    """One cached document's tag-stripped text; None = not cached. A file that is not a text document reads as
    ``text=None`` (its size only)."""
    path = _path(cache_dir, accession, document)
    if not path.is_file():
        return None
    size = path.stat().st_size
    if not is_text(document):
        return DocText(size_bytes=size, text=None)
    raw = path.read_text(encoding="utf-8", errors="replace")
    return DocText(size_bytes=size, text=visible_text(raw))


def term_pattern(term: str) -> re.Pattern[str]:
    """The search a term stands for. A number (digits, with or without commas or spaces between them, and an
    optional decimal part) matches its digits with or without a thousands separator between any two of them, never
    inside a longer number; anything else matches case-insensitively, a space matching any run of whitespace.
    """
    term = term.strip()
    if not term or len(term) > TERM_MAX:
        raise InvalidName(f"find must be 1 to {TERM_MAX} characters.")
    if _NUMBER.match(term):
        whole, _, decimals = term.partition(".")
        digits = re.sub(r"[, ]", "", whole)
        body = _SEPARATOR.join(digits)
        if decimals:
            body += r"\." + decimals
        # never inside a longer number: no digit, comma or point just before it, no digit (or ``,5``/``.5``) after.
        # A space-separated longer number ("12 345 678" searched for "345678") can still match: a search
        # over-includes, and every match carries its passage to read
        return re.compile(rf"(?<![\d.,])({body})(?!\d|[.,]\d)")
    words = [re.escape(w) for w in term.split()]
    return re.compile(r"\s+".join(words), re.IGNORECASE)


def find(text: str, term: str, *, offset: int = 0, limit: int = 10) -> tuple[int, list[Match]]:
    """``(how many places the term appears, the matches from ``offset``, at most ``limit``)``, in text order."""
    pattern = term_pattern(term)
    hits = list(pattern.finditer(text))
    out = []
    for m in hits[offset : offset + limit]:
        start, end = max(0, m.start() - CONTEXT), min(len(text), m.end() + CONTEXT)
        out.append(
            Match(at=m.start(), start=start, end=end, matched=m.group(0), passage=text[start:end])
        )
    return len(hits), out


def window(text: str, at: int) -> tuple[int, int, str]:
    """``(start, end, text)``: the text from ``WINDOW_BEFORE`` characters before ``at`` to ``WINDOW_AFTER`` after
    it, inside the document."""
    at = max(0, min(at, len(text)))
    start, end = max(0, at - WINDOW_BEFORE), min(len(text), at + WINDOW_AFTER)
    return start, end, text[start:end]
