"""Migration 0232 — ``stale_company_decision``, the steward's append-only reasons and decisions on a stale company.

On the migrated test database: every CHECK (the actions, the reasons, the reopen pairing, a note on a decision, a
permanent reason on a decision, the successor's shape), the reopen trigger, at most one reopen per row, the
``no_update`` trigger, the scope registry (DATA), and a re-run of the file over stored rows changing nothing. Every
write is rolled back. DB-backed (the shared ``db`` fixture; skips when Postgres is unreachable).
"""

from __future__ import annotations

import uuid
from datetime import date

import psycopg
import pytest
from psycopg import errors

from db.migrate import MIGRATIONS_DIR
from domain.scopes import DATA_TENANT_ID, SCOPE_OF, Scope, owner_of

_FILE = "0232_stale_company_decision.sql"


def _security(db: psycopg.Connection, ticker: str = "GONE") -> uuid.UUID:
    sid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, valid_from) VALUES (%s, %s, %s, %s)",
            (sid, DATA_TENANT_ID, ticker, date(2020, 1, 1)),
        )
    return sid


def _insert(db: psycopg.Connection, sid: uuid.UUID, **over) -> uuid.UUID:
    row = {
        "tenant_id": DATA_TENANT_ID,
        "security_id": sid,
        "action": "keep",
        "reason": "deregistered",
        "note": "Form 15 filed",
        "decided_by": "s@stale.test",
        **over,
    }
    with db.cursor() as cur:
        cur.execute(
            f"INSERT INTO stale_company_decision ({', '.join(row)}) "  # noqa: S608 — test constants
            f"VALUES ({', '.join(['%s'] * len(row))}) RETURNING id",
            tuple(row.values()),
        )
        return cur.fetchone()["id"]


def _refused(db: psycopg.Connection, exc: type[BaseException], fn, *args, **kwargs) -> None:
    with pytest.raises(exc):
        with db.transaction():
            fn(*args, **kwargs)


def test_0232_is_applied_and_a_row_and_its_reopen_insert(db):
    try:
        sid = _security(db)
        did = _insert(db, sid)
        rid = _insert(db, sid, action="reopen", reason=None, note=None, revokes=did)
        with db.cursor() as cur:
            cur.execute(
                "SELECT id, action, revokes, recorded_at FROM stale_company_decision "
                "WHERE security_id = %s ORDER BY action",
                (sid,),
            )
            rows = cur.fetchall()
            cur.execute("SELECT count(*) AS n FROM schema_migrations WHERE filename = %s", (_FILE,))
            assert cur.fetchone()["n"] == 1
        assert [(r["id"], r["action"], r["revokes"]) for r in rows] == [
            (did, "keep", None),
            (rid, "reopen", did),
        ]
    finally:
        db.rollback()


@pytest.mark.parametrize(
    "over",
    [
        {"action": "erase"},
        {"reason": "bored"},
        {"action": "reopen", "reason": None},  # a reopen names a row
        {"action": "reason", "reason": None},  # a reason row names a reason
        {"note": None},  # a decision needs a note
        {"note": "  "},
        {"reason": "late_filer"},  # a decision needs a permanent reason
        {"action": "successor", "reason": "succeeded"},  # a successor names one
        {"action": "successor", "reason": "deregistered", "successor_ticker": "NEW"},
        {"successor_ticker": "NEW"},  # only the successor action names one
        {"count_fact_id": uuid.uuid4()},  # a count id comes with its date
    ],
)
def test_0232_checks_refuse_a_bad_row(db, over):
    try:
        sid = _security(db)
        _refused(db, errors.CheckViolation, _insert, db, sid, **over)
    finally:
        db.rollback()


def test_0232_a_reopen_names_one_row_of_its_company_once(db):
    try:
        sid, other = _security(db), _security(db, "ELSE")
        did = _insert(db, sid)
        _insert(db, sid, action="reopen", reason=None, note=None, revokes=did)
        _refused(
            db,
            errors.UniqueViolation,
            _insert,
            db,
            sid,
            action="reopen",
            reason=None,
            note=None,
            revokes=did,
        )
        odd = _insert(db, other)
        _refused(
            db,
            errors.RaiseException,
            _insert,
            db,
            sid,
            action="reopen",
            reason=None,
            note=None,
            revokes=odd,
        )
    finally:
        db.rollback()


def test_0232_a_row_is_never_updated(db):
    try:
        sid = _security(db)
        did = _insert(db, sid)

        def update() -> None:
            with db.cursor() as cur:
                cur.execute("UPDATE stale_company_decision SET note = 'x' WHERE id = %s", (did,))

        _refused(db, errors.RaiseException, update)
    finally:
        db.rollback()


def test_0232_the_table_is_platform_data():
    assert SCOPE_OF["stale_company_decision"] is Scope.DATA
    assert owner_of("stale_company_decision") == "platform"


def test_0232_reruns_as_a_no_op_over_stored_rows(db):
    sid = _security(db)
    _insert(db, sid)

    def shape() -> tuple:
        with db.cursor() as cur:
            cur.execute(
                "SELECT (SELECT count(*)::text || md5(coalesce(string_agg(d::text, '|' ORDER BY d::text), '')) "
                "        FROM stale_company_decision d) AS rows, "
                "(SELECT count(*) FROM pg_indexes WHERE tablename = 'stale_company_decision') AS ix, "
                "(SELECT count(*) FROM pg_trigger WHERE tgrelid = 'stale_company_decision'::regclass "
                "AND NOT tgisinternal) AS trg"
            )
            return tuple(cur.fetchone().values())

    before = shape()
    assert before[1:] == (3, 2)  # the key, the company index, the one-reopen index; two triggers
    try:
        for _ in range(2):
            with db.cursor() as cur:
                cur.execute((MIGRATIONS_DIR / _FILE).read_text(encoding="utf-8"))
        assert shape() == before
    finally:
        db.rollback()


def test_0232_only_the_company_itself_is_a_foreign_key_to_the_master(db):
    """The successor carries no foreign key: an ON DELETE action on it would UPDATE or DELETE this append-only row
    when the OTHER company's master row goes (``SET NULL`` is an update the ``no_update`` trigger refuses).
    """
    with db.cursor() as cur:
        cur.execute(
            "SELECT a.attname FROM pg_constraint c JOIN pg_attribute a ON a.attrelid = c.conrelid "
            "AND a.attnum = ANY(c.conkey) WHERE c.conrelid = 'stale_company_decision'::regclass "
            "AND c.contype = 'f' AND c.confrelid = 'security_master'::regclass"
        )
        assert [r["attname"] for r in cur.fetchall()] == ["security_id"]
    db.rollback()
