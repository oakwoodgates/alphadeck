"""The company-list refresh: SEC's current ticker file onto the security master. Dry run by default.

The refresh rules are ``securities/master_refresh.py``'s.

    python -m pipeline.populate_master                   # dry run against the cached file
    python -m pipeline.populate_master --live --apply    # write the plan in one transaction

An ``--apply`` refuses (exit 75, nothing written) inside the nightly window, while another refresh
holds its lock, or while a pass holds the call-of-record lock.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from uuid import UUID

from db.session import connect
from domain.market_time import market_tz
from domain.scopes import DATA_TENANT_ID
from domain.settings import get_settings
from ingest import CacheMiss
from pipeline.onboarding import window_bounds
from pipeline.run_lock import (
    EXIT_ALREADY_RUNNING,
    LOCK_ID_MASTER_REFRESH,
    JobAlreadyRunning,
    acquire_job_lock,
)
from pipeline.schedule import parse_run_at
from securities import fund_tickers, master_refresh, sec_tickers

PASS_KIND = "master_refresh"
MODE_APPLY = "apply"
# Runtime artifacts beside the nightly's (the repo's gitignored data/ == the container's /data); tests redirect.
DEFAULT_RUNS_DIR = Path(__file__).resolve().parents[2] / "data" / "master_runs"

_STATUS_FINISHED = "finished"
_STATUS_FAILED = "failed"


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def latest_master_run(
    *, runs_dir: Path | None = None, finished_only: bool = False
) -> dict[str, Any] | None:
    """The newest parseable APPLIED run artifact, or ``None``. Fail-open per file; no DB, no network.
    ``finished_only`` skips a FAILED run (it has no plan): the newest run whose conflicts can be read.
    """
    d = runs_dir or DEFAULT_RUNS_DIR
    if not d.exists():
        return None
    for p in sorted(d.glob("*.json"), reverse=True):
        try:
            doc = json.loads(p.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001 — skip-unreadable, never a failed read
            continue
        if isinstance(doc, dict) and doc.get("kind") == PASS_KIND and doc.get("mode") == MODE_APPLY:
            if finished_only and doc.get("status") != _STATUS_FINISHED:
                continue  # quiet: a failed run holds no conflict list; the caller asked for a finished one
            return doc
    return None


def latest_finished_master_run(*, runs_dir: Path | None = None) -> dict[str, Any] | None:
    """The newest FINISHED applied run artifact (a failed run is skipped), or ``None``: where the Admin conflict
    list reads from, so a failed refresh never hides the last known conflicts."""
    return latest_master_run(runs_dir=runs_dir, finished_only=True)


def conflict_key(c: dict[str, Any]) -> tuple[str, str, str]:
    """One conflict's identity across refreshes: its kind, its CIK and the ticker the change wanted."""
    return (str(c.get("kind")), str(c.get("cik")), str(c.get("ticker")))


def ack_key(c: dict[str, Any]) -> str:
    """One conflict's full identity, what a steward's acknowledgment or rename names: kind, CIK,
    ticker, old ticker, our row and every holder. A changed holder is a new key, so an
    acknowledgment never carries over to a conflict it did not see. Pure; holders in a stable
    order."""
    holders = sorted(
        f"{h.get('cik') or '-'}/{h.get('security_id') or 'file'}"
        for h in c.get("holders") or []
        if isinstance(h, dict)
    )
    return "|".join(
        [
            str(c.get("kind") or ""),
            str(c.get("cik") or ""),
            str(c.get("ticker") or ""),
            str(c.get("old_ticker") or "-"),
            str(c.get("security_id") or "-"),
            ",".join(holders),
        ]
    )


def run_date(doc: dict[str, Any]) -> date | None:
    """The market date a run artifact started on (``None`` when its stamp is unreadable)."""
    try:
        return _market_date(datetime.fromisoformat(str(doc["started_at"])))
    except (KeyError, ValueError, TypeError):  # quiet: None is the documented unreadable stamp
        return None


