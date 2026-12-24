"""Re-parse every active basket company's companyfacts under the current revenue-label rule and
append the versions the old first-present rule never stored.

Writes only what the nightly's own parse would (``ingest.fundamentals.plan_versions``), stamped with
this run's ``recorded_at`` and dated at each filing; screened rows are printed, never stored. Dry
run (default) is read-only and cache-only; ``--apply`` fetches only uncached documents, holds the
repair lock and commits only when the table count grows by the plan. Idempotent.

    python -m pipeline.reingest_fundamentals --apply
"""

from __future__ import annotations

import argparse
import json
import logging
import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg

from db.session import connect
from domain.scopes import DATA_TENANT_ID, WORKSPACE_ANY
from domain.security import Security
from domain.settings import get_settings
from ingest import CacheMiss
from ingest.edgar.client import EdgarClient
from ingest.edgar.extract import REVENUE_CONCEPTS, companyfacts_url
from ingest.edgar.lineage_facts import lineage_listings, merge_companyfacts
from ingest.fundamentals import (
    REVENUE_METRIC,
    PlannedVersion,
    ScreenedRow,
    append_planned,
    carry_stored_acceptance,
    date_revenue_points,
    extract_share_points,
    held_versions,
    plan_versions,
    select_revenue,
    stored_acceptance,
)
from pipeline.run_lock import EXIT_ALREADY_RUNNING, PassAlreadyRunning, acquire_repair_lock
from repositories import data_repair_repo, thesis_repo
from securities import cik_lineage, master

_log = logging.getLogger("alphadeck.reingest_fundamentals")

RULE = "fundamentals-current-revenue-label"

# Where a company's companyfacts came from on this run.
CACHED = "cached"
FETCHED = "fetched"
NOT_CACHED = "not_cached"  # dry run / --no-live: not on disk, not fetched
KNOWN_404 = "known_404"  # a cached 404 marker: data.sec.gov serves this company no companyfacts
FAILED = "failed"  # the fetch raised
NO_CIK = "no_cik"

# Provenance lives beside the other repairs' (the repo's gitignored data/ == the container's /data).
_DEFAULT_LOG_DIR = Path(__file__).resolve().parents[2] / "data" / "repairs"


@dataclass
class CompanyPlan:
    """One security: where its document came from, the labels, and the versions to append."""

    ticker: str | None
    security_id: UUID
    tenant_id: UUID
    cik: str | None
    source: str
    error: str | None = None
    label: str | None = None  # the current label (``select_revenue``)
    old_label: str | None = None  # the first-present rule's label (what was stored)
    labels: dict[str, tuple[int, date, date]] = field(default_factory=dict)
    old_end: date | None = None  # the stored revenue series' last period end
    new_end: date | None = None  # ...after these versions
    planned: list[PlannedVersion] = field(default_factory=list)
    # the current label's rows the data-quality screen kept out of the series (never stored)
    screened: list[ScreenedRow] = field(default_factory=list)

    def count(self, *, revenue: bool, supersedes: bool | None = None) -> int:
        return sum(
            1
            for v in self.planned
            if (v.point.metric_key == REVENUE_METRIC) == revenue
            and (supersedes is None or (v.supersedes_value is not None) == supersedes)
        )


@dataclass
class ReingestResult:
    applied: bool
    companies: list[CompanyPlan] = field(default_factory=list)
    rows_before: int | None = None
    rows_after: int | None = None
    appended: int = 0
    # basket members bound to a company with no entry in the company list, and named tickers no active
    # basket company has: neither was planned
    missing: list[UUID] = field(default_factory=list)
    unmatched: list[str] = field(default_factory=list)
    started_at: datetime | None = None
    finished_at: datetime | None = None

    @property
    def planned(self) -> int:
        return sum(len(c.planned) for c in self.companies)


# The tags the OLD rule knew: the first three ``REVENUE_CONCEPTS`` (it never read the later ones, so
# nothing was ever stored from them).
_OLD_RULE_CONCEPTS = REVENUE_CONCEPTS[:3]


def first_present_label(companyfacts: dict[str, Any]) -> str | None:
    """The label the OLD rule stored — the first of its three tags with any stampable USD duration row,
    whether or not it yields a quarter. Reported beside the new choice, never used to store."""
    facts = companyfacts.get("facts", {})
    for tax, concept in _OLD_RULE_CONCEPTS:
        rows = (facts.get(tax, {}).get(concept) or {}).get("units", {}).get("USD", [])
        if any(
            r.get("start")
            and r.get("end")
            and r.get("val") is not None
            and r.get("filed")
            and r.get("accn")
            for r in rows
        ):
            return concept
    return None


