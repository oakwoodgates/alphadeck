"""Migration 0228: ``value_flag.origin`` (a user's flag or an audit finding; ``docs/VALUE_FLAGS.md``, "Audit findings").

- On the migrated test database the column exists, has NO default (every writer names it) and a CHECK keeps it to
  ``user`` / ``audit``.
- Over the pre-0228 shape (the column dropped inside the test's transaction; the 0215 / 0222 precedent: the runner
  applies each file once, so the test re-executes the FILE): every row is kept (``count(*)`` and a checksum of the
  old columns are unchanged); exactly the rows whose note opens ``Audit:`` AND whose raiser is a steward are stamped
  ``audit``, open and closed alike (the closed-once trigger is disabled around the one UPDATE and enabled again); a
  second run stamps nothing.
- A row where only ONE of the two facts holds (a user's note opening ``Audit:``, or a steward's row without it)
  RAISEs with the counts and the query that lists them, and nothing is stamped.
- 0210's reopen trigger now keeps the origin: a reopen that changes it is refused.

DB-backed (the shared ``db`` fixture; skips when Postgres is unreachable). Every write is rolled back.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta, timezone

import psycopg
import pytest
from psycopg import errors

from db.migrate import MIGRATIONS_DIR
from domain.scopes import DATA_TENANT_ID
from tests.workspaces import new_workspace

_FILE = "0228_value_flag_origin.sql"
_SQL = (MIGRATIONS_DIR / _FILE).read_text(encoding="utf-8")
# 0210 re-creates the reopen trigger's function as it was before 0228 (it names no origin)
_SQL_0210 = (MIGRATIONS_DIR / "0210_v2_value_flag_links.sql").read_text(encoding="utf-8")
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


def _old_shape(db: psycopg.Connection) -> None:
    """value_flag as it was before 0228: no origin column, 0210's reopen trigger function."""
    with db.cursor() as cur:
        cur.execute("ALTER TABLE value_flag DROP CONSTRAINT value_flag_origin_known")
        cur.execute("ALTER TABLE value_flag DROP COLUMN origin")
        cur.execute(_SQL_0210)


def _old_checksum(db: psycopg.Connection) -> str:
    """count(*) and an md5 over every pre-0228 column of every row."""
    cols = (
        "id user_id security_id value_type value_ref seen_fact_id note opened_at closed_at closed_by outcome "
        "outcome_note seen_candidate_id fixed_decision_id reopens reopened_by"
    ).split()
    row = "(" + ", ".join(f"t.{c}::text" for c in cols) + ")::text"
    with db.cursor() as cur:
        cur.execute(
            f"SELECT count(*)::text || md5(coalesce(string_agg({row}, '|' ORDER BY t.id), '')) AS h "
            "FROM value_flag t"
        )
        return cur.fetchone()["h"]


def _origins(db: psycopg.Connection) -> dict[uuid.UUID, str]:
    with db.cursor() as cur:
        cur.execute("SELECT id, origin FROM value_flag")
        return {r["id"]: r["origin"] for r in cur.fetchall()}


def _count(db: psycopg.Connection) -> int:
    with db.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM value_flag")
        return cur.fetchone()["n"]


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


def test_0228_stamps_only_rows_where_both_facts_agree_and_reruns_as_a_no_op(db):
    try:
        _old_shape(db)
        steward, plain = _user(db, "super_admin"), _user(db, "user")
        c1, c2, c3, c4 = (_security(db, t) for t in ("OA", "OB", "OC", "OD"))
        user_open = _flag(db, user_id=plain, security_id=c1, note="looks like class A only")
        user_kept = _flag(
            db,
            user_id=plain,
            security_id=c1,
            value_type="cash_burn",
            note=None,
            closed_at=T0 + timedelta(hours=1),
            closed_by=STEWARD_EMAIL,
            outcome="kept",
            outcome_note="it stands",
        )
        audit_open = _flag(db, user_id=steward, security_id=c2, note="Audit: [key aa] stale-18m: x")
        audit_kept = _flag(
            db,
            user_id=steward,
            security_id=c3,
            note="Audit: check: carried-v1",
            closed_at=T0 + timedelta(hours=1),
            closed_by=STEWARD_EMAIL,
            outcome="kept",
            outcome_note="checked the filing",
        )
        audit_fixed = _flag(
            db,
            user_id=steward,
            security_id=c4,
            value_type="cash_burn",
            note="Audit: [key bb] stale-18m: y",
            closed_at=T0 + timedelta(hours=2),
            closed_by=STEWARD_EMAIL,
            outcome="fixed",
        )
        audit_reopen = _flag(
            db,
            user_id=steward,
            security_id=c3,
            note="Audit: check: carried-v1",
            reopens=audit_kept,
            reopened_by=STEWARD_EMAIL,
            opened_at=T0 + timedelta(hours=3),
        )
        before = _old_checksum(db)
        n = _count(db)

        with db.cursor() as cur:
            cur.execute(_SQL)
        assert _count(db) == n and _old_checksum(db) == before  # every row and value kept
        got = _origins(db)
        assert {k: got[k] for k in (user_open, user_kept)} == {user_open: "user", user_kept: "user"}
        for fid in (audit_open, audit_kept, audit_fixed, audit_reopen):
            assert got[fid] == "audit", fid

        # the closed-once trigger is enabled again: a closed row still refuses an edit
        with pytest.raises(errors.RaiseException, match="is closed"):
            with db.transaction():
                with db.cursor() as cur:
                    cur.execute("UPDATE value_flag SET note = 'x' WHERE id = %s", (audit_kept,))

        # a second run stamps nothing and changes nothing
        with db.cursor() as cur:
            cur.execute(_SQL)
        assert _count(db) == n and _origins(db) == got and _old_checksum(db) == before
    finally:
        db.rollback()


@pytest.mark.parametrize(
    "role, note, which",
    [
        (
            "user",
            "Audit: this looks off",
            "1 row(s) carry an Audit: note from a non-steward raiser and 0",
        ),
        (
            "super_admin",
            "the steward's own words",
            "0 row(s) carry an Audit: note from a non-steward raiser and 1",
        ),
    ],
)
def test_0228_refuses_a_row_where_only_one_fact_holds_and_stamps_nothing(db, role, note, which):
    try:
        _old_shape(db)
        steward = _user(db, "super_admin")
        odd = _user(db, role)
        _flag(db, user_id=steward, security_id=_security(db, "OE"), note="Audit: [key cc] x")
        _flag(db, user_id=odd, security_id=_security(db, "OF"), note=note)
        n = _count(db)
        with pytest.raises(errors.RaiseException) as exc:
            with db.transaction():
                with db.cursor() as cur:
                    cur.execute(_SQL)
        message = str(exc.value)
        assert which in message and "nothing stamped" in message
        assert "starts_with(coalesce(f.note, ''), 'Audit:') <> (u.role = 'super_admin')" in message
        with db.cursor() as cur:  # the savepoint rolled back: still the old shape, every row kept
            cur.execute(
                "SELECT count(*) AS n FROM information_schema.columns "
                "WHERE table_name = 'value_flag' AND column_name = 'origin'"
            )
            assert cur.fetchone()["n"] == 0
        assert _count(db) == n
    finally:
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
