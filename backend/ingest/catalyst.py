from __future__ import annotations

from datetime import date
from uuid import UUID

import psycopg

from db.bitemporal import append_fact
from db.change_stamp import mark_changed
from db.session import DEFAULT_TENANT_ID
from domain.enums import CatalystType, Grade
from domain.scopes import require_write_tenant


def ingest_catalyst(
    conn: psycopg.Connection,
    security_id: UUID,
    *,
    catalyst_type: CatalystType,
    grade: Grade,
    label: str,
    source: str,
    source_ref: str,
    event_date: date,
    horizon_end: date | None = None,
    ratified_by: str | None = None,
    tenant_id: UUID = DEFAULT_TENANT_ID,
    recorded_at=None,
) -> UUID:
    """Append a catalyst-conviction fact and return its id; the caller commits.

    ``source`` / ``source_ref`` carry the real source and ``grade`` comes from a person or a
    deterministic rule, never a model. ``horizon_end`` is the catalyst's relevance horizon,
    separate from grade; None uses the default.
    """
    # platform data (V2, domain.scopes): the data tenant only, refused before any write
    require_write_tenant("fact_catalyst", tenant_id)
    values = {
        "tenant_id": tenant_id,
        "security_id": security_id,
        "catalyst_type": CatalystType(catalyst_type).value,
        "grade": Grade(grade).value,
        "label": label,
        "source": source,
        "source_ref": source_ref,
        "horizon_end": horizon_end,
        "ratified_by": ratified_by,
        "valid_from": event_date,
    }
    if recorded_at is not None:
        values["recorded_at"] = recorded_at
    fid = append_fact(conn, "fact_catalyst", values)
    # written outside the company write lock: move the company's change stamp (the dashboards' cache)
    mark_changed(conn, [security_id])
    return fid
