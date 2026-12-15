"""THE VERIFY KIT's CLI: prove an extractor change keeps rule zero before it ships (``docs/PLATFORM_EXTRACTION.md``,
"Verifying an extractor change"; the logic is ``platform_values.verify`` and ``platform_values.audit``).

    python -m pipeline.verify_values snapshot --label main --today 2026-11-30 --out /out/main.json [--ticker T]
    python -m pipeline.verify_values compare /out/main.json /out/branch.json --out /out/compare
    python -m pipeline.verify_values audit [--today D] [--ticker T] [--out /out/audit]
    python -m pipeline.verify_values audit --apply --as steward@example.com      # the operator's, after a backup
    python -m pipeline.verify_values audit --apply --must-see-only --as steward@example.com

- ``snapshot`` runs THIS checkout's extractor over every company on a live card plus every company with a stored
  value, candidate or decision, CACHE ONLY (no SEC request: exit 1 if one was made), and writes one JSON file.
  Read-only on the database.
- ``compare`` reads two snapshots of the same ``--today`` (else it refuses, exit 2) and the steward's answer key
  (read-only), and writes ``<out>.md``, ``<out>.csv`` (every row with its class) and ``<out>.json``; it prints the
  Markdown. Exit 3 when the LOUD table has a row.
- ``audit`` checks every standing share count against its own filing and companyfacts from the cache, and re-reads
  every steward-set one with THIS checkout's extractor (cache only: exit 1 if a request was made) to judge it
  against the steward's value; report only by default (exit 3 when a value is LOUD). ``--apply --as <steward
  email>`` raises one audit finding (``value_flag.origin='audit'``) per LOUD value as that steward (no allowance, no
  Slack), skips a value with an open flag or finding (printing each skipped company and why) and one the steward
  kept after an earlier finding (unless the value or a finding changed since), refuses inside the nightly window and
  while a pass runs (exit 75), and changes no value. ``--must-see-only`` raises only the MUST SEE values (the shown
  number may be wrong), as the Admin's "Raise as findings" button does from the scheduled run (``pipeline.share_audit``).

THE DATABASE is ``DATABASE_URL`` (``db/session.py`` defaults to PROD when it is unset): run it in a one-off container
of the dev image on the dev network, with the dev database URL (the doc's recipe). Every report names the database
it read.

Exit codes: 0 done; 1 could not run (a live fetch, code without the kit's seam, no database); 2 a bad argument or a
refusal (unknown ticker, different days, not a snapshot, an unknown or non-steward ``--as``); 3 the report has LOUD
rows; 75 ``--apply`` refused or stopped (the nightly window, a running pass).
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable, Sequence
from datetime import date, datetime, timezone
from pathlib import Path
from uuid import UUID

import psycopg

from db.session import connect, name_session
from domain.market_time import market_today
from ingest.edgar.client import _DEFAULT_CACHE
from pipeline.extract_values import _window_now
from pipeline.onboarding import pass_holder
from pipeline.run_lock import EXIT_ALREADY_RUNNING
from platform_values import audit as audit_mod
from platform_values import verify

NAME = "verify-values"
EXIT_FAILED = 1
EXIT_USAGE = 2
EXIT_LOUD = 3


def _read_only(connect_fn: Callable[[], psycopg.Connection]) -> psycopg.Connection:
    conn = connect_fn()
    conn.read_only = True  # structurally a look: the kit cannot write a row
    return conn


def _base(out: str) -> Path:
    p = Path(out)
    return p.with_suffix("") if p.suffix in (".json", ".md", ".csv") else p


def run_snapshot(
    *,
    label: str,
    today: date,
    out: Path,
    tickers: Sequence[str] = (),
    cache_dir: Path | None = None,
    connect_fn: Callable[[], psycopg.Connection] = connect,
    extract: Callable | None = None,
    make_client: Callable | None = None,
    echo: Callable[[str], None] = print,
) -> int:
    cache = Path(cache_dir) if cache_dir is not None else _DEFAULT_CACHE
    conn = _read_only(connect_fn)
    try:
        doc = verify.snapshot(
            conn,
            label=label,
            today=today,
            cache_dir=cache,
            tickers=tickers,
            extract=extract,
            make_client=make_client,
            progress=lambda s: echo(f"{NAME}: snapshot {label}: {s}"),
        )
    except verify.VerifyRefused as e:
        code = EXIT_USAGE if "unknown ticker" in str(e) else EXIT_FAILED
        echo(f"{NAME}: REFUSED: {e}; nothing written (exit {code})")
        return code
    finally:
        conn.close()
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(doc, indent=1), encoding="utf-8")
    cov = ", ".join(f"{k} {v:,}" for k, v in sorted(doc["coverage"].items()))
    echo(
        f"{NAME}: snapshot {label} · today {doc['today']} · {doc['universe']['companies']:,} companies "
        f"({cov}) · ETFs excluded {len(doc['universe']['etf_excluded'])} · code extractor "
        f"{doc['code']['extractor']} machine {doc['code']['machine']} · database {doc['database']} · "
        f"{doc['live_fetches']} live SEC fetches · wrote {out}"
    )
    for e in doc["errors"]:
        echo(f"{NAME}: ERROR {e}")
    if doc["live_fetches"]:
        echo(
            f"{NAME}: FAILED: {doc['live_fetches']} live SEC fetches; a snapshot is cache only and compare refuses "
            f"it (exit {EXIT_FAILED})"
        )
        return EXIT_FAILED
    return 0


def run_compare(
    *,
    a_path: Path,
    b_path: Path,
    out: Path,
    connect_fn: Callable[[], psycopg.Connection] = connect,
    echo: Callable[[str], None] = print,
) -> int:
    try:
        a = json.loads(Path(a_path).read_text(encoding="utf-8"))
        b = json.loads(Path(b_path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        echo(
            f"{NAME}: REFUSED: cannot read a snapshot ({type(e).__name__}: {e}) (exit {EXIT_USAGE})"
        )
        return EXIT_USAGE
    try:
        verify.check_pair(a, b)
        ids = {r["security_id"] for r in a["companies"]} | {
            r["security_id"] for r in b["companies"]
        }
        conn = _read_only(connect_fn)
        try:
            key = verify.load_answer_key(
                conn, [UUID(s) for s in ids], date.fromisoformat(a["today"])
            )
            conn.rollback()
        finally:
            conn.close()
        report = verify.compare(a, b, key)
    except verify.VerifyRefused as e:
        echo(f"{NAME}: REFUSED: {e}; nothing written (exit {EXIT_USAGE})")
        return EXIT_USAGE
    md = verify.render_markdown(report)
    paths = verify.write_outputs(_base(str(out)), report, md, verify.render_csv(report))
    echo(md)
    echo(f"{NAME}: wrote {', '.join(str(p) for p in paths)}")
    return EXIT_LOUD if report["loud"] else 0


def _stop_reason(conn: psycopg.Connection) -> str | None:
    """Why a write of audit findings may not run now: inside the nightly window, or while a pass holds the
    call-of-record lock (``pass_holder`` reads ``pg_locks``; it never takes the lock). None when it may. The Admin's
    "Raise as findings" (``app/routers/admin_share_audit.py``) refuses on the same answer."""
    w = _window_now(datetime.now(timezone.utc))
    if w is not None:
        return f"inside the nightly window ({w[0]:%H:%M}-{w[1]:%H:%M})"
    holder = pass_holder(conn)
    if holder is not None:
        return f"a pass holds the call-of-record lock ({holder})"
    return None


def run_audit(
    *,
    today: date | None,
    out: Path | None,
    tickers: Sequence[str] = (),
    cache_dir: Path | None = None,
    apply: bool = False,
    as_email: str | None = None,
    must_see_only: bool = False,
    connect_fn: Callable[[], psycopg.Connection] = connect,
    echo: Callable[[str], None] = print,
) -> int:
    cache = Path(cache_dir) if cache_dir is not None else _DEFAULT_CACHE
    real_today = market_today()
    day = today or real_today
    steward_id = None
    if apply:
        if not as_email:
            echo(f"{NAME}: REFUSED: --apply needs --as <steward email> (exit {EXIT_USAGE})")
            return EXIT_USAGE
        if day != real_today:
            echo(
                f"{NAME}: REFUSED: --apply audits today's values ({real_today.isoformat()}), not --today "
                f"{day.isoformat()} (exit {EXIT_USAGE})"
            )
            return EXIT_USAGE
        from app.auth import find_user_by_email

        probe = connect_fn()
        try:
            user = find_user_by_email(probe, as_email)
            stop = _stop_reason(probe)
            probe.rollback()
        finally:
            probe.close()
        if user is None or user.get("role") != "super_admin" or user.get("disabled_at") is not None:
            echo(
                f"{NAME}: REFUSED: --as {as_email} is not an active steward (super_admin) account; nothing written "
                f"(exit {EXIT_USAGE})"
            )
            return EXIT_USAGE
        if stop is not None:
            echo(f"{NAME}: REFUSED: {stop}; nothing written (exit {EXIT_ALREADY_RUNNING})")
            return EXIT_ALREADY_RUNNING
        steward_id = user["id"]
    conn = _read_only(connect_fn)
    try:
        rep = audit_mod.audit(conn, today=day, cache_dir=cache, tickers=tickers)
    except verify.VerifyRefused as e:
        echo(f"{NAME}: REFUSED: {e}; nothing written (exit {EXIT_FAILED})")
        return EXIT_FAILED
    finally:
        conn.close()
    md = audit_mod.render_markdown(rep)
    echo(md)
    if out is not None:
        base = _base(str(out))
        base.parent.mkdir(parents=True, exist_ok=True)
        base.with_suffix(".md").write_text(md, encoding="utf-8")
        base.with_suffix(".csv").write_text(audit_mod.render_csv(rep), encoding="utf-8")
        base.with_suffix(".json").write_text(
            json.dumps(audit_mod.to_json(rep), indent=1), encoding="utf-8"
        )
        echo(f"{NAME}: wrote {base}.md, {base}.csv, {base}.json")
    if rep.counts.get("live_fetches"):
        echo(f"{NAME}: FAILED: the audit made live SEC fetches (exit {EXIT_FAILED})")
        return EXIT_FAILED
    if not apply:
        return EXIT_LOUD if rep.loud else 0

    def writer() -> psycopg.Connection:
        c = connect_fn()
        name_session(c, f"alphadeck-writer:{NAME}")
        return c

    def should_stop() -> str | None:
        c = connect_fn()
        try:
            return _stop_reason(c)
        finally:
            c.close()

    res, stopped = audit_mod.apply_flags(
        writer,
        rep,
        steward_user_id=steward_id,
        should_stop=should_stop,
        must_see_only=must_see_only,
    )
    for label, why in res.skipped_open:
        echo(f"{NAME}: skipped {label}: {why}")
    if res.skipped_changed:
        echo(f"{NAME}: changed since the read: {', '.join(res.skipped_changed)}")
    which = " (MUST SEE only)" if must_see_only else ""
    echo(
        f"{NAME}: APPLY{which} as {as_email}: {len(res.raised):,} audit findings raised · {len(res.skipped_open):,} skipped "
        f"(an open flag or finding already) · {len(res.skipped_changed):,} skipped (the value changed since the "
        f"audit read it) · {rep.counts.get('kept_values', 0):,} kept after an audit (not raised again)"
    )
    if stopped is not None:
        echo(
            f"{NAME}: STOPPED: {stopped}; the findings already raised stand (exit {EXIT_ALREADY_RUNNING})"
        )
        return EXIT_ALREADY_RUNNING
    return 0


def _day(text: str) -> date:
    try:
        return date.fromisoformat(text)
    except ValueError as e:
        raise argparse.ArgumentTypeError(f"not a date (YYYY-MM-DD): {text!r}") from e


def _tickers(values: Sequence[str]) -> list[str]:
    return [t for arg in values for t in arg.split(",") if t.strip()]


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        prog="python -m pipeline.verify_values",
        description="The verify kit: snapshot an extractor's reading of every company (cache only, read-only), "
        "compare two snapshots against the steward's decisions, and audit the standing share counts.",
    )
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("snapshot", help="this checkout's extractor over every company, cache only")
    s.add_argument(
        "--label", required=True, help="a name for this snapshot (e.g. main, the branch name)"
    )
    s.add_argument("--today", type=_day, required=True, help="the market date both snapshots use")
    s.add_argument("--out", required=True, help="the JSON file to write")
    s.add_argument(
        "--ticker", action="append", default=[], help="scope (repeatable or comma-separated)"
    )
    s.add_argument(
        "--cache-dir", default=None, help="the EDGAR cache (default: the app's, /data/edgar_cache)"
    )
    c = sub.add_parser("compare", help="two snapshots against the steward's answer key")
    c.add_argument("a", help="snapshot A (the baseline)")
    c.add_argument("b", help="snapshot B (the change)")
    c.add_argument(
        "--out", required=True, help="the report's base path (writes .md, .csv and .json)"
    )
    a = sub.add_parser("audit", help="every standing share count re-read against its filing")
    a.add_argument("--today", type=_day, default=None, help="default: today's market date")
    a.add_argument(
        "--out", default=None, help="the report's base path (writes .md, .csv and .json)"
    )
    a.add_argument(
        "--ticker", action="append", default=[], help="scope (repeatable or comma-separated)"
    )
    a.add_argument("--cache-dir", default=None, help="the EDGAR cache (default: the app's)")
    a.add_argument(
        "--apply", action="store_true", help="raise one flag per LOUD value (the operator's)"
    )
    a.add_argument(
        "--as", dest="as_email", default=None, help="the steward account the flags are raised as"
    )
    a.add_argument(
        "--must-see-only",
        action="store_true",
        help="with --apply: raise only the MUST SEE values (as the Admin button does)",
    )
    ns = p.parse_args(argv)
    if ns.cmd == "snapshot":
        return run_snapshot(
            label=ns.label,
            today=ns.today,
            out=Path(ns.out),
            tickers=_tickers(ns.ticker),
            cache_dir=Path(ns.cache_dir) if ns.cache_dir else None,
        )
    if ns.cmd == "compare":
        return run_compare(a_path=Path(ns.a), b_path=Path(ns.b), out=Path(ns.out))
    if ns.as_email and not ns.apply:
        p.error("--as goes with --apply")
    if ns.must_see_only and not ns.apply:
        p.error("--must-see-only goes with --apply")
    return run_audit(
        today=ns.today,
        out=Path(ns.out) if ns.out else None,
        tickers=_tickers(ns.ticker),
        cache_dir=Path(ns.cache_dir) if ns.cache_dir else None,
        apply=ns.apply,
        as_email=ns.as_email,
        must_see_only=ns.must_see_only,
    )


__all__ = ["main", "run_audit", "run_compare", "run_snapshot"]


if __name__ == "__main__":
    sys.exit(main())
