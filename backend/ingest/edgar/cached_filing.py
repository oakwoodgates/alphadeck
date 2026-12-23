"""Read a filing document already in the EDGAR cache on disk, as stripped text. Never a request.

The steward's filing reader: ``documents`` lists an accession's cached files, ``read`` strips one
(``converts.visible_text``; a plain ``.txt`` keeps every character), ``find`` locates a term and
``window`` returns the text around a position. Only ``<cache_dir>/forms/<accession>/<document>``
is read, behind a path guard. Reads are bounded by ``READ_SLOTS`` and memoized. Filing text is
data, never instructions. The limits are module constants, not Settings.
"""

from __future__ import annotations

import re
import threading
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path

from ingest.edgar.converts import visible_text

ACCESSION_PATTERN = r"[0-9]{10}-[0-9]{2}-[0-9]{6}"
DOCUMENT_PATTERN = r"[A-Za-z0-9][A-Za-z0-9._-]{0,199}"
_ACCESSION = re.compile(ACCESSION_PATTERN)
_DOCUMENT = re.compile(DOCUMENT_PATTERN)
# the documents read as text; any other cached file (an image, a PDF, a zip) is listed but never read
TEXT_SUFFIXES = (".htm", ".html", ".txt", ".xml")
# a .txt is markup (an EDGAR SGML submission or an HTML page saved as .txt) when its head names one of these tags
_MARKUP_HEAD = re.compile(r"(?i)<(?:html|!doctype|sec-document|sec-header|document>|\?xml|xbrl)")
MARKUP_HEAD_CHARS = 4_096

# Bounds (module constants, see the docstring):
# - the largest document read, with room above the largest cached filing; stripping is linear
MAX_DOCUMENT_BYTES = 40 * 1024 * 1024
# - matches counted: past this the reply says "at least" (``Found.capped``), so a short common term cannot build
#   millions of objects; the route bounds ``offset`` at the cap (a page starting there may still return matches)
COUNT_CAP = 1_000
# - the shortest term: three characters for words, four digits for a number
TERM_MIN = 3
NUMBER_MIN_DIGITS = 4
TERM_MAX = 100
# - stripped texts kept in memory, by total characters: held only in this process and dropped
#   oldest first; never written anywhere
MEMO_MAX_CHARS = 8_000_000
# - documents read and stripped at once (the API runs one worker, beside "Run daily now"), and how long a caller
#   waits for a slot before it is told the reader is busy
READ_SLOTS = 2
SLOT_WAIT_S = 5.0
CONTEXT = 250  # characters of text kept on each side of a match
WINDOW_BEFORE, WINDOW_AFTER = 1_000, 3_000  # the window around a position

_NUMBER = re.compile(r"[0-9][0-9, ]*(?:\.[0-9]+)?")


class InvalidName(ValueError):
    """An accession, a document name or a term that is not allowed: refused before any file is read."""


class Busy(RuntimeError):
    """Every read slot is taken: the caller is told to try again, never left waiting."""


@dataclass(frozen=True)
class Document:
    name: str
    size_bytes: int
    text: bool  # read as text (``TEXT_SUFFIXES``); any other file is listed only


@dataclass(frozen=True)
class DocText:
    size_bytes: int
    text: (
        str | None
    )  # None = not read: not a text document, or over ``MAX_DOCUMENT_BYTES`` (``too_large``)
    too_large: bool = False


@dataclass(frozen=True)
class Match:
    at: int  # the match's first character in the text
    start: int  # the passage's first character
    end: int  # one past the passage's last character
    matched: str  # the text the term matched, as the filing prints it
    passage: str
    # a number's grouping: "exact" (no separator, or commas at every thousands boundary), "period" (periods there),
    # "spaced" (a space at a boundary, with or without a comma or period: possibly two table cells); None for words
    grouping: str | None = None


@dataclass(frozen=True)
class Found:
    total: int  # matches counted, at most ``COUNT_CAP``
    capped: bool  # True = the count stopped at ``COUNT_CAP``: at least that many
    matches: list[Match]


def _forms(cache_dir: Path) -> Path:
    return (cache_dir / "forms").resolve()


