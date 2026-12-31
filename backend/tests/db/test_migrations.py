"""The migration files, the runner's skip, and column facts the migrations left in the live schema.

``db/migrate.py`` applies the files in name order and records each name, so every file is ``NNNN_name.sql`` and no
number is used twice. A gap is fine: numbers are never reused or renumbered. A recorded file is never run again.
"""

from __future__ import annotations

import re
from collections import Counter

from db.migrate import MIGRATIONS_DIR, apply_migrations


def test_every_migration_has_its_own_four_digit_number():
    names = sorted(p.name for p in MIGRATIONS_DIR.iterdir() if p.is_file())
    assert names  # the folder was found
    assert [n for n in names if not re.fullmatch(r"\d{4}_[a-z0-9_]+\.sql", n)] == []
    assert [n for n, k in Counter(n[:4] for n in names).items() if k > 1] == []


def _recorded(db) -> int:
    with db.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM schema_migrations")
        return cur.fetchone()["n"]


def test_the_runner_skips_every_file_already_applied(db):
    """Every boot runs the runner over a migrated database: it applies nothing and records nothing."""
    before = _recorded(db)
    assert apply_migrations(db) == []
    assert _recorded(db) == before


def test_signed_off_defaults_to_false_at_the_database(db):
    with db.cursor() as cur:
        cur.execute(
            "SELECT is_nullable, column_default FROM information_schema.columns "
            "WHERE table_schema = current_schema() AND table_name = 'basket_member' "
            "AND column_name = 'signed_off'"
        )
        assert cur.fetchone() == {"is_nullable": "NO", "column_default": "false"}


def test_tenant_has_no_notify_webhook_column(db):
    """The Slack destination belongs to a user (``user_meta``), never to a workspace."""
    with db.cursor() as cur:
        cur.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema = current_schema() AND table_name = 'tenant'"
        )
        columns = {r["column_name"] for r in cur.fetchall()}
    assert "id" in columns  # the table was found
    assert "notify_webhook" not in columns
