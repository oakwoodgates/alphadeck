from __future__ import annotations

import csv
import json
import math
from collections.abc import Iterable
from datetime import date, datetime, timedelta, timezone
from io import StringIO
from pathlib import Path
from uuid import UUID

import psycopg

from db.bitemporal import append_fact
from db.session import DEFAULT_TENANT_ID
from domain.coerce import to_float
from domain.settings import get_settings
from ingest import CacheMiss, write_atomic
from ingest.http import polite_get, yahoo_limiter

# Free EOD source. Stooq's free CSV is now apikey/captcha-gated, so the live default is Yahoo Finance
# (free, no key); the loader stays swappable (the PriceSource seam, docs/DATA_SOURCES.md §Prices (Yahoo)).
_DEFAULT_CACHE = Path(__file__).resolve().parents[3] / "data" / "price_cache"


def stooq_url(ticker: str) -> str:
    return f"{get_settings().stooq_base}/q/d/l/?s={ticker.lower()}.us&i=d"


def parse_stooq_csv(text: str) -> list[dict]:
    """Parse a Stooq daily CSV (Date,Open,High,Low,Close,Volume) into EOD bar rows."""
    rows: list[dict] = []
    for r in csv.DictReader(StringIO(text)):
        if not r.get("Date"):
            continue
        rows.append(
            {
                "d": date.fromisoformat(r["Date"]),
                "open": to_float(r.get("Open")),
                "high": to_float(r.get("High")),
                "low": to_float(r.get("Low")),
                "close": to_float(r.get("Close")),
                "volume": to_float(r.get("Volume")),
            }
        )
    return rows


def fetch_csv(
    ticker: str,
    *,
    cache_dir: Path | None = None,
    allow_live: bool = False,
    force_refresh: bool = False,
) -> str:
    """Cache-first Stooq CSV text for a ticker; live only behind ``allow_live``. ``force_refresh`` (live
    only) bypasses a cache hit to re-pull + overwrite — see ``fetch_eod`` for the why."""
    cache_dir = cache_dir or _DEFAULT_CACHE
    path = cache_dir / f"{ticker.upper()}.csv"
    if path.exists() and not (force_refresh and allow_live):
        return path.read_text(encoding="utf-8")
    if not allow_live:
        raise CacheMiss(f"no cached price CSV for {ticker!r} (live pulls disabled)")
    resp = polite_get(
        stooq_url(ticker), timeout=get_settings().http_timeout_s
    )  # 429/5xx backoff (D6 politeness)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(resp.text, encoding="utf-8")
    return resp.text


def yahoo_chart_url(ticker: str, range_: str = "1y") -> str:
    return (
        f"{get_settings().yahoo_chart_base}/v8/finance/chart/{ticker.upper()}"
        f"?interval=1d&range={range_}"
    )


def parse_yahoo_chart(payload: dict) -> list[dict]:
    """Parse a Yahoo Finance chart JSON payload into ascending EOD bar rows."""
    results = payload.get("chart", {}).get("result") or []
    if not results:
        return []
    result = results[0]
    ts = result.get("timestamp") or []
    quote = (result.get("indicators", {}).get("quote") or [{}])[0]
    opens = quote.get("open") or []
    highs = quote.get("high") or []
    lows = quote.get("low") or []
    closes = quote.get("close") or []
    vols = quote.get("volume") or []
    by_date: dict[date, dict] = {}
    for i, t in enumerate(ts):
        if (
            t is None
            or isinstance(t, bool)
            or not isinstance(t, (int, float))
            or not math.isfinite(t)
        ):
            continue
        close = closes[i] if i < len(closes) else None
        if (
            close is None
            or isinstance(close, bool)
            or (isinstance(close, (int, float)) and not math.isfinite(close))
        ):  # Yahoo emits nulls for half-days / gaps
            continue
        d = datetime.fromtimestamp(t, tz=timezone.utc).date()
        by_date[d] = {
            "d": d,
            "open": opens[i] if i < len(opens) else None,
            "high": highs[i] if i < len(highs) else None,
            "low": lows[i] if i < len(lows) else None,
            "close": close,
            "volume": vols[i] if i < len(vols) else None,
        }
    return [by_date[d] for d in sorted(by_date)]


