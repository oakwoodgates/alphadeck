"""THE HARD GENERATION of an in-process cache: the two events that can rewrite any company's stored data at once.

- the newest cron run artifact's identity (``started_at`` / ``status`` / ``finished_at``, so a pass both starting
  and finishing moves it): a nightly pass;
- the newest ``data_repair`` journal row (every repair CLI's ``--apply`` / ``--revoke`` appends one).

A cache keyed on per-company change stamps (``db.change_stamp``) clears everything when either moves. Shared by
the dashboards' cache (``dashboards.cache``, docs/DASHBOARDS.md rule 7) and the steward queue's market caps
(``platform_values.cap_cache``); it lives here because ``dashboards`` is a leaf package nothing else imports.

Read only: the run artifacts (a file read) and one aggregate over ``data_repair``. There is no clock in it.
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
