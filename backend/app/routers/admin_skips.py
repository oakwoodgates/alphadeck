"""The Issues tab's Skipped filings card (docs/ADMIN.md, "Skipped filings"): read-only.

One line per skip kind and the list under a kind, filtered, sorted and paged on the server. The kinds come from
the newest finished live pass (``pipeline/skip_list.py``), the discovery runs
(``workbench/discovery_skip_log.py``), the nightly check of the data flags' inputs (``pipeline/flag_inputs.py``)
and the jobs' unreadable run records (``pipeline/hidden_runs.py``). A pass that walked only some theses says so
(``partial``). A company never shows as a card.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, replace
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
from pipeline import cron_run_log, flag_inputs, skip_list
from pipeline.hidden_runs import hidden_runs
from securities import master, sec_tickers
from skips.kinds import (
    DISCOVERY_RUNS,
    FLAG_INPUTS,
    KINDS,
    RUN_FILES,
    RUN_REPORT,
    kinds_showing,
)
from workbench import discovery_skip_log

router = APIRouter(prefix="/admin", tags=["admin"])
_log = logging.getLogger(__name__)

SkipSort = Literal[
    "company",
    "name",
    "cik",
    "form",
    "filed",
    "accession",
    "other_cik",
    "reason",
    "found_by",
    "last_found",
    "source",
    "new",
]
SkipSource = Literal["nightly", "discovery", "flags", "runs"]
SkipDir = Literal["asc", "desc"]
PAGE_SIZE_DEFAULT = 50
PAGE_MAX = 10_000
_FORM_MAX = 40


class AdminSkipKindOut(BaseModel):
    """One kind's line. ``tone``: ``loss`` or ``correct`` (always quiet). ``source`` and what ``new`` means there:
    ``nightly`` (skipped filings) and ``flags`` (unread data-flag inputs), not on the pass before; ``discovery`` (a
    ticker at SEC, no company-list entry), first found by the newest run; ``runs`` (jobs' unreadable run records),
    never. ``rows_recorded`` false = no list."""

    kind: str
    source: SkipSource = "nightly"
    label: str
    detail: str
    tone: str
    total: int
    new: int
    rows_recorded: bool


class AdminSkipsOut(BaseModel):
    """The Skipped filings card: the pass read (null when no live pass has diffed its skips), the discovery
    runs that kept a list, and one line per kind. ``partial`` = a catch-up pass that walked
    ``theses_covered`` of ``theses_total`` theses, so the nightly counts hold only theirs."""

    asof: date | None = None
    started_at: datetime | None = None
    newer_unreadable: int = 0  # nightly run records newer than the pass read that could not be read
    partial: bool = False
    theses_covered: int | None = None
    theses_total: int | None = None
    discovery_runs: int = 0
    discovery_newest: datetime | None = None
    discovery_unreadable: int = 0  # stored lists and rows that could not be read
    discovery_no_ticker: int = 0  # found filers SEC's ticker file shows no ticker for
    discovery_unchecked: int = 0  # every found filer, when that file could not be read
    discovery_file_at: datetime | None = None  # when the cached copy of that file was written
    # the nightly check of the data flags' inputs: its pass (null = none yet), and a newer pass's failed check
    flag_inputs_asof: date | None = None
    flag_inputs_error: str | None = None
    kinds: list[AdminSkipKindOut] = []


class AdminSkipRowOut(BaseModel):
    """One row, ``row_id`` unique within the kind: a skipped filing (``other_cik`` a correct skip, ``reason`` a loss);
    an unread data-flag input (``source`` the file or record); a company discovery found (``found_by`` the searches,
    ``last_found`` the newest run, a filing it was found in); or a job's unreadable run record (``name`` the job,
    ``source`` the file, ``last_found`` its day)."""

    row_id: str
    accession: str | None = None
    security_id: str | None = None
    ticker: str | None = None
    name: str | None = None
    found_by: str | None = None
    last_found: date | None = None
    cik: str | None = None
    form: str | None = None
    filed: date | None = None
    other_cik: str | None = None
    reason: str | None = None
    source: str | None = None
    new: bool = False
    filing_url: HttpUrlOut = None


class AdminSkipRowsOut(BaseModel):
    """One page of a kind's list. ``matched`` counts the rows the filters keep, ``total`` the kind's rows;
    ``forms`` every form on the kind. ``asof`` is the pass's date, or the newest discovery run's day.
    ``unreadable`` counts stored rows that could not be read. ``partial`` and ``rows_recorded``: as on the
    card."""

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


def _newest(runs: cron_run_log.RunLogs | None = None):
    return skip_list.newest_skip_pass(runs if runs is not None else cron_run_log.RunLogs())


def _asof(doc) -> date | None:
    try:
        return date.fromisoformat(str(doc["asof"])[:10]) if doc else None
    except (KeyError, ValueError):  # quiet: the list still shows, with its run day blank
        return None


def _started(doc) -> datetime | None:
    try:
        return datetime.fromisoformat(str(doc["started_at"])) if doc else None
    except (KeyError, ValueError):  # quiet: the list still shows, with the run's start blank
        return None


@dataclass(frozen=True)
class _Missing:
    """A discovery kind's list: ``found`` holds the listed companies only, ``no_ticker`` counts the rest.
    ``unchecked`` counts every company, with ``found`` empty, when SEC's ticker file could not be read.
    """

    found: discovery_skip_log.MissingList
    no_ticker: int = 0
    unchecked: int = 0

    @property
    def recorded(self) -> bool:
        return self.found.runs > 0 and not self.unchecked


def _missing(conn: psycopg.Connection, kind: str) -> _Missing:
    """The companies of a discovery kind that still have no company-list entry (matched exactly by CIK, or by
    ticker for a row with no CIK), split by the cached SEC ticker file. Never asks SEC."""
    got = discovery_skip_log.read_missing(kind)
    found = [c.latest for c in got.companies]
    with conn.transaction():
        ciks = master.ids_for_ciks(conn, [c.cik for c in found if c.cik], tenant_id=DATA_TENANT_ID)
        tickers = master.ids_for_tickers(
            conn, [c.ticker for c in found if c.ticker and not c.cik], tenant_id=DATA_TENANT_ID
        )
    left = [
        c
        for c in got.companies
        if (c.latest.cik not in ciks if c.latest.cik else c.latest.ticker not in tickers)
    ]
    by_cik = sec_tickers.cached_tickers_by_cik()
    if not by_cik:  # missing, damaged or empty: never read as "none of them is listed"
        return _Missing(replace(got, companies=()), unchecked=len(left))
    listed = discovery_skip_log.with_ticker(left, by_cik)
    return _Missing(replace(got, companies=listed), no_ticker=len(left) - len(listed))


@router.get("/skips", response_model=AdminSkipsOut)
def get_admin_skips(conn: psycopg.Connection = Depends(get_conn)) -> AdminSkipsOut:
    """The Skipped filings card: one line per kind on the newest finished live pass, one for the listed
    companies discovery found that have no company-list entry, one per kind of data-flag input the newest
    nightly check could not read, and one for the jobs' unreadable run records. READ-ONLY."""
    runs = cron_run_log.RunLogs()
    doc = _newest(runs)
    newer_unreadable = len(runs.unread)  # the walk stopped at ``doc``: only newer files so far
    flags = _flag_check()
    cov = skip_list.coverage(doc)
    discovery = [(k, _missing(conn, k.key)) for k in kinds_showing(DISCOVERY_RUNS)]
    return AdminSkipsOut(
        asof=_asof(doc),
        started_at=_started(doc),
        newer_unreadable=newer_unreadable,
        partial=bool(cov and cov.partial),
        theses_covered=cov.covered if cov else None,
        theses_total=cov.roster if cov else None,
        discovery_runs=max((m.found.runs for _, m in discovery), default=0),
        discovery_newest=next((m.found.newest for _, m in discovery), None),
        discovery_unreadable=max((m.found.unreadable for _, m in discovery), default=0),
        discovery_no_ticker=sum(m.no_ticker for _, m in discovery),
        discovery_unchecked=sum(m.unchecked for _, m in discovery),
        discovery_file_at=sec_tickers.cached_at(),
        flag_inputs_asof=_asof({"asof": flags.asof}) if flags and flags.asof else None,
        flag_inputs_error=flags.error if flags else None,
        kinds=[
            AdminSkipKindOut(
                kind=k.key,
                source="discovery",
                label=k.label,
                detail=k.detail,
                tone=k.tone,
                total=len(m.found.companies),
                new=sum(1 for c in m.found.companies if c.new),
                rows_recorded=m.recorded,
            )
            for k, m in discovery
        ]
        + [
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
        ]
        + [
            AdminSkipKindOut(
                kind=k.key,
                source="flags",
                label=k.label,
                detail=k.detail,
                tone=k.tone,
                total=total,
                new=new,
                rows_recorded=True,
            )
            for k, total, new in (flags.lines() if flags else [])
        ]
        + [
            AdminSkipKindOut(
                kind=k.key,
                source="runs",
                label=k.label,
                detail=k.detail,
                tone=k.tone,
                total=len(hidden_runs()),
                new=0,
                rows_recorded=True,
            )
            for k in kinds_showing(RUN_FILES)
        ],
    )