def active_securities(
    conn: psycopg.Connection,
    *,
    thesis_id: UUID | None = None,
    tickers: Sequence[str] = (),
    missing: list[UUID] | None = None,
) -> list[Security]:
    """Every resolved basket member of every non-archived thesis (or one thesis) — the nightly's scope
    (``pipeline.ingest_fundamentals``) — de-duplicated by security; ``tickers`` narrows it.
    ``missing`` collects each member whose company has no entry in the company list."""
    if thesis_id is not None:
        one = thesis_repo.get(conn, thesis_id, workspace=WORKSPACE_ANY)
        if one is None:
            raise LookupError(f"thesis {thesis_id} not found")
        theses = [one]
    else:
        theses = thesis_repo.list_all(conn, workspace=WORKSPACE_ANY)
    wanted = {t.upper() for t in tickers}
    seen: set[UUID] = set()
    out: list[Security] = []
    for thesis in theses:
        for m in thesis.basket:
            if m.security_id is None or m.security_id in seen:
                continue  # quiet: the basket member names no company yet, or another basket already listed it
            seen.add(m.security_id)
            sec = master.get(conn, m.security_id, tenant_id=DATA_TENANT_ID)  # DATA (domain.scopes)
            if sec is None:
                if missing is not None:
                    missing.append(m.security_id)
                continue
            if wanted and (sec.ticker or "").upper() not in wanted:
                continue  # quiet: not a company the operator named
            out.append(sec)
    return out


def _cache_key(cik: str) -> str:
    return f"companyfacts/CIK{int(cik):010d}.json"


def load_companyfacts(
    client: EdgarClient, cik: str, *, fetch: bool
) -> tuple[dict[str, Any] | None, str, str | None]:
    """(document, source, error). The cache wins whatever its age; an uncached document is fetched only
    when ``fetch`` (and never one with a cached 404 marker — the nightly's gate re-asks those)."""
    key = _cache_key(cik)
    path = client.cache_dir / key
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8")), CACHED, None
    if path.with_name(path.name + ".404").exists():
        return None, KNOWN_404, "data.sec.gov returned 404 (cached marker)"
    if not fetch:
        return None, NOT_CACHED, None
    try:
        return client.get_json(companyfacts_url(cik), key), FETCHED, None
    except CacheMiss as e:  # quiet: reported as not cached
        return None, NOT_CACHED, str(e)
    except Exception as e:  # noqa: BLE001  # quiet: reported as FETCH FAILED
        return None, FAILED, f"{type(e).__name__}: {e}"


# One loaded document per CIK: ``load_companyfacts``'s ``(document, source, error)``.
Loaded = tuple[dict[str, Any] | None, str, str | None]


def lineage_document(cik: str, predecessors: Sequence[str], docs: dict[str, Loaded]) -> Loaded:
    """The document the nightly parses for a successor issuer: its companyfacts merged with each
    confirmed predecessor's (``merge_companyfacts``). A predecessor with a known 404 adds nothing;
    one not loaded makes the company unloadable (``(None, source, error)``), since part of a lineage
    could pick another revenue label than the nightly. With no predecessor: ``docs[cik]``.
    """
    doc, source, err = docs[cik]
    if doc is None or not predecessors:
        return doc, source, err
    joined: list[tuple[str, dict[str, Any] | None]] = []
    for p in predecessors:
        pdoc, psource, perr = docs[p]
        if pdoc is None and psource != KNOWN_404:
            return None, psource, f"predecessor CIK {p}: {perr or psource}"
        joined.append((p, pdoc))
    return merge_companyfacts(doc, joined).doc, source, err


def plan_company(
    sec: Security,
    doc: dict[str, Any],
    held: dict,
    *,
    source: str,
    listings: dict[str, tuple[str, str]] | None = None,
    stored: dict | None = None,
    cache_dir: Path | None = None,
) -> CompanyPlan:
    """One company's plan from its companyfacts and what the store holds (pure but for cached header
    reads). Points are dated as the nightly dates them: a new filing by its acceptance from
    ``listings``, a stored filing by its ``stored`` dating, so this never appends a second dating of
    a stored filing."""
    sel = select_revenue(doc)
    points = date_revenue_points(sel.points + extract_share_points(doc), listings or {}, cache_dir)
    points = carry_stored_acceptance(points, stored or {})
    planned, _skipped = plan_versions(held, points)
    held_ends = [pe for (m, pe, _f) in held if m == REVENUE_METRIC]
    new_ends = held_ends + [
        v.point.period_end for v in planned if v.point.metric_key == REVENUE_METRIC
    ]
    return CompanyPlan(
        ticker=sec.ticker,
        security_id=sec.id,
        tenant_id=sec.tenant_id,
        cik=sec.cik,
        source=source,
        label=sel.concept,
        old_label=first_present_label(doc),
        labels=sel.labels,
        screened=sel.screened,
        old_end=max(held_ends, default=None),
        new_end=max(new_ends, default=None),
        planned=planned,
    )


