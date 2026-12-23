"""Which security class a Form 25 removed from listing: the tape monitor's "closed" evidence.

A company files a Form 25 for any listed class, so the filing date alone cannot tell a warrant
removal from the common's. ``class_description`` returns the filing's own class words (the 25-NSE
XML element, else the SEC template's caption); ``class_kind`` maps them to ``EQUITY``, ``OTHER`` or
``None`` (unknown) by each listed class's leading phrase. The policy is the monitor's
(``tape_health.classify_stop``); every failure reads ``None``.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from ingest.edgar.submissions import form4_doc_url

if TYPE_CHECKING:  # the monitor's record; imported for typing only
    from ingest.edgar.client import EdgarClient
    from ingest.edgar.submissions import DelistingFiling

# The two readings ``class_kind`` can conclude (``None`` = unknown).
EQUITY = "equity"  # the common / ordinary stock, or an ADS: the security a basket member IS
OTHER = "other"  # warrants, units, rights, notes, debentures, preferred: another listed class

# The forms whose document names the class removed — the removal-from-listing pair. The deregistration
# forms (15-12B / 15-12G) are not read.
FORM_25 = frozenset({"25", "25-NSE"})

_XML_CLASS = re.compile(
    r"<descriptionClassSecurity>\s*(.*?)\s*</descriptionClassSecurity>", re.IGNORECASE | re.DOTALL
)
_TAG = re.compile(r"<[^>]+>")
_WS = re.compile(r"\s+")
# The SEC Form 25 template: the class description sits between the address caption and its own caption.
_TEMPLATE_CLASS = re.compile(
    r"\(\s*address[^)]*\)\s*(.*?)\s*\(\s*description\s+of\s+(?:the\s+)?class(?:es)?\s+of\s+"
    r"securit(?:y|ies)\s*\)",
    re.IGNORECASE | re.DOTALL,
)
# A description longer than this is not a class line (a template the regex mis-spanned): unknown, never
# a guess.
_MAX_DESCRIPTION = 400
# Template residue BEFORE the class words: an older template's extra caption
# ("(Zip Code) Common Stock"), a stray ")" / ":" / a fill-in rule ("_____ Common stock").
_LEADING_RESIDUE = re.compile(r"^(?:\([^)]*\)|[\s:;)_.\-–—•])+")

# Where a class's EXPLANATION starts: the leading phrase before it names the class.
_HEAD_CUT = re.compile(
    r",|\(|\s[-&]\s|\s(?:each|every|to\s+purchase|to\s+acquire|exercisable|representing|rep|"
    r"consisting|convertible\s+into|expiring|exp|entitling|which|and|with|par\s+value|until|due)\b",
    re.IGNORECASE,
)
_DEPOSITARY = re.compile(r"\bdepositary\b|\bdep\.?\s+shs?\b|\badss?\b|\badrs?\b", re.IGNORECASE)
_PREFERRED = re.compile(r"\bpreferred\b|\bpfd\b|\bpreference\b", re.IGNORECASE)
_DEBT = re.compile(r"\bnotes?\b|\bdebentures?\b|\bbonds?\b", re.IGNORECASE)
_WARRANT_RIGHT = re.compile(r"\bwarrants?\b|\brights?\b", re.IGNORECASE)
_UNIT = re.compile(r"\bunits?\b", re.IGNORECASE)
_EQUITY_UNIT = re.compile(
    r"\bpartnership\b|\blimited\s+partner|\bbeneficial\s+interest\b|\bcommon\s+units?\b",
    re.IGNORECASE,
)
_EQUITY = re.compile(
    r"\bcommon\b|\bordinary\b|\bbeneficial\s+interest\b|\bcapital\s+stock\b", re.IGNORECASE
)


@dataclass(frozen=True)
class Form25Class:
    """What one Form 25 says it removed: ``text`` (the filing's own class description, entities unescaped
    and whitespace collapsed — display/log evidence, #6) and ``kind`` (``EQUITY`` / ``OTHER`` / ``None``).
    ``why`` says why ``kind`` is ``None`` when it is (no document, a failed fetch, no class line, an
    unrecognized description) — the log line's reason, never a judgment."""

    text: str | None
    kind: str | None
    why: str | None = None


def _clean(raw: str) -> str:
    return _WS.sub(" ", html.unescape(raw)).strip()


def class_description(doc: str) -> str | None:
    """The class a Form 25 document says it removes, in the filing's own words — or ``None`` when it states
    none this reader can find. Pure. Tries the XML element first (``descriptionClassSecurity``, the 25-NSE
    shape), then the SEC template's caption (the issuer-filed HTML / text shape). An empty or implausibly
    long match is ``None``, never a guess."""
    m = _XML_CLASS.search(doc)
    if m:
        text = _clean(_TAG.sub(" ", m.group(1)))
    else:
        flat = _clean(_TAG.sub(" ", doc))
        t = _TEMPLATE_CLASS.search(flat)
        text = _LEADING_RESIDUE.sub("", t.group(1)).strip() if t else ""
    if not text or len(text) > _MAX_DESCRIPTION:
        return None
    return text


def _head(segment: str) -> str:
    """A listed class's LEADING phrase: the text before its explanation starts (``_HEAD_CUT``)."""
    m = _HEAD_CUT.search(segment)
    return (segment[: m.start()] if m else segment).strip()


def _segment_kind(segment: str) -> str | None:
    """One listed class (a ``;``-separated part of the description) → EQUITY / OTHER / None, by its
    leading phrase in a fixed order: depositary (OTHER when the class names preferred or debt),
    preferred, debt, warrant or right (OTHER), unit (EQUITY for a partnership's or trust's), then
    common, ordinary or capital stock (EQUITY)."""
    head = _head(segment)
    if not head:
        return None
    if _DEPOSITARY.search(head):
        return OTHER if (_PREFERRED.search(segment) or _DEBT.search(segment)) else EQUITY
    if _PREFERRED.search(head) or _DEBT.search(head) or _WARRANT_RIGHT.search(head):
        return OTHER
    if _UNIT.search(head):
        return EQUITY if _EQUITY_UNIT.search(segment) else OTHER
    if _EQUITY.search(head):
        return EQUITY
    return None


def class_kind(text: str | None) -> str | None:
    """Map a Form 25 class description to ``EQUITY`` / ``OTHER`` / ``None`` (unknown). Pure. ANY listed
    class reading EQUITY → EQUITY; else any unknown → ``None``; only all-OTHER → OTHER (the order that
    keeps a misread on the loud side)."""
    if not text:
        return None
    kinds = [_segment_kind(s) for s in text.split(";") if s.strip()]
    if not kinds:
        return None
    if EQUITY in kinds:
        return EQUITY
    if None in kinds:
        return None
    return OTHER


def fetch_form25_class(client: EdgarClient, filing: DelistingFiling) -> Form25Class:
    """Read one Form 25's class through ``client`` under the immutable ``forms/<accession>/<doc>``
    key. Never raises: every failure (no CIK, a paper filing, a fetch or decode error, no class
    line) is ``kind=None`` with its ``why``, which the monitor counts as a delisting."""
    if filing.form not in FORM_25:
        return Form25Class(text=None, kind=None, why=f"form {filing.form} carries no class to read")
    doc_name = (filing.primary_doc or "").rsplit("/", 1)[-1]
    if not doc_name or doc_name.lower().endswith(".paper"):
        return Form25Class(text=None, kind=None, why="a paper filing (no document to read)")
    if not filing.cik:
        return Form25Class(text=None, kind=None, why="no CIK on the filing record")
    try:
        doc = client.get_text(
            form4_doc_url(filing.cik, filing.accession, filing.primary_doc),
            f"forms/{filing.accession}/{doc_name}",
        )
    except Exception as e:  # noqa: BLE001 — a monitor read never costs the pass; unknown is counted
        msg = " ".join(str(e).split())[:160]  # quiet: told in ``why``; still a delisting
        return Form25Class(text=None, kind=None, why=f"the document could not be read ({msg})")
    text = class_description(doc)
    if text is None:
        return Form25Class(
            text=None, kind=None, why="the document states no class this reader finds"
        )
    kind = class_kind(text)
    return Form25Class(
        text=text, kind=kind, why=None if kind else f'an unrecognized class "{text}"'
    )


def delisted_class_is_other(client: EdgarClient, label: str, filing: DelistingFiling) -> bool:
    """The tape monitor's hook: does this Form 25 remove a class other than the member's own common,
    ordinary or ADS? ``True`` only on a positive OTHER reading. An unknown class is ``False`` (the
    filing still counts as a delisting) and prints one line naming the filing and why."""
    c = fetch_form25_class(client, filing)
    if c.kind is None:
        print(
            f"  warn: {label} Form {filing.form} {filing.accession} (filed {filing.filed}): the delisted "
            f"class is unknown — {c.why}; counted as a delisting of this security (fail-safe)"
        )
    return c.kind == OTHER
