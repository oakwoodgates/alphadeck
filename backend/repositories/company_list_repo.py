"""The steward's ACTIONS on a company-list conflict (migration 0227, S28 PR 2) — the one writer of both tables and
their reads. The price-feed repair log (``price_feed_repo.py``) and the CIK change log (``cik_change_repo.py``)
are the templates.

Two append-only tables, two pairs of verbs, each with an exact inverse (WB#1):

- ``company_list_conflict_ack`` — ``acknowledge`` ("seen, keep as is") and ``revoke``. A FLAG, never a fix: it
  writes nothing else. It names the conflict by its key (``pipeline.populate_master.ack_key``); the read that
  lists conflicts (``app/company_list_conflicts.py``) matches an active acknowledgment by key equality only.
- ``security_ticker_change`` — ``apply_rename`` (the refresh's OWN unapplied rename, written through the refresh's
  own writers ``master_refresh.write_rename`` and ``pin_rename``) and ``undo_rename``.

EXACTNESS RULES for a rename (the T2 / T7 rules, kept):

1. Every rename write takes the company-list refresh's advisory key as a transaction try-lock (a refresh that is
   running wins: ``RepairConflict``), then locks our row and every holder row ``FOR UPDATE``.
2. A rename applies only while our row still holds the old ticker on the conflict's CIK and every holder row still
   holds the wanted ticker on the CIK the refresh saw; else ``RepairConflict``, nothing written.
3. An undo applies only to the security's STANDING rename (the newest no undo reverses), and only while the master
   still holds exactly that rename's NEW values (``master.RENAME_COLUMNS``). The price pin it made is undone
   through the repair log (``price_feed_repo.undo_change``, which refuses when a later price change stands, such
   as the nightly auto-adopt). The identity columns come back verbatim (``master.restore_ticker_identity``).

Value-free by design: which conflict may be renamed is the read model's (``app/company_list_conflicts.py``) and the
steward's; this module stores decisions and checks only that the master still is what the decision saw. The caller
owns the transaction (commit after a successful write; roll back on an exception).
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg
from psycopg.types.json import Json
from pydantic import BaseModel

from db.change_stamp import mark_changed
from domain.scopes import DATA_TENANT_ID
from pipeline.run_lock import LOCK_ID_MASTER_REFRESH, LOCK_NAMESPACE
from repositories import price_feed_repo
from repositories.price_feed_repo import RepairConflict
from securities import master, master_refresh

BASIS_ACK = "steward:acknowledge"
BASIS_REVOKE = "steward:revoke"
BASIS_RENAME = "steward:apply-rename"
BASIS_UNDO = "steward:undo"
# what ``security_ticker_history.source`` records for the steward's renames (the refresh records SEC's file)
SOURCE_RENAME = "steward:apply-rename"
SOURCE_UNDO = "steward:undo-rename"

# THE ACTIVE PREDICATE for an acknowledgment: no revoke row references it.
ACK_ACTIVE_SQL = "NOT EXISTS (SELECT 1 FROM company_list_conflict_ack r WHERE r.revokes = a.id)"
# THE STANDING PREDICATE for a rename: no undo row reverses it.
NOT_UNDONE_SQL = "NOT EXISTS (SELECT 1 FROM security_ticker_change u WHERE u.undoes = c.id)"

__all__ = [
    "ConflictAck",
    "RepairConflict",
    "StandingTickerChange",
    "TickerChange",
    "acknowledge",
    "active_acks",
    "apply_rename",
    "revoke",
    "standing_rename_for",
    "standing_renames",
    "undo_rename",
]


class ConflictAck(BaseModel):
    """One ``company_list_conflict_ack`` row, as stored."""

    id: UUID
    tenant_id: UUID
    action: str
    conflict_key: str
    kind: str
    cik: str
    ticker: str
    reason: str
    basis: str
    actor: str
    detail: dict[str, Any] = {}
    revokes: UUID | None = None
    created_at: datetime


class TickerChange(BaseModel):
    """One ``security_ticker_change`` row, as stored."""

    id: UUID
    tenant_id: UUID
    security_id: UUID
    action: str
    old_ticker: str
    new_ticker: str
    prior_values: dict[str, Any] = {}
    new_values: dict[str, Any] = {}
    pin_change_id: UUID | None = None
    conflict_key: str
    basis: str
    actor: str
    detail: dict[str, Any] = {}
    undoes: UUID | None = None
    created_at: datetime


class StandingTickerChange(TickerChange):
    """A standing rename joined to the master's CURRENT values — what the Admin card renders (``undoable`` = the
    master still holds this rename's new values, so an undo would be exact)."""

    current: dict[str, Any] = {}

    @property
    def undoable(self) -> bool:
        return _holds(self.new_values, self.current)


