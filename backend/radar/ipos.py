"""New IPOs Radar reader — display-only, pull-only, ZERO live SEC fetches.

Reads stored ``S-1`` / ``S-1/A`` / ``F-1`` / ``F-1/A`` filings from ``fact_filing_index`` and
``security_business_profile`` (under ``DATA_TENANT_ID``), suppresses secondary offerings by
established filers (any issuer with a prior ``10-K`` / ``20-F`` / ``40-F`` / ``10-Q`` strictly
before the S-1/F-1 filing date), excludes blank-check shells and ETF/ETP funds (covered by the
SPAC and Fund tabs), and matches each issuer's name + business profile against the caller
workspace's live cards using ``radar.matcher``.

Strictly outside the call path (Invariant #7): never imports ``calls/``, ``signals/``, or ``llm/``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any
from uuid import UUID

import psycopg

from domain.market_time import market_today
from domain.scopes import DATA_TENANT_ID
from domain.thesis import Thesis
from radar import matcher
from radar.funds import is_fund_or_etp_name
from radar.repo import BLANK_CHECKS
from radar.spac import is_spac_name

IPO_FORMS: tuple[str, ...] = ("S-1", "S-1/A", "F-1", "F-1/A")
PERIODIC_FORMS: tuple[str, ...] = (
    "10-K",
    "10-K/A",
    "20-F",
    "20-F/A",
    "40-F",
    "40-F/A",
    "10-Q",
    "10-Q/A",
)
_SNIPPET_MAX = 240
_WHITESPACE_RE = re.compile(r"\s+")


@dataclass(frozen=True)
class IpoMatch:
    thesis_id: UUID
    thesis_name: str
    signal_terms: tuple[str, ...]
    broad_terms: tuple[str, ...]


@dataclass(frozen=True)
class IpoCandidateRow:
    security_id: UUID
    cik: str | None
    ticker: str | None
    company_name: str
    sector: str | None
    form: str
    filed: date
    accession: str
    source_ref: str
    snippet: str | None = None
    matches: tuple[IpoMatch, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class IpoTapeResult:
    rows: list[IpoCandidateRow]
    total: int
    matched: int
    signal_matched: int
    unmatched: int


def _clean_snippet(text: str, terms: list[str]) -> str | None:
    """Return a concise, whitespace-normalized excerpt around the first matched term (or the lead)."""
    cleaned = _WHITESPACE_RE.sub(" ", text or "").strip()
    if not cleaned:
        return None
    start = 0
    for term in terms:
        m = matcher.compile_term(term).search(cleaned)
        if m is not None:
            start = max(0, m.start() - 60)
            break
    chunk = cleaned[start : start + _SNIPPET_MAX].strip()
    if start > 0:
        chunk = "…" + chunk
    if start + _SNIPPET_MAX < len(cleaned):
        chunk = chunk.rstrip(" ,;:") + "…"
    return chunk


def read_new_ipos(
    conn: psycopg.Connection,
    theses: list[Thesis],
    *,
    days: int = 90,
    matched_only: bool = False,
    limit: int | None = 200,
    tenant_id: UUID = DATA_TENANT_ID,
) -> IpoTapeResult:
    """Load recent genuine IPO filings (S-1 / S-1/A / F-1 / F-1/A) from stored Postgres facts
    and match them against ``theses`` (workspace live cards) with Signal vs. Broad separation.

    Whole-window counts (``total``, ``matched``, ``signal_matched``, ``unmatched``) are always
    computed across every genuine IPO in the window after blank-check / ETF exclusion; ``matched_only``
    and ``limit`` are applied only to the returned ``rows`` slice."""
    cutoff = market_today() - timedelta(days=days)
    with conn.cursor() as cur:
        cur.execute(
            """
            WITH raw_ipo AS (
                SELECT
                    f.security_id,
                    f.form,
                    f.accession,
                    f.filed,
                    f.source_ref,
                    NULL::text AS item1_text,
                    NULL::text AS segment_text,
                    1 AS src_prio
                FROM fact_filing_index f
                WHERE f.tenant_id = %s
                  AND f.form = ANY(%s)
                  AND f.filed >= %s
                UNION ALL
                SELECT
                    p.security_id,
                    p.form,
                    p.filing_accession AS accession,
                    p.filing_date AS filed,
                    p.source_url AS source_ref,
                    p.item1_text,
                    p.segment_text,
                    0 AS src_prio
                FROM security_business_profile p
                WHERE p.tenant_id = %s
                  AND p.form = ANY(%s)
                  AND p.filing_date >= %s
            ),
            per_security AS (
                SELECT DISTINCT ON (security_id)
                    security_id,
                    form,
                    accession,
                    filed,
                    source_ref,
                    item1_text,
                    segment_text
                FROM raw_ipo
                ORDER BY security_id, filed DESC, src_prio ASC, accession DESC
            ),
            latest_profile AS (
                SELECT DISTINCT ON (security_id)
                    security_id,
                    item1_text,
                    segment_text
                FROM security_business_profile
                WHERE tenant_id = %s
                  AND extract_status = 'ok'
                  AND item1_text IS NOT NULL
                ORDER BY security_id, filing_date DESC NULLS LAST, extracted_at DESC
            )
            SELECT
                ps.security_id,
                ps.form,
                ps.accession,
                ps.filed,
                ps.source_ref,
                coalesce(nullif(ps.item1_text, ''), lp.item1_text, '') AS item1_text,
                coalesce(nullif(ps.segment_text, ''), lp.segment_text, '') AS segment_text,
                sm.cik,
                sm.ticker,
                sm.name AS company_name,
                sm.sector,
                sm.instrument_kind
            FROM per_security ps
            JOIN security_master sm
              ON sm.id = ps.security_id AND sm.tenant_id = %s
            LEFT JOIN latest_profile lp
              ON lp.security_id = ps.security_id
            WHERE coalesce(sm.sector, '') <> %s
              AND lower(coalesce(sm.instrument_kind, '')) <> 'etf'
              AND NOT EXISTS (
                SELECT 1 FROM fact_filing_index prev
                WHERE prev.tenant_id = %s
                  AND prev.security_id = ps.security_id
                  AND prev.form = ANY(%s)
                  AND prev.filed < ps.filed
            )
              AND NOT EXISTS (
                SELECT 1 FROM security_business_profile prev_p
                WHERE prev_p.tenant_id = %s
                  AND prev_p.security_id = ps.security_id
                  AND prev_p.form = ANY(%s)
                  AND prev_p.filing_date < ps.filed
            )
            ORDER BY ps.filed DESC, ps.accession DESC
            """,
            (
                tenant_id,
                list(IPO_FORMS),
                cutoff,
                tenant_id,
                list(IPO_FORMS),
                cutoff,
                tenant_id,
                tenant_id,
                BLANK_CHECKS,
                tenant_id,
                list(PERIODIC_FORMS),
                tenant_id,
                list(PERIODIC_FORMS),
            ),
        )
        raw_rows: list[dict[str, Any]] = list(cur.fetchall())

    live_cards = [t for t in theses if t.term_set]
    out: list[IpoCandidateRow] = []
    matched_count = 0
    signal_matched_count = 0

    for r in raw_rows:
        company_name = (r.get("company_name") or "").strip() or (
            r.get("ticker") or "Unknown issuer"
        )
        sector = (r.get("sector") or "").strip() or None
        inst_kind = str(r.get("instrument_kind") or "").strip().lower()

        # Exclude blank-check shells (SPAC tab) and ETF/ETP funds (Fund Launches tab).
        if sector == BLANK_CHECKS or is_spac_name(company_name):
            continue
        if inst_kind == "etf" or is_fund_or_etp_name(company_name):
            continue

        item1_text = str(r.get("item1_text") or "")
        segment_text = str(r.get("segment_text") or "")
        searchable = "\n".join(
            p for p in (company_name, sector or "", item1_text, segment_text) if p
        )

        card_matches: list[IpoMatch] = []
        all_matched_terms: list[str] = []
        for t in live_cards:
            sig_hits, brd_hits = matcher.match_term_set(searchable, t.term_set)
            if not sig_hits and not brd_hits:
                continue
            card_matches.append(
                IpoMatch(
                    thesis_id=t.id,
                    thesis_name=t.name,
                    signal_terms=tuple(sig_hits),
                    broad_terms=tuple(brd_hits),
                )
            )
            all_matched_terms.extend(sig_hits)
            all_matched_terms.extend(brd_hits)

        card_matches.sort(key=lambda m: (-len(m.signal_terms), -len(m.broad_terms), m.thesis_name))
        if card_matches:
            matched_count += 1
            if any(m.signal_terms for m in card_matches):
                signal_matched_count += 1

        profile_body = "\n".join(p for p in (item1_text, segment_text) if p)
        snippet = _clean_snippet(profile_body, all_matched_terms) if profile_body else None

        out.append(
            IpoCandidateRow(
                security_id=r["security_id"],
                cik=r.get("cik"),
                ticker=r.get("ticker"),
                company_name=company_name,
                sector=sector,
                form=r["form"],
                filed=r["filed"],
                accession=r["accession"],
                source_ref=r["source_ref"],
                snippet=snippet,
                matches=tuple(card_matches),
            )
        )

    total = len(out)
    rows = [row for row in out if row.matches] if matched_only else out
    if limit is not None:
        rows = rows[:limit]
    return IpoTapeResult(
        rows=rows,
        total=total,
        matched=matched_count,
        signal_matched=signal_matched_count,
        unmatched=total - matched_count,
    )
