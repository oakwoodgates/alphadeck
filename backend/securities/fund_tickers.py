"""Fund-ticker resolution: the mutual-fund and ETF sibling of ``sec_tickers``.

An ETF ticker names a fund-trust series, with no operating CIK. SEC's ``company_tickers_mf.json``
maps a fund symbol to its trust CIK and series and class ids; the series id tells funds of one trust
apart (N-PORT files per series). The trust CIK is never written to the master's ``cik``. Cache
discipline mirrors ``sec_tickers``: the raw payload cached once, ``CacheMiss`` when uncached with
live pulls off."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

from domain.settings import get_settings
from ingest import CacheMiss
from ingest.sec_budget import LANE_INTERACTIVE, sec_budget

# Runtime cache lives under the repo's gitignored data/ (the same dir as sec_tickers' table); tests pass
# a fixtures dir instead.
_DEFAULT_CACHE = Path(__file__).resolve().parents[2] / "data" / "sec_cache"


@dataclass(frozen=True)
class FundIdentity:
    """A fund symbol resolved to its SEC identity: the TRUST's CIK (zero-padded 10-digit, the archives
    path key) + the SERIES id (the N-PORT filter key) + the share-CLASS id (carried for completeness).
    """

    trust_cik: str
    series_id: str
    class_id: str


def resolve(
    ticker: str,
    *,
    cache_dir: Path | None = None,
    allow_live: bool = False,
    user_agent: str | None = None,
) -> FundIdentity | None:
    """Resolve a fund ticker to its ``FundIdentity`` from the SEC MF table, cache-first. ``None``
    when the symbol is not in the table, never a guess (invariant #11). ``CacheMiss`` when the table
    is not cached and live pulls are off."""
    ticker = ticker.upper()
    cache_dir = cache_dir or _DEFAULT_CACHE
    path = cache_dir / "company_tickers_mf.json"
    if path.exists():
        raw = json.loads(path.read_text(encoding="utf-8"))
    elif allow_live:
        raw = _fetch_live(user_agent)
        cache_dir.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(raw), encoding="utf-8")
    else:
        raise CacheMiss("no cached SEC company_tickers_mf.json (live pulls disabled)")
    idx = {f: i for i, f in enumerate(raw["fields"])}
    for r in raw["data"]:
        cik, series_id, symbol = r[idx["cik"]], r[idx["seriesId"]], r[idx["symbol"]]
        if cik is None or not series_id or not symbol:
            continue  # quiet: cannot name a fund; discovery reports a ticker left unresolved
        if str(symbol).upper() == ticker:
            return FundIdentity(
                trust_cik=f"{int(cik):010d}",
                series_id=str(series_id),
                class_id=str(r[idx["classId"]] or ""),
            )
    return None


def refresh(*, cache_dir: Path | None = None, user_agent: str | None = None) -> int:
    """Replace the cached fund table with SEC's current ``company_tickers_mf.json``: one live GET,
    written atomically, so ``resolve`` never reads a half-written file. Returns the row count.
    Writes nothing to the master. Raises on any HTTP or shape failure, keeping the old copy."""
    raw = _fetch_live(user_agent)
    if not isinstance(raw, dict) or not isinstance(raw.get("fields"), list):
        raise ValueError("SEC company_tickers_mf.json: unexpected shape (no fields list)")
    if not isinstance(raw.get("data"), list):
        raise ValueError("SEC company_tickers_mf.json: unexpected shape (no data list)")
    path = (cache_dir or _DEFAULT_CACHE) / "company_tickers_mf.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(raw), encoding="utf-8")
    os.replace(tmp, path)
    return len(raw["data"])


def _fetch_live(user_agent: str | None) -> dict:
    import httpx

    s = get_settings()
    ua = user_agent or s.user_agent
    if not ua:
        raise RuntimeError(
            "set ALPHADECK_USER_AGENT (SEC requires a declared User-Agent with contact)"
        )
    # X2 — the one-GET universe pull draws from the GLOBAL SEC budget like every other SEC request
    sec_budget(LANE_INTERACTIVE).acquire()
    resp = httpx.get(
        s.sec_company_tickers_mf_url, headers={"User-Agent": ua}, timeout=s.http_timeout_s
    )
    resp.raise_for_status()
    return resp.json()
