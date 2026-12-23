"""Backfill ``fact_insider_txn.accepted``, the SEC acceptance time, from the per-CIK submissions
JSON.

Default: fill latest versions whose ``accepted`` is NULL; a stored value is never rewritten.
``--drift``: re-date stored times whose ET date is not the filing date, across the fact, 4/A record
and link tables, by ``resolve_acceptance``. ``--deep`` pages past the ``recent`` window;
``--verify`` cross-checks. Append-only re-versions (``recorded_at`` never backdated); unresolved
rows stay NULL and counted. Dry-run unless ``--execute``, which takes the repair lock and stamps
each changed company.
"""

from __future__ import annotations

import argparse
import json
import logging
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Json

from db.bitemporal import append_fact
from db.change_stamp import mark_changed
from db.session import database_url, mask_password
from domain.scopes import DATA_TENANT_ID
from ingest import CacheMiss
from ingest.edgar.acceptance import (
    EDGAR_CLOSES,
    EDGAR_OPENS,
    EDGAR_TZ,
    SOURCE_BOUND,
    SOURCE_HEADER,
    parse_filing_date,
    read_header_acceptance,
    resolve_acceptance,
)
from ingest.edgar.client import EdgarClient
from ingest.edgar.submissions import (
    acceptance_times,
    acceptance_times_deep,
    fetch_submissions,
    listings,
    listings_deep,
    parse_acceptance,
)
from pipeline.run_lock import repair_lock_or_exit
from repositories import data_repair_repo

_log = logging.getLogger(__name__)

# The drift repair's provenance lives beside the other repairs' (the repo's gitignored data/ == /data).
_REPAIRS_DIR = Path(__file__).resolve().parents[2] / "data" / "repairs"

# The latest-version view of the table — the SAME grain the shared as-of read dedups on
# (db.bitemporal._FACT_IDENTITY['fact_insider_txn'] within its (tenant, security) scope), so "latest is
# NULL" here == "the as-of read would return NULL" there. Ties on recorded_at break by id DESC, mirroring
# _as_of exactly. The natural-key constraint carries this same per-security grain.
_LATEST = (
    "SELECT DISTINCT ON (tenant_id, security_id, accession, insider_name, valid_from, txn_seq) * "
    "FROM fact_insider_txn {where} "
    "ORDER BY tenant_id, security_id, accession, insider_name, valid_from, txn_seq, "
    "recorded_at DESC, id DESC"
)

# Columns NOT copied onto a correction row: id (new version -> new id), recorded_at (DB now(), never
# backdated — the constraint forces a distinct one), supersedes (set to the corrected row's id), accepted
# (the correction itself). Everything else — including any column added later — copies verbatim, so the ONLY
# delta between a row and its correction is the acceptance datetime.
_NOT_COPIED = frozenset({"id", "recorded_at", "supersedes", "accepted"})


@dataclass
class BackfillResult:
    """One run's full accounting — printed verbatim so the operator (and the verification gates) can count
    the table, not just trust the read."""

    executed: bool
    table_rows_before: int = 0
    table_rows_after: int = 0
    scopes_targeted: int = 0  # distinct (tenant, security) with >= 1 latest-version-NULL row
    scopes_no_cik: int = 0  # security has no CIK -> its rows stay NULL
    scopes_no_submissions: int = 0  # uncached (--no-live) or fetch failed -> rows stay NULL
    accessions_resolved: int = (
        0  # distinct accessions found in submissions with a parseable acceptance
    )
    accessions_unresolved: int = (
        # distinct accessions the enumeration could not resolve -> left NULL and VISIBLE (#9). With
        # --deep that means the accession is in neither `filings.recent` NOR any paginated older page
        # (or its page was unreadable); a shallow run adds "older than the recent window" to that list.
        0
    )
    rows_corrected: int = 0  # rows NULL -> accepted set
    rows_residual_null: int = (
        0  # rows left NULL (no CIK / no submissions / accession out of window)
    )
    # --- the --deep walk
    # ---------------------------------------------------------------------------
    deep: bool = False  # whether filings.files[] was paginated at all
    pages_read: int = 0  # older submissions pages successfully read
    pages_failed: int = (
        0  # older pages unreadable (uncached / fetch failed) -> their rows stay NULL
    )
    # --- coverage --------------------------------------------------------------------------------
    # Latest-version rows carrying a non-NULL `accepted`, over the whole table, before and after the
    # run.
    coverage_keys_before: int = 0
    coverage_nonnull_before: int = 0
    coverage_keys_after: int = 0
    coverage_nonnull_after: int = 0


@dataclass
class VerifyResult:
    """The independent cross-check: re-read each security's submissions and compare the stored ``accepted``
    against the enumeration. ``mismatches`` non-empty is the STOP signal (exit 1)."""

    keys_total: int = 0  # latest-version natural keys seen
    keys_stored_nonnull: int = 0  # of those, carrying a stored acceptance
    keys_compared: int = 0  # stored non-NULL AND resolvable in submissions -> actually compared
    keys_no_submissions: int = 0  # security's submissions uncached / unfetchable
    keys_null_consistent: int = (
        0  # stored NULL, accession not in the recent window (consistent unknown)
    )
    keys_null_but_resolvable: int = (
        0  # stored NULL, submissions HAS it (0 after a clean --execute run)
    )
    mismatches: list[tuple[str, str, str, str]] = field(default_factory=list)
    # (accession, insider_name, stored, resolved) — capped at print time, full count always reported


