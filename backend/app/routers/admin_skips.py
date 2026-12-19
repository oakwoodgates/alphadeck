"""The Issues tab's Skipped filings card (docs/ADMIN.md, "Skipped filings"): read-only.

One line per skip kind from the newest finished live pass (``pipeline/skip_list.py``), and the list
under a kind, filtered, sorted and paged on the server. A pass that walked only some theses says so
(``partial``): its lines and lists hold only those theses' skips. Reads the run artifacts and the company list;
writes nothing. A company shows as ticker and CIK, never a card.
"""

from __future__ import annotations

import logging
from datetime import date, datetime
from typing import Literal
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from app.deps import get_conn
from domain.links import HttpUrlOut
from domain.scopes import DATA_TENANT_ID
from domain.text_types import SEARCH_Q_MAX, RequestDate
from ingest.edgar.form8k import filing_index_url
from pipeline import cron_run_log, skip_list
from securities import master
from skips.kinds import KINDS, RUN_REPORT

router = APIRouter(prefix="/admin", tags=["admin"])
_log = logging.getLogger(__name__)

SkipSort = Literal["company", "cik", "form", "filed", "accession", "other_cik", "reason", "new"]
SkipDir = Literal["asc", "desc"]
PAGE_SIZE_DEFAULT = 50
PAGE_MAX = 10_000
_FORM_MAX = 40


class AdminSkipKindOut(BaseModel):
    """One kind's line. ``tone`` is ``loss`` (a new one is loud) or ``correct`` (always quiet); ``total`` is how
    many stand on the pass, ``new`` how many were not skipped on the pass before. ``rows_recorded`` = the pass kept
    the list under the kind (false on a pass written before the list existed: the list starts with the next run).
    """

    kind: str
    label: str
    detail: str
    tone: str
    total: int
    new: int
    rows_recorded: bool


class AdminSkipsOut(BaseModel):
    """The Skipped filings card: the pass read (``asof``, ``started_at``; null when no live pass has diffed its
    skips yet) and one line per kind, losses first. ``partial`` = a catch-up pass that walked ``theses_covered`` of
    its ``theses_total`` theses: every count and list holds only those theses' skips (both null when the pass kept
    no thesis list)."""

    asof: date | None = None
    started_at: datetime | None = None
    partial: bool = False
    theses_covered: int | None = None
    theses_total: int | None = None
    kinds: list[AdminSkipKindOut] = []


class AdminSkipRowOut(BaseModel):
    """One skipped filing: the company it was read for (``ticker``, ``cik`` from the company list), the filing
    (``form``, ``filed``, ``accession``, ``filing_url``), ``other_cik`` (the company a correct skip belongs to),
    ``reason`` (a loss kind only) and ``new`` (not skipped on the pass before)."""

    accession: str
    security_id: str
    ticker: str | None = None
    cik: str | None = None
    form: str | None = None
    filed: date | None = None
    other_cik: str | None = None
    reason: str | None = None
    new: bool = False
    filing_url: HttpUrlOut = None


class AdminSkipRowsOut(BaseModel):
    """One page of a kind's list. ``matched`` counts the rows the filters keep (``total`` the kind's rows on the
    pass); ``forms`` every form on the kind, for the filter. ``rows_recorded`` false = the pass predates the list.
    ``partial`` = the pass walked only some theses, so the list holds only theirs. ``unreadable`` counts stored rows
    that could not be read."""

    kind: str
    label: str
    asof: date | None = None
    rows_recorded: bool = False
    partial: bool = False
    total: int = 0
    matched: int = 0
    page: int = 1
    page_size: int = PAGE_SIZE_DEFAULT
    forms: list[str] = []
    rows: list[AdminSkipRowOut] = []
    unreadable: int = 0


def _newest():
    return skip_list.newest_skip_pass(cron_run_log.RunLogs())


def _asof(doc) -> date | None:
    try:
        return date.fromisoformat(str(doc["asof"])[:10]) if doc else None
    except (KeyError, ValueError):
        return None


def _started(doc) -> datetime | None:
    try:
        return datetime.fromisoformat(str(doc["started_at"])) if doc else None
    except (KeyError, ValueError):
        return None


