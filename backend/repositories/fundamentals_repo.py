"""Reads of ``fact_fundamentals`` (DATA scope, ``domain/scopes.py``) that no other module owns.

``with_stored_rows`` answers one question for the fundamentals data flags and Admin's "Nightly issues": which of
these companies has ANY stored fundamentals row, so a company whose SEC companyfacts now 404 on every recent pass is
told apart from one that never had any (``pipeline.fundamentals_failures.newly_missing`` / ``no_facts``). A row
does not record the CIK it came from (``accession`` is the filing's, whose prefix is often a filing agent's), so a
successor whose stored history came through a predecessor counts as having rows. SELECT only; value-free.
"""

from __future__ import annotations

from collections.abc import Iterable
from uuid import UUID

import psycopg

from domain.scopes import DATA_TENANT_ID


def with_stored_rows(
    conn: psycopg.Connection, security_ids: Iterable[UUID], *, tenant_id: UUID = DATA_TENANT_ID
) -> set[UUID]:
    """The ids among ``security_ids`` with at least one ``fact_fundamentals`` row on the data tenant. One query on
    the ``(tenant_id, security_id, ...)`` index; an empty input asks nothing."""
    ids = list(dict.fromkeys(security_ids))
    if not ids:
        return set()
    with conn.cursor() as cur:
        cur.execute(
            "SELECT DISTINCT security_id FROM fact_fundamentals "
            "WHERE tenant_id = %s AND security_id = ANY(%s)",
            (tenant_id, ids),
        )
        return {r["security_id"] for r in cur.fetchall()}
