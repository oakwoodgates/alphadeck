"""Massive.com's split reference: the second source the split list confirms against.

One date-only query returns the whole market's splits (no ticker leaves the box), paged by
``next_url``. ``split_from`` old shares -> ``split_to`` new; future, announced splits included.
``adjustment_type`` is evidence: an unknown one reads ``None`` and is counted, never dropped.
``historical_adjustment_factor`` is never read (it compounds later splits). No ``MASSIVE_API_KEY``
means no source. Pages are cached per URL and market day; an unreadable row is skipped and counted.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import urlencode

from domain.market_time import market_today
from domain.settings import get_settings
from domain.splits import ADJUSTMENT_TYPES, PolygonEvidence
from ingest import CacheMiss
from ingest.funds import polygon as _funds_polygon
from ingest.http import polite_get

_DEFAULT_CACHE = Path(__file__).resolve().parents[2] / "data" / "polygon_cache" / "splits"
SPLITS_PATH_V1 = "/stocks/v1/splits"  # the default (``Settings.polygon_splits_path``)
SPLITS_PATH_V3 = "/v3/reference/splits"  # the deprecated endpoint, the setting's fallback
PAGE_LIMIT = 5000
PAGE_LIMIT_V3 = 1000
# a runaway cursor is an error, never an endless loop
MAX_PAGES = 40


class PolygonSplitsError(Exception):
    """A split-reference fetch failed for real (auth / plan / server / network) — message key-scrubbed."""


@dataclass
class SplitPull:
    """One pull: every parsed row, the pages read, the rows skipped as unreadable and, on the v1 endpoint, the rows
    kept with no known label (each counted, #9)."""

    rows: list[PolygonEvidence] = field(default_factory=list)
    pages: int = 0
    skipped: int = 0
    live_pages: int = 0
    unlabeled: int = 0


def splits_url(since: date, path: str | None = None) -> str:
    """The first page's URL WITHOUT the apiKey (the cache identity and every message use this form). ``path``
    defaults to ``Settings.polygon_splits_path``; the v3 path keeps the v3 query."""
    path = path or get_settings().polygon_splits_path
    if path == SPLITS_PATH_V3:
        params: dict[str, object] = {
            "execution_date.gte": since.isoformat(),
            "limit": PAGE_LIMIT_V3,
            "order": "asc",
            "sort": "execution_date",
        }
    else:
        params = {
            "execution_date.gte": since.isoformat(),
            "limit": PAGE_LIMIT,
            "sort": "execution_date.asc",
        }
    return f"{get_settings().polygon_base}{path}?{urlencode(params)}"


def _dec(v: object) -> Decimal | None:
    if isinstance(v, bool) or v is None:
        return None
    try:
        d = Decimal(str(v)) if not isinstance(v, Decimal) else v
    except (InvalidOperation, ValueError):
        return None  # quiet: parse_splits_page counts a row with no ratio as skipped
    if not d.is_finite() or d <= 0:
        return None
    # an integral value reads as the integer: v1 serves ``16.0`` where v3 served ``16`` (the same stored numeric)
    return d.to_integral_value() if d == d.to_integral_value() else d


def _label(v: object) -> str | None:
    """Massive.com's ``adjustment_type``, or ``None`` when missing or not one of ``ADJUSTMENT_TYPES``."""
    word = v.strip().lower() if isinstance(v, str) else None
    return word if word in ADJUSTMENT_TYPES else None


def parse_splits_page(text: str) -> tuple[list[PolygonEvidence], str | None, int]:
    """``(rows, next_url, skipped)`` for one page body, v1 or v3. A row missing its id / ticker / date, or with a
    non-positive ratio, is skipped and counted. Each row carries Massive.com's label when it states a known one
    (``None`` otherwise: the v3 endpoint states none); ``historical_adjustment_factor`` is never read.
    """
    payload = json.loads(text, parse_float=Decimal)
    if not isinstance(payload, dict):
        raise ValueError("Massive.com splits: the page is not a JSON object")
    rows: list[PolygonEvidence] = []
    skipped = 0
    for r in payload.get("results") or []:
        try:
            ev = PolygonEvidence(
                id=str(r["id"]),
                ticker=str(r["ticker"]).strip().upper(),
                execution_date=date.fromisoformat(str(r["execution_date"])),
                split_from=_dec(r.get("split_from")),  # type: ignore[arg-type]
                split_to=_dec(r.get("split_to")),  # type: ignore[arg-type]
                adjustment_type=_label(r.get("adjustment_type")),
            )
        except (KeyError, TypeError, ValueError):
            skipped += 1
            continue
        if not ev.ticker or ev.split_from is None or ev.split_to is None:
            skipped += 1
            continue
        rows.append(ev)
    nxt = payload.get("next_url")
    return rows, (str(nxt) if nxt else None), skipped


Fetch = Callable[[str], str]


class PolygonSplitSource:
    """The keyed split-reference adapter. ``fetch`` is the socket seam (a test passes a fake that never
    touches the network); by default it is the paced, key-appending ``polite_get``."""

    name = "polygon"

    def __init__(
        self,
        *,
        api_key: str,
        cache_dir: Path | None = None,
        fetch: Fetch | None = None,
        today: Callable[[], date] = market_today,
    ) -> None:
        if not api_key:
            raise ValueError("PolygonSplitSource requires a non-empty api_key")
        self._api_key = api_key
        self._cache_dir = cache_dir or _DEFAULT_CACHE
        self._fetch = fetch or self._live_fetch
        self._today = today

    def _scrub(self, s: str) -> str:
        return s.replace(self._api_key, "***")

    def _live_fetch(self, clean_url: str) -> str:
        sep = "&" if "?" in clean_url else "?"
        try:
            import httpx  # lazy, mirroring the other clients
        except ImportError:  # pragma: no cover  # quiet: polite_get raises it
            httpx = None
        try:
            resp = polite_get(
                f"{clean_url}{sep}apiKey={self._api_key}",
                timeout=get_settings().http_timeout_s,
                pre=_funds_polygon.LIMITER.acquire,  # the ONE Massive.com budget (shared with fund shares)
                backoff_base=_funds_polygon.RETRY_WAIT_S,
                backoff_cap=_funds_polygon.RETRY_WAIT_S,
            )
        except Exception as e:
            # `from None` throughout: an httpx message embeds the full URL, apiKey included
            if httpx is not None and isinstance(e, httpx.HTTPStatusError):
                raise PolygonSplitsError(
                    f"Massive.com splits: HTTP {e.response.status_code} for {clean_url}"
                ) from None
            raise PolygonSplitsError(
                f"Massive.com splits: {clean_url} failed: {self._scrub(str(e))}"
            ) from None
        return resp.text

    def _page(self, clean_url: str, *, allow_live: bool) -> tuple[str, bool]:
        """``(body, live)`` — cache-first per (URL, market day)."""
        digest = hashlib.sha1(clean_url.encode("utf-8")).hexdigest()[:20]
        path = self._cache_dir / f"{self._today().isoformat()}.{digest}.json"
        if path.exists():
            return path.read_text(encoding="utf-8"), False
        if not allow_live:
            raise CacheMiss(
                f"no cached Massive.com splits page for {clean_url!r} (live pulls disabled)"
            )
        text = self._fetch(clean_url)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return text, True

    def splits_since(self, since: date, *, allow_live: bool) -> SplitPull:
        """Every split with ``execution_date >= since``, all pages, from ``Settings.polygon_splits_path``."""
        out = SplitPull()
        path = get_settings().polygon_splits_path
        labeled = path != SPLITS_PATH_V3  # the v3 endpoint states no label: nothing to count
        url: str | None = splits_url(since, path)
        while url is not None:
            if out.pages >= MAX_PAGES:
                raise PolygonSplitsError(
                    f"Massive.com splits: more than {MAX_PAGES} pages from {since.isoformat()} — refusing a "
                    "runaway cursor"
                )
            clean = self._scrub(url)
            text, live = self._page(clean, allow_live=allow_live)
            try:
                rows, nxt, skipped = parse_splits_page(text)
            except ValueError as e:
                raise PolygonSplitsError(
                    f"Massive.com splits: unreadable page {clean}: {e}"
                ) from None
            out.rows.extend(rows)
            out.skipped += skipped
            if labeled:
                out.unlabeled += sum(1 for r in rows if r.adjustment_type is None)
            out.pages += 1
            out.live_pages += int(live)
            url = nxt
        return out


def default_split_source(**kw: object) -> PolygonSplitSource | None:
    """The configured source, or ``None`` when no ``MASSIVE_API_KEY`` is set (the off switch)."""
    key = get_settings().polygon_api_key
    if not key:
        return None
    return PolygonSplitSource(api_key=key, **kw)  # type: ignore[arg-type]
