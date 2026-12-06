"""Migration 0231 — ``vendor_share_filing_search``, where a vendor's share count appears in the company's own SEC
filings (steward evidence), and its store (``repositories/vendor_share_repo.py``). COUNT THE TABLE.

On the migrated test database: the columns, the checks (only ``massive``; the three statuses and the shape each
allows), ONE search per (company, vendor, vendor count), append-only, the cascade from the master, the DATA scope,
and a second run of the file's SQL over a stored row changing nothing (the 0230 precedent). The count and the hit
are direct inputs in the shape EDGAR full-text search answers. DB-backed (the shared ``db`` fixture; skips when
Postgres is unreachable).
"""

from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal

import psycopg
import pytest
from psycopg.types.json import Jsonb

from db.migrate import MIGRATIONS_DIR
from domain.scopes import DATA_TENANT_ID, SCOPE_OF, Scope, owner_of
from repositories import vendor_share_repo as repo
from tests.workspaces import new_workspace

_FILE = "0231_vendor_share_filing_search.sql"
_SQL = (MIGRATIONS_DIR / _FILE).read_text(encoding="utf-8")
COUNT = Decimal(45_278_499)
TEXT = "45,278,499"
CIK = "0000012345"
HIT = {
    "accession": "0000012345-26-000123",
    "document": "ex99-1.htm",
    "form": "6-K",
    "filed": "2026-09-16",
}
FOUND = {"status": "found", "total_hits": 1, "hits": Jsonb([HIT])}
NOT_SEARCHED = {
    "status": "not_searched",
    "reason": "too short",
    "total_hits": None,
    "hits": Jsonb([]),
}


def _security(db, ticker: str = "DIF") -> uuid.UUID:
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
        "searched_count": COUNT,
        "searched_text": TEXT,
        "cik": CIK,
        "status": "not_found",
        "reason": None,
        "total_hits": 0,
        "hits": Jsonb([]),
        **over,
    }
    with db.cursor() as cur:
        cur.execute(
            f"INSERT INTO vendor_share_filing_search ({', '.join(row)}) "  # noqa: S608
            f"VALUES ({', '.join(['%s'] * len(row))})",
            tuple(row.values()),
        )


def _count(db, sid: uuid.UUID | None = None) -> int:
    with db.cursor() as cur:
        if sid is None:
            cur.execute("SELECT count(*) AS n FROM vendor_share_filing_search")
        else:
            cur.execute(
                "SELECT count(*) AS n FROM vendor_share_filing_search WHERE security_id = %s",
                (sid,),
            )
        return cur.fetchone()["n"]


def _refused(db, exc: type[BaseException], fn, *args, **kwargs) -> None:
    """``fn`` raises ``exc`` inside a savepoint, so the test's transaction stays usable."""
    with pytest.raises(exc):
        with db.transaction():
            fn(*args, **kwargs)


def test_0231_is_applied_to_the_test_database(db):
    with db.cursor() as cur:
        cur.execute(
            "SELECT column_name, data_type, is_nullable FROM information_schema.columns "
            "WHERE table_schema = current_schema() AND table_name = 'vendor_share_filing_search' "
            "ORDER BY column_name"
        )
        cols = {r["column_name"]: (r["data_type"], r["is_nullable"]) for r in cur.fetchall()}
        assert cols == {
            "id": ("uuid", "NO"),
            "tenant_id": ("uuid", "NO"),
            "security_id": ("uuid", "NO"),
            "vendor": ("text", "NO"),
            "searched_count": ("numeric", "NO"),
            "searched_text": ("text", "NO"),
            "cik": ("text", "YES"),
            "status": ("text", "NO"),
            "reason": ("text", "YES"),
            "total_hits": ("integer", "YES"),
            "hits": ("jsonb", "NO"),
            "recorded_at": ("timestamp with time zone", "NO"),
        }
        cur.execute("SELECT count(*) AS n FROM schema_migrations WHERE filename = %s", (_FILE,))
        assert cur.fetchone()["n"] == 1


def test_0231_follows_0230_and_no_number_is_used_twice():
    numbers = sorted(int(p.name[:4]) for p in MIGRATIONS_DIR.glob("[0-9][0-9][0-9][0-9]_*.sql"))
    assert numbers.count(231) == 1 and numbers.count(230) == 1


@pytest.mark.parametrize(
    "over,error",
    [
        ({}, None),  # not_found: a valid answer with no hit
        (FOUND, None),
        (NOT_SEARCHED, None),
        ({**NOT_SEARCHED, "cik": None}, None),  # a company with no CIK
        ({"vendor": "yahoo"}, psycopg.errors.CheckViolation),  # Massive.com is the only vendor
        ({"status": "failed"}, psycopg.errors.CheckViolation),  # a failed search stores no row
        ({"searched_count": 0}, psycopg.errors.CheckViolation),
        ({"searched_text": ""}, psycopg.errors.CheckViolation),
        ({**FOUND, "hits": Jsonb([])}, psycopg.errors.CheckViolation),  # found names a filing
        ({**FOUND, "total_hits": 0}, psycopg.errors.CheckViolation),
        ({**FOUND, "cik": None}, psycopg.errors.CheckViolation),
        ({"total_hits": 3}, psycopg.errors.CheckViolation),  # not_found has no hit
        ({"hits": Jsonb([HIT])}, psycopg.errors.CheckViolation),
        ({"total_hits": None}, psycopg.errors.CheckViolation),  # a search that ran states its total
        ({**NOT_SEARCHED, "reason": None}, psycopg.errors.CheckViolation),  # ... and says why not
        ({**NOT_SEARCHED, "total_hits": 0}, psycopg.errors.CheckViolation),
        ({"hits": Jsonb({"a": 1})}, psycopg.errors.CheckViolation),
        ({"searched_count": None}, psycopg.errors.NotNullViolation),
    ],
)
def test_0231_checks(db, over, error):
    sid = _security(db)
    if error is None:
        _insert(db, sid, **over)
        assert _count(db, sid) == 1
    else:
        _refused(db, error, _insert, db, sid, **over)
        assert _count(db, sid) == 0


