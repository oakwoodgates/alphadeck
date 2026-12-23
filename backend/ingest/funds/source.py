"""The fund-shares source seam: a new share-count source is an adapter, not a rewrite.

A ``FundSharesSource`` yields one snapshot ``{d, shares_out, source, source_ref}`` per ticker, or
``None`` when it does not cover the fund. ``IssuerFirstFundSource`` composes primary then
fallback: a primary miss is quiet, a primary error is warned and falls back, and both legs failing
raises ``FundSharesUnavailable``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Protocol

from domain.settings import get_settings
from ingest import CacheMiss
from ingest.funds.polygon import PolygonFundSource
from ingest.funds.snapshot_loader import (
    fetch_globalx,
    fetch_stockanalysis,
    globalx_fund_url,
    parse_globalx,
    parse_stockanalysis,
    stockanalysis_etf_url,
)

# the key a snapshot from a backup source carries when the source before it failed: why it failed
FIRST_SOURCE_FAILED = "first_source_failed"


class FundSharesUnavailable(Exception):
    """No source produced a shares-out sample for this fund — every leg missed or errored (the stories
    ride the message). The ingest leg surfaces this into the per-name ``NameResult`` (fail-visible).
    """


class FundSharesSource(Protocol):
    """A source of one current shares-outstanding snapshot per fund ticker.

    ``get_snapshot`` returns ``{d, shares_out, source, source_ref}`` (``d`` the source's stated
    date, ``source_ref`` the URL sampled) or ``None``. ``allow_live`` gates the network;
    ``force_refresh`` (live only) bypasses a cache hit.
    """

    def get_snapshot(
        self, ticker: str, *, allow_live: bool = False, force_refresh: bool = False
    ) -> dict | None: ...


def _is_http_404(e: Exception) -> bool:
    """Is ``e`` a 404 response? The one status that means "this fund is not on this site" (an expected
    issuer miss for another family's fund) rather than trouble. httpx is imported lazily, mirroring the
    other clients."""
    try:
        import httpx
    except ImportError:  # pragma: no cover  # quiet: without httpx no error can be a 404
        return False
    return isinstance(e, httpx.HTTPStatusError) and e.response.status_code == 404


class GlobalXFundSource:
    """The Global X issuer page — the EXACT count + the issuer's own stated as-of date. A 404 (not a
    Global X fund) and a page without the ``ETF_DETAILS`` blob are clean misses (``None``); anything
    else raises to the caller (the composite warns + falls back, so a parser broken by a redesign is
    visible, never silently absorbed)."""

    name = "globalx"

    def __init__(self, *, cache_dir: Path | None = None) -> None:
        self._cache_dir = cache_dir

    def get_snapshot(
        self, ticker: str, *, allow_live: bool = False, force_refresh: bool = False
    ) -> dict | None:
        try:
            html = fetch_globalx(
                ticker,
                cache_dir=self._cache_dir,
                allow_live=allow_live,
                force_refresh=force_refresh,
            )
        except Exception as e:  # quiet: a 404 is another family's fund; the rest raise
            if _is_http_404(e):
                return None  # another family's fund — an expected miss, not an error
            raise
        parsed = parse_globalx(html)
        if parsed is None:
            return None
        return {**parsed, "source": self.name, "source_ref": globalx_fund_url(ticker)}


class StockAnalysisFundSource:
    """The stockanalysis.com aggregator page, a rounded count for funds the issuer leg misses.
    Same miss/raise contract as the issuer adapter."""

    name = "stockanalysis"

    def __init__(self, *, cache_dir: Path | None = None) -> None:
        self._cache_dir = cache_dir

    def get_snapshot(
        self, ticker: str, *, allow_live: bool = False, force_refresh: bool = False
    ) -> dict | None:
        try:
            html = fetch_stockanalysis(
                ticker,
                cache_dir=self._cache_dir,
                allow_live=allow_live,
                force_refresh=force_refresh,
            )
        except Exception as e:  # quiet: a 404 is a fund not listed there; the rest raise
            if _is_http_404(e):
                return None  # not listed there — a miss, not an error
            raise
        parsed = parse_stockanalysis(html)
        if parsed is None:
            return None
        return {**parsed, "source": self.name, "source_ref": stockanalysis_etf_url(ticker)}


def _with_failure(snap: dict, failed: str | None) -> dict:
    """``snap`` carrying ``failed``, before the story of a source further down the chain."""
    if failed is None:
        return snap
    deeper = snap.get(FIRST_SOURCE_FAILED)
    return {**snap, FIRST_SOURCE_FAILED: f"{failed}; {deeper}" if deeper else failed}


class IssuerFirstFundSource:
    """Primary first, fallback second. A primary miss quietly tries the fallback; a primary error
    prints a warning naming the leg, then tries it, and the fallback's snapshot carries why
    (``FIRST_SOURCE_FAILED``; a cache-only miss is no failure). When the fallback also misses or
    errors, raises ``FundSharesUnavailable`` with both legs' stories.
    """

    def __init__(self, issuer: FundSharesSource, fallback: FundSharesSource) -> None:
        self._issuer = issuer
        self._fallback = fallback

    def get_snapshot(
        self, ticker: str, *, allow_live: bool = False, force_refresh: bool = False
    ) -> dict | None:
        primary = getattr(self._issuer, "name", "issuer")
        if primary == PolygonFundSource.name:
            primary = "Massive.com"
        stories: list[str] = []
        failed: str | None = None
        try:
            snap = self._issuer.get_snapshot(
                ticker, allow_live=allow_live, force_refresh=force_refresh
            )
            if snap is not None:
                return snap
            stories.append(f"{primary}: no coverage")
        except Exception as e:  # noqa: BLE001  # quiet: the snapshot or the raise below says it
            stories.append(f"{primary}: {e}")
            if not isinstance(e, CacheMiss):
                failed = stories[-1]
            print(
                f"  warn: fund-shares {primary} leg failed for {ticker}: {e} — trying the fallback"
            )
        try:
            snap = self._fallback.get_snapshot(
                ticker, allow_live=allow_live, force_refresh=force_refresh
            )
            if snap is not None:
                return _with_failure(snap, failed)
            stories.append("fallback: no coverage")
        except Exception as e:  # noqa: BLE001  # quiet: named in the error raised below
            stories.append(f"fallback: {e}")
        raise FundSharesUnavailable(f"no samplable source for {ticker} ({'; '.join(stories)})")


def default_fund_source(*, cache_dir: Path | None = None) -> IssuerFirstFundSource:
    """Massive.com first when ``MASSIVE_API_KEY`` is set, falling back to the scraper pair (Global X
    issuer first, then stockanalysis.com); the scraper pair alone when keyless."""
    scrapers = IssuerFirstFundSource(
        GlobalXFundSource(cache_dir=cache_dir), StockAnalysisFundSource(cache_dir=cache_dir)
    )
    key = get_settings().polygon_api_key
    if not key:
        return scrapers
    return IssuerFirstFundSource(PolygonFundSource(api_key=key, cache_dir=cache_dir), scrapers)
