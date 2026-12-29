"""The Issues tab's Failing fetches card (docs/ADMIN.md, "Failing fetches"): every nightly fetch still failing,
read-only, from the run records (``pipeline/failing_fetches.py``). A company never shows as a card, and no raw
error text is sent.
"""

from __future__ import annotations

from datetime import date
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends
from pydantic import BaseModel

from app.deps import get_conn
from app.routers import admin as admin_status
from pipeline.cron_run_log import list_run_logs
from pipeline.failing_fetches import RECORDS_READ, failing_fetches
from pipeline.name_errors import leg_label
from pipeline.nightly_issues import finished_live
from pipeline.run_files import UnreadFile

router = APIRouter(prefix="/admin", tags=["admin"])


class AdminFailingFetchOut(BaseModel):
    """One company's failing fetch: ``leg`` its key, ``fetch`` its plain name. ``passes`` counts the passes
    running that failed; ``at_least`` = it was already failing on the oldest record read. ``reason`` is an HTTP
    status, or that there was none."""

    security_id: UUID
    ticker: str | None = None
    cik: str | None = None
    leg: str
    fetch: str
    passes: int
    at_least: bool
    since: date | None = None
    last_failed: date | None = None
    reason: str


class AdminFailingFetchesOut(BaseModel):
    """The card. ``asof``: the newest finished live pass. ``passes_read`` 0 = none among the ``records_read``
    newest run records, so nothing is known. ``unreadable_runs`` (``newer_unreadable`` of them newer than that
    pass) and ``unreadable_rows`` count what could not be read, so a failure may be missing."""

    asof: date | None = None
    passes_read: int = 0
    records_read: int = 0
    unreadable_runs: int = 0
    newer_unreadable: int = 0
    unreadable_rows: int = 0
    rows: list[AdminFailingFetchOut] = []


@router.get("/failing-fetches", response_model=AdminFailingFetchesOut)
def get_admin_failing_fetches(
    conn: psycopg.Connection = Depends(get_conn),
) -> AdminFailingFetchesOut:
    """Every nightly fetch still failing, one row per company and fetch, from the newest 20 run records. A row
    leaves once a pass that tried the fetch gets it clean. READ-ONLY."""
    unread: list[UnreadFile] = []
    payloads = list_run_logs(limit=RECORDS_READ, unread=unread)
    got = failing_fetches(payloads)
    live = finished_live(payloads)
    newest = next((i for i, d in enumerate(payloads) if live and d is live[0]), len(payloads))
    tickers, ciks = admin_status._identities(conn, list({r.security_id for r in got.rows}))
    return AdminFailingFetchesOut(
        asof=got.asof,
        passes_read=got.passes_read,
        records_read=len(payloads),
        unreadable_runs=len(unread),
        newer_unreadable=sum(1 for u in unread if u.newer <= newest),
        unreadable_rows=got.unreadable,
        rows=[
            AdminFailingFetchOut(
                security_id=r.security_id,
                ticker=tickers.get(r.security_id) or r.ticker,
                cik=ciks.get(r.security_id),
                leg=r.leg,
                fetch=leg_label(r.leg),
                passes=r.passes,
                at_least=r.at_least,
                since=r.since,
                last_failed=r.last_failed,
                reason=r.reason,
            )
            for r in got.rows
        ],
    )