def _count_rows(conn: psycopg.Connection) -> int:
    with conn.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM fact_fundamentals")
        return cur.fetchone()["n"]


def reingest_fundamentals(
    conn: psycopg.Connection,
    *,
    apply: bool = False,
    fetch: bool = False,
    client: EdgarClient | None = None,
    thesis_id: UUID | None = None,
    tickers: Sequence[str] = (),
) -> ReingestResult:
    """Plan (and with ``apply``, append) the current-label versions for every active basket company.

    Documents load before the write transaction; the appends commit only when the table count grows
    by exactly the plan (else roll back and raise). The caller owns the connection (read-only for a
    dry run) and, for ``apply``, the lock.
    """
    started = datetime.now(timezone.utc)
    result = ReingestResult(applied=apply, started_at=started)
    # cache-first whatever the age (an infinite TTL): this CLI never refreshes a cached document
    client = client or EdgarClient(allow_live=fetch, cache_ttl_s=math.inf)
    secs = active_securities(conn, thesis_id=thesis_id, tickers=tickers, missing=result.missing)
    result.unmatched = sorted(
        {t.upper() for t in tickers} - {(s.ticker or "").upper() for s in secs}
    )
    # each successor issuer's confirmed predecessors: their documents join its own (as the nightly)
    preds = cik_lineage.predecessor_ciks(conn, [s.id for s in secs if s.cik])
    conn.rollback()  # no transaction stays open across the document loads

    docs: dict[str, Loaded] = {}
    for sec in secs:
        for c in (sec.cik, *preds.get(sec.id, ())) if sec.cik else ():
            if c not in docs:
                docs[c] = load_companyfacts(client, c, fetch=fetch)

    try:
        result.rows_before = _count_rows(conn)
        for sec in secs:
            if not sec.cik:
                result.companies.append(
                    CompanyPlan(sec.ticker, sec.id, sec.tenant_id, None, NO_CIK)
                )
                continue  # quiet: the plan above lists it as having no CIK
            lineage = preds.get(sec.id, ())
            doc, source, err = lineage_document(sec.cik, lineage, docs)
            if doc is None:
                result.companies.append(
                    CompanyPlan(sec.ticker, sec.id, sec.tenant_id, sec.cik, source, error=err)
                )
                continue  # quiet: the plan above lists it with its source and error
            held = held_versions(conn, sec.id, sec.tenant_id)
            result.companies.append(
                plan_company(
                    sec,
                    doc,
                    held,
                    source=source,
                    listings=lineage_listings(client.cache_dir, (sec.cik, *lineage)),
                    stored=stored_acceptance(conn, sec.id, sec.tenant_id),
                    cache_dir=client.cache_dir,
                )
            )
        if apply and result.planned:
            for c in result.companies:
                if c.planned:
                    result.appended += append_planned(
                        conn, c.security_id, c.planned, tenant_id=c.tenant_id
                    )
            result.rows_after = _count_rows(conn)
            if (
                result.appended != result.planned
                or result.rows_after - result.rows_before != result.planned
            ):
                raise RuntimeError(
                    f"row-count mismatch (planned {result.planned}, wrote {result.appended}, table "
                    f"{result.rows_before} -> {result.rows_after}) — ROLLED BACK, nothing written"
                )
            conn.commit()
        else:
            result.rows_after = result.rows_before
            conn.rollback()
    except BaseException:
        conn.rollback()
        result.appended = 0
        raise
    result.finished_at = datetime.now(timezone.utc)
    return result


# --- provenance + report -----------------------------------------------------------------------------------


def _iso(x: date | datetime | None) -> str | None:
    return x.isoformat() if x is not None else None


