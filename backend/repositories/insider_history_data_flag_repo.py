"""The insider history data flag log (migration 0226) — the ONE writer and its reads. The predecessor link log
(``predecessor_link_repo.py``) is the template.

One append-only table, one pair of verbs:

- ``set_flag`` — record that the security's insider rows dated before ``cutoff`` may hold trades in other
  securities of the same issuer, with the steward's note. Nothing else is written: no fact, no call.
- ``undo`` — append an ``undo`` row naming the set row: the exact inverse (WB#1). Every read is then what it was
  before the set. Setting it again appends a NEW set row.

RULES:

1. Every write locks the master row ``FOR UPDATE`` first, so two clicks on one name serialize.
2. At most one set row stands per security: a set refuses (``FlagConflict``) while one stands; the steward undoes
   it first (a different cutoff is a new decision, so it never silently replaces the old one).
3. An undo applies only to a set row no undo reverses; a second undo refuses.
4. Both writes stamp the company (``db.change_stamp.mark_changed``) in the same transaction, so the pages that keep
   per-company pieces recompute it (``docs/DASHBOARDS.md`` rule 7).

The caller owns the transaction. ``set_by`` is the steward's email: ``list_flags`` (the steward's read) returns it;
``standing_for`` (every user-facing reader's) never selects it.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime
from uuid import UUID

import psycopg
from pydantic import BaseModel

from db.change_stamp import mark_changed
from domain.insider_history_flag import NOTE_MAX, InsiderHistoryFlag
from domain.scopes import DATA_TENANT_ID

# THE STANDING PREDICATE, stated once: set row ``f`` still stands iff no undo row reverses it.
NOT_UNDONE_SQL = "NOT EXISTS (SELECT 1 FROM insider_history_data_flag u WHERE u.undoes = f.id)"

__all__ = [
    "FlagConflict",
    "FlagRow",
    "ListedFlag",
    "list_flags",
    "set_flag",
    "standing_for",
    "undo",
]


class FlagConflict(Exception):
    """A write the current state refuses (409): a flag already stands, or the set row is already undone."""


class FlagRow(BaseModel):
    """One ``insider_history_data_flag`` row, as stored."""

    id: UUID
    tenant_id: UUID
    security_id: UUID
    action: str
    cutoff: date
    note: str
    set_by: str
    undoes: UUID | None = None
    recorded_at: datetime


class ListedFlag(FlagRow):
    """A set row as the steward's list shows it: the master's ticker, and its undo when one reverses it (an undone
    row stays listed, grayed, with "Set again": WB#2)."""

    ticker: str | None = None
    undone_at: datetime | None = None
    undone_by: str | None = None

    @property
    def standing(self) -> bool:
        return self.undone_at is None


def _lock(conn: psycopg.Connection, security_id: UUID) -> dict:
    """Lock one DATA-tenant master row for the caller's transaction; ``LookupError`` if absent."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT id, tenant_id, ticker FROM security_master "
            "WHERE id = %s AND tenant_id = %s FOR UPDATE",
            (security_id, DATA_TENANT_ID),
        )
        row = cur.fetchone()
    if row is None:
        raise LookupError(f"security not found: {security_id}")
    return dict(row)


def _clean_note(note: str) -> str:
    text = " ".join(note.split())
    if not text:
        raise ValueError("the flag needs a note: what the history mixes, and why the cutoff")
    if len(text) > NOTE_MAX:
        raise ValueError(f"the note is longer than {NOTE_MAX} characters")
    return text


def set_flag(
    conn: psycopg.Connection,
    security_id: UUID,
    *,
    cutoff: date,
    note: str,
    set_by: str,
) -> FlagRow:
    """Record the steward's flag (module docstring). ``LookupError`` for an unknown security; ``ValueError`` for a
    blank or over-long note or a blank author; ``FlagConflict`` while a flag stands. The caller owns the
    transaction."""
    text = _clean_note(note)
    if not set_by.strip():
        raise ValueError("a flag needs its author")
    row = _lock(conn, security_id)
    who = row["ticker"] or security_id
    with conn.cursor() as cur:
        cur.execute(
            f"""SELECT f.cutoff FROM insider_history_data_flag f
                 WHERE f.security_id = %s AND f.action = 'set' AND {NOT_UNDONE_SQL}""",  # noqa: S608
            (security_id,),
        )
        standing = cur.fetchone()
        if standing is not None:
            raise FlagConflict(
                f"{who} already carries an insider history flag (cutoff {standing['cutoff']}); undo it first"
            )
        cur.execute(
            """INSERT INTO insider_history_data_flag (tenant_id, security_id, action, cutoff, note, set_by)
               VALUES (%s, %s, 'set', %s, %s, %s)
               RETURNING *""",
            (row["tenant_id"], security_id, cutoff, text, set_by),
        )
        out = FlagRow(**cur.fetchone())
    mark_changed(conn, [security_id])
    return out


def undo(conn: psycopg.Connection, flag_id: UUID, *, set_by: str) -> FlagRow:
    """Reverse one set row by appending an ``undo`` row naming it. ``LookupError`` for an unknown id or an undo
    row; ``FlagConflict`` when it is already undone. The caller owns the transaction."""
    if not set_by.strip():
        raise ValueError("an undo needs its author")
    with conn.cursor() as cur:
        cur.execute("SELECT * FROM insider_history_data_flag WHERE id = %s", (flag_id,))
        row = cur.fetchone()
    if row is None or row["action"] != "set":
        raise LookupError(f"no insider history flag with id {flag_id}")
    done = FlagRow(**row)
    master_row = _lock(conn, done.security_id)
    with conn.cursor() as cur:
        cur.execute("SELECT 1 FROM insider_history_data_flag WHERE undoes = %s", (flag_id,))
        if cur.fetchone() is not None:
            who = master_row["ticker"] or done.security_id
            raise FlagConflict(f"this insider history flag on {who} was already undone")
        cur.execute(
            """INSERT INTO insider_history_data_flag
                   (tenant_id, security_id, action, cutoff, note, set_by, undoes)
               VALUES (%s, %s, 'undo', %s, %s, %s, %s)
               RETURNING *""",
            (done.tenant_id, done.security_id, done.cutoff, done.note, set_by, done.id),
        )
        out = FlagRow(**cur.fetchone())
    mark_changed(conn, [done.security_id])
    return out


def standing_for(
    conn: psycopg.Connection, security_ids: Sequence[UUID]
) -> dict[UUID, InsiderHistoryFlag]:
    """``{security_id: its standing flag}`` for the companies that carry one (one SELECT; absent = none). The
    readers' one read: it never selects the author. Read-only."""
    ids = list(dict.fromkeys(security_ids))
    if not ids:
        return {}
    with conn.cursor() as cur:
        cur.execute(
            f"""SELECT f.id, f.security_id, f.cutoff, f.note
                  FROM insider_history_data_flag f
                 WHERE f.tenant_id = %s AND f.security_id = ANY(%s) AND f.action = 'set'
                   AND {NOT_UNDONE_SQL}""",  # noqa: S608
            (DATA_TENANT_ID, ids),
        )
        return {
            r["security_id"]: InsiderHistoryFlag(
                flag_id=r["id"], security_id=r["security_id"], cutoff=r["cutoff"], note=r["note"]
            )
            for r in cur.fetchall()
        }


def list_flags(conn: psycopg.Connection) -> list[ListedFlag]:
    """Every set row, standing first (ticker order), then undone ones (newest undo first), each with the
    master's ticker and its undo. The steward's read. Read-only."""
    with conn.cursor() as cur:
        cur.execute(
            """SELECT f.*, sm.ticker, u.recorded_at AS undone_at, u.set_by AS undone_by
                 FROM insider_history_data_flag f
                 JOIN security_master sm ON sm.id = f.security_id AND sm.tenant_id = f.tenant_id
                 LEFT JOIN insider_history_data_flag u ON u.undoes = f.id
                WHERE f.action = 'set' AND f.tenant_id = %s
                ORDER BY (u.id IS NOT NULL), CASE WHEN u.id IS NULL THEN sm.ticker END NULLS LAST,
                         u.recorded_at DESC NULLS LAST, f.recorded_at DESC, f.id""",
            (DATA_TENANT_ID,),
        )
        return [ListedFlag(**r) for r in cur.fetchall()]
