"""Read-only listing: every held insider row's SUGGESTION, one tab-separated line each — for a before/after diff of
a change to the suggestion (``domain.insider_holds.suggest``) across the whole steward queue.

Each line is ``ticker, accession, txn_seq, form, bucket, suggested date, agrees, basis``, sorted on the first four,
so two runs (one per code version) diff line by line. It reads the queue through ``repositories.insider_hold_repo
.items`` (the Admin panel's own read, as of now on the record clock) and nothing else, so the module runs unchanged
on a checkout whose ``items`` predates a suggestion change: copy it there to list the "before".

- ``DATABASE_URL`` MUST be set explicitly (``db.session`` falls back to PROD); the target is printed
  (host:port/db, never the credentials) to stderr first.
- The session is READ ONLY (``SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY``): a write would fail.

    DATABASE_URL=postgresql://...:5545/alphadeck python -m pipeline.hold_suggestions > after.tsv
"""

from __future__ import annotations

import argparse
import os
import sys
from urllib.parse import urlsplit

import psycopg
from psycopg.rows import dict_row

from repositories import insider_hold_repo

COLUMNS = ("ticker", "accession", "txn_seq", "form", "bucket", "suggested", "agrees", "basis")


def lines(items) -> list[str]:
    """One tab-separated line per held row (``COLUMNS``), sorted on ticker, accession, row number and form."""
    rows = []
    for it in items:
        sug = it.suggestion
        rows.append(
            (
                it.ticker or "",
                str(it.hold["accession"]),
                int(it.hold["txn_seq"]),
                str(it.hold["form"]),
                it.bucket,
                sug.date.isoformat() if sug is not None and sug.date is not None else "",
                "true" if sug is not None and sug.agrees else "false",
                (sug.basis or "") if sug is not None else "",
            )
        )
    rows.sort(key=lambda r: r[:4])
    return ["\t".join(str(v) for v in r) for r in rows]


def main(argv: list[str] | None = None) -> int:
    argparse.ArgumentParser(
        prog="python -m pipeline.hold_suggestions",
        description="List every held insider row's suggestion (read-only), one tab-separated line each.",
    ).parse_args(argv)
    url = os.environ.get("DATABASE_URL")
    if not url:
        raise SystemExit(
            "DATABASE_URL is not set; refusing to fall back to the default (prod). Set it to the exact target."
        )
    parts = urlsplit(url)
    print(f"target: {parts.hostname}:{parts.port}{parts.path} (read only)", file=sys.stderr)
    with psycopg.connect(url, row_factory=dict_row) as conn:
        conn.execute("SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY")
        conn.commit()
        out = lines(insider_hold_repo.items(conn))
        conn.rollback()
    print("\t".join(COLUMNS))
    for line in out:
        print(line)
    print(f"{len(out)} held row(s)", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