def _snapshot(row: dict) -> dict[str, Any]:
    return {c: row.get(c) for c in master.RENAME_COLUMNS}


def _holds(snapshot: dict, row: dict) -> bool:
    return all(snapshot.get(c) == row.get(c) for c in master.RENAME_COLUMNS)


# --- acknowledgments -----------------------------------------------------------------------------------


def active_acks(conn: psycopg.Connection, keys: Iterable[str]) -> dict[str, ConflictAck]:
    """``conflict key -> its newest ACTIVE acknowledgment`` for the given keys (absent = none). Read-only."""
    wanted = sorted(set(keys))
    if not wanted:
        return {}
    with conn.cursor() as cur:
        cur.execute(
            f"""SELECT DISTINCT ON (a.conflict_key) a.* FROM company_list_conflict_ack a
                 WHERE a.tenant_id = %s AND a.action = 'acknowledge' AND a.conflict_key = ANY(%s)
                   AND {ACK_ACTIVE_SQL}
                 ORDER BY a.conflict_key, a.created_at DESC, a.id DESC""",  # noqa: S608 — module constant
            (DATA_TENANT_ID, wanted),
        )
        return {r["conflict_key"]: ConflictAck(**r) for r in cur.fetchall()}


def acknowledge(
    conn: psycopg.Connection,
    *,
    key: str,
    kind: str,
    cik: str,
    ticker: str,
    reason: str,
    actor: str,
    detail: dict[str, Any] | None = None,
) -> tuple[ConflictAck, bool]:
    """Acknowledge one conflict ("seen, keep as is"): ``(the row, created)``. Idempotent: an active acknowledgment
    of the key comes back unchanged (``created`` False). Two clicks serialize on a transaction lock of the key.
    ``ValueError`` for a blank reason, key or actor. Writes this table only. The caller owns the transaction.
    """
    reason = (reason or "").strip()
    if not reason or not key or not actor.strip():
        raise ValueError("an acknowledgment needs a key, a reason and the steward who made it")
    with conn.cursor() as cur:
        cur.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
            (f"company_list_conflict_ack:{key}",),
        )
    standing = active_acks(conn, [key]).get(key)
    if standing is not None:
        return standing, False
    with conn.cursor() as cur:
        cur.execute(
            """INSERT INTO company_list_conflict_ack
                   (tenant_id, action, conflict_key, kind, cik, ticker, reason, basis, actor, detail)
               VALUES (%s, 'acknowledge', %s, %s, %s, %s, %s, %s, %s, %s)
               RETURNING *""",
            (DATA_TENANT_ID, key, kind, cik, ticker, reason, BASIS_ACK, actor, Json(detail or {})),
        )
        return ConflictAck(**cur.fetchone()), True


