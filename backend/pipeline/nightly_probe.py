"""The two read-only probes behind the hosted ``nightly_window`` note (W0/M12, ``agent_tools.window.nightly_state``).

``agent_tools`` may not import ``db`` or ``repositories``, so the probes live here and ``app.main`` hands them to
``mount_hosted``. Both are PROBES, never actions: the lock probe reads ``pg_locks`` and never takes the lock (a
probe that took lock 1 could make a starting nightly pass exit 75; ``run_lock.probe_pass_lock`` does take it and
is not used), and the catch-up probe reads the cron run log through the same guard the sidecar's catch-up uses
(``cron_run_log.already_ran_live``). Either raises on a fault; the caller turns a raise into "unknown", which
reads as a pass in progress (err loud).
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from db.session import connect_request
from domain.settings import get_settings
from domain.trading_days import last_expected_asof, parse_run_at
from pipeline.cron_run_log import already_ran_live
from pipeline.run_lock import LOCK_ID_CALL_OF_RECORD, LOCK_NAMESPACE


def lock_held() -> bool:
    """Is the call-of-record lock (the nightly pass, a backfill) held right now? One ``SELECT EXISTS`` on
    ``pg_locks``; takes nothing. Raises when the database cannot be read (the caller reads that as unknown).
    """
    with connect_request() as conn:
        row = conn.execute(
            """SELECT EXISTS (
                   SELECT 1 FROM pg_locks
                    WHERE locktype = 'advisory' AND granted
                      AND classid = %s AND objid = %s AND objsubid = 2
                      AND database = (SELECT oid FROM pg_database WHERE datname = current_database())
               ) AS held""",
            (LOCK_NAMESPACE, LOCK_ID_CALL_OF_RECORD),
        ).fetchone()
    return bool(row["held"])


def catch_up_owed(now: datetime, *, base_dir: Path | None = None) -> bool:
    """Does the last expected night (``last_expected_asof``) lack a FINISHED live pass that started at or after
    its RUN_AT? That is the sidecar's own catch-up test, so "owed" here means the cron would run it. ``now`` is
    aware; it is read in market time. Raises on an unreadable setting."""
    s = get_settings()
    run_at = parse_run_at(s.cron_run_at)
    tz = ZoneInfo(s.market_tz)
    local = now.astimezone(tz)
    asof = last_expected_asof(local, run_at)
    return not already_ran_live(asof, run_at=run_at, tz=tz, base_dir=base_dir)
