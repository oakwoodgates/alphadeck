"""The data repair journal: one row per applied repair (and per revoke).

A repair CLI that rewrites fact history calls ``journal`` right after its own write committed; a dry
run never does. The nightly editions job reads ``pending`` and runs a repair trial when one changed
rows. Append-only. Self-contained (psycopg only), so a repair CLI in the lean image can journal
without the editions engine."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg
from psycopg.types.json import Json

from db.session import DEFAULT_TENANT_ID

ACTIONS = ("apply", "revoke")


@dataclass(frozen=True)
class RepairRow:
    """One journaled repair."""

    id: UUID
    tenant_id: UUID
    tool: str
    action: str
    applied_at: datetime
    summary: str
    rows_changed: int
    deletes: bool
    counts: dict[str, Any] = field(default_factory=dict)
    provenance: str | None = None

    def as_json(self) -> dict[str, Any]:
        return {
            "id": str(self.id),
            "tool": self.tool,
            "action": self.action,
            "applied_at": self.applied_at.isoformat(),
            "summary": self.summary,
            "rows_changed": self.rows_changed,
            "deletes": self.deletes,
            "provenance": self.provenance,
        }


def _row(r: Any) -> RepairRow:
    return RepairRow(
        id=r["id"],
        tenant_id=r["tenant_id"],
        tool=r["tool"],
        action=r["action"],
        applied_at=r["applied_at"],
        summary=r["summary"],
        rows_changed=r["rows_changed"],
        deletes=r["deletes"],
        counts=dict(r["counts"] or {}),
        provenance=r["provenance"],
    )


def journal(
    conn: psycopg.Connection,
    *,
    tool: str,
    summary: str,
    rows_changed: int,
    action: str = "apply",
    counts: Mapping[str, Any] | None = None,
    deletes: bool = False,
    provenance: str | None = None,
    tenant_id: UUID | str = DEFAULT_TENANT_ID,
) -> UUID:
    """Append one journal row and commit it. Call it only after the repair's own writes committed
    (an open transaction on ``conn`` would be committed with it). Raises on a bad ``action`` or a
    negative count; a database fault propagates."""
    if action not in ACTIONS:
        raise ValueError(f"action must be one of {ACTIONS}, got {action!r}")
    if rows_changed < 0:
        raise ValueError("rows_changed cannot be negative")
    with conn.cursor() as cur:
        cur.execute(
            """INSERT INTO data_repair
                   (tenant_id, tool, action, summary, counts, rows_changed, deletes, provenance)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
               RETURNING id""",
            (
                UUID(str(tenant_id)),
                tool,
                action,
                summary,
                Json(_jsonable(dict(counts or {}))),
                int(rows_changed),
                bool(deletes),
                str(provenance) if provenance else None,
            ),
        )
        row = cur.fetchone()
    conn.commit()
    rid = row["id"] if isinstance(row, Mapping) else row[0]
    print(f"journal: data_repair {rid} ({tool} {action}, {rows_changed} row(s) changed)")
    return rid


def _jsonable(x: Any) -> Any:
    if isinstance(x, Mapping):
        return {str(k): _jsonable(v) for k, v in x.items()}
    if isinstance(x, (list, tuple, set, frozenset)):
        return [_jsonable(v) for v in x]
    if x is None or isinstance(x, (bool, int, float, str)):
        return x
    if hasattr(x, "isoformat"):
        return x.isoformat()
    return str(x)


def pending(
    conn: psycopg.Connection,
    *,
    tenant_ids: Sequence[UUID],
    after: datetime,
    through: datetime | None = None,
) -> list[RepairRow]:
    """The journaled repairs under any of ``tenant_ids`` applied after ``after`` (and at or before
    ``through``), oldest first, zero-change rows included. Pass the data tenant too: every repair
    CLI journals under it."""
    ids = list(dict.fromkeys(UUID(str(t)) for t in tenant_ids))
    if not ids:
        raise ValueError("pending needs at least one tenant")
    sql = "SELECT * FROM data_repair WHERE tenant_id = ANY(%s) AND applied_at > %s"
    params: list[Any] = [ids, after]
    if through is not None:
        sql += " AND applied_at <= %s"
        params.append(through)
    with conn.cursor() as cur:
        cur.execute(sql + " ORDER BY applied_at, seq", params)
        return [_row(r) for r in cur.fetchall()]


def count(conn: psycopg.Connection) -> int:
    with conn.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM data_repair")
        r = cur.fetchone()
    return r["n"] if isinstance(r, Mapping) else r[0]
