"""Pre-flight EFTS term probe (Build Studio) — instant hit-volume, operating-form ratio, and sample tickers.

Runs ONE cached page-0 EFTS fetch per term using the EXACT same cache key (``fulltext._cache_key(term, 0)``)
and URL shape as ``ingest.edgar.fulltext.discover``, so a subsequent discovery run reuses every probed page-0
for free (zero extra SEC requests). Fail-open per term: a network or validation fault records ``error`` on that
term's ``TermProbeResult`` without failing sibling terms.
"""

from __future__ import annotations

import logging
import re
import urllib.parse
from collections import Counter
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

import psycopg

from domain.scopes import DATA_TENANT_ID
from domain.settings import get_settings
from ingest.edgar.fulltext import (
    _EFTS_URL,
    _cache_key,
    _check_efts_page,
    _extract_hit_meta,
    _pair_hit,
    is_operating_form,
)
from securities import master

_log = logging.getLogger("alphadeck.discovery")

_PROBE_MAX_WORKERS = 4
_SAMPLE_TICKER_CAP = 5
_EMBED_CIK_RE = re.compile(r"\(CIK\s*(\d{10})\)")


@dataclass(frozen=True)
class TermProbeResult:
    """Live EFTS pre-flight summary for a single candidate search phrase."""

    term: str
    total_hits: int
    in_master_count: int
    operating_hits: int
    non_operating_hits: int
    operating_ratio: float | None
    will_cap_signal: bool
    will_cap_broad: bool
    sample_tickers: list[str] = field(default_factory=list)
    error: str | None = None


@dataclass
class _RawProbe:
    term: str
    total_hits: int = 0
    operating_hits: int = 0
    non_operating_hits: int = 0
    cik_counts: Counter[str] = field(default_factory=Counter)
    display_tickers: dict[str, str] = field(default_factory=dict)
    error: str | None = None


def _parse_form_aggregation(aggs: dict[str, Any]) -> tuple[int, int, int] | None:
    """Extract ``(operating_hits, non_operating_hits, agg_total)`` from EFTS ``aggregations.form_filter``.

    Returns ``None`` when ``form_filter`` is absent or malformed so the caller falls back cleanly to counting
    page-0 hit forms directly.
    """
    ff = aggs.get("form_filter")
    if not isinstance(ff, dict):
        return None
    buckets = ff.get("buckets")
    if not isinstance(buckets, list):
        return None
    op = 0
    non_op = 0
    for b in buckets:
        if not isinstance(b, dict):
            continue  # quiet: not a form count; only this probe's estimate is lower
        key = b.get("key")
        cnt = b.get("doc_count")
        if not isinstance(key, str) or not isinstance(cnt, int) or isinstance(cnt, bool) or cnt < 0:
            continue  # quiet: no usable form or count; the probe is an estimate, not the search
        if is_operating_form(key):
            op += cnt
        else:
            non_op += cnt
    other = ff.get("sum_other_doc_count", 0)
    if not isinstance(other, int) or isinstance(other, bool) or other < 0:
        other = 0
    # Long-tail buckets omitted from top form_filter buckets are predominantly minor/non-operating forms.
    non_op += other
    agg_total = op + non_op
    if agg_total == 0:
        return None
    return op, non_op, agg_total


def _probe_one_term(edgar: Any, term: str) -> _RawProbe:
    """Run one cached page-0 EFTS fetch for ``term`` using ``fulltext._cache_key(term, 0)``."""
    q = urllib.parse.quote(f'"{term}"')
    url = f"{_EFTS_URL}?q={q}&from=0"
    key = _cache_key(term, 0)
    try:
        doc = edgar.get_json(url, key, validate=_check_efts_page)
        _check_efts_page(doc)
    except Exception as exc:  # noqa: BLE001  # quiet: the error is on the probe the user sees
        _log.warning("term_probe: failed for %r (%s: %s)", term, type(exc).__name__, exc)
        return _RawProbe(term=term, error=f"{type(exc).__name__}: {exc}")

    hits_obj = doc.get("hits", {})
    total_obj = hits_obj.get("total", {})
    total_hits = int(total_obj.get("value", 0))
    relation = total_obj.get("relation", "eq")
    aggs = doc.get("aggregations")
    aggs = aggs if isinstance(aggs, dict) else {}

    agg_forms = _parse_form_aggregation(aggs)
    if relation == "gte" and agg_forms is not None:
        total_hits = max(total_hits, agg_forms[2])

    page_hits = hits_obj.get("hits", [])
    page_op = 0
    page_non_op = 0
    cik_counts: Counter[str] = Counter()
    display_tickers: dict[str, str] = {}
    for h in page_hits:
        if not isinstance(h, dict):
            continue  # quiet: not a filing hit; discovery runs its own search
        src = h.get("_source") or {}
        if not isinstance(src, dict):
            continue  # quiet: a hit with no filing data; discovery runs its own search
        form, _, _ = _extract_hit_meta(src)
        if form:
            if is_operating_form(form):
                page_op += 1
            else:
                page_non_op += 1
        for cik, _, ticker in _pair_hit(src):
            norm_cik = cik.zfill(10) if cik.isdigit() else cik
            cik_counts[norm_cik] += 1
            if ticker and norm_cik not in display_tickers:
                display_tickers[norm_cik] = ticker

    # Also include entity_filter aggregation CIKs (if any) when page-0 doesn't already cover them.
    entity_agg = aggs.get("entity_filter")
    if isinstance(entity_agg, dict) and isinstance(entity_agg.get("buckets"), list):
        for b in entity_agg["buckets"]:
            if not isinstance(b, dict) or not isinstance(b.get("key"), str):
                continue  # quiet: not a company count; only the probe's sample is smaller
            cnt = b.get("doc_count", 1)
            weight = cnt if isinstance(cnt, int) and not isinstance(cnt, bool) and cnt > 0 else 1
            for found_cik in _EMBED_CIK_RE.findall(b["key"]):
                cik_counts[found_cik] = max(cik_counts.get(found_cik, 0), weight)

    if agg_forms is not None:
        op_hits, non_op_hits = agg_forms[0], agg_forms[1]
    else:
        op_hits, non_op_hits = page_op, page_non_op

    return _RawProbe(
        term=term,
        total_hits=total_hits,
        operating_hits=op_hits,
        non_operating_hits=non_op_hits,
        cik_counts=cik_counts,
        display_tickers=display_tickers,
    )


