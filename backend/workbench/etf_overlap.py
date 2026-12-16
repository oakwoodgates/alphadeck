"""Basket-overlap classification for an ETF's N-PORT holdings. Pure, no I/O.

Each holding lands in exactly one bucket: ``held`` (a master row in this basket), ``available`` (a
master row not in it) or ``unresolved`` (no match, shown, never dropped: invariant #9). The match
key is the holding's N-PORT ticker, else its CUSIP resolved by OpenFIGI (``cusip_tickers``, the
caller's I/O); both are exact identifier maps (invariant #11), matched against the master's ticker
map, never its ``cusip`` column. Display only."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from uuid import UUID

from ingest.edgar.nport import Holding


@dataclass(frozen=True)
class OverlapResult:
    """The three-way partition, each bucket sorted by ``pct_val`` desc (heaviest weight first; a
    weightless holding sorts last, never hides). ``held``/``available`` carry the matched security id;
    ``unresolved`` by type carries none."""

    held: list[tuple[Holding, UUID]] = field(default_factory=list)
    available: list[tuple[Holding, UUID]] = field(default_factory=list)
    unresolved: list[Holding] = field(default_factory=list)


def _by_weight_desc(h: Holding) -> tuple[int, float]:
    # None-weight sorts AFTER any real weight (shown last, still shown — #9)
    return (0, -h.pct_val) if h.pct_val is not None else (1, 0.0)


def effective_ticker(h: Holding, cusip_tickers: Mapping[str, str] | None) -> str | None:
    """The holding's match key: the filing's own ticker identifier first (the filer's word wins), else
    its CUSIP's OpenFIGI-resolved US ticker, else ``None`` (→ unresolved). Upper-normalized to the
    master's key form."""
    if h.ticker:
        return h.ticker.upper()
    if h.cusip and cusip_tickers:
        t = cusip_tickers.get(h.cusip.upper())
        return t.upper() if t else None
    return None


def classify(
    holdings: list[Holding],
    master_ids: dict[str, UUID],
    basket_sids: set[UUID],
    cusip_tickers: Mapping[str, str] | None = None,
) -> OverlapResult:
    """Place every holding in exactly one bucket (asserted: the buckets sum to the input).
    ``master_ids`` is ticker -> security_id; ``basket_sids`` the thesis's member ids;
    ``cusip_tickers`` the CUSIP -> US ticker crosswalk for ticker-less holdings. A holding with no
    key lands in ``unresolved``."""
    held: list[tuple[Holding, UUID]] = []
    available: list[tuple[Holding, UUID]] = []
    unresolved: list[Holding] = []
    for h in holdings:
        key = effective_ticker(h, cusip_tickers)
        sid = master_ids.get(key) if key else None
        if sid is None:
            unresolved.append(h)
        elif sid in basket_sids:
            held.append((h, sid))
        else:
            available.append((h, sid))
    # #9, structural: every holding in exactly one bucket — the partition can't lose a name.
    assert len(held) + len(available) + len(unresolved) == len(holdings)
    return OverlapResult(
        held=sorted(held, key=lambda t: _by_weight_desc(t[0])),
        available=sorted(available, key=lambda t: _by_weight_desc(t[0])),
        unresolved=sorted(unresolved, key=_by_weight_desc),
    )
