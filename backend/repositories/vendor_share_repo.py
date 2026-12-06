"""The VENDOR SHARE READING store (migration 0230): a second source's share count per company, steward evidence.

Every read and write here is the DATA tenant's (``domain.scopes``): a reading is platform evidence, one record per
company for everyone. The table is append-only (``no_update``), one reading per (company, vendor, market day of the
read); this module offers no edit and no delete, and ``append_reading`` calls ``require_write_tenant`` before it
writes. No commit here: the caller owns the transaction. Value-free: it stores and returns rows; the comparison
lives in ``platform_values.vendor_check``. A reading is never a platform value and nothing on the call path reads it.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date
from decimal import Decimal
from typing import Any
from uuid import UUID

import psycopg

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
