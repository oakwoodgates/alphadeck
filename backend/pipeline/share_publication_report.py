"""``pipeline.share_publication_report`` — READ-ONLY: which steward-set share counts count from the click although a
filing on file states them (S13).

A share count a steward approved or fixed before S13 stores no filing when no companyfacts cover row carried it (a
20-F cover count, a filing's own inline count companyfacts had not caught up with), so on history views it counts
from the steward's click (``db.public_clock``: late, never early). This report lists every such version that a
filing on file now dates, with the basis, the filing and how many days earlier it would count, so the operator can
decide on a repair. It writes NOTHING and has no apply: a repair would be its own reviewed change (an appended
restating version, the ``pipeline.repair_filing_dates`` shape).

WHAT IT READS. The data tenant's ``fact_shares_outstanding`` versions whose ``ratified_by`` is a steward's email and
whose ``filing_accepted`` is NULL, not set aside (an undone approve or fix), with the decision that wrote each
(``approve`` / ``correct``, the Admin page's Fix). For each, the EDGAR cache ON DISK only, never a request, through
the writer's own function (``ingest.shares.publication_bases``): ``companyfacts`` (a companyfacts cover row with the
same count and date), ``cited-cover`` (the cited filing's own inline cover states it) or ``cited-text`` (the cited
annual filing's printed cover prints it beside exactly that date), the earliest when more than one. A
version with neither is listed as ``none`` (a derived count, or nothing cached), and stays at its click.

Its connection is READ ONLY. ``DATABASE_URL`` names the database (``db/session.py`` defaults to prod: name dev).
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any

import psycopg

from db.session import connect
from db.set_aside import active_ids_sql
from domain.platform_values import is_steward_email
from domain.scopes import DATA_TENANT_ID
from ingest.edgar.client import EdgarClient
from ingest.shares import cik_of_source_ref, publication_bases

TOOL = "share_publication_report"
TABLE = "fact_shares_outstanding"


@dataclass
class Row:
    ticker: str | None
    security_id: str
    fact_id: str
    shares: float
    as_of: date
    source_ref: str | None
    action: (
        str | None
    )  # the decision that wrote it: approve / correct (Fix); None = a V1-path confirm
    saved_at: datetime
    basis: str  # ingest.shares' BASIS_COMPANYFACTS / BASIS_CITED_COVER / BASIS_CITED_TEXT, or none
    accession: str | None = None
    accepted: datetime | None = None
    days_earlier: int | None = None


def _versions(conn: psycopg.Connection) -> list[dict[str, Any]]:
    """The steward-set share versions with no filing stored, not set aside, with the decision that wrote each."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT f.id, f.security_id, f.shares, f.valid_from, f.source_ref, f.ratified_by, f.recorded_at, "
            "sm.ticker AS ticker, sm.cik AS cik, "
            "(SELECT d.action FROM platform_value_decision d WHERE d.fact_id = f.id "
            " AND d.action IN ('approve', 'correct') ORDER BY d.recorded_at LIMIT 1) AS action "
            f"FROM {TABLE} f "
            "LEFT JOIN security_master sm ON sm.id = f.security_id AND sm.tenant_id = f.tenant_id "
            "WHERE f.tenant_id = %s AND f.filing_accepted IS NULL "
            f"AND f.id NOT IN ({active_ids_sql(TABLE)}) "
            "ORDER BY sm.ticker, f.valid_from, f.recorded_at",
            (DATA_TENANT_ID,),
        )
        rows = list(cur.fetchall())
    return [r for r in rows if is_steward_email(r["ratified_by"])]


def judge(v: dict[str, Any], cache_dir: Path) -> Row:
    """One version against the cache: the earlier of the two bases, exactly as the writer judges it now."""
    cik = v["cik"] or cik_of_source_ref(v["source_ref"])
    shares, as_of = float(v["shares"]), v["valid_from"]
    found = publication_bases(cache_dir, cik, shares, as_of, v["source_ref"])
    row = Row(
        ticker=v["ticker"],
        security_id=str(v["security_id"]),
        fact_id=str(v["id"]),
        shares=shares,
        as_of=as_of,
        source_ref=v["source_ref"],
        action=v["action"],
        saved_at=v["recorded_at"],
        basis="none",
    )
    if found:
        at, accn, basis = min(found)
        row.basis, row.accession, row.accepted = basis, accn, at
        row.days_earlier = (v["recorded_at"] - at).days
    return row


def scan(conn: psycopg.Connection, cache_dir: Path | None = None) -> list[Row]:
    cache = Path(cache_dir) if cache_dir is not None else EdgarClient(allow_live=False).cache_dir
    return [judge(v, cache) for v in _versions(conn)]


def report(rows: list[Row], *, verbose: bool = False) -> None:
    dated = [r for r in rows if r.basis != "none"]
    print(f"steward-set share versions with no filing stored: {len(rows)}")
    print(
        f"  a filing on file now dates: {len(dated)}  " + str(dict(Counter(r.basis for r in rows)))
    )
    for r in dated if not verbose else rows:
        when = r.accepted.isoformat() if r.accepted else "-"
        print(
            f"  {r.ticker or r.security_id:<8} {r.shares:>16,.0f} as of {r.as_of}  {r.action or '-':<7} "
            f"saved {r.saved_at:%Y-%m-%d}  {r.basis:<12} {r.accession or '-':<20} {when}"
            + (f"  ({r.days_earlier} days earlier)" if r.days_earlier is not None else "")
        )


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(
        description="READ-ONLY: list steward-set share counts that count from the click although a filing on file "
        "states the count on its date (S13). Cache only; writes nothing."
    )
    p.add_argument(
        "--cache-dir", type=Path, default=None, help="the EDGAR cache to read (default: the app's)"
    )
    p.add_argument("--verbose", action="store_true", help="also list the versions no filing dates")
    p.add_argument("--report-json", type=Path, default=None, help="write every row to this JSON")
    args = p.parse_args(argv)
    conn = connect()
    try:
        conn.read_only = True  # it PHYSICALLY cannot write
        with conn.cursor() as cur:
            cur.execute("SELECT current_database() AS db")
            print(f"target DB : {cur.fetchone()['db']}")
        rows = scan(conn, args.cache_dir)
        conn.rollback()
    finally:
        conn.close()
    print(f"\n=== {TOOL} — READ-ONLY (nothing written) ===")
    report(rows, verbose=args.verbose)
    if args.report_json:
        args.report_json.write_text(
            json.dumps([asdict(r) for r in rows], indent=2, default=str), encoding="utf-8"
        )
        print(f"report: {args.report_json}")


if __name__ == "__main__":
    main()