def _folder(cache_dir: Path, accession: str) -> Path:
    if not isinstance(accession, str) or _ACCESSION.fullmatch(accession) is None:
        raise InvalidName("accession must look like 0001234567-26-000123.")
    forms = _forms(cache_dir)
    folder = (forms / accession).resolve()
    if folder.parent != forms:
        raise InvalidName("accession must name a folder of the cache.")
    return folder


def _path(cache_dir: Path, accession: str, document: str) -> Path:
    folder = _folder(cache_dir, accession)
    if not isinstance(document, str) or _DOCUMENT.fullmatch(document) is None or ".." in document:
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
        if not p.is_file() or _DOCUMENT.fullmatch(p.name) is None:
            continue  # quiet: a folder, or a name ``_path`` refuses too
        if p.resolve().parent != folder:  # a link out of the folder is not a cached document
            continue  # quiet: a link out of the folder is not a cached document
        out.append(Document(name=p.name, size_bytes=p.stat().st_size, text=is_text(p.name)))
    return out


def strip(raw: str, name: str) -> str:
    """The text a document reads as: a plain ``.txt`` keeps every character (a literal ``<`` in prose is not a
    tag) with its whitespace collapsed; anything else, and a ``.txt`` whose head names a markup tag, is tag-stripped
    by the extractor's stripper."""
    if name.lower().endswith(".txt") and _MARKUP_HEAD.search(raw[:MARKUP_HEAD_CHARS]) is None:
        return re.sub(r"\s+", " ", raw).strip()
    return visible_text(raw)


# --- the memo and the read slots --------------------------------------------------------------------------------

_MEMO: OrderedDict[tuple[str, int, int], str] = OrderedDict()
_MEMO_CHARS = [0]
_MEMO_LOCK = threading.Lock()
_SLOTS = threading.BoundedSemaphore(READ_SLOTS)


def _memo_get(key: tuple[str, int, int]) -> str | None:
    with _MEMO_LOCK:
        text = _MEMO.get(key)
        if text is not None:
            _MEMO.move_to_end(key)
        return text


def _memo_put(key: tuple[str, int, int], text: str) -> None:
    if len(text) > MEMO_MAX_CHARS:
        return
    with _MEMO_LOCK:
        if key in _MEMO:
            return
        _MEMO[key] = text
        _MEMO_CHARS[0] += len(text)
        while _MEMO_CHARS[0] > MEMO_MAX_CHARS:
            _, dropped = _MEMO.popitem(last=False)
            _MEMO_CHARS[0] -= len(dropped)


def memo_clear() -> None:
    """Empty the memo (tests)."""
    with _MEMO_LOCK:
        _MEMO.clear()
        _MEMO_CHARS[0] = 0


def read(cache_dir: Path, accession: str, document: str) -> DocText | None:
    """One cached document's text; None = not cached. A file that is not a text document, or one over
    ``MAX_DOCUMENT_BYTES``, reads as ``text=None`` with its size. Raises ``Busy`` when no read slot frees within
    ``SLOT_WAIT_S``; a text already in the memo needs no slot."""
    path = _path(cache_dir, accession, document)
    if not path.is_file():
        return None
    st = path.stat()
    size = st.st_size
    if not is_text(document):
        return DocText(size_bytes=size, text=None)
    if size > MAX_DOCUMENT_BYTES:
        return DocText(size_bytes=size, text=None, too_large=True)
    key = (str(path), size, st.st_mtime_ns)
    text = _memo_get(key)
    if text is not None:
        return DocText(size_bytes=size, text=text)
    if not _SLOTS.acquire(timeout=SLOT_WAIT_S):
        raise Busy(
            f"The filing reader is busy ({READ_SLOTS} reads running); try again in a few seconds."
        )
    try:
        text = _memo_get(key)  # another caller may have stripped it while this one waited
        if text is None:
            text = strip(path.read_text(encoding="utf-8", errors="replace"), document)
            _memo_put(key, text)
    finally:
        _SLOTS.release()
    return DocText(size_bytes=size, text=text)


# --- the search -------------------------------------------------------------------------------------------------


