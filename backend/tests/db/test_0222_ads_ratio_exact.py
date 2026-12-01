"""Migration 0222 — the exact ADS ratio and the date of a ratio change or ADR termination (steward platform plan W4).

ADDITIVE: every existing row must read the same before and after. On the migrated test database the two columns
exist on both tables. Then (the 0215 / 0219 precedent: the runner applies each file once, so the test re-executes
the FILE's SQL) over the pre-0222 shape rebuilt inside the test's transaction: stored share facts and candidates are
COUNTED and checksummed over their old columns, and their ratio as ``domain.ads.ratio_of`` reads it is compared, before
and after the file and after a second run. Everything is rolled back (DDL is transactional). DB-backed.
"""

from __future__ import annotations

import uuid
from datetime import date

from db.migrate import MIGRATIONS_DIR
from domain import ads
from domain.scopes import DATA_TENANT_ID

_FILE = "0222_ads_ratio_exact.sql"
_SQL = (MIGRATIONS_DIR / _FILE).read_text(encoding="utf-8")
_TABLES = ("fact_shares_outstanding", "extraction_candidate")
_NEW = ("ads_shares_per_ads", "ads_ratio_changes_on")


def _columns(cur, table: str) -> list[str]:
    cur.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_name = %s ORDER BY ordinal_position",
        (table,),
    )
    return [r["column_name"] for r in cur.fetchall()]


def _checksum(cur, table: str, cols: list[str]) -> str:
    row = "(" + ", ".join(f"t.{c}::text" for c in cols) + ")::text"
    cur.execute(
        f"SELECT count(*)::text || md5(coalesce(string_agg({row}, '|' ORDER BY t.id), '')) AS h FROM {table} t"
    )
    return cur.fetchone()["h"]


def _ratios(cur) -> dict[str, tuple]:
    cur.execute("SELECT * FROM fact_shares_outstanding ORDER BY id")
    return {str(r["id"]): (r["ads_ratio_status"], ads.ratio_of(r)) for r in cur.fetchall()}


def test_0222_is_applied_to_the_test_database(db):
    with db.cursor() as cur:
        for table in _TABLES:
            cols = _columns(cur, table)
            assert set(_NEW) <= set(cols), table
        cur.execute("SELECT count(*) AS n FROM schema_migrations WHERE filename = %s", (_FILE,))
        assert cur.fetchone()["n"] == 1
    db.rollback()


def test_0222_over_the_old_shape_keeps_every_row_and_value_and_reruns_as_a_no_op(db):
    try:
        with db.cursor() as cur:
            for table in _TABLES:
                for c in _NEW:
                    cur.execute(f"ALTER TABLE {table} DROP COLUMN {c}")
            sid = uuid.uuid4()
            cur.execute(
                "INSERT INTO security_master (id, tenant_id, ticker, valid_from) VALUES (%s, %s, %s, %s)",
                (sid, DATA_TENANT_ID, "W4X", date(2020, 1, 1)),
            )
            for i, (ratio, status) in enumerate(((5, "known"), (None, "unread"), (None, None))):
                cur.execute(
                    "INSERT INTO fact_shares_outstanding (tenant_id, security_id, shares, source, source_ref, "
                    "valid_from, ads_ratio, ads_ratio_status) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                    (
                        DATA_TENANT_ID,
                        sid,
                        1_000_000 + i,
                        "annual-cover",
                        f"https://www.sec.gov/w4/{i}",
                        date(2025, 12, 31),
                        ratio,
                        status,
                    ),
                )
            cur.execute(
                "INSERT INTO extraction_candidate (tenant_id, security_id, fact_type, outcome, source_ref, "
                "event_date, shares, ads_ratio, ads_ratio_status) VALUES (%s, %s, 'shares_outstanding', 'flag', "
                "%s, %s, %s, %s, %s)",
                (
                    DATA_TENANT_ID,
                    sid,
                    "https://www.sec.gov/w4/c",
                    date(2025, 12, 31),
                    2_000_000,
                    16,
                    "known",
                ),
            )
            old_cols = {t: _columns(cur, t) for t in _TABLES}
            held = {t: _checksum(cur, t, old_cols[t]) for t in _TABLES}
            cur.execute("SELECT * FROM fact_shares_outstanding ORDER BY id")
            before = {
                str(r["id"]): (r["ads_ratio_status"], ads.ratio_of(r)) for r in cur.fetchall()
            }
            assert len(before) >= 3

            cur.execute(_SQL)
            for t in _TABLES:
                assert _checksum(cur, t, old_cols[t]) == held[t], t  # every row, every old value
                cur.execute(
                    f"SELECT count(*) AS n FROM {t} WHERE ads_shares_per_ads IS NOT NULL "
                    "OR ads_ratio_changes_on IS NOT NULL"
                )
                assert cur.fetchone()["n"] == 0, t  # nothing backfilled
            assert _ratios(cur) == before  # the ratio every reader takes is the one it took

            cur.execute(_SQL)  # a second run: the runner never makes one, and it changes nothing
            for t in _TABLES:
                assert _checksum(cur, t, old_cols[t]) == held[t], t
                assert set(_NEW) <= set(_columns(cur, t))
    finally:
        db.rollback()
