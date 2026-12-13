"""Opt-in cleanup for per-worktree test DBs: drop every IDLE database the test hook derives.

It does not know which worktrees are live: it drops the test database of a deleted worktree AND of a live one
that is not running tests right now (a live worktree's is created again on its next run). NEVER automatic:
dropping is a deliberate, operator-run maintenance step (``python -m db.drop_test_dbs``, a sibling of
``db.migrate``; the ``prune-stale`` skill). A DB currently in use is logged and SKIPPED — this never
force-terminates a peer worktree's sessions.

WHAT IT MAY DROP is the exact form ``db.testdb.resolve_test_db_name`` derives, and nothing else:
``alphadeck_test_`` + 8 hex characters, with an optional ``_gw<N>`` worker suffix (``is_derived_test_db``).
A prefix match is not enough: an old fork named ``testbed`` owns a REAL database ``alphadeck_testbed``. Any
other name that starts with the prefix (the bare legacy ``alphadeck_test``, a hand-pinned
``ALPHADECK_TEST_DB`` name such as ``alphadeck_test_<word>``, a fork's) is listed as left alone and is the
operator's call. Prod's ``alphadeck`` on 5544 cannot fit the form, and ``_drop`` checks the form again on the
one line that drops. Importing this module has no side effects and opens no connection.
"""

from __future__ import annotations

import argparse
import logging
import re
import sys

import psycopg
from psycopg import sql
from psycopg.rows import dict_row

from db.session import database_url
from db.testdb import TEST_DB_PREFIX, _with_dbname

log = logging.getLogger("alphadeck.testdb")

# what ``resolve_test_db_name`` derives: the prefix, 8 hex of the worktree root's sha1, an xdist worker suffix
_DERIVED = re.compile(re.escape(TEST_DB_PREFIX) + r"_[0-9a-f]{8}(_gw[0-9]+)?")


def is_derived_test_db(name: str) -> bool:
    """True only for a name of the derived form. Pure."""
    return _DERIVED.fullmatch(name) is not None


def split_names(names: list[str]) -> tuple[list[str], list[str]]:
    """``(droppable, left_alone)``: the derived-form names, and every other name handed in. Pure."""
    drop = [n for n in names if is_derived_test_db(n)]
    return drop, [n for n in names if not is_derived_test_db(n)]


def _list_prefixed_dbs(conn: psycopg.Connection) -> list[str]:
    """Every database whose name starts with the prefix (``starts_with``: no LIKE wildcards). A superset of
    what may be dropped; ``split_names`` decides."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT datname FROM pg_database WHERE starts_with(datname, %s) ORDER BY datname",
            (TEST_DB_PREFIX,),
        )
        return [row["datname"] for row in cur.fetchall()]


def _drop(conn: psycopg.Connection, name: str) -> None:
    """``DROP DATABASE``, refused for any name not of the derived form (the second line of defense)."""
    if not is_derived_test_db(name):
        raise ValueError(f"refusing to drop {name!r}: not a derived test database name")
    conn.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(name)))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Drop every idle per-worktree test database (alphadeck_test_<8 hex>[_gw<N>]), "
        "live worktrees' included."
    )
    parser.add_argument("--dry-run", action="store_true", help="list the DBs without dropping them")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(message)s")
    # CREATE/DROP DATABASE can't run in a txn -> autocommit on the 'postgres' maintenance DB (same creds).
    maint = _with_dbname(database_url(), "postgres")
    with psycopg.connect(maint, autocommit=True, row_factory=dict_row) as conn:
        names, left_alone = split_names(_list_prefixed_dbs(conn))
        for name in left_alone:
            log.info("left alone %s (not a derived test database name; the operator's call)", name)
        if not names:
            log.info("no derived test databases found")
            return 0
        for name in names:
            if args.dry_run:
                log.info("would drop %s", name)
                continue
            try:
                _drop(conn, name)
                log.info("dropped %s", name)
            except psycopg.errors.ObjectInUse:  # never force-terminate a peer worktree's sessions
                log.info("skipped %s (in use by another session)", name)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