def _count(conn: psycopg.Connection) -> int:
    with conn.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM fact_insider_txn")
        return cur.fetchone()["n"]


def _cik_for(conn: psycopg.Connection, tenant_id: UUID, security_id: UUID) -> str | None:
    """The security's canonical CIK from the master — the submissions JSON is keyed by it (the same CIK
    the Form 4 leg fetches). NULL/missing -> None (the scope's rows stay NULL, #9)."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT cik FROM security_master WHERE tenant_id = %s AND id = %s",
            (tenant_id, security_id),
        )
        row = cur.fetchone()
    return (row["cik"] if row else None) or None


def _coverage(conn: psycopg.Connection) -> tuple[int, int]:
    """``(latest-version keys, of those carrying a non-NULL accepted)`` across the whole table, on
    the grain the as-of read dedups on."""
    q = (
        "SELECT count(*) AS keys, count(accepted) AS nonnull FROM ("
        + _LATEST.format(where="")
        + ") latest"
    )
    with conn.cursor() as cur:
        cur.execute(q)
        r = cur.fetchone()
        return r["keys"], r["nonnull"]


def _target_scopes(
    conn: psycopg.Connection, *, basket_only: bool = False, tickers: list[str] | None = None
) -> list[tuple[UUID, UUID]]:
    """Distinct (tenant, security) with at least one latest-version-NULL ``accepted`` row: the
    worklist.

    ``basket_only`` narrows it to the DATA tenant's rows of securities in any workspace's basket
    (invariant 12); ``tickers`` narrows it to those exact tickers. Narrowing only: an excluded row
    stays NULL and visible.
    """
    clauses: list[str] = []
    params: dict[str, Any] = {}
    if basket_only:
        clauses.append(
            "tenant_id = %(data)s AND security_id IN "
            "(SELECT security_id FROM basket_member WHERE security_id IS NOT NULL)"
        )
        params["data"] = DATA_TENANT_ID
    if tickers:
        clauses.append(
            "(tenant_id, security_id) IN "
            "(SELECT tenant_id, id FROM security_master WHERE upper(ticker) = ANY(%(tickers)s))"
        )
        params["tickers"] = [t.upper() for t in tickers]
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    q = (
        "SELECT DISTINCT tenant_id, security_id FROM (" + _LATEST.format(where=where) + ") latest "
        "WHERE accepted IS NULL ORDER BY tenant_id, security_id"
    )
    with conn.cursor() as cur:
        cur.execute(q, params or None)
        return [(r["tenant_id"], r["security_id"]) for r in cur.fetchall()]


def _scope_latest_rows(
    conn: psycopg.Connection, tenant_id: UUID, security_id: UUID, *, null_only: bool
) -> list[dict]:
    """The latest-version rows for one (tenant, security) scope — ``null_only`` filters to the NULL-accepted
    correction targets (backfill) or returns all (verify)."""
    where = "WHERE tenant_id = %s AND security_id = %s"
    q = "SELECT * FROM (" + _LATEST.format(where=where) + ") latest"
    if null_only:
        q += " WHERE accepted IS NULL"
    with conn.cursor() as cur:
        cur.execute(q, (tenant_id, security_id))
        return cur.fetchall()


def unknown_tickers(conn: psycopg.Connection, tickers: list[str]) -> list[str]:
    """The asked tickers the security master does not know (exact, case-insensitive) — a spot run on a typo
    must fail LOUD, never run empty and read as "nothing to fix"."""
    wanted = list(dict.fromkeys(t.upper() for t in tickers))
    with conn.cursor() as cur:
        cur.execute(
            "SELECT DISTINCT upper(ticker) AS t FROM security_master WHERE upper(ticker) = ANY(%s)",
            (wanted,),
        )
        known = {r["t"] for r in cur.fetchall()}
    return [t for t in wanted if t not in known]


def _require_security_scoped_natural_key(conn: psycopg.Connection) -> None:
    """Raise ``SystemExit`` before the first write unless ``fact_insider_txn_natural_key`` carries
    ``security_id``: a batch's corrections share one ``now()``, so two corrections of one filing
    under two securities would otherwise collide mid-batch."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT a.attname FROM pg_constraint c "
            "CROSS JOIN LATERAL unnest(c.conkey) AS k(attnum) "
            "JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = k.attnum "
            "WHERE c.conname = 'fact_insider_txn_natural_key' "
            "AND c.conrelid = 'fact_insider_txn'::regclass"
        )
        cols = {r["attname"] for r in cur.fetchall()}
    if "security_id" not in cols:
        raise SystemExit(
            "fact_insider_txn_natural_key lacks security_id (migration 0037 not applied) — two "
            "same-instant corrections of one filing under two securities would collide mid-batch "
            "(the 2026-08-17 prod abort). Run `python -m db.migrate` first; refusing."
        )


def _resolved_acceptances(
    client: EdgarClient, cik: str, *, deep: bool = False
) -> tuple[dict[str, datetime], int, int] | None:
    """``({accession: accepted}, pages_read, pages_failed)`` from the security's submissions JSON.

    None when the submissions are uncached or unfetchable. Unparseable values are dropped. ``deep``
    also pages ``filings.files[]``; the page counts are 0 without it.
    """
    try:
        subs = fetch_submissions(client, cik)
        if deep:
            raw_map, pages_read, pages_failed = acceptance_times_deep(client, subs)
        else:
            raw_map, pages_read, pages_failed = acceptance_times(subs), 0, 0
    except CacheMiss:
        return None  # quiet: each caller counts a company whose submissions are not cached
    except (
        Exception
    ) as e:  # noqa: BLE001 — a live fetch failure (httpx / transient) leaves the scope NULL
        if _is_http_error(e):
            return None  # quiet: each caller counts a company whose submissions failed to fetch
        raise
    resolved = {
        acc: dt for acc, raw in raw_map.items() if (dt := parse_acceptance(raw)) is not None
    }
    return resolved, pages_read, pages_failed


