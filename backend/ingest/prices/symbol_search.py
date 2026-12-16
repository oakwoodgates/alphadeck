"""Yahoo symbol search: the raw lookup behind resolving a name's vendor price symbol.

Yahoo can index a name's history under a symbol other than the SEC ticker, with no rule to derive
it, so the symbol is resolved, never guessed. ``search_quotes`` fetches and caches Yahoo's search
payload; the filtering and selection live in ``securities/price_symbol.py``. Cache-first, live only
behind ``allow_live``; ``force_refresh`` re-pulls. Live fetches are rate-limited.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from urllib.parse import quote

from domain.settings import get_settings
from ingest import CacheMiss
from ingest.http import RateLimiter, polite_get, yahoo_limiter

# Runtime cache lives under the repo's gitignored data/; tests pass a tmp dir instead.
_DEFAULT_CACHE = Path(__file__).resolve().parents[3] / "data" / "symbol_cache"

# Yahoo's search endpoint tolerates a modest cadence; keep it well under the EOD chart rate. Shared across
# callers (module-level) so a burst of resolutions still funnels through one ~2/s gate (the figi idiom).
_RATE = RateLimiter(2.0)


def _cache_key(query: str) -> str:
    """A filesystem-safe cache filename for a query (a ticker or a company name).
    Lower-cased, non-alphanumeric runs collapsed to a single hyphen — a stable, human-readable key.
    """
    slug = re.sub(r"[^a-z0-9]+", "-", query.strip().lower()).strip("-")
    return slug or "_blank"


def search_url(query: str) -> str:
    return f"{get_settings().yahoo_chart_base}/v1/finance/search?q={quote(query.strip())}"


def search_quotes(
    query: str,
    *,
    cache_dir: Path | None = None,
    allow_live: bool = False,
    force_refresh: bool = False,
) -> dict:
    """Cache-first Yahoo symbol-search payload for ``query`` (``{"quotes": [...], ...}``). Live only behind
    ``allow_live``; ``force_refresh`` (live only) bypasses a cache hit to re-pull + overwrite. A cache MISS
    with live pulls disabled raises ``CacheMiss``. An empty/blank query returns an empty payload without any
    fetch (a genuinely-uncovered name — e.g. PMBHF — searches to nothing, honestly)."""
    if not query or not query.strip():
        return {"quotes": []}
    cache_dir = cache_dir or _DEFAULT_CACHE
    path = cache_dir / f"{_cache_key(query)}.json"
    if path.exists() and not (force_refresh and allow_live):
        return json.loads(path.read_text(encoding="utf-8"))
    if not allow_live:
        raise CacheMiss(f"no cached symbol search for {query!r} (live pulls disabled)")
    yahoo = (
        yahoo_limiter()
    )  # X7 — the search shares Yahoo's host with the chart pulls: both gates apply

    def _gate() -> None:
        _RATE.acquire()
        yahoo.acquire()

    resp = polite_get(  # 429/5xx backoff (D6 politeness), fronted by the shared ~2/s gate + the Yahoo gate
        search_url(query),
        headers={"User-Agent": "Mozilla/5.0 (Alpha Deck research)"},
        timeout=get_settings().http_timeout_s,
        pre=_gate,
        jitter=True,
        on_throttle=yahoo.penalize,
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(resp.text, encoding="utf-8")
    return resp.json()
