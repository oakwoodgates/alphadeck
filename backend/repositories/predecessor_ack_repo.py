"""The steward's "No link needed" on a predecessor-link row (migration 0234, S31 relevance) — the one writer of
``predecessor_link_ack`` and its reads. ``company_list_repo``'s acknowledgment is the template; the master-row lock
is ``predecessor_link_repo``'s.

One append-only table, one pair of verbs, each with an exact inverse (WB#1):

- ``acknowledge`` — "seen, no link needed", with the steward's REQUIRED reason. A FLAG, never a fix: it writes
  this table only (no master column, no lineage, no fact; no call input moves). It names the row by
  ``(security_id, member_cik, succession_accession)``, so a NEW succession report (a new accession) or a
  re-pointed CIK is a new key and the row is owed again by itself.
- ``revoke`` — append a ``revoke`` row naming the acknowledgment.

RULES:

1. Every write locks the master row ``FOR UPDATE`` first (the predecessor-link writes' lock), so two clicks on one
   name serialize, and a link and an acknowledgment of one name never interleave.
2. An acknowledgment refuses (``RepairConflict``) when the master's CIK is no longer the ``member_cik`` the pass
   saw. Idempotent: an active acknowledgment of the same key comes back unchanged.
3. A revoke applies only to an acknowledgment no revoke names; a second revoke refuses.

The caller owns the transaction (commit after a successful write; roll back on an exception).
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg
from psycopg.types.json import Json
from pydantic import BaseModel

from repositories.price_feed_repo import RepairConflict
from securities.cik_lineage import cik10

BASIS_ACK = "steward:no-predecessor"
BASIS_REVOKE = "steward:revoke"

# THE ACTIVE PREDICATE for an acknowledgment: no revoke row references it.
ACK_ACTIVE_SQL = "NOT EXISTS (SELECT 1 FROM predecessor_link_ack r WHERE r.revokes = a.id)"

AckKey = tuple[UUID, str, str]  # (security_id, member_cik as 10 digits, succession accession)

__all__ = [
    "AckKey",
    "PredecessorAck",
    "RepairConflict",
    "acknowledge",
    "active_ack_keys",
    "active_acks",
    "revoke",
]


class PredecessorAck(BaseModel):
    """One ``predecessor_link_ack`` row, as stored."""

    id: UUID
    tenant_id: UUID
    security_id: UUID
    action: str
    member_cik: str
    succession_accession: str
    reason: str
    basis: str
    actor: str
    detail: dict[str, Any] = {}
    revokes: UUID | None = None
    created_at: datetime

    @property
    def key(self) -> AckKey:
        return (self.security_id, self.member_cik, self.succession_accession)


def _lock(conn: psycopg.Connection, security_id: UUID) -> dict:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT id, tenant_id, cik, ticker FROM security_master WHERE id = %s FOR UPDATE",
            (security_id,),
        )
        row = cur.fetchone()
    if row is None:
        raise LookupError(f"security not found: {security_id}")
    return dict(row)


def active_acks(
    conn: psycopg.Connection, security_ids: Iterable[UUID] | None = None
) -> dict[AckKey, PredecessorAck]:
    """``key -> its newest ACTIVE acknowledgment`` (absent = none), for the given securities or every one.
    Read-only."""
    ids = None if security_ids is None else sorted(set(security_ids), key=str)
    if ids is not None and not ids:
        return {}
    where = "" if ids is None else "AND a.security_id = ANY(%s)"
    with conn.cursor() as cur:
        cur.execute(
            f"""SELECT DISTINCT ON (a.security_id, a.member_cik, a.succession_accession) a.*
                  FROM predecessor_link_ack a
                 WHERE a.action = 'acknowledge' AND {ACK_ACTIVE_SQL} {where}
                 ORDER BY a.security_id, a.member_cik, a.succession_accession,
                          a.created_at DESC, a.id DESC""",  # noqa: S608 — module constants
            () if ids is None else (ids,),
        )
        rows = [PredecessorAck(**r) for r in cur.fetchall()]
    return {r.key: r for r in rows}


def active_ack_keys(conn: psycopg.Connection, security_ids: Iterable[UUID]) -> set[AckKey]:
    """The keys with an active acknowledgment among ``security_ids`` (the nightly scan's one SELECT)."""
    return set(active_acks(conn, security_ids))


def acknowledge(
    conn: psycopg.Connection,
    security_id: UUID,
    *,
    member_cik: str,
    accession: str,
    reason: str,
    actor: str,
    detail: dict[str, Any] | None = None,
) -> tuple[PredecessorAck, bool]:
    """Record "No link needed" (module docstring): ``(the row, created)``. ``LookupError`` for an unknown security;
    ``ValueError`` for a blank reason, actor or accession, a reason over 500 characters or a malformed CIK;
    ``RepairConflict`` per rule 2. The caller owns the transaction."""
    reason = (reason or "").strip()
    accession = (accession or "").strip()
    if not reason or not actor.strip() or not accession:
        raise ValueError(
            "a No-link-needed acknowledgment needs a reason, an accession and the steward"
        )
    if len(reason) > 500:
        raise ValueError("the reason is longer than 500 characters")
    cik = cik10(member_cik)
    if cik is None:
        raise ValueError(f"{member_cik!r} is not a CIK")
    row = _lock(conn, security_id)
    who = row["ticker"] or security_id
    if cik10(row["cik"]) != cik:
        raise RepairConflict(
            f"{who}'s master changed since the pass (now CIK {row['cik']}, the pass saw {member_cik}) — nothing "
            "acknowledged; the next pass re-judges it"
        )
    key = (security_id, cik, accession)
    standing = active_acks(conn, [security_id]).get(key)
    if standing is not None:
        return standing, False
    with conn.cursor() as cur:
        cur.execute(
            """INSERT INTO predecessor_link_ack
                   (tenant_id, security_id, action, member_cik, succession_accession, reason, basis, actor,
                    detail)
               VALUES (%s, %s, 'acknowledge', %s, %s, %s, %s, %s, %s)
               RETURNING *""",
            (
                row["tenant_id"],
                security_id,
                cik,
                accession,
                reason,
                BASIS_ACK,
                actor,
                Json(detail or {}),
            ),
        )
        return PredecessorAck(**cur.fetchone()), True


def revoke(conn: psycopg.Connection, ack_id: UUID, *, actor: str) -> PredecessorAck:
    """Withdraw one acknowledgment: append a ``revoke`` row naming it. ``LookupError`` for an unknown id or a revoke
    row; ``RepairConflict`` when it is already revoked. The caller owns the transaction."""
    if not actor.strip():
        raise ValueError("a revoke needs the steward who made it")
    with conn.cursor() as cur:
        cur.execute("SELECT * FROM predecessor_link_ack WHERE id = %s", (ack_id,))
        found = cur.fetchone()
    if found is None or found["action"] != "acknowledge":
        raise LookupError(f"no No-link-needed acknowledgment with id {ack_id}")
    ack = PredecessorAck(**found)
    master_row = _lock(conn, ack.security_id)
    with conn.cursor() as cur:
        cur.execute("SELECT 1 FROM predecessor_link_ack WHERE revokes = %s", (ack_id,))
        if cur.fetchone() is not None:
            who = master_row["ticker"] or ack.security_id
            raise RepairConflict(f"this No-link-needed acknowledgment of {who} was already revoked")
        cur.execute(
            """INSERT INTO predecessor_link_ack
                   (tenant_id, security_id, action, member_cik, succession_accession, reason, basis, actor,
                    revokes)
               VALUES (%s, %s, 'revoke', %s, %s, 'revoked by the steward', %s, %s, %s)
               RETURNING *""",
            (
                ack.tenant_id,
                ack.security_id,
                ack.member_cik,
                ack.succession_accession,
                BASIS_REVOKE,
                actor,
                ack_id,
            ),
        )
        return PredecessorAck(**cur.fetchone())