def _is_http_error(e: Exception) -> bool:
    """Is ``e`` a network fetch failure (tolerate: the scope is left NULL) rather than a systemic bug?"""
    try:
        import httpx  # lazy, mirroring the clients — the package imports without it
    except ImportError:  # pragma: no cover — with httpx absent no httpx error can have been raised
        return False  # quiet: without httpx it is no fetch failure, so the caller raises it
    return isinstance(e, httpx.HTTPError)


def run_backfill(
    conn: psycopg.Connection,
    *,
    client: EdgarClient,
    execute: bool,
    limit: int | None = None,
    deep: bool = False,
    basket_only: bool = False,
    tickers: list[str] | None = None,
    log=print,
) -> BackfillResult:
    """The NULL-only fill. ``execute=False`` reads, resolves and reports, appending nothing.

    ``basket_only`` and ``tickers`` narrow the worklist (``_target_scopes``); an unknown ticker
    raises ``SystemExit``. An ``execute`` run commits per security and stamps each company it
    appended to."""
    if tickers:
        unknown = unknown_tickers(conn, tickers)
        if unknown:
            raise SystemExit(f"unknown ticker(s): {', '.join(unknown)} — refusing an empty run")
    if execute:  # write-path precondition (0037); a dry-run reads fine on any schema
        _require_security_scoped_natural_key(conn)
    res = BackfillResult(executed=execute, deep=deep)
    res.table_rows_before = _count(conn)
    res.coverage_keys_before, res.coverage_nonnull_before = _coverage(conn)
    scopes = _target_scopes(conn, basket_only=basket_only, tickers=tickers)
    if limit is not None:
        scopes = scopes[:limit]
    res.scopes_targeted = len(scopes)
    scope_note = (" (basket members only)" if basket_only else "") + (
        f" (tickers {', '.join(t.upper() for t in tickers)})" if tickers else ""
    )
    log(f"targets: {len(scopes)} securities with a latest-version NULL accepted{scope_note}")
    if deep:
        log("mode   : DEEP — paginating filings.files[] beyond the recent window")

    resolved_accessions: set[str] = set()
    unresolved_accessions: set[str] = set()
    for i, (tenant_id, security_id) in enumerate(scopes, start=1):
        rows = _scope_latest_rows(conn, tenant_id, security_id, null_only=True)
        if not rows:  # corrected by an earlier scope/run in the meantime — nothing to do
            continue  # quiet: nothing left without an acceptance time here
        cik = _cik_for(conn, tenant_id, security_id)
        if not cik:
            res.scopes_no_cik += 1
            res.rows_residual_null += len(rows)
            continue
        resolution = _resolved_acceptances(client, cik, deep=deep)
        if resolution is None:
            res.scopes_no_submissions += 1
            res.rows_residual_null += len(rows)
            log(f"  warn: security {security_id} (CIK {cik}) submissions unavailable — left NULL")
            continue
        amap, pages_read, pages_failed = resolution
        res.pages_read += pages_read
        res.pages_failed += pages_failed
        if pages_failed:  # loud: an unread page is coverage this run could not reach (#9)
            log(
                f"  warn: security {security_id} (CIK {cik}) {pages_failed} older submissions "
                "page(s) unreadable — their accessions stay NULL"
            )
        appended = 0
        for row in rows:
            dt = amap.get(row["accession"])
            # unresolved by THIS run's enumeration: out of `filings.recent` and (on --deep) absent from
            # every older page too, or its page was unreadable. Stays NULL and VISIBLE — never guessed (#9).
            if dt is None:
                unresolved_accessions.add(row["accession"])
                res.rows_residual_null += 1
                continue
            resolved_accessions.add(row["accession"])
            res.rows_corrected += 1
            if execute:
                values = {k: v for k, v in row.items() if k not in _NOT_COPIED}
                values["accepted"] = dt
                values["supersedes"] = row["id"]  # provenance: which version this corrects
                append_fact(conn, "fact_insider_txn", values)
                appended += 1
        if execute:
            if appended:
                # the company's insider rows changed outside the company write lock: stamp it (the same
                # transaction), so dashboards and the held-row queue re-read it
                mark_changed(conn, [security_id])
            conn.commit()  # per-scope: a crash keeps progress; the re-run resumes at remaining NULLs
        if i % 200 == 0 or i == len(scopes):
            log(f"  ... {i}/{len(scopes)} securities checked")
    res.accessions_resolved = len(resolved_accessions)
    res.accessions_unresolved = len(unresolved_accessions - resolved_accessions)
    res.table_rows_after = _count(conn)
    res.coverage_keys_after, res.coverage_nonnull_after = _coverage(conn)
    return res


