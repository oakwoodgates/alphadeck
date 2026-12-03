"""Which SECURITY a stored insider row trades, by the filing's own title: the non-common-security screen.

The ingest stores every Form 4 of a CIK under each ingested security of that CIK, and a filing can report a
trade in another instrument of the same issuer: a private placement of convertible preferred at $1,000 a share, a
cumulative preferred bought at its $25 par, notes, warrants. On a common-stock member line those are not buys or
sales of the line we hold, so the insider detectors, the display flow and the Scoreboard chart leave them out of
every total. The row stays stored and on the chart, grayed and labeled (keep-and-screen, the #292 precedent; WB#2).

THE RULE (``is_non_common_title``) fires only on a POSITIVE reading of the per-transaction ``security_title``
(captured since migration 0041) and keeps everything ambiguous (#9, a flag beats a wrong value):

1. **The head.** The title is lowercased and whitespace-collapsed, text in parentheses is dropped, and the rest is
   cut at the first connective ("convertible into", "exercisable for", "to purchase", "representing", "each
   consisting of", "with", "and associated", "including", "together with", "underlying"). The head is what the
   instrument IS: "Series A Preferred Stock convertible into Common Stock" -> "series a preferred stock".
2. **Non-common.** The head names a non-common instrument word (preferred, pfd, preference, note, debenture, bond,
   warrant, right) and names no common word (common, ordinary, capital stock, beneficial interest, limited
   partner, membership). "Common Stock and associated Preferred Stock Purchase Rights" is kept: its head is
   "common stock". "Common Stock Warrants" is kept too: it names both, so it is ambiguous.
3. **Units** count as non-common only in the SPAC shape: the head names units and the full title names a warrant
   or a right ("Units, each consisting of one share ... and one-half of one warrant"). A bare "Units" (a
   partnership's) is kept.
4. **A depositary head** ("Depositary Shares, each representing a 1/1000th interest in a share of Series A
   Preferred Stock") is read on the full title, parentheses included: a non-common word and no common word make
   it a preferred depositary; an ADR of ordinary shares is kept.

Everything else is kept: a NULL title (a row ingested before 0041 and not repaired), a typo ("Comman Stock"), a
class ("Class A Common Stock"), a REIT's "Shares of Beneficial Interest", "Common Units", "Ordinary Shares", an
issuer-name prefix ("ResMed Common Stock"). A plain-common row on a non-common member line is NOT screened: the
master holds company names, not security titles, so nothing positively says a member line is preferred.

Pure, no configuration, no I/O: the display seam may import it (``tests/signals/display/test_registry.py``), so
the call, the display flow and the chart read ONE predicate. Rule log ``2026-12-insider-non-common-and-above-high``.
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
    """Does this per-transaction title POSITIVELY name a non-common instrument (preferred, notes, debentures,
    bonds, warrants, rights, SPAC units)? See the module docstring for the four rules; ``None``/empty -> False.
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
