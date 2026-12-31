"""Migration 0219 — the split list's ``add`` verb (the steward adds a split no source lists).

``action`` admits ``add`` beside the six verbs before it and refuses anything else. Every write is rolled back.
DB-backed (the shared ``db`` fixture; skips when Postgres is unreachable).
"""

from __future__ import annotations

import uuid
from datetime import date

import psycopg
import pytest

from domain.scopes import DATA_TENANT_ID

_FILE = "0219_security_split_add.sql"
KEY = date(2025, 1, 15)


def _security(cur) -> uuid.UUID:
    sid = uuid.uuid4()
    cur.execute(
        "INSERT INTO security_master (id, tenant_id, ticker, valid_from) VALUES (%s, %s, %s, %s)",
        (sid, DATA_TENANT_ID, "VRM", date(2020, 1, 1)),
    )
    return sid


def _split(cur, sid: uuid.UUID, **over) -> None:
    row = {
        "tenant_id": DATA_TENANT_ID,
        "security_id": sid,
        "key_date": KEY,
        "effective_date": KEY,
        "ratio_from": 5,
        "ratio_to": 1,
        "status": "confirmed",
        "confirmed_via": "operator",
        "value_source": "steward",
        "cited_url": "https://example.test/vrm/8-k",
        "tape_override": True,
        "action": "add",
        "author": "operator",
        "valid_from": KEY,
        **over,
    }
    cols = ", ".join(row)
    marks = ", ".join(["%s"] * len(row))
    cur.execute(f"INSERT INTO security_split ({cols}) VALUES ({marks})", tuple(row.values()))


def _action_check(cur) -> str:
    cur.execute(
        "SELECT pg_get_constraintdef(oid) AS def FROM pg_constraint "
        "WHERE conrelid = 'security_split'::regclass AND conname = 'security_split_action_check'"
    )
    return cur.fetchone()["def"]


def test_0219_is_applied_to_the_test_database(db):
    with db.cursor() as cur:
        check = _action_check(cur)
        for verb in ("backfill", "detect", "confirm", "reject", "revoke", "restore", "add"):
            assert f"'{verb}'" in check, verb
        cur.execute("SELECT count(*) AS n FROM schema_migrations WHERE filename = %s", (_FILE,))
        assert cur.fetchone()["n"] == 1
    db.rollback()


@pytest.mark.parametrize(
    "action,allowed",
    [
        ("add", True),  # the steward's add (F2-1)
        ("confirm", True),  # the verbs before it are unchanged
        ("detect", True),
        ("restore", True),
        ("bogus", False),
        ("ADD", False),
    ],
)
def test_0219_admits_add_and_refuses_anything_else(db, action, allowed):
    try:
        with db.cursor() as cur:
            sid = _security(cur)
            if allowed:
                _split(cur, sid, action=action)
            else:
                with pytest.raises(psycopg.errors.CheckViolation):
                    _split(cur, sid, action=action)
    finally:
        db.rollback()
