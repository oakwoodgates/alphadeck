"""S31 — the CIK LINEAGE (``securities/cik_lineage.py``) and the predecessor-link log (migration 0225,
``repositories/predecessor_link_repo.py``). Direct-input contract tests: the CIKs are placeholders (no claim
about any real company), so each test states the exact state it reads. Both states a successor issuer can be in
are covered: ONE row re-pointed by a T7 adopt (its prior CIK counts without a new confirm) and TWO rows (the new
CIK's row needs a confirmed link)."""

from __future__ import annotations

import uuid

import psycopg
import pytest

from db.session import DEFAULT_TENANT_ID
from repositories import predecessor_link_repo as repo
from repositories.price_feed_repo import RepairConflict
from securities.cik_lineage import cik10, ciks_for, lineage, predecessor_ciks

T = DEFAULT_TENANT_ID
NEW = "0000000222"
OLD = "0000000111"
OTHER = "0000000333"


def _sec(db, ticker: str = "SUCC", cik: str | None = NEW) -> uuid.UUID:
    sid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, cik, valid_from) VALUES (%s, %s, %s, %s, %s)",
            (sid, T, ticker, cik, "2026-01-01"),
        )
    db.commit()
    return sid


def _adopt(db, sid, *, prior: str, new: str) -> uuid.UUID:
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_cik_change (tenant_id, security_id, action, prior_cik, new_cik, prior_values, "
            "new_values, basis) VALUES (%s, %s, 'adopt', %s, %s, '{}', '{}', 'operator:adopt-cik') RETURNING id",
            (T, sid, prior, new),
        )
        cid = cur.fetchone()["id"]
    db.commit()
    return cid


def _count(db) -> int:
    with db.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM security_predecessor")
        return cur.fetchone()["n"]


# --- the pure lineage --------------------------------------------------------------------------------


def test_cik10_pads_and_refuses_what_is_not_a_cik():
    assert cik10("34088") == "0000034088" and cik10(34088) == "0000034088"
    assert cik10("0000034088") == "0000034088"
    assert cik10(None) is None and cik10("") is None and cik10("abc") is None and cik10("0") is None


def test_lineage_puts_the_current_cik_first_verbatim_and_dedups():
    assert lineage(NEW) == (NEW,)  # a name with no predecessor: exactly as before
    assert lineage(NEW, [OLD, "111", NEW, OTHER]) == (NEW, OLD, OTHER)
    assert lineage(None, [OLD]) == ()  # no current CIK: the legs' own guard, no filings


# --- the DB reader -----------------------------------------------------------------------------------


def test_a_name_with_no_adopt_or_link_has_no_predecessor(db):
    sid = _sec(db)
    assert predecessor_ciks(db, [sid]) == {}
    assert ciks_for(db, [sid]) == {sid: (NEW,)}


def test_STATE_A_a_standing_T7_adopt_counts_without_a_new_confirm_and_its_undo_takes_it_out(db):
    """One row re-pointed in place: the adopt's prior CIK is already ratified (the steward's Adopt click)."""
    sid = _sec(db)
    cid = _adopt(db, sid, prior=OLD, new=NEW)
    assert predecessor_ciks(db, [sid]) == {sid: (OLD,)}
    assert ciks_for(db, [sid]) == {sid: (NEW, OLD)}
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_cik_change (tenant_id, security_id, action, prior_cik, new_cik, prior_values, "
            "new_values, basis, undoes) VALUES (%s, %s, 'undo', %s, %s, '{}', '{}', 'operator:undo', %s)",
            (T, sid, NEW, OLD, cid),
        )
    db.commit()
    assert predecessor_ciks(db, [sid]) == {}


def test_STATE_B_a_confirmed_link_joins_the_lineage_and_its_undo_takes_it_out(db):
    """Two rows (the new CIK's row beside the old one): only a confirmed link puts the old CIK in the lineage."""
    sid = _sec(db)
    other = _sec(db, "SUCC", OLD)  # the predecessor's own row: untouched by the link
    link = repo.link(
        db, sid, predecessor_cik="111", expected_successor=NEW, basis="operator:link-predecessor"
    )
    db.commit()
    assert (link.predecessor_cik, link.successor_cik, link.action) == (OLD, NEW, "link")
    assert ciks_for(db, [sid, other]) == {sid: (NEW, OLD), other: (OLD,)}
    assert [s.security_id for s in repo.standing_links(db)] == [sid]

    u = repo.undo(db, link.id, basis="operator:undo")
    db.commit()
    assert u.action == "undo" and u.undoes == link.id
    assert ciks_for(db, [sid]) == {sid: (NEW,)}
    assert repo.standing_links(db) == [] and _count(db) == 2  # the log keeps both rows


