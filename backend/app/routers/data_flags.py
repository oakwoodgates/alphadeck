"""The shared "is this real?" DATA FLAGS (split plan S3) — two compute-on-read endpoints.

- ``GET /theses/{thesis_id}/data-flags?asof=`` — the Cockpit's read: per resolved basket member with a flag or
  a split on the list, its flags (which cells they reach, the reason, the evidence, since when, what clears
  it) and its split rows (the NamePanel's split section, the Scoreboard chart's split marker).
- ``GET /data-flags?asof=`` — every flagged name across the active basket union, each with the theses that
  hold it: the Admin list and the Board's ticker marks.

Each member also carries its quiet MARKERS (``notes`` — information, not a defect: a price history under a year,
so the 52-week checks cannot run yet), which never mark a row or a ticker.

Display-only (``domain/data_flags.py``): computed on read on the view's clock (``serve_view`` — a past as-of
reads what was public by then, #1), never stored, never on the call card, never an input to it, and never a
push alert (#7). The rules are ``pipeline/data_flags.py``.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from app import call_cache
from app.deps import get_conn, get_thesis_or_404, get_workspace
from domain.data_flags import DataFlag, MemberFlags, SplitLabel
from domain.links import HttpUrlOut
from domain.market_time import serve_view
from domain.scopes import DATA_TENANT_ID
from domain.settings import get_settings
from domain.text_types import AsofDate
from domain.thesis import Thesis
from pipeline import data_flags as flags_reader
from securities import master

router = APIRouter(tags=["data-flags"])


class DataFlagEvidenceOut(BaseModel):
    """One piece of evidence behind a flag: a label, and a link when the source has one (an SEC filing)."""

    label: str
    url: HttpUrlOut = None


class DataFlagOut(BaseModel):
    """One data issue on one name, as of the view's day (``domain/data_flags.py``). ``level``: ``in_doubt``
    (the number is shown grayed, the reason on hover) or ``known_wrong`` (the number is not shown: "—" with
    the reason). ``columns`` = the Cockpit cells it reaches (empty = no number on the row is touched: shown in
    the panel and Admin only). ``dates`` = the bars the Scoreboard chart shades. ``until`` = the day the issue
    stops applying: rows dated before it are in doubt (``insider_history_mixed``: the steward's cutoff; null =
    open-ended). ``call_affected`` = the split-night hold is holding this name's price triggers on the call card.
    """

    kind: str
    label: str
    level: Literal["in_doubt", "known_wrong"]
    reason: str
    clears: str
    since: date | None = None
    until: date | None = None
    affects: list[str] = Field(default_factory=list)
    columns: list[str] = Field(default_factory=list)
    dates: list[date] = Field(default_factory=list)
    evidence: list[DataFlagEvidenceOut] = Field(default_factory=list)
    call_affected: bool = False


class DataFlagSplitOut(BaseModel):
    """One split on the list as the NamePanel and the chart label it: announced (``sec_filed``), confirmed
    (``confirmed_by``), took effect (``took_effect``), history corrected (``corrected_on`` — only when Alpha
    Deck re-scaled the vendor's bars before it). ``factor`` = prices before ``effective_date`` x factor.
    ``bars_ago`` = how many bars the first bar at the new price sits before the view's newest bar.
    """

    key_date: date
    effective_date: date
    label: str
    factor: float
    direction: str
    status: str
    confirmed_via: str | None = None
    confirmed_by: str | None = None
    value_source: str | None = None
    sec_form: str | None = None
    sec_filed: date | None = None
    sec_url: HttpUrlOut = None
    polygon: bool = Field(default=False, title="Massive.com")
    note: str | None = None
    took_effect: bool = False
    corrected_on: date | None = None
    corrected_note: str | None = None
    bars_ago: int | None = None


class DataNoteOut(BaseModel):
    """A quiet marker on one name: information, not a defect (``short_price_history``). It never marks the row
    or grays a cell. ``since`` = when the condition began, ``until`` = when it stops applying."""

    kind: str
    label: str
    reason: str
    since: date | None = None
    until: date | None = None


class DataFlagThesisRefOut(BaseModel):
    id: UUID
    name: str


class MemberDataFlagsOut(BaseModel):
    """One name's flags, quiet markers and split rows. ``marked`` = some flag reaches a cell on its row (the
    row mark); a marker never sets it."""

    security_id: UUID
    ticker: str | None = None
    marked: bool = False
    flags: list[DataFlagOut] = Field(default_factory=list)
    splits: list[DataFlagSplitOut] = Field(default_factory=list)
    notes: list[DataNoteOut] = Field(default_factory=list)
    theses: list[DataFlagThesisRefOut] = Field(default_factory=list)


class DataFlagsResponse(BaseModel):
    """The data flags as of ``asof`` (computed on read, never stored). ``thesis_id`` is set on the per-thesis
    read (members with a flag, a marker or a split row) and null on the union read (members with a flag or a
    marker). ``names`` = how many names were judged."""

    thesis_id: UUID | None = None
    asof: date
    names: int = 0
    members: list[MemberDataFlagsOut] = Field(default_factory=list)


def _flag_out(f: DataFlag) -> DataFlagOut:
    return DataFlagOut(
        kind=f.kind,
        label=f.label,
        level=f.level,  # type: ignore[arg-type]
        reason=f.reason,
        clears=f.clears,
        since=f.since,
        until=f.until,
        affects=list(f.affects),
        columns=list(f.columns),
        dates=list(f.dates),
        evidence=[DataFlagEvidenceOut(label=e.label, url=e.url) for e in f.evidence],
        call_affected=f.call_affected,
    )


def _split_out(s: SplitLabel) -> DataFlagSplitOut:
    return DataFlagSplitOut(
        key_date=s.key_date,
        effective_date=s.effective_date,
        label=s.label,
        factor=s.factor,
        direction=s.direction,
        status=s.status,
        confirmed_via=s.confirmed_via,
        confirmed_by=s.confirmed_by,
        value_source=s.value_source,
        sec_form=s.sec_form,
        sec_filed=s.sec_filed,
        sec_url=s.sec_url,
        polygon=s.polygon,
        note=s.note,
        took_effect=s.took_effect,
        corrected_on=s.corrected_on,
        corrected_note=s.corrected_note,
        bars_ago=s.bars_ago,
    )


def _member_out(
    m: MemberFlags, theses: list[DataFlagThesisRefOut] | None = None
) -> MemberDataFlagsOut:
    return MemberDataFlagsOut(
        security_id=m.security_id,  # type: ignore[arg-type]
        ticker=m.ticker,
        marked=m.marked,
        flags=[_flag_out(f) for f in m.flags],
        splits=[_split_out(s) for s in m.splits],
        notes=[
            DataNoteOut(kind=n.kind, label=n.label, reason=n.reason, since=n.since, until=n.until)
            for n in m.notes
        ],
        theses=theses or [],
    )


def _read(
    conn: psycopg.Connection,
    *,
    tenant_id: UUID,
    ids: list[UUID],
    asof: date,
    view: tuple[datetime | None, Literal["record", "public"]] | None = None,
) -> dict[UUID, MemberFlags]:
    known_at, clock = view if view is not None else serve_view(asof)
    reads = flags_reader.artifact_reads()
    return flags_reader.read_flags(
        conn,
        tenant_id=tenant_id,
        security_ids=ids,
        tickers=master.tickers_for(conn, set(ids), tenant_id=tenant_id),
        asof=asof,
        known_at=known_at,
        clock=clock,
        stale_days=get_settings().tape_stale_days,
        readings=reads.readings,
        corrections=reads.corrections,
        refresh_failures=reads.refresh_failures,
        newly_missing=reads.newly_missing,
        missing_unproven=reads.missing_unproven,
    )


@router.get("/theses/{thesis_id}/data-flags", response_model=DataFlagsResponse)
def get_thesis_data_flags(
    asof: AsofDate = Query(..., description="as-of date; the flags use no data public after it"),
    conn: psycopg.Connection = Depends(get_conn),
    thesis: Thesis = Depends(get_thesis_or_404),
) -> DataFlagsResponse:
    """The data flags on one thesis's resolved basket at ``asof`` — which numbers on each row rest on data the
    platform knows is wrong or cannot vouch for, why, and what clears it — plus each name's quiet markers
    (information, not a defect) and split rows. Only names with a flag, a marker or a split row are listed.
    Computed on read, never stored; display-only."""
    return read_thesis_data_flags(conn, thesis, asof, view=serve_view(asof))


def read_thesis_data_flags(
    conn: psycopg.Connection,
    thesis: Thesis,
    asof: date,
    *,
    view: tuple[datetime | None, Literal["record", "public"]],
) -> DataFlagsResponse:
    """The per-thesis flags behind ``GET /theses/{id}/data-flags``; ``view`` is the clock the facts are read on
    (the route passes ``serve_view(asof)``)."""
    ids: list[UUID] = []
    for m in thesis.basket:
        if m.security_id is not None and m.security_id not in ids:
            ids.append(m.security_id)
    out = _read(conn, tenant_id=DATA_TENANT_ID, ids=ids, asof=asof, view=view)
    return DataFlagsResponse(
        thesis_id=thesis.id,
        asof=asof,
        names=len(ids),
        members=[_member_out(out[s]) for s in ids if out[s].flags or out[s].splits or out[s].notes],
    )


def read_member_data_flags(
    conn: psycopg.Connection,
    security_id: UUID,
    asof: date,
    *,
    view: tuple[datetime | None, Literal["record", "public"]],
) -> MemberDataFlagsOut | None:
    """Single-company counterpart to ``read_thesis_data_flags`` — returns ``None`` when the company has no
    active flags, splits, or notes at ``asof`` (the common case)."""
    out = _read(conn, tenant_id=DATA_TENANT_ID, ids=[security_id], asof=asof, view=view)
    m = out[security_id]
    if not (m.flags or m.splits or m.notes):
        return None
    return _member_out(m)


@router.get("/data-flags", response_model=DataFlagsResponse)
def get_data_flags(
    asof: AsofDate = Query(..., description="as-of date; the flags use no data public after it"),
    conn: psycopg.Connection = Depends(get_conn),
    tenant_id: UUID = Depends(get_workspace),
) -> DataFlagsResponse:
    """Every flagged or marked name across the active basket union at ``asof``, each with the theses holding
    it — the Admin list and the Board's marks (a marker never marks a ticker). Computed on read, never stored;
    display-only."""
    return read_data_flags(conn, asof=asof, tenant_id=tenant_id)


def read_data_flags(
    conn: psycopg.Connection,
    *,
    asof: date,
    tenant_id: UUID,
    view: tuple[datetime | None, Literal["record", "public"]] | None = None,
) -> DataFlagsResponse:
    """The union flags behind ``GET /data-flags`` and their wire shaping; ``view`` is the clock the facts are read
    on (omitted: ``serve_view(asof)``, what the route uses)."""
    known_at, clock = view if view is not None else serve_view(asof)

    def _compute() -> DataFlagsResponse:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT bm.security_id, t.id, t.name FROM basket_member bm JOIN thesis t ON t.id = bm.thesis_id "
                "WHERE t.archived_at IS NULL AND t.tenant_id = %s AND bm.security_id IS NOT NULL "
                "ORDER BY t.name, bm.ordinal",
                (tenant_id,),
            )
            rows = cur.fetchall()
        held: dict[UUID, list[DataFlagThesisRefOut]] = {}
        for r in rows:
            refs = held.setdefault(r["security_id"], [])
            if all(x.id != r["id"] for x in refs):
                refs.append(DataFlagThesisRefOut(id=r["id"], name=r["name"]))
        ids = list(held)
        out = _read(conn, tenant_id=DATA_TENANT_ID, ids=ids, asof=asof, view=(known_at, clock))
        members = [_member_out(out[s], held[s]) for s in ids if out[s].flags or out[s].notes]
        members.sort(key=lambda m: (not m.marked, m.ticker or str(m.security_id)))
        return DataFlagsResponse(asof=asof, names=len(ids), members=members)

    return call_cache.CACHE.get_or_compute_workspace(
        conn,
        kind="data_flags",
        workspace=tenant_id,
        subkey=(asof, known_at, clock),
        fn_token=hash((id(flags_reader.read_flags), id(flags_reader.run_reads))),
        compute=_compute,
    )