def run_verify(
    conn: psycopg.Connection,
    *,
    client: EdgarClient,
    deep: bool = False,
    log=print,
) -> VerifyResult:
    """Read-only cross-check: compare every latest-version key's stored ``accepted`` with the
    submissions.

    ``deep`` must match the run being verified, or deep-resolved keys report as false mismatches."""
    res = VerifyResult()
    # every distinct scope (not just NULL ones) — verify covers already-captured rows too
    q = "SELECT DISTINCT tenant_id, security_id FROM fact_insider_txn ORDER BY tenant_id, security_id"
    with conn.cursor() as cur:
        cur.execute(q)
        scopes = [(r["tenant_id"], r["security_id"]) for r in cur.fetchall()]
    log(f"verify: {len(scopes)} securities")
    for i, (tenant_id, security_id) in enumerate(scopes, start=1):
        rows = _scope_latest_rows(conn, tenant_id, security_id, null_only=False)
        res.keys_total += len(rows)
        cik = _cik_for(conn, tenant_id, security_id)
        resolution = _resolved_acceptances(client, cik, deep=deep) if cik else None
        if resolution is None:
            res.keys_no_submissions += len(rows)
            continue
        amap = resolution[0]
        for r in rows:
            resolved = amap.get(r["accession"])
            stored = r["accepted"]
            if stored is None:
                if resolved is None:
                    res.keys_null_consistent += 1
                else:
                    res.keys_null_but_resolvable += 1
                continue  # quiet: counted above as null, either consistent or resolvable
            res.keys_stored_nonnull += 1
            if (
                resolved is None
            ):  # stored a value the current enumeration no longer resolves — report it
                res.mismatches.append(
                    (r["accession"], r["insider_name"] or "?", str(stored), "<unresolved>")
                )
                continue  # quiet: listed above as a mismatch
            res.keys_compared += 1
            if stored != resolved:
                res.mismatches.append(
                    (r["accession"], r["insider_name"] or "?", str(stored), str(resolved))
                )
        if i % 200 == 0 or i == len(scopes):
            log(f"  ... {i}/{len(scopes)} securities verified")
    return res


# --- THE --drift MODE: re-date stored acceptance times that sit on the wrong night ----------------------

DRIFT_TABLES = ("fact_insider_txn", "insider_amendment", "insider_amendment_link")

# The newest version of each 4/A record / link (the readers' own pick: recorded_at DESC, id DESC).
_LATEST_AMENDMENT = (
    "SELECT DISTINCT ON (tenant_id, security_id, accession) * FROM insider_amendment "
    "WHERE tenant_id = %s AND security_id = %s "
    "ORDER BY tenant_id, security_id, accession, recorded_at DESC, id DESC"
)
_LATEST_LINK = (
    "SELECT DISTINCT ON (tenant_id, security_id, amendment_accession) * FROM insider_amendment_link "
    "WHERE tenant_id = %s AND security_id = %s "
    "ORDER BY tenant_id, security_id, amendment_accession, recorded_at DESC, id DESC"
)


def _jsonb_columns(conn: psycopg.Connection, table: str) -> frozenset[str]:
    """The table's jsonb columns — a verbatim copy re-wraps them (psycopg reads them back as Python objects,
    indistinguishable from a text[] list). Read from the catalog, so a column added later copies too.
    """
    with conn.cursor() as cur:
        cur.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema = current_schema() AND table_name = %s AND data_type = 'jsonb'",
            (table,),
        )
        return frozenset(r["column_name"] for r in cur.fetchall())


@dataclass
class DriftItem:
    """One accession a ``--drift`` run re-dates in one table: what is stored, what the acceptance clock says,
    where that came from, and the row versions it appends (``ids`` — the rows it supersedes)."""

    table: str
    tenant_id: UUID
    security_id: UUID
    ticker: str | None
    accession: str
    filed: date
    stored: datetime
    new: datetime
    source: str
    listed: datetime | None
    ids: list[UUID] = field(default_factory=list)

    def as_json(self) -> dict[str, Any]:
        return {
            "table": self.table,
            "security_id": str(self.security_id),
            "ticker": self.ticker,
            "accession": self.accession,
            "filed": self.filed.isoformat(),
            "stored": self.stored.isoformat(),
            "new": self.new.isoformat(),
            "source": self.source,
            "listed": self.listed.isoformat() if self.listed else None,
            "rows": len(self.ids),
            "supersedes": [str(i) for i in self.ids],
        }


@dataclass
class DriftResult:
    """One ``--drift`` run's full accounting — every table counted before and after (count the TABLE)."""

    executed: bool
    off_hours: bool = False
    deep: bool = False
    before: dict[str, int] = field(default_factory=dict)
    after: dict[str, int] = field(default_factory=dict)
    scopes_targeted: int = 0
    scopes_no_cik: int = 0
    scopes_no_submissions: int = 0
    pages_read: int = 0
    pages_failed: int = 0
    stored_checked: int = 0  # (table, accession) pairs with a stored time judged against the index
    not_in_index: int = 0  # ... absent from the index -> not judged, left as stored
    unchanged: int = (
        0  # targeted rows the acceptance clock gives the stored time -> nothing to append
    )
    items: list[DriftItem] = field(default_factory=list)
    provenance: str | None = None

    def planned(self, table: str) -> int:
        return sum(len(i.ids) for i in self.items if i.table == table)

    @property
    def rows_planned(self) -> int:
        return sum(len(i.ids) for i in self.items)

    def by_source(self) -> Counter:
        return Counter(i.source for i in self.items)


def _count_table(conn: psycopg.Connection, table: str) -> int:
    with conn.cursor() as cur:
        cur.execute(f"SELECT count(*) AS n FROM {table}")  # noqa: S608 — one of DRIFT_TABLES
        return cur.fetchone()["n"]