def carry_conflicts(
    conflicts: list[dict[str, Any]], previous: dict[str, Any] | None, when: date
) -> list[dict[str, Any]]:
    """Each of this run's conflicts with ``first_seen`` (an ISO date) and ``refreshes_seen``, carried from the
    previous FINISHED run's conflict of the same key (``conflict_key``): seen again adds one; new starts at this
    run's date and 1. A previous conflict written before the stamps existed counts from that run's date and 1.
    Pure over its inputs."""
    before: dict[tuple[str, str, str], dict[str, Any]] = {}
    prev_date = run_date(previous) if previous else None
    for c in ((previous or {}).get("plan") or {}).get("conflicts") or []:
        if isinstance(c, dict):
            before[conflict_key(c)] = c
    out = []
    for c in conflicts:
        prior = before.get(conflict_key(c))
        if prior is None:
            first, seen = when.isoformat(), 1
        else:
            first = prior.get("first_seen") or (prev_date.isoformat() if prev_date else None)
            seen = int(prior.get("refreshes_seen") or 1) + 1
        out.append({**c, "first_seen": first or when.isoformat(), "refreshes_seen": seen})
    return out


def _write_artifact(doc: dict[str, Any], runs_dir: Path) -> Path | None:
    """Write one run artifact (``<started>.json``); fail-open — a write fault costs the record, never the run."""
    try:
        runs_dir.mkdir(parents=True, exist_ok=True)
        started = datetime.fromisoformat(doc["started_at"])
        path = runs_dir / f"{started.strftime('%Y%m%dT%H%M%SZ')}.json"
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(doc, indent=2, default=str), encoding="utf-8")
        tmp.replace(path)
        return path
    except Exception as e:  # noqa: BLE001
        print(f"company-list: could not write the run artifact ({type(e).__name__}: {e})")
        return None


def _market_date(t: datetime):
    return t.astimezone(market_tz()).date()


def run(
    *,
    live: bool,
    apply: bool,
    tenant_id: UUID,
    run_kind: str = "manual",
    if_stale_days: float | None = None,
    runs_dir: Path | None = None,
    cache_dir: Path | None = None,
    fund_cache_dir: Path | None = None,
    now: Callable[[], datetime] = _now_utc,
    fetch: Callable[[], dict] | None = None,
    fund_refresh: Callable[[], int] | None = None,
) -> int:
    """ONE refresh (see the module docstring); returns the process exit code — 0 done (or a quiet skip), 1
    failed, 75 refused (the window, another refresh, a running pass). ``fetch`` / ``fund_refresh`` default to the
    live SEC reads (``sec_tickers.fetch_raw`` / ``fund_tickers.refresh``); tests inject fakes."""
    runs_dir = runs_dir or DEFAULT_RUNS_DIR
    started = now()
    if if_stale_days is not None:
        last = latest_master_run(runs_dir=runs_dir)
        if last is None:
            print(
                "company-list: no applied refresh on record — the first one is the Saturday schedule's "
                "(or a hand run); nothing to catch up"
            )
            return 0
        try:
            ran = datetime.fromisoformat(str(last.get("finished_at") or last["started_at"]))
        except (KeyError, ValueError):  # quiet: no readable date, so the refresh runs
            ran = None
        if ran is not None and started - ran < timedelta(days=if_stale_days):
            print(
                f"company-list: refreshed {ran:%Y-%m-%d} (under {if_stale_days:g} days ago) — no catch-up"
            )
            return 0

    lock = None
    if apply:
        s = get_settings()
        w = window_bounds(
            started.astimezone(market_tz()),
            run_at=parse_run_at(s.cron_run_at),
            before_min=s.onboard_window_before_min,
            after_min=s.onboard_window_after_min,
        )
        if w is not None:
            print(
                f"company-list: REFUSED — inside the nightly window ({w[0]:%H:%M}-{w[1]:%H:%M}); "
                f"nothing written (exit {EXIT_ALREADY_RUNNING})"
            )
            return EXIT_ALREADY_RUNNING
        try:
            lock = acquire_job_lock(
                lock_id=LOCK_ID_MASTER_REFRESH, holder="master-refresh", what="company-list refresh"
            )
        except JobAlreadyRunning as e:  # quiet: refused before any read; exit 75 tells the caller
            print(f"company-list: REFUSED — {e}; nothing written (exit {EXIT_ALREADY_RUNNING})")
            return EXIT_ALREADY_RUNNING
        holder = lock.call_of_record_holder()
        if holder is not None:
            lock.release()
            print(
                f"company-list: REFUSED — a pass holds the call-of-record lock ({holder}); the refresh "
                f"yields to it, nothing written (exit {EXIT_ALREADY_RUNNING})"
            )
            return EXIT_ALREADY_RUNNING
    try:
        return _refresh(
            live=live,
            apply=apply,
            tenant_id=tenant_id,
            run_kind=run_kind,
            started=started,
            runs_dir=runs_dir,
            cache_dir=cache_dir,
            fund_cache_dir=fund_cache_dir,
            now=now,
            fetch=fetch,
            fund_refresh=fund_refresh,
        )
    finally:
        if lock is not None:
            lock.release()


