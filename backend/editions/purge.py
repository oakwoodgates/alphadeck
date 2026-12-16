"""``python -m editions.run purge``: delete ONE workspace's retired editions, the store's one delete.

Deletes the editions a reset retired (generation below the current one) with their child rows. Never a
current edition (the 0243 ``purge_only`` trigger), another workspace or ``calls``; appends one
``edition_purge`` row. Dry run unless ``apply`` with ``confirm`` naming the workspace; the operator's,
after a backup (``docs/EDITIONS.md``; invariant 12)."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import psycopg
from psycopg.types.json import Json

from repositories import editions_repo

# the child tables a purged edition's rows cascade from (0063, 0064, 0065), in report order
CHILD_TABLES = (
    "edition_event",
    "edition_entry",
    "edition_call",
    "edition_outcome",
    "edition_cause",
)


class PurgeRefused(Exception):
    """The purge cannot go ahead; nothing was written."""


def _counts(conn: psycopg.Connection) -> dict[str, int]:
    out = editions_repo.table_counts(conn)
    with conn.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM edition_purge")
        out["edition_purge"] = int(cur.fetchone()["n"])
    return out


def _plan(conn: psycopg.Connection, tenant_id: UUID, generation: int) -> dict[str, Any]:
    """The retired editions of the workspace and the rows each table would lose."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT e.id, e.generation, e.number, e.label, "
            "(SELECT count(*) FROM edition_call c WHERE c.edition_id = e.id) AS pages "
            "FROM edition e WHERE e.tenant_id = %s AND e.generation < %s "
            "ORDER BY e.generation, e.number",
            (tenant_id, generation),
        )
        eds = [
            {
                "id": str(r["id"]),
                "generation": r["generation"],
                "number": r["number"],
                "label": r["label"],
                "pages": int(r["pages"]),
            }
            for r in cur.fetchall()
        ]
        ids = [UUID(e["id"]) for e in eds]
        rows = {"edition": len(eds)}
        for t in CHILD_TABLES:
            cur.execute(
                f"SELECT count(*) AS n FROM {t} WHERE edition_id = ANY(%s)",  # noqa: S608 - fixed names
                (ids,),
            )
            rows[t] = int(cur.fetchone()["n"])
        # a current edition whose parent is retired would block the delete: refuse rather than break it
        cur.execute(
            "SELECT number FROM edition WHERE tenant_id = %s AND generation >= %s "
            "AND parent_id = ANY(%s) ORDER BY number",
            (tenant_id, generation, ids),
        )
        anchored = [r["number"] for r in cur.fetchall()]
    return {"purge": eds, "ids": ids, "rows": rows, "anchored": anchored}


def run_purge(
    conn: psycopg.Connection,
    *,
    tenant_id: UUID,
    apply: bool = False,
    confirm: UUID | None = None,
) -> dict[str, Any]:
    """Plan, and with ``apply`` and ``confirm == tenant_id`` write, one workspace's purge: the editions,
    rows per table and, on a write, counts before and after. ``PurgeRefused`` (nothing written): not a
    workspace, no confirmation, or a current edition parented on a retired one. The caller holds the
    editions lock; this commits its write and rolls back otherwise."""
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT kind FROM tenant WHERE id = %s", (tenant_id,))
            row = cur.fetchone()
        if row is None:
            raise PurgeRefused(f"no tenant {tenant_id}; nothing was written")
        if row["kind"] != "workspace":
            raise PurgeRefused(
                f"tenant {tenant_id} is the {row['kind']} tenant, not a user workspace; nothing was written"
            )
        if apply and confirm != tenant_id:
            raise PurgeRefused(
                "--apply needs --confirm-workspace naming the same workspace; nothing was written"
            )
        if apply:  # serializes with a reset of the same workspace (editions_repo.reset_workspace)
            with conn.cursor() as cur:
                cur.execute("SELECT id FROM tenant WHERE id = %s FOR NO KEY UPDATE", (tenant_id,))
        generation = editions_repo.current_generation(conn, tenant_id=tenant_id)
        plan = _plan(conn, tenant_id, generation)
        summary: dict[str, Any] = {
            "tenant_id": str(tenant_id),
            "generation": generation,
            "purge": plan["purge"],
            "rows": plan["rows"],
            "anchored": plan["anchored"],
            "applied": False,
        }
        if plan["anchored"]:
            raise PurgeRefused(
                f"current edition(s) {plan['anchored']} name a retired edition as parent; nothing was written"
            )
        if not apply or not plan["purge"]:
            conn.rollback()
            return summary
        before = _counts(conn)
        with conn.cursor() as cur:
            cur.execute("SELECT set_config('alphadeck.edition_purge', %s, true)", (str(tenant_id),))
            cur.execute(
                "DELETE FROM edition WHERE tenant_id = %s AND generation < %s AND id = ANY(%s)",
                (tenant_id, generation, plan["ids"]),
            )
            deleted = cur.rowcount
            cur.execute("SELECT set_config('alphadeck.edition_purge', '', true)")
        after = _counts(conn)
        gone = {t: before[t] - after[t] for t in plan["rows"]}
        if deleted != len(plan["ids"]) or gone != plan["rows"] or after["calls"] != before["calls"]:
            raise RuntimeError(f"purge deleted {gone}, planned {plan['rows']}; rolled back")
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO edition_purge (tenant_id, generation, detail) VALUES (%s, %s, %s) "
                "RETURNING at",
                (
                    tenant_id,
                    generation,
                    Json(
                        {
                            "tool": "editions.run purge",
                            "editions": plan["purge"],
                            "rows": plan["rows"],
                            "counts_before": before,
                            "counts_after": after,
                        }
                    ),
                ),
            )
            at = cur.fetchone()["at"]
        after = _counts(conn)
        conn.commit()
    except BaseException:
        if conn.info.transaction_status != psycopg.pq.TransactionStatus.IDLE:
            conn.rollback()
        raise
    summary.update(applied=True, at=at.isoformat(), counts_before=before, counts_after=after)
    return summary


def print_purge(s: dict[str, Any]) -> None:
    n = len(s["purge"])
    print(
        f"editions purge · workspace {s['tenant_id']} · current generation {s['generation']} "
        f"(kept) · {n} retired edition{'s' if n != 1 else ''}"
    )
    if not n:
        print("  nothing to purge: the workspace holds no retired edition. Nothing was written.")
        return
    for e in s["purge"]:
        print(
            f"  purge generation {e['generation']} Edition {e['number']} · {e['label']} · "
            f"{e['pages']} page{'s' if e['pages'] != 1 else ''} · {e['id']}"
        )
    for t, v in s["rows"].items():
        print(f"  {t:15} {v:>7} row{'s' if v != 1 else ''} to delete")
    if not s["applied"]:
        print(
            "DRY RUN — nothing written to the database (after a backup, re-run with --apply "
            "--confirm-workspace <the same id> to delete them)"
        )
        return
    print(
        f"PURGED at {s['at']}: {n} retired edition{'s' if n != 1 else ''} deleted with their rows; "
        "one edition_purge row records it. Current editions and calls untouched."
    )
    for k, v in s["counts_before"].items():
        print(f"  {k:15} {v:>7} -> {s['counts_after'][k]:>7}")
