"""The price-source seam: a new EOD source is an adapter, not a rewrite.

A ``PriceSource`` yields normalized EOD bars, the shape ``ingest_prices`` consumes. The contract
is "a source of EOD bars", not "adjusted bars": the price leg puts every bar on the split list's
scale itself (``split_normalize``), so the seam carries no corporate-action feed.
"""

from __future__ import annotations

from pathlib import Path
from typing import Protocol

from ingest.prices.eod_loader import fetch_csv, fetch_eod, parse_stooq_csv


class PriceSource(Protocol):
    """A source of normalized EOD bars. ``get_bars`` returns ``[{d, open, high, low, close, volume}]``
    ascending by date; ``allow_live`` gates the network, ``force_refresh`` (live only) bypasses the cache.
    """

    def get_bars(
        self, ticker: str, *, allow_live: bool = False, force_refresh: bool = False
    ) -> list[dict]: ...


# Yahoo's history range for a member-name pull. "1y" is one bar short of the 253 a 1Y return needs
# and under-covers sma.py's 600-calendar-day lookback; "2y" is Yahoo's next range and covers both.
DEFAULT_RANGE = "2y"


class YahooPriceSource:
    """Yahoo's chart API, the live default. A thin wrapper over the cache-first ``fetch_eod``."""

    def __init__(self, *, cache_dir: Path | None = None, range_: str = DEFAULT_RANGE) -> None:
        self._cache_dir = cache_dir
        self._range = range_

    def get_bars(
        self, ticker: str, *, allow_live: bool = False, force_refresh: bool = False
    ) -> list[dict]:
        return fetch_eod(
            ticker,
            cache_dir=self._cache_dir,
            allow_live=allow_live,
            range_=self._range,
            force_refresh=force_refresh,
        )


class StooqPriceSource:
    """Stooq's free CSV (the formalized fallback; its live endpoint is now apikey/captcha-gated). A thin
    wrapper over the cache-first ``fetch_csv`` + ``parse_stooq_csv``."""

    def __init__(self, *, cache_dir: Path | None = None) -> None:
        self._cache_dir = cache_dir

    def get_bars(
        self, ticker: str, *, allow_live: bool = False, force_refresh: bool = False
    ) -> list[dict]:
        return parse_stooq_csv(
            fetch_csv(
                ticker,
                cache_dir=self._cache_dir,
                allow_live=allow_live,
                force_refresh=force_refresh,
            )
        )
