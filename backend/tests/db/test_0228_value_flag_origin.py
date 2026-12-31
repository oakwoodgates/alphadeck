"""Migration 0228: ``value_flag.origin`` (a user's flag or an audit finding; ``docs/VALUE_FLAGS.md``, "Audit findings").

- The column exists, has NO default (every writer names it) and a CHECK keeps it to ``user`` / ``audit``.
- 0210's reopen trigger now keeps the origin: a reopen that changes it is refused.

DB-backed (the shared ``db`` fixture; skips when Postgres is unreachable). Every write is rolled back.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta, timezone

import psycopg
import pytest
from psycopg import errors

from domain.scopes import DATA_TENANT_ID
from tests.workspaces import new_workspace

_FILE = "0228_value_flag_origin.sql"
T0 = datetime(2026, 12, 2, 6, 44, tzinfo=timezone.utc)
STEWARD_EMAIL = "steward@origin.test"


def _security(db: psycopg.Connection, ticker: str) -> uuid.UUID:
    sid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, cik, valid_from) VALUES (%s, %s, %s, %s, %s)",
            (sid, DATA_TENANT_ID, ticker, "0000000228", date(2026, 1, 1)),
        )
    return sid


def _user(db: psycopg.Connection, role: str) -> uuid.UUID:
    uid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO app_user (id, email, display_name, password_hash, role, workspace_id) "
            "VALUES (%s, %s, 'u', 'x', %s, %s)",
            (uid, f"{uid.hex}@origin.test", role, new_workspace(db, "origin")),
        )
    return uid


def _flag(db: psycopg.Connection, **row) -> uuid.UUID:
    row = {"value_type": "shares_outstanding", "opened_at": T0, **row}
    cols = ", ".join(row)
    marks = ", ".join(["%s"] * len(row))
    with db.cursor() as cur:
        cur.execute(
            f"INSERT INTO value_flag ({cols}) VALUES ({marks}) RETURNING id", tuple(row.values())
        )
        return cur.fetchone()["id"]


def _origins(db: psycopg.Connection) -> dict[uuid.UUID, str]:
    with db.cursor() as cur:
        cur.execute("SELECT id, origin FROM value_flag")
        return {r["id"]: r["origin"] for r in cur.fetchall()}


def test_0228_is_applied_with_no_default_and_a_check(db):
    with db.cursor() as cur:
        cur.execute(
            "SELECT column_default, is_nullable FROM information_schema.columns "
            "WHERE table_name = 'value_flag' AND column_name = 'origin'"
        )
        col = cur.fetchone()
        assert col is not None and col["column_default"] is None and col["is_nullable"] == "NO"
        cur.execute("SELECT count(*) AS n FROM schema_migrations WHERE filename = %s", (_FILE,))
        assert cur.fetchone()["n"] == 1
    sid, uid = _security(db, "OCHK"), _user(db, "user")
    with pytest.raises(errors.NotNullViolation):
        with db.transaction():
            _flag(db, user_id=uid, security_id=sid)  # a writer must name the origin
    with pytest.raises(errors.CheckViolation):
        with db.transaction():
            _flag(db, user_id=uid, security_id=sid, origin="system")
    db.rollback()


def test_a_reopen_must_keep_the_origin(db):
    steward = _user(db, "super_admin")
    sid = _security(db, "OG")
    kept = _flag(
        db,
        origin="audit",
        user_id=steward,
        security_id=sid,
        note="Audit: [key dd] x",
        closed_at=T0 + timedelta(hours=1),
        closed_by=STEWARD_EMAIL,
        outcome="kept",
    )
    with pytest.raises(errors.RaiseException, match="origin"):
        with db.transaction():
            _flag(
                db,
                origin="user",
                user_id=steward,
                security_id=sid,
                note="Audit: [key dd] x",
                reopens=kept,
                reopened_by=STEWARD_EMAIL,
            )
    again = _flag(
        db,
        origin="audit",
        user_id=steward,
        security_id=sid,
        note="Audit: [key dd] x",
        reopens=kept,
        reopened_by=STEWARD_EMAIL,
    )
    assert _origins(db)[again] == "audit"
    db.rollback()
