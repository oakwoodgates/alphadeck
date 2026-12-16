"""Ingest an exposure-purity fact: the % of a name's revenue from a named business line.

The Workbench's purity meter derives from this fact on read. ``source`` / ``source_ref`` carry the
filing segment it came from, never a model guess. Append-only; the caller owns the transaction.
"""

from __future__ import annotations

from datetime import date
from uuid import UUID

import psycopg

from db.bitemporal import append_fact
from db.change_stamp import mark_changed
from db.session import DEFAULT_TENANT_ID


def ingest_revenue_mix(
    conn: psycopg.Connection,
    security_id: UUID,
    *,
    segment_label: str,
    mix_pct: float,
    source: str,
    source_ref: str,
    event_date: date,
    note: str | None = None,
    ratified_by: str | None = None,
    vouched: str | None = None,
    tenant_id: UUID = DEFAULT_TENANT_ID,
    recorded_at=None,
) -> UUID:
    """Append a revenue-mix fact and return its id; the caller commits.

    ``mix_pct`` is the line's share of revenue (0..100). ``source_ref`` is the filing segment
    (provenance and identity). ``vouched`` ('confirmed' | 'overridden' | None) is provenance, never
    a scoring input.
    """
    values = {
        "tenant_id": tenant_id,
        "security_id": security_id,
        "segment_label": segment_label,
        "mix_pct": mix_pct,
        "source": source,
        "source_ref": source_ref,
        "note": note,
        "ratified_by": ratified_by,
        "vouched": vouched,
        "valid_from": event_date,
    }
    if recorded_at is not None:
        values["recorded_at"] = recorded_at
    fid = append_fact(conn, "fact_revenue_mix", values)
    # written outside the company write lock: move the company's change stamp (the dashboards' cache)
    mark_changed(conn, [security_id])
    return fid
