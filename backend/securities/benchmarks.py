"""The benchmark family: SPY and IWM as reference ``security_master`` rows.

The relative-strength column prices each basket member against a benchmark, so the benchmark's tape
lives in ``fact_price_eod`` like a member's. A benchmark is reference data, not a basket member, so
it is seeded here as idempotent master rows: ``instrument_kind='etf'``, no ``cik``. The price
backfill lives in ``pipeline.ingest_benchmarks``. ``test_relative_strength`` keeps the display
module's own ``BENCHMARKS`` tuple equal to these tickers."""

from __future__ import annotations

from datetime import date
from uuid import UUID, uuid4

import psycopg

from db.session import DEFAULT_TENANT_ID

# ticker -> registered fund name. The RS column reads these two; add a benchmark here (+ mirror the
# tuple in ``signals.display.relative_strength.BENCHMARKS``) and both the seed and ingest follow.
BENCHMARKS: dict[str, str] = {
    "SPY": "SPDR S&P 500 ETF Trust",
    "IWM": "iShares Russell 2000 ETF",
}

# the benchmark identity is knowable from inception; a fixed early valid_from keeps every historical
# bar's valid_from (= the bar date) at/after it, so the master row is never "newer" than its own tape.
_SEED_VALID_FROM = date(2000, 1, 1)


def _lookup(cur: psycopg.Cursor, tenant_id: UUID, ticker: str) -> UUID | None:
    """The benchmark row id for ``ticker`` (``instrument_kind='etf'``, newest wins), or ``None``."""
    cur.execute(
        "SELECT id FROM security_master "
        "WHERE tenant_id = %s AND ticker = %s AND instrument_kind = 'etf' "
        "ORDER BY recorded_at DESC, id DESC LIMIT 1",
        (tenant_id, ticker),
    )
    row = cur.fetchone()
    return row["id"] if row is not None else None


def benchmark_ids(
    conn: psycopg.Connection, *, tenant_id: UUID = DEFAULT_TENANT_ID
) -> dict[str, UUID]:
    """READ-ONLY twin of ``seed_benchmarks``: ``{ticker: security_id}`` for the benchmark rows that
    already exist (a missing one is simply absent — nothing is inserted). For a caller that must not
    write the master, e.g. the Q3 repair's dry run (``pipeline.repair_benchmark_bars``)."""
    out: dict[str, UUID] = {}
    with conn.cursor() as cur:
        for ticker in BENCHMARKS:
            found = _lookup(cur, tenant_id, ticker)
            if found is not None:
                out[ticker] = found
    return out


def seed_benchmarks(
    conn: psycopg.Connection,
    *,
    tenant_id: UUID = DEFAULT_TENANT_ID,
) -> dict[str, UUID]:
    """Ensure the benchmark ETF rows exist in ``tenant_id``'s master, idempotent by ``(tenant,
    ticker)``: an existing row is read back, never re-inserted. Returns ``{ticker: security_id}``.
    The caller commits."""
    out: dict[str, UUID] = {}
    with conn.cursor() as cur:
        for ticker, name in BENCHMARKS.items():
            found = _lookup(cur, tenant_id, ticker)
            if found is not None:
                out[ticker] = found
                continue  # quiet: already seeded, and returned
            sid = uuid4()
            cur.execute(
                "INSERT INTO security_master "
                "(id, tenant_id, ticker, name, instrument_kind, valid_from) "
                "VALUES (%s, %s, %s, %s, 'etf', %s)",
                (sid, tenant_id, ticker, name, _SEED_VALID_FROM),
            )
            out[ticker] = sid
    return out