def _wrong_night(stored: datetime, filed: date, *, off_hours: bool) -> bool:
    """Is a stored acceptance a ``--drift`` target: its ET date is not the filing date (a night off), or —
    with ``off_hours`` — its ET time is outside EDGAR's 06:00-22:00?"""
    et = stored.astimezone(EDGAR_TZ)
    if et.date() != filed:
        return True
    return off_hours and not (EDGAR_OPENS <= et.time() <= EDGAR_CLOSES)


def _drift_scopes(
    conn: psycopg.Connection, *, basket_only: bool, tickers: list[str] | None
) -> list[tuple[UUID, UUID]]:
    """Every (tenant, security) holding a stored acceptance in any of the three tables — narrowed to basket
    members (the (tenant, security) PAIR, ``_target_scopes``'s rule) or to ``tickers`` when asked.
    """
    q = (
        "SELECT DISTINCT s.tenant_id, s.security_id FROM ("
        " SELECT tenant_id, security_id FROM fact_insider_txn WHERE accepted IS NOT NULL"
        " UNION SELECT tenant_id, security_id FROM insider_amendment WHERE accepted IS NOT NULL"
        " UNION SELECT tenant_id, security_id FROM insider_amendment_link WHERE accepted IS NOT NULL"
        ") s"
    )
    where: list[str] = []
    params: list[Any] = []
    if basket_only:
        # the Form 4 tables are DATA, a basket is ANY workspace's (domain.scopes; ``_target_scopes``)
        where.append(
            "s.tenant_id = %s AND s.security_id IN "
            "(SELECT security_id FROM basket_member WHERE security_id IS NOT NULL)"
        )
        params.append(DATA_TENANT_ID)
    if tickers:
        where.append(
            "(s.tenant_id, s.security_id) IN "
            "(SELECT tenant_id, id FROM security_master WHERE upper(ticker) = ANY(%s))"
        )
        params.append([t.upper() for t in tickers])
    if where:
        q += " WHERE " + " AND ".join(where)
    q += " ORDER BY s.tenant_id, s.security_id"
    with conn.cursor() as cur:
        cur.execute(q, params)
        return [(r["tenant_id"], r["security_id"]) for r in cur.fetchall()]


def _ticker_for(conn: psycopg.Connection, tenant_id: UUID, security_id: UUID) -> str | None:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT ticker FROM security_master WHERE tenant_id = %s AND id = %s",
            (tenant_id, security_id),
        )
        row = cur.fetchone()
    return (row["ticker"] if row else None) or None


def _index_for(
    client: EdgarClient, cik: str, *, deep: bool
) -> tuple[dict[str, tuple[str, str]], int, int] | None:
    """The security's ``{accession: (filingDate, acceptanceDateTime)}`` index, or ``None`` when its
    submissions is uncached (cache-only) or unfetchable — ``_resolved_acceptances``'s tolerance."""
    try:
        subs = fetch_submissions(client, cik)
        if deep:
            return listings_deep(client, subs)
        return listings(subs), 0, 0
    except CacheMiss:
        return None  # quiet: the drift run counts it under scopes_no_submissions
    except Exception as e:  # noqa: BLE001 — a live fetch failure leaves the scope as stored
        if _is_http_error(e):
            return None  # quiet: counted with the uncached ones, under scopes_no_submissions
        raise


def _stored_times(
    conn: psycopg.Connection, tenant_id: UUID, security_id: UUID
) -> list[tuple[str, str, dict[str, Any]]]:
    """``(table, accession, row)`` for every stored acceptance one scope's readers see: each fact natural key's
    latest version, and the newest version of each 4/A record and link — non-NULL ``accepted`` only.
    """
    out: list[tuple[str, str, dict[str, Any]]] = []
    where = "WHERE tenant_id = %s AND security_id = %s"
    with conn.cursor() as cur:
        cur.execute(
            "SELECT * FROM (" + _LATEST.format(where=where) + ") latest WHERE accepted IS NOT NULL",
            (tenant_id, security_id),
        )
        out += [("fact_insider_txn", r["accession"], r) for r in cur.fetchall()]
        cur.execute(_LATEST_AMENDMENT, (tenant_id, security_id))
        out += [
            ("insider_amendment", r["accession"], r)
            for r in cur.fetchall()
            if r["accepted"] is not None
        ]
        cur.execute(_LATEST_LINK, (tenant_id, security_id))
        out += [
            ("insider_amendment_link", r["amendment_accession"], r)
            for r in cur.fetchall()
            if r["accepted"] is not None
        ]
    return out


def _append_copy(conn: psycopg.Connection, table: str, row: dict[str, Any], at: datetime) -> None:
    """One new version of ``row``: every column verbatim, only ``accepted`` set; ``recorded_at`` left to the
    database ``now()`` (never backdated). A fact row also names the version it supersedes."""
    if table == "fact_insider_txn":
        values = {k: v for k, v in row.items() if k not in _NOT_COPIED}
        values["accepted"] = at
        values["supersedes"] = row["id"]
        append_fact(conn, table, values)
        return
    jsonb = _jsonb_columns(conn, table)
    cols = [c for c in row if c not in ("id", "recorded_at")]
    vals = [
        at if c == "accepted" else (Json(row[c]) if c in jsonb and row[c] is not None else row[c])
        for c in cols
    ]
    with conn.cursor() as cur:
        cur.execute(
            f"INSERT INTO {table} ({', '.join(cols)}) "  # noqa: S608 — the table's own columns
            f"VALUES ({', '.join(['%s'] * len(cols))})",
            vals,
        )


