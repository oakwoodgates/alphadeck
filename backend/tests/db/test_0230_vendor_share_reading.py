"""Migration 0230 — ``vendor_share_reading``, a second source's share count per company (steward evidence), and its
repository (``repositories/vendor_share_repo.py``). COUNT THE TABLE.

On the migrated test database: the columns, the checks (only ``massive``; a count above zero or NULL, never zero; a
symbol the vendor does not list carries nothing), ONE reading per (company, vendor, read day), append-only, the
cascade from the master, the DATA scope, and a second run of the file's SQL over a stored row changing nothing (the
0215 precedent: the runner applies each file once, so the test re-executes it). The vendor counts are the measured
ones of ``tests/fixtures/massive/share_check/massive.json``. DB-backed (the shared ``db`` fixture; skips when
Postgres is unreachable).
"""

from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal

import psycopg
import pytest

from db.migrate import MIGRATIONS_DIR
from domain.scopes import DATA_TENANT_ID, SCOPE_OF, Scope, owner_of
from repositories import vendor_share_repo as repo
from tests.workspaces import new_workspace

_FILE = "0230_vendor_share_reading.sql"
_SQL = (MIGRATIONS_DIR / _FILE).read_text(encoding="utf-8")
DEC4, DEC5, DEC7 = date(2026, 12, 4), date(2026, 12, 5), date(2026, 12, 7)
PCG_VENDOR = Decimal(2_202_429_703)  # measured 2026-12-06


def _security(db, ticker: str = "PCG") -> uuid.UUID:
    sid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, valid_from) VALUES (%s, %s, %s, %s)",
            (sid, DATA_TENANT_ID, ticker, date(2025, 1, 1)),
        )
    return sid


def _insert(db, sid: uuid.UUID, **over) -> None:
    row = {
        "tenant_id": DATA_TENANT_ID,
        "security_id": sid,
        "vendor": "massive",
        "symbol": "PCG",
        "read_on": DEC4,
        "listed": True,
        "type": "CS",
        "active": True,
        "weighted_shares": PCG_VENDOR,
        **over,
    }
    with db.cursor() as cur:
        cur.execute(
            f"INSERT INTO vendor_share_reading ({', '.join(row)}) "  # noqa: S608
            f"VALUES ({', '.join(['%s'] * len(row))})",
            tuple(row.values()),
        )


def _count(db, sid: uuid.UUID | None = None) -> int:
    with db.cursor() as cur:
        if sid is None:
            cur.execute("SELECT count(*) AS n FROM vendor_share_reading")
        else:
            cur.execute(
                "SELECT count(*) AS n FROM vendor_share_reading WHERE security_id = %s", (sid,)
            )
        return cur.fetchone()["n"]


def _refused(db, exc: type[BaseException], fn, *args, **kwargs) -> None:
    """``fn`` raises ``exc`` inside a savepoint, so the test's transaction stays usable."""
    with pytest.raises(exc):
        with db.transaction():
            fn(*args, **kwargs)


def test_0230_is_applied_to_the_test_database(db):
    with db.cursor() as cur:
        cur.execute(
            "SELECT column_name, data_type, is_nullable FROM information_schema.columns "
            "WHERE table_schema = current_schema() AND table_name = 'vendor_share_reading' "
            "ORDER BY column_name"
        )
        cols = {r["column_name"]: (r["data_type"], r["is_nullable"]) for r in cur.fetchall()}
        assert cols == {
            "id": ("uuid", "NO"),
            "tenant_id": ("uuid", "NO"),
            "security_id": ("uuid", "NO"),
            "vendor": ("text", "NO"),
            "symbol": ("text", "NO"),
            "read_on": ("date", "NO"),
            "listed": ("boolean", "NO"),
            "type": ("text", "YES"),
            "active": ("boolean", "YES"),
            "weighted_shares": ("numeric", "YES"),
            "recorded_at": ("timestamp with time zone", "NO"),
        }
        cur.execute("SELECT count(*) AS n FROM schema_migrations WHERE filename = %s", (_FILE,))
        assert cur.fetchone()["n"] == 1


def test_0230_is_the_newest_migration_number():
    numbers = sorted(int(p.name[:4]) for p in MIGRATIONS_DIR.glob("[0-9][0-9][0-9][0-9]_*.sql"))
    assert numbers.count(230) == 1 and 229 in numbers


@pytest.mark.parametrize(
    "over,error",
    [
        ({}, None),
        ({"weighted_shares": None}, None),  # listed, no count stated (ATEYY)
        (
            {"listed": False, "type": None, "active": None, "weighted_shares": None},
            None,
        ),  # not listed
        ({"vendor": "yahoo"}, psycopg.errors.CheckViolation),  # Massive.com is the only vendor
        ({"weighted_shares": 0}, psycopg.errors.CheckViolation),  # no count is NULL, never zero
        ({"weighted_shares": -1}, psycopg.errors.CheckViolation),
        ({"listed": False}, psycopg.errors.CheckViolation),  # an unlisted symbol carries nothing
        ({"symbol": ""}, psycopg.errors.CheckViolation),
        ({"read_on": None}, psycopg.errors.NotNullViolation),
        ({"listed": None}, psycopg.errors.NotNullViolation),
    ],
)
def test_0230_checks(db, over, error):
    sid = _security(db)
    if error is None:
        _insert(db, sid, **over)
        assert _count(db, sid) == 1
    else:
        _refused(db, error, _insert, db, sid, **over)
        assert _count(db, sid) == 0


