"""The scheduled share-count audit, report only: ``python -m pipeline.share_audit``.

Runs ``platform_values.audit.audit`` over every standing share count on a read-only connection and
the EDGAR cache alone, then stores the result for the Admin page (``audit_artifact``).
It writes no flag and changes no value. A document missing from the cache is listed as unchecked;
any live fetch fails the step. A failed run stores nothing.

Exit codes: 0 stored; 1 could not run; 75 refused (a pass holds the call-of-record lock).
"""

from __future__ import annotations

import argparse
import sys
import time
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

import psycopg

from db.session import connect
from domain.market_time import market_today
from domain.settings import get_settings
from ingest.edgar.client import _DEFAULT_CACHE
from pipeline.onboarding import pass_holder
from pipeline.run_lock import EXIT_ALREADY_RUNNING, UNKNOWN_HOLDER
from platform_values import audit as audit_mod
from platform_values import audit_artifact
from repositories import platform_value_repo as repo

NAME = "share-audit"
EXIT_FAILED = 1


def run(
    *,
    cache_dir: Path | None = None,
    out_dir: Path | None = None,
    connect_fn: Callable[[], psycopg.Connection] = connect,
    extract: Callable | None = None,
    echo: Callable[[str], None] = print,
) -> int:
    cache = Path(cache_dir) if cache_dir is not None else _DEFAULT_CACHE
    started = time.monotonic()
    conn = connect_fn()
    try:
        conn.read_only = True  # structurally a look: the audit cannot write a row
        # on a lock it cannot read it goes ahead: it writes no row
        holder = pass_holder(conn, job=None)
        if holder is not None and holder != UNKNOWN_HOLDER:
            echo(
                f"{NAME}: REFUSED: a pass holds the call-of-record lock ({holder}); nothing stored, the next "
                f"night runs again (exit {EXIT_ALREADY_RUNNING})"
            )
            return EXIT_ALREADY_RUNNING
        rep = audit_mod.audit(conn, today=market_today(), cache_dir=cache, extract=extract)
        names = repo.companies(conn, [r.security_id for r in rep.rows])
        conn.rollback()
    finally:
        conn.close()
    fetched = rep.counts.get("live_fetches", 0)
    if fetched:
        echo(
            f"{NAME}: FAILED: the audit made {fetched} live SEC fetches; it reads the cache only, so nothing was "
            f"stored and the last stored run stands (exit {EXIT_FAILED})"
        )
        return EXIT_FAILED
    doc = audit_artifact.build(
        rep,
        ran_at=datetime.now(timezone.utc),
        code_sha=get_settings().image_sha,
        seconds=round(time.monotonic() - started),
        names=names,
    )
    path = audit_artifact.write(doc, out_dir)
    c = doc["counts"]
    echo(
        f"{NAME}: audited {c['audited']:,} share counts on {doc['today']} in {doc['seconds']:,} s: "
        f"{c['must_see']:,} may show a wrong number, {c['needs_reader']:,} need a reader, {c['quiet']:,} quiet, "
        f"{c['unaudited']:,} could not be checked, {c['kept']:,} kept after an audit · 0 live SEC fetches · "
        f"no flag raised · stored {path}"
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        prog="python -m pipeline.share_audit",
        description="The scheduled share-count audit: every standing share count checked from the cache, report "
        "only, stored for the Admin page. Writes no flag and changes no value.",
    )
    p.add_argument("--cache-dir", default=None, help="the EDGAR cache (default: the app's)")
    p.add_argument(
        "--out-dir", default=None, help="where the stored run goes (default: data/share_audit)"
    )
    ns = p.parse_args(argv)
    return run(
        cache_dir=Path(ns.cache_dir) if ns.cache_dir else None,
        out_dir=Path(ns.out_dir) if ns.out_dir else None,
    )


__all__ = ["main", "run"]


if __name__ == "__main__":
    sys.exit(main())
