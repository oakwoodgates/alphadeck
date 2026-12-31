"""What migration 0078 (the founding workspace, ``docs/TENANT_SCOPES.md``) left in the live schema.

- the ``app_user`` trigger refuses a user on the data tenant, on insert and on update;
- every append-only table it moved carries its ``no_update`` trigger;
- the edition children's composite foreign keys are deferrable, and checked at once by default.

DB-backed (the shared ``db`` fixture; skips when Postgres is unreachable). Every write is rolled back.
"""

from __future__ import annotations

import uuid

import psycopg
import pytest

from domain.scopes import DATA_TENANT_ID, FOUNDING_WORKSPACE_ID

_APPEND_ONLY = {
    "calls",
    "call_annotation",
    "operator_decision",
    "edition",
    "edition_event",
    "edition_entry",
    "edition_call",
    "edition_outcome",
    "edition_cause",
    "fact_theme_conviction",
    "fact_term_mentions",
    "fact_spac_match",
    "fact_revenue_mix",
    "fact_cash_burn",
    "fact_shares_outstanding",
    "fact_catalyst",
}
_EDITION_CHILDREN = (
    "edition_event",
    "edition_entry",
    "edition_call",
    "edition_outcome",
    "edition_cause",
)


def test_the_app_user_trigger_refuses_a_user_on_the_data_tenant(db):
    try:
        with db.cursor() as cur:
            with pytest.raises(psycopg.errors.RaiseException, match="not a workspace tenant"):
                cur.execute(
                    "INSERT INTO app_user (id, email, display_name, password_hash, role, workspace_id) "
                    "VALUES (%s, 'nope@example.test', 'Nope', 'x', 'user', %s)",
                    (uuid.uuid4(), DATA_TENANT_ID),
                )
        db.rollback()
        uid = uuid.uuid4()
        with db.cursor() as cur:
            cur.execute(
                "INSERT INTO app_user (id, email, display_name, password_hash, role, workspace_id) "
                "VALUES (%s, %s, 'Ok', 'x', 'user', %s)",
                (uid, f"ok-{uid}@example.test", FOUNDING_WORKSPACE_ID),
            )
            # an UPDATE onto the data tenant is refused too
            with pytest.raises(psycopg.errors.RaiseException, match="not a workspace tenant"):
                cur.execute(
                    "UPDATE app_user SET workspace_id = %s WHERE id = %s", (DATA_TENANT_ID, uid)
                )
    finally:
        db.rollback()


def test_every_append_only_table_carries_an_enabled_no_update_trigger(db):
    with db.cursor() as cur:
        # tgtype bit 16 = UPDATE; tgenabled 'D' = disabled
        cur.execute(
            "SELECT c.relname FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid "
            "WHERE t.tgname = 'no_update' AND (t.tgtype & 16) <> 0 AND t.tgenabled <> 'D' "
            "AND c.relname = ANY(%s)",
            (sorted(_APPEND_ONLY),),
        )
        assert {r["relname"] for r in cur.fetchall()} == _APPEND_ONLY
    db.rollback()


def test_the_edition_childrens_foreign_keys_are_deferrable_and_immediate_by_default(db):
    names = [f"{t}_edition_id_tenant_id_fkey" for t in _EDITION_CHILDREN]
    with db.cursor() as cur:
        cur.execute(
            "SELECT conname, condeferrable, condeferred FROM pg_constraint WHERE conname = ANY(%s)",
            (names,),
        )
        got = {r["conname"]: (r["condeferrable"], r["condeferred"]) for r in cur.fetchall()}
    assert got == {name: (True, False) for name in names}
    db.rollback()
