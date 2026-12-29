from __future__ import annotations

import csv
import json
import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from io import StringIO
from pathlib import Path
from uuid import UUID

import psycopg

from db.bitemporal import append_fact
from db.session import DEFAULT_TENANT_ID
from domain.coerce import to_float
from domain.settings import get_settings
from domain.trading_days import NYSE_CLOSURES
from ingest import CacheMiss, write_atomic
from ingest.http import polite_get, yahoo_limiter
from ingest.prices.bar_range import checked_range
from ingest.prices.vendor_read import refuse_protected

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
            continue  # quiet: a line with no date is not a bar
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


@dataclass(frozen=True)
class LastPrice:
    """Yahoo's last regular-session price and when it traded (aware UTC)."""

    price: float
    at: datetime


class YahooBars(list[dict]):
    """The bars of one chart answer, with the answer's last price: evidence for the tape cross-check,
    never a bar. ``last_price_unreadable`` = the answer carried one that could not be read;
    ``refused_closes`` = the days, ascending, left with no bar by a close of zero or less;
    ``refused_ranges`` = the days whose bar had a field blanked, each with why (``bar_range``)."""

    def __init__(
        self,
        bars: Iterable[dict] = (),
        *,
        last_price: LastPrice | None = None,
        last_price_unreadable: bool = False,
        refused_closes: Iterable[date] = (),
        refused_ranges: Mapping[date, str] | None = None,
    ) -> None:
        super().__init__(bars)
        self.last_price = last_price
        self.last_price_unreadable = last_price_unreadable
        self.refused_closes = tuple(refused_closes)
        self.refused_ranges = dict(refused_ranges or {})


def _last_price(meta: object) -> tuple[LastPrice | None, bool]:
    """``(last price, unreadable)`` off a chart answer's ``meta``; ``(None, False)`` when it carries none."""
    if meta is None:
        return None, False
    if not isinstance(meta, dict):
        return None, True
    price, at = meta.get("regularMarketPrice"), meta.get("regularMarketTime")
    if price is None or at is None:
        return None, False
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in (price, at)):
        return None, True
    try:
        if not (math.isfinite(price) and price > 0):
            return None, True
        return LastPrice(float(price), datetime.fromtimestamp(at, tz=timezone.utc)), False
    except (OverflowError, OSError, ValueError):  # quiet: returned as unreadable, which is counted
        return None, True


def parse_yahoo_chart(payload: dict) -> YahooBars:
    """Parse a Yahoo Finance chart JSON payload into ascending EOD bar rows. A bar with no close, or a close
    of zero or less, is left out; an open, high or low that cannot be right is blanked (``checked_range``).
    The refused days and the answer's last price ride the result (``YahooBars``)."""
    results = payload.get("chart", {}).get("result") or []
    if not results:
        return YahooBars()
    result = results[0]
    ts = result.get("timestamp") or []
    quote = (result.get("indicators", {}).get("quote") or [{}])[0]
    opens = quote.get("open") or []
    highs = quote.get("high") or []
    lows = quote.get("low") or []
    closes = quote.get("close") or []
    vols = quote.get("volume") or []
    by_date: dict[date, dict] = {}
    refused: set[date] = set()
    ranges: dict[date, str] = {}
    for i, t in enumerate(ts):
        if (
            t is None
            or isinstance(t, bool)
            or not isinstance(t, (int, float))
            or not math.isfinite(t)
        ):
            continue  # quiet: no readable day to file the bar under, so none is stored
        close = closes[i] if i < len(closes) else None
        if (
            close is None
            or isinstance(close, bool)
            or (isinstance(close, (int, float)) and not math.isfinite(close))
        ):
            continue  # quiet: Yahoo sent no close for that day, so no bar is stored; tonight's are listed by the missing-closes check
        d = datetime.fromtimestamp(t, tz=timezone.utc).date()
        if float(close) <= 0:
            refused.add(d)
            continue
        ohl = checked_range(
            opens[i] if i < len(opens) else None,
            highs[i] if i < len(highs) else None,
            lows[i] if i < len(lows) else None,
            close,
        )
        ranges.pop(d, None)  # Yahoo can send one day twice: the later bar is the one kept
        if ohl.why is not None:
            ranges[d] = ohl.why
        by_date[d] = {
            "d": d,
            "open": ohl.open,
            "high": ohl.high,
            "low": ohl.low,
            "close": close,
            "volume": vols[i] if i < len(vols) else None,
        }
    last, unreadable = _last_price(result.get("meta"))
    return YahooBars(
        (by_date[d] for d in sorted(by_date)),
        last_price=last,
        last_price_unreadable=unreadable,
        refused_closes=sorted(refused - by_date.keys()),
        refused_ranges=ranges,
    )


