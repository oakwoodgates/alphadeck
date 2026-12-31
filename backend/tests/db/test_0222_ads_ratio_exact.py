"""Migration 0222 — the exact ADS ratio and the date of a ratio change or ADR termination: the two columns exist on
the share fact and on the candidate. DB-backed (the shared ``db`` fixture; skips when Postgres is unreachable).
"""

from __future__ import annotations

_FILE = "0222_ads_ratio_exact.sql"
_TABLES = ("fact_shares_outstanding", "extraction_candidate")
_NEW = ("ads_shares_per_ads", "ads_ratio_changes_on")


def _columns(cur, table: str) -> list[str]:
    cur.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_name = %s ORDER BY ordinal_position",
        (table,),
    )
    return [r["column_name"] for r in cur.fetchall()]


def test_0222_is_applied_to_the_test_database(db):
    with db.cursor() as cur:
        for table in _TABLES:
            cols = _columns(cur, table)
            assert set(_NEW) <= set(cols), table
        cur.execute("SELECT count(*) AS n FROM schema_migrations WHERE filename = %s", (_FILE,))
        assert cur.fetchone()["n"] == 1
    db.rollback()
