"""Backfill a successor issuer's PREDECESSOR filings now, instead of at the next nightly pass (S31).

Once a predecessor CIK stands in a security's lineage (``securities/cik_lineage.py``: a steward's confirmed
link, ``security_predecessor`` 0225, or a standing T7 adopt's prior CIK), the nightly filing legs read that
CIK's submissions too. This tool runs the same four legs (Form 4 and 4/A, 8-K, 13D/G, the filing index) for the
named securities at once, through the very code the nightly runs (``pipeline.ingest_thesis``), so nothing it
writes differs from what the next pass would write. Every fact is APPENDED (append-only tables, deduped by
accession), each filing counted from its own SEC acceptance (invariant #1); nothing is deleted or re-dated.

- **Dry run (default).** Read-only: for each security with a predecessor, each predecessor CIK's CACHED
  submissions (no request) and the accessions already stored, then the counts the legs would add, by form
  family. A predecessor whose submissions are not cached reads "not cached" (the apply fetches it).
- **--apply.** Under the repair lock (``pipeline.run_lock``: never beside a pass or a company writer; exit 75 if
  busy), runs the four legs per security with a live, polite EDGAR client, commits per leg, prints the counts
  and appends ONE ``data_repair`` journal row. The legs walk the whole lineage, so anything new on the current
  CIK is stored too, exactly as tonight's pass would. A second ``--apply`` appends nothing.

The steward decides a link on Admin; a write on prod is the operator's (the ``data-repair`` skill). Never run it
with ``DATABASE_URL`` unset: unset means prod.
"""

from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import dataclass, field
from uuid import UUID

import psycopg

from db.session import connect, database_url
from domain.scopes import DATA_TENANT_ID
from ingest.edgar.client import EdgarClient
from ingest.edgar.filing_index import stored_accessions
from ingest.edgar.submissions import fetch_submissions, index_filings
from pipeline.repair_insider_ownership import _redact
from pipeline.run_lock import repair_lock_or_exit
from repositories import data_repair_repo
from securities import master
from securities.cik_lineage import predecessor_ciks

TOOL = "backfill_predecessor_filings"


def form_family(form: str) -> str:
    """The family a form is counted under in the dry run (the leg that stores it)."""
    f = (form or "").strip().upper()
    if f in ("4", "4/A"):
        return f"form {f}"
    if f.startswith("8-K"):
        return "8-K"
    if f.startswith("SC 13D") or f.startswith("SC 13G") or f.startswith("SCHEDULE 13"):
        return "13D/G"
    return "other (filing index)"


@dataclass
class Preview:
    """One security's dry run: per predecessor CIK, the not-yet-stored filings its cached index lists, by
    family (``None`` = not cached)."""

    security_id: UUID
    ticker: str | None
    current_cik: str | None
    by_predecessor: dict[str, Counter | None] = field(default_factory=dict)

    def lines(self) -> list[str]:
        out = [f"{self.ticker or self.security_id} (CIK {self.current_cik}):"]
        for cik, counts in self.by_predecessor.items():
            if counts is None:
                out.append(f"  predecessor CIK {cik}: not cached (--apply fetches its submissions)")
            elif not counts:
                out.append(f"  predecessor CIK {cik}: nothing new to store")
            else:
                parts = ", ".join(f"{n} {fam}" for fam, n in sorted(counts.items()))
                out.append(
                    f"  predecessor CIK {cik}: {sum(counts.values())} new filing(s): {parts}"
                )
        return out


def targets(
    conn: psycopg.Connection, wanted: list[UUID] | None, *, tenant_id: UUID = DATA_TENANT_ID
) -> dict[UUID, tuple[str, ...]]:
    """``security_id -> its predecessor CIKs``: the named securities, or every security of the data tenant with
    one. Read-only."""
    if wanted:
        return predecessor_ciks(conn, wanted)
    with conn.cursor() as cur:
        cur.execute(
            "SELECT DISTINCT security_id FROM security_predecessor "
            "WHERE action = 'link' AND tenant_id = %(t)s "
            "UNION SELECT DISTINCT security_id FROM security_cik_change "
            "WHERE action = 'adopt' AND tenant_id = %(t)s",
            {"t": tenant_id},
        )
        ids = [r["security_id"] for r in cur.fetchall()]
    return predecessor_ciks(conn, ids)