def revoke(conn: psycopg.Connection, ack_id: UUID, *, actor: str) -> ConflictAck:
    """Withdraw one acknowledgment: append a ``revoke`` row naming it. ``LookupError`` for an unknown id or a
    revoke row; ``RepairConflict`` when it is already revoked. The caller owns the transaction."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT * FROM company_list_conflict_ack WHERE id = %s AND tenant_id = %s",
            (ack_id, DATA_TENANT_ID),
        )
        row = cur.fetchone()
    if row is None or row["action"] != "acknowledge":
        raise LookupError(f"no acknowledgment with id {ack_id}")
    ack = ConflictAck(**row)
    with conn.cursor() as cur:
        cur.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
            (f"company_list_conflict_ack:{ack.conflict_key}",),
        )
        cur.execute("SELECT 1 FROM company_list_conflict_ack WHERE revokes = %s", (ack_id,))
        if cur.fetchone() is not None:
            raise RepairConflict(f"this acknowledgment of {ack.ticker} was already revoked")
        cur.execute(
            """INSERT INTO company_list_conflict_ack
                   (tenant_id, action, conflict_key, kind, cik, ticker, reason, basis, actor, revokes)
               VALUES (%s, 'revoke', %s, %s, %s, %s, 'revoked by the steward', %s, %s, %s)
               RETURNING *""",
            (
                DATA_TENANT_ID,
                ack.conflict_key,
                ack.kind,
                ack.cik,
                ack.ticker,
                BASIS_REVOKE,
                actor,
                ack_id,
            ),
        )
        return ConflictAck(**cur.fetchone())


# --- the steward rename --------------------------------------------------------------------------------


def _refresh_lock(conn: psycopg.Connection) -> None:
    """The company-list refresh's advisory key, as a TRANSACTION try-lock: a refresh that is running wins."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT pg_try_advisory_xact_lock(%s, %s) AS got",
            (LOCK_NAMESPACE, LOCK_ID_MASTER_REFRESH),
        )
        if not cur.fetchone()["got"]:
            raise RepairConflict(
                "a company-list refresh is running; nothing changed — try again once it finishes"
            )


def _stored_bars(conn: psycopg.Connection, security_id: UUID) -> int:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT count(DISTINCT d) AS n FROM fact_price_eod WHERE security_id = %s",
            (security_id,),
        )
        return int(cur.fetchone()["n"])