def test_0230_one_reading_per_company_vendor_and_day_append_only_and_the_master_delete_cascades(
    db,
):
    sid = _security(db)
    _insert(db, sid)
    _refused(db, psycopg.errors.UniqueViolation, _insert, db, sid, weighted_shares=1)
    _insert(db, sid, read_on=DEC5)  # a later day is a new row
    assert _count(db, sid) == 2
    with pytest.raises(psycopg.errors.RaiseException):  # append-only: a reading is never edited
        with db.transaction():
            with db.cursor() as cur:
                cur.execute(
                    "UPDATE vendor_share_reading SET weighted_shares = 1 WHERE security_id = %s",
                    (sid,),
                )
    with db.cursor() as cur:
        cur.execute("DELETE FROM security_master WHERE id = %s", (sid,))
    assert _count(db, sid) == 0


def test_0230_reruns_as_a_no_op_over_a_stored_row(db):
    sid = _security(db)
    _insert(db, sid)
    with db.cursor() as cur:
        q = (
            "SELECT count(*)::text || md5(coalesce(string_agg(r::text, '|' ORDER BY r::text), '')) AS h "
            "FROM vendor_share_reading r"
        )
        cur.execute(q)
        before = cur.fetchone()["h"]
        cur.execute(_SQL)  # a second run: the runner never makes one, and it would change nothing
        cur.execute(q)
        assert cur.fetchone()["h"] == before
    _refused(db, psycopg.errors.UniqueViolation, _insert, db, sid)  # the constraint survived


def test_the_table_is_platform_data():
    assert SCOPE_OF["vendor_share_reading"] is Scope.DATA
    assert owner_of("vendor_share_reading") == "platform"


# --- the repository ---------------------------------------------------------------------------------------------


def test_a_second_reading_the_same_day_adds_no_row_and_the_first_stands(db):
    """Idempotency by COUNTING the table: a re-run on the same market day writes nothing, even with another
    count in hand; the latest read still answers the first."""
    sid = _security(db)
    kw = dict(security_id=sid, symbol="PCG", read_on=DEC4, listed=True, type="CS", active=True)
    assert repo.append_reading(db, weighted_shares=PCG_VENDOR, **kw) is True
    before = _count(db)
    assert before == 1
    assert repo.append_reading(db, weighted_shares=PCG_VENDOR, **kw) is False
    assert repo.append_reading(db, weighted_shares=Decimal(5), **kw) is False
    assert _count(db) == before
    latest = repo.latest_readings(db, [sid])[sid]
    assert (latest["weighted_shares"], latest["read_on"], latest["symbol"]) == (
        PCG_VENDOR,
        DEC4,
        "PCG",
    )


def test_the_latest_reading_per_company_is_the_newest_read_day(db):
    pcg, nke, none = _security(db, "PCG"), _security(db, "NKE"), _security(db, "ATEYY")
    repo.append_reading(db, security_id=pcg, symbol="PCG", read_on=DEC7, listed=True, type="CS")
    repo.append_reading(
        db, security_id=pcg, symbol="PCG", read_on=DEC4, listed=True, weighted_shares=PCG_VENDOR
    )
    repo.append_reading(db, security_id=nke, symbol="NKE", read_on=DEC5, listed=False)
    assert _count(db) == 3
    got = repo.latest_readings(db, [pcg, nke, none, pcg])
    assert set(got) == {pcg, nke}  # a company never read is absent
    assert (got[pcg]["read_on"], got[pcg]["weighted_shares"]) == (DEC7, None)
    assert (got[nke]["listed"], got[nke]["type"], got[nke]["weighted_shares"]) == (
        False,
        None,
        None,
    )
    assert repo.latest_readings(db, []) == {}


def test_a_reading_is_written_and_read_under_the_data_tenant_only(db):
    """The writer refuses any tenant but the data tenant; a row planted under a workspace's id (raw SQL) is read
    by nobody."""
    sid = _security(db)
    workspace = new_workspace(db, "vendor-share-poison")
    with pytest.raises(ValueError, match="platform data"):
        repo.append_reading(
            db, security_id=sid, symbol="PCG", read_on=DEC4, listed=True, tenant_id=workspace
        )
    assert _count(db) == 0
    _insert(db, sid, tenant_id=workspace, weighted_shares=Decimal(666))
    assert repo.latest_readings(db, [sid]) == {}
    repo.append_reading(
        db, security_id=sid, symbol="PCG", read_on=DEC4, listed=True, weighted_shares=PCG_VENDOR
    )
    assert repo.latest_readings(db, [sid])[sid]["weighted_shares"] == PCG_VENDOR