def refresh_problems(doc: dict[str, Any]) -> list[str]:
    """What an applied refresh could not do after it wrote the company list, in plain words for Admin's
    line: keep SEC's file for the nightly rename check, or refresh the fund list."""
    out = []
    for key, done, words in (
        (
            "file_cache",
            "stored",
            "SEC's file was not kept, so the nightly rename check reads the older copy",
        ),
        ("funds", "refreshed", "the fund list was NOT refreshed"),
    ):
        block = doc.get(key)
        if isinstance(block, dict) and block.get(done) is False:
            why = " ".join(str(block.get("error") or "no reason recorded").split())[:200]
            out.append(f"{words} ({why})")
    return out


def _refresh(
    *,
    live: bool,
    apply: bool,
    tenant_id: UUID,
    run_kind: str,
    started: datetime,
    runs_dir: Path,
    cache_dir: Path | None,
    fund_cache_dir: Path | None,
    now: Callable[[], datetime],
    fetch: Callable[[], dict] | None,
    fund_refresh: Callable[[], int] | None,
) -> int:
    doc: dict[str, Any] = {
        "kind": PASS_KIND,
        "mode": MODE_APPLY,
        "run_kind": run_kind,
        "tenant_id": str(tenant_id),
        "started_at": started.isoformat(),
    }

    def failed(msg: str) -> int:
        print(f"COMPANY LIST REFRESH FAILED — {msg}")
        if apply:
            when = _market_date(started)
            doc.update(
                status=_STATUS_FAILED,
                finished_at=now().isoformat(),
                error=msg,
                attention=True,
                admin_line=f"Company list · refresh FAILED {when:%b} {when.day} — {msg}",
            )
            _write_artifact(doc, runs_dir)
        return 1

    # 1. SEC's file: the CURRENT one (--live), else the cached copy
    try:
        if live:
            raw = (fetch or sec_tickers.fetch_raw)()
            file_at = now()
        else:
            raw = sec_tickers.read_cached_raw(cache_dir)
            file_at = sec_tickers.cached_at(cache_dir)
        rows = sec_tickers.quadruples(raw)
    except CacheMiss:  # quiet: failed() records the run as failed
        return failed("no cached copy of SEC's company_tickers_exchange.json — run with --live")
    except Exception as e:  # noqa: BLE001  # quiet: failed() records the run as failed
        return failed(f"reading SEC's company file: {type(e).__name__}: {e}")
    doc["source"] = {
        "live": live,
        "file_at": file_at.isoformat() if file_at else None,
        "rows": len(rows),
    }
    print(
        f"company-list: SEC's company_tickers_exchange.json — {'fetched now' if live else 'the cached copy'}"
        + (f" ({file_at:%Y-%m-%d %H:%M} UTC)" if file_at else "")
        + f", {len(rows):,} rows; {'APPLY' if apply else 'DRY RUN'} for tenant {tenant_id}"
    )

    # 2. the plan (read-only), then — with --apply — the write, in ONE transaction
    conn = connect()
    try:
        if not apply:
            conn.read_only = True  # structurally a look: the dry run cannot write a row
        try:
            plan = master_refresh.plan_refresh(conn, rows, tenant_id=tenant_id)
        except Exception as e:  # noqa: BLE001  # quiet: failed() records the run as failed
            conn.rollback()
            return failed(f"planning: {type(e).__name__}: {e}")
        for line in plan.report_lines():
            print(line)
        if not apply:
            conn.rollback()
            print(
                "company-list: DRY RUN — nothing written (re-run with --apply to write this plan)"
            )
            return 0
        try:
            written = master_refresh.apply_plan(conn, plan)
            conn.commit()
        except Exception as e:  # noqa: BLE001  # quiet: failed() records the run as failed
            conn.rollback()
            return failed(f"applying (rolled back, nothing written): {type(e).__name__}: {e}")
    finally:
        conn.close()

    # 3. cache the file the master was refreshed FROM (the cached map the nightly's rename guard reads), then
    #    the fund list — each fail-open: the master write above already landed
    if live:
        try:
            sec_tickers.store_raw(raw, cache_dir)
        except Exception as e:  # noqa: BLE001  # quiet: on the run file, which Admin's line reads
            doc["file_cache"] = {"stored": False, "error": f"{type(e).__name__}: {e}"}
            print(
                f"company-list: could not cache SEC's file ({type(e).__name__}: {e}) (continuing)"
            )
        try:
            n = (fund_refresh or (lambda: fund_tickers.refresh(cache_dir=fund_cache_dir)))()
            doc["funds"] = {"refreshed": True, "rows": n}
        except Exception as e:  # noqa: BLE001  # quiet: on the run file, which Admin's line reads
            doc["funds"] = {"refreshed": False, "error": f"{type(e).__name__}: {e}"}
            print(f"company-list: the fund list was NOT refreshed ({type(e).__name__}: {e})")
    when = _market_date(started)
    line = plan.admin_line(when)
    planned = plan.to_json()
    # each conflict's first_seen / refreshes_seen, carried from the previous FINISHED run (read before this
    # run's artifact is written): the Admin list says how long a conflict has stood
    planned["conflicts"] = carry_conflicts(
        planned["conflicts"], latest_finished_master_run(runs_dir=runs_dir), when
    )
    doc.update(
        status=_STATUS_FINISHED,
        finished_at=now().isoformat(),
        counts=plan.counts(),
        written=written,
        plan=planned,
        admin_line=line,
        attention=bool(plan.conflicts),
    )
    path = _write_artifact(doc, runs_dir)
    if plan.conflicts:
        print(
            f"COMPANY LIST — {len(plan.conflicts)} CONFLICT(S) NOT APPLIED (another company holds the "
            "ticker); listed above and on Admin > Prices & splits > Company list conflicts"
        )
    print(f"company-list: {line}" + (f" · {path}" if path else ""))
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        description="Refresh the security master from SEC's company list (dry-run by default)."
    )
    p.add_argument(
        "--live",
        action="store_true",
        help="fetch SEC's CURRENT company_tickers_exchange.json (needs ALPHADECK_USER_AGENT); else the "
        "cached copy",
    )
    p.add_argument(
        "--apply",
        action="store_true",
        help="write the plan (one transaction) + a run artifact; without it the run is a dry run",
    )
    p.add_argument(
        "--tenant-id",
        default=None,
        help="target tenant UUID; defaults to the data tenant (the master is DATA)",
    )
    p.add_argument(
        "--run-kind",
        choices=("manual", "cron"),
        default="manual",
        help="stamped on the artifact; the cron sidecar passes cron",
    )
    p.add_argument(
        "--if-stale-days",
        type=float,
        default=None,
        help="run only when an applied refresh exists and is older than this many days (the boot catch-up)",
    )
    a = p.parse_args(argv)
    tenant_id = UUID(a.tenant_id) if a.tenant_id else DATA_TENANT_ID  # the master is DATA
    return run(
        live=a.live,
        apply=a.apply,
        tenant_id=tenant_id,
        run_kind=a.run_kind,
        if_stale_days=a.if_stale_days,
    )


if __name__ == "__main__":
    sys.exit(main())
