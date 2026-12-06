"""The VENDOR SHARE READING store (migration 0230): a second source's share count per company, steward evidence.

Every read and write here is the DATA tenant's (``domain.scopes``): a reading is platform evidence, one record per
company for everyone. The table is append-only (``no_update``), one reading per (company, vendor, market day of the
read); this module offers no edit and no delete, and ``append_reading`` calls ``require_write_tenant`` before it
writes. No commit here: the caller owns the transaction. Value-free: it stores and returns rows; the comparison
lives in ``platform_values.vendor_check``. A reading is never a platform value and nothing on the call path reads it.

The second table here is the VENDOR FILING SEARCH (migration 0231, at the foot of the module): where the vendor's
count appears in the company's own SEC filings, one append-only row per (company, vendor, vendor count), under the
same rules.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from datetime import date
from decimal import Decimal
from typing import Any
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from domain.scopes import DATA_TENANT_ID, require_write_tenant

READING_TABLE = "vendor_share_reading"
VENDOR_MASSIVE = "massive"


def append_reading(
    conn: psycopg.Connection,
    *,
    security_id: UUID,
    symbol: str,
    read_on: date,
    listed: bool,
    type: str | None = None,  # noqa: A002 — the column's (and the vendor's) name
    active: bool | None = None,
    weighted_shares: Decimal | int | None = None,
    vendor: str = VENDOR_MASSIVE,
    tenant_id: UUID = DATA_TENANT_ID,
) -> bool:
    """Append one reading (no commit). ``True`` = a row was written; ``False`` = the company already has a reading
    of this vendor for ``read_on`` and nothing was written (the first reading of a day stands). Refuses a tenant
    other than the data tenant (``ValueError``) before writing; the table's checks refuse a bad shape (an unknown
    vendor, a count not above zero, a field on a symbol the vendor does not list)."""
    require_write_tenant(READING_TABLE, tenant_id)
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO vendor_share_reading "
            "(tenant_id, security_id, vendor, symbol, read_on, listed, type, active, weighted_shares) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) "
            "ON CONFLICT ON CONSTRAINT vendor_share_reading_one_per_day DO NOTHING RETURNING id",
            (
                tenant_id,
                security_id,
                vendor,
                symbol,
                read_on,
                listed,
                type,
                active,
                weighted_shares,
            ),
        )
        return cur.fetchone() is not None


def latest_readings(
    conn: psycopg.Connection, security_ids: Iterable[UUID], *, vendor: str = VENDOR_MASSIVE
) -> dict[UUID, dict[str, Any]]:
    """``{security_id: reading}``: each company's LATEST reading of ``vendor`` (the newest ``read_on``; a company
    with none is absent). Data tenant. One query."""
    ids = list(dict.fromkeys(security_ids))
    if not ids:
        return {}
    with conn.cursor() as cur:
        cur.execute(
            "SELECT DISTINCT ON (security_id) * FROM vendor_share_reading "
            "WHERE tenant_id = %s AND vendor = %s AND security_id = ANY(%s) "
            "ORDER BY security_id, read_on DESC, recorded_at DESC, id DESC",
            (DATA_TENANT_ID, vendor, ids),
        )
        return {r["security_id"]: dict(r) for r in cur.fetchall()}


# --- the vendor filing search (migration 0231) ----------------------------------------------------------------
# Where a vendor's count appears in the company's own SEC filings: one append-only row per (company, vendor,
# vendor count). Steward evidence, like a reading: a hit says the digits appear in a document, never that they
# are a share count. Written by ``pipeline/vendor_share_filing_search.py`` only.

FILING_SEARCH_TABLE = "vendor_share_filing_search"
SEARCH_FOUND = "found"
SEARCH_NOT_FOUND = "not_found"
SEARCH_NOT_SEARCHED = "not_searched"


def append_filing_search(
    conn: psycopg.Connection,
    *,
    security_id: UUID,
    searched_count: Decimal | int,
    searched_text: str,
    status: str,
    cik: str | None = None,
    reason: str | None = None,
    total_hits: int | None = None,
    hits: Sequence[Mapping[str, Any]] = (),
    vendor: str = VENDOR_MASSIVE,
    tenant_id: UUID = DATA_TENANT_ID,
) -> bool:
    """Append one search (no commit). ``True`` = a row was written; ``False`` = this company's count of this vendor
    was already searched and nothing was written (the first answer stands). Refuses a tenant other than the data
    tenant (``ValueError``) before writing; the table's checks refuse a bad shape (``found`` with no hit,
    ``not_found`` with one, ``not_searched`` with no reason)."""
    require_write_tenant(FILING_SEARCH_TABLE, tenant_id)
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO vendor_share_filing_search "
            "(tenant_id, security_id, vendor, searched_count, searched_text, cik, status, reason, total_hits, "
            "hits) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
            "ON CONFLICT ON CONSTRAINT vendor_share_filing_search_one_per_count DO NOTHING RETURNING id",
            (
                tenant_id,
                security_id,
                vendor,
                searched_count,
                searched_text,
                cik,
                status,
                reason,
                total_hits,
                Jsonb([dict(h) for h in hits]),
            ),
        )
        return cur.fetchone() is not None


def filing_searches(
    conn: psycopg.Connection, security_ids: Iterable[UUID], *, vendor: str = VENDOR_MASSIVE
) -> dict[UUID, list[dict[str, Any]]]:
    """``{security_id: [search rows]}``: every stored search of ``vendor``'s counts for the companies (a company
    with none is absent), oldest first. Data tenant. One query."""
    ids = list(dict.fromkeys(security_ids))
    if not ids:
        return {}
    out: dict[UUID, list[dict[str, Any]]] = {}
    with conn.cursor() as cur:
        cur.execute(
            "SELECT * FROM vendor_share_filing_search "
            "WHERE tenant_id = %s AND vendor = %s AND security_id = ANY(%s) "
            "ORDER BY security_id, recorded_at, id",
            (DATA_TENANT_ID, vendor, ids),
        )
        for r in cur.fetchall():
            out.setdefault(r["security_id"], []).append(dict(r))
    return out


def search_of(
    reading: Mapping[str, Any] | None, searches: Sequence[Mapping[str, Any]]
) -> Mapping[str, Any] | None:
    """The stored search of ``reading``'s own count among a company's ``searches``, or ``None`` (no reading, no
    count on it, or that count was never searched). A search of an EARLIER count is never the answer. PURE.
    """
    if reading is None or reading.get("weighted_shares") is None:
        return None
    count = Decimal(str(reading["weighted_shares"]))
    for s in searches:
        if s["vendor"] == reading.get("vendor", VENDOR_MASSIVE) and s["searched_count"] == count:
            return s
    return None
