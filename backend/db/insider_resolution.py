"""The Postgres side of the insider-amendment RESOLUTION (R8-A): load what an as-of read of ``fact_insider_txn``
can see of the 4/A tables and hand it to the ONE pure resolver (``domain.insider_amendments``) — the twin of
``replay.pit``'s DuckDB loader, so the two engines resolve identically (the D3a precedent).

Every input is gated on its OWN transaction time, exactly like the fact read it resolves: an amendment, a link
or an operator decision counts iff ``recorded_at <= known_at`` — so a read pinned before tonight's link sees
the original exactly as it was stored, and a replay pinned before a ratification sees the pending state the
system actually held (#1). The CIK set (the other-issuer screen) is IDENTITY — ``security_master.cik`` plus
the T7 CIK-change log, never as-of (the ``security_cik`` precedent: the master is identity, a CIK is stable).

**On the PUBLIC clock** (``clock="public"`` — a history view; operator decision 2026-10-21) each input is
gated on its PUBLIC instant instead (``db.public_clock.aux_public_sql``): the 4/A record and the system's link
from the amendment's SEC acceptance, a SYSTEM decision from that same publication (the system's reading of a
public filing under today's rules), an OPERATOR decision from when the operator made it. The order the
resolver reads (newest link / newest standing decision) stays the honest ``recorded_at`` — so a re-link or a
re-derivation resolves to today's reading, and an operator verdict still overrules a system decision.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from datetime import datetime
from uuid import UUID

import psycopg
from psycopg import sql

from db.public_clock import Clock, aux_public_sql, hold_select_sql, public_params
from domain.insider_amendments import ResolutionInputs, group_inputs
from domain.scopes import as_tenants
from securities.cik_lineage import STANDING_LINK_SQL

RESOLVED_TABLE = "fact_insider_txn"


def _gate(table: str, clock: Clock) -> sql.Composable:
    """The transaction-axis gate of one aux table: ``recorded_at`` on the record clock, the row's public
    instant on the public one."""
    if clock == "public":
        return sql.SQL("{} <= %(k)s").format(aux_public_sql(table, alias=table))
    return sql.SQL("recorded_at <= %(k)s")


def load_inputs(
    conn: psycopg.Connection,
    security_ids: Collection[UUID],
    *,
    known_at: datetime,
    tenant_id: UUID | Sequence[UUID],
    clock: Clock = "record",
) -> ResolutionInputs:
    """Every 4/A record, link and decision of ``security_ids`` recorded at/before ``known_at`` (public by
    ``known_at`` on the public clock), plus every CIK each security has been known by, every Form 4 hold and
    every steward decision about one. Seven small reads (the tables hold ~one row per amendment / held row). Every table read here is DATA (``domain.scopes``): ``tenant_id`` is
    the data tenant (one id, or a list — ``tenant_id = ANY(...)``, the as-of read's shape)."""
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
        cur.execute(
            "SELECT id AS security_id, cik FROM security_master "
            "WHERE tenant_id = ANY(%(t)s) AND id = ANY(%(ids)s) AND cik IS NOT NULL "
            "UNION SELECT security_id, prior_cik FROM security_cik_change "
            "WHERE tenant_id = ANY(%(t)s) AND security_id = ANY(%(ids)s) AND prior_cik IS NOT NULL "
            "UNION SELECT security_id, new_cik FROM security_cik_change "
            "WHERE tenant_id = ANY(%(t)s) AND security_id = ANY(%(ids)s) AND new_cik IS NOT NULL "
            # S31 — a confirmed predecessor link (standing only: an undone link's filings leave the read)
            "UNION SELECT l.security_id, l.cik FROM (" + STANDING_LINK_SQL + ") l "
            "WHERE l.tenant_id = ANY(%(t)s) AND l.security_id = ANY(%(ids)s)",
            p,
        )
        ciks = [(r["security_id"], r["cik"]) for r in cur.fetchall()]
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
    return group_inputs(amendments, links, decisions, ciks, holds, hold_decisions)