def _flag_check() -> flag_inputs.FlagInputCheck | None:
    return flag_inputs.latest(cron_run_log.RunLogs())


def _flag_rows(conn: psycopg.Connection, raw: list[dict]) -> list[skip_list.SkipRow]:
    ids = {str(r["security_id"]) for r in raw if r.get("security_id")}
    ciks = _ciks(conn, ids)
    with conn.transaction():
        tickers = master.tickers_for(conn, {UUID(s) for s in ciks}, tenant_id=DATA_TENANT_ID)
    return skip_list.unread_rows(raw, {str(k): v for k, v in tickers.items()}, ciks)


def _ciks(conn: psycopg.Connection, ids: set[str]) -> dict[str, str | None]:
    uuids = []
    for s in ids:
        try:
            uuids.append(UUID(s))
        except ValueError:  # quiet: the row is still listed, without a ticker or CIK
            continue
    if not uuids:
        return {}
    with conn.transaction():
        got = master.ciks_for(conn, uuids, tenant_id=DATA_TENANT_ID)
    return {str(k): v for k, v in got.items()}


_ACCESSION = re.compile(r"\d{10}-\d{2}-\d{6}")


def _url(cik: str | None, accession: str) -> str | None:
    if not _ACCESSION.fullmatch(accession):
        return None  # a filing SEC's list gave no accession for
    try:
        return filing_index_url(cik, accession) if cik else None
    except ValueError:  # quiet: the filing is still listed, without a link
        return None


