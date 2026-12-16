"""8-K corporate-event ingest: one ``fact_corporate_event`` row per (security, 8-K filing).

Reads the submissions JSON the Form 4 leg already fetches, so the tape costs no document fetch.
Every filing in ``CORPORATE_EVENT_FORMS`` is stored with its verbatim ``form`` and item codes, not
only the detector's cut (invariant #9). An unchanged surface (form, items, filed) appends nothing;
a changed one appends a new version. ``valid_from`` is the filing's public date
(``acceptance.public_date``). Item codes only: no document text, no model.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg

from db.bitemporal import append_fact
from db.session import DEFAULT_TENANT_ID
from domain.settings import get_settings
from ingest.edgar.acceptance import (
    cached_header_acceptance,
    public_date,
    resolve_public_acceptance,
)


@dataclass(frozen=True)
class Form8kResult:
    """One security's 8-K ingest outcome: ``appended`` = brand-new filings stored; ``reversioned`` =
    new VERSIONS of already-stored filings whose fact surface changed (items resolved / a corrected
    filed date) — the exceptional path, reported loudly only when nonzero."""

    appended: int = 0
    reversioned: int = 0
    # rows appended this run with no trusted acceptance (dated by the filing date)
    dated_by_filing: int = 0


def filing_acceptance(
    f: dict[str, Any],
    filed: date,
    prior: dict[str, Any] | None,
    cache_dir: Path | None,
) -> datetime | None:
    """The acceptance an appended 8-K or 13D/G row stores: this filing's trusted time
    (``resolve_public_acceptance``: the listed time, else the cached header), else the stored
    version's for the same filing date (a re-version never loses a known time), else ``None``."""
    res = resolve_public_acceptance(
        f.get("accepted"),
        filed,
        lambda: cached_header_acceptance(cache_dir, f["accession"]),
    )
    if res.at is not None:
        return res.at
    if prior is not None and prior.get("filed") == filed:
        return prior.get("accepted")
    return None


def filing_index_url(cik: str | int, accession: str) -> str:
    """The EDGAR filing-index URL for an accession — the row's checkable source (#6). The same shape
    the SPAC radar records (``radar/spac.py::_filing_index_url``)."""
    nodash = accession.replace("-", "")
    return f"{get_settings().sec_archives_base}/{int(cik)}/{nodash}/{accession}-index.htm"


def existing_8k_events(
    conn: psycopg.Connection, security_id: UUID, *, tenant_id: UUID = DEFAULT_TENANT_ID
) -> dict[str, dict[str, Any]]:
    """The LATEST stored version of each 8-K accession for (tenant, security) — the compare surface
    (form / items / filed) the append-if-changed reads. Accession is the filing identity (the
    natural key's lead within the security scope); the latest version per accession is what the
    as-of read would return at now, so "unchanged vs latest" == "the tape already says this"."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT DISTINCT ON (accession) accession, form, items, filed, accepted "
            "FROM fact_corporate_event WHERE tenant_id = %s AND security_id = %s "
            "ORDER BY accession, recorded_at DESC, id DESC",
            (tenant_id, security_id),
        )
        return {r["accession"]: r for r in cur.fetchall()}


def ingest_form8k(
    conn: psycopg.Connection,
    security_id: UUID,
    cik: str | int,
    filings: list[dict[str, Any]],
    *,
    tenant_id: UUID = DEFAULT_TENANT_ID,
    recorded_at=None,
    cache_dir: Path | None = None,
) -> Form8kResult:
    """Append-if-changed the 8-K tape for one security; no commit here.

    ``filings`` is ``submissions.form8k_filings`` output; ``items`` None means not yet resolved,
    stored as NULL and re-versioned once it resolves. ``cache_dir`` is where a cached header is
    looked up, never fetched. ``recorded_at`` is a test seam.
    """
    existing = existing_8k_events(conn, security_id, tenant_id=tenant_id)
    appended = 0
    reversioned = 0
    dated_by_filing = 0
    for f in filings:
        filed = date.fromisoformat(f["filed"])
        items = f["items"]
        prior = existing.get(f["accession"])
        if prior is not None and (
            prior["form"] == f["form"] and prior["items"] == items and prior["filed"] == filed
        ):
            continue  # the tape already says this — no duplicate append
        accepted = filing_acceptance(f, filed, prior, cache_dir)
        if accepted is None:
            dated_by_filing += 1
        values = {
            "tenant_id": tenant_id,
            "security_id": security_id,
            "form": f["form"],
            "items": items,
            "accession": f["accession"],
            "filed": filed,
            "accepted": accepted,
            "source_ref": filing_index_url(cik, f["accession"]),
            # the acceptance's market-time date (an evening 8-K counts that night), else the
            # filing date
            "valid_from": public_date(accepted, filed),
        }
        if recorded_at is not None:
            values["recorded_at"] = recorded_at
        append_fact(conn, "fact_corporate_event", values)
        if prior is None:
            appended += 1
        else:
            reversioned += 1
    return Form8kResult(appended=appended, reversioned=reversioned, dated_by_filing=dated_by_filing)
