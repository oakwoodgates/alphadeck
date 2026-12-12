"""The MODEL ROUTING store (migrations 0237 and 0238): the steward's append-only route per LLM seam.

One table, ``llm_seam_route``, platform-wide (``domain.scopes.UNSCOPED_TABLES``: ``platform``, no tenant). The
route in force for a seam is its newest row (``recorded_at``, then ``id``); a row with ``model_setting`` NULL is a
clear. Value-free: it stores and returns rows and decides nothing. The rules (which seam, which provider, the
research capability, the ceiling's range) are ``app.llm_routing``'s; the caller owns the transaction (no commit
here). Nothing updates or deletes a row (the table's ``no_update`` trigger). A row's model check (0238:
``model_check`` ``found`` or ``unverified``, and its one-sentence detail) is written at insert with the row; a clear
and every older row carry NULL.
"""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

import psycopg
from pydantic import BaseModel

TABLE = "llm_seam_route"

# total order, newest first: recorded_at, then id
_ORDER = "r.recorded_at DESC, r.id DESC"
_COLS = (
    "r.id, r.seam, r.model_setting, r.max_tokens, r.set_by, u.email AS set_by_email, r.note, "
    "r.model_check, r.model_check_detail, r.recorded_at"
)
_FROM = f"FROM {TABLE} r LEFT JOIN app_user u ON u.id = r.set_by"


class SeamRoute(BaseModel):
    """One ``llm_seam_route`` row, as stored, with the setter's email when the account exists."""

    id: UUID
    seam: str
    model_setting: str | None = None
    max_tokens: int | None = None
    set_by: UUID
    set_by_email: str | None = None
    note: str | None = None
    model_check: str | None = None
    model_check_detail: str | None = None
    recorded_at: datetime


def append(
    conn: psycopg.Connection,
    *,
    seam: str,
    model_setting: str | None,
    max_tokens: int | None,
    set_by: UUID,
    note: str | None,
    model_check: str | None = None,
    model_check_detail: str | None = None,
) -> SeamRoute:
    """Append one row and return it. ``model_setting`` None is a clear (then ``max_tokens``, ``model_check`` and
    ``model_check_detail`` must be None too; the table refuses otherwise). ``model_check`` is the outcome of the
    check made before this write (``found`` or ``unverified``), stored as given. ``recorded_at`` is stamped by the
    database, now."""
    with conn.cursor() as cur:
        cur.execute(
            f"INSERT INTO {TABLE} "  # noqa: S608
            "(seam, model_setting, max_tokens, set_by, note, model_check, model_check_detail) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id",
            (seam, model_setting, max_tokens, set_by, note, model_check, model_check_detail),
        )
        new_id = cur.fetchone()["id"]
        cur.execute(f"SELECT {_COLS} {_FROM} WHERE r.id = %s", (new_id,))  # noqa: S608
        return SeamRoute(**cur.fetchone())


def latest(conn: psycopg.Connection, seam: str) -> SeamRoute | None:
    """The newest row for ``seam`` (a clear included), or None when the seam has never been routed. One index scan
    (``ix_llm_seam_route_seam_recorded``)."""
    with conn.cursor() as cur:
        cur.execute(
            f"SELECT {_COLS} {_FROM} WHERE r.seam = %s ORDER BY {_ORDER} LIMIT 1",  # noqa: S608
            (seam,),
        )
        row = cur.fetchone()
    return SeamRoute(**row) if row is not None else None


def latest_per_seam(conn: psycopg.Connection) -> dict[str, SeamRoute]:
    """``seam -> its newest row`` (a clear included), for every seam ever routed."""
    with conn.cursor() as cur:
        cur.execute(
            f"SELECT DISTINCT ON (r.seam) {_COLS} {_FROM} ORDER BY r.seam, {_ORDER}"  # noqa: S608
        )
        return {row["seam"]: SeamRoute(**row) for row in cur.fetchall()}


def history(conn: psycopg.Connection, limit: int) -> list[SeamRoute]:
    """The newest ``limit`` rows across every seam, newest first."""
    with conn.cursor() as cur:
        cur.execute(f"SELECT {_COLS} {_FROM} ORDER BY {_ORDER} LIMIT %s", (limit,))  # noqa: S608
        return [SeamRoute(**row) for row in cur.fetchall()]