@router.get("/skips/{kind}", response_model=AdminSkipRowsOut)
def get_admin_skip_rows(
    kind: str,
    q: str | None = Query(
        None, max_length=SEARCH_Q_MAX, description="ticker, name, CIK, accession or source"
    ),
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
    """One page of the list under ``kind`` (404 for a kind this card does not list), filtered, sorted and paged.
    READ-ONLY."""
    spec = KINDS.get(kind)
    if spec is None or not spec.shows & {RUN_REPORT, DISCOVERY_RUNS, FLAG_INPUTS, RUN_FILES}:
        raise HTTPException(status_code=404, detail="unknown skip kind")
    if DISCOVERY_RUNS in spec.shows:
        missing = _missing(conn, kind)
        found = missing.found
        rows = skip_list.missing_rows(found.companies)
        asof, partial = found.newest.date() if found.newest else None, False
        recorded, unreadable = missing.recorded, found.unreadable
    elif FLAG_INPUTS in spec.shows:
        flags = _flag_check()
        rows = _flag_rows(conn, flags.rows(kind)) if flags else []
        asof = _asof({"asof": flags.asof}) if flags and flags.asof else None
        partial, recorded, unreadable = False, bool(flags and flags.block), 0
    elif RUN_FILES in spec.shows:
        rows = skip_list.hidden_run_rows(hidden_runs())
        asof, partial, recorded, unreadable = None, False, True, 0
    else:
        doc = _newest()
        cov = skip_list.coverage(doc)
        line = next((k for k in skip_list.kind_lines(doc) if k.spec.key == kind), None)
        raw = skip_list.kind_rows(doc, kind)
        ciks = _ciks(conn, {str(r.get("security_id")) for r in raw if r.get("security_id")})
        rows = skip_list.to_rows(raw, ciks)
        asof, partial = _asof(doc), bool(cov and cov.partial)
        recorded = bool(line and line.rows_recorded)
        unreadable = skip_list.dropped_rows(doc, kind) + (len(raw) - len(rows))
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
        asof=asof,
        rows_recorded=recorded,
        partial=partial,
        total=len(rows),
        matched=got.matched,
        page=page,
        page_size=page_size,
        forms=got.forms,
        rows=[
            AdminSkipRowOut(
                row_id=r.row_id,
                accession=r.accession,
                security_id=r.security_id,
                ticker=r.ticker,
                name=r.name,
                found_by=r.found_by,
                last_found=r.last_found,
                cik=r.cik,
                form=r.form,
                filed=r.filed,
                other_cik=r.other_cik,
                reason=r.reason,
                source=r.source,
                new=r.new,
                filing_url=_url(r.cik, r.accession) if r.accession else None,
            )
            for r in got.rows
        ],
        unreadable=unreadable,
    )
