"""Repair: take a 13D stored with no filer off the wrong company once its cover says whose it is.

Reads again each stored 13D-family filing whose latest version has no filer. One about a company outside
the security's own CIKs gets a version carrying ``other_subject_cik``, so every read skips it
(``db.set_aside``). Any other is listed and left. Dry run by default, from the cache only; ``--live``
may fetch.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

import psycopg
from psycopg.rows import dict_row

from db.bitemporal import append_fact
from db.change_stamp import mark_changed
from db.session import DEFAULT_TENANT_ID, database_url, mask_password
from ingest.edgar.client import EdgarClient
from ingest.edgar.schedule13 import fetch_identity
from ingest.edgar.submissions import SCHEDULE13_D_FORMS
from ingest.shares import cik_of_source_ref
from pipeline.run_lock import repair_lock_or_exit
from repositories import data_repair_repo
from securities.cik_lineage import cik10, ciks_for

TOOL = "repair_outbound_stakes"

OUTBOUND = "about another company"  # the only status --apply writes
OWN = "about this company"  # the nightly stores its filer
UNREAD = "not read"

_NO_FILER = """
    SELECT z.*, m.ticker AS _ticker FROM (
        SELECT DISTINCT ON (security_id, accession) *
        FROM fact_activist_stake
        WHERE tenant_id = %(t)s
        ORDER BY security_id, accession, recorded_at DESC, id DESC
    ) z JOIN security_master m ON m.id = z.security_id AND m.tenant_id = z.tenant_id
    WHERE z.form = ANY(%(forms)s) AND z.filer_cik IS NULL AND z.filer_name IS NULL
      AND z.other_subject_cik IS NULL
    ORDER BY z.filed, z.accession, z.security_id
"""


@dataclass
class Row:
    """One stored filing with no filer and what reading it again said."""

    stored: dict[str, Any]
    status: str
    subject_cik: str | None = None
    identity: dict[str, Any] = field(default_factory=dict)
    why: str | None = None  # why it was not read


def scan(conn: psycopg.Connection, client: Any, *, tenant_id: UUID | str) -> list[Row]:
    """Read every target again. Writes nothing."""
    with conn.cursor() as cur:
        cur.execute(_NO_FILER, {"t": tenant_id, "forms": sorted(SCHEDULE13_D_FORMS)})
        stored = cur.fetchall()
    own = ciks_for(conn, {r["security_id"] for r in stored})
    out: list[Row] = []
    for r in stored:
        feed = cik_of_source_ref(r["source_ref"])
        if feed is None:
            out.append(Row(r, UNREAD, why="its stored link names no company"))
            continue  # quiet: listed as not read
        # the row does not keep the document's name; every structured cover has this one
        structured = r["form"].startswith("SCHEDULE")
        filing = {
            "accession": r["accession"],
            "form": r["form"],
            "primary_doc": "primary_doc.xml" if structured else "",
        }
        try:
            identity = fetch_identity(client, feed, filing) or {}
        except Exception as e:  # noqa: BLE001  # quiet: listed as not read, with the reason
            out.append(Row(r, UNREAD, why=str(e) or type(e).__name__))
            continue
        subject = identity.get("subject_cik")
        if subject is None:
            out.append(Row(r, UNREAD, why="the filing names no subject company"))
        elif subject in {cik10(feed), *(cik10(c) for c in own.get(r["security_id"], ()))}:
            out.append(Row(r, OWN, subject, identity))
        else:
            out.append(Row(r, OUTBOUND, subject, identity))
    return out


def apply(conn: psycopg.Connection, rows: list[Row]) -> int:
    """Append one version per ``OUTBOUND`` row in one transaction; the caller holds the repair lock.
    Commits only when the table grew by exactly that many rows."""
    planned = [r for r in rows if r.status == OUTBOUND]
    try:
        before = _count(conn)
        for r in planned:
            kept = {k: v for k, v in r.stored.items() if k not in ("id", "recorded_at", "_ticker")}
            append_fact(
                conn,
                "fact_activist_stake",
                kept
                | {k: r.identity.get(k) for k in ("filer_cik", "filer_name", "pct_owned")}
                | {"other_subject_cik": r.subject_cik},
            )
        mark_changed(conn, [r.stored["security_id"] for r in planned])
        grew = _count(conn) - before
        if grew != len(planned):
            raise RuntimeError(f"planned {len(planned)} row(s), the table grew by {grew}")
    except BaseException:
        conn.rollback()
        raise
    conn.commit()
    return len(planned)


def _count(conn: psycopg.Connection) -> int:
    with conn.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM fact_activist_stake")
        return cur.fetchone()["n"]


def _print(rows: list[Row], *, applied: bool) -> None:
    print(f"\n=== {TOOL}: {'APPLY' if applied else 'DRY RUN (nothing written)'} ===")
    for r in rows:
        s = r.stored
        tail = f" (CIK {r.subject_cik})" if r.subject_cik else f": {r.why}"
        print(
            f"  {s['_ticker'] or s['security_id']} {s['form']} {s['accession']} "
            f"filed {s['filed']}: {r.status}{tail}"
        )
    n = {k: sum(1 for r in rows if r.status == k) for k in (OUTBOUND, OWN, UNREAD)}
    verb = "taken off" if applied else "would be taken off"
    print(
        f"{len(rows)} 13D filing(s) stored with no filer: {n[OUTBOUND]} {verb} the wrong company, "
        f"{n[OWN]} about the company itself, {n[UNREAD]} not read"
    )


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(
        description="Take stored 13D filings with no filer off a company they are not about "
        "(dry run by default)."
    )
    p.add_argument("--apply", action="store_true", help="append the versions (default: dry run)")
    p.add_argument(
        "--live", action="store_true", help="fetch a filing the cache does not hold from SEC"
    )
    p.add_argument(
        "--database-url",
        default=None,
        help="explicit target DSN (default: $DATABASE_URL, else prod)",
    )
    p.add_argument("--tenant", default=str(DEFAULT_TENANT_ID), help="tenant id to repair")
    args = p.parse_args(argv)

    url = args.database_url or database_url()
    print(f"target DB : {mask_password(url)}")
    # a writing run excludes the nightly pass and every company writer; exit 75 if busy
    lock = repair_lock_or_exit(holder=TOOL, conninfo=url) if args.apply else None
    try:
        with psycopg.connect(url, row_factory=dict_row) as conn:
            conn.read_only = not args.apply
            rows = scan(conn, EdgarClient(allow_live=args.live), tenant_id=args.tenant)
            changed = apply(conn, rows) if args.apply else 0
            _print(rows, applied=args.apply)
            if args.apply:
                journal = data_repair_repo.journal(
                    conn,
                    tool=TOOL,
                    summary=f"took {changed} 13D filing(s) off a company they are not about",
                    rows_changed=changed,
                    counts={"filings_read": len(rows), "appended": changed},
                    tenant_id=args.tenant,
                )
                print(f"journal: data_repair {journal}")
    finally:
        if lock is not None:
            lock.release()


if __name__ == "__main__":
    main()