def preview(
    conn: psycopg.Connection,
    security_id: UUID,
    preds: tuple[str, ...],
    cache: EdgarClient,
    *,
    tenant_id: UUID,
) -> Preview:
    """The dry run for one security: cache reads and SELECTs only."""
    sec = master.get(conn, security_id, tenant_id=tenant_id)
    out = Preview(security_id, sec.ticker if sec else None, sec.cik if sec else None)
    stored = stored_accessions(conn, security_id, tenant_id=tenant_id)
    for cik in preds:
        try:
            subs = fetch_submissions(cache, cik)
        except Exception:  # noqa: BLE001 — not cached: the apply fetches it
            out.by_predecessor[cik] = None
            continue
        counts: Counter = Counter()
        for row in index_filings(subs):
            acc = row.get("accession")
            if acc and acc not in stored:
                stored.add(acc)  # a filing listed twice counts once
                counts[form_family(row.get("form", ""))] += 1
        out.by_predecessor[cik] = counts
    return out


def apply_one(
    conn: psycopg.Connection, client: EdgarClient, security_id: UUID, *, tenant_id: UUID
) -> dict[str, int]:
    """Run the nightly's four filing legs for one security (its whole lineage), each in its own transaction
    — the nightly's per-leg isolation. Returns the appended counts; a failed leg is printed and counted.
    """
    from pipeline import ingest_thesis as IT  # lazy: the ingest module is large

    sec = master.get(conn, security_id, tenant_id=tenant_id)
    if sec is None:
        print(f"  {security_id}: not in the master — skipped")
        return {"failed": 1}
    counts: dict[str, int] = {}
    legs = (
        ("form4", lambda: IT._form4_leg(conn, client, sec, tenant_id=tenant_id)[0]),
        ("form8k", lambda: sum(IT._form8k_leg(conn, client, sec, tenant_id=tenant_id))),
        ("schedule13", lambda: IT._schedule13_leg(conn, client, sec, tenant_id=tenant_id)[0]),
        (
            "filing_index",
            lambda: IT._filing_index_leg(conn, client, sec, tenant_id=tenant_id).appended,
        ),
    )
    for name, run in legs:
        try:
            counts[name] = int(run())
            conn.commit()
        except Exception as e:  # noqa: BLE001 — one leg's failure is reported, the others still run
            conn.rollback()
            counts["failed"] = counts.get("failed", 0) + 1
            print(f"  {sec.ticker or sec.id} {name} FAILED: {type(e).__name__}: {e}")
    print(f"  {sec.ticker or sec.id}: " + ", ".join(f"{k} +{v}" for k, v in counts.items()))
    return counts


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(
        description="Store a successor issuer's PREDECESSOR filings now (Form 4 and 4/A, 8-K, 13D/G, the filing "
        "index) through the nightly's own legs, for every security whose lineage names a predecessor (a "
        "confirmed link or a standing successor-CIK adopt). Dry-run by default; --apply writes."
    )
    p.add_argument("--apply", action="store_true", help="run the legs and store (default: dry-run)")
    p.add_argument(
        "--security",
        action="append",
        default=None,
        help="a security id (repeatable); default: every security with a predecessor",
    )
    p.add_argument("--tenant", default=str(DATA_TENANT_ID))
    args = p.parse_args(argv)
    tenant = UUID(args.tenant)
    wanted = [UUID(s) for s in args.security] if args.security else None
    print(f"{TOOL} · target {_redact(database_url())}")

    conn = connect()
    try:
        conn.read_only = True
        plan = targets(conn, wanted, tenant_id=tenant)
        cache = EdgarClient(allow_live=False)
        previews = [
            preview(conn, sid, preds, cache, tenant_id=tenant) for sid, preds in plan.items()
        ]
        conn.rollback()
    finally:
        conn.close()
    if not plan:
        print("no security has a predecessor in its lineage — nothing to do")
        return
    for pv in previews:
        for line in pv.lines():
            print(line)
    if not args.apply:
        print(f"dry run: {len(plan)} security(ies); --apply stores them")
        return

    lock = repair_lock_or_exit(holder=TOOL)
    try:
        conn = connect()
        try:
            client = EdgarClient(allow_live=True)
            totals: Counter = Counter()
            for sid in plan:
                totals.update(apply_one(conn, client, sid, tenant_id=tenant))
            appended = sum(v for k, v in totals.items() if k != "failed")
            data_repair_repo.journal(
                conn,
                tool=TOOL,
                summary=(
                    f"stored {appended} predecessor-lineage filing row(s) for {len(plan)} successor "
                    "issuer(s) through the nightly's filing legs (append-only; nothing deleted)"
                ),
                rows_changed=appended,
                deletes=False,
                counts={"securities": len(plan), **dict(totals)},
                tenant_id=tenant,
            )
        finally:
            conn.close()
    finally:
        lock.release()


if __name__ == "__main__":
    main()