def build_payload(result: ReingestResult) -> dict[str, Any]:
    """The provenance payload — PURE (no I/O)."""
    return {
        "kind": "reingest_fundamentals",
        "rule": f"{RULE}@{get_settings().image_sha or 'unknown'}",
        "applied": result.applied,
        "started_at": _iso(result.started_at),
        "finished_at": _iso(result.finished_at),
        "rows_before": result.rows_before,
        "rows_after": result.rows_after,
        "appended": result.appended,
        "companies": [
            {
                "ticker": c.ticker,
                "security_id": str(c.security_id),
                "cik": c.cik,
                "source": c.source,
                "error": c.error,
                "label": c.label,
                "old_label": c.old_label,
                "old_end": _iso(c.old_end),
                "new_end": _iso(c.new_end),
                "revenue_new_filings": c.count(revenue=True, supersedes=False),
                "revenue_supersessions": c.count(revenue=True, supersedes=True),
                "share_versions": c.count(revenue=False),
                "screened": [
                    {
                        "reason": x.reason,
                        "period_end": _iso(x.period_end),
                        "filed": _iso(x.filed),
                        "value": x.value,
                        "reference": x.reference,
                        "accession": x.accession,
                    }
                    for x in c.screened
                ],
                "superseded": [
                    {
                        "period_end": _iso(v.point.period_end),
                        "filed": _iso(v.point.filed),
                        "old": v.supersedes_value,
                        "new": v.point.value,
                        "accession": v.point.accession,
                        "supersedes": str(v.supersedes) if v.supersedes else None,
                    }
                    for v in c.planned
                    if v.supersedes_value is not None
                ],
            }
            for c in result.companies
            if c.planned or c.screened or c.error or c.source not in (CACHED, FETCHED)
        ],
    }


def write_payload(payload: dict[str, Any], base_dir: Path | None = None) -> Path | None:
    """Write the provenance JSON to ``<base>/<utc-timestamp>-reingest-fundamentals.json``; return the path,
    or ``None`` fail-open (the committed appends ARE the repair; a provenance fault is logged, never raised).
    """
    try:
        run_dir = base_dir or _DEFAULT_LOG_DIR
        run_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        path = run_dir / f"{stamp}-reingest-fundamentals.json"
        path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        return path
    except Exception:  # noqa: BLE001  # quiet: the repair journal row then names no file
        _log.exception("reingest provenance write failed (fail-open — the appends are committed)")
        return None


def _short(label: str | None) -> str:
    if label is None:
        return "—"
    return {
        "Revenues": "Revenues",
        "RevenueFromContractWithCustomerExcludingAssessedTax": "RevenueFromContract…ExcludingAssessedTax",
        "RevenueFromContractWithCustomerIncludingAssessedTax": "RevenueFromContract…IncludingAssessedTax",
        "RegulatedAndUnregulatedOperatingRevenue": "RegulatedAndUnregulatedOperatingRevenue",
        "RevenuesNetOfInterestExpense": "RevenuesNetOfInterestExpense",
    }.get(label, label)


def report(result: ReingestResult, *, verbose: bool = False) -> None:
    """One line per company with something to add (``verbose``: every company), then the summary."""
    for c in result.companies:
        name = c.ticker or str(c.security_id)
        if c.source not in (CACHED, FETCHED):
            why = {
                NOT_CACHED: "companyfacts not cached — --apply fetches it",
                KNOWN_404: "no companyfacts at SEC (cached 404) — left to the nightly's gate",
                FAILED: f"FETCH FAILED — {c.error}",
                NO_CIK: "no CIK — nothing to parse",
            }[c.source]
            print(f"  {name}: {why}")
            continue  # quiet: the line above says why it was not parsed
        if not c.planned and not c.screened and not verbose:
            continue  # quiet: nothing to add; the summary still counts it
        rev, sup = c.count(revenue=True, supersedes=False), c.count(revenue=True, supersedes=True)
        shares = c.count(revenue=False)
        switched = (
            f"{_short(c.old_label)} -> {_short(c.label)}"
            if c.old_label != c.label
            else _short(c.label)
        )
        extra = f", {sup} same-filing supersession(s)" if sup else ""
        extra += f", {shares} share version(s)" if shares else ""
        extra += f", {len(c.screened)} row(s) screened out" if c.screened else ""
        print(
            f"  {name}: label {switched} · +{rev} revenue version(s){extra} · series end "
            f"{_iso(c.old_end) or 'none'} -> {_iso(c.new_end) or 'none'}"
            + (" · fetched" if c.source == FETCHED else "")
        )
        for x in c.screened:  # every rejected row, printed — never silently dropped
            print(
                f"      screened {x.reason}: quarter ending {_iso(x.period_end)} filed "
                f"{_iso(x.filed)} value {x.value:,.0f} vs {x.reference:,.0f} ({x.accession})"
            )
    if result.missing:
        print(
            f"  NOT PLANNED: {len(result.missing)} basket member(s) with no entry in the company list: "
            + ", ".join(str(s) for s in result.missing)
        )
    if result.unmatched:
        print(
            f"  NOT PLANNED: {len(result.unmatched)} named ticker(s) match no company in the baskets read: "
            + ", ".join(result.unmatched)
        )
    touched = [c for c in result.companies if c.planned]
    screened = sum(len(c.screened) for c in result.companies)
    by_source: dict[str, int] = {}
    for c in result.companies:
        by_source[c.source] = by_source.get(c.source, 0) + 1
    verb = "appended" if result.applied else "would append"
    n = result.appended if result.applied else result.planned
    rev = sum(c.count(revenue=True, supersedes=False) for c in result.companies)
    sup = sum(c.count(revenue=True, supersedes=True) for c in result.companies)
    shares = sum(c.count(revenue=False) for c in result.companies)
    sources = ", ".join(f"{k} {v}" for k, v in sorted(by_source.items()))
    print(
        f"SUMMARY: {len(result.companies)} securities ({sources}) · {len(touched)} with versions to add · "
        f"{verb} {n} (revenue {rev} + same-filing supersessions {sup} + share {shares}) · "
        f"screened out {screened} row(s) in {sum(1 for c in result.companies if c.screened)} "
        f"companies · fact_fundamentals rows {result.rows_before} -> {result.rows_after}"
    )


