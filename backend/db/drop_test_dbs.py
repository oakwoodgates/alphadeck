"""Opt-in cleanup for per-worktree test DBs: drop every IDLE database the test hook derives.

Operator-run only (``python -m db.drop_test_dbs``). It works on the tests' own server; ``--prod-server`` works on
the server ``DATABASE_URL`` names instead (prod's when unset), and exists only to clear the test databases that
worktrees made there before the tests had a server of their own. A database in use is logged and skipped, never
force-terminated. It may drop only the exact form ``db.testdb.resolve_test_db_name`` derives
(``is_derived_test_db``: ``alphadeck_test_`` + 8 hex characters, an optional ``_gw<N>`` suffix),
checked again on the line that drops; any other name with the prefix is listed and left alone.
Importing it opens no connection."""

from __future__ import annotations

import argparse
import logging
import re
import sys

import psycopg
from psycopg import sql
from psycopg.rows import dict_row

from db.session import database_url, host_and_db
from db.testdb import TEST_DB_PREFIX, TEST_SERVER_URL, _with_dbname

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


def _maintenance_url(prod_server: bool) -> str:
    """Where the drops are sent from. The environment picks the server only under ``--prod-server``."""
    return _with_dbname(database_url(), "postgres") if prod_server else TEST_SERVER_URL


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Drop every idle per-worktree test database (alphadeck_test_<8 hex>[_gw<N>]), "
        "live worktrees' included."
    )
    parser.add_argument("--dry-run", action="store_true", help="list the DBs without dropping them")
    parser.add_argument(
        "--prod-server",
        action="store_true",
        help="OPERATOR ONLY: clear the old test databases on the server DATABASE_URL names (prod's when unset), "
        "not on the tests' own server",
    )
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(message)s")
    maint = _maintenance_url(args.prod_server)
    log.info("server: %s", host_and_db(maint))
    # DROP DATABASE can't run in a transaction -> autocommit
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
                continue  # quiet: a dry run; the line above names the database
            try:
                _drop(conn, name)
                log.info("dropped %s", name)
            except psycopg.errors.ObjectInUse:  # never force-terminate a peer worktree's sessions
                log.info(
                    "skipped %s (in use by another session)", name
                )  # quiet: named to the operator here
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
