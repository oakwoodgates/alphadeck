"""THE SCHEDULED SHARE-COUNT AUDIT: the cron step ``share_audit`` (``scripts/daily_cron.sh``), report only.

    python -m pipeline.share_audit [--cache-dir D] [--out-dir D]

Runs the verify kit's audit of every standing share count (``platform_values.audit.audit``, the same audit as
``python -m pipeline.verify_values audit``) over a READ-ONLY connection and the EDGAR cache alone, then stores what it
found for the Admin page (``platform_values.audit_artifact``: ``data/share_audit/latest.json``, written atomically).
It writes NO flag and changes no value: the steward raises findings from the stored rows on Admin > Facts & flags
("Raise as findings"), or by hand with ``verify_values audit --apply``.

- It REFUSES (exit 75, nothing written) while a pass holds the call-of-record lock: the cron runs it after the
  nightly pass and its late steps, so a lock held then is an Admin "Run daily now" or a repair, and the next night
  runs it again. It reads ``pg_locks`` and never takes the lock.
- CACHE ONLY: the audit reads through one cache-only client (``verify.RecordingClient``, ``allow_live=False``), which
  cannot fetch: a document not in the cache raises a cache miss, and the value is listed as could not be checked
  (unaudited, with the key that was missing). ``live_fetches`` therefore stays 0; the check below is a backstop
  should that client ever change (any count fails the step, exit 1, and stores nothing).
- A run that fails stores nothing: the last stored run stays, and the Admin card says when it ran.

THE DATABASE is ``DATABASE_URL`` (``db/session.py`` defaults to PROD when it is unset): the cron container sets it.

Exit codes: 0 stored; 1 could not run (no database, an error, or the live-fetch backstop); 75 refused (a pass holds
the lock).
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
from pipeline.run_lock import EXIT_ALREADY_RUNNING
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
        holder = pass_holder(conn)
        if holder is not None:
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
