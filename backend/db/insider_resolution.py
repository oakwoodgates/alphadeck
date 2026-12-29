"""The Postgres side of the insider-amendment resolution: load what an as-of read of
``fact_insider_txn`` can see of the 4/A tables for the pure resolver
(``domain.insider_amendments``), the twin of ``replay.pit``'s DuckDB loader.

Every input is gated on its own transaction time (``recorded_at <= known_at``), or on the public
clock on its public instant (``db.public_clock.aux_public_sql``). The CIK set is identity
(``securities.cik_lineage``), never as-of. The resolver's order stays ``recorded_at``."""

from __future__ import annotations

from collections.abc import Collection, Sequence
from datetime import datetime
from uuid import UUID

import psycopg
from psycopg import sql

from db.public_clock import Clock, aux_public_sql, hold_select_sql, public_params
from domain.insider_amendments import ResolutionInputs, group_inputs
from domain.scopes import as_tenants
from securities.cik_lineage import STANDING_PREDECESSOR_SQL

RESOLVED_TABLE = "fact_insider_txn"


def _gate(table: str, clock: Clock) -> sql.Composable:
    """The transaction-axis gate of one aux table: ``recorded_at`` on the record clock, the row's public
    instant on the public one."""
    if clock == "public":
        return sql.SQL("{} <= %(k)s").format(aux_public_sql(table, alias=table))
    return sql.SQL("recorded_at <= %(k)s")


def load_own_ciks(
    conn: psycopg.Connection,
    security_ids: Collection[UUID],
    *,
    tenant_id: UUID | Sequence[UUID],
) -> list[tuple[UUID, str]]:
    """Each security's CIK lineage as ``(security_id, cik)``, the resolver's ``own_ciks``: the CIKs a
    row's issuer may carry and still be this company."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT id AS security_id, cik FROM security_master "
            "WHERE tenant_id = ANY(%(t)s) AND id = ANY(%(ids)s) AND cik IS NOT NULL "
            # the standing predecessors: the prior CIK of a successor-CIK adopt and a confirmed
            # predecessor link, each only while no undo reverses it (an undone adopt's or link's
            # filings leave the read; the rows stay stored). Rule
            # 2026-12-undone-cik-adopt-leaves-insider-read
            "UNION SELECT l.security_id, l.cik FROM (" + STANDING_PREDECESSOR_SQL + ") l "
            "WHERE l.tenant_id = ANY(%(t)s) AND l.security_id = ANY(%(ids)s)",
            {"t": list(as_tenants(tenant_id)), "ids": list(security_ids)},
        )
        return [(r["security_id"], r["cik"]) for r in cur.fetchall()]


def load_inputs(
    conn: psycopg.Connection,
    security_ids: Collection[UUID],
    *,
    known_at: datetime,
    tenant_id: UUID | Sequence[UUID],
    clock: Clock = "record",
) -> ResolutionInputs:
    """Every 4/A record, link and decision of ``security_ids`` visible at ``known_at`` on ``clock``,
    plus each security's CIK lineage, every Form 4 hold and every steward decision about one. Every
    table read here is DATA: ``tenant_id`` is the data tenant (one id or a list)."""
    ids = list(dict.fromkeys(security_ids))
    if not ids:
        return ResolutionInputs()
    p = {"t": list(as_tenants(tenant_id)), "ids": ids, "k": known_at, **public_params()}
    with conn.cursor() as cur:
        cur.execute(
            # remarks + footnotes: the filer's own words the composition reads (a SUPERSEDE / FIX / ADD
            # sentence — ``domain.insider_amendments.compose_statements``)
            sql.SQL(
                "SELECT id, tenant_id, security_id, accession, rows, accepted, filed, remarks, footnotes, "
                "recorded_at FROM insider_amendment "
                "WHERE tenant_id = ANY(%(t)s) AND security_id = ANY(%(ids)s) AND {gate}"
            ).format(gate=_gate("insider_amendment", clock)),
            p,
        )
        amendments = cur.fetchall()
        cur.execute(
            sql.SQL(
                "SELECT id, security_id, amendment_accession, original_accessions, voided_accessions, "
                "candidate_accessions, method, disposition, status, accepted, recorded_at "
                "FROM insider_amendment_link "
                "WHERE tenant_id = ANY(%(t)s) AND security_id = ANY(%(ids)s) AND {gate}"
            ).format(gate=_gate("insider_amendment_link", clock)),
            p,
        )
        links = cur.fetchall()
        cur.execute(
            sql.SQL(
                "SELECT id, security_id, amendment_accession, action, disposition, original_accessions, "
                "replaced_rows, voided_accessions, revokes, recorded_at "
                "FROM insider_amendment_decision "
                "WHERE tenant_id = ANY(%(t)s) AND security_id = ANY(%(ids)s) AND {gate}"
            ).format(gate=_gate("insider_amendment_decision", clock)),
            p,
        )
        decisions = cur.fetchall()
        # rule 2026-11-insider-rows-dated-after-filing — the Form 4 holds (0082) and the steward's decisions
        # about them (0083): a hold counts from its filing's acceptance on the public clock (else when we held
        # it), a decision from when the steward made it. ``accepted`` is the RESOLVED acceptance (rule
        # 2026-11-held-row-reads-its-filings-acceptance: the hold's own, else its filing's stored one)
        cur.execute(
            sql.SQL(
                "SELECT {cols} FROM insider_txn_hold "
                "WHERE tenant_id = ANY(%(t)s) AND security_id = ANY(%(ids)s) AND form = '4' AND {gate}"
            ).format(
                cols=hold_select_sql("insider_txn_hold"), gate=_gate("insider_txn_hold", clock)
            ),
            p,
        )
        holds = cur.fetchall()
        cur.execute(
            sql.SQL(
                "SELECT id, security_id, accession, txn_seq, form, action, ratified_date, revokes, "
                "recorded_at FROM insider_txn_hold_decision "
                "WHERE tenant_id = ANY(%(t)s) AND security_id = ANY(%(ids)s) AND form = '4' AND {gate}"
            ).format(gate=_gate("insider_txn_hold_decision", clock)),
            p,
        )
        hold_decisions = cur.fetchall()
    ciks = load_own_ciks(conn, ids, tenant_id=tenant_id)
    return group_inputs(amendments, links, decisions, ciks, holds, hold_decisions)
