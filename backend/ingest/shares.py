"""Ingest a shares-outstanding fact (the Workbench's market cap derives from it on read), and date
when a count became public.

``source_ref`` is the filing cover or XBRL fact the count came from, never a model guess. Distinct
from ``fact_dilution.shares_outstanding``. Append-only; the caller owns the transaction.
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg

from db.bitemporal import append_fact
from db.change_stamp import mark_changed
from db.session import DEFAULT_TENANT_ID
from domain import ads
from domain.scopes import require_write_tenant
from ingest.edgar.acceptance import cached_listings, filing_date_bound, resolve_listed_filing

# ``https://www.sec.gov/Archives/edgar/data/<cik>/...`` — the CIK a cover citation names
_CIK_RE = re.compile(r"/edgar/data/(\d+)/")


def cik_of_source_ref(source_ref: str) -> int | None:
    """The CIK an EDGAR archive URL names, else ``None``."""
    m = _CIK_RE.search(source_ref or "")
    return int(m.group(1)) if m else None


def cover_rows(companyfacts: dict[str, Any] | None) -> list[dict[str, Any]]:
    """``dei:EntityCommonStockSharesOutstanding`` rows (the cover counts) of one companyfacts document."""
    node = (
        (companyfacts or {})
        .get("facts", {})
        .get("dei", {})
        .get("EntityCommonStockSharesOutstanding", {})
    )
    return list(node.get("units", {}).get("shares", []))


def count_publication(
    rows: list[dict[str, Any]],
    listings: dict[str, tuple[str, str]],
    shares: float,
    as_of: date,
    cache_dir: Path | None = None,
) -> tuple[str | None, datetime | None]:
    """``(accession, acceptance)`` of the earliest filing whose companyfacts cover row carries
    exactly ``shares`` as of exactly ``as_of``, else ``(None, None)``. The acceptance is the trusted
    listed one, else the end of the filing date in ET, so it is never early. A cover row dated after
    its own filing never dates a count. Pure but for cached header reads."""
    from ingest.edgar.extract import (
        cover_after_filing,  # local: the extractor's import graph is wide
    )

    want = as_of.isoformat()
    hits = [
        r
        for r in rows
        if r.get("end") == want
        and r.get("filed")
        and r.get("accn")
        and _num(r.get("val")) == float(shares)
        and not cover_after_filing(as_of, date.fromisoformat(r["filed"]))
    ]
    if not hits:
        return None, None
    first = min(hits, key=lambda r: (r["filed"], r["accn"]))
    filed = date.fromisoformat(first["filed"])
    at = resolve_listed_filing(listings, first["accn"], filed, cache_dir).at
    return first["accn"], at if at is not None else filing_date_bound(filed)


def _num(v: Any) -> float | None:
    try:
        return float(v)
    except (TypeError, ValueError):  # quiet: not a number, so it equals no count
        return None


# ``https://www.sec.gov/Archives/edgar/data/<cik>/<accession, 18 digits>/<document>`` — one filing's document
_DOC_RE = re.compile(r"/edgar/data/(\d+)/(\d{18})/([^/?#\s]+)$")


def cited_filing(source_ref: str | None) -> tuple[int, str, str] | None:
    """``(cik, accession, document)`` an EDGAR archive DOCUMENT URL names (the accession dashed,
    ``0001104659-26-019130``), else ``None`` (an index page, a free-text reference, another host's URL).
    """
    m = _DOC_RE.search((source_ref or "").strip())
    if m is None:
        return None
    digits = m.group(2)
    return int(m.group(1)), f"{digits[:10]}-{digits[10:12]}-{digits[12:]}", m.group(3)


def cited_publication(
    cache_dir: Path | None,
    cik: str | int | None,
    source_ref: str | None,
    shares: float,
    as_of: date,
) -> tuple[str | None, datetime | None]:
    """``(accession, acceptance)`` of the cited filing when its inline cover is dated exactly
    ``as_of`` and states exactly ``shares`` (the cover figure, a tagged total or one class's count),
    else ``(None, None)``. Reads the EDGAR cache on disk only. The filing must be the company's own
    and listed in its cached index; the acceptance follows ``count_publication``'s rule."""
    from ingest.edgar import inline_xbrl  # local: the extractor's import graph is wide
    from ingest.edgar.acceptance import filing_date_bound, parse_filing_date
    from ingest.edgar.extract import cover_after_filing

    cited = cited_filing(source_ref)
    if cache_dir is None or cited is None:
        return None, None
    ref_cik, accession, document = cited
    if cik and int(cik) != ref_cik:
        return None, None  # another company's filing never dates this company's count
    try:
        raw = (Path(cache_dir) / "forms" / accession / document).read_text(
            encoding="utf-8", errors="replace"
        )
    except OSError:  # quiet: not cached, so the count dates later, never early
        return None, None
    cover = inline_xbrl.read_cover(raw)
    if cover is None or cover.asof != as_of:
        return None, None
    stated = {cover.figure, *(c.value for c in cover.counted)}
    if cover.total is not None:
        stated.add(cover.total.value)
    if float(shares) not in stated:
        return None, None
    listings = cached_listings(cache_dir, ref_cik)
    listing = listings.get(accession)
    filed = parse_filing_date(listing[0]) if listing is not None else None
    if filed is None or cover_after_filing(as_of, filed):
        return None, None
    at = resolve_listed_filing(listings, accession, filed, cache_dir).at
    return accession, at if at is not None else filing_date_bound(filed)


def cited_text_publication(
    cache_dir: Path | None,
    cik: str | int | None,
    source_ref: str | None,
    shares: float,
    as_of: date,
) -> tuple[str | None, datetime | None]:
    """``(accession, acceptance)`` of the cited annual filing when its printed cover, cut as
    ``annual_shares`` cuts it, pairs exactly ``shares`` with exactly ``as_of``
    (``cover_dates.date_cover``), else ``(None, None)``. For 20-F and 40-F covers without usable
    inline XBRL. Reads the EDGAR cache on disk only; citation, listing and acceptance follow
    ``cited_publication``.
    """
    from domain.config import DEFAULT_EXTRACTOR_CONFIG  # local: as ``cited_publication``'s imports
    from ingest.edgar import annual_shares as ann
    from ingest.edgar import cover_dates
    from ingest.edgar.acceptance import parse_filing_date
    from ingest.edgar.converts import clean_filing_text
    from ingest.edgar.extract import cover_after_filing

    cited = cited_filing(source_ref)
    if cache_dir is None or cited is None:
        return None, None
    ref_cik, accession, document = cited
    if cik and int(cik) != ref_cik:
        return None, None  # another company's filing never dates this company's count
    listings = cached_listings(cache_dir, ref_cik)
    listing = listings.get(accession)
    filed = parse_filing_date(listing[0]) if listing is not None else None
    if filed is None or cover_after_filing(as_of, filed):
        return None, None
    try:
        raw = (Path(cache_dir) / "forms" / accession / document).read_text(
            encoding="utf-8", errors="replace"
        )
    except OSError:  # quiet: no cached cover to read; the count dates later, never early
        return None, None
    text = clean_filing_text(raw)
    m = ann._COVER_INSTRUCTION_RE.search(text) or ann._COVER_INSTRUCTION_ALT_RE.search(text)
    if m is None:
        return None, None
    segment = text[m.end() : m.end() + DEFAULT_EXTRACTOR_CONFIG.annual_cover_segment_chars]
    dating = cover_dates.date_cover(segment, filed)
    if not any(r.asof == as_of and float(shares) in r.values for r in dating.readings):
        return None, None
    at = resolve_listed_filing(listings, accession, filed, cache_dir).at
    return accession, at if at is not None else filing_date_bound(filed)


# The three bases ``publication_bases`` names: a companyfacts cover row, the cited filing's own inline cover, the
# cited annual filing's own printed cover
BASIS_COMPANYFACTS = "companyfacts"
BASIS_CITED_COVER = "cited-cover"
BASIS_CITED_TEXT = "cited-text"


def publication_bases(
    cache_dir: Path | None,
    cik: str | int | None,
    shares: float,
    as_of: date,
    cited: str | None = None,
) -> list[tuple[datetime, str, str]]:
    """Every basis that dates this count, as ``(acceptance, accession, basis)``: ``shares_publication``'s inputs
    (its docstring), each from the EDGAR cache ON DISK. Empty when none holds."""
    found: list[tuple[datetime, str, str]] = []
    if cache_dir is not None and cik:
        try:
            cf = json.loads(
                (Path(cache_dir) / "companyfacts" / f"CIK{int(cik):010d}.json").read_text(
                    encoding="utf-8"
                )
            )
        except (OSError, ValueError):
            cf = None  # quiet: no readable companyfacts on disk; the cited filing is still tried below
        if cf is not None:
            accn, at = count_publication(
                cover_rows(cf), cached_listings(cache_dir, cik), shares, as_of, cache_dir
            )
            if accn is not None and at is not None:
                found.append((at, accn, BASIS_COMPANYFACTS))
    accn, at = cited_publication(cache_dir, cik, cited, shares, as_of)
    if accn is not None and at is not None:
        found.append((at, accn, BASIS_CITED_COVER))
    accn, at = cited_text_publication(cache_dir, cik, cited, shares, as_of)
    if accn is not None and at is not None:
        found.append((at, accn, BASIS_CITED_TEXT))
    return found


def shares_publication(
    cache_dir: Path | None,
    cik: str | int | None,
    shares: float,
    as_of: date,
    cited: str | None = None,
) -> tuple[str | None, datetime | None]:
    """When a share count became public: the earliest of ``count_publication``,
    ``cited_publication`` and ``cited_text_publication`` (``cited`` is the value's ``source_ref``),
    from the EDGAR cache on disk. ``(None, None)`` when none holds; the version then counts from
    when it was written."""
    found = publication_bases(cache_dir, cik, shares, as_of, cited)
    if not found:
        return None, None
    at, accn, _basis = min(found)
    return accn, at


def ingest_shares_outstanding(
    conn: psycopg.Connection,
    security_id: UUID,
    *,
    shares: float,
    source: str,
    source_ref: str,
    event_date: date,
    note: str | None = None,
    ratified_by: str | None = None,
    vouched: str | None = None,
    ads_ratio: int | Decimal | float | None = None,
    ads_ratio_status: str | None = None,
    ads_shares_per_ads: Decimal | float | None = None,
    ads_ratio_changes_on: date | None = None,
    ads_ratio_read_on: date | None = None,
    count_basis_date: date | None = None,
    tenant_id: UUID = DEFAULT_TENANT_ID,
    recorded_at=None,
    filing_accession: str | None = None,
    filing_accepted: datetime | None = None,
) -> UUID:
    """Append a shares-outstanding fact and return its id; the caller commits.

    ``shares`` is the ordinary count; the ADS ratio (``ads_ratio`` or ``ads_shares_per_ads``, which
    must agree when both are given; None means 1:1) only scales derivations. ``filing_accession`` /
    ``filing_accepted`` date the count's public instant (``shares_publication``); None keeps the
    write time. ``vouched`` is provenance, never a scoring input.
    """
    # platform data (V2, domain.scopes): the data tenant only, refused before any write
    require_write_tenant("fact_shares_outstanding", tenant_id)
    if (
        ads_ratio is not None
        and ads_shares_per_ads is not None
        and ads.ratio_of({"ads_ratio": ads_ratio})
        != ads.ratio_of({"ads_shares_per_ads": ads_shares_per_ads})
    ):
        raise ValueError(
            f"ads_ratio {ads_ratio} and ads_shares_per_ads {ads_shares_per_ads} disagree"
        )
    whole, exact = ads.storage(ads_shares_per_ads if ads_shares_per_ads is not None else ads_ratio)
    values = {
        "tenant_id": tenant_id,
        "security_id": security_id,
        "shares": shares,
        "source": source,
        "source_ref": source_ref,
        "note": note,
        "ratified_by": ratified_by,
        "vouched": vouched,
        "ads_ratio": whole,
        "ads_ratio_status": ads_ratio_status,
        "ads_shares_per_ads": exact,
        "ads_ratio_changes_on": ads_ratio_changes_on,
        "ads_ratio_read_on": ads_ratio_read_on,
        "count_basis_date": count_basis_date,
        "valid_from": event_date,
        "filing_accession": filing_accession,
        "filing_accepted": filing_accepted,
    }
    if recorded_at is not None:
        values["recorded_at"] = recorded_at
    fid = append_fact(conn, "fact_shares_outstanding", values)
    # written outside the company write lock: move the company's change stamp (the dashboards' cache)
    mark_changed(conn, [security_id])
    return fid
