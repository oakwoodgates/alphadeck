"""The converted theme conviction's id: the same in Postgres, in Python and in the seed.

Migration 0213 gave each converted theme entry the id ``md5(thesis_id::text || source_ref)::uuid``. The seed names
that row through ``repositories.thesis_catalyst_repo.theme_entry_id``, so a boot finds it instead of adding a second.
"""

from __future__ import annotations

from pipeline.seed import NUCLEAR_THEME_ENTRY_ID, NUCLEAR_THEME_SOURCE_REF, NUCLEAR_THESIS_ID
from repositories.thesis_catalyst_repo import theme_entry_id


def test_the_seed_names_the_migrations_id():
    assert NUCLEAR_THEME_ENTRY_ID == theme_entry_id(NUCLEAR_THESIS_ID, NUCLEAR_THEME_SOURCE_REF)


def test_postgres_and_python_make_the_same_id(db):
    with db.cursor() as cur:
        cur.execute(
            "SELECT md5(%s::text || %s)::uuid AS u", (NUCLEAR_THESIS_ID, NUCLEAR_THEME_SOURCE_REF)
        )
        assert cur.fetchone()["u"] == NUCLEAR_THEME_ENTRY_ID
    db.rollback()
