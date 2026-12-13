"""Migration 0239 — the last Slack delivery on ``user_meta`` (docs/AUTH.md §Settings page).

Proven: a second run of the file changes nothing (the columns and the two CHECKs are added once); the detail column
refuses anything but a status class (a URL, Slack's words), the kind column anything but the three kinds. Everything
is rolled back at the end (DDL is transactional in Postgres).
"""

from __future__ import annotations

import uuid

import psycopg
import pytest

from db.migrate import MIGRATIONS_DIR
from tests.workspaces import new_workspace

_SQL = (MIGRATIONS_DIR / "0239_user_meta_slack_delivery.sql").read_text(encoding="utf-8")
_URL = "https://hooks.slack.com/services/T000/B000/XXXX"


def _shape(cur) -> tuple[int, int]:
    cur.execute(
        "SELECT count(*) AS n FROM information_schema.columns "
        "WHERE table_schema = current_schema() AND table_name = 'user_meta' "
        "AND column_name LIKE 'slack_last_%%'"
    )
    cols = cur.fetchone()["n"]
    cur.execute(
        "SELECT count(*) AS n FROM pg_constraint WHERE conrelid = 'user_meta'::regclass "
        "AND conname LIKE 'user_meta_slack_last_%%'"
    )
    return cols, cur.fetchone()["n"]


def test_0239_is_idempotent(db):
    try:
        with db.cursor() as cur:
            assert _shape(cur) == (5, 2)  # the runner already applied it
            cur.execute(_SQL)
            assert _shape(cur) == (5, 2)
    finally:
        db.rollback()


@pytest.mark.parametrize(
    "column, value",
    [
        ("slack_last_detail", _URL),
        ("slack_last_detail", "Slack answered 404"),
        ("slack_last_detail", "invalid_token"),
        ("slack_last_kind", "health"),
    ],
)
def test_0239_refuses_anything_but_a_class(db, column, value):
    uid = uuid.uuid4()
    try:
        ws = new_workspace(db, "ws 0239")
        with db.cursor() as cur:
            cur.execute(
                "INSERT INTO app_user (id, email, display_name, password_hash, role, workspace_id) "
                "VALUES (%s, %s, 'u', 'x', 'user', %s)",
                (uid, f"{uid.hex}@example.test", ws),
            )
            cur.execute(
                "INSERT INTO user_meta (user_id, slack_webhook_url) VALUES (%s, %s)", (uid, _URL)
            )
            with pytest.raises(psycopg.errors.CheckViolation):
                cur.execute(f"UPDATE user_meta SET {column} = %s WHERE user_id = %s", (value, uid))
    finally:
        db.rollback()