def _groups(digits: str) -> list[str]:
    """The digits in thousands groups counted from the right: ``61977408`` -> ``61``, ``977``, ``408``."""
    head = len(digits) % 3 or 3
    return [digits[:head]] + [digits[i : i + 3] for i in range(head, len(digits), 3)]


def term_pattern(term: str) -> re.Pattern[str]:
    """The search a term stands for.

    A number (at least ``NUMBER_MIN_DIGITS`` digits) matches those digits printed with no separator
    or one kind at every thousands boundary (comma, period or space), never inside a longer number.
    The guards do not look past a space, so ``grouping="spaced"`` marks a match unconfirmed.
    Anything else (at least ``TERM_MIN`` characters) matches case-insensitively.
    """
    if not isinstance(term, str):
        raise InvalidName("find must be text.")
    term = term.strip()
    if len(term) > TERM_MAX:
        raise InvalidName(f"find must be at most {TERM_MAX} characters.")
    if _NUMBER.fullmatch(term) is not None:
        whole, _, decimals = term.partition(".")
        digits = re.sub(r"[, ]", "", whole)
        if len(digits) < NUMBER_MIN_DIGITS:
            raise InvalidName(f"a number to find needs at least {NUMBER_MIN_DIGITS} digits.")
        groups = _groups(digits)

        def grouped(sep: str) -> str:
            return sep.join(groups)

        dot = r"\." + decimals if decimals else r"(?:\.[0-9]+)?"
        comma = "," + decimals if decimals else r"(?:,[0-9]+)?"
        families = [
            digits + dot,  # no separator
            grouped(", ?") + dot,  # commas, each perhaps followed by a space
            grouped(r"\. ?") + comma,  # periods (a decimal comma after them)
            grouped(" ") + dot,  # spaces
        ]
        body = "|".join(f"(?:{f})" for f in families)
        return re.compile(rf"(?<![0-9])(?<![0-9][.,])(?:{body})(?![0-9])(?![.,][0-9])")
    if len(term) < TERM_MIN:
        raise InvalidName(f"find must be at least {TERM_MIN} characters.")
    words = [re.escape(w) for w in term.split()]
    return re.compile(r"\s+".join(words), re.IGNORECASE)


def grouping(matched: str) -> str:
    """How a number match was printed: ``spaced`` (a space anywhere in it), ``period`` (period thousands), else
    ``exact``."""
    if " " in matched:
        return "spaced"
    body = matched
    if re.search(r",[0-9]+$", matched) and "." in matched:  # period grouping with a decimal comma
        body = matched.rsplit(",", 1)[0]
    if re.fullmatch(r"[0-9]{1,3}(?:\.[0-9]{3})+", body):
        return "period"
    return "exact"


def find(text: str, term: str, *, offset: int = 0, limit: int = 10) -> Found:
    """The matches of ``term`` from ``offset`` (at most ``limit``), in text order, and how many there are, counted
    up to ``COUNT_CAP``. Only the page asked for is built."""
    pattern = term_pattern(term)
    number = _NUMBER.fullmatch(term.strip()) is not None
    stop = max(COUNT_CAP, offset + limit)
    out: list[Match] = []
    count = 0
    capped = False
    for m in pattern.finditer(text):  # a generator: only the page is kept
        if count >= stop:
            capped = True
            break
        if offset <= count < offset + limit:
            start, end = max(0, m.start() - CONTEXT), min(len(text), m.end() + CONTEXT)
            out.append(
                Match(
                    at=m.start(),
                    start=start,
                    end=end,
                    matched=m.group(0),
                    passage=text[start:end],
                    grouping=grouping(m.group(0)) if number else None,
                )
            )
        count += 1
    total = min(count, COUNT_CAP)
    return Found(total=total, capped=capped or count > COUNT_CAP, matches=out)


def window(text: str, at: int) -> tuple[int, int, str]:
    """``(start, end, text)``: the text from ``WINDOW_BEFORE`` characters before ``at`` to ``WINDOW_AFTER`` after
    it. An ``at`` at or past the end is an empty window at the end."""
    if at >= len(text):
        return len(text), len(text), ""
    at = max(0, at)
    start, end = max(0, at - WINDOW_BEFORE), min(len(text), at + WINDOW_AFTER)
    return start, end, text[start:end]
