"""Re-point basket members from a non-primary CIK sibling to the canonical instrument.

Each placed member is mapped through ``master.canonicalize_ids`` and ``basket_member`` is updated in
place. Idempotent. When a basket already holds the canonical row, the sibling is skipped with a
printed line: merging two visible rows is the operator's prune. Facts under the old sibling id stay.

    python -m pipeline.repoint_canonical            # report + apply
    python -m pipeline.repoint_canonical --dry-run  # report only
"""

from __future__ import annotations

import argparse

from db.session import connect
from domain.scopes import WORKSPACE_ANY
from repositories import thesis_repo
from securities import master


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(
        description="Re-point basket members to canonical-primary siblings."
    )
    p.add_argument("--dry-run", action="store_true", help="report what would change; write nothing")
    a = p.parse_args(argv)

    conn = connect()
    repointed = skipped = 0
    try:
        for t in thesis_repo.list_all(conn, workspace=WORKSPACE_ANY):
            ids = [m.security_id for m in t.basket if m.security_id]
            canon = master.canonicalize_ids(conn, ids, tenant_id=t.tenant_id)
            if not canon:
                continue  # quiet: every member is already the canonical row
            held = set(ids)
            for m in t.basket:
                hit = canon.get(m.security_id) if m.security_id else None
                if hit is None:
                    continue  # quiet: this member is already canonical, or has no company yet
                primary_id, primary_ticker = hit
                if primary_id in held:
                    # both siblings are in this basket (the pre-fix duplicate bug) — the operator prunes,
                    # a script never merges two visible rows silently
                    print(
                        f"SKIP  {t.name!r}: {m.ticker} -> {primary_ticker} — the canonical row is already "
                        "a member (duplicate pair; prune by hand)"
                    )
                    skipped += 1
                    continue
                print(f"REPOINT  {t.name!r}: {m.ticker} -> {primary_ticker} ({primary_id})")
                repointed += 1
                if not a.dry_run:
                    with conn.cursor() as cur:
                        cur.execute(
                            "UPDATE basket_member SET security_id = %s, ticker = %s "
                            "WHERE thesis_id = %s AND security_id = %s",
                            (primary_id, primary_ticker, t.id, m.security_id),
                        )
        if not a.dry_run:
            conn.commit()
        print(
            f"{'DRY RUN — ' if a.dry_run else ''}{repointed} member(s) re-pointed, "
            f"{skipped} duplicate pair(s) skipped"
        )
    finally:
        conn.close()


if __name__ == "__main__":
    main()