def fetch_eod(
    ticker: str,
    *,
    cache_dir: Path | None = None,
    allow_live: bool = False,
    range_: str = "1y",
    force_refresh: bool = False,
) -> list[dict]:
    """Cache-first EOD bars from Yahoo Finance (free, no key). Live only behind ``allow_live``.

    ``force_refresh`` (meaningful ONLY together with ``allow_live``) bypasses a cache hit to re-pull live and
    OVERWRITE the cache. The recurring/daily ingest sets it so the cron gets NEW bars instead of a frozen
    cache hit; the dev / ``--no-live`` path leaves it ``False`` and stays cache-first (and is honored even if
    ``force_refresh`` is set — no network without ``allow_live``). A cache MISS always fetches, so a new
    name's first ingest is fresh regardless."""
    cache_dir = cache_dir or _DEFAULT_CACHE
    path = cache_dir / f"{ticker.upper()}.yahoo.json"
    if path.exists() and not (force_refresh and allow_live):
        return parse_yahoo_chart(json.loads(path.read_text(encoding="utf-8")))
    if not allow_live:
        raise CacheMiss(f"no cached EOD for {ticker!r} (live pulls disabled)")
    gate = (
        yahoo_limiter()
    )  # X7 — the process-wide Yahoo token bucket (the fetch-ahead runs several pulls at once)
    resp = polite_get(  # 429/5xx backoff (D6 politeness), jittered; a 429 pauses every puller (X7)
        yahoo_chart_url(ticker, range_),
        timeout=30,
        headers={"User-Agent": "Mozilla/5.0 (Alpha Deck research)"},
        pre=gate.acquire,
        jitter=True,
        on_throttle=gate.penalize,
    )
    write_atomic(path, resp.text)  # a concurrent reader never sees a half-written series
    return parse_yahoo_chart(resp.json())


def ingest_prices(
    conn: psycopg.Connection,
    security_id: UUID,
    rows: list[dict],
    *,
    tenant_id: UUID = DEFAULT_TENANT_ID,
    recorded_at=None,
) -> int:
    """Append EOD bars to ``fact_price_eod`` (append-only); the caller owns the transaction (no
    commit here). Returns the count appended."""
    count = 0
    for r in rows:
        values = {
            "tenant_id": tenant_id,
            "security_id": security_id,
            "d": r["d"],
            "open": r["open"],
            "high": r["high"],
            "low": r["low"],
            "close": r["close"],
            "volume": r["volume"],
            "valid_from": r["d"],
        }
        if recorded_at is not None:
            values["recorded_at"] = recorded_at
        append_fact(conn, "fact_price_eod", values)
        count += 1
    return count


def ingest_prices_backfill(
    conn: psycopg.Connection,
    security_id: UUID,
    rows: list[dict],
    *,
    tenant_id: UUID = DEFAULT_TENANT_ID,
) -> int:
    """Append EOD bars stamping BOTH bitemporal axes at the bar date ``d`` — the RETIRED historical
    backfill stamp (Signals R17 / plan A.2): ``valid_from = d`` (event time) AND ``recorded_at = d 00:00
    UTC`` (transaction time), so a read pinned in the past sees each bar on its own date. Returns the count
    appended; the caller owns the transaction. Reuses ``ingest_prices`` per bar so the exact column mapping
    (OHLCV + ``valid_from = d``) stays in one place.

    NO PRODUCTION CALLER (2026-10-21). Its last one, the benchmark CLI (``python -m
    pipeline.ingest_benchmarks``), now stamps ``now`` like every other writer: a backdated stamp claims a
    close was known before its session settled (``d 00:00 UTC`` is the evening BEFORE the session in market
    time), which the operator's "no backdated recorded_at" bar rules out and the self-audit's
    ``no_unsettled_bars`` check pages on. The nightly benchmark leg used it until D1 (2026-10-16), stamping
    every nightly SPY/IWM bar ~26.5 h before it was ingested — 2,598 such rows remain on prod, history.
    KEPT for the TEST FIXTURES that reproduce exactly that history (the pre-D1 SPY/IWM rows prod still
    holds) or seed a past-dated tape a pinned read must see (``tests/app/test_theses_api.py``,
    ``tests/pipeline/test_backfill.py``, ``test_ingest_benchmarks.py``,
    ``test_repair_benchmark_bars.py``, ``test_settle_audit.py``). ``tests/pipeline/test_ingest_benchmarks.py``
    pins that no production module calls it."""
    count = 0
    for r in rows:
        d = r["d"]
        count += ingest_prices(
            conn,
            security_id,
            [r],
            tenant_id=tenant_id,
            recorded_at=datetime(d.year, d.month, d.day, tzinfo=timezone.utc),
        )
    return count


