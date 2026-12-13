"""The STALE COMPANY store (migration 0232): the steward's append-only rows on why a company's share count is old or
missing, and the stored filing-index rows a machine proposal reads (``docs/STALE_COMPANIES.md``).

Data tenant only (``domain.scopes``). Value-free: it stores and returns rows and decides nothing. The rules live in
``platform_values.stale`` (pure); the one writer is ``platform_values.steward`` (``stale_decide``, ``stale_reopen``),
which holds the company write lock and owns the transaction (no commit here). Order is total everywhere
(``recorded_at``, then ``id``).
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date
from typing import Any
from uuid import UUID

import psycopg

from domain.scopes import DATA_TENANT_ID, require_write_tenant

TABLE = "stale_company_decision"

# The columns a writer sets (``id``, ``tenant_id`` and ``recorded_at`` are the store's own).
COLUMNS: tuple[str, ...] = (
    "security_id",
    "action",
    "reason",
    "count_fact_id",
    "count_valid_from",
    "evidence_form",
    "evidence_filed",
    "evidence_accession",
    "evidence_url",
    "successor_security_id",
    "successor_ticker",
    "successor_cik",
    "note",
    "decided_by",
    "revokes",
)


def _all(conn: psycopg.Connection, query: str, params: Any) -> list[dict]:
    with conn.cursor() as cur:
        cur.execute(query, params)
        return [dict(r) for r in cur.fetchall()]


def append(conn: psycopg.Connection, **values: Any) -> dict:
    """Append one row (the keys of ``COLUMNS``; the others default to NULL) under the data tenant and return it. The
    table refuses a bad shape (its checks, the reopen trigger, one reopen per row); no rule is checked here.
    """
    require_write_tenant(TABLE, DATA_TENANT_ID)
    unknown = set(values) - set(COLUMNS)
    if unknown:
        raise ValueError(f"not a column of {TABLE}: {sorted(unknown)}")
    cols = ["tenant_id", *COLUMNS]
    row = {"tenant_id": DATA_TENANT_ID, **{c: values.get(c) for c in COLUMNS}}
    with conn.cursor() as cur:
        cur.execute(
            f"INSERT INTO {TABLE} ({', '.join(cols)}) "  # noqa: S608 — module constants
            f"VALUES ({', '.join(['%s'] * len(cols))}) RETURNING *",
            tuple(row[c] for c in cols),
        )
        out = cur.fetchone()
    assert out is not None
    return dict(out)


def row(conn: psycopg.Connection, decision_id: UUID) -> dict | None:
    """One row by id (data tenant), or None."""
    rows = _all(
        conn,
        f"SELECT * FROM {TABLE} WHERE tenant_id = %s AND id = %s",  # noqa: S608 — module constant
        (DATA_TENANT_ID, decision_id),
    )
    return rows[0] if rows else None


def standing(conn: psycopg.Connection, security_ids: Iterable[UUID]) -> dict[UUID, dict]:
    """``{security_id: its STANDING row}``: the newest row that is not a ``reopen`` and that no ``reopen`` names, so
    a reopen restores the row before it (WB#1). Each row carries ``last_count_write``: the newest ``recorded_at`` of
    any stored share-count version of the company (set-aside and undone versions included), None with none; the
    caller ends a row when a count was written after it (``platform_values.stale.applies``). ONE query, whatever
    the number of ids."""
    ids = list(dict.fromkeys(security_ids))
    rows = _all(
        conn,
        f"SELECT DISTINCT ON (d.security_id) d.*, "  # noqa: S608 — module constant
        "(SELECT max(f.recorded_at) FROM fact_shares_outstanding f "
        " WHERE f.tenant_id = d.tenant_id AND f.security_id = d.security_id) AS last_count_write "
        f"FROM {TABLE} d WHERE d.tenant_id = %s AND d.security_id = ANY(%s) AND d.action <> 'reopen' "
        f"AND NOT EXISTS (SELECT 1 FROM {TABLE} r WHERE r.revokes = d.id) "
        "ORDER BY d.security_id, d.recorded_at DESC, d.id DESC",
        (DATA_TENANT_ID, ids),
    )
    return {r["security_id"]: r for r in rows}


def companies_with_rows(conn: psycopg.Connection) -> list[UUID]:
    """Every company with at least one row, in id order. One query."""
    rows = _all(
        conn,
        f"SELECT DISTINCT security_id FROM {TABLE} WHERE tenant_id = %s "  # noqa: S608 — module constant
        "ORDER BY security_id",
        (DATA_TENANT_ID,),
    )
    return [r["security_id"] for r in rows]


def history(conn: psycopg.Connection, security_ids: Iterable[UUID]) -> dict[UUID, list[dict]]:
    """``{security_id: every row, newest first}``. ONE query."""
    ids = list(dict.fromkeys(security_ids))
    out: dict[UUID, list[dict]] = {}
    for r in _all(
        conn,
        f"SELECT * FROM {TABLE} WHERE tenant_id = %s AND security_id = ANY(%s) "  # noqa: S608
        "ORDER BY security_id, recorded_at DESC, id DESC",
        (DATA_TENANT_ID, ids),
    ):
        out.setdefault(r["security_id"], []).append(r)
    return out


def ending_filings(
    conn: psycopg.Connection, security_ids: Iterable[UUID], forms: Iterable[str], *, today: date
) -> dict[UUID, list[dict]]:
    """``{security_id: its stored filing-index rows of ``forms``, newest filed first}``, filed on or before
    ``today``: the company's submissions index as the nightly legs already stored it (``fact_filing_index``,
    insert-only; no SEC request). One row per accession. ONE query."""
    ids = list(dict.fromkeys(security_ids))
    out: dict[UUID, list[dict]] = {}
    for r in _all(
        conn,
        "SELECT DISTINCT ON (security_id, accession) security_id, form, filed, accession, source_ref "
        "FROM fact_filing_index WHERE tenant_id = %s AND security_id = ANY(%s) AND form = ANY(%s) "
        "AND filed <= %s ORDER BY security_id, accession, recorded_at, id",
        (DATA_TENANT_ID, ids, sorted(set(forms)), today),
    ):
        out.setdefault(r["security_id"], []).append(r)
    for rows in out.values():
        rows.sort(key=lambda r: (r["filed"], r["accession"]), reverse=True)
    return out


def no_current_count_companies(
    conn: psycopg.Connection, flag: str, security_ids: Iterable[UUID] | None = None
) -> list[UUID]:
    """The companies whose NEWEST share-count FLAG candidate carries ``flag`` (the extractor's
    ``no-current-sec-count``): the caller reads their states and keeps those with no count shown. A newer "nothing"
    (a failed read) does not hide it, the state's rule (``domain.platform_values.open_flag``). With
    ``security_ids``, only those companies: the Stale tab's population and the steward's stale check
    (``platform_values.steward._is_stale``) share this one definition. One query.
    """
    where, params = "", [DATA_TENANT_ID]
    if security_ids is not None:
        where = "AND security_id = ANY(%s) "
        params.append(list(dict.fromkeys(security_ids)))
    rows = _all(
        conn,
        "SELECT security_id FROM (SELECT DISTINCT ON (security_id) security_id, flags "
        "FROM extraction_candidate WHERE tenant_id = %s AND fact_type = 'shares_outstanding' "
        f"AND outcome = 'flag' {where}"
        "ORDER BY security_id, recorded_at DESC, id DESC) c WHERE %s = ANY(c.flags) ORDER BY security_id",
        (*params, flag),
    )
    return [r["security_id"] for r in rows]


def master_matches(
    conn: psycopg.Connection, *, ticker: str | None, cik: str | None
) -> tuple[list[UUID], list[UUID]]:
    """The security-master ids (data tenant) whose ticker EQUALS ``ticker`` and whose CIK EQUALS ``cik`` (each as
    given; ``[]`` when not given). Exact equality only: never a fuzzy match (invariant 11). Two queries at most.
    """
    by_ticker: list[UUID] = []
    by_cik: list[UUID] = []
    if ticker:
        by_ticker = [
            r["id"]
            for r in _all(
                conn,
                "SELECT id FROM security_master WHERE tenant_id = %s AND ticker = %s ORDER BY id",
                (DATA_TENANT_ID, ticker),
            )
        ]
    if cik:
        by_cik = [
            r["id"]
            for r in _all(
                conn,
                "SELECT id FROM security_master WHERE tenant_id = %s AND cik = %s ORDER BY id",
                (DATA_TENANT_ID, cik),
            )
        ]
    return by_ticker, by_cik


__all__ = [
    "COLUMNS",
    "TABLE",
    "append",
    "companies_with_rows",
    "ending_filings",
    "history",
    "master_matches",
    "standing",
    "no_current_count_companies",
    "row",
]
