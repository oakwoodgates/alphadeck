"""Migration 0245: ``price_bar_vendor_read``, Yahoo's answers kept beside a protected Massive.com bar."""

from __future__ import annotations

import uuid
from datetime import date, datetime, timezone

import psycopg
import pytest

from db.migrate import MIGRATIONS_DIR
from domain.scopes import DATA_TENANT_ID

_SQL = (MIGRATIONS_DIR / "0245_price_bar_vendor_read.sql").read_text(encoding="utf-8")
AT = datetime(2026, 12, 17, 3, 31, tzinfo=timezone.utc)


def _row(cur, close="10") -> uuid.UUID:
    sid = uuid.uuid4()
    cur.execute(
        "INSERT INTO security_master (id, tenant_id, ticker, valid_from) VALUES (%s, %s, 'ZQVR', %s)",
        (sid, DATA_TENANT_ID, date(2025, 1, 1)),
    )
    _read(cur, sid, close)
    return sid


def _read(cur, sid, close="10", massive="11"):
    cur.execute(
        "INSERT INTO price_bar_vendor_read (tenant_id, security_id, d, close, massive_close, recorded_at) "
        "VALUES (%s, %s, %s, %s, %s, %s)",
        (DATA_TENANT_ID, sid, date(2026, 12, 16), close, massive, AT),
    )


def _count(cur, sid) -> int:
    cur.execute("SELECT count(*) AS n FROM price_bar_vendor_read WHERE security_id = %s", (sid,))
    return cur.fetchone()["n"]


def test_a_blank_is_stored_a_rerun_keeps_it_and_the_master_delete_cascades(db):
    try:
        with db.cursor() as cur:
            sid = _row(cur, close=None)
            cur.execute(_SQL)
            assert _count(cur, sid) == 1
            cur.execute("DELETE FROM security_master WHERE id = %s", (sid,))
            assert _count(cur, sid) == 0
    finally:
        db.rollback()


@pytest.mark.parametrize("bad", ["update", "same_stamp", "no_massive_close"])
def test_a_row_is_never_updated_and_each_names_the_close_it_was_read_against(db, bad):
    error = {
        "update": psycopg.errors.RaiseException,
        "same_stamp": psycopg.errors.UniqueViolation,
        "no_massive_close": psycopg.errors.NotNullViolation,
    }[bad]
    try:
        with db.cursor() as cur:
            sid = _row(cur)
            with pytest.raises(error):
                if bad == "update":
                    cur.execute(
                        "UPDATE price_bar_vendor_read SET close = 1 WHERE security_id = %s", (sid,)
                    )
                else:
                    _read(cur, sid, massive="11" if bad == "same_stamp" else None)
    finally:
        db.rollback()