def fetch_eod(
    ticker: str,
    *,
    cache_dir: Path | None = None,
    allow_live: bool = False,
    range_: str = "1y",
    force_refresh: bool = False,
) -> list[dict]:
    """Cache-first EOD bars from Yahoo Finance. Live only behind ``allow_live``.

    ``force_refresh`` (only with ``allow_live``) bypasses a cache hit to re-pull and overwrite the
    cache, so the recurring ingest gets new bars. A cache miss with ``allow_live`` always fetches.
    """
    cache_dir = cache_dir or _DEFAULT_CACHE
    path = cache_dir / f"{ticker.upper()}.yahoo.json"
    if path.exists() and not (force_refresh and allow_live):
        return parse_yahoo_chart(json.loads(path.read_text(encoding="utf-8")))
    if not allow_live:
        raise CacheMiss(f"no cached EOD for {ticker!r} (live pulls disabled)")
    gate = (
        yahoo_limiter()
    )  # X7 — the process-wide Yahoo token bucket (the fetch-ahead runs several pulls at once)
    resp = polite_get(  # 429/5xx backoff, jittered; a 429 pauses every puller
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
    rescale: bool = False,
    reread: bool = False,
) -> int:
    """Append EOD bars to ``fact_price_eod`` (append-only), the one way in; the caller owns the
    transaction (no commit here). Returns the count appended. Raises ``ProtectedBar`` when a row would
    replace a protected Massive.com bar, unless the rows are the store's own bars put on another scale
    (``rescale``) or Massive.com's own newer read of them (``reread``)."""
    if not (rescale or reread):
        refuse_protected(conn, security_id, {r["d"] for r in rows}, tenant_id=tenant_id)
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
    """Append EOD bars with ``valid_from = d`` and ``recorded_at = d 00:00 UTC``; returns the count.

    Test fixtures only: a backdated ``recorded_at`` claims a close was known before its session
    settled. ``tests/pipeline/test_ingest_benchmarks.py`` pins that no production module calls it.
    """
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
    test's history: a version other than the last is SUPERSEDED. The last one is the same pick
    ``stored_bars`` makes (``(d, recorded_at)`` is unique per security). One query for the whole set.
    """
    ds = sorted(set(dates))
    if not ds:
        return {}
    out: dict[date, list[dict]] = {}
    with conn.cursor() as cur:
        cur.execute(
            "SELECT d, close, volume, recorded_at FROM fact_price_eod "
            "WHERE tenant_id = %s AND security_id = %s AND d = ANY(%s) ORDER BY d, recorded_at, id",
            (tenant_id, security_id, ds),
        )
        for r in cur.fetchall():
            out.setdefault(r["d"], []).append(r)
    return out


def latest_bar_date(
    conn: psycopg.Connection, security_id: UUID, *, tenant_id: UUID = DEFAULT_TENANT_ID
) -> date | None:
    """The newest stored EOD bar date for (tenant, security), or ``None``. The per-thesis ingest
    appends only bars newer than this, so a re-run of a current name writes nothing."""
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
    """Map each security id to its count of distinct stored bar dates in the ``window_days`` ending
    at ``asof`` (the thin-history measure; ``d <= asof``), a bar dated an NYSE closure never
    counted, as in the price reads. Ids with no bars in the window are
    omitted; read a missing id as 0. One query for the batch."""
    ids = list({sid for sid in security_ids})
    if not ids:
        return {}
    since = asof - timedelta(days=window_days)
    with conn.cursor() as cur:
        cur.execute(
            "SELECT security_id, count(DISTINCT d) AS n FROM fact_price_eod "
            "WHERE tenant_id = %s AND security_id = ANY(%s) AND d > %s AND d <= %s "
            "AND d <> ALL(%s) GROUP BY security_id",
            (tenant_id, ids, since, asof, list(NYSE_CLOSURES)),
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
