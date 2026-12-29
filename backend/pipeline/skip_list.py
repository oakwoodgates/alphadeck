"""Admin's read of the skipped filings: one line per kind, and the sorted, filtered page under a kind.

Reads the newest finished live pass (``newest_skip_pass``). One from before the list has no rows
(``rows_recorded`` false); a pass that covered only some theses holds only their skips (``coverage``). The page
also serves the companies discovery found with no company-list entry (``missing_rows``), the data flags' unread
inputs (``unread_rows``) and the jobs' unreadable run records (``hidden_run_rows``). Pure.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from typing import Any

from pipeline.cron_run_log import is_finished, thesis_covered
from pipeline.hidden_runs import HiddenRun
from pipeline.ingest_skips import ROW_COLUMNS, ROWS_KEY
from skips.kinds import NIGHTLY_ISSUES, RUN_REPORT, SkipKind, kinds_showing
from skips.tally import row_name
from workbench.discovery_skip_log import FoundCompany

SORTS = (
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
)
PAGE_SIZE_MAX = 200


def newest_skip_pass(payloads: Iterable[Mapping[str, Any]]) -> Mapping[str, Any] | None:
    """The newest finished live pass that diffed its skips, or ``None`` (the list starts with the next run)."""
    for doc in payloads:
        if (
            isinstance(doc, Mapping)
            and doc.get("mode") == "live"
            and is_finished(dict(doc))
            and doc.get("ingest_skips_evaluated") is True
        ):
            return doc
    return None


@dataclass(frozen=True)
class Coverage:
    """How many of the pass's roster theses it walked. ``partial`` = it did not cover some
    (``thesis_covered``), so its skips are only the covered theses' (the others' stand on an older pass,
    unlisted here).
    """

    covered: int
    roster: int

    @property
    def partial(self) -> bool:
        return self.covered < self.roster


def coverage(doc: Mapping[str, Any] | None) -> Coverage | None:
    """The pass's thesis coverage, read the way the skip baseline reads it (``thesis_covered``).
    ``None`` without a pass or a ``theses`` list (such an artifact reads whole, as ``is_full_roster``).
    """
    theses = doc.get("theses") if doc else None
    if not isinstance(theses, list):
        return None
    entries = [t for t in theses if isinstance(t, Mapping)]
    return Coverage(covered=sum(1 for t in entries if thesis_covered(t)), roster=len(entries))


def _count(v: object) -> int:
    if isinstance(v, bool):
        return 0
    if isinstance(v, int):
        return max(v, 0)
    return len(v) if isinstance(v, list) else 0  # an older artifact kept the new filings as a list


@dataclass(frozen=True)
class KindLine:
    """One kind's line: how many are standing on the pass, how many are new since the one before."""

    spec: SkipKind
    total: int
    new: int
    rows_recorded: bool


def kind_lines(doc: Mapping[str, Any] | None) -> list[KindLine]:
    """Every run-report kind, in registry order, zero or not."""
    counts = doc.get("ingest_skips") if doc else None
    rows = doc.get(ROWS_KEY) if doc else None
    out: list[KindLine] = []
    for spec in kinds_showing(RUN_REPORT):
        block = counts.get(spec.key) if isinstance(counts, Mapping) else None
        block = block if isinstance(block, Mapping) else {}
        out.append(
            KindLine(
                spec=spec,
                total=_count(block.get("total")),
                new=_count(block.get("new")),
                rows_recorded=isinstance(rows, Mapping) and isinstance(rows.get(spec.key), list),
            )
        )
    return out


def new_loss_lines(payloads: Iterable[Mapping[str, Any]]) -> list[KindLine]:
    """The Nightly issues lines: each kind shown there with new filings on the newest pass (loud only when new)."""
    return [
        k
        for k in kind_lines(newest_skip_pass(payloads))
        if NIGHTLY_ISSUES in k.spec.shows and k.spec.loud_when_new and k.new
    ]


@dataclass(frozen=True)
class SkipRow:
    """One row of a kind's list. ``row_id`` is unique within the kind: the name of a skipped filing's row (``skips.tally.row_name``),
    the company's identity for a company with no company-list entry (``security_id`` ``None``, as on a
    daily-index filing; only discovery rows have ``name``, ``found_by`` and ``last_found``), or an unread flag input's key (only those rows have
    ``source``, the file or record)."""

    row_id: str
    accession: str | None
    security_id: str | None
    ticker: str | None
    cik: str | None
    form: str | None
    filed: date | None
    other_cik: str | None
    reason: str | None
    new: bool
    name: str | None = None
    found_by: str | None = None
    last_found: date | None = None
    source: str | None = None


def _date(v: object) -> date | None:
    try:
        return date.fromisoformat(str(v)[:10]) if v else None
    except ValueError:  # quiet: the row still shows, with a blank filed date
        return None


def _str(v: object) -> str | None:
    return str(v) if v not in (None, "") else None


def kind_rows(doc: Mapping[str, Any] | None, kind: str) -> list[dict[str, Any]]:
    """The raw rows of ``kind`` on the pass as dicts keyed by ``ROW_COLUMNS``; a malformed row is skipped
    and counted by ``dropped_rows``."""
    block = doc.get(ROWS_KEY) if doc else None
    if not isinstance(block, Mapping):
        return []
    cols = block.get("columns")
    cols = list(cols) if isinstance(cols, list) else list(ROW_COLUMNS)
    rows = block.get(kind)
    out: list[dict[str, Any]] = []
    for r in rows if isinstance(rows, list) else []:
        if isinstance(r, list) and len(r) == len(cols):
            out.append(dict(zip(cols, r, strict=True)))
    return out