def run_drift(
    conn: psycopg.Connection,
    *,
    client: EdgarClient,
    execute: bool,
    off_hours: bool = False,
    deep: bool = False,
    basket_only: bool = False,
    tickers: list[str] | None = None,
    limit: int | None = None,
    log=print,
) -> DriftResult:
    """Re-date stored acceptances whose ET date is not the filing date (``off_hours``: or outside
    hours).

    ``execute=True`` appends, commits per security and raises ``SystemExit`` unless the three tables
    grew by exactly the planned rows. The caller holds the repair lock."""
    if execute:
        _require_security_scoped_natural_key(conn)
    res = DriftResult(executed=execute, off_hours=off_hours, deep=deep)
    res.before = {t: _count_table(conn, t) for t in DRIFT_TABLES}
    scopes = _drift_scopes(conn, basket_only=basket_only, tickers=tickers)
    if limit is not None:
        scopes = scopes[:limit]
    res.scopes_targeted = len(scopes)
    log(
        f"drift: {len(scopes)} securities with a stored acceptance"
        f"{' (basket members only)' if basket_only else ''}"
        f"{' · also outside 06:00-22:00 ET' if off_hours else ''}"
    )
    for i, (tenant_id, security_id) in enumerate(scopes, start=1):
        stored = _stored_times(conn, tenant_id, security_id)
        if not stored:
            continue  # quiet: the company has no stored time to judge
        cik = _cik_for(conn, tenant_id, security_id)
        if not cik:
            res.scopes_no_cik += 1
            continue
        index = _index_for(client, cik, deep=deep)
        if index is None:
            res.scopes_no_submissions += 1
            log(f"  warn: security {security_id} (CIK {cik}) submissions unavailable — not judged")
            continue
        listing, pages_read, pages_failed = index
        res.pages_read += pages_read
        res.pages_failed += pages_failed
        ticker = _ticker_for(conn, tenant_id, security_id)
        resolved: dict[str, Any] = {}  # accession -> Acceptance (one resolution per accession)
        items: dict[tuple[str, str], DriftItem] = {}
        judged: set[tuple[str, str]] = set()
        for table, accession, row in stored:
            entry = listing.get(accession)
            filed = parse_filing_date(entry[0]) if entry else None
            first = (table, accession) not in judged
            judged.add((table, accession))
            if filed is None:
                res.not_in_index += int(first)
                continue  # quiet: not_in_index counts it on the line above
            res.stored_checked += int(first)
            if not _wrong_night(row["accepted"], filed, off_hours=off_hours):
                continue  # quiet: the stored time is on the right night, nothing to re-date
            if accession not in resolved:
                # today's listed time; if the index lists none, the stored one (an earlier listing) — a
                # target is untrusted by construction, so either way the header, else the bound
                resolved[accession] = resolve_acceptance(
                    entry[1] or row["accepted"],
                    filed,
                    lambda acc=accession: read_header_acceptance(client, cik, acc),
                )
            a = resolved[accession]
            if a.at is None or a.at == row["accepted"]:
                res.unchanged += 1
                continue
            item = items.get((table, accession))
            if item is None:
                item = items[(table, accession)] = DriftItem(
                    table=table,
                    tenant_id=tenant_id,
                    security_id=security_id,
                    ticker=ticker,
                    accession=accession,
                    filed=filed,
                    stored=row["accepted"],
                    new=a.at,
                    source=a.source,
                    listed=a.listed,
                )
            item.ids.append(row["id"])
            if execute:
                _append_copy(conn, table, row, a.at)
        res.items.extend(items.values())
        if execute:
            if items:
                # a re-dated acceptance moves the company's rows on the public clock: stamp it (same transaction)
                mark_changed(conn, [security_id])
            conn.commit()  # per security: a crash keeps progress; a re-run resumes at what is still wrong
        if i % 200 == 0 or i == len(scopes):
            log(f"  ... {i}/{len(scopes)} securities checked")
    res.after = {t: _count_table(conn, t) for t in DRIFT_TABLES}
    if execute:
        appended = {t: res.after[t] - res.before[t] for t in DRIFT_TABLES}
        planned = {t: res.planned(t) for t in DRIFT_TABLES}
        if appended != planned:
            raise SystemExit(
                f"COUNT MISMATCH: appended {appended}, planned {planned} — investigate before re-running"
            )
    return res


def _et(at: datetime) -> str:
    return at.astimezone(EDGAR_TZ).strftime("%Y-%m-%d %H:%M:%S %Z")