# --- the link rules ----------------------------------------------------------------------------------


def test_a_link_is_REFUSED_for_its_own_cik_a_drifted_master_a_standing_predecessor_or_a_bad_value(
    db,
):
    sid = _sec(db)
    with pytest.raises(RepairConflict, match="own CIK"):
        repo.link(db, sid, predecessor_cik=NEW, expected_successor=NEW, basis="b")
    db.rollback()
    with pytest.raises(RepairConflict, match="changed since the pass"):
        repo.link(db, sid, predecessor_cik=OLD, expected_successor=OTHER, basis="b")
    db.rollback()
    with pytest.raises(ValueError):
        repo.link(db, sid, predecessor_cik="not-a-cik", expected_successor=NEW, basis="b")
    with pytest.raises(ValueError):
        repo.link(db, sid, predecessor_cik=OLD, expected_successor=NEW, basis="  ")
    with pytest.raises(LookupError):
        repo.link(db, uuid.uuid4(), predecessor_cik=OLD, expected_successor=NEW, basis="b")
    db.rollback()
    # a standing adopt already names OLD: a link would be a duplicate
    _adopt(db, sid, prior=OLD, new=NEW)
    with pytest.raises(RepairConflict, match="already"):
        repo.link(db, sid, predecessor_cik=OLD, expected_successor=NEW, basis="b")
    db.rollback()
    # a second predecessor is allowed (two successions); the same one twice is not
    repo.link(db, sid, predecessor_cik=OTHER, expected_successor=NEW, basis="b")
    db.commit()
    with pytest.raises(RepairConflict, match="already"):
        repo.link(db, sid, predecessor_cik=OTHER, expected_successor=NEW, basis="b")
    db.rollback()
    assert _count(db) == 1
    assert ciks_for(db, [sid]) == {sid: (NEW, OLD, OTHER)}


def test_an_undo_refuses_twice_and_an_unknown_link(db):
    sid = _sec(db)
    link = repo.link(db, sid, predecessor_cik=OLD, expected_successor=NEW, basis="b")
    db.commit()
    u = repo.undo(db, link.id, basis="operator:undo")
    db.commit()
    with pytest.raises(RepairConflict, match="already undone"):
        repo.undo(db, link.id, basis="operator:undo")
    db.rollback()
    with pytest.raises(LookupError):
        repo.undo(db, u.id, basis="operator:undo")  # an undo row is not a link
    with pytest.raises(LookupError):
        repo.undo(db, uuid.uuid4(), basis="operator:undo")
    db.rollback()
    # once undone, the same predecessor can be linked again (a fresh decision)
    repo.link(db, sid, predecessor_cik=OLD, expected_successor=NEW, basis="b")
    db.commit()
    assert ciks_for(db, [sid]) == {sid: (NEW, OLD)} and _count(db) == 3


def test_the_table_is_append_only_and_an_undo_must_name_a_link_of_the_same_security(db):
    a, b = _sec(db, "AAA"), _sec(db, "BBB", OTHER)
    link = repo.link(db, a, predecessor_cik=OLD, expected_successor=NEW, basis="b")
    db.commit()
    with pytest.raises(psycopg.errors.RaiseException):
        with db.cursor() as cur:
            cur.execute("UPDATE security_predecessor SET basis = 'x' WHERE id = %s", (link.id,))
    db.rollback()
    with pytest.raises(psycopg.errors.RaiseException, match="same security"):
        with db.cursor() as cur:
            cur.execute(
                "INSERT INTO security_predecessor (tenant_id, security_id, action, predecessor_cik, "
                "successor_cik, basis, undoes) VALUES (%s, %s, 'undo', %s, %s, 'x', %s)",
                (T, b, OLD, OTHER, link.id),
            )
    db.rollback()
    with pytest.raises(psycopg.errors.CheckViolation):
        with db.cursor() as cur:
            cur.execute(
                "INSERT INTO security_predecessor (tenant_id, security_id, action, predecessor_cik, "
                "successor_cik, basis) VALUES (%s, %s, 'undo', %s, %s, 'x')",
                (T, a, OLD, NEW),
            )
    db.rollback()
    assert _count(db) == 1
