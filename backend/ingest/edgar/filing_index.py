"""The filing-index ingest: one ``fact_filing_index`` row per filing a company's EDGAR index lists.

Reads the submissions JSON the filing legs already read. Insert-only: a stored
accession is never re-versioned, since listed fields drift. A row missing an accession, a form or
a readable date is skipped and counted. ``accepted`` is the listed time when trusted
(``acceptance.resolve_public_acceptance``), else NULL and counted; ``valid_from`` is its night, else
the filing date (invariant #1). ``is_xbrl`` is the row's ``isXBRL`` (NULL never counts as tagged).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg
from psycopg import sql

from db.session import DEFAULT_TENANT_ID
from ingest.edgar.acceptance import parse_filing_date, public_date, resolve_public_acceptance
from ingest.edgar.form8k import filing_index_url
from skips.dates import filed_or_report
from skips.tally import SkipReporter

TABLE = "fact_filing_index"

# the per-filing skip reasons (the operator reads these on the run's report)
SKIP_NO_ACCESSION = "no accession number"
SKIP_NO_FORM = "no form type"
SKIP_BAD_DATE = "unreadable filing date"
SKIP_LISTED_TWICE = "listed twice in the index (the first listing is stored)"
# every reason a skip can start with (the bad-date one carries the raw value after it)
SKIP_REASONS: tuple[str, ...] = (SKIP_NO_ACCESSION, SKIP_NO_FORM, SKIP_BAD_DATE, SKIP_LISTED_TWICE)


def parse_is_xbrl(raw: object) -> bool | None:
    """The submissions row's ``isXBRL`` (1 / 0, as a number or a string) as a boolean; None when it is missing or
    unreadable (never guessed: a NULL row never makes a 6-K count as tagged)."""
    text = str(raw if raw is not None else "").strip().lower()
    if text in ("1", "true"):
        return True
    if text in ("0", "false"):
        return False
    return None


@dataclass(frozen=True)
class FilingIndexResult:
    """One security's filing-index outcome: ``appended`` = filings stored for the first time; ``skipped`` = the
    rows that could not be stored, each ``(accession, or "row N" when it has none, reason)``;
    ``accepted_set_aside`` = how many of the APPENDED rows carried a listed acceptance time that was not trusted
    (stored NULL)."""

    appended: int = 0
    skipped: tuple[tuple[str, str], ...] = ()
    accepted_set_aside: int = 0


def stored_accessions(
    conn: psycopg.Connection, security_id: UUID, *, tenant_id: UUID = DEFAULT_TENANT_ID
) -> set[str]:
    """Every accession already stored for (tenant, security) — any version (the table is insert-only)."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT DISTINCT accession FROM fact_filing_index "
            "WHERE tenant_id = %s AND security_id = %s",
            (tenant_id, security_id),
        )
        return {r["accession"] for r in cur.fetchall()}


def ingest_filing_index(
    conn: psycopg.Connection,
    security_id: UUID,
    cik: str | int,
    rows: Iterable[Mapping[str, Any]],
    *,
    tenant_id: UUID = DEFAULT_TENANT_ID,
    recorded_at: datetime | None = None,
    skips: SkipReporter | None = None,
) -> FilingIndexResult:
    """Append the not-yet-stored filings of one security's index (the caller owns the transaction — no commit).

    ``rows`` is ``submissions.index_filings`` output (raw strings). ``recorded_at`` is a TEST seam only —
    production leaves it to the DB's ``now()`` (never backdated, #1). A row with no readable filing date is
    also reported to ``skips``."""
    seen = stored_accessions(conn, security_id, tenant_id=tenant_id)
    batch: list[dict[str, Any]] = []
    batched: set[str] = set()
    skipped: list[tuple[str, str]] = []
    set_aside = 0
    for i, r in enumerate(rows):
        accession = str(r.get("accession") or "").strip()
        form = str(r.get("form") or "").strip()
        label = accession or f"row {i}"
        if not accession:
            skipped.append((label, SKIP_NO_ACCESSION))
            continue
        if not form:
            skipped.append((label, SKIP_NO_FORM))
            continue
        raw_filed = str(r.get("filed") or "").strip()
        filed = filed_or_report(
            raw_filed, skips, accession=accession, form=form, parse=parse_filing_date
        )
        if filed is None:
            skipped.append((label, f"{SKIP_BAD_DATE} {raw_filed!r}"))
            continue
        if accession in seen:
            continue  # already stored — insert-only, the first sighting wins
        if accession in batched:
            skipped.append((label, SKIP_LISTED_TWICE))
            continue
        raw_accepted = str(r.get("accepted_raw") or "").strip()
        accepted = resolve_public_acceptance(raw_accepted, filed).at if raw_accepted else None
        if raw_accepted and accepted is None:
            set_aside += 1  # a listed time we do not trust: stored NULL, counted
        values: dict[str, Any] = {
            "tenant_id": tenant_id,
            "security_id": security_id,
            "form": form,
            "accession": accession,
            "filed": filed,
            "primary_doc": str(r.get("primary_doc") or "").strip() or None,
            "accepted": accepted,
            "is_xbrl": parse_is_xbrl(r.get("is_xbrl")),
            "source_ref": filing_index_url(cik, accession),
            "valid_from": public_date(accepted, filed),
        }
        if recorded_at is not None:
            values["recorded_at"] = recorded_at
        batch.append(values)
        batched.add(accession)
    if batch:
        cols = list(batch[0])
        query = sql.SQL("INSERT INTO {table} ({cols}) VALUES ({vals})").format(
            table=sql.Identifier(TABLE),
            cols=sql.SQL(", ").join(sql.Identifier(c) for c in cols),
            vals=sql.SQL(", ").join(sql.Placeholder(c) for c in cols),
        )
        with conn.cursor() as cur:
            cur.executemany(query, batch)  # ONE batched insert, never a round trip per filing
    return FilingIndexResult(
        appended=len(batch), skipped=tuple(skipped), accepted_set_aside=set_aside
    )