def apply_rename(
    conn: psycopg.Connection,
    security_id: UUID,
    *,
    cik: str,
    old_ticker: str,
    new_ticker: str,
    name: str | None,
    exchange: str | None,
    holders: Iterable[tuple[UUID, str | None]],
    key: str,
    actor: str,
    detail: dict[str, Any] | None = None,
) -> TickerChange:
    """Apply the refresh's own unapplied rename of ``security_id`` (``old_ticker`` -> ``new_ticker``, the ticker
    SEC's file gives ``cik``), through ``master_refresh.write_rename`` and, when the row has stored bars and no price
    symbol, ``pin_rename``: exactly what the refresh writes for any rename. ``name`` / ``exchange`` are SEC's for
    the line (``None`` keeps the row's own). ``holders`` are the rows holding ``new_ticker`` as
    ``(security id, their CIK when the refresh saw them)``: each must still hold it on that CIK. The holder rows
    are never written. Records the master's prior and new values. ``RepairConflict`` when a refresh is running or
    the master moved (rule 2), or when the write would leave the CIK with two primary rows; ``LookupError`` for an
    unknown security; ``ValueError`` for a blank key or actor. The caller owns the transaction."""
    if not key or not actor.strip():
        raise ValueError("a rename needs the conflict's key and the steward who made it")
    _refresh_lock(conn)
    before = master.rename_values_of(conn, security_id, tenant_id=DATA_TENANT_ID, lock=True)
    if before is None:
        raise LookupError(f"security not found: {security_id}")
    if str(before["ticker"]).upper() != old_ticker.upper() or before["cik"] != cik:
        raise RepairConflict(
            f"our row is now {before['ticker']} on CIK {before['cik'] or 'unset'} (the refresh saw "
            f"{old_ticker} on CIK {cik}) — nothing renamed; the next refresh checks again"
        )
    for hid, hcik in holders:
        held = master.rename_values_of(conn, hid, tenant_id=DATA_TENANT_ID, lock=True)
        if held is None or str(held["ticker"]).upper() != new_ticker.upper() or held["cik"] != hcik:
            raise RepairConflict(
                f"the row that held {new_ticker} moved since the refresh — nothing renamed; the next "
                "refresh checks again"
            )
    rename = master_refresh.Rename(
        id=security_id,
        cik=cik,
        old_ticker=str(before["ticker"]),
        new_ticker=new_ticker,
        name=name if name else before["name"],
        exchange=exchange if exchange else before["exchange"],
        prior_name=before["name"],
        prior_exchange=before["exchange"],
        prior_primary=before["is_primary"],
        stored_bars=_stored_bars(conn, security_id),
        price_symbol=before["price_symbol"],
        price_symbol_basis=before["price_symbol_basis"],
    )
    try:
        master_refresh.write_rename(conn, rename, tenant_id=DATA_TENANT_ID, source=SOURCE_RENAME)
    except (
        master_refresh.RefreshConflict
    ) as e:  # pragma: no cover — the row is locked and checked above
        raise RepairConflict(str(e)) from e
    pin = master_refresh.pin_rename(conn, rename, source=SOURCE_RENAME) if rename.pin else None
    dupes = master_refresh.duplicate_primaries(conn, tenant_id=DATA_TENANT_ID, ciks=[cik])
    if dupes:
        raise RepairConflict(
            f"the rename would leave CIK {cik} with two primary rows — nothing renamed; repair it by hand"
        )
    after = master.rename_values_of(conn, security_id, tenant_id=DATA_TENANT_ID)
    mark_changed(conn, [security_id])
    with conn.cursor() as cur:
        cur.execute(
            """INSERT INTO security_ticker_change
                   (tenant_id, security_id, action, old_ticker, new_ticker, prior_values, new_values,
                    pin_change_id, conflict_key, basis, actor, detail)
               VALUES (%s, %s, 'rename', %s, %s, %s, %s, %s, %s, %s, %s, %s)
               RETURNING *""",
            (
                DATA_TENANT_ID,
                security_id,
                rename.old_ticker,
                new_ticker,
                Json(_snapshot(before)),
                Json(_snapshot(after)),  # type: ignore[arg-type]
                pin.id if pin is not None else None,
                key,
                BASIS_RENAME,
                actor,
                Json(detail or {}),
            ),
        )
        return TickerChange(**cur.fetchone())


def standing_rename_for(conn: psycopg.Connection, security_id: UUID) -> TickerChange | None:
    """The security's STANDING rename — its newest rename no undo reverses — or ``None``."""
    with conn.cursor() as cur:
        cur.execute(
            f"""SELECT c.* FROM security_ticker_change c
                 WHERE c.security_id = %s AND c.action = 'rename' AND {NOT_UNDONE_SQL}
                 ORDER BY c.created_at DESC, c.id DESC LIMIT 1""",  # noqa: S608 — module constant
            (security_id,),
        )
        row = cur.fetchone()
    return TickerChange(**row) if row else None


def standing_renames(conn: psycopg.Connection) -> list[StandingTickerChange]:
    """Every security's STANDING rename, joined to the master's current values — the card's applied list, each
    with its Undo (the inverse stays visible after the conflict clears at the next refresh, WB#1). Newest first.
    Read-only."""
    cols = ", ".join(f"sm.{c} AS cur_{c}" for c in master.RENAME_COLUMNS)
    with conn.cursor() as cur:
        cur.execute(
            f"""SELECT * FROM (
                    SELECT DISTINCT ON (c.security_id) c.*, {cols}
                      FROM security_ticker_change c
                      JOIN security_master sm ON sm.id = c.security_id AND sm.tenant_id = c.tenant_id
                     WHERE c.tenant_id = %s AND c.action = 'rename' AND {NOT_UNDONE_SQL}
                     ORDER BY c.security_id, c.created_at DESC, c.id DESC
                ) s ORDER BY s.created_at DESC, s.id""",  # noqa: S608 — module constants
            (DATA_TENANT_ID,),
        )
        rows = cur.fetchall()
    out: list[StandingTickerChange] = []
    for r in rows:
        current = {c: r.pop(f"cur_{c}") for c in master.RENAME_COLUMNS}
        out.append(StandingTickerChange(**r, current=current))
    return out


