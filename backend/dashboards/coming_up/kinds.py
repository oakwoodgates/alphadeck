"""The five groups a catalyst's free-text ``kind`` falls in. An exact table: a kind that is not in it is ``other``,
and the page still shows the kind as written. Pure.
"""

from __future__ import annotations

from typing import Literal

KindGroup = Literal["law", "earnings", "company", "deals", "other"]

_KINDS: dict[KindGroup, tuple[str, ...]] = {
    "law": (
        "appropriations",
        "budget",
        "court",
        "legal",
        "legislation",
        "policy",
        "policy / credit",
        "political",
        "politics",
        "regulation",
        "regulatory",
        "trade",
        "trading-rule change",
    ),
    "earnings": ("credit data", "data release", "earnings", "macro", "monthly metrics"),
    "company": (
        "clinical",
        "company",
        "contract",
        "corporate",
        "event",
        "governance",
        "launch",
        "milestone",
        "product",
        "production",
        "restart",
        "supply",
    ),
    "deals": (
        "deal",
        "exchange",
        "filing",
        "filing deadline",
        "financing",
        "index",
        "ipo watch",
        "listing",
        "merger",
    ),
}
_GROUP_OF: dict[str, KindGroup] = {kind: group for group, kinds in _KINDS.items() for kind in kinds}


def kind_group(kind: str | None) -> KindGroup:
    """The group of a kind, ignoring case, surrounding spaces and ``_`` for a space."""
    return _GROUP_OF.get(" ".join((kind or "").casefold().replace("_", " ").split()), "other")
