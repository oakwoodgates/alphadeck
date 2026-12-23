"""The companies discovery runs found that have no company-list entry: one file per run, and the merged
list Admin's Skipped filings card reads. A file keeps every one, so a company that lists later shows
without another run.

The job writes its tally here once. A file never holds the card, the user, the run id or a term: the
steward reads it (invariant 12). Never a fact, never on the call path.
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from uuid import uuid4

from skips.tally import MissingCompany, listed_date

_log = logging.getLogger("alphadeck.discovery")

# On the ``/data`` volume in the container; tests redirect it.
_DEFAULT_DIR = Path(__file__).resolve().parents[2] / "data" / "discovery_skips"

COLUMNS = ("kind", "found_by", "cik", "ticker", "name", "form", "filed", "accession")


def write_missing(rows: Iterable[MissingCompany], *, base_dir: Path | None = None) -> bool:
    """Write one finished run's companies, none included (an empty run still moves what "new" means).
    ``False`` when the file could not be written: the caller reports it. Never raises."""
    try:
        now = datetime.now(timezone.utc)
        home = base_dir or _DEFAULT_DIR
        home.mkdir(parents=True, exist_ok=True)
        payload = {
            "written_at": now.isoformat(),
            "columns": list(COLUMNS),
            "rows": [
                [
                    r.kind,
                    r.found_by,
                    r.cik,
                    r.ticker,
                    r.name,
                    r.form,
                    r.filed.isoformat() if r.filed else None,
                    r.accession,
                ]
                for r in rows
            ],
        }
        path = home / f"{now.strftime('%Y%m%dT%H%M%S%fZ')}-{uuid4().hex[:8]}.json"
        part = path.with_suffix(".part")  # a reader never sees half a file
        part.write_text(json.dumps(payload), encoding="utf-8")
        os.replace(part, path)
        return True
    except Exception:  # quiet: the caller reports a list that was not saved to the issue log
        _log.exception("discovery skip list write failed (fail-open: the run is unaffected)")
        return False


@dataclass(frozen=True)
class FoundCompany:
    """One company over every run: ``latest`` is its newest sighting, ``found_by`` every search that found
    it, ``last_found`` the newest run that did, ``new`` = no run before the newest one found it."""

    latest: MissingCompany
    found_by: tuple[str, ...]
    last_found: datetime
    new: bool


@dataclass(frozen=True)
class MissingList:
    """Every run's companies merged. ``runs`` counts the files read, ``newest`` is the newest run, and
    ``unreadable`` counts the files and rows that could not be read."""

    runs: int
    newest: datetime | None
    unreadable: int
    companies: tuple[FoundCompany, ...]


_Run = tuple[datetime, tuple[MissingCompany, ...], int]


@lru_cache(maxsize=256)
def _read(path: str, _mtime_ns: int) -> _Run | None:
    """One file as ``(written_at, rows, rows that did not read)``, or ``None`` when it does not read at
    all. Cached: a written file never changes."""
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
        written_at, columns, raw = (
            datetime.fromisoformat(doc["written_at"]),
            doc["columns"],
            doc["rows"],
        )
        if written_at.tzinfo is None:
            raise ValueError("a naive written_at")
    except (OSError, ValueError, KeyError, TypeError):
        return None  # quiet: read_missing counts the file in ``unreadable``
    rows: list[MissingCompany] = []
    unreadable = 0
    for r in raw:
        try:
            got = dict(zip(columns, r, strict=True))
            company = MissingCompany(**{**got, "filed": listed_date(got["filed"])})
            if not (company.cik or company.ticker or company.accession):
                raise ValueError("no identity")
            rows.append(company)
        except (ValueError, KeyError, TypeError):
            unreadable += 1
    return written_at, tuple(rows), unreadable


def read_missing(kind: str, *, base_dir: Path | None = None) -> MissingList:
    """The companies of ``kind`` over every run on disk, one row per company, oldest run first."""
    home = base_dir or _DEFAULT_DIR
    runs: list[_Run] = []
    unreadable = 0
    for f in sorted(home.glob("*.json")) if home.is_dir() else []:
        run = _read(str(f), f.stat().st_mtime_ns)
        if run is None:
            unreadable += 1
            continue
        runs.append(run)
        unreadable += run[2]
    runs.sort(key=lambda r: r[0])
    merged: dict[str, FoundCompany] = {}
    for i, (written_at, rows, _) in enumerate(runs):
        for row in rows:
            if row.kind != kind:
                continue  # quiet: another kind's row, listed under that kind
            seen = merged.get(row.company)
            if seen is None:
                merged[row.company] = FoundCompany(
                    row, (row.found_by,), written_at, new=i == len(runs) - 1
                )
                continue  # quiet: the company's first sighting, just recorded
            newest = (
                row if row.filed and row.filed >= (seen.latest.filed or row.filed) else seen.latest
            )
            merged[row.company] = replace(
                seen,
                latest=replace(
                    newest,
                    name=newest.name or row.name or seen.latest.name,
                    ticker=newest.ticker or row.ticker or seen.latest.ticker,
                ),
                found_by=tuple(sorted({*seen.found_by, row.found_by})),
                last_found=written_at,
            )
    return MissingList(
        runs=len(runs),
        newest=runs[-1][0] if runs else None,
        unreadable=unreadable,
        companies=tuple(merged.values()),
    )


def with_ticker(
    companies: Iterable[FoundCompany], tickers_by_cik: Mapping[str, tuple[str, ...]]
) -> tuple[FoundCompany, ...]:
    """The companies SEC's ticker file lists, by exact CIK, each under the file's first ticker. One with no
    CIK cannot be matched, so it is not among them."""
    out: list[FoundCompany] = []
    for c in companies:
        tickers = tickers_by_cik.get(c.latest.cik.zfill(10)) if c.latest.cik else None
        if tickers:
            out.append(replace(c, latest=replace(c.latest, ticker=tickers[0])))
    return tuple(out)
