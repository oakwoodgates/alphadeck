"""Curated awardee-to-ticker resolution for the DOE/USASpending feed (invariant #11).

A recipient-name search is only a discovery net: it over-matches unrelated recipients. The ticker
is assigned solely by exact membership of the USASpending ``recipient_id`` in this table. A company
with several recipient ids (subsidiary and parent) gets one row per id, all pointing at the same
ticker. Adding a name means adding a row by hand.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class CuratedAwardee:
    """One hand-verified USASpending recipient → ticker mapping (the exact resolution key)."""

    recipient_id: str  # USASpending recipient hash — the exact, stable resolution key
    recipient_name: str  # as it appears on USASpending (provenance / human cross-check)
    ticker: str  # the resolved security
    parent: str | None  # the public-company parent (the subsidiary → parent → ticker chain)
    uei: str | None = None  # SAM UEI, where known (a second human cross-check; not the key)


# Hand-curated. A company holding awards under a subsidiary and its parent has two rows, one ticker.
_AWARDEES: tuple[CuratedAwardee, ...] = (
    CuratedAwardee(
        recipient_id="d527144c-7fea-82ff-aff0-e95e5fd6e488-C",
        recipient_name="AMERICAN CENTRIFUGE OPERATING, LLC",
        ticker="LEU",
        parent="Centrus Energy Corp",
    ),
    CuratedAwardee(
        recipient_id="73df3ffc-1d75-bc33-6745-2739475d907d-C",
        recipient_name="CENTRUS ENERGY CORP.",
        ticker="LEU",
        parent="Centrus Energy Corp",
    ),
    CuratedAwardee(
        recipient_id="0bf298ad-ffe8-996a-d34e-70e1621fe8ee-R",
        recipient_name="OKLO INC.",
        ticker="OKLO",
        parent=None,
        uei="G44RGGAVDQL7",
    ),
)

_BY_ID: dict[str, CuratedAwardee] = {a.recipient_id: a for a in _AWARDEES}

# Discovery search terms — the fuzzy NET only. Resolution stays exact-by-recipient_id (``resolve`` below),
# so an over-matched recipient is dropped no matter what a term drags in.
SEARCH_TERMS: tuple[str, ...] = ("Centrus", "American Centrifuge", "Oklo")


def resolve(recipient_id: str | None) -> CuratedAwardee | None:
    """Exact, deterministic resolution. Returns the curated awardee, or ``None`` to **drop** the award —
    never a fuzzy guess. An unknown recipient_id (not hand-curated) is intentionally unresolved."""
    if not recipient_id:
        return None
    return _BY_ID.get(recipient_id)


def curated_tickers() -> frozenset[str]:
    """The set of tickers the feed can currently resolve (for logging / coverage checks)."""
    return frozenset(a.ticker for a in _AWARDEES)
