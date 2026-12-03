"""The steward's actions on Admin > Prices & splits > Company list conflicts (S28 PR 2), each with a visible, exact
inverse (WB#1). The rows are the status read's (``app/company_list_conflicts.py``); each action names its conflict
by ``key`` and refuses (**409**) when the newest finished refresh no longer has a conflict with that key (it
changed or cleared since it was read).

- **Acknowledge** ``POST /admin/company-list/conflicts/acknowledge`` ``{key, reason}``: "seen, keep as is". A FLAG,
  never a fix: it writes only ``company_list_conflict_ack``. The conflict stops counting as owed and moves to the
  card's quiet fold, grayed, still listed (WB#2). Offered only on an owed row (touching a live basket): a quiet row
  is already quiet (WB#3). **Revoke** ``POST .../acks/{id}/revoke`` appends the inverse.
- **Apply rename** ``POST /admin/company-list/conflicts/rename`` ``{key}``: the refresh's OWN unapplied rename
  (our row onto the ticker SEC's file gives its CIK), written through the refresh's own writers, where the holder
  is a row whose CIK SEC no longer lists (``company_list_conflicts.rename_refusal`` states the rule). The holder
  row is never written. A person confirms each one (invariant 10); nothing applies it automatically. **Undo**
  ``POST .../renames/{id}/undo`` restores the row exactly (``repositories/company_list_repo.undo_rename``).

Mounted behind the steward gate (``app/main.py``). Each write runs in one transaction and names the steward who
made it.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, TypeVar
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, HTTPException

from app.auth import CurrentUser, require_super_admin
from app.company_list_conflicts import ack_out, change_out, conflicts_out, rename_refusal
from app.deps import get_conn
from app.routers.admin_price_feed import price_repairs_out
from app.schemas_api import (
    AdminConflictAckIn,
    AdminConflictAckOut,
    AdminConflictRenameIn,
    AdminMasterConflictOut,
    AdminTickerChangeOut,
)
from pipeline.cron_run_log import list_run_logs
from pipeline.populate_master import ack_key, latest_finished_master_run, run_date
from repositories import company_list_repo
from repositories.price_feed_repo import RepairConflict

router = APIRouter(prefix="/admin/company-list/conflicts", tags=["admin"])

T = TypeVar("T")


def _commit(conn: psycopg.Connection, fn: Callable[[], T]) -> T:
    """One write in its own transaction: commit on success; on any failure roll back and map the repository's
    errors to the steward-facing status (404 unknown, 409 conflict, 422 invalid)."""
    try:
        out = fn()
        conn.commit()
        return out
    except LookupError as e:
        conn.rollback()
        raise HTTPException(status_code=404, detail=str(e)) from e
    except RepairConflict as e:
        conn.rollback()
        raise HTTPException(status_code=409, detail=str(e)) from e
    except ValueError as e:
        conn.rollback()
        raise HTTPException(status_code=422, detail=str(e)) from e
    except BaseException:
        conn.rollback()
        raise


def _conflict(
    conn: psycopg.Connection, key: str, *, with_repairs: bool = False
) -> tuple[dict, dict[str, Any], AdminMasterConflictOut, str | None]:
    """``(the newest finished run, its conflict record, the row as the card reads it, the overlay's error)`` for
    ``key``; **409** when that run has no conflict with that key. ``with_repairs`` also reads the successor-CIK
    scan, as the status read does, so the row's reading is the card's."""
    doc = latest_finished_master_run()
    raw = next(
        (
            c
            for c in ((doc or {}).get("plan") or {}).get("conflicts") or []
            if isinstance(c, dict) and ack_key(c) == key
        ),
        None,
    )
    if doc is None or raw is None:
        raise HTTPException(
            status_code=409,
            detail="this conflict changed or cleared since it was read: reload Admin and look again",
        )
    repairs = None
    if with_repairs:
        try:
            with conn.transaction():
                repairs = price_repairs_out(conn, list_run_logs(limit=20))
        except Exception as e:  # noqa: BLE001
            # without the scan the rename is refused, never guessed
            raise HTTPException(
                status_code=409,
                detail=f"the successor-CIK scan could not be read ({type(e).__name__}); nothing renamed",
            ) from e
    rows, error = conflicts_out(conn, {**doc, "plan": {**doc["plan"], "conflicts": [raw]}}, repairs)
    return doc, raw, rows[0], error


def _evidence(doc: dict, row: AdminMasterConflictOut) -> dict[str, Any]:
    """What the steward saw when acting: the run, the reading and the rows."""
    on = run_date(doc)
    return {
        "refreshed_on": on.isoformat() if on else None,
        "reading": row.reading,
        "touches_basket": row.touches_basket,
        "cards": row.cards,
        "cik": row.cik,
        "conflict": row.model_dump(
            mode="json",
            include={
                "kind",
                "cik",
                "ticker",
                "old_ticker",
                "security_id",
                "name",
                "detail",
                "holders",
            },
        ),
    }


@router.post("/acknowledge", response_model=AdminConflictAckOut)
def acknowledge_conflict(
    body: AdminConflictAckIn,
    conn: psycopg.Connection = Depends(get_conn),
    user: CurrentUser = Depends(require_super_admin),
) -> AdminConflictAckOut:
    """ACKNOWLEDGE one company-list conflict: "seen, keep as is", with the steward's reason. A flag, never a fix:
    nothing is written to the company list. The conflict stops counting as owed and moves to the card's quiet fold,
    still listed with Revoke. Idempotent: an active acknowledgment of the key comes back as it is. **409** the newest
    finished refresh has no conflict with this key (it changed or cleared), or the conflict is not owed (it touches
    no live basket, or the steward renamed it)."""
    doc, raw, row, _error = _conflict(conn, body.key)
    if row.acknowledgment is not None:
        return row.acknowledgment
    if not row.touches_basket:
        raise HTTPException(
            status_code=409,
            detail=f"{row.ticker} touches no live basket: it already sits in the quiet fold, owed by nobody",
        )
    if row.renamed is not None:
        raise HTTPException(
            status_code=409,
            detail=f"{row.ticker} was renamed by the steward; it clears at the next refresh",
        )
    ack, _created = _commit(
        conn,
        lambda: company_list_repo.acknowledge(
            conn,
            key=body.key,
            kind=row.kind,
            cik=row.cik,
            ticker=row.ticker,
            reason=body.reason,
            actor=user.email,
            detail=_evidence(doc, row),
        ),
    )
    return ack_out(ack)


@router.post("/acks/{ack_id}/revoke", response_model=AdminConflictAckOut)
def revoke_conflict_acknowledgment(
    ack_id: UUID,
    conn: psycopg.Connection = Depends(get_conn),
    user: CurrentUser = Depends(require_super_admin),
) -> AdminConflictAckOut:
    """REVOKE an acknowledgment: append the inverse row. The conflict, while it stands and touches a live basket,
    is owed and loud again. **404** no acknowledgment with that id, **409** already revoked."""
    out = _commit(conn, lambda: company_list_repo.revoke(conn, ack_id, actor=user.email))
    return ack_out(out)


@router.post("/rename", response_model=AdminTickerChangeOut)
def apply_conflict_rename(
    body: AdminConflictRenameIn,
    conn: psycopg.Connection = Depends(get_conn),
    user: CurrentUser = Depends(require_super_admin),
) -> AdminTickerChangeOut:
    """APPLY the refresh's own unapplied rename: our row moves from its old ticker to the one SEC's file gives its
    CIK, through the refresh's own writers (the ticker history row, and the price pin to the old ticker when the row
    has stored bars and no price symbol). Offered only where every holder of the ticker is a row whose CIK SEC's
    file no longer lists, none sits in a live basket or carries a live tape, and nothing moved since the refresh.
    The holder row is not written. ``POST .../renames/{id}/undo`` reverses it exactly. **409** the conflict changed
    or cleared, the rename is not offered for it (the reason is the message), a refresh is running, or the rows
    moved; **404** our row is gone."""
    doc, raw, row, error = _conflict(conn, body.key, with_repairs=True)
    why = rename_refusal(row, live_ok=error is None)
    if why is not None:
        raise HTTPException(status_code=409, detail=f"{row.ticker}: {why}")
    change = _commit(
        conn,
        lambda: company_list_repo.apply_rename(
            conn,
            row.security_id,  # type: ignore[arg-type]
            cik=row.cik,
            old_ticker=str(row.old_ticker),
            new_ticker=row.ticker,
            name=raw.get("name"),
            exchange=raw.get("exchange"),
            holders=[(h.security_id, h.cik) for h in row.holders if h.security_id is not None],
            key=body.key,
            actor=user.email,
            detail=_evidence(doc, row),
        ),
    )
    return change_out(change, current_ticker=change.new_ticker, undoable=True)


@router.post("/renames/{change_id}/undo", response_model=AdminTickerChangeOut)
def undo_conflict_rename(
    change_id: UUID,
    conn: psycopg.Connection = Depends(get_conn),
    user: CurrentUser = Depends(require_super_admin),
) -> AdminTickerChangeOut:
    """UNDO a steward rename: the price pin it made is undone through the repair log, the row's prior ticker, name,
    exchange and primary flag come back exactly, and an undo row names the rename. **404** unknown rename, **409**
    already undone, a later rename or price change stands (undo that first), a refresh is running, or the row
    changed since."""
    out = _commit(conn, lambda: company_list_repo.undo_rename(conn, change_id, actor=user.email))
    return change_out(out, current_ticker=out.new_ticker)
