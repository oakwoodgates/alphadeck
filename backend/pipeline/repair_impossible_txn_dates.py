"""Repair CLI: delete ``fact_insider_txn`` rows whose transaction date cannot be true.

A row is a candidate when ``ingest.edgar.form4.implausible_txn_date`` (imported, never restated)
returns a reason for it. Delete, not correct: the filing itself carries the impossible date,
inferring another would invent a fact, and ``valid_from`` is in the natural key, so every version of
the key goes together. Dry run (default) prints every row; ``--apply`` deletes in one transaction
and rolls back unless the rowcount matches.
"""

from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import dataclass
from datetime import date
from uuid import UUID

import psycopg
from psycopg.rows import dict_row

from db.session import host_and_db
from ingest.edgar.form4 import implausible_txn_date
from pipeline.dedup_identical_versions import require_database_url
from pipeline.run_lock import repair_lock_or_exit
from repositories import data_repair_repo

# The Section 16 epoch, mirrored here as the SQL pre-filter's lower edge. It must stay in lockstep with
# ``ingest.edgar.form4._SECTION_16_EPOCH_YEAR``: the pre-filter is only allowed to be WIDER than the rule
# (an over-selected row is dropped by the imported rule; an under-selected one would be invisible), and a
# test pins that a 1993 transaction reported on a 2006 filing survives both.
_PREFILTER_FLOOR = date(1934, 1, 1)


@dataclass(frozen=True)
class ImpossibleRow:
    """One stored row whose transaction date cannot be true — everything the dry-run prints."""

    row_id: UUID
    security_id: UUID
    ticker: str | None
    accession: str
    insider_name: str | None
    txn_code: str | None
    txn_seq: int
    valid_from: date
    reason: str


def find_impossible_rows(conn: psycopg.Connection) -> list[ImpossibleRow]:
    """EVERY stored version whose ``valid_from`` fails ``implausible_txn_date``, ordered for
    reading.

    All versions, since the date is in the natural key and an older version would still serve a
    pinned read. The SQL is an indexed superset pre-filter, kept wider than the rule; the imported
    rule decides every candidate it returns.
    """
    with conn.cursor() as cur:
        cur.execute(
            "SELECT f.id, f.security_id, f.accession, f.insider_name, f.txn_code, f.txn_seq, "
            "       f.valid_from, sm.ticker "
            "  FROM fact_insider_txn f "
            "  LEFT JOIN security_master sm "
            "         ON sm.id = f.security_id AND sm.tenant_id = f.tenant_id "
            " WHERE f.valid_from < %s "
            "    OR (f.accession ~ '^[0-9]{10}-[0-9]{2}-[0-9]{6}$' "
            "        AND extract(year from f.valid_from) > "
            "            (CASE WHEN substring(f.accession from 12 for 2)::int BETWEEN 93 AND 99 "
            "                  THEN 1900 ELSE 2000 END) + substring(f.accession from 12 for 2)::int) "
            " ORDER BY f.accession, f.valid_from, f.txn_seq, f.id",
            (_PREFILTER_FLOOR,),
        )
        rows = cur.fetchall()
    out: list[ImpossibleRow] = []
    for r in rows:
        reason = implausible_txn_date(r["valid_from"], r["accession"])
        if reason is None:  # the pre-filter is a superset — the imported rule is the authority
            continue  # quiet: the wide pre-filter caught a date the rule accepts
        out.append(
            ImpossibleRow(
                row_id=r["id"],
                security_id=r["security_id"],
                ticker=r["ticker"],
                accession=r["accession"],
                insider_name=r["insider_name"],
                txn_code=r["txn_code"],
                txn_seq=r["txn_seq"],
                valid_from=r["valid_from"],
                reason=reason,
            )
        )
    return out


def delete_rows(conn: psycopg.Connection, rows: list[ImpossibleRow]) -> int:
    """DELETE exactly the given rows by id (uncommitted — the caller commits). Returns the row count the
    DELETE reported, which the caller checks against ``len(rows)``."""
    if not rows:
        return 0
    with conn.cursor() as cur:
        cur.execute("DELETE FROM fact_insider_txn WHERE id = ANY(%s)", ([r.row_id for r in rows],))
        return cur.rowcount


def _class_of(row: ImpossibleRow) -> str:
    """Which of the rule's two anchors rejected this row — the summary's bucket. Derived from the DATE
    against the epoch, never by parsing the reason string (the message is human copy; the classification
    must not depend on its wording)."""
    return (
        "below the Section 16 epoch"
        if row.valid_from < _PREFILTER_FLOOR
        else "after the accession's filing year"
    )


def _print_rows(rows: list[ImpossibleRow]) -> None:
    for r in rows:
        who = r.insider_name or "?"
        print(
            f"  {r.ticker or r.security_id} {r.accession} seq={r.txn_seq} {who} "
            f"({r.txn_code or '?'}): transactionDate {r.valid_from.isoformat()} — {r.reason} "
            f"[row {r.row_id}]"
        )


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(
        description="Delete fact_insider_txn rows whose transaction date cannot be true (a leading-zero "
        "year, or a year after the filing). Filer garbage, verified against the SEC documents — no "
        "corrected date is invented. Dry-run by default; --apply deletes."
    )
    p.add_argument(
        "--apply", action="store_true", help="delete the rows (default: dry-run, print only)"
    )
    args = p.parse_args(argv)

    url = require_database_url()
    print(f"target DB : {host_and_db(url)}")

    # a writing run excludes the nightly pass and every company writer (run_lock); exit 75 if busy
    lock = (
        repair_lock_or_exit(holder="repair_impossible_txn_dates", conninfo=url)
        if args.apply
        else None
    )
    conn = psycopg.connect(url, row_factory=dict_row)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT current_database() AS db")
            print(f"connected : current_database() = {cur.fetchone()['db']}")

        rows = find_impossible_rows(conn)
        per_reason = Counter(_class_of(r) for r in rows)
        facts = {
            (r.security_id, r.accession, r.insider_name, r.valid_from, r.txn_seq) for r in rows
        }

        if not args.apply:
            print("\n=== repair_impossible_txn_dates — DRY-RUN (nothing written) ===")
            _print_rows(rows)
            conn.rollback()  # read-only; nothing to commit
            print(
                f"\nSUMMARY: dry-run only, nothing written — {len(rows)} row(s) across {len(facts)} "
                "distinct fact(s); rerun with --apply to delete them"
            )
            return

        print("\n=== repair_impossible_txn_dates — APPLY ===")
        _print_rows(rows)
        deleted = delete_rows(conn, rows)
        if deleted != len(rows):
            conn.rollback()
            print(
                f"\nABORTED: expected to delete {len(rows)} row(s) but the DELETE reported {deleted} — "
                "ROLLED BACK, nothing written"
            )
            raise SystemExit(1)
        conn.commit()
        for reason, n in sorted(per_reason.items()):
            print(f"  {reason}: -{n} row(s)")
        print(f"\nSUMMARY: total_deleted={deleted} distinct_facts={len(facts)}")
        # the data-repair journal: one row per --apply (a DELETE), under the lock
        data_repair_repo.journal(
            conn,
            tool="repair_impossible_txn_dates",
            summary=f"deleted {deleted} insider row(s) whose transaction date cannot be true",
            rows_changed=deleted,
            deletes=True,
            counts={"deleted": deleted, "distinct_facts": len(facts), **dict(per_reason)},
        )
    finally:
        conn.close()
        if lock is not None:
            lock.release()


if __name__ == "__main__":
    main()