def probe_terms(
    conn: psycopg.Connection | None,
    edgar: Any,
    terms: Sequence[str],
    *,
    tenant_id: UUID = DATA_TENANT_ID,
) -> list[TermProbeResult]:
    """Probe each distinct non-empty term against EFTS page 0 and resolve master coverage + sample tickers.

    EFTS page-0 fetches run through a small bounded pool (sharing ``edgar``'s rate limiter and cache key);
    Postgres resolution runs ONCE on the caller thread so ``conn`` is never shared across threads.
    """
    clean_terms = list(dict.fromkeys(t.strip() for t in terms if t and t.strip()))
    if not clean_terms:
        return []

    if edgar is None:
        return [
            TermProbeResult(
                term=t,
                total_hits=0,
                in_master_count=0,
                operating_hits=0,
                non_operating_hits=0,
                operating_ratio=None,
                will_cap_signal=False,
                will_cap_broad=False,
                sample_tickers=[],
                error="EDGAR client unavailable",
            )
            for t in clean_terms
        ]

    if len(clean_terms) == 1:
        raw_probes = [_probe_one_term(edgar, clean_terms[0])]
    else:
        workers = min(_PROBE_MAX_WORKERS, len(clean_terms))
        with ThreadPoolExecutor(max_workers=workers) as ex:
            raw_probes = list(ex.map(lambda t: _probe_one_term(edgar, t), clean_terms))

    # Batch master lookup on the caller thread (never share psycopg connections across threads).
    all_ciks: set[str] = set()
    for p in raw_probes:
        all_ciks.update(p.cik_counts.keys())

    cik_to_sid: dict[str, UUID] = {}
    sid_to_ticker: dict[UUID, str] = {}
    if conn is not None and all_ciks:
        cik_to_sid = master.ids_for_ciks(conn, all_ciks, tenant_id=tenant_id)
        if cik_to_sid:
            secs = master.get_many(conn, cik_to_sid.values(), tenant_id=tenant_id)
            sid_to_ticker = {sid: sec.ticker for sid, sec in secs.items() if sec.ticker}

    settings = get_settings()
    sig_cap = settings.discovery_hit_cap
    brd_cap = settings.discovery_broad_hit_cap

    results: list[TermProbeResult] = []
    for p in raw_probes:
        if p.error is not None:
            results.append(
                TermProbeResult(
                    term=p.term,
                    total_hits=0,
                    in_master_count=0,
                    operating_hits=0,
                    non_operating_hits=0,
                    operating_ratio=None,
                    will_cap_signal=False,
                    will_cap_broad=False,
                    sample_tickers=[],
                    error=p.error,
                )
            )
            continue  # quiet: its row, with the error, was added just above

        matched_ciks = [cik for cik in p.cik_counts if cik in cik_to_sid]
        matched_ciks.sort(
            key=lambda c: (
                -p.cik_counts[c],
                sid_to_ticker.get(cik_to_sid[c], p.display_tickers.get(c, "")),
                c,
            )
        )
        sample_tickers: list[str] = []
        seen_tickers: set[str] = set()
        for cik in matched_ciks:
            tkr = sid_to_ticker.get(cik_to_sid[cik]) or p.display_tickers.get(cik)
            if tkr and tkr not in seen_tickers:
                seen_tickers.add(tkr)
                sample_tickers.append(tkr)
            if len(sample_tickers) >= _SAMPLE_TICKER_CAP:
                break

        denom = p.operating_hits + p.non_operating_hits
        op_ratio = round(p.operating_hits / denom, 4) if denom > 0 else None
        results.append(
            TermProbeResult(
                term=p.term,
                total_hits=p.total_hits,
                in_master_count=len(matched_ciks),
                operating_hits=p.operating_hits,
                non_operating_hits=p.non_operating_hits,
                operating_ratio=op_ratio,
                will_cap_signal=p.total_hits > sig_cap,
                will_cap_broad=p.total_hits > brd_cap,
                sample_tickers=sample_tickers,
                error=None,
            )
        )
    return results


__all__ = ["TermProbeResult", "probe_terms"]