def dropped_rows(doc: Mapping[str, Any] | None, kind: str) -> int:
    """How many stored rows of ``kind`` could not be read (shown, never silently lost)."""
    block = doc.get(ROWS_KEY) if doc else None
    rows = block.get(kind) if isinstance(block, Mapping) else None
    return len(rows) - len(kind_rows(doc, kind)) if isinstance(rows, list) else 0


def to_rows(raw: Iterable[Mapping[str, Any]], ciks: Mapping[str, str | None]) -> list[SkipRow]:
    out: list[SkipRow] = []
    for r in raw:
        acc, sid = _str(r.get("accession")), _str(r.get("security_id"))
        cik = ciks.get(sid) if sid else _str(r.get("cik"))
        if acc is None or (sid is None and cik is None):
            continue  # quiet: the route counts it as a row it could not read
        out.append(
            SkipRow(
                row_id=row_name(acc, sid),
                accession=acc,
                security_id=sid,
                ticker=_str(r.get("ticker")),
                cik=cik,
                form=_str(r.get("form")),
                filed=_date(r.get("filed")),
                other_cik=_str(r.get("other_cik")),
                reason=_str(r.get("reason")),
                new=r.get("new") is True,
            )
        )
    return out


def missing_rows(companies: Iterable[FoundCompany]) -> list[SkipRow]:
    """The companies discovery found with no company-list entry, as rows of the same list."""
    return [
        SkipRow(
            row_id=c.latest.company,
            accession=c.latest.accession,
            security_id=None,
            ticker=c.latest.ticker,
            cik=c.latest.cik,
            form=c.latest.form,
            filed=c.latest.filed,
            other_cik=None,
            reason=None,
            new=c.new,
            name=c.latest.name,
            found_by=", ".join(c.found_by),
            last_found=c.last_found.date(),
        )
        for c in companies
    ]


def unread_rows(
    raw: Iterable[Mapping[str, Any]],
    tickers: Mapping[str, str | None],
    ciks: Mapping[str, str | None],
) -> list[SkipRow]:
    """The data flags' unread inputs (``pipeline.flag_inputs``), as rows of the same list. A row with no
    ``security_id`` is a record that is not one company's."""
    return [
        SkipRow(
            row_id=str(r["key"]),
            accession=None,
            security_id=(sid := _str(r.get("security_id"))),
            ticker=tickers.get(sid or ""),
            cik=ciks.get(sid or ""),
            form=None,
            filed=None,
            other_cik=None,
            reason=_str(r.get("reason")),
            new=r.get("new") is True,
            source=_str(r.get("source")),
        )
        for r in raw
    ]


def hidden_run_rows(found: Iterable[HiddenRun]) -> list[SkipRow]:
    """The jobs' unreadable run records, as rows of the same list: ``name`` the job, ``source`` the file,
    ``last_found`` the day the run started. ``new`` is always false: the list has no run before it to compare.
    """
    return [
        SkipRow(
            row_id=h.path,
            accession=None,
            security_id=None,
            ticker=None,
            cik=None,
            form=None,
            filed=None,
            other_cik=None,
            reason=None,
            new=False,
            name=h.job,
            last_found=h.file.started_on,
            source=h.path,
        )
        for h in found
    ]


@dataclass(frozen=True)
class RowQuery:
    """The list view: ``q`` matches ticker, name, CIK, accession or source (case-insensitive substring); ``form`` is
    exact; ``since`` and ``until`` bound the filed date, inclusive (a row with no date never matches a
    bound); ``new_only`` keeps the new. ``sort`` is one of ``SORTS``; ``page`` counts from 1."""

    q: str | None = None
    form: str | None = None
    since: date | None = None
    until: date | None = None
    new_only: bool = False
    sort: str = "filed"
    desc: bool = True
    page: int = 1
    page_size: int = 50


def _matches(r: SkipRow, qy: RowQuery) -> bool:
    if qy.q:
        needle = qy.q.strip().lower()
        hay = " ".join(
            x for x in (r.ticker, r.name, r.cik, r.accession, r.other_cik, r.source) if x
        ).lower()
        if needle not in hay:
            return False
    if qy.form and (r.form or "") != qy.form:
        return False
    if qy.since and (r.filed is None or r.filed < qy.since):
        return False
    if qy.until and (r.filed is None or r.filed > qy.until):
        return False
    return not (qy.new_only and not r.new)


def _key(sort: str):
    def k(r: SkipRow) -> tuple:
        v: object
        if sort == "company":
            v = (r.ticker or "").upper()
        elif sort in ("filed", "last_found"):
            day = getattr(r, sort)
            v = day.isoformat() if day else ""
        elif sort == "name":
            v = (r.name or "").upper()
        elif sort == "new":
            v = r.new
        else:
            v = getattr(r, sort) or ""
        # a blank sorts last either way round only for the primary key; the row id breaks ties
        return (v == "", v, r.row_id)

    return k


@dataclass(frozen=True)
class RowPage:
    matched: int
    rows: list[SkipRow]
    forms: list[str]


def query_rows(rows: list[SkipRow], qy: RowQuery) -> RowPage:
    """Filter, sort and page ``rows``. ``forms`` lists every form on the kind, for the filter."""
    sort = qy.sort if qy.sort in SORTS else "filed"
    hit = [r for r in rows if _matches(r, qy)]
    blank = [r for r in hit if _key(sort)(r)[0]]
    full = sorted((r for r in hit if not _key(sort)(r)[0]), key=_key(sort), reverse=qy.desc)
    ordered = full + sorted(blank, key=lambda r: r.row_id)
    size = min(max(qy.page_size, 1), PAGE_SIZE_MAX)
    start = (max(qy.page, 1) - 1) * size
    forms = sorted({r.form for r in rows if r.form})
    return RowPage(matched=len(hit), rows=ordered[start : start + size], forms=forms)
