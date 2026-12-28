"""The price-source seam: a new EOD source is an adapter, not a rewrite.

A ``PriceSource`` yields normalized EOD bars, the shape ``ingest_prices`` consumes. The contract
is "a source of EOD bars", not "adjusted bars": the price leg puts every bar on the split list's
scale itself (``split_normalize``), so the seam carries no corporate-action feed.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Protocol

from domain.market_time import market_tz
from ingest.prices.eod_loader import LastPrice, fetch_csv, fetch_eod, parse_stooq_csv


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


# settled sessions of the vendor's answer kept for the cross-check (a pass may judge an older as-of)
ANSWER_SESSIONS = 5


@dataclass(frozen=True)
class VendorAnswer:
    """What the price vendor itself answered on this pull, before any fill: its newest settled closes by
    session (a session absent = no close served) and its last price. Evidence for the tape cross-check;
    nothing is stored from it."""

    closes: Mapping[date, float] = field(default_factory=dict)
    last_price: LastPrice | None = None
    last_price_unreadable: bool = False


def last_price_on(answer: VendorAnswer | None, session: date) -> float | None:
    """Yahoo's last price, when that trade was on the session's market date. A thin name's last trade is well
    before the close and still counts; one from another day never does."""
    last = answer.last_price if answer is not None else None
    if last is None or last.at.astimezone(market_tz()).date() != session:
        return None
    return last.price


def vendor_answer(pulled: list[dict], settled: list[dict]) -> VendorAnswer:
    """The pull as evidence: ``settled`` = its bars that may be stored. Only Yahoo's pull carries a last
    price. Never raises on a bad value: evidence must not cost a company its price leg."""
    newest = ((r["d"], r.get("close")) for r in settled[-ANSWER_SESSIONS:])
    return VendorAnswer(
        closes={d: float(c) for d, c in newest if isinstance(c, (int, float))},
        last_price=getattr(pulled, "last_price", None),
        last_price_unreadable=getattr(pulled, "last_price_unreadable", False),
    )