def undo_rename(conn: psycopg.Connection, change_id: UUID, *, actor: str) -> TickerChange:
    """Reverse one steward rename EXACTLY (the module docstring's rule 3): undo its price pin through the repair
    log, put the prior ticker, name, exchange and primary flag back verbatim, append the reverse pair to
    ``security_ticker_history`` and an ``undo`` row naming the rename. ``LookupError`` for an unknown change or an
    undo row; ``RepairConflict`` when a refresh is running, it is already undone, a later rename stands, or the
    master no longer holds its values. The caller owns the transaction."""
    if not actor.strip():
        raise ValueError("an undo needs the steward who made it")
    with conn.cursor() as cur:
        cur.execute(
            "SELECT * FROM security_ticker_change WHERE id = %s AND tenant_id = %s",
            (change_id, DATA_TENANT_ID),
        )
        row = cur.fetchone()
    if row is None or row["action"] != "rename":
        raise LookupError(f"no steward rename with id {change_id}")
    change = TickerChange(**row)
    _refresh_lock(conn)
    now = master.rename_values_of(conn, change.security_id, tenant_id=DATA_TENANT_ID, lock=True)
    if now is None:  # pragma: no cover — the master row cascades its log away
        raise LookupError(f"security not found: {change.security_id}")
    who = f"{change.old_ticker} -> {change.new_ticker}"
    with conn.cursor() as cur:
        cur.execute("SELECT 1 FROM security_ticker_change WHERE undoes = %s", (change_id,))
        if cur.fetchone() is not None:
            raise RepairConflict(f"the rename {who} was already undone")
    standing = standing_rename_for(conn, change.security_id)
    if standing is None or standing.id != change.id:
        raise RepairConflict(f"a later rename stands for this row — undo that one first ({who})")
    if change.pin_change_id is not None:
        price = price_feed_repo.standing_change_for(conn, change.security_id)
        if price is None or price.id != change.pin_change_id:
            raise RepairConflict(
                f"a later price change stands on {change.new_ticker} (Price feed repairs, applied) — undo it "
                f"there first, then undo the rename {who}"
            )
    if not _holds(change.new_values, now):
        raise RepairConflict(
            f"the row changed since the rename {who} (now {now['ticker']}) — nothing undone; repair it by hand"
        )
    if change.pin_change_id is not None:
        price_feed_repo.undo_change(conn, change.pin_change_id, basis=BASIS_UNDO)
    master.restore_ticker_identity(
        conn, change.security_id, change.prior_values, tenant_id=DATA_TENANT_ID
    )
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO security_ticker_history "
            "(tenant_id, security_id, old_ticker, new_ticker, source) VALUES (%s, %s, %s, %s, %s)",
            (DATA_TENANT_ID, change.security_id, change.new_ticker, change.old_ticker, SOURCE_UNDO),
        )
    after = master.rename_values_of(conn, change.security_id, tenant_id=DATA_TENANT_ID)
    if not _holds(change.prior_values, after):  # type: ignore[arg-type]  # pragma: no cover — a guard
        raise RepairConflict(f"the undo of {who} did not restore the row exactly — nothing undone")
    with conn.cursor() as cur:
        cur.execute(
            """INSERT INTO security_ticker_change
                   (tenant_id, security_id, action, old_ticker, new_ticker, prior_values, new_values,
                    conflict_key, basis, actor, undoes)
               VALUES (%s, %s, 'undo', %s, %s, %s, %s, %s, %s, %s, %s)
               RETURNING *""",
            (
                DATA_TENANT_ID,
                change.security_id,
                change.new_ticker,
                change.old_ticker,
                Json(change.new_values),
                Json(change.prior_values),
                change.conflict_key,
                BASIS_UNDO,
                actor,
                change.id,
            ),
        )
        return TickerChange(**cur.fetchone())
