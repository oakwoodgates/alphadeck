"""The checks that keep the decision log possible, and the call a decision is stamped with.

Only an impossible record is refused: takes and closes out of order, or a company that is not on the
card. Nothing here reads a card's state or verdict to refuse a decision (invariant 5)."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime, time, timedelta
from typing import Any
from uuid import UUID

import psycopg
from fastapi import HTTPException

from app.schemas_api import DecisionIn
from domain.call import CallCard
from domain.market_time import market_tz
from domain.thesis import Position, Thesis
from repositories import calls_repo

LOCK_WAIT_MS = 2_000


def lock_card(conn: psycopg.Connection, thesis: Thesis) -> None:
    """Hold the card's row for the transaction, so two posts on one card cannot both pass the checks;
    503 past ``LOCK_WAIT_MS``. ``NO KEY`` does not conflict with the key-share lock the nightly's
    insert into ``calls`` takes, so a post never waits on it."""
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT set_config('lock_timeout', %s, true)", (f"{LOCK_WAIT_MS}ms",))
            cur.execute(
                "SELECT 1 FROM thesis WHERE id = %s AND tenant_id = %s FOR NO KEY UPDATE",
                (thesis.id, thesis.tenant_id),
            )
    except psycopg.errors.LockNotAvailable as exc:
        conn.rollback()
        raise HTTPException(
            status_code=503,
            detail="this card is being saved elsewhere. Try again in a moment",
            headers={"Retry-After": "2"},
        ) from exc


def _refuse(detail: str) -> HTTPException:
    return HTTPException(status_code=422, detail=detail)


def _latest_trade(rows: Sequence[dict[str, Any]]) -> dict[str, Any] | None:
    """The non-voided take or close that decides the position, in the log's own order."""
    voided = {r["voids"] for r in rows if r["action"] == "void"}
    trades = [r for r in rows if r["action"] in ("take", "close") and r["id"] not in voided]
    return max(trades, key=lambda r: (r["decision_date"], r["seq"]), default=None)


def _check_void(body: DecisionIn, rows: Sequence[dict[str, Any]]) -> None:
    if body.voids is None:
        raise _refuse("void requires `voids` — the id of the row to void")
    target = next((r for r in rows if r["id"] == body.voids), None)
    if target is None:
        raise _refuse("voids: no such decision on this thesis")
    if target["action"] == "void":
        raise _refuse("a void cannot be voided — append a fresh take/pass/close instead")
    if any(r["action"] == "void" and r["voids"] == body.voids for r in rows):
        raise _refuse("that decision is already voided")
    latest = _latest_trade(rows)
    if target["action"] != "pass" and latest is not None and target["id"] != latest["id"]:
        raise _refuse("undo the later take or close first")


def _check_order(
    body: DecisionIn, rows: Sequence[dict[str, Any]], open_pos: Position | None
) -> None:
    if body.action == "take" and open_pos is not None:
        raise _refuse(
            "an open position already exists for this thesis (one per thesis in v1) — "
            "close it before logging a new take"
        )
    if body.action == "close" and open_pos is None:
        raise _refuse("no open position to close on this thesis")
    latest = _latest_trade(rows)
    if latest is not None and body.decision_date < latest["decision_date"]:
        raise _refuse(
            f"this card's last take or close is dated {latest['decision_date']}, so a take or close "
            "cannot be dated before it. To correct an earlier entry, undo the later ones first, "
            "newest first"
        )
    if latest is None and open_pos is not None and open_pos.opened_on is not None:
        if body.decision_date < open_pos.opened_on:
            raise _refuse(
                f"this card's position was opened on {open_pos.opened_on}, so a close cannot be "
                "dated before it"
            )


def _company(body: DecisionIn, thesis: Thesis, open_pos: Position | None) -> UUID | None:
    """The company to store. A close takes the open position's, which may have left the card since;
    any other decision names one in the basket or on the exclusion list, or none."""
    sid = body.security_id
    if body.action == "close" and open_pos is not None:
        if sid is None or sid == open_pos.security_id:
            return open_pos.security_id
        if open_pos.security_id is None:
            raise _refuse(
                "the open take was logged for the whole card, so its close cannot name a company"
            )
        raise _refuse(
            "the open position is in a different company. Close the company the take named"
        )
    on_card = {m.security_id for m in thesis.basket} | {e.security_id for e in thesis.exclusions}
    if sid is not None and sid not in on_card:
        raise _refuse(
            "that company is not on this card. Pick a company on the card, or log the decision for "
            "the whole card"
        )
    return sid


def check(
    body: DecisionIn,
    *,
    thesis: Thesis,
    rows: Sequence[dict[str, Any]],
    open_pos: Position | None,
    today: date,
) -> UUID | None:
    """Refuse (422) a decision that cannot have happened; else return the company to store. ``rows``
    is the card's whole log and ``open_pos`` its position today, both read under ``lock_card``."""
    if body.decision_date > today:
        raise _refuse(
            "decision_date cannot be in the future — the log records decisions already made"
        )
    if body.action == "void":
        _check_void(body, rows)
    elif body.voids is not None:
        raise _refuse("only a void can name another decision to undo")
    if body.action in ("take", "close"):
        _check_order(body, rows, open_pos)
    return _company(body, thesis, open_pos)


def standing_call(
    conn: psycopg.Connection, thesis_id: UUID, decision_date: date, *, today: date
) -> CallCard | None:
    """The call of record a decision is stamped with, if any. Dated today: the newest call. Dated
    earlier: the newest call for a night before that date, as recorded by the end of that date in
    market time (a night's call is made after its session)."""
    if decision_date >= today:
        return calls_repo.latest_at_or_before(conn, thesis_id, today)
    day_end = datetime.combine(decision_date + timedelta(days=1), time.min, tzinfo=market_tz())
    return calls_repo.latest_at_or_before(
        conn, thesis_id, decision_date - timedelta(days=1), recorded_before=day_end
    )
