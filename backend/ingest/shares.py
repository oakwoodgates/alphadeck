"""Ingest a shares-outstanding fact — the basis for the Workbench's market-cap figure.

market cap = latest as-of close × latest as-of shares outstanding (derived on read, Option B). This is the
operator-ratified SOURCED fact behind the shares number (mirroring the catalyst bridge): ``source_ref`` is
the 10-Q cover / XBRL fact it came from — NEVER a model guess. Append-only; the caller owns the txn.

(Distinct from ``fact_dilution.shares_outstanding``, which the dilution clock reads on its own as-of/identity;
this is a general per-name source so a name without a convert still carries shares.)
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
    """F9 — when a share count became PUBLIC: ``(accession, acceptance)`` of the EARLIEST filing whose
    companyfacts cover row carries exactly ``shares`` as of exactly ``as_of`` (the cited filing when the
    citation is right; a LATER filing's count cited under an earlier filing — the old reader's shape — gets the
    later filing's, so it is never early). The acceptance is the trusted one from the submissions index
    (``resolve_listed_filing``), else the END of the row's filing date in ET (a filing is accepted on or before
    the evening of its filing date — never early). ``(None, None)`` when no cover row carries the count: the
    ratification instant then stands (an operator-typed count counts from when it was made). A cover row dated
    AFTER its own filing (a filer's typo — ``ingest.edgar.extract.cover_after_filing``, the reader's refusal)
    never dates a count: it is ``pipeline.repair_shares_cover_dates``' to correct. PURE but for cached header
    reads."""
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
    except (TypeError, ValueError):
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
    """S13's second basis: ``(accession, acceptance)`` of the CITED filing when its own document states this count
    on this date, else ``(None, None)``. Read from the EDGAR cache ON DISK only, never a request.

    The document is the one the citation names (``forms/<accession>/<document>``, the immutable file the extractor
    read). Its inline cover (``inline_xbrl.read_cover``) must be dated exactly ``as_of`` and state exactly
    ``shares`` as the cover figure, a tagged total or one class's count; a derived count (a weighted, fractional or
    net-of-treasury figure) matches none and keeps the save time. The citation must be the company's own filing
    (its CIK, when known), listed in the company's cached submissions index with a filing date the cover is not
    dated after (``cover_after_filing``). The acceptance is ``count_publication``'s rule: the trusted listed time or
    the cached header (``resolve_listed_filing``), else the END of the filing date in ET. Never early: the count was
    in that filing, and the filing was public by then."""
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
    except OSError:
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
    """S40's third basis: ``(accession, acceptance)`` of the CITED annual filing when its own printed cover states this
    count on this date, else ``(None, None)``. For the 20-F and 40-F covers no inline XBRL dates (BTQ, BMM and AEC's
    40-Fs carry none; DRUG's cover context is undefined). Read from the EDGAR cache ON DISK only, never a request.

    The cited document (``forms/<accession>/<document>``) is cleaned and its cover segment cut exactly as the annual
    reader cuts it (``annual_shares``: after the SEC cover instruction, ``annual_cover_segment_chars`` long). The
    segment must print exactly ``shares`` as one count, and ``cover_dates.date_cover`` must pair that count with
    exactly ``as_of`` (a printed date, or "the date of this report" resolved to the filing date). An undated count, an
    ambiguous sentence or a sum of printed counts matches nothing: the save time stands (late, never early). The
    citation, the listing and the acceptance follow ``cited_publication``: the company's own filing (its CIK, when
    known), listed in its cached submissions index with a filing date the cover is not dated after, accepted at the
    trusted listed time or the cached header (``resolve_listed_filing``), else the END of the filing date in ET.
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
    except OSError:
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
            cf = None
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
    """When a share count became public, from the EDGAR cache ON DISK (never a request — the Workbench's get-data
    and background extraction just warmed it): the EARLIEST of three bases, each a filing that states exactly this
    count on this date (so each is never early, and so is the earliest):

    - **A** — ``count_publication``: the earliest filing whose companyfacts cover row carries it;
    - **B** — ``cited_publication``: the cited filing (``cited``, the value's ``source_ref``), when its own
      inline cover states it;
    - **C** — ``cited_text_publication``: the cited annual filing, when its own printed cover prints it beside
      exactly this date (a 20-F or 40-F with no usable inline cover, S40).

    ``(None, None)`` when none holds (nothing cached, a derived count, another date): the version then counts
    from when it was written (``db.public_clock``, late and never early)."""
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
    """Append a shares-outstanding fact (append-only; the caller owns the txn — no commit here).

    ``source_ref`` is the 10-Q cover / XBRL fact (provenance + identity); a restatement is a NEW row with a
    later ``recorded_at`` (latest-version-wins on the as-of read). ``vouched`` is confirm/override PROVENANCE
    ('confirmed' | 'overridden' | None) — never a scoring input. Returns the new fact id.

    ``ads_ratio`` / ``ads_ratio_status`` (annual-cover names, spec §10): derivation metadata for the
    market-cap scorer — ``shares`` stays the TRUE ordinary count from the cover; the ratio modulates the
    derivation, never the fact. None/None (every 10-Q name, every legacy row) = not applicable -> 1:1.

    ``filing_accession`` / ``filing_accepted`` (F9, migration 0072): the filing that states this count on this date
    and its acceptance (``shares_publication``: a companyfacts cover row, or the cited filing's own inline cover) —
    the version's public instant on history views (``db.public_clock``). None/None = no filing on file states it:
    the ratification instant stands, as before.

    W4 (migration 0222): the ratio is stored EXACT in ``ads_shares_per_ads`` and, when it is a whole number >= 1,
    in 0025's integer ``ads_ratio`` too (``domain.ads.storage``). A caller passes it either way: ``ads_ratio`` (any
    number, a fraction allowed) or ``ads_shares_per_ads``; both given must agree. ``ads_ratio_changes_on`` = the
    date of a stated ratio change after the count's date, or of the ADR termination (``domain.ads``).

    Migration 0229: ``ads_ratio_read_on`` = the filing date of the filing that stated the ratio, and
    ``count_basis_date`` = the day whose share basis the count is stated on (``domain.ads.count_scale``). None/None
    keeps every reader's rule as before.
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