@router.get("/skips", response_model=AdminSkipsOut)
def get_admin_skips() -> AdminSkipsOut:
    """The Skipped filings card: one line per kind on the newest finished live pass. READ-ONLY."""
    doc = _newest()
    cov = skip_list.coverage(doc)
    return AdminSkipsOut(
        asof=_asof(doc),
        started_at=_started(doc),
        partial=bool(cov and cov.partial),
        theses_covered=cov.covered if cov else None,
        theses_total=cov.roster if cov else None,
        kinds=[
            AdminSkipKindOut(
                kind=k.spec.key,
                label=k.spec.label,
                detail=k.spec.detail,
                tone=k.spec.tone,
                total=k.total,
                new=k.new,
                rows_recorded=k.rows_recorded,
            )
            for k in skip_list.kind_lines(doc)
        ],
    )


def _ciks(conn: psycopg.Connection, ids: set[str]) -> dict[str, str | None]:
    uuids = []
    for s in ids:
        try:
            uuids.append(UUID(s))
        except ValueError:
            continue
    if not uuids:
        return {}
    with conn.transaction():
        got = master.ciks_for(conn, uuids, tenant_id=DATA_TENANT_ID)
    return {str(k): v for k, v in got.items()}


def _url(cik: str | None, accession: str) -> str | None:
    try:
        return filing_index_url(cik, accession) if cik else None
    except ValueError:
        return None


@router.get("/skips/{kind}", response_model=AdminSkipRowsOut)
def get_admin_skip_rows(
    kind: str,
    q: str | None = Query(None, max_length=SEARCH_Q_MAX, description="ticker, CIK or accession"),
    form: str | None = Query(None, max_length=_FORM_MAX),
    since: RequestDate | None = Query(None, description="filed on or after"),
    until: RequestDate | None = Query(None, description="filed on or before"),
    new_only: bool = Query(False),
    sort: SkipSort = Query("filed"),
    dir: SkipDir = Query("desc"),
    page: int = Query(1, ge=1, le=PAGE_MAX),
    page_size: int = Query(PAGE_SIZE_DEFAULT, ge=1, le=skip_list.PAGE_SIZE_MAX),
    conn: psycopg.Connection = Depends(get_conn),
) -> AdminSkipRowsOut:
    """One page of the list under ``kind`` (404 for a kind not in the run report), filtered, sorted and paged.
    READ-ONLY."""
    spec = KINDS.get(kind)
    if spec is None or RUN_REPORT not in spec.shows:
        raise HTTPException(status_code=404, detail="unknown skip kind")
    doc = _newest()
    cov = skip_list.coverage(doc)
    line = next((k for k in skip_list.kind_lines(doc) if k.spec.key == kind), None)
    raw = skip_list.kind_rows(doc, kind)
    ciks = _ciks(conn, {str(r.get("security_id")) for r in raw if r.get("security_id")})
    rows = skip_list.to_rows(raw, ciks)
    got = skip_list.query_rows(
        rows,
        skip_list.RowQuery(
            q=q,
            form=form,
            since=since,
            until=until,
            new_only=new_only,
            sort=sort,
            desc=dir == "desc",
            page=page,
            page_size=page_size,
        ),
    )
    return AdminSkipRowsOut(
        kind=kind,
        label=spec.label,
        asof=_asof(doc),
        rows_recorded=bool(line and line.rows_recorded),
        partial=bool(cov and cov.partial),
        total=len(rows),
        matched=got.matched,
        page=page,
        page_size=page_size,
        forms=got.forms,
        rows=[
            AdminSkipRowOut(
                accession=r.accession,
                security_id=r.security_id,
                ticker=r.ticker,
                cik=r.cik,
                form=r.form,
                filed=r.filed,
                other_cik=r.other_cik,
                reason=r.reason,
                new=r.new,
                filing_url=_url(r.cik, r.accession),
            )
            for r in got.rows
        ],
        unreadable=skip_list.dropped_rows(doc, kind) + (len(raw) - len(rows)),
    )
