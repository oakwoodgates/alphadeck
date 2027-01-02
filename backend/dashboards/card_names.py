"""A card's short name for a page that prints many cards at once: its text up to the colon. Words only, never
identity: a card is matched by its thesis id, and a page keeps the full name beside the short one. Pure.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Mapping
from uuid import UUID

_PARENTHESES = re.compile(r"\s*\([^)]*\)")
# a card name is cut at its colon only when this much is left to recognize it by
MIN_SHORT_CARD = 4


def short_card_names(names: Mapping[UUID, str]) -> dict[UUID, str]:
    """Each card's short name: its text before the colon, without parentheses. Cards whose short names would read
    the same step back to the longest form that tells them apart, the full name last."""

    def without_parentheses(n: str) -> str:
        return _PARENTHESES.sub("", n).strip() or n

    def before_colon(n: str) -> str:
        plain = without_parentheses(n)
        head = plain.split(":", 1)[0].strip()
        return head if len(head) >= MIN_SHORT_CARD else plain

    out = {tid: before_colon(n) for tid, n in names.items()}
    for longer in (without_parentheses, lambda n: n):
        seen = Counter(s.casefold() for s in out.values())
        out = {tid: longer(names[tid]) if seen[s.casefold()] > 1 else s for tid, s in out.items()}
    return out
