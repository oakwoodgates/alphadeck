"""``db_now``: the database's current instant, so one clock stamps and bounds a bitemporal read.

Every bitemporal read gates on ``recorded_at <= known_at``, and ``recorded_at`` is stamped by the
database's ``now()``; a ``known_at`` from the app host's clock compares two clocks, and a fact
recorded while the host lagged would be invisible to a read taken right after.
``clock_timestamp()``, not ``now()``, because ``now()`` is the transaction's start. It does not
commit or roll back; the caller owns the transaction."""

from __future__ import annotations

from datetime import datetime

import psycopg


def db_now(conn: psycopg.Connection) -> datetime:
    """The database's current instant — the clock that STAMPS ``recorded_at``. See the module docstring."""
    with conn.cursor() as cur:
        cur.execute("SELECT clock_timestamp() AS t")
        return cur.fetchone()["t"]
