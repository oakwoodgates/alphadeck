"""What a repair may touch in the two platform value tables, stated once for both repairs.

A row outside the data tenant is listed as ``outside_data_tenant``, never judged or written: no read
shows it. A fact the steward decided on is listed as ``steward_decision``, never judged or written:
a version a ``platform_value_decision`` names (standing or undone), a version set aside, or a share
count a standing stale-company decision was made on while it applies. Reads only.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import psycopg

from db.set_aside import active_ids_sql, has_set_aside
from domain.platform_values import TABLE_OF
from domain.scopes import DATA_TENANT_ID

OUTSIDE = "outside_data_tenant"
STEWARD = "steward_decision"

OUTSIDE_WHY = (
    "not judged: outside the data tenant (tenant {tenant}) — no read shows this row; the repair writes the data "
    "tenant only"
)
STEWARD_WHY = (
    "the steward's decision: a platform_value_decision names a version of this fact (or a version is set aside, "
    "or a standing stale-company decision was made on it) — never judged, never written by a repair"
)

# The share-count versions a STANDING stale-company decision was made on while it still applies: its newest row that
# is not a reopen and that no reopen names (``stale_company_repo.standing``), with no share-count version of the
# company written after it (``platform_values.stale.applies``). A module constant.
_STALE_DECISION_COUNTS = (
    "SELECT d.count_fact_id FROM ("
    "  SELECT DISTINCT ON (security_id) * FROM stale_company_decision s"
    "  WHERE s.tenant_id = %s AND s.action <> 'reopen'"
    "  AND NOT EXISTS (SELECT 1 FROM stale_company_decision r WHERE r.revokes = s.id)"
    "  ORDER BY security_id, recorded_at DESC, id DESC"
    ") d WHERE d.count_fact_id IS NOT NULL AND NOT EXISTS ("
    "  SELECT 1 FROM fact_shares_outstanding f WHERE f.tenant_id = d.tenant_id AND f.security_id = d.security_id"
    "  AND f.recorded_at > d.recorded_at)"
)

_TYPE_OF: dict[str, str] = {table: fact_type for fact_type, table in TABLE_OF.items()}


def outside_data_tenant(tenant_id: UUID) -> bool:
    """Is a stored row outside the data tenant (listed, never judged, never written)?"""
    return tenant_id != DATA_TENANT_ID


def steward_named_ids(conn: psycopg.Connection, table: str) -> set[UUID]:
    """The ids of ``table``'s versions that are the steward's: every version a ``platform_value_decision`` names
    (standing or undone), every version set aside now and, for share counts, every version a standing stale-company
    decision was made on while it applies. ``table`` is one of the two platform value tables.
    """
    fact_type = _TYPE_OF[table]
    with conn.cursor() as cur:
        cur.execute(
            "SELECT fact_id FROM platform_value_decision WHERE fact_type = %s AND fact_id IS NOT NULL",
            (fact_type,),
        )
        ids = {_first(r) for r in cur.fetchall()}
        if has_set_aside(table):
            cur.execute(active_ids_sql(table))
            ids |= {_first(r) for r in cur.fetchall()}
        if fact_type == "shares_outstanding":
            cur.execute(_STALE_DECISION_COUNTS, (DATA_TENANT_ID,))
            ids |= {_first(r) for r in cur.fetchall()}
    return ids


def is_stewards(versions: list[dict[str, Any]], named: set[UUID]) -> bool:
    """Is a fact (its stored versions) the steward's: does any version appear in ``named``?"""
    return any(v["id"] in named for v in versions)


def _first(row: Any) -> UUID:
    return next(iter(row.values())) if isinstance(row, dict) else row[0]


__all__ = [
    "OUTSIDE",
    "OUTSIDE_WHY",
    "STEWARD",
    "STEWARD_WHY",
    "is_stewards",
    "outside_data_tenant",
    "steward_named_ids",
]
