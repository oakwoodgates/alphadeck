"""The model routing store (migration 0237, ``repositories/llm_route_repo.py``): append-only, newest row wins.

Every count is a ``count(*)`` of the table, never the read under test. DB-backed.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import psycopg
import pytest

from domain.scopes import UNSCOPED_TABLES, owner_of
from repositories import llm_route_repo

STEWARD = uuid4()


def _count(db) -> int:
    with db.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM llm_seam_route")
        return int(cur.fetchone()["n"])


@pytest.fixture
def clean(db):
    with db.cursor() as cur:
        cur.execute("TRUNCATE llm_seam_route")
    db.commit()
    yield db
    db.rollback()
    with db.cursor() as cur:
        cur.execute("TRUNCATE llm_seam_route")
    db.commit()


def _put(db, seam: str, setting: str | None, *, max_tokens: int | None = None, at=None):
    """Append through the repository, or, with ``at``, insert the row with that stamp (rows of one transaction share
    ``now()``, so the order is pinned by stamp, never left to the id)."""
    if at is None:
        return llm_route_repo.append(
            db, seam=seam, model_setting=setting, max_tokens=max_tokens, set_by=STEWARD, note=None
        )
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO llm_seam_route (seam, model_setting, max_tokens, set_by, recorded_at) "
            "VALUES (%s, %s, %s, %s, %s)",
            (seam, setting, max_tokens, STEWARD, at),
        )


def test_the_table_is_platform_wide_configuration():
    assert UNSCOPED_TABLES["llm_seam_route"] == "platform"
    assert owner_of("llm_seam_route") == "platform"


def test_every_switch_and_clear_appends_a_row_and_the_newest_wins(clean):
    db = clean
    t0 = datetime(2026, 12, 1, tzinfo=UTC)
    assert llm_route_repo.latest(db, "keyword") is None
    _put(db, "keyword", "openai:m1", at=t0)
    _put(db, "keyword", "anthropic:m2", max_tokens=900, at=t0 + timedelta(minutes=1))
    _put(db, "decompose", "openai:m3", at=t0 + timedelta(minutes=2))
    assert _count(db) == 3
    got = llm_route_repo.latest(db, "keyword")
    assert (got.model_setting, got.max_tokens, got.set_by) == ("anthropic:m2", 900, STEWARD)
    _put(db, "keyword", None, at=t0 + timedelta(minutes=3))
    assert _count(db) == 4  # a clear is a row, never a delete
    assert llm_route_repo.latest(db, "keyword").model_setting is None
    per = llm_route_repo.latest_per_seam(db)
    assert per["keyword"].model_setting is None and per["decompose"].model_setting == "openai:m3"
    hist = llm_route_repo.history(db, 3)
    assert [h.seam for h in hist] == ["keyword", "decompose", "keyword"]
    assert hist[0].set_by_email is None  # no account row: the readout falls back to the id


def test_a_row_cannot_be_updated(clean):
    db = clean
    row = _put(db, "flag", "openai:m")
    db.commit()
    with pytest.raises(psycopg.errors.RaiseException), db.cursor() as cur:
        cur.execute("UPDATE llm_seam_route SET note = 'x' WHERE id = %s", (row.id,))
    db.rollback()
    assert _count(db) == 1


def test_a_clear_carries_no_ceiling(clean):
    with pytest.raises(psycopg.errors.CheckViolation):
        _put(clean, "flag", None, max_tokens=100)


def test_a_rows_model_check_is_stored_at_insert(clean):
    db = clean
    row = llm_route_repo.append(
        db,
        seam="keyword",
        model_setting="openai:m",
        max_tokens=None,
        set_by=STEWARD,
        note=None,
        model_check="unverified",
        model_check_detail="No key set for this provider.",
    )
    assert (row.model_check, row.model_check_detail) == (
        "unverified",
        "No key set for this provider.",
    )
    assert _count(db) == 1
    got = llm_route_repo.latest(db, "keyword")
    assert (got.model_check, got.model_check_detail) == (row.model_check, row.model_check_detail)
    assert _put(db, "flag", "openai:m").model_check is None  # not checked


@pytest.mark.parametrize(
    ("setting", "check", "detail"),
    [
        ("openai:m", "not_found", "x"),  # a not-found route is never stored
        ("openai:m", "maybe", None),
        ("openai:m", None, "a detail without a status"),
        (None, "found", None),  # a clear carries no check
        ("openai:m", "found", "x" * 401),
    ],
)
def test_the_table_refuses_a_check_out_of_shape(clean, setting, check, detail):
    with pytest.raises(psycopg.errors.CheckViolation):
        llm_route_repo.append(
            clean,
            seam="flag",
            model_setting=setting,
            max_tokens=None,
            set_by=STEWARD,
            note=None,
            model_check=check,
            model_check_detail=detail,
        )
    clean.rollback()
    assert _count(clean) == 0
