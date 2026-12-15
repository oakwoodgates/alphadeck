"""Migration 0241: one open AUDIT FINDING per share-count fact, one open USER flag per value (``docs/VALUE_FLAGS.md``).

- On the migrated test database 0202's ``ux_value_flag_one_open`` is gone and the two partial unique indexes stand.
- A user's flag: one open row per (user, company, value type, value ref), whatever it saw, exactly as before.
- An audit finding: one open row per (steward, company, value type, value ref, seen fact): two open findings of the
  same steward on two facts of one value stand side by side; two on the same fact are refused; two with no fact
  (``seen_fact_id`` NULL, COALESCEd to the all-zero uuid) are refused too.
- Over 0202's shape (the two indexes dropped and the old one rebuilt inside the test's transaction; the runner
  applies each file once, so the test re-executes the FILE): every row is kept (a checksum of every column), and a
  second run changes nothing.

DB-backed (the shared ``db`` fixture; skips when Postgres is unreachable). Every write is rolled back.
"""

from __future__ import annotations

import uuid
from datetime import date

import psycopg
import pytest
from psycopg import errors

from db.migrate import MIGRATIONS_DIR
from domain.scopes import DATA_TENANT_ID
from tests.workspaces import new_workspace

_FILE = "0241_value_flag_open_finding_per_fact.sql"
_SQL = (MIGRATIONS_DIR / _FILE).read_text(encoding="utf-8")
_NEW = {"ux_value_flag_one_open_user", "ux_value_flag_one_open_audit"}


def _security(db: psycopg.Connection, ticker: str) -> uuid.UUID:
    sid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, cik, valid_from) VALUES (%s, %s, %s, %s, %s)",
            (sid, DATA_TENANT_ID, ticker, "0000000241", date(2026, 1, 1)),
        )
    return sid


def _user(db: psycopg.Connection, role: str) -> uuid.UUID:
    uid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO app_user (id, email, display_name, password_hash, role, workspace_id) "
            "VALUES (%s, %s, 'u', 'x', %s, %s)",
            (uid, f"{uid.hex}@m0241.test", role, new_workspace(db, "m0241")),
        )
    return uid


def _flag(db: psycopg.Connection, **row) -> uuid.UUID:
    row = {"value_type": "shares_outstanding", **row}
    cols = ", ".join(row)
    marks = ", ".join(["%s"] * len(row))
    with db.cursor() as cur:
        cur.execute(
            f"INSERT INTO value_flag ({cols}) VALUES ({marks}) RETURNING id", tuple(row.values())
        )
        return cur.fetchone()["id"]


def _indexes(db: psycopg.Connection) -> set[str]:
    with db.cursor() as cur:
        cur.execute("SELECT indexname FROM pg_indexes WHERE tablename = 'value_flag'")
        return {r["indexname"] for r in cur.fetchall()}


def _checksum(db: psycopg.Connection) -> str:
    with db.cursor() as cur:
        cur.execute(
            "SELECT count(*)::text || md5(coalesce(string_agg(t::text, '|' ORDER BY t.id), '')) AS h "
            "FROM value_flag t"
        )
        return cur.fetchone()["h"]


def test_0241_is_applied_with_two_partial_indexes(db):
    names = _indexes(db)
    assert _NEW <= names and "ux_value_flag_one_open" not in names
    with db.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM schema_migrations WHERE filename = %s", (_FILE,))
        assert cur.fetchone()["n"] == 1
    db.rollback()


def test_a_user_holds_one_open_flag_per_value_whatever_it_saw(db):
    sid, uid = _security(db, "MU"), _user(db, "user")
    _flag(db, user_id=uid, security_id=sid, origin="user", seen_fact_id=uuid.uuid4())
    with pytest.raises(errors.UniqueViolation):
        with db.transaction():
            _flag(db, user_id=uid, security_id=sid, origin="user", seen_fact_id=uuid.uuid4())
    _flag(db, user_id=uid, security_id=sid, origin="user", value_type="cash_burn")  # another value
    db.rollback()


def test_a_steward_holds_one_open_finding_per_fact(db):
    sid, steward = _security(db, "MA"), _user(db, "super_admin")
    f1, f2 = uuid.uuid4(), uuid.uuid4()
    _flag(db, user_id=steward, security_id=sid, origin="audit", seen_fact_id=f1)
    _flag(db, user_id=steward, security_id=sid, origin="audit", seen_fact_id=f2)  # beside it
    with pytest.raises(errors.UniqueViolation):
        with db.transaction():
            _flag(db, user_id=steward, security_id=sid, origin="audit", seen_fact_id=f1)
    _flag(db, user_id=steward, security_id=sid, origin="audit")  # no fact seen: one is allowed
    with pytest.raises(errors.UniqueViolation):
        with db.transaction():
            _flag(db, user_id=steward, security_id=sid, origin="audit")  # a second is not
    db.rollback()


def test_0241_over_0202s_shape_keeps_every_row_and_reruns_as_a_no_op(db):
    with db.cursor() as cur:
        cur.execute("DROP INDEX ux_value_flag_one_open_user")
        cur.execute("DROP INDEX ux_value_flag_one_open_audit")
        cur.execute(
            "CREATE UNIQUE INDEX ux_value_flag_one_open ON value_flag "
            "(user_id, security_id, value_type, value_ref) WHERE closed_at IS NULL"
        )
    sid, plain, steward = _security(db, "MS"), _user(db, "user"), _user(db, "super_admin")
    _flag(db, user_id=plain, security_id=sid, origin="user", seen_fact_id=uuid.uuid4())
    _flag(db, user_id=steward, security_id=sid, origin="audit", seen_fact_id=uuid.uuid4())
    _flag(db, user_id=steward, security_id=sid, origin="audit", value_type="cash_burn")
    before = _checksum(db)
    with db.cursor() as cur:
        cur.execute(_SQL)
    assert _NEW <= _indexes(db) and "ux_value_flag_one_open" not in _indexes(db)
    assert _checksum(db) == before
    with db.cursor() as cur:
        cur.execute(_SQL)  # a second run: nothing changes
    assert _checksum(db) == before and "ux_value_flag_one_open" not in _indexes(db)
    db.rollback()
