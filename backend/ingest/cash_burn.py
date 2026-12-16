"""Ingest a cash + quarterly-burn fact, the basis for the Workbench's cash-runway meter.

Runway is derived on read. ``source_ref`` is the filing the figures came from, never a model guess.
Append-only; the caller owns the transaction.
"""

from __future__ import annotations

from datetime import date
from uuid import UUID

import psycopg

from db.bitemporal import append_fact
from db.change_stamp import mark_changed
from db.session import DEFAULT_TENANT_ID
from domain.scopes import require_write_tenant


def ingest_cash_burn(
    conn: psycopg.Connection,
    security_id: UUID,
    *,
    cash_usd: float,
    quarterly_burn_usd: float,
    source: str,
    source_ref: str,
    event_date: date,
    note: str | None = None,
    currency: str | None = None,
    investments_usd: float | None = None,
    ytd_quarterly_burn_usd: float | None = None,
    ytd_burn_days: int | None = None,
    ratified_by: str | None = None,
    vouched: str | None = None,
    tenant_id: UUID = DEFAULT_TENANT_ID,
    recorded_at=None,
) -> UUID:
    """Append a cash + quarterly-burn fact and return its id; the caller commits.

    ``quarterly_burn_usd <= 0`` means cash-positive. ``currency`` is the statement's ISO code (None:
    not recorded, never assumed USD). ``investments_usd`` is the part already inside ``cash_usd``.
    ``ytd_quarterly_burn_usd`` / ``ytd_burn_days`` are the year-to-date pace per quarter and its
    span. ``vouched`` and these extras are display provenance, never a scoring input.
    """
    # platform data (V2, domain.scopes): the data tenant only, refused before any write
    require_write_tenant("fact_cash_burn", tenant_id)
    values = {
        "tenant_id": tenant_id,
        "security_id": security_id,
        "cash_usd": cash_usd,
        "quarterly_burn_usd": quarterly_burn_usd,
        "currency": currency,
        "investments_usd": investments_usd,
        "ytd_quarterly_burn_usd": ytd_quarterly_burn_usd,
        "ytd_burn_days": ytd_burn_days,
        "source": source,
        "source_ref": source_ref,
        "note": note,
        "ratified_by": ratified_by,
        "vouched": vouched,
        "valid_from": event_date,
    }
    if recorded_at is not None:
        values["recorded_at"] = recorded_at
    fid = append_fact(conn, "fact_cash_burn", values)
    # written outside the company write lock: move the company's change stamp (the dashboards' cache)
    mark_changed(conn, [security_id])
    return fid
