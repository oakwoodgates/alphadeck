"""One-time repair: delete the self-filed 13D/G rows the ingest once stored under the wrong subject.

A ``(security, accession)`` whose latest version has ``filer_cik`` equal to the subject's own CIK is
a mis-routed filing (a company is never its own 13D subject); all its versions are deleted. A row
whose filer is not the subject is untouched. Delete, not re-version, because the row never belonged
on this subject. Run ``--apply`` on prod only after a backup.

    python -m pipeline.repair_activist_misattribution --apply
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field

import psycopg
from psycopg.rows import dict_row

from db.session import DEFAULT_TENANT_ID, database_url, mask_password
from pipeline.run_lock import repair_lock_or_exit
from repositories import data_repair_repo
from signals.activist_stake import _norm_cik  # the SAME normalization _is_misattributed uses

# The latest version per logical filing (tenant, security, accession) — the same grain the as-of read
# dedups on — joined to the SUBJECT's master identity so we can compare the filer to the subject's own
# cik. security_master.id is a unique PK (identity, updated in place, never read as-of), so the join
# is 1:1 — no fan-out.
_LATEST_PER_FILING = """
    SELECT DISTINCT ON (f.security_id, f.accession)
           f.security_id, f.accession, f.form, f.filer_cik, f.filer_name, f.pct_owned,
           f.other_subject_cik,
           m.cik AS subject_cik, m.ticker AS subject_ticker
    FROM fact_activist_stake f
    JOIN security_master m ON m.id = f.security_id AND m.tenant_id = f.tenant_id
    WHERE f.tenant_id = %s
    ORDER BY f.security_id, f.accession, f.recorded_at DESC, f.id DESC
"""


@dataclass
class RepairResult:
    """One run's full accounting — printed verbatim so the operator can count the table, not just trust
    the read. ``groups`` lists each self-filed filing (ticker / accession / filer) it targets."""

    applied: bool
    table_rows_before: int = 0
    table_rows_after: int = 0
    filings_targeted: int = 0  # distinct (security, accession) self-filed logical facts
    rows_deleted: int = 0  # ALL versions across the targeted filings
    groups: list[dict] = field(default_factory=list)


def _count(conn: psycopg.Connection, tenant_id) -> int:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT count(*) AS n FROM fact_activist_stake WHERE tenant_id = %s", (tenant_id,)
        )
        return cur.fetchone()["n"]


def self_filed_groups(conn: psycopg.Connection, tenant_id=DEFAULT_TENANT_ID) -> list[dict]:
    """Every mis-attributed logical filing: a ``(security, accession)`` whose LATEST version resolves
    ``filer_cik`` == the subject's own cik (leading-zero-insensitive, the ``_is_misattributed``
    normalization). NULL-safe: a missing filer or subject cik is never "self-filed" (kept, #9)."""
    with conn.cursor() as cur:
        cur.execute(_LATEST_PER_FILING, (tenant_id,))
        latest = cur.fetchall()
    groups = []
    for r in latest:
        if r["other_subject_cik"]:
            continue  # quiet: already off this company's tape (``db.set_aside``)
        fc, sc = _norm_cik(r["filer_cik"]), _norm_cik(r["subject_cik"])
        if fc and sc and fc == sc:  # the filer IS the subject company — a self-filed mis-fan
            groups.append(r)
    return groups


def run_repair(
    conn: psycopg.Connection,
    *,
    tenant_id=DEFAULT_TENANT_ID,
    apply: bool,
    log=print,
) -> RepairResult:
    """Find + (optionally) delete the self-filed rows. ``apply=False`` computes and reports what WOULD
    be deleted, touching nothing (the caller rolls back); ``apply=True`` deletes each targeted filing's
    rows and commits. Idempotent: a second ``--apply`` finds no self-filed group and deletes zero.
    """
    res = RepairResult(applied=apply)
    res.table_rows_before = _count(conn, tenant_id)
    res.groups = self_filed_groups(conn, tenant_id)
    res.filings_targeted = len(res.groups)
    for g in res.groups:
        if apply:
            with conn.cursor() as cur:
                cur.execute(
                    "DELETE FROM fact_activist_stake "
                    "WHERE tenant_id = %s AND security_id = %s AND accession = %s",
                    (tenant_id, g["security_id"], g["accession"]),
                )
                res.rows_deleted += cur.rowcount
        else:
            # dry-run: count every version of the filing it WOULD delete (no write)
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT count(*) AS n FROM fact_activist_stake "
                    "WHERE tenant_id = %s AND security_id = %s AND accession = %s",
                    (tenant_id, g["security_id"], g["accession"]),
                )
                res.rows_deleted += cur.fetchone()["n"]
    if apply:
        conn.commit()
    res.table_rows_after = _count(conn, tenant_id)
    return res


def _print(res: RepairResult) -> None:
    mode = "APPLY (rows deleted)" if res.applied else "DRY-RUN (nothing deleted)"
    print(f"\n=== repair activist self-filed mis-attribution — {mode} ===")
    print(f"  table rows before  : {res.table_rows_before}")
    print(f"  table rows after   : {res.table_rows_after}")
    print(f"  self-filed filings : {res.filings_targeted}")
    verb = "deleted" if res.applied else "WOULD delete"
    print(f"  rows {verb:12}: {res.rows_deleted}")
    if res.groups:
        print("  self-filed filings (ticker · accession · filer == subject · form · pct):")
        for g in res.groups:
            tk = g["subject_ticker"] or "?"
            print(
                f"    {tk:8} {g['accession']}  filer={g['filer_cik']} (== subject {g['subject_cik']})"
                f"  {g['form']}  pct={g['pct_owned']}"
            )


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(
        description="Delete self-filed (filer==subject) activist-stake rows the pre-fix ingest fanned "
        "onto the wrong subject (dry-run by default)."
    )
    p.add_argument("--apply", action="store_true", help="execute the deletes (default: dry-run)")
    p.add_argument(
        "--database-url",
        default=None,
        help="explicit target DSN (default: $DATABASE_URL, else the dev default)",
    )
    p.add_argument(
        "--tenant", default=str(DEFAULT_TENANT_ID), help="tenant id to scope the repair to"
    )
    args = p.parse_args(argv)

    url = args.database_url or database_url()
    print(f"target DB : {mask_password(url)}")
    # a writing run excludes the nightly pass and every company writer (run_lock); exit 75 if busy
    lock = (
        repair_lock_or_exit(holder="repair_activist_misattribution", conninfo=url)
        if args.apply
        else None
    )
    conn = psycopg.connect(url, row_factory=dict_row)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT current_database() AS db")
            print(f"connected : current_database() = {cur.fetchone()['db']}")
        res = run_repair(conn, tenant_id=args.tenant, apply=args.apply)
        _print(res)
        if not args.apply:
            conn.rollback()  # a dry-run writes nothing
        else:  # the data-repair journal: one row per --apply (a DELETE), under the lock
            data_repair_repo.journal(
                conn,
                tool="repair_activist_misattribution",
                summary=(
                    f"deleted {res.rows_deleted} self-filed activist-stake row(s) from "
                    f"{res.filings_targeted} filing(s)"
                ),
                rows_changed=res.rows_deleted,
                deletes=True,
                counts={"rows_deleted": res.rows_deleted, "filings": res.filings_targeted},
                tenant_id=args.tenant,
            )
    finally:
        conn.close()
        if lock is not None:
            lock.release()


if __name__ == "__main__":
    main()