def _print_drift(res: DriftResult) -> None:
    mode = "EXECUTE" if res.executed else "DRY-RUN (read-only; nothing written)"
    verb = "re-dated" if res.executed else "WOULD re-date"
    print(f"\n=== backfill accepted --drift — {mode} ===")
    for it in sorted(res.items, key=lambda x: (x.ticker or "", x.accession, x.table)):
        print(
            f"  {it.ticker or it.security_id} {it.accession} filed {it.filed.isoformat()} · "
            f"stored {_et(it.stored)} -> new {_et(it.new)} · source {it.source} · "
            f"{it.table} {len(it.ids)} row(s)"
        )
    src = res.by_source()
    print(f"  securities targeted        : {res.scopes_targeted}")
    print(f"  securities without a CIK   : {res.scopes_no_cik} (not judged)")
    print(f"  securities no submissions  : {res.scopes_no_submissions} (uncached/unfetchable)")
    if res.deep:
        print(f"  older pages read           : {res.pages_read}")
        print(f"  older pages unreadable     : {res.pages_failed} (their accessions not judged)")
    print(f"  stored times judged        : {res.stored_checked}")
    print(
        f"  not in the index           : {res.not_in_index} (not judged — --deep reaches older pages)"
    )
    print(f"  targeted, already right    : {res.unchanged} row(s)")
    accessions = len({(i.security_id, i.accession) for i in res.items})
    print(
        f"  accessions {verb:14}: {accessions} (listed {src.get('listed', 0)} · "
        f"header {src.get(SOURCE_HEADER, 0)} · bound {src.get(SOURCE_BOUND, 0)}, per table)"
    )
    for t in DRIFT_TABLES:
        print(
            f"  {t:24} rows before/after : {res.before.get(t, 0)} -> {res.after.get(t, 0)} "
            f"(planned +{res.planned(t)})"
        )
    if res.provenance:
        print(f"  provenance                 : {res.provenance}")


def drift_payload(res: DriftResult) -> dict[str, Any]:
    """The ``--drift`` provenance — PURE (no I/O)."""
    return {
        "kind": "backfill_accepted_drift",
        "executed": res.executed,
        "off_hours": res.off_hours,
        "deep": res.deep,
        "rows_before": res.before,
        "rows_after": res.after,
        "by_source": dict(res.by_source()),
        "items": [i.as_json() for i in res.items],
        "not_judged": {
            "no_cik": res.scopes_no_cik,
            "no_submissions": res.scopes_no_submissions,
            "not_in_index": res.not_in_index,
            "pages_failed": res.pages_failed,
        },
    }


def write_drift_payload(payload: dict[str, Any], base_dir: Path | None = None) -> Path | None:
    """Write the provenance JSON to ``<base>/<utc-timestamp>-backfill-accepted-drift.json``; ``None``
    fail-open (the committed rows ARE the repair; a provenance fault is logged, never raised)."""
    try:
        run_dir = base_dir or _REPAIRS_DIR
        run_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        path = run_dir / f"{stamp}-backfill-accepted-drift.json"
        path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        return path
    except Exception:  # noqa: BLE001 — fail-open by contract
        _log.exception("drift provenance write failed (fail-open — the rows are committed)")
        return None  # quiet: the repair's journal row is still written, naming no file


def _pct(nonnull: int, keys: int) -> str:
    return f"{nonnull}/{keys} ({100.0 * nonnull / keys:.1f}%)" if keys else "0/0 (n/a)"


def _print_backfill(res: BackfillResult) -> None:
    mode = "EXECUTE" if res.executed else "DRY-RUN (nothing written)"
    depth = "DEEP (filings.files[] paginated)" if res.deep else "recent window only"
    print(f"\n=== backfill accepted — {mode} · {depth} ===")
    print(f"  table rows before : {res.table_rows_before}")
    print(f"  table rows after  : {res.table_rows_after}")
    print(f"  rows appended     : {res.table_rows_after - res.table_rows_before}")
    print(f"  securities targeted        : {res.scopes_targeted}")
    print(f"  securities without a CIK   : {res.scopes_no_cik} (rows stay NULL)")
    print(
        f"  securities no submissions  : {res.scopes_no_submissions} (uncached/unfetchable, stay NULL)"
    )
    if res.deep:
        print(f"  older pages read           : {res.pages_read}")
        print(f"  older pages unreadable     : {res.pages_failed} (their accessions stay NULL)")
    print(f"  accessions resolved        : {res.accessions_resolved}")
    residual_note = (
        "still unresolved after the deep walk — NULL and visible, never dropped (#9)"
        if res.deep
        else "out of the recent window — rerun with --deep"
    )
    print(f"  accessions unresolved      : {res.accessions_unresolved} ({residual_note})")
    print(f"  rows NULL -> accepted      : {res.rows_corrected}")
    print(f"  rows residual NULL         : {res.rows_residual_null}")
    # Coverage: on a dry-run before == after by construction.
    print(
        f"  coverage before            : {_pct(res.coverage_nonnull_before, res.coverage_keys_before)}"
    )
    print(
        f"  coverage after             : {_pct(res.coverage_nonnull_after, res.coverage_keys_after)}"
    )


