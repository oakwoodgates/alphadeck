"""The per-company change log (``security_change``): "this company's stored data changed".

The dashboards' cache reads it to drop exactly the changed company's pieces. The company write
lock's release stamps a company; every writer that changes a company's stored data outside that lock
calls ``mark_changed`` in the same transaction, or dashboards serve that company stale. Append-only,
bounded by ``prune``; bookkeeping, never a history gate. ``stamp_fingerprint`` is ``(max(seq),
sum(seq), count)``: never compare ``seq > last_seen``, because transactions can commit out of
sequence order."""

from __future__ import annotations

import argparse
from collections.abc import Iterable
from uuid import UUID

import psycopg

# One statement: the master's own tenant id rides onto the row (DATA scope, domain/scopes.py), and a company
# not in the master stamps nothing. A plain INSERT: it takes no lock another stamp could hold.
_MARK_SQL = """
INSERT INTO security_change (tenant_id, security_id)
SELECT sm.tenant_id, sm.id
  FROM security_master sm
 WHERE sm.id = ANY(%s)
"""

DEFAULT_PRUNE_HOURS = 24


def mark_changed(conn: psycopg.Connection, security_ids: Iterable[UUID | None]) -> int:
    """Append one change row for each company in ``security_ids``. Runs in the CALLER's transaction and never
    commits. Duplicates and ``None`` are ignored; an empty input is a no-op (no statement runs). Returns how
    many companies were stamped (an id not in the master stamps nothing)."""
    ids = sorted({i for i in security_ids if i is not None})
    if not ids:
        return 0
    with conn.cursor() as cur:
        cur.execute(_MARK_SQL, (ids,))
        return cur.rowcount


def stamp_fingerprint(conn: psycopg.Connection) -> tuple[int, int, int]:
    """``(max(seq), sum(seq), count(*))`` over the log, in ONE aggregate read (the cache reads it on every
    lookup). The sum is numeric, so it cannot overflow."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT coalesce(max(seq), 0) AS mx, coalesce(sum(seq), 0)::numeric AS total, "
            "count(*) AS n FROM security_change"
        )
        row = cur.fetchone()
    if row is None:
        return (0, 0, 0)
    vals = list(row.values()) if isinstance(row, dict) else list(row)
    return (int(vals[0]), int(vals[1]), int(vals[2]))


def stamp_map(conn: psycopg.Connection) -> dict[UUID, int]:
    """``{security_id: its newest seq}`` over the log (read only when the fingerprint moved)."""
    with conn.cursor() as cur:
        cur.execute("SELECT security_id, max(seq) AS seq FROM security_change GROUP BY security_id")
        rows = cur.fetchall()
    out: dict[UUID, int] = {}
    for r in rows:
        sid, seq = (r["security_id"], r["seq"]) if isinstance(r, dict) else (r[0], r[1])
        out[sid] = int(seq)
    return out


def prune(conn: psycopg.Connection, older_than_hours: float = DEFAULT_PRUNE_HOURS) -> int:
    """Delete the log rows older than ``older_than_hours`` in the caller's transaction; returns how
    many. Run right after a nightly pass, whose artifacts clear every cache instance, so a row that
    old is needed by no surviving cache state; a cache synced before the prune reads the lowered
    fingerprint as a move."""
    if older_than_hours < 0:
        raise ValueError("older_than_hours cannot be negative")
    with conn.cursor() as cur:
        cur.execute(
            "DELETE FROM security_change WHERE changed_at < now() - make_interval(secs => %s)",
            (float(older_than_hours) * 3600,),
        )
        return cur.rowcount


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        description="The dashboards' per-company change log (security_change): prune old rows."
    )
    p.add_argument("--prune", action="store_true", help="delete rows older than the cut")
    p.add_argument("--older-than-hours", type=float, default=DEFAULT_PRUNE_HOURS)
    args = p.parse_args(argv)
    if not args.prune:
        p.error("nothing to do: pass --prune")
    from db.session import connect

    conn = connect()
    try:
        n = prune(conn, args.older_than_hours)
        conn.commit()
    finally:
        conn.close()
    print(f"change log: pruned {n} row(s) older than {args.older_than_hours:g} h")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
