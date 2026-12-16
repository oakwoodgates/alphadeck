"""Read-only listing: every held insider row's suggestion, one tab-separated line each, sorted, so
two runs (one per code version) diff line by line.

Reads the queue through ``insider_hold_repo.items`` only. ``DATABASE_URL`` must be set explicitly
(``db.session`` falls back to prod); the target prints to stderr first, and the session is
read-only.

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
