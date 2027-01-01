"""Migration 0214 — ``api_token.scopes``: the column and its check.

The check refuses a scope set an agent may not hold and keeps NULL (a full token, minted with ``--write``).
Everything is rolled back at the end.
"""

from __future__ import annotations

import uuid

import psycopg
import pytest

from tests.workspaces import new_workspace


def _user(cur, workspace: uuid.UUID, role: str, *, disabled: bool = False) -> uuid.UUID:
    uid = uuid.uuid4()
    cur.execute(
        "INSERT INTO app_user (id, email, display_name, password_hash, role, workspace_id, disabled_at) "
        "VALUES (%s, %s, 'u', 'x', %s, %s, CASE WHEN %s THEN now() END)",
        (uid, f"{uid.hex}@example.test", role, workspace, disabled),
    )
    return uid


def test_0214_is_applied_to_the_test_database(db):
    with db.cursor() as cur:
        cur.execute(
            "SELECT data_type, udt_name, is_nullable FROM information_schema.columns "
            "WHERE table_schema = current_schema() AND table_name = 'api_token' AND column_name = 'scopes'"
        )
        assert cur.fetchone() == {"data_type": "ARRAY", "udt_name": "_text", "is_nullable": "YES"}
        cur.execute(
            "SELECT count(*) AS n FROM pg_constraint "
            "WHERE conname = 'api_token_scopes_read_only' AND conrelid = 'api_token'::regclass"
        )
        assert cur.fetchone()["n"] == 1
        cur.execute(
            "SELECT count(*) AS n FROM schema_migrations WHERE filename = '0214_v2_api_token_scopes.sql'"
        )
        assert cur.fetchone()["n"] == 1


@pytest.mark.parametrize(
    "scopes,allowed",
    [
        (None, True),  # a full token (the CLI's --write)
        (["read"], True),
        (["read", "steward"], True),
        (["write"], False),
        (["steward"], False),
        ([], False),
        (["read", "write"], False),
        (["read", None], False),
    ],
)
def test_0214_check_keeps_a_token_to_the_scopes_an_agent_may_hold(db, scopes, allowed):
    try:
        with db.cursor() as cur:
            uid = _user(cur, new_workspace(db, "0214 check"), "super_admin")
            insert = (
                "INSERT INTO api_token (id, user_id, name, token_hash, scopes) "
                "VALUES (%s, %s, 'x', %s, %s)"
            )
            args = (uuid.uuid4(), uid, uuid.uuid4().hex, scopes)
            if allowed:
                cur.execute(insert, args)
            else:
                with pytest.raises(psycopg.errors.CheckViolation):
                    cur.execute(insert, args)
    finally:
        db.rollback()