# --- the CLI ---------------------------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(
        description="Re-parse every active basket company's companyfacts under the CURRENT revenue-label "
        "rule and append the versions the old first-present rule never stored (append-only, filing-stamped). "
        "Dry-run by default."
    )
    p.add_argument(
        "--thesis", default=None, help="one thesis id (uuid); omit for every active basket"
    )
    p.add_argument("--ticker", default=None, help="comma-separated tickers to limit the run to")
    p.add_argument(
        "--apply", action="store_true", help="write (default: dry-run, read-only, no network)"
    )
    p.add_argument(
        "--no-live",
        action="store_true",
        help="with --apply: never fetch — an uncached companyfacts is reported, not pulled",
    )
    p.add_argument("--verbose", action="store_true", help="print every company, not only changes")
    args = p.parse_args(argv)
    thesis_id = UUID(args.thesis) if args.thesis else None
    tickers = [t.strip() for t in (args.ticker or "").split(",") if t.strip()]
    fetch = args.apply and not args.no_live

    mode = "APPLY" if args.apply else "DRY-RUN (read-only connection, no network; nothing written)"
    docs = "cache first, fetch only uncached" if fetch else "cache only"
    print(f"reingest_fundamentals · {mode} · companyfacts: {docs}")
    try:
        lock = acquire_repair_lock(holder="reingest_fundamentals") if args.apply else None
    except PassAlreadyRunning as exc:
        print(
            f"reingest: ALREADY RUNNING — {exc}. Nothing was written (exit {EXIT_ALREADY_RUNNING})"
        )
        raise SystemExit(EXIT_ALREADY_RUNNING) from None
    try:
        conn = connect()
        try:
            conn.read_only = not args.apply  # a dry run PHYSICALLY cannot write
            result = reingest_fundamentals(
                conn, apply=args.apply, fetch=fetch, thesis_id=thesis_id, tickers=tickers
            )
            provenance = write_payload(build_payload(result)) if args.apply else None
            if args.apply:  # the data-repair journal: one row per --apply, under the lock
                data_repair_repo.journal(
                    conn,
                    tool="reingest_fundamentals",
                    summary=(
                        f"re-parsed revenue under the current label rule: appended {result.appended} "
                        "fundamentals version(s)"
                    ),
                    rows_changed=result.appended,
                    counts={"appended": result.appended, "planned": result.planned},
                    provenance=str(provenance) if provenance else None,
                )
        finally:
            conn.close()
    finally:
        if lock is not None:
            lock.release()

    report(result, verbose=args.verbose)
    if args.apply:
        print(f"provenance: {provenance}")
    if any(c.source == FAILED for c in result.companies):
        raise SystemExit(1)


__all__ = [
    "CompanyPlan",
    "ReingestResult",
    "active_securities",
    "first_present_label",
    "load_companyfacts",
    "plan_company",
    "reingest_fundamentals",
    "build_payload",
    "report",
    "main",
]


if __name__ == "__main__":
    main()
