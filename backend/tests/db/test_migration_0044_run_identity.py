"""The provenance columns on ``calls``, read from the live catalog: the run identity of migration 0044
(``config_hash``, ``code_sha``, ``run_kind``) and the default of 0042's ``reconstructed``.

The identity columns are nullable (NULL = the policy that wrote the row is not known) and a CHECK keeps ``run_kind``
to its three values.
"""

from __future__ import annotations

import uuid
from datetime import date

import psycopg
import pytest

from db.session import DEFAULT_TENANT_ID

_ASOF = date(2026, 8, 7)
_IDENTITY_COLUMNS = ("config_hash", "code_sha", "run_kind")


def _thesis(db) -> uuid.UUID:
    tid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO thesis (id, tenant_id, name, narrative) VALUES (%s, %s, %s, %s)",
            (tid, DEFAULT_TENANT_ID, "legacy", "x"),
        )
    return tid


def test_the_columns_are_NULLABLE_per_the_catalog(db):
    """Read from ``information_schema``, not from the file: a NOT NULL here would have made the migration
    fail closed on every legacy row, so the database's own answer is the one that matters."""
    with db.cursor() as cur:
        cur.execute(
            "SELECT column_name, is_nullable, data_type FROM information_schema.columns "
            "WHERE table_name = 'calls' AND column_name = ANY(%s)",
            (list(_IDENTITY_COLUMNS),),
        )
        cols = {r["column_name"]: r for r in cur.fetchall()}

    assert set(cols) == set(_IDENTITY_COLUMNS)
    for name, row in cols.items():
        assert (
            row["is_nullable"] == "YES"
        ), f"{name} must be nullable — legacy rows carry no identity"
        assert row["data_type"] == "text"


def test_the_run_kind_CHECK_exists_and_pins_the_value_set(db):
    """The three kinds are enforced by the DATABASE, so a typo cannot reach the record from any writer —
    including a future one nobody has written yet."""
    with db.cursor() as cur:
        cur.execute(
            "SELECT conname FROM pg_constraint WHERE conrelid = 'calls'::regclass "
            "AND contype = 'c' AND conname = 'calls_run_kind_check'"
        )
        assert cur.fetchone() is not None

    tid = _thesis(db)
    db.commit()
    for kind in ("cron", "manual", "backfill"):
        with db.cursor() as cur:
            cur.execute(
                "INSERT INTO calls (tenant_id, thesis_id, asof, state, verdict, card, run_kind) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s)",
                (DEFAULT_TENANT_ID, tid, _ASOF, "warming", "watching", "{}", kind),
            )
        db.commit()

    with pytest.raises(psycopg.errors.CheckViolation):
        with db.cursor() as cur:
            cur.execute(
                "INSERT INTO calls (tenant_id, thesis_id, asof, state, verdict, card, run_kind) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s)",
                (DEFAULT_TENANT_ID, tid, _ASOF, "warming", "watching", "{}", "weekend"),
            )
    db.rollback()


def test_a_row_is_not_reconstructed_unless_its_writer_says_so(db):
    """The column default: a row whose writer leaves ``reconstructed`` out is a night recorded when it ran."""
    tid = _thesis(db)
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO calls (tenant_id, thesis_id, asof, state, verdict, card) "
            "VALUES (%s, %s, %s, 'warming', 'watching', '{}') RETURNING reconstructed",
            (DEFAULT_TENANT_ID, tid, _ASOF),
        )
        assert cur.fetchone()["reconstructed"] is False
    db.rollback()