def test_0231_one_search_per_company_vendor_and_count_append_only_and_the_master_delete_cascades(
    db,
):
    sid = _security(db)
    _insert(db, sid)
    _refused(db, psycopg.errors.UniqueViolation, _insert, db, sid, **FOUND)
    # the same count written another way is the same count
    _refused(
        db, psycopg.errors.UniqueViolation, _insert, db, sid, searched_count=Decimal("45278499.0")
    )
    _insert(
        db, sid, searched_count=COUNT + 1, searched_text="45,278,500"
    )  # another count: a new row
    assert _count(db, sid) == 2
    with pytest.raises(psycopg.errors.RaiseException):  # append-only: an answer is never edited
        with db.transaction():
            with db.cursor() as cur:
                cur.execute(
                    "UPDATE vendor_share_filing_search SET status = 'found' WHERE security_id = %s",
                    (sid,),
                )
    with db.cursor() as cur:
        cur.execute("DELETE FROM security_master WHERE id = %s", (sid,))
    assert _count(db, sid) == 0


def test_0231_reruns_as_a_no_op_over_a_stored_row(db):
    sid = _security(db)
    _insert(db, sid, **FOUND)
    with db.cursor() as cur:
        q = (
            "SELECT count(*)::text || md5(coalesce(string_agg(r::text, '|' ORDER BY r::text), '')) AS h "
            "FROM vendor_share_filing_search r"
        )
        cur.execute(q)
        before = cur.fetchone()["h"]
        cur.execute(_SQL)  # a second run: the runner never makes one, and it would change nothing
        cur.execute(q)
        assert cur.fetchone()["h"] == before
    _refused(db, psycopg.errors.UniqueViolation, _insert, db, sid)  # the constraint survived


def test_the_table_is_platform_data():
    assert SCOPE_OF["vendor_share_filing_search"] is Scope.DATA
    assert owner_of("vendor_share_filing_search") == "platform"


# --- the store --------------------------------------------------------------------------------------------------


def test_a_second_search_of_the_same_count_adds_no_row_and_the_first_stands(db):
    """Idempotency by COUNTING the table: a re-run for the same count writes nothing, even with another answer
    in hand; a different count is its own row."""
    sid = _security(db)
    kw = dict(security_id=sid, searched_count=COUNT, searched_text=TEXT, cik=CIK)
    assert repo.append_filing_search(db, status="found", total_hits=1, hits=[HIT], **kw) is True
    before = _count(db)
    assert before == 1
    assert repo.append_filing_search(db, status="found", total_hits=1, hits=[HIT], **kw) is False
    assert repo.append_filing_search(db, status="not_found", total_hits=0, **kw) is False
    assert _count(db) == before
    rows = repo.filing_searches(db, [sid, sid])[sid]
    assert [(r["status"], r["total_hits"], r["hits"]) for r in rows] == [("found", 1, [HIT])]
    assert (
        repo.append_filing_search(
            db,
            security_id=sid,
            searched_count=5,
            searched_text="5",
            status="not_searched",
            reason="too short",
        )
        is True
    )
    assert _count(db) == 2
    assert repo.filing_searches(db, []) == {}


def test_search_of_answers_only_for_the_readings_own_count(db):
    sid = _security(db)
    repo.append_filing_search(
        db, security_id=sid, searched_count=COUNT, searched_text=TEXT, cik=CIK, status="not_found",
        total_hits=0,
    )  # fmt: skip
    rows = repo.filing_searches(db, [sid])[sid]
    assert repo.search_of({"weighted_shares": COUNT}, rows)["status"] == "not_found"
    assert (
        repo.search_of({"weighted_shares": 45_278_499}, rows) is not None
    )  # an int is the same count
    assert (
        repo.search_of({"weighted_shares": COUNT + 1}, rows) is None
    )  # a later count: not searched yet
    assert repo.search_of({"weighted_shares": None}, rows) is None
    assert repo.search_of(None, rows) is None
    assert repo.search_of({"weighted_shares": COUNT}, []) is None


def test_a_search_is_written_and_read_under_the_data_tenant_only(db):
    """The writer refuses any tenant but the data tenant; a row planted under a workspace's id (raw SQL) is read
    by nobody."""
    sid = _security(db)
    workspace = new_workspace(db, "vendor-filing-search-poison")
    with pytest.raises(ValueError, match="platform data"):
        repo.append_filing_search(
            db,
            security_id=sid,
            searched_count=COUNT,
            searched_text=TEXT,
            cik=CIK,
            status="not_found",
            total_hits=0,
            tenant_id=workspace,
        )
    assert _count(db) == 0
    _insert(db, sid, tenant_id=workspace)
    assert repo.filing_searches(db, [sid]) == {}
