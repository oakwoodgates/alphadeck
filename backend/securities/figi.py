from __future__ import annotations

import json
import re
from collections.abc import Iterable
from pathlib import Path

from domain.settings import get_settings
from ingest import CacheMiss
from securities.symbols import normalize_ticker

# Runtime cache lives under the repo's gitignored data/; tests pass a fixtures dir instead.
_DEFAULT_CACHE = Path(__file__).resolve().parents[2] / "data" / "figi_cache"

# OpenFIGI /mapping batching (documented limits): jobs per POST and request rate differ by key
# presence. The per-call RateLimiter spaces the chunks of ONE map_cusip call (the operator-click case);
# across clicks the per-CUSIP cache absorbs the repeats.
_CUSIP_BATCH_WITH_KEY = 100
_CUSIP_BATCH_NO_KEY = 10
_CUSIP_RATE_WITH_KEY = 4.0  # ~25 requests / 6s
_CUSIP_RATE_NO_KEY = 0.4  # 25 requests / minute
# Strict alphanumeric CUSIP allowlist so malformed / path-traversal values never reach cache_dir or OpenFIGI.
_CUSIP_RE = re.compile(r"^[A-Z0-9]{1,20}$")


class CusipLookupIncomplete(RuntimeError):
    """OpenFIGI failed before every CUSIP was answered. ``mapped`` holds the tickers that were (cached ids
    included), ``unanswered`` the ids that were not; each answer is already cached, so a later call asks only
    for the rest."""

    def __init__(self, mapped: dict[str, str], unanswered: frozenset[str]) -> None:
        self.mapped, self.unanswered = mapped, unanswered
        super().__init__(f"OpenFIGI left {len(unanswered)} CUSIP(s) unanswered")


def map_ticker(
    ticker: str,
    *,
    cache_dir: Path | None = None,
    allow_live: bool = False,
) -> dict[str, str | None]:
    """Resolve a ticker to ``{ticker, figi, name}`` via OpenFIGI. Cache-first; live only behind ``allow_live``.

    The ticker is held to ``securities.symbols`` first (``ValueError`` otherwise): it becomes a cache FILENAME and
    an OpenFIGI request below, so a path, a space or a NUL never gets that far, whoever the caller is.
    """
    ticker = normalize_ticker(ticker)
    cache_dir = cache_dir or _DEFAULT_CACHE
    path = cache_dir / f"{ticker}.json"
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    if not allow_live:
        raise CacheMiss(f"no cached OpenFIGI mapping for {ticker!r} (live pulls disabled)")
    mapping = _fetch_live(ticker)
    cache_dir.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(mapping), encoding="utf-8")
    return mapping


def map_cusip(
    cusips: Iterable[str],
    *,
    cache_dir: Path | None = None,
    allow_live: bool = False,
) -> dict[str, str]:
    """Batch-resolve CUSIPs to their US ticker via OpenFIGI, for ETF holdings that carry no ticker.
    Returns ``{cusip: ticker}`` for the mapped subset only. Cache-first per CUSIP, the no-match answer
    cached too; uncached ids with ``allow_live=False`` raise ``CacheMiss``. Live misses are batched and
    rate-limited; a failed batch raises ``CusipLookupIncomplete`` after the answers so far are cached.
    """
    cache_dir = cache_dir or _DEFAULT_CACHE
    wanted: list[str] = []
    seen: set[str] = set()
    for c in cusips:
        cu = (c or "").strip().upper()
        if not cu or not _CUSIP_RE.fullmatch(cu) or cu in seen:
            continue  # quiet: no usable id, or a repeat; the caller still holds the holding by name
        seen.add(cu)
        wanted.append(cu)
    result: dict[str, str] = {}
    misses: list[str] = []
    for cu in wanted:
        path = cache_dir / f"cusip-{cu}.json"
        if path.exists():
            cached = json.loads(path.read_text(encoding="utf-8"))
            if cached.get("ticker"):
                result[cu] = cached["ticker"]
        else:
            misses.append(cu)
    if misses:
        if not allow_live:
            raise CacheMiss(
                f"no cached OpenFIGI CUSIP mapping for {len(misses)} ids "
                f"(first: {misses[0]!r}; live pulls disabled)"
            )
        fetched, fault = _fetch_cusips_live(misses)
        cache_dir.mkdir(parents=True, exist_ok=True)
        for cu, ticker in fetched.items():
            (cache_dir / f"cusip-{cu}.json").write_text(
                json.dumps({"cusip": cu, "ticker": ticker}), encoding="utf-8"
            )
            if ticker:
                result[cu] = ticker
        if fault is not None:
            raise CusipLookupIncomplete(result, frozenset(misses) - fetched.keys()) from fault
    return result


def _fetch_live(ticker: str) -> dict[str, str | None]:
    import httpx

    s = get_settings()
    headers = {"Content-Type": "application/json"}
    api_key = s.openfigi_api_key
    if api_key:
        headers["X-OPENFIGI-APIKEY"] = api_key
    body = [{"idType": "TICKER", "idValue": ticker, "exchCode": "US"}]
    resp = httpx.post(s.openfigi_url, json=body, headers=headers, timeout=s.http_timeout_s)
    resp.raise_for_status()
    matches = (resp.json()[0] or {}).get("data") or []
    if not matches:
        raise CacheMiss(f"OpenFIGI returned no match for {ticker!r}")
    top = matches[0]
    return {
        "ticker": ticker,
        "figi": top.get("compositeFIGI") or top.get("figi"),
        "name": top.get("name"),
    }


def _fetch_cusips_live(cusips: list[str]) -> tuple[dict[str, str | None], Exception | None]:
    """POST the uncached CUSIPs to OpenFIGI in key-sized chunks; ``None`` = no US-line match. The response
    is position-parallel to the jobs, so a short one fails its chunk. Stops at the first failed chunk (an
    outage would cost a timeout per chunk) and returns the answers so far with that error."""
    import httpx

    from ingest.http import RateLimiter

    s = get_settings()
    headers = {"Content-Type": "application/json"}
    api_key = s.openfigi_api_key
    if api_key:
        headers["X-OPENFIGI-APIKEY"] = api_key
    batch = _CUSIP_BATCH_WITH_KEY if api_key else _CUSIP_BATCH_NO_KEY
    rate = RateLimiter(_CUSIP_RATE_WITH_KEY if api_key else _CUSIP_RATE_NO_KEY)
    out: dict[str, str | None] = {}
    for i in range(0, len(cusips), batch):
        chunk = cusips[i : i + batch]
        rate.acquire()
        body = [{"idType": "ID_CUSIP", "idValue": cu, "exchCode": "US"} for cu in chunk]
        try:
            resp = httpx.post(s.openfigi_url, json=body, headers=headers, timeout=s.http_timeout_s)
            resp.raise_for_status()
            answered: dict[str, str | None] = {}
            for cu, item in zip(chunk, resp.json(), strict=True):
                matches = (item or {}).get("data") or []
                answered[cu] = (matches[0].get("ticker") or None) if matches else None
        except Exception as exc:
            return out, exc  # quiet: map_cusip raises it with the count of ids left unanswered
        out.update(answered)
    return out, None
