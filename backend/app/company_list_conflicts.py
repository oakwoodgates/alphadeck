"""The company-list CONFLICTS read model (S28): the changes the weekly refresh did not apply because another
company holds the ticker (``securities/master_refresh.py`` rule 4), as the Admin "Company list conflicts" card
and ``get_admin_status(section="master_refresh")`` read them.

Read-only, like every Admin read (docs/ADMIN.md, "Rules of the page"): the rows are the newest FINISHED run
artifact's own record (``pipeline.populate_master.latest_finished_master_run``), overlaid with a live look at the
same rows: the master's current ticker and CIK, the live cards holding them (any workspace, counted, never named),
each row's last stored bar, and the nightly successor-CIK scan the status read already built (T7). Nothing here
settles a conflict; the links on the card lead to the tools that can (the successor Adopt on Price feed repairs).

``reading`` is a deterministic label from exact identifiers (invariant 11), for display only. It never decides a
mapping and never feeds a call.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import date
from typing import Any
from uuid import UUID

import psycopg

from app.schemas_api import (
    AdminConflictHolderOut,
    AdminConflictSuccessorOut,
    AdminMasterConflictOut,
    AdminPriceRepairsOut,
)
from domain.scopes import DATA_TENANT_ID


def _uuid(v: object) -> UUID | None:
    try:
        return v if isinstance(v, UUID) else UUID(str(v)) if v else None
    except (ValueError, TypeError):
        return None


def _date(v: object) -> date | None:
    try:
        return date.fromisoformat(str(v)) if v else None
    except ValueError:
        return None


class _Live:
    """What the master, the live baskets and the price tapes say NOW of the ids and CIKs a conflict list names.
    Three SELECTs; empty when the read fails (the rows then carry the run's record alone)."""

    def __init__(self) -> None:
        self.rows: dict[UUID, Mapping[str, Any]] = {}
        self.cards_by_id: dict[UUID, set[UUID]] = {}
        self.cards_by_cik: dict[str, set[UUID]] = {}
        self.last_bar: dict[UUID, date] = {}

    @classmethod
    def read(
        cls, conn: psycopg.Connection, tenant_id: UUID, ids: Iterable[UUID], ciks: Iterable[str]
    ) -> _Live:
        live = cls()
        ids, ciks = sorted(set(ids), key=str), sorted(set(ciks))
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, cik, ticker FROM security_master "
                "WHERE tenant_id = %s AND (id = ANY(%s) OR cik = ANY(%s))",
                (tenant_id, ids, ciks),
            )
            live.rows = {r["id"]: r for r in cur.fetchall()}
            # the live cards in ANY workspace: the master is DATA and every workspace's baskets read it (the
            # refresh's own ``_live_basket_ids`` rule); counted only, so no card name crosses a workspace
            cur.execute(
                "SELECT bm.security_id, sm.cik, bm.thesis_id FROM basket_member bm "
                "JOIN thesis t ON t.id = bm.thesis_id JOIN security_master sm ON sm.id = bm.security_id "
                "WHERE sm.tenant_id = %s AND t.archived_at IS NULL AND (sm.id = ANY(%s) OR sm.cik = ANY(%s))",
                (tenant_id, ids, ciks),
            )
            for r in cur.fetchall():
                live.cards_by_id.setdefault(r["security_id"], set()).add(r["thesis_id"])
                if r["cik"]:
                    live.cards_by_cik.setdefault(r["cik"], set()).add(r["thesis_id"])
            known = [i for i in ids if i in live.rows]
            if known:
                cur.execute(
                    "SELECT security_id, max(d) AS d FROM fact_price_eod "
                    "WHERE security_id = ANY(%s) GROUP BY security_id",
                    (known,),
                )
                live.last_bar = {r["security_id"]: r["d"] for r in cur.fetchall()}
        return live


def _successors(
    repairs: AdminPriceRepairsOut | None,
) -> dict[tuple[UUID, str], AdminConflictSuccessorOut]:
    """``(holder security id, successor CIK) -> its T7 state``, from the price-repairs read the status already
    built: a recommendation waiting, or a standing Adopt. CIK EQUALITY only (invariant 11)."""
    out: dict[tuple[UUID, str], AdminConflictSuccessorOut] = {}
    if repairs is None:
        return out
    for row in repairs.successor or []:
        if row.change is not None and row.change.new_cik:
            out[(row.security_id, row.change.new_cik)] = AdminConflictSuccessorOut(
                holder_security_id=row.security_id, holder_ticker=row.ticker, state="adopted"
            )
        elif row.recommended:
            out[(row.security_id, row.recommended)] = AdminConflictSuccessorOut(
                holder_security_id=row.security_id, holder_ticker=row.ticker, state="recommended"
            )
    for c in repairs.cik_applied or []:
        if c.new_cik:
            out.setdefault(
                (c.security_id, c.new_cik),
                AdminConflictSuccessorOut(
                    holder_security_id=c.security_id, holder_ticker=c.ticker, state="adopted"
                ),
            )
    return out


