"""Read model of the company-list conflicts: changes the refresh did not apply because another
company holds the ticker, for the Admin card and ``get_admin_status(section="master_refresh")``.

Read-only. Rows are the newest finished run artifact's record, overlaid with a live read: current
ticker and CIK, live cards (counted across workspaces, never named), last stored bar, the successor
scan and the steward's acknowledgments and renames. ``reading`` is a display label from exact
identifiers (invariant 11); it never decides a mapping or feeds a call.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import date, timedelta
from typing import Any
from uuid import UUID

import psycopg

from app.schemas_api import (
    AdminConflictAckOut,
    AdminConflictHolderOut,
    AdminConflictSuccessorOut,
    AdminMasterConflictOut,
    AdminPriceRepairsOut,
    AdminTickerChangeOut,
)
from domain.market_time import market_today
from domain.scopes import DATA_TENANT_ID
from domain.settings import get_settings
from pipeline.populate_master import ack_key
from repositories import company_list_repo
from repositories.company_list_repo import ConflictAck, StandingTickerChange, TickerChange

# a holder's tape is LIVE when its newest stored bar is this recent: the recency monitor's own threshold
# (``Settings.tape_stale_days``; its default when the monitor is off)
_DEFAULT_STALE_DAYS = 5


def _uuid(v: object) -> UUID | None:
    try:
        return v if isinstance(v, UUID) else UUID(str(v)) if v else None
    except (ValueError, TypeError):  # quiet: ``_bad_id`` counts a damaged id on the conflict
        return None


def _bad_id(v: object) -> bool:
    """A stored id that is there and is not an id (an absent one is a holder outside our list)."""
    return bool(v) and _uuid(v) is None


def _date(v: object) -> date | None:
    try:
        return date.fromisoformat(str(v)) if v else None
    except ValueError:  # quiet: the conflict is still listed, with that day blank
        return None


class _Live:
    """What the master, the live baskets, the price tapes and the steward's actions say NOW of the ids, CIKs and
    keys a conflict list names. A few SELECTs; empty when the read fails (the rows then carry the run's record
    alone)."""

    def __init__(self) -> None:
        self.rows: dict[UUID, Mapping[str, Any]] = {}
        self.cards_by_id: dict[UUID, set[UUID]] = {}
        self.cards_by_cik: dict[str, set[UUID]] = {}
        self.last_bar: dict[UUID, date] = {}
        self.acks: dict[str, ConflictAck] = {}
        self.renames: dict[UUID, StandingTickerChange] = {}

    @classmethod
    def read(
        cls,
        conn: psycopg.Connection,
        tenant_id: UUID,
        ids: Iterable[UUID],
        ciks: Iterable[str],
        keys: Iterable[str] = (),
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
        # the steward's actions: the active acknowledgments of these keys, the standing renames of these rows
        live.acks = company_list_repo.active_acks(conn, keys)
        wanted = set(ids)
        live.renames = {
            c.security_id: c
            for c in company_list_repo.standing_renames(conn)
            if c.security_id in wanted
        }
        return live


def _successors(
    repairs: AdminPriceRepairsOut | None,
) -> dict[tuple[UUID, str], AdminConflictSuccessorOut]:
    """``(holder security id, successor CIK) -> its successor state`` from the price-repairs read:
    ``recommended`` or ``adopted``. CIK equality only (invariant 11)."""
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


def ack_out(ack: ConflictAck) -> AdminConflictAckOut:
    """One acknowledgment (or revoke) row as the card and the routes answer it."""
    return AdminConflictAckOut(
        id=ack.id,
        action=ack.action,  # type: ignore[arg-type]
        key=ack.conflict_key,
        ticker=ack.ticker,
        reason=ack.reason,
        actor=ack.actor,
        created_at=ack.created_at,
        revokes=ack.revokes,
    )


def change_out(
    change: TickerChange, *, current_ticker: str | None = None, undoable: bool = False
) -> AdminTickerChangeOut:
    """One steward rename (or its undo) as the card and the routes answer it."""
    return AdminTickerChangeOut(
        id=change.id,
        security_id=change.security_id,
        action=change.action,  # type: ignore[arg-type]
        old_ticker=change.old_ticker,
        new_ticker=change.new_ticker,
        cik=(change.detail or {}).get("cik"),
        pinned=change.pin_change_id is not None,
        actor=change.actor,
        created_at=change.created_at,
        current_ticker=current_ticker,
        undoable=undoable,
    )


def standing_renames_out(conn: psycopg.Connection) -> list[AdminTickerChangeOut]:
    """Every standing steward rename with its Undo state (SELECTs only, in the caller's transaction)."""
    return [
        change_out(c, current_ticker=c.current.get("ticker"), undoable=c.undoable)
        for c in company_list_repo.standing_renames(conn)
    ]


def rename_refusal(
    c: AdminMasterConflictOut, *, live_ok: bool, today: date | None = None
) -> str | None:
    """Why the steward may NOT apply this conflict's rename now (the route's 409), or ``None`` when
    it is offered. Offered only for a ``rename`` reading ``held_by_delisted_row`` with a readable
    live overlay, our row and every holder where the run saw them, and no holder with a stored bar
    within ``tape_stale_days``.
    """
    if c.kind != "rename" or c.security_id is None or not c.old_ticker:
        return "only a rename the refresh left can be applied"
    if c.renamed is not None:
        return f"already renamed to {c.renamed.new_ticker} by the steward"
    if c.reading != "held_by_delisted_row":
        return (
            f"the conflict reads {c.reading.replace('_', ' ')}: the rename is applied only where every holder "
            "is a row whose CIK SEC's file no longer lists"
        )
    if c.unreadable:
        return "part of the refresh's record of this conflict could not be read; the next refresh checks again"
    if not live_ok:
        return "the rows now could not be read"
    if (c.current_ticker or "").upper() != c.old_ticker.upper():
        return f"our row is now {c.current_ticker or 'not found'}; the next refresh checks again"
    days = get_settings().tape_stale_days or _DEFAULT_STALE_DAYS
    live_since = (today or market_today()) - timedelta(days=days)
    for h in c.holders:
        if h.current_ticker is None or h.current_ticker.upper() != c.ticker.upper():
            return "a holder row moved since the refresh; the next refresh checks again"
        if h.current_cik != h.cik:
            return f"a holder row now files under CIK {h.current_cik or 'none'}; the next refresh checks again"
        if h.last_bar is not None and h.last_bar > live_since:
            return (
                f"the holder on CIK {h.cik} has a live price tape (last bar {h.last_bar}); it may be pricing "
                "another company already"
            )
    return None


def _conflict_rows(doc: Mapping[str, Any] | None) -> tuple[list[dict[str, Any]], int]:
    """``(the run's conflicts that name a ticker, the ones that could not be read)``."""
    rows: list[dict[str, Any]] = []
    unread = 0
    for c in ((doc or {}).get("plan") or {}).get("conflicts") or []:
        if isinstance(c, dict) and c.get("ticker"):
            rows.append(c)
        else:
            unread += 1
    return rows, unread


def conflicts_unreadable(doc: Mapping[str, Any] | None) -> int:
    """How many of the run's conflicts ``conflicts_out`` cannot list."""
    return _conflict_rows(doc)[1]


def scan_unread(repairs: AdminPriceRepairsOut | None, repairs_unread: bool = False) -> bool:
    """Whether the successor-CIK scan could not be fully read (``repairs_unread``: the whole price-repairs read
    failed), so a conflict here may be a company's successor without saying so."""
    return repairs_unread or (repairs is not None and repairs.successor_unreadable > 0)


def conflicts_out(
    conn: psycopg.Connection | None,
    doc: Mapping[str, Any] | None,
    repairs: AdminPriceRepairsOut | None = None,
    *,
    repairs_unread: bool = False,
) -> tuple[list[AdminMasterConflictOut], str | None]:
    """``(the run's conflicts with the live overlay, why the overlay failed or None)``. ``doc`` is
    the newest finished run artifact (None: no rows). A fault in the live read costs the overlay,
    never the rows. No rename is offered while ``scan_unread`` holds. Owed rows (touching a live basket, neither acknowledged nor renamed) come first,
    then the run's order."""
    plan = (doc or {}).get("plan") or {}
    raw, _unread = _conflict_rows(doc)
    if not raw:
        return [], None
    renamed = {
        u for u in (_uuid(r.get("security_id")) for r in plan.get("renames") or []) if u is not None
    }
    tenant = _uuid((doc or {}).get("tenant_id")) or DATA_TENANT_ID
    ids = {u for c in raw for u in [_uuid(c.get("security_id"))] if u is not None}
    ids |= {
        u
        for c in raw
        for h in c.get("holders") or []
        if isinstance(h, dict)
        for u in [_uuid(h.get("security_id"))]
        if u
    }
    ciks = {str(c["cik"]) for c in raw if c.get("cik")}
    keys = {ack_key(c) for c in raw}
    live, error = _Live(), None
    if conn is not None:
        try:
            with conn.transaction():
                live = _Live.read(conn, tenant, ids, ciks, keys)
        except Exception as e:  # noqa: BLE001  # quiet: shown on the conflict card as this error
            live, error = _Live(), f"{type(e).__name__}: {e}"[:300]
    live_ok = conn is not None and error is None
    unread_scan = scan_unread(repairs, repairs_unread)
    successors = _successors(repairs)

    out: list[AdminMasterConflictOut] = []
    for c in raw:
        cik = str(c.get("cik") or "")
        ticker = str(c["ticker"])
        holders: list[AdminConflictHolderOut] = []
        moved = False
        successor = None
        unread = int(_bad_id(c.get("security_id")))
        for h in c.get("holders") or []:
            if not isinstance(h, dict):
                unread += 1
                continue
            unread += int(_bad_id(h.get("security_id")))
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
        key = ack_key(c)
        ack = live.acks.get(key)
        change = live.renames.get(own) if own else None
        if change is not None and change.new_ticker.upper() != ticker.upper():
            change = None  # a steward rename of our row onto ANOTHER ticker is not this conflict's
        touches = cards > 0 or any(h.cards > 0 for h in holders)
        row = AdminMasterConflictOut(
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
            touches_basket=touches,
            cards=cards,
            current_ticker=own_now["ticker"] if own_now is not None else None,
            last_bar=live.last_bar.get(own) if own else None,
            moved_since=moved,
            successor=successor,
            key=key,
            owed=touches and ack is None and change is None,
            acknowledgment=ack_out(ack) if ack is not None else None,
            renamed=(
                change_out(
                    change, current_ticker=change.current.get("ticker"), undoable=change.undoable
                )
                if change is not None
                else None
            ),
            unreadable=unread,
        )
        row.rename_offer = not unread_scan and rename_refusal(row, live_ok=live_ok) is None
        out.append(row)
    out.sort(key=lambda r: not r.owed)  # stable: the run's order within each group
    return out, error
