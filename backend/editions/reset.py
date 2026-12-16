"""``python -m editions.run reset``: take ONE workspace back to Edition 0, deleting nothing.

The reset appends one ``edition_reset`` row (0242) that starts the workspace's next generation;
every older edition is retired from every read, and the next edition published is Edition 1.
No edition row is updated or deleted and ``calls`` is never touched. Dry run unless ``apply``;
the operator's, after a backup (``docs/EDITIONS.md``)."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import psycopg

from repositories import editions_repo


class ResetRefused(Exception):
    """The reset cannot go ahead (no such tenant, or not a user workspace); nothing was written."""


def run_reset(conn: psycopg.Connection, *, tenant_id: UUID, apply: bool = False) -> dict[str, Any]:
    """Plan, and with ``apply`` write, one workspace's reset. Returns what it would retire (or retired),
    the generation it starts and, with ``apply``, the table counts before and after. The caller holds
    the editions lock; this commits its own write and rolls back otherwise."""
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT kind FROM tenant WHERE id = %s", (tenant_id,))
            row = cur.fetchone()
        if row is None:
            raise ResetRefused(f"no tenant {tenant_id}; nothing was written")
        if row["kind"] != "workspace":
            raise ResetRefused(
                f"tenant {tenant_id} is the {row['kind']} tenant, not a user workspace; nothing was written"
            )
        current = editions_repo.list_editions(conn, tenant_id=tenant_id)
        generation = editions_repo.current_generation(conn, tenant_id=tenant_id)
        summary: dict[str, Any] = {
            "tenant_id": str(tenant_id),
            "generation": generation,
            "retire": [{"number": e.number, "label": e.label, "id": str(e.id)} for e in current],
            "previous_resets": len(editions_repo.resets(conn, tenant_id=tenant_id)),
            "applied": False,
        }
        if not apply or not current:
            conn.rollback()
            return summary
        before = editions_repo.table_counts(conn)
        reset = editions_repo.reset_workspace(
            conn,
            tenant_id=tenant_id,
            detail={"tool": "editions.run reset", "counts_before": before},
        )
        after = editions_repo.table_counts(conn)
        conn.commit()
    except BaseException:
        if conn.info.transaction_status != psycopg.pq.TransactionStatus.IDLE:
            conn.rollback()
        raise
    summary.update(
        applied=reset is not None,
        new_generation=reset.generation if reset else generation,
        at=reset.at.isoformat() if reset else None,
        counts_before=before,
        counts_after=after,
    )
    return summary


def print_reset(s: dict[str, Any]) -> None:
    n = len(s["retire"])
    print(
        f"editions reset · workspace {s['tenant_id']} · generation {s['generation']} · "
        f"{s['previous_resets']} earlier reset{'s' if s['previous_resets'] != 1 else ''}"
    )
    if not n:
        print("  nothing to retire: the workspace already reads Edition 0. Nothing was written.")
        return
    for e in s["retire"]:
        print(f"  retire Edition {e['number']} · {e['label']} · {e['id']}")
    if not s["applied"]:
        print("DRY RUN — nothing written to the database (re-run with --apply to retire them)")
        return
    print(
        f"RESET at {s['at']}: {n} edition{'s' if n != 1 else ''} retired, generation "
        f"{s['new_generation']} begins; the next edition published is Edition 1. Nothing was deleted."
    )
    for k, v in s["counts_before"].items():
        print(f"  {k:15} {v:>7} -> {s['counts_after'][k]:>7}")