def _reading(
    holders: list[AdminConflictHolderOut],
    successor: AdminConflictSuccessorOut | None,
    renamed: set[UUID],
) -> str:
    """The first label that holds, in the documented order (``AdminMasterConflictOut``)."""
    if successor is not None:
        return "possible_successor"
    rows = [h for h in holders if h.security_id is not None]
    if holders and len(rows) == len(holders) and all(h.security_id in renamed for h in rows):
        return "holder_renamed_away"
    if any(h.lists_ticker for h in holders):
        return "listed_twice"
    if any(h.cards > 0 for h in holders):
        return "held_by_basket_row"
    if rows and all(h.listed_in_file is False for h in rows):
        return "held_by_delisted_row"
    return "held"


def conflicts_out(
    conn: psycopg.Connection | None,
    doc: Mapping[str, Any] | None,
    repairs: AdminPriceRepairsOut | None = None,
) -> tuple[list[AdminMasterConflictOut], str | None]:
    """``(the run's conflicts with the live overlay, why the overlay could not be read or None)``. ``doc`` is the
    newest finished run artifact (``None`` = none yet: no rows). SELECTs only, in the caller's transaction; a fault
    in the live read costs the overlay, never the rows. Order: the rows touching a live basket first, then the
    run's own order."""
    plan = (doc or {}).get("plan") or {}
    raw = [c for c in plan.get("conflicts") or [] if isinstance(c, dict) and c.get("ticker")]
    if not raw:
        return [], None
    renamed = {
        u for u in (_uuid(r.get("security_id")) for r in plan.get("renames") or []) if u is not None
    }
    tenant = _uuid((doc or {}).get("tenant_id")) or DATA_TENANT_ID
    ids = {u for c in raw for u in [_uuid(c.get("security_id"))] if u is not None}
    ids |= {
        u for c in raw for h in c.get("holders") or [] for u in [_uuid(h.get("security_id"))] if u
    }
    ciks = {str(c["cik"]) for c in raw if c.get("cik")}
    live, error = _Live(), None
    if conn is not None:
        try:
            with conn.transaction():
                live = _Live.read(conn, tenant, ids, ciks)
        except Exception as e:  # noqa: BLE001 — the overlay is a passenger on the rows
            live, error = _Live(), f"{type(e).__name__}: {e}"[:300]
    live_ok = conn is not None and error is None
    successors = _successors(repairs)

    out: list[AdminMasterConflictOut] = []
    for c in raw:
        cik = str(c.get("cik") or "")
        ticker = str(c["ticker"])
        holders: list[AdminConflictHolderOut] = []
        moved = False
        successor = None
        for h in c.get("holders") or []:
            if not isinstance(h, dict):
                continue
            sid = _uuid(h.get("security_id"))
            now = live.rows.get(sid) if sid else None
            if sid and now is not None and str(now["ticker"]).upper() != ticker.upper():
                moved = True
            holders.append(
                AdminConflictHolderOut(
                    cik=h.get("cik"),
                    security_id=sid,
                    ticker=str(h.get("ticker") or ticker),
                    name=h.get("name"),
                    listed_in_file=h.get("listed_in_file"),
                    lists_ticker=h.get("lists_ticker"),
                    cards=(
                        (
                            len(live.cards_by_id.get(sid, ()))
                            if live_ok
                            else int(bool(h.get("in_basket")))  # no overlay: the run's own flag
                        )
                        if sid
                        else 0
                    ),
                    current_ticker=now["ticker"] if now is not None else None,
                    current_cik=now["cik"] if now is not None else None,
                    last_bar=live.last_bar.get(sid) if sid else None,
                )
            )
            if sid and successor is None:
                successor = successors.get((sid, cik))
        own = _uuid(c.get("security_id"))
        own_now = live.rows.get(own) if own else None
        old = c.get("old_ticker")
        if own_now is not None and old and str(own_now["ticker"]).upper() != str(old).upper():
            moved = True
        cards = (
            len(live.cards_by_cik.get(cik, ()))
            if live_ok
            else int(bool(c.get("in_basket")) and c.get("kind") != "new_company")
        )
        out.append(
            AdminMasterConflictOut(
                kind=str(c.get("kind") or ""),
                cik=cik,
                ticker=ticker,
                old_ticker=old,
                security_id=own,
                name=c.get("name"),
                detail=str(c.get("detail") or ""),
                holders=holders,
                first_seen=_date(c.get("first_seen")),
                refreshes_seen=c.get("refreshes_seen"),
                reading=_reading(holders, successor, renamed),  # type: ignore[arg-type]
                touches_basket=cards > 0 or any(h.cards > 0 for h in holders),
                cards=cards,
                current_ticker=own_now["ticker"] if own_now is not None else None,
                last_bar=live.last_bar.get(own) if own else None,
                moved_since=moved,
                successor=successor,
            )
        )
    out.sort(key=lambda r: not r.touches_basket)  # stable: the run's order within each group
    return out, error
