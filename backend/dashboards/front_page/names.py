"""The company name the Front Page prints: the registered name without its legal tail. Words only, never identity: a
company is matched by its security id, and the full name stays on the payload beside the short one. Pure.
"""

from __future__ import annotations

import re

# the legal tail of a registered name, compared without its dots
_LEGAL_TAIL = frozenset(
    "inc incorporated corp corporation co company ltd limited plc llc lp nv sa ag se ab asa spa".split()
)
_SMALL_WORDS = frozenset({"and", "of", "the", "for", "in", "de"})
# EDGAR's state or reorganization mark at the end of a name ("EXAMPLE CORP /DE/")
_EDGAR_MARK = re.compile(r"\s*/[A-Za-z ]{1,10}/?\s*$")


def _word(w: str, first: bool) -> str:
    """One word of an all-capitals name. A word of three letters or fewer with no vowel is read as initials."""
    low = w.lower()
    if low in _SMALL_WORDS:
        return w.capitalize() if first else low
    if len(w) < 3 or any(c.isdigit() or c in ".&" for c in w):
        return w
    if len(w) == 3 and not any(c in "aeiouy" for c in low):
        return w
    return re.sub(r"[A-Za-z]+", lambda m: m[0].capitalize() if len(m[0]) > 1 else m[0], w)


def display_name(registered: str | None) -> str | None:
    """The name to print beside a ticker, or ``None`` when the master has none. A name with its own mixed case
    keeps it; one filed in capitals is put in title case."""
    text = _EDGAR_MARK.sub("", registered or "").strip()
    words = text.replace(",", " ").split()
    while len(words) > 1 and words[-1].replace(".", "").lower() in _LEGAL_TAIL:
        words.pop()
    if len(words) > 1 and words[-1] == "&":
        words.pop()
    if not words:
        return None
    if text.upper() == text:
        words = [_word(w, i == 0) for i, w in enumerate(words)]
    return " ".join(words)
