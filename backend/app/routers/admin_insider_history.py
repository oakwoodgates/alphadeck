"""The Admin "Insider history flags" card — the steward's INSIDER HISTORY data flag (migration 0226), every action
with an exact, visible inverse (WB#1).

The case: an issuer with one SEC CIK and several listed stocks (tracking stocks). The Form 4 leg stores every
Form 4 of the CIK under each ingested security of it, so one stock's insider history holds the other stocks' trades
until they split off. The steward records the company (its ticker), the CUTOFF (rows dated before it are in doubt)
and a short note. Every reader of that history then shows it, grayed and labeled, never hidden
(``domain/insider_history_flag.py``): the data flags (``insider_history_mixed``), the filings rows' tag, Ticker
Lookup and the Scoreboard chart's insider chips. Nothing here changes a call, a detector or a stored fact.

- ``GET /admin/insider-history-flags`` — every set row, standing first, then the undone ones (grayed, with "Set
  again": WB#2).
- ``POST /admin/insider-history-flags`` — set one: ``{ticker, cutoff, note}``. 404 no company with that ticker;
  409 one already stands (undo it first); 422 a blank note.
- ``POST /admin/insider-history-flags/{flag_id}/undo`` — append the inverse. 404 unknown flag; 409 already undone.

Mounted behind the steward gate (``app/main.py``). Each write runs in one transaction under the master row's lock,
names the steward who made it and stamps the company so cached pages recompute.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime
from typing import TypeVar
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.auth import CurrentUser, require_super_admin
from app.deps import get_conn
from domain import insider_history_flag as insider_history
from domain.insider_history_flag import NOTE_MAX, InsiderHistoryFlag
from domain.scopes import DATA_TENANT_ID
from domain.text_types import RequestDate, TickerIn
from repositories import insider_history_data_flag_repo as repo
from repositories.insider_history_data_flag_repo import FlagConflict, ListedFlag
from securities import master

router = APIRouter(prefix="/admin/insider-history-flags", tags=["admin"])

T = TypeVar("T")


class AdminInsiderHistoryFlagIn(BaseModel):
    """Set the flag: the company's current ticker, the cutoff (its insider rows dated before it may hold other
    securities' trades of the same issuer) and the steward's short note (what the history mixes, why that date).
    """

    ticker: TickerIn
    cutoff: RequestDate
    note: str = Field(min_length=1, max_length=NOTE_MAX)


class AdminInsiderHistoryFlagOut(BaseModel):
    """One set row as the card shows it. ``standing`` = no undo reverses it; ``undone_at`` / ``undone_by`` = its
    undo, when one does. ``reason`` = the sentence every reader shows. ``set_by`` / ``undone_by`` = the steward's
    email (the steward's own read only)."""

    id: UUID
    security_id: UUID
    ticker: str | None = None
    name: str | None = None
    cutoff: date
    note: str
    reason: str
    set_by: str
    set_at: datetime
    standing: bool
    undone_at: datetime | None = None
    undone_by: str | None = None


class AdminInsiderHistoryFlagsOut(BaseModel):
    """Every insider history flag: standing first (ticker order), then undone (newest undo first)."""

    flags: list[AdminInsiderHistoryFlagOut] = Field(default_factory=list)


def _names(conn: psycopg.Connection, ids: list[UUID]) -> dict[UUID, str | None]:
    if not ids:
        return {}
    with conn.cursor() as cur:
        cur.execute(
            "SELECT id, name FROM security_master WHERE tenant_id = %s AND id = ANY(%s)",
            (DATA_TENANT_ID, ids),
        )
        return {r["id"]: r["name"] for r in cur.fetchall()}


def _out(row: ListedFlag, name: str | None) -> AdminInsiderHistoryFlagOut:
    flag = InsiderHistoryFlag(
        flag_id=row.id, security_id=row.security_id, cutoff=row.cutoff, note=row.note
    )
    return AdminInsiderHistoryFlagOut(
        id=row.id,
        security_id=row.security_id,
        ticker=row.ticker,
        name=name,
        cutoff=row.cutoff,
        note=row.note,
        reason=insider_history.reason(flag),
        set_by=row.set_by,
        set_at=row.recorded_at,
        standing=row.standing,
        undone_at=row.undone_at,
        undone_by=row.undone_by,
    )


def _list(conn: psycopg.Connection) -> AdminInsiderHistoryFlagsOut:
    rows = repo.list_flags(conn)
    names = _names(conn, list({r.security_id for r in rows}))
    return AdminInsiderHistoryFlagsOut(flags=[_out(r, names.get(r.security_id)) for r in rows])


def _commit(conn: psycopg.Connection, fn: Callable[[], T]) -> T:
    """Run one write in its own transaction: commit on success; on any failure roll back and map the repository's
    errors (404 unknown, 409 conflict, 422 invalid)."""
    try:
        out = fn()
        conn.commit()
        return out
    except LookupError as e:
        conn.rollback()
        raise HTTPException(status_code=404, detail=str(e)) from e
    except FlagConflict as e:
        conn.rollback()
        raise HTTPException(status_code=409, detail=str(e)) from e
    except ValueError as e:
        conn.rollback()
        raise HTTPException(status_code=422, detail=str(e)) from e
    except BaseException:
        conn.rollback()
        raise


@router.get("", response_model=AdminInsiderHistoryFlagsOut)
def list_insider_history_flags(
    conn: psycopg.Connection = Depends(get_conn),
) -> AdminInsiderHistoryFlagsOut:
    """Every insider history flag the steward set: standing first, then undone ones (kept, grayed, with "Set
    again"). Read-only."""
    return _list(conn)


@router.post("", response_model=AdminInsiderHistoryFlagsOut)
def set_insider_history_flag(
    body: AdminInsiderHistoryFlagIn,
    conn: psycopg.Connection = Depends(get_conn),
    user: CurrentUser = Depends(require_super_admin),
) -> AdminInsiderHistoryFlagsOut:
    """SET the insider history data flag on the company with this ticker: its insider rows dated before
    ``cutoff`` may include trades in other securities of the same issuer. Every reader shows it, grayed and
    labeled; no call, detector or stored fact changes. ``POST .../{id}/undo`` reverses it. Answers the card's whole
    list. **404** no company with that ticker, **409** a flag already stands on it (undo it first), **422** a blank
    note."""
    sid = master.ids_for_tickers(conn, [body.ticker], tenant_id=DATA_TENANT_ID).get(body.ticker)
    if sid is None:
        raise HTTPException(status_code=404, detail=f"no company with ticker {body.ticker}")
    _commit(
        conn,
        lambda: repo.set_flag(conn, sid, cutoff=body.cutoff, note=body.note, set_by=user.email),
    )
    return _list(conn)


@router.post("/{flag_id}/undo", response_model=AdminInsiderHistoryFlagsOut)
def undo_insider_history_flag(
    flag_id: UUID,
    conn: psycopg.Connection = Depends(get_conn),
    user: CurrentUser = Depends(require_super_admin),
) -> AdminInsiderHistoryFlagsOut:
    """UNDO an insider history flag: append the inverse row; every reader is then what it was before the set. The
    undone row stays listed with "Set again". Answers the card's whole list. **404** unknown flag, **409** already
    undone."""
    _commit(conn, lambda: repo.undo(conn, flag_id, set_by=user.email))
    return _list(conn)