def _print_verify(res: VerifyResult) -> None:
    print("\n=== verify accepted — independent submissions cross-check (read-only) ===")
    print(f"  latest-version keys        : {res.keys_total}")
    print(f"  stored non-NULL            : {res.keys_stored_nonnull}")
    print(f"  compared (resolved)        : {res.keys_compared}")
    print(f"  no submissions             : {res.keys_no_submissions}")
    print(f"  NULL, not in window        : {res.keys_null_consistent} (consistent unknown)")
    print(f"  NULL but resolvable        : {res.keys_null_but_resolvable} (0 expected after a run)")
    print(f"  MISMATCHES                 : {len(res.mismatches)}")
    for acc, who, stored, resolved in res.mismatches[:20]:
        print(f"    MISMATCH {acc} ({who}): stored={stored} resolved={resolved}")
    if len(res.mismatches) > 20:
        print(f"    ... and {len(res.mismatches) - 20} more")


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(
        description="Backfill fact_insider_txn.accepted from the per-CIK EDGAR submissions JSON "
        "(append-only re-version; NULL-only, or --drift for stored times on the wrong night; dry-run by "
        "default)."
    )
    p.add_argument("--execute", action="store_true", help="write corrections (default: dry-run)")
    p.add_argument(
        "--verify",
        action="store_true",
        help="independent submissions cross-check instead of the backfill (read-only; exit 1 on any "
        "mismatch)",
    )
    p.add_argument(
        "--live",
        action="store_true",
        help="refill stale/absent submissions caches from EDGAR (needs ALPHADECK_USER_AGENT); default "
        "is cache-only (an uncached security is left NULL)",
    )
    p.add_argument(
        "--database-url",
        default=None,
        help="explicit target DSN (default: $DATABASE_URL, else the dev default)",
    )
    p.add_argument(
        "--limit", type=int, default=None, help="cap the securities processed (spot runs)"
    )
    p.add_argument(
        "--deep",
        action="store_true",
        help="also paginate filings.files[] — the accessions older than EDGAR's recent window "
        "(>= 1yr / 1,000 filings). Costs one extra cached fetch per older page; use with --live",
    )
    p.add_argument(
        "--basket-only",
        action="store_true",
        help="restrict the worklist to securities placed in some thesis's basket (the deep walk's "
        "intended scope: 96 of the 117 securities with a latest-version NULL accepted are basket members)",
    )
    p.add_argument(
        "--drift",
        action="store_true",
        help="re-date STORED acceptance times whose ET date is not SEC's filingDate (the wrong night) — "
        "fact_insider_txn + the 4/A record and link — by the ingest's acceptance clock (header, else the "
        "end of the filing date); dry-run unless --execute",
    )
    p.add_argument(
        "--off-hours",
        action="store_true",
        help="with --drift: also re-date a stored time outside EDGAR's 06:00-22:00 ET on the right date",
    )
    p.add_argument(
        "--ticker",
        action="append",
        default=None,
        help="only the security with this exact ticker (repeatable) — a spot run, with --drift or the "
        "NULL-only fill (an unknown ticker refuses the NULL-only run)",
    )
    args = p.parse_args(argv)
    if args.off_hours and not args.drift:
        p.error("--off-hours only applies to --drift")
    if args.ticker and args.verify:
        p.error("--ticker does not apply to --verify")
    if args.drift and args.verify:
        p.error("--drift and --verify are separate runs")

    url = args.database_url or database_url()
    print(f"target DB : {mask_password(url)}")
    print(f"mode      : {'LIVE (refill stale caches)' if args.live else 'cache-only'}")
    print(
        f"depth     : {'DEEP (filings.files[] paginated)' if args.deep else 'recent window only'}"
    )
    client = EdgarClient(allow_live=args.live)
    # A writing run excludes the nightly pass and every company writer (pipeline.run_lock); exit 75
    # if busy
    lock = (
        repair_lock_or_exit(holder="backfill_accepted", conninfo=url)
        if args.execute and not args.verify
        else None
    )
    conn = psycopg.connect(url, row_factory=dict_row)
    if args.drift and not args.execute:
        conn.read_only = True  # the drift dry-run cannot write, by construction
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT current_database() AS db")
            print(f"connected : current_database() = {cur.fetchone()['db']}")
        if args.drift:
            dres = run_drift(
                conn,
                client=client,
                execute=args.execute,
                off_hours=args.off_hours,
                deep=args.deep,
                basket_only=args.basket_only,
                tickers=args.ticker,
                limit=args.limit,
            )
            if args.execute:
                prov = write_drift_payload(drift_payload(dres))
                dres.provenance = str(prov) if prov else None
            _print_drift(dres)
            if args.execute:  # the data-repair journal: one row per --execute, under the lock
                data_repair_repo.journal(
                    conn,
                    tool="backfill_accepted",
                    summary=(
                        f"re-dated the SEC acceptance time of {len(dres.items)} insider filing "
                        "record(s) stored on the wrong night"
                    ),
                    rows_changed=dres.rows_planned,
                    counts={
                        "mode": "drift",
                        "off_hours": dres.off_hours,
                        "rows": {t: dres.planned(t) for t in DRIFT_TABLES},
                        "by_source": dict(dres.by_source()),
                        "not_in_index": dres.not_in_index,
                    },
                    provenance=dres.provenance,
                )
        elif args.verify:
            # the SAME depth as the backfill it verifies — see run_verify's docstring
            vres = run_verify(conn, client=client, deep=args.deep)
            _print_verify(vres)
            if vres.mismatches:
                raise SystemExit(
                    1
                )  # the STOP signal — a stored value the enumeration disagrees with
        else:
            bres = run_backfill(
                conn,
                client=client,
                execute=args.execute,
                limit=args.limit,
                deep=args.deep,
                basket_only=args.basket_only,
                tickers=args.ticker,
            )
            _print_backfill(bres)
            if args.execute:  # the data-repair journal: one row per --execute, under the lock
                data_repair_repo.journal(
                    conn,
                    tool="backfill_accepted",
                    summary=(
                        f"backfilled the SEC acceptance time onto {bres.rows_corrected} insider row(s)"
                    ),
                    rows_changed=bres.rows_corrected,
                    counts={
                        "rows_corrected": bres.rows_corrected,
                        "rows_residual_null": bres.rows_residual_null,
                        **({"tickers": [t.upper() for t in args.ticker]} if args.ticker else {}),
                    },
                )
    finally:
        conn.close()
        if lock is not None:
            lock.release()


if __name__ == "__main__":
    main()
