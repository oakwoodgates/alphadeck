"""Which security a stored insider row trades, by the filing's own title: the non-common-security
screen.

A Form 4 can report a trade in another instrument of the same issuer (preferred, notes, warrants);
on a common-stock line that is no buy or sale of the line, so readers leave it out of every total
while the row stays stored and shown grayed (WB#2). ``is_non_common_title`` fires only on a positive
reading of ``security_title`` and keeps everything ambiguous, including a NULL title (#9).
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

# The character / bucket a screened row carries on the wire (``schemas_api.InsiderBuyOut.character`` and
# ``InsiderSellOut.character``) and the sell detector's bucket name.
OTHER_SECURITY = "other_security"

_PAREN = re.compile(r"\([^)]*\)")
# the first connective ends the head (word-bounded; "with" alone counts: "Preferred Stock with warrants")
_CONNECTIVE = re.compile(
    r"\b(?:"
    r"(?:convertible|exchangeable|exercisable)\s+(?:into|for)"
    r"|to\s+(?:purchase|acquire)"
    r"|representing"
    r"|(?:each\s+)?consisting\s+of"
    r"|and\s+associated"
    r"|together\s+with"
    r"|including"
    r"|underlying"
    r"|with"
    r")\b"
)
_NON_COMMON = re.compile(
    r"\b(?:preferred|pfd|preference|notes?|debentures?|bonds?|warrants?|rights?)\b"
)
_COMMON = re.compile(
    r"\b(?:common|ordinary|capital\s+stock|beneficial\s+interests?|limited\s+partner(?:ship)?|membership)\b"
)
_UNITS = re.compile(r"\bunits?\b")
_UNIT_PARTS = re.compile(r"\b(?:warrants?|rights?)\b")
_DEPOSITARY = re.compile(r"\bdeposit[ao]ry\b")


def _norm(title: str) -> str:
    return " ".join(str(title).casefold().split())


def head_of(title: str | None) -> str:
    """The instrument head of a title (rule 1): lowercased, parentheses dropped, cut at the first connective."""
    if not title:
        return ""
    bare = " ".join(_PAREN.sub(" ", _norm(title)).split())
    m = _CONNECTIVE.search(bare)
    return (bare[: m.start()] if m else bare).strip(" ,;:-")


def is_non_common_title(title: str | None) -> bool:
    """Does this per-transaction title positively name a non-common instrument? The head (the title
    before the first connective, parentheses dropped) must name a non-common word and no common
    word; units count only when the full title names a warrant or right; a depositary head is read
    on the full title. ``None``/empty -> False.
    """
    if not title or not str(title).strip():
        return False
    full = _norm(title)
    head = head_of(title)
    if _DEPOSITARY.search(head):
        return bool(_NON_COMMON.search(full)) and not _COMMON.search(full)
    if _COMMON.search(head):
        return False
    if _NON_COMMON.search(head):
        return True
    return bool(_UNITS.search(head)) and bool(_UNIT_PARTS.search(full))


def is_other_security(row: Mapping[str, Any]) -> bool:
    """Is this stored insider row a trade in a non-common security of the issuer (by its own title)?"""
    return is_non_common_title(row.get("security_title"))


def other_security_label(rows: Sequence[Mapping[str, Any]]) -> str | None:
    """``"1 non-common-security txn ($16,700,000) screened"`` for the screened rows among ``rows``, else ``None``:
    the detectors' named set-aside (#6), the internal-transfer label's phrasing."""
    legs = [r for r in rows if is_other_security(r)]
    if not legs:
        return None
    usd = sum(float(r.get("usd") or 0.0) for r in legs)
    n = len(legs)
    return f"{n} non-common-security txn{'s' if n != 1 else ''} (${usd:,.0f}) screened"
