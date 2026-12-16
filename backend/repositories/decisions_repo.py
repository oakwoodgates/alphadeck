"""The operator-decisions log: the append-only writer and the derived-position read.

The log is the source of truth for a thesis's position: ``derived_position`` nets the non-voided
take/close events on both time axes (invariant #1), and ``effective_position`` makes any decision
row authoritative, falling back to the ``thesis.position_*`` columns only for a thesis with none.
One open position per thesis. An unpinned read bounds ``recorded_at`` by the database clock, never
the app host's."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime
from typing import Any
from uuid import UUID

import psycopg

from db.session import DEFAULT_TENANT_ID
from domain.thesis import Position, Thesis

ACTIONS = ("take", "pass", "close", "void")


def append(
    conn: psycopg.Connection,
    *,
    thesis_id: UUID,
    action: str,
    decision_date: date,
    tenant_id: UUID = DEFAULT_TENANT_ID,
    security_id: UUID | None = None,
    shares: float | None = None,
    price: float | None = None,
    reason: str | None = None,
    voids: UUID | None = None,
    call_state: str | None = None,
    call_verdict: str | None = None,
) -> dict[str, Any]:
    """Append ONE decision row and return it (the inserted row, dict — id/recorded_at included).
    Never updates or deletes (the table's no_update trigger enforces it); a mistake is corrected by a
    later ``action='void'`` append. The caller owns the transaction."""
    with conn.cursor() as cur:
        cur.execute(
            """INSERT INTO operator_decision
                   (tenant_id, thesis_id, security_id, action, decision_date, shares, price,
                    reason, voids, call_state, call_verdict)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
               RETURNING *""",
            (
                tenant_id,
                thesis_id,
                security_id,
                action,
                decision_date,
                shares,
                price,
                reason,
                voids,
                call_state,
                call_verdict,
            ),
        )
        return cur.fetchone()


def list_for_thesis(
    conn: psycopg.Connection, thesis_id: UUID, *, tenant_id: UUID = DEFAULT_TENANT_ID
) -> list[dict[str, Any]]:
    """Every decision row for a thesis, newest first (the card's history strip + inspection).
    Raw rows (dicts) — the wire layer shapes them; voided rows ride along VISIBLY (the strip grays
    them; hiding a voided row would un-tell the story the log exists to tell)."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT * FROM operator_decision WHERE thesis_id = %s AND tenant_id = %s "
            "ORDER BY seq DESC",
            (thesis_id, tenant_id),
        )
        return cur.fetchall()


def list_for_theses(
    conn: psycopg.Connection, thesis_tenants: Sequence[tuple[UUID, UUID]]
) -> dict[UUID, list[dict[str, Any]]]:
    """Batch form of ``list_for_thesis``: every decision row per thesis, newest first (``ORDER BY
    seq DESC``), scoped to each thesis's own ``tenant_id``, in ONE query. Theses with no decision rows
    map to ``[]``. Read-only."""
    pairs = list(dict.fromkeys(thesis_tenants))
    if not pairs:
        return {}
    tids = [tid for tid, _ in pairs]
    tenants = [ten for _, ten in pairs]
    out: dict[UUID, list[dict[str, Any]]] = {tid: [] for tid in tids}
    with conn.cursor() as cur:
        cur.execute(
            "SELECT d.* FROM operator_decision d "
            "JOIN unnest(%s::uuid[], %s::uuid[]) AS req(thesis_id, tenant_id) "
            "  ON d.thesis_id = req.thesis_id AND d.tenant_id = req.tenant_id "
            "ORDER BY d.thesis_id, d.seq DESC",
            (tids, tenants),
        )
        for r in cur.fetchall():
            out[r["thesis_id"]].append(r)
    return out


def derived_position(
    conn: psycopg.Connection,
    thesis_id: UUID,
    *,
    asof: date,
    known_at: datetime | None = None,
    tenant_id: UUID = DEFAULT_TENANT_ID,
) -> tuple[Position | None, bool]:
    """The log-derived position as-of: ``(position, any_rows)``. The latest non-voided take/close
    with ``decision_date <= asof`` and ``recorded_at <= known_at`` decides: a take is an open
    ``Position``, a close ``None``. ``any_rows`` is whether the thesis has any decision row at all.
    ``known_at=None`` is bounded by the database's ``clock_timestamp()``, never the host clock, so a
    row just appended is never invisible."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT * FROM operator_decision WHERE thesis_id = %s AND tenant_id = %s "
            "AND recorded_at <= COALESCE(%s::timestamptz, clock_timestamp()) ORDER BY seq",
            (thesis_id, tenant_id, known_at),
        )
        rows = cur.fetchall()
    if not rows:
        return None, False
    voided = {r["voids"] for r in rows if r["action"] == "void" and r["voids"] is not None}
    events = [
        r
        for r in rows
        if r["action"] in ("take", "close") and r["id"] not in voided and r["decision_date"] <= asof
    ]
    if not events:
        return None, True
    last = max(events, key=lambda r: (r["decision_date"], r["seq"]))
    if last["action"] == "close":
        return None, True
    return (
        Position(
            entry_price=float(last["price"]) if last["price"] is not None else None,
            opened_on=last["decision_date"],
            security_id=last["security_id"],
        ),
        True,
    )


def effective_position(
    conn: psycopg.Connection,
    thesis: Thesis,
    *,
    asof: date,
    known_at: datetime | None = None,
) -> Position | None:
    """The position the call machinery should see: the LOG when the thesis has any decision rows
    (authoritative, including net-closed → None), else the stored ``thesis.position_*`` columns
    (seed-era fallback — the HIMS demo predates the log). The thesis's own tenant scopes the read
    (same rule as ``call_for_thesis``: a loaded thesis's tenant_id is non-None)."""
    pos, any_rows = derived_position(
        conn, thesis.id, asof=asof, known_at=known_at, tenant_id=thesis.tenant_id
    )
    return pos if any_rows else thesis.position