def stored_bars(
    conn: psycopg.Connection, security_id: UUID, *, tenant_id: UUID = DEFAULT_TENANT_ID
) -> dict[date, dict]:
    """The latest stored VERSION per bar date — the re-version pass's compare basis. DISTINCT ON (d)
    with newest ``recorded_at`` winning: the SAME dedup the bitemporal as-of read applies, so the
    compare sees exactly what the detectors would."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT DISTINCT ON (d) d, close, volume FROM fact_price_eod "
            "WHERE tenant_id = %s AND security_id = %s ORDER BY d, recorded_at DESC",
            (tenant_id, security_id),
        )
        return {r["d"]: r for r in cur.fetchall()}


def stored_rows(
    conn: psycopg.Connection, security_id: UUID, *, tenant_id: UUID = DEFAULT_TENANT_ID
) -> list[dict]:
    """The latest stored version per bar date with every field and its ``recorded_at`` (the as-of read's pick,
    ``recorded_at DESC, id DESC``; numerics stay Decimal) — what a first night rescales from the store and
    what its provenance names as the old value."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT DISTINCT ON (d) d, open, high, low, close, volume, recorded_at FROM fact_price_eod "
            "WHERE tenant_id = %s AND security_id = %s ORDER BY d, recorded_at DESC, id DESC",
            (tenant_id, security_id),
        )
        return [dict(r) for r in cur.fetchall()]


def bar_versions(
    conn: psycopg.Connection,
    security_id: UUID,
    dates: Iterable[date],
    *,
    tenant_id: UUID = DEFAULT_TENANT_ID,
) -> dict[date, list[dict]]:
    """EVERY stored version of the given bar dates, oldest first (``recorded_at`` ascending) — the revert
    test's history (Q11 / T5): a version other than the last is SUPERSEDED. The last one is the same pick
    ``stored_bars`` makes (``(d, recorded_at)`` is unique per security). One query for the whole set.
    """
    ds = sorted(set(dates))
    if not ds:
        return {}
    out: dict[date, list[dict]] = {}
    with conn.cursor() as cur:
        cur.execute(
            "SELECT d, close, volume FROM fact_price_eod "
            "WHERE tenant_id = %s AND security_id = %s AND d = ANY(%s) ORDER BY d, recorded_at, id",
            (tenant_id, security_id, ds),
        )
        for r in cur.fetchall():
            out.setdefault(r["d"], []).append(r)
    return out


def latest_bar_date(
    conn: psycopg.Connection, security_id: UUID, *, tenant_id: UUID = DEFAULT_TENANT_ID
) -> date | None:
    """The most-recent EOD bar date already stored for (tenant, security), or ``None`` if there are none.

    The per-thesis ingest appends ONLY bars newer than this, so a re-run of an already-current name writes
    NOTHING — the append-only table never silently grows on re-ingest (the read dedups; this stops the
    write). A plain ``MAX`` is unaffected by duplicate versions of a date (they share ``d``)."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT max(d) AS d FROM fact_price_eod WHERE tenant_id = %s AND security_id = %s",
            (tenant_id, security_id),
        )
        return cur.fetchone()["d"]


def recent_distinct_bar_counts(
    conn: psycopg.Connection,
    security_ids: Iterable[UUID],
    *,
    asof: date,
    tenant_id: UUID = DEFAULT_TENANT_ID,
    window_days: int = 365,
) -> dict[UUID, int]:
    """Map each security id -> its count of DISTINCT stored bar-dates within the trailing ``window_days``
    ending at ``asof`` — the thin-history measure (a date counts ONCE regardless of re-versions; ``d <= asof``
    keeps it no-lookahead, so a scored view at ``asof`` sees only tape knowable then). Ids with no bars in
    the window are OMITTED (the caller reads a missing id as 0 — a genuinely-uncovered name). Batched so the
    scored view + the backfill sweep pay one query, not one per name."""
    ids = list({sid for sid in security_ids})
    if not ids:
        return {}
    since = asof - timedelta(days=window_days)
    with conn.cursor() as cur:
        cur.execute(
            "SELECT security_id, count(DISTINCT d) AS n FROM fact_price_eod "
            "WHERE tenant_id = %s AND security_id = ANY(%s) AND d > %s AND d <= %s "
            "GROUP BY security_id",
            (tenant_id, ids, since, asof),
        )
        return {r["security_id"]: r["n"] for r in cur.fetchall()}


def recent_distinct_bar_count(
    conn: psycopg.Connection,
    security_id: UUID,
    *,
    asof: date,
    tenant_id: UUID = DEFAULT_TENANT_ID,
    window_days: int = 365,
) -> int:
    """The single-security form of ``recent_distinct_bar_counts`` (0 when no bars fall in the window)."""
    return recent_distinct_bar_counts(
        conn, [security_id], asof=asof, tenant_id=tenant_id, window_days=window_days
    ).get(security_id, 0)
