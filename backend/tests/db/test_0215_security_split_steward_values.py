"""Migration 0215 — the split list's steward-cited values.

``value_source`` admits ``steward``, the two nullable columns (``cited_url``, ``tape_override``) exist, and the
steward check refuses a steward row with no cited URL while a system row (both NULL) is unchanged. Every write is
rolled back. DB-backed (the shared ``db`` fixture; skips when Postgres is unreachable).
"""

from __future__ import annotations

import uuid
from datetime import date

import psycopg
import pytest

from domain.scopes import DATA_TENANT_ID

_FILE = "0215_security_split_steward_values.sql"
KEY = date(2026, 10, 21)


def _security(cur) -> uuid.UUID:
    sid = uuid.uuid4()
    cur.execute(
        "INSERT INTO security_master (id, tenant_id, ticker, valid_from) VALUES (%s, %s, %s, %s)",
        (sid, DATA_TENANT_ID, "POM", date(2025, 1, 1)),
    )
    return sid


def _split(cur, sid: uuid.UUID, **over) -> None:
    row = {
        "tenant_id": DATA_TENANT_ID,
        "security_id": sid,
        "key_date": KEY,
        "effective_date": KEY,
        "ratio_from": 10,
        "ratio_to": 3,
        "status": "confirmed",
        "confirmed_via": "operator",
        "value_source": "sec",
        "action": "confirm",
        "author": "operator",
        "valid_from": KEY,
        **over,
    }
    cols = ", ".join(row)
    marks = ", ".join(["%s"] * len(row))
    cur.execute(f"INSERT INTO security_split ({cols}) VALUES ({marks})", tuple(row.values()))


def _constraints(cur) -> dict[str, str]:
    cur.execute(
        "SELECT conname, pg_get_constraintdef(oid) AS def FROM pg_constraint "
        "WHERE conrelid = 'security_split'::regclass AND contype = 'c'"
    )
    return {r["conname"]: r["def"] for r in cur.fetchall()}


def test_0215_is_applied_to_the_test_database(db):
    with db.cursor() as cur:
        cur.execute(
            "SELECT column_name, data_type, is_nullable FROM information_schema.columns "
            "WHERE table_schema = current_schema() AND table_name = 'security_split' "
            "AND column_name IN ('cited_url', 'tape_override') ORDER BY column_name"
        )
        assert cur.fetchall() == [
            {"column_name": "cited_url", "data_type": "text", "is_nullable": "YES"},
            {"column_name": "tape_override", "data_type": "boolean", "is_nullable": "YES"},
        ]
        checks = _constraints(cur)
        assert "'steward'" in checks["security_split_value_source_check"]
        assert "cited_url IS NOT NULL" in checks["security_split_steward_cites"]
        cur.execute("SELECT count(*) AS n FROM schema_migrations WHERE filename = %s", (_FILE,))
        assert cur.fetchone()["n"] == 1


@pytest.mark.parametrize(
    "over,allowed",
    [
        (
            {
                "value_source": "steward",
                "cited_url": "https://example.test/6-k",
                "tape_override": False,
            },
            True,
        ),
        (
            {
                "value_source": "steward",
                "cited_url": "https://example.test/6-k",
                "tape_override": True,
            },
            True,
        ),
        ({"value_source": "steward"}, False),  # a steward's values always cite a document
        ({"value_source": "sec"}, True),  # a system / one-source row: both columns NULL, as before
        ({"value_source": "both", "status": "needs_review", "confirmed_via": None}, True),
        ({"value_source": "tape"}, False),
    ],
)
def test_0215_checks_keep_a_steward_row_to_a_cited_document(db, over, allowed):
    try:
        with db.cursor() as cur:
            sid = _security(cur)
            if allowed:
                _split(cur, sid, **over)
            else:
                with pytest.raises(psycopg.errors.CheckViolation):
                    _split(cur, sid, **over)
    finally:
        db.rollback()
