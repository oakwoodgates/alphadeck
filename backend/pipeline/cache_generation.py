"""The hard generation of an in-process cache: the two events that can rewrite any company's data.

They are the newest cron run artifact's identity (a pass's start and its finish both move it) and
the newest ``data_repair`` journal row. A cache keyed on per-company change stamps clears everything
when either moves. Read only: the run artifacts and one aggregate over ``data_repair``; no clock.
"""

from __future__ import annotations

from typing import Any

import psycopg

from pipeline.cron_run_log import list_run_logs


def latest_run_identity() -> tuple[Any, ...] | None:
    """The newest cron run artifact's identity (``list_run_logs`` reads newest-first); ``None`` when no run
    has been recorded. ``status`` and ``finished_at`` ride along so a pass's start AND its finish each move
    the token (a value computed mid-pass must not outlive the pass)."""
    logs = list_run_logs(limit=1)
    if not logs:
        return None
    doc = logs[0]
    return (doc.get("started_at"), doc.get("status"), doc.get("finished_at"))


def latest_repair(conn: psycopg.Connection) -> tuple[Any, int]:
    """``(max(seq), count(*))`` over the ``data_repair`` journal: every repair CLI's ``--apply`` / ``--revoke``
    appends one row, and a repair can rewrite any company's stored data, so a new row clears everything.
    """
    with conn.cursor() as cur:
        cur.execute("SELECT max(seq) AS m, count(*) AS n FROM data_repair")
        row = cur.fetchone()
    return (row["m"], int(row["n"])) if row else (None, 0)


__all__ = ["latest_repair", "latest_run_identity"]
