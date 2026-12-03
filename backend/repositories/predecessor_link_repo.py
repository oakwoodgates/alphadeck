"""The predecessor-CIK link log (migration 0225, S31) — the steward's confirmed link from a security to the CIK
of the company it succeeded, with an EXACT inverse (WB#1). The T7 CIK change log (``cik_change_repo.py``) is
the template; this one never touches the master row.

One append-only table, one pair of verbs:

- ``link`` — record that ``predecessor_cik``'s filings are this security's history. The filing legs read the
  lineage (``securities/cik_lineage.py``) from the next pass on; nothing is fetched or written here.
- ``undo`` — append an ``undo`` row naming the link. The filings the link brought in stay stored (facts are
  append-only) and leave every reader through the lineage.

RULES:

1. Every write locks the master row ``FOR UPDATE`` first, so two clicks on one name serialize.
2. A link refuses (``RepairConflict``) when the predecessor is the security's own current CIK, when the master's
   CIK is no longer the ``expected_successor`` the detector saw, or when the same predecessor already stands
   for the security (a standing link or a standing T7 adopt's prior CIK).
3. An undo applies only to a link no undo reverses; a second undo refuses.

Value-free by design: it stores decisions and judges nothing (which CIK is a predecessor is the detector's
recommendation and the steward's decision). The caller owns the transaction.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg
from psycopg.types.json import Json
from pydantic import BaseModel

from repositories.price_feed_repo import RepairConflict
from securities.cik_lineage import cik10, predecessor_ciks

# THE STANDING PREDICATE, stated once: link ``p`` still stands iff no undo row reverses it.
NOT_UNDONE_SQL = "NOT EXISTS (SELECT 1 FROM security_predecessor u WHERE u.undoes = p.id)"

__all__ = [
    "PredecessorLink",
    "RepairConflict",
    "StandingLink",
    "link",
    "standing_links",
    "undo",
]


class PredecessorLink(BaseModel):
    """One ``security_predecessor`` row, as stored."""

    id: UUID
    tenant_id: UUID
    security_id: UUID
    action: str
    predecessor_cik: str
    successor_cik: str
    basis: str
    detail: dict[str, Any] = {}
    undoes: UUID | None = None
    created_at: datetime


class StandingLink(PredecessorLink):
    """A standing link joined to the master's ticker and current CIK — what the Admin panel lists, each with its
    Undo (the inverse stays visible after the name leaves the detector's inventory, WB#1)."""

    ticker: str | None = None
    current_cik: str | None = None


def _lock(conn: psycopg.Connection, security_id: UUID) -> dict:
    """Lock one master row for the caller's transaction (any tenant: the id is the key); ``LookupError`` if
    absent."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT id, tenant_id, cik, ticker FROM security_master WHERE id = %s FOR UPDATE",
            (security_id,),
        )
        row = cur.fetchone()
    if row is None:
        raise LookupError(f"security not found: {security_id}")
    return dict(row)


def link(
    conn: psycopg.Connection,
    security_id: UUID,
    *,
    predecessor_cik: str,
    expected_successor: str,
    basis: str,
    detail: dict[str, Any] | None = None,
) -> PredecessorLink:
    """Record the steward's link (module docstring). ``expected_successor`` is the CIK the detector saw on the
    master. ``LookupError`` for an unknown security; ``ValueError`` for a malformed CIK or a blank basis;
    ``RepairConflict`` per rule 2. The caller owns the transaction."""
    if not basis.strip():
        raise ValueError("a predecessor link needs a basis")
    pred = cik10(predecessor_cik)
    if pred is None:
        raise ValueError(f"{predecessor_cik!r} is not a CIK")
    row = _lock(conn, security_id)
    who = row["ticker"] or security_id
    current = cik10(row["cik"])
    if current is None:
        raise RepairConflict(f"{who} has no CIK on the master — nothing to link")
    if current != cik10(expected_successor):
        raise RepairConflict(
            f"{who}'s master changed since the pass (now CIK {row['cik']}, the pass saw "
            f"{expected_successor}) — nothing linked; the next pass re-judges it"
        )
    if pred == current:
        raise RepairConflict(f"CIK {pred} is {who}'s own CIK, not a predecessor")
    if pred in predecessor_ciks(conn, [security_id]).get(security_id, ()):
        raise RepairConflict(f"CIK {pred} is already {who}'s predecessor")
    with conn.cursor() as cur:
        cur.execute(
            """INSERT INTO security_predecessor
                   (tenant_id, security_id, action, predecessor_cik, successor_cik, basis, detail)
               VALUES (%s, %s, 'link', %s, %s, %s, %s)
               RETURNING *""",
            (row["tenant_id"], security_id, pred, current, basis, Json(detail or {})),
        )
        return PredecessorLink(**cur.fetchone())


def undo(conn: psycopg.Connection, link_id: UUID, *, basis: str) -> PredecessorLink:
    """Reverse one link by appending an ``undo`` row naming it. ``LookupError`` for an unknown link or an undo
    row; ``RepairConflict`` when it is already undone. The caller owns the transaction."""
    if not basis.strip():
        raise ValueError("an undo needs a basis")
    with conn.cursor() as cur:
        cur.execute("SELECT * FROM security_predecessor WHERE id = %s", (link_id,))
        row = cur.fetchone()
    if row is None or row["action"] != "link":
        raise LookupError(f"no predecessor link with id {link_id}")
    done = PredecessorLink(**row)
    master_row = _lock(conn, done.security_id)
    with conn.cursor() as cur:
        cur.execute("SELECT 1 FROM security_predecessor WHERE undoes = %s", (link_id,))
        if cur.fetchone() is not None:
            who = master_row["ticker"] or done.security_id
            raise RepairConflict(f"this predecessor link of {who} was already undone")
        cur.execute(
            """INSERT INTO security_predecessor
                   (tenant_id, security_id, action, predecessor_cik, successor_cik, basis, detail, undoes)
               VALUES (%s, %s, 'undo', %s, %s, %s, '{}'::jsonb, %s)
               RETURNING *""",
            (
                done.tenant_id,
                done.security_id,
                done.predecessor_cik,
                done.successor_cik,
                basis,
                done.id,
            ),
        )
        return PredecessorLink(**cur.fetchone())


def standing_links(conn: psycopg.Connection) -> list[StandingLink]:
    """Every link no undo reverses, joined to the master's ticker and current CIK. Ticker order. Read-only."""
    with conn.cursor() as cur:
        cur.execute(
            f"""SELECT p.*, sm.ticker, sm.cik AS current_cik
                  FROM security_predecessor p
                  JOIN security_master sm ON sm.id = p.security_id AND sm.tenant_id = p.tenant_id
                 WHERE p.action = 'link' AND {NOT_UNDONE_SQL}
                 ORDER BY sm.ticker NULLS LAST, p.security_id, p.created_at, p.id""",  # noqa: S608
        )
        return [StandingLink(**r) for r in cur.fetchall()]
