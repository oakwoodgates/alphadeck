"""The price-symbol resolver's I/O around the pure ``propose_price_symbol``.

Searches Yahoo by ticker, then by name; probes history depth with ``fetch_eod`` for the ticker
and each candidate (a failed probe counts 0 bars and is named in ``unread``); hands both to the decider.
Read-only: the caller decides whether to set the master's price symbol.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from domain.security import Security
from ingest.prices.eod_loader import fetch_eod
from ingest.prices.symbol_search import search_quotes
from securities.price_symbol import (
    PriceSymbolProposal,
    propose_price_symbol,
    shortened_name_queries,
    us_equity_name_matches,
)
from skips.tally import clip_reason


def _bar_count(
    symbol: str,
    *,
    price_cache_dir: Path | None,
    allow_live: bool,
    force_refresh: bool,
    unread: dict[str, str],
) -> int:
    """The history depth for a symbol (``fetch_eod`` bar count), GUARDED: an uncached-offline miss or a
    live fetch error yields 0 and an entry in ``unread`` (symbol -> why), never an exception — a probe
    never crashes the resolution."""
    try:
        return len(
            fetch_eod(
                symbol,
                cache_dir=price_cache_dir,
                allow_live=allow_live,
                force_refresh=force_refresh,
            )
        )
    except Exception as e:  # noqa: BLE001 — any probe failure (CacheMiss / network) is unverified
        unread[symbol] = clip_reason(f"{type(e).__name__}: {e}")
        return 0


def resolve_price_symbol(
    sec: Security,
    *,
    allow_live: bool,
    symbol_cache_dir: Path | None = None,
    price_cache_dir: Path | None = None,
    force_refresh: bool = False,
) -> PriceSymbolProposal:
    """Propose ``sec``'s vendor price symbol; never writes. Searches by ticker, full name, then
    shorter name queries; every result passes the same strict ``us_equity_name_matches`` gate
    against the full name, so a shorter query widens recall, never what counts as a match. A
    ticker-less security is NONE. Search failures propagate."""
    if not sec.ticker:
        return PriceSymbolProposal(
            tier="NONE", proposed_symbol=None, why="no listed ticker — nothing to resolve"
        )

    tkr = sec.ticker.upper()

    def _matches(search) -> list[str]:
        return [m for m in us_equity_name_matches(search, sec.name) if m != tkr]

    ticker_search = search_quotes(
        sec.ticker, cache_dir=symbol_cache_dir, allow_live=allow_live, force_refresh=force_refresh
    )
    matches = _matches(ticker_search)
    name_search = None
    extra_searches: list = []
    if not matches and sec.name:
        name_search = search_quotes(
            sec.name, cache_dir=symbol_cache_dir, allow_live=allow_live, force_refresh=force_refresh
        )
        matches = _matches(name_search)
    if not matches and sec.name:
        # both the ticker and the FULL name missed — try progressively SHORTER name queries (recall only);
        # skip any query already searched (equal to the ticker or the full name).
        already = {tkr, sec.name.strip().upper()}
        for query in shortened_name_queries(sec.name):
            if query.strip().upper() in already:
                continue  # quiet: this query was already searched
            already.add(query.strip().upper())
            shortened = search_quotes(
                query,
                cache_dir=symbol_cache_dir,
                allow_live=allow_live,
                force_refresh=force_refresh,
            )
            extra_searches.append(shortened)
            matches = _matches(shortened)
            if matches:
                break

    unread: dict[str, str] = {}
    # probe history for the CANONICAL ticker + each winning candidate, so the decider can confirm longer history
    canonical_bars = _bar_count(
        tkr,
        price_cache_dir=price_cache_dir,
        allow_live=allow_live,
        force_refresh=force_refresh,
        unread=unread,
    )
    candidate_bars = {
        m: _bar_count(
            m,
            price_cache_dir=price_cache_dir,
            allow_live=allow_live,
            force_refresh=force_refresh,
            unread=unread,
        )
        for m in matches
    }

    proposal = propose_price_symbol(
        ticker=sec.ticker,
        name=sec.name,
        ticker_search=ticker_search,
        name_search=name_search,
        extra_searches=extra_searches,
        canonical_bars=canonical_bars,
        candidate_bars=candidate_bars,
    )
    return replace(proposal, unread=tuple(unread.items()))
