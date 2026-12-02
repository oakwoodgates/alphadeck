"""The split list's store (migration 0052) — append-only for real, the as-of read on both clocks, and every
operator verb with its inverse. Every count below is ``count(*)`` of the TABLE, not of the read (the read
dedups, so a duplicate append would hide behind it). The versions are the matcher's verdicts on REAL
Massive.com rows and REAL filings (``tests/fixtures/splits``). DB-backed."""

from __future__ import annotations

import uuid
from datetime import date, timedelta
from decimal import Decimal

import psycopg
import pytest

from db.clock import db_now
from db.session import DEFAULT_TENANT_ID
from domain.splits import (
    STATUS_ANNOUNCED,
    STATUS_CONFIRMED,
    STATUS_NEEDS_REVIEW,
    STATUS_REJECTED,
    STATUS_REVOKED,
    VIA_AUTO,
    VIA_OPERATOR,
    PolygonEvidence,
    decide,
)
from repositories import split_repo
from repositories.split_repo import SplitConflict
from tests.domain.test_splits import sec
from tests.split_fixtures import polygon_row, v1_row
from tests.workspaces import new_workspace

ASOF = date(2026, 10, 20)
OTHER_TENANT = uuid.UUID("00000000-0000-0000-0000-0000000005b1")


def _security(db, ticker: str, tenant=DEFAULT_TENANT_ID) -> uuid.UUID:
    sid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, valid_from) VALUES (%s, %s, %s, %s)",
            (sid, tenant, ticker, "2025-01-01"),
        )
    db.commit()
    return sid


def _append(db, sid, decision, *, tenant=DEFAULT_TENANT_ID):
    v = split_repo.append_version(
        db,
        tenant_id=tenant,
        security_id=sid,
        key_date=decision.key_date,
        values=split_repo.decision_values(decision),
        action=split_repo.ACTION_BACKFILL,
        author=split_repo.AUTHOR_BACKFILL,
    )
    db.commit()
    return v


def _btoc():
    return decide(
        polygon_row("BTOC", "2026-10-15"),
        [sec("0001213900-26-108468.txt", form="8-K", filed="2026-10-09")],
        asof=ASOF,
    )


def _wnrs():
    return decide(
        polygon_row("WNRS", "2026-05-13"),
        [sec("WNRS_1aa.htm", form="1-A/A", filed="2026-04-14", accession="0001493152-26-016607")],
        asof=ASOF,
    )


def _n(db) -> int:
    return split_repo.count_rows(db)


def test_a_version_is_stored_with_both_clocks_and_a_derived_factor(db):
    sid = _security(db, "BTOC")
    v = _append(db, sid, _btoc())
    assert (v.status, v.confirmed_via, v.ratio_from, v.ratio_to) == (
        STATUS_CONFIRMED,
        VIA_AUTO,
        Decimal(16),
        Decimal(1),
    )
    assert v.price_factor == 16  # derived by the DB, old / new
    assert v.valid_from == date(2026, 10, 9)  # public on the 8-K's filing date
    assert v.recorded_at.tzinfo is not None  # the DB's now(), never passed in
    assert "Beginning with the opening of trading on October 15, 2026" in v.sec_passage
    assert (v.polygon_split_from, v.polygon_execution_date) == (Decimal(16), date(2026, 10, 15))


def test_update_and_delete_both_raise_and_the_table_is_unchanged(db):
    sid = _security(db, "BTOC")
    v = _append(db, sid, _btoc())
    with pytest.raises(psycopg.errors.RaiseException, match="append-only"):
        with db.cursor() as cur:
            cur.execute("UPDATE security_split SET note = 'x' WHERE id = %s", (v.id,))
    db.rollback()
    with pytest.raises(psycopg.errors.RaiseException, match="append-only"):
        with db.cursor() as cur:
            cur.execute("DELETE FROM security_split WHERE id = %s", (v.id,))
    db.rollback()
    assert _n(db) == 1
    assert split_repo.get_version(db, v.id).note == v.note


def test_the_natural_key_carries_the_security_and_the_version_stamp(db):
    """Two versions of ONE split in one transaction share now() and collide; the same key date on two
    securities (one filing stored per security scope) does not."""
    a, b = _security(db, "BTOC"), _security(db, "BTOC2")
    d = _btoc()
    vals = split_repo.decision_values(d)
    kw = dict(key_date=d.key_date, values=vals, action="backfill", author="system:backfill_splits")
    split_repo.append_version(db, tenant_id=DEFAULT_TENANT_ID, security_id=a, **kw)
    split_repo.append_version(db, tenant_id=DEFAULT_TENANT_ID, security_id=b, **kw)
    with pytest.raises(psycopg.errors.UniqueViolation):
        split_repo.append_version(db, tenant_id=DEFAULT_TENANT_ID, security_id=a, **kw)
    db.rollback()
    assert _n(db) == 0


def test_the_as_of_read_honors_both_clocks(db):
    sid = _security(db, "WNRS")
    v1 = _append(db, sid, _wnrs())
    between = db_now(db)  # the DB clock (the one-clock rule), in its own transaction
    db.commit()
    rejected = split_repo.reject(db, v1.id, tenant_id=DEFAULT_TENANT_ID)
    db.commit()
    assert rejected.recorded_at > v1.recorded_at
    # transaction time: pinned before the reject, the read sees the backfill's version
    early = split_repo.latest_versions(db, tenant_id=DEFAULT_TENANT_ID, known_at=between)
    assert [x.id for x in early] == [v1.id]
    now = split_repo.latest_versions(db, tenant_id=DEFAULT_TENANT_ID)
    assert [x.status for x in now] == [STATUS_REJECTED]
    # nothing is visible before it was recorded
    before = v1.recorded_at - timedelta(seconds=1)
    assert split_repo.latest_versions(db, tenant_id=DEFAULT_TENANT_ID, known_at=before) == []
    # valid time: publicly known only from valid_from — the 1-A/A's filing day (it states the 1:300 split,
    # "pending FINRA", a month before Massive.com's market date)
    assert v1.valid_from == date(2026, 4, 14)
    assert split_repo.latest_versions(db, tenant_id=DEFAULT_TENANT_ID, asof=date(2026, 4, 13)) == []
    assert (
        len(split_repo.latest_versions(db, tenant_id=DEFAULT_TENANT_ID, asof=date(2026, 4, 14)))
        == 1
    )


def test_a_tenant_reads_only_its_own_splits(db):
    new_workspace(db, "split-test", workspace_id=OTHER_TENANT)
    mine = _security(db, "BTOC")
    theirs = _security(db, "BTOC", tenant=OTHER_TENANT)
    _append(db, mine, _btoc())
    _append(db, theirs, _btoc(), tenant=OTHER_TENANT)
    assert {v.security_id for v in split_repo.latest_versions(db, tenant_id=DEFAULT_TENANT_ID)} == {
        mine
    }
    assert {v.security_id for v in split_repo.latest_versions(db, tenant_id=OTHER_TENANT)} == {
        theirs
    }


def test_confirm_polygon_then_revoke_then_restore_is_exact(db):
    sid = _security(db, "WNRS")
    v1 = _append(db, sid, _wnrs())
    assert split_repo.confirm_options(v1) == ["polygon"]  # the 1-A/A states no date: one option
    assert split_repo.allowed_actions(v1) == ["confirm:polygon", "reject"]
    c = split_repo.confirm(db, v1.id, source="polygon", tenant_id=DEFAULT_TENANT_ID, today=ASOF)
    db.commit()
    assert (c.status, c.confirmed_via, c.value_source, c.author, c.action) == (
        STATUS_CONFIRMED,
        VIA_OPERATOR,
        "polygon",
        "operator",
        "confirm",
    )
    assert (c.ratio_from, c.effective_date) == (Decimal(300), date(2026, 5, 13))
    assert _n(db) == 2
    r = split_repo.revoke(db, c.id, tenant_id=DEFAULT_TENANT_ID)
    db.commit()
    assert r.status == STATUS_REVOKED and split_repo.prior_status(db, r) == STATUS_CONFIRMED
    back = split_repo.restore(db, r.id, tenant_id=DEFAULT_TENANT_ID)
    db.commit()
    assert back.content() == c.content()  # EXACTLY the state the revoke replaced
    assert _n(db) == 4  # every verb one version; nothing updated, nothing deleted


def test_reject_then_restore_returns_to_review(db):
    sid = _security(db, "WNRS")
    v1 = _append(db, sid, _wnrs())
    rj = split_repo.reject(db, v1.id, tenant_id=DEFAULT_TENANT_ID)
    db.commit()
    assert rj.status == STATUS_REJECTED and split_repo.allowed_actions(rj) == ["restore"]
    back = split_repo.restore(db, rj.id, tenant_id=DEFAULT_TENANT_ID)
    db.commit()
    assert back.status == STATUS_NEEDS_REVIEW and back.content() == v1.content()
    assert _n(db) == 3


def test_a_stale_click_or_a_wrong_status_is_refused(db):
    sid = _security(db, "WNRS")
    v1 = _append(db, sid, _wnrs())
    rj = split_repo.reject(db, v1.id, tenant_id=DEFAULT_TENANT_ID)
    db.commit()
    with pytest.raises(SplitConflict, match="changed since you looked"):
        split_repo.confirm(db, v1.id, source="polygon", tenant_id=DEFAULT_TENANT_ID, today=ASOF)
    db.rollback()
    btoc = _append(db, _security(db, "BTOC"), _btoc())
    with pytest.raises(SplitConflict, match="revoke a confirmed split instead"):
        split_repo.reject(db, btoc.id, tenant_id=DEFAULT_TENANT_ID)
    db.rollback()
    with pytest.raises(SplitConflict, match="only a confirmed split can be revoked"):
        split_repo.revoke(db, rj.id, tenant_id=DEFAULT_TENANT_ID)
    db.rollback()
    with pytest.raises(LookupError):
        split_repo.reject(db, uuid.uuid4(), tenant_id=DEFAULT_TENANT_ID)
    db.rollback()
    assert _n(db) == 3


def test_confirming_a_source_that_states_no_date_is_refused(db):
    sid = _security(db, "WNRS")
    v1 = _append(db, sid, _wnrs())
    with pytest.raises(SplitConflict, match="SEC states no complete ratio and date"):
        split_repo.confirm(db, v1.id, source="sec", tenant_id=DEFAULT_TENANT_ID, today=ASOF)
    db.rollback()
    assert _n(db) == 1


def test_a_future_first_session_confirms_as_announced(db):
    sid = _security(db, "WNRS")
    v1 = _append(db, sid, _wnrs())
    c = split_repo.confirm(
        db, v1.id, source="polygon", tenant_id=DEFAULT_TENANT_ID, today=date(2026, 5, 12)
    )
    db.commit()
    assert c.status == STATUS_ANNOUNCED and c.confirmed_via == VIA_OPERATOR
    assert split_repo.allowed_actions(c) == ["reject"]


def test_every_verb_moves_the_companys_change_stamp(db):
    """``append_version`` (and so confirm / reject / revoke / restore) moves the company's change stamp in the
    same transaction (``db.change_stamp``: the dashboards' cache drops that company's pieces)."""
    from db.change_stamp import stamp_map

    def seq():
        got = stamp_map(db).get(sid)
        db.rollback()
        return got

    sid = _security(db, "WNRS")
    other = _security(db, "BTOC")
    assert seq() is None
    v1 = _append(db, sid, _wnrs())
    seen = [seq()]
    c = split_repo.confirm(db, v1.id, source="polygon", tenant_id=DEFAULT_TENANT_ID, today=ASOF)
    db.commit()
    seen.append(seq())
    r = split_repo.revoke(db, c.id, tenant_id=DEFAULT_TENANT_ID)
    db.commit()
    seen.append(seq())
    rs = split_repo.restore(db, r.id, tenant_id=DEFAULT_TENANT_ID)
    db.commit()
    seen.append(seq())
    split_repo.revoke(db, rs.id, tenant_id=DEFAULT_TENANT_ID)
    db.commit()
    seen.append(seq())
    assert None not in seen and seen == sorted(set(seen))  # each verb drew a new, later seq
    assert stamp_map(db).get(other) is None  # only that company
    db.rollback()


def test_reject_moves_the_companys_change_stamp(db):
    from db.change_stamp import stamp_map

    sid = _security(db, "WNRS")
    v1 = _append(db, sid, _wnrs())
    before = stamp_map(db)[sid]
    split_repo.reject(db, v1.id, tenant_id=DEFAULT_TENANT_ID)
    db.commit()
    assert stamp_map(db)[sid] > before
    db.rollback()


# --- D3: the steward's cited values (migration 0215, platform fixes W2-1) ---------------------------------------

CITED = "https://example.test/wnrs/1-a-a"


def _steward(db, version_id, **over):
    kw = {
        "ratio_from": Decimal(300),
        "ratio_to": Decimal(2),
        "first_session": date(2026, 5, 13),
        "cited_url": CITED,
        "note": "the offering circular's own words",
        "tape_why": None,
        "override_tape": False,
        "tenant_id": DEFAULT_TENANT_ID,
        "today": ASOF,
    }
    kw.update(over)
    return split_repo.confirm_steward(db, version_id, **kw)


def test_a_system_versions_content_is_unchanged_by_the_steward_columns(db):
    """A system version carries NULL in both 0215 columns, and its content still equals the matcher's decision —
    the compare a re-run makes to decide "unchanged" (``content_of(decision_values(d))``)."""
    sid = _security(db, "BTOC")
    for d in (_btoc(), _wnrs()):
        v = _append(db, sid, d)
        assert (v.cited_url, v.tape_override) == (None, None)
        assert split_repo.content_of(split_repo.decision_values(d)) == v.content()
    assert split_repo.CONTENT_COLUMNS[-2:] == ("cited_url", "tape_override")


def test_confirm_steward_stores_the_cited_values_and_revoke_restore_is_exact(db):
    sid = _security(db, "WNRS")
    v1 = _append(db, sid, _wnrs())
    c = _steward(db, v1.id)
    db.commit()
    assert (c.status, c.confirmed_via, c.value_source, c.author, c.action) == (
        STATUS_CONFIRMED,
        VIA_OPERATOR,
        split_repo.SOURCE_STEWARD,
        "operator",
        "confirm",
    )
    assert (c.ratio_from, c.ratio_to, c.price_factor, c.effective_date) == (
        Decimal(300),
        Decimal(2),
        150,
        date(2026, 5, 13),
    )
    assert (c.cited_url, c.tape_override, c.note) == (
        CITED,
        False,
        "the offering circular's own words",
    )
    # the evidence the split carried rides on: Massive.com's row and the 1-A/A
    assert (c.polygon_split_from, c.sec_accession) == (v1.polygon_split_from, v1.sec_accession)
    assert split_repo.allowed_actions(c) == ["revoke"]
    r = split_repo.revoke(db, c.id, tenant_id=DEFAULT_TENANT_ID)
    db.commit()
    assert (r.status, r.cited_url, r.value_source) == (STATUS_REVOKED, CITED, "steward")
    back = split_repo.restore(db, r.id, tenant_id=DEFAULT_TENANT_ID)
    db.commit()
    assert back.content() == c.content()  # the citation and the override come back with it
    assert _n(db) == 4


def test_confirm_steward_needs_the_tape_or_an_override(db):
    sid = _security(db, "WNRS")
    v1 = _append(db, sid, _wnrs())
    why = "the tape steps x4.53 on 2026-05-13, not within x1.65 of the entered x150"
    with pytest.raises(SplitConflict, match="the tape steps x4.53"):
        _steward(db, v1.id, tape_why=why)
    db.rollback()
    assert _n(db) == 1
    c = _steward(db, v1.id, tape_why=why, override_tape=True)
    db.commit()
    assert (c.status, c.tape_override) == (STATUS_CONFIRMED, True)


def test_confirm_steward_refusals_write_nothing(db):
    sid = _security(db, "WNRS")
    v1 = _append(db, sid, _wnrs())
    btoc = _append(db, sid, _btoc())  # another LIVE split of the same security, on 2026-10-15
    with pytest.raises(SplitConflict, match="already listed on 2026-10-15"):
        _steward(db, v1.id, first_session=date(2026, 10, 15))
    db.rollback()
    with pytest.raises(SplitConflict, match="only a split that needs review"):
        _steward(db, btoc.id)
    db.rollback()
    with pytest.raises(ValueError, match="not a split ratio"):
        _steward(db, v1.id, ratio_to=Decimal(300))
    db.rollback()
    with pytest.raises(ValueError, match="cited URL"):
        _steward(db, v1.id, cited_url="")
    db.rollback()
    with pytest.raises(LookupError):
        _steward(db, uuid.uuid4())
    db.rollback()
    rj = split_repo.reject(db, v1.id, tenant_id=DEFAULT_TENANT_ID)
    db.commit()
    with pytest.raises(SplitConflict, match="changed since you looked"):
        _steward(db, v1.id)
    db.rollback()
    assert rj.status == STATUS_REJECTED and _n(db) == 3


def test_confirm_steward_ahead_of_the_first_session_is_announced(db):
    sid = _security(db, "WNRS")
    v1 = _append(db, sid, _wnrs())
    c = _steward(db, v1.id, today=date(2026, 5, 12), tape_why="no stored bar", override_tape=True)
    db.commit()
    assert (c.status, c.value_source, c.tape_override) == (STATUS_ANNOUNCED, "steward", True)


def test_a_source_confirm_carries_no_citation(db):
    sid = _security(db, "WNRS")
    v1 = _append(db, sid, _wnrs())
    c = split_repo.confirm(db, v1.id, source="polygon", tenant_id=DEFAULT_TENANT_ID, today=ASOF)
    db.commit()
    assert (c.value_source, c.cited_url, c.tape_override) == ("polygon", None, None)


# --- D2 (platform fixes W2-3): a split the system set aside as a distribution restores to review ------------


def _scco(*, cap: Decimal | None = Decimal("1.5")):
    """SCCO's 2026-08-11 stock dividend as Massive.com lists it (1 -> 1.012), no SEC filing: set aside under D2."""
    poly = PolygonEvidence("E-scco", "SCCO", date(2026, 8, 11), Decimal(1), Decimal("1.012"))
    return decide(poly, [], asof=ASOF, distribution_max_factor=cap)


def test_a_split_born_set_aside_restores_to_review_with_its_evidence(db):
    sid = _security(db, "SCCO")
    v = split_repo.append_version(
        db,
        tenant_id=DEFAULT_TENANT_ID,
        security_id=sid,
        key_date=date(2026, 8, 11),
        values=split_repo.decision_values(_scco()),
        action=split_repo.ACTION_DETECT,
        author=split_repo.AUTHOR_DETECT,
    )
    db.commit()
    assert v.status == STATUS_REJECTED and split_repo.is_auto_set_aside(v)
    # its ONLY version: before D2 a restore had nothing to return to (409); now it goes back to review
    assert split_repo.allowed_actions(v) == ["restore"]
    assert split_repo.prior_status(db, v) == STATUS_NEEDS_REVIEW
    back = split_repo.restore(db, v.id, tenant_id=DEFAULT_TENANT_ID)
    db.commit()
    assert (back.status, back.confirmed_via, back.value_source, back.author, back.action) == (
        STATUS_NEEDS_REVIEW,
        None,
        "polygon",
        "operator",
        "restore",
    )
    keep = (
        "ratio_from",
        "ratio_to",
        "effective_date",
        "polygon_id",
        "polygon_split_to",
        "note",
        "valid_from",
    )
    assert all(getattr(back, c) == getattr(v, c) for c in keep)
    assert not split_repo.is_auto_set_aside(back)
    assert split_repo.allowed_actions(back) == ["confirm:polygon", "reject"]
    assert _n(db) == 2
    # the steward's own reject of it later is an ordinary one: restore returns the version before it
    rj = split_repo.reject(db, back.id, tenant_id=DEFAULT_TENANT_ID)
    db.commit()
    assert (
        not split_repo.is_auto_set_aside(rj)
        and split_repo.prior_status(db, rj) == STATUS_NEEDS_REVIEW
    )


def test_a_set_aside_re_decided_from_review_restores_to_review_with_its_newest_evidence(db):
    sid = _security(db, "SCCO")
    _append(db, sid, _scco(cap=None))  # the backfill's needs-review version, before D2
    v = _append(db, sid, _scco())  # the backfill's re-run sets it aside
    assert split_repo.prior_status(db, v) == STATUS_NEEDS_REVIEW
    back = split_repo.restore(db, v.id, tenant_id=DEFAULT_TENANT_ID)
    db.commit()
    assert back.status == STATUS_NEEDS_REVIEW and back.note == v.note and _n(db) == 3


def test_only_a_system_rejection_is_an_automatic_set_aside(db):
    sid = _security(db, "WNRS")
    rj = split_repo.reject(db, _append(db, sid, _wnrs()).id, tenant_id=DEFAULT_TENANT_ID)
    db.commit()
    assert rj.status == STATUS_REJECTED and not split_repo.is_auto_set_aside(rj)


# --- W6-1: Massive.com's label is EVIDENCE on a version (migration 0216), never its content -----------------------


def _btoc_v1():
    """BTOC decided on the v1 reader's row: the same values as ``_btoc``, plus the label ``reverse_split``."""
    return decide(
        v1_row("BTOC", "2026-10-15"),
        [sec("0001213900-26-108468.txt", form="8-K", filed="2026-10-09")],
        asof=ASOF,
    )


def _wnrs_v1():
    return decide(
        v1_row("WNRS", "2026-05-13"),
        [sec("WNRS_1aa.htm", form="1-A/A", filed="2026-04-14", accession="0001493152-26-016607")],
        asof=ASOF,
    )


def test_the_label_is_written_and_read_but_is_never_content(db):
    sid = _security(db, "BTOC")
    d = _btoc_v1()
    assert d.polygon.adjustment_type == "reverse_split"
    v = _append(db, sid, d)
    assert v.polygon_adjustment_type == "reverse_split"
    assert split_repo.decision_values(d)["polygon_adjustment_type"] == "reverse_split"
    assert split_repo.EVIDENCE_COLUMNS == ("polygon_adjustment_type",)
    assert "polygon_adjustment_type" not in split_repo.CONTENT_COLUMNS
    # a label-only difference is the SAME content: the v3 reader's unlabelled decision equals the stored version
    assert split_repo.content_of(split_repo.decision_values(_btoc())) == v.content()
    assert split_repo.content_of(split_repo.decision_values(d)) == v.content()


def test_confirm_reject_restore_revoke_and_cited_values_carry_the_label(db):
    sid = _security(db, "WNRS")
    v1 = _append(db, sid, _wnrs_v1())
    rj = split_repo.reject(db, v1.id, tenant_id=DEFAULT_TENANT_ID)
    db.commit()
    back = split_repo.restore(db, rj.id, tenant_id=DEFAULT_TENANT_ID)
    db.commit()
    c = split_repo.confirm(db, back.id, source="polygon", tenant_id=DEFAULT_TENANT_ID, today=ASOF)
    db.commit()
    r = split_repo.revoke(db, c.id, tenant_id=DEFAULT_TENANT_ID)
    db.commit()
    again = split_repo.restore(db, r.id, tenant_id=DEFAULT_TENANT_ID)
    db.commit()
    chain = [v1, rj, back, c, r, again]
    assert [v.status for v in chain] == [
        STATUS_NEEDS_REVIEW,
        STATUS_REJECTED,
        STATUS_NEEDS_REVIEW,
        STATUS_CONFIRMED,
        STATUS_REVOKED,
        STATUS_CONFIRMED,
    ]
    assert {v.polygon_adjustment_type for v in chain} == {"reverse_split"}
    assert _n(db) == 6
    other = _append(db, _security(db, "WNRS2"), _wnrs_v1())
    cited = _steward(db, other.id)
    db.commit()
    assert (cited.value_source, cited.polygon_adjustment_type) == ("steward", "reverse_split")


def test_a_rerun_whose_only_difference_is_the_label_is_unchanged(db):
    """The backfill re-versions EVERY backfill-authored split whose content changed, confirmed ones included
    (``plan_against_stored``): a stored split with no label (the v3 reader's) and tonight's labelled decision plan
    UNCHANGED — and the reverse (a labelled row, a v3 fallback night) too. Nothing is appended for a label.
    """
    from pipeline import backfill_splits as bf

    for stored_d, tonight in ((_btoc(), _btoc_v1()), (_btoc_v1(), _btoc())):
        labels = {stored_d.polygon.adjustment_type, tonight.polygon.adjustment_type}
        assert labels == {None, "reverse_split"}  # the two differ in the label only
        sid = _security(db, "BTOC")
        v = _append(db, sid, stored_d)
        assert v.status == STATUS_CONFIRMED and v.author == split_repo.AUTHOR_BACKFILL
        m = bf.Member(DEFAULT_TENANT_ID, sid, "BTOC", None, None)
        p = bf.PlannedSplit(member=m, decision=tonight, stored=None, action=bf.APPEND)
        bf.plan_against_stored([p], {sid: [v]})
        assert (p.action, p.changed, p.stored.id) == (bf.UNCHANGED, (), v.id)
    assert _n(db) == 2


# --- F2-1: the steward ADDS a split no source lists (migration 0219, framework completion) -----------------------

ADD_URL = "https://example.test/vrm/8-k"
VRM_8K = "0001193125-25-000195"
VRM_REASON = "1-for-5 reverse split stated, but no first-session or effective date stated"
VRM_SESSION = date(2025, 1, 15)
ADDED = "Added by the steward: no source lists this split."


def _filing(**over) -> dict:
    """An unplaced filing as the router copies it from the unplaced read: VRM's 8-K, filed 2025-01-02, stating a
    1-for-5 reverse split with no date."""
    return {
        "accession": VRM_8K,
        "form": "8-K",
        "filed": date(2025, 1, 2),
        "url": "https://www.sec.gov/Archives/edgar/data/1580864/000119312525000195/",
        "document": "d913424d8k.htm",
        "passage": "a 1-for-5 reverse stock split of the Company's common stock",
        "ratio_from": Decimal(5),
        "ratio_to": Decimal(1),
        "reason": VRM_REASON,
        **over,
    }


def _jump(**over) -> dict:
    """A released split-shaped jump as the router copies it from the \"is this real?\" list."""
    return {"step_date": VRM_SESSION, "step": 4.87, **over}


def _add(db, sid, **over):
    kw = {
        "tenant_id": DEFAULT_TENANT_ID,
        "security_id": sid,
        "ratio_from": Decimal(5),
        "ratio_to": Decimal(1),
        "first_session": VRM_SESSION,
        "cited_url": ADD_URL,
        "note": None,
        "tape_why": None,
        "override_tape": False,
        "today": ASOF,
        "near_days": 45,
        "source_filing": _filing(),
    }
    kw.update(over)
    return split_repo.add_steward(db, **kw)


def _listed(db, sid, key: date, ratio_from, ratio_to, *, status=STATUS_CONFIRMED, effective=None):
    """One split on the list, as the nightly wrote it. Commits."""
    v = split_repo.append_version(
        db,
        tenant_id=DEFAULT_TENANT_ID,
        security_id=sid,
        key_date=key,
        values={
            "effective_date": effective or key,
            "ratio_from": ratio_from,
            "ratio_to": ratio_to,
            "status": status,
            "confirmed_via": "auto:sec+polygon" if status == STATUS_CONFIRMED else None,
            "value_source": "sec",
            "valid_from": key,
        },
        action=split_repo.ACTION_DETECT,
        author=split_repo.AUTHOR_DETECT,
    )
    db.commit()
    return v


def test_an_added_split_carries_the_stewards_cited_values_and_the_filing_it_came_from(db):
    sid = _security(db, "VRM")
    v = _add(db, sid)
    db.commit()
    assert (v.status, v.confirmed_via, v.value_source, v.author, v.action) == (
        STATUS_CONFIRMED,  # its first session is past
        VIA_OPERATOR,
        split_repo.SOURCE_STEWARD,
        "operator",
        split_repo.ACTION_ADD,
    )
    assert split_repo.ACTION_ADD == "add"
    assert (v.key_date, v.effective_date, v.ratio_from, v.ratio_to, v.price_factor) == (
        VRM_SESSION,
        VRM_SESSION,
        Decimal(5),
        Decimal(1),
        5,
    )
    assert (v.cited_url, v.tape_override) == (ADD_URL, False)
    f = _filing()
    assert (v.sec_accession, v.sec_form, v.sec_filed, v.sec_url, v.sec_document, v.sec_passage) == (
        VRM_8K,
        "8-K",
        date(2025, 1, 2),
        f["url"],
        f["document"],
        f["passage"],
    )
    assert (v.sec_ratio_from, v.sec_ratio_to, v.sec_abstain_reason) == (5, 1, VRM_REASON)
    assert (v.sec_effective_date, v.sec_date_kind, v.polygon_id, v.polygon_split_from) == (
        None,
    ) * 4
    assert v.note == f"{ADDED} From 8-K {VRM_8K} filed 2025-01-02: {VRM_REASON}."
    # the filing states the same exact ratio: the split is public from the filing's day, never later
    assert v.valid_from == date(2025, 1, 2)
    assert split_repo.allowed_actions(v) == ["revoke"]
    assert _n(db) == 1


def test_an_added_split_whose_first_session_is_ahead_is_announced(db):
    sid = _security(db, "VRM")
    v = _add(db, sid, today=date(2025, 1, 14), note="the 8-K/A's own words")
    db.commit()
    assert (v.status, v.confirmed_via, v.value_source, v.note) == (
        STATUS_ANNOUNCED,
        VIA_OPERATOR,
        "steward",
        "the 8-K/A's own words",  # the steward's note, when given
    )
    assert split_repo.allowed_actions(v) == ["reject"]


def test_an_added_split_needs_the_tape_or_an_override(db):
    sid = _security(db, "VRM")
    why = "no stored bar on 2025-01-15 (with one in the 14 days before it) to read"
    with pytest.raises(SplitConflict, match="no stored bar on 2025-01-15"):
        _add(db, sid, tape_why=why)
    db.rollback()
    assert _n(db) == 0
    v = _add(db, sid, tape_why=why, override_tape=True)
    db.commit()
    assert (v.status, v.tape_override) == (STATUS_CONFIRMED, True)


@pytest.mark.parametrize(
    "over,valid_from",
    [
        ({}, date(2025, 1, 2)),  # the filing states the same ratio, filed before: its filing day
        # the same exact ratio written another way (10 -> 2 == 5 -> 1)
        ({"source_filing": _filing(ratio_from=Decimal(10), ratio_to=Decimal(2))}, date(2025, 1, 2)),
        # the same ratio, filed AFTER the first session (a filing about a past split): the first session
        ({"source_filing": _filing(filed=date(2025, 1, 20))}, VRM_SESSION),
        # another ratio than the steward's: the first session (never early)
        ({"source_filing": _filing(ratio_from=Decimal(4))}, VRM_SESSION),
        # no ratio stated
        ({"source_filing": _filing(ratio_from=None, ratio_to=None)}, VRM_SESSION),
        # from a jump: the first session
        ({"source_filing": None, "source_jump": _jump()}, VRM_SESSION),
    ],
)
def test_an_added_splits_valid_from_is_never_early(db, over, valid_from):
    sid = _security(db, "VRM")
    v = _add(db, sid, **over)
    db.commit()
    assert v.valid_from == valid_from


def test_an_add_from_a_jump_names_the_jump_and_carries_no_filing(db):
    sid = _security(db, "VRM")
    v = _add(db, sid, source_filing=None, source_jump=_jump())
    db.commit()
    assert v.note == f"{ADDED} From the split-shaped jump on 2025-01-15, x4.87."
    assert (v.sec_accession, v.sec_ratio_from, v.sec_abstain_reason, v.polygon_id) == (None,) * 4
    assert (v.status, v.value_source, v.action) == (STATUS_CONFIRMED, "steward", "add")


def test_an_add_refuses_a_split_already_on_the_list(db):
    """The duplicate guard (D-F2b): any version keyed on the first session, a live split whose first session it is,
    or a LIVE split of the same exact ratio within ``near_days`` (the nightly's own merge window) — so a later system
    decision lands on the steward's row, never on a twin. Each refusal writes nothing."""
    sid = _security(db, "VRM")
    rejected = _listed(db, sid, VRM_SESSION, 1, 2, status=STATUS_NEEDS_REVIEW)
    split_repo.reject(db, rejected.id, tenant_id=DEFAULT_TENANT_ID)
    db.commit()
    n = _n(db)
    with pytest.raises(SplitConflict, match="already keyed on 2025-01-15"):
        _add(db, sid)  # a rejected split keyed on that day: act on it instead
    db.rollback()
    other = _security(db, "VRM2")
    # a live split re-dated onto the first session (keyed a day earlier)
    _listed(db, other, date(2025, 1, 14), 1, 2, status=STATUS_NEEDS_REVIEW, effective=VRM_SESSION)
    with pytest.raises(SplitConflict, match="already listed on 2025-01-15"):
        _add(db, other)
    db.rollback()
    third = _security(db, "VRM3")
    _listed(db, third, date(2025, 2, 28), 10, 2)  # 1-for-5 again, 44 days later
    with pytest.raises(SplitConflict, match="1-for-5 reverse split.*2025-02-28"):
        _add(db, third)
    db.rollback()
    assert _n(db) == n + 2  # the two seeded splits only


def test_the_duplicate_guard_reads_live_splits_of_the_same_ratio_within_the_window_only(db):
    sid = _security(db, "VRM")
    _listed(db, sid, date(2025, 3, 2), 5, 1)  # the same ratio, 46 days later
    _listed(db, sid, date(2025, 1, 30), 1, 2)  # another ratio, 15 days later
    rejected = _listed(db, sid, date(2025, 1, 20), 5, 1, status=STATUS_NEEDS_REVIEW)
    split_repo.reject(db, rejected.id, tenant_id=DEFAULT_TENANT_ID)  # the same ratio, set aside
    db.commit()
    v = _add(db, sid)
    db.commit()
    assert v.status == STATUS_CONFIRMED and v.action == "add"


def test_an_add_refuses_bad_values_and_an_unknown_security(db):
    sid = _security(db, "VRM")
    for over, err, match in (
        ({"ratio_to": Decimal(5)}, ValueError, "not a split ratio"),
        ({"ratio_from": Decimal(0)}, ValueError, "not a split ratio"),
        ({"cited_url": ""}, ValueError, "cited URL"),
        ({"source_jump": _jump()}, ValueError, "exactly one"),  # both a filing and a jump
        ({"source_filing": None}, ValueError, "exactly one"),  # neither: no bare add (D-F2a)
        ({"security_id": uuid.uuid4()}, LookupError, "no security"),
    ):
        with pytest.raises(err, match=match):
            _add(db, sid, **over)
        db.rollback()
    new_workspace(db, "split-add-test", workspace_id=OTHER_TENANT)
    theirs = _security(db, "VRM", tenant=OTHER_TENANT)
    with pytest.raises(LookupError, match="no security"):
        _add(db, theirs)  # another tenant's security, named on the data tenant
    db.rollback()
    assert _n(db) == 0


def test_an_added_split_is_undone_and_returned_by_the_existing_verbs(db):
    sid = _security(db, "VRM")
    v = _add(db, sid)
    db.commit()
    r = split_repo.revoke(db, v.id, tenant_id=DEFAULT_TENANT_ID)
    db.commit()
    assert (r.status, split_repo.prior_status(db, r)) == (STATUS_REVOKED, STATUS_CONFIRMED)
    back = split_repo.restore(db, r.id, tenant_id=DEFAULT_TENANT_ID)
    db.commit()
    assert back.content() == v.content()  # the cited values, the URL and the filing come back
    other = _security(db, "VRM2")
    a = _add(db, other, today=date(2025, 1, 10))
    db.commit()
    rj = split_repo.reject(db, a.id, tenant_id=DEFAULT_TENANT_ID)
    db.commit()
    assert (
        not split_repo.is_auto_set_aside(rj) and split_repo.prior_status(db, rj) == STATUS_ANNOUNCED
    )
    again = split_repo.restore(db, rj.id, tenant_id=DEFAULT_TENANT_ID)
    db.commit()
    assert again.status == STATUS_ANNOUNCED and again.content() == a.content()
    assert _n(db) == 6  # every verb one version; nothing updated, nothing deleted


def test_the_nightly_and_the_backfill_never_list_a_twin_of_an_added_split(db):
    """A later SEC-only decision of the same ratio within the nightly's 45-day window lands on the steward's row:
    KEPT (other values) or UNCHANGED (the same), never a second row; the backfill keeps it as the operator's.
    """
    from domain.splits import SecEvidence, decide_sec_only
    from pipeline import backfill_splits as bf
    from pipeline import detect_splits as ds

    sid = _security(db, "VRM")
    added = _add(db, sid)
    db.commit()
    stored = split_repo.latest_versions(db, tenant_id=DEFAULT_TENANT_ID, security_ids=[sid])
    m = bf.Member(DEFAULT_TENANT_ID, sid, "VRM", None, None)
    for first, action in ((date(2025, 1, 27), ds.KEPT), (VRM_SESSION, ds.UNCHANGED)):
        later = SecEvidence(
            accession="0001193125-25-009999",
            form="8-K",
            filed=date(2025, 1, 20),
            url="https://www.sec.gov/Archives/edgar/data/1580864/000119312525009999/",
            ratio_from=Decimal(5),
            ratio_to=Decimal(1),
            effective_date=first,
            date_kind="trading",
            passage="a 1-for-5 reverse stock split",
        )
        tonight = decide_sec_only([later], asof=date(2025, 1, 21))
        (p,) = ds.plan_against(
            ds.SecurityDetection(member=m, decisions=[tonight]),
            stored,
            asof=date(2025, 1, 21),
            distribution_max_factor=None,
            label_overrides_abstain=False,
        )
        assert (p.action, p.stored.id, p.reason) == (
            action,
            added.id,
            "the operator's decision stands",
        )
        planned = bf.PlannedSplit(member=m, decision=tonight, stored=None, action=bf.APPEND)
        bf.plan_against_stored([planned], {sid: stored})
        assert (planned.action, planned.stored.id) == (bf.OPERATOR_KEPT, added.id)
    assert _n(db) == 1


def test_confirm_and_confirm_steward_refuse_when_another_split_was_redated_onto_key_date(db):
    """Split A (key_date=D1) re-dated onto effective_date=D2: confirming Split B (key_date=D2,
    first_session=D2) via either ``confirm`` or ``confirm_steward`` must raise ``SplitConflict`` and write
    nothing."""
    sid = _security(db, "TST1")
    d1, d2 = date(2026, 6, 1), date(2026, 6, 2)
    _listed(db, sid, d1, 5, 1, status=STATUS_CONFIRMED, effective=d2)
    b = split_repo.append_version(
        db,
        tenant_id=DEFAULT_TENANT_ID,
        security_id=sid,
        key_date=d2,
        values={
            "effective_date": d2,
            "ratio_from": Decimal(5),
            "ratio_to": Decimal(1),
            "status": STATUS_NEEDS_REVIEW,
            "value_source": "sec",
            "sec_ratio_from": Decimal(5),
            "sec_ratio_to": Decimal(1),
            "sec_effective_date": d2,
            "valid_from": d2,
        },
        action=split_repo.ACTION_DETECT,
        author=split_repo.AUTHOR_DETECT,
    )
    db.commit()
    n = _n(db)
    with pytest.raises(SplitConflict, match="already listed on 2026-06-02"):
        split_repo.confirm(db, b.id, source="sec", tenant_id=DEFAULT_TENANT_ID, today=ASOF)
    db.rollback()
    assert _n(db) == n
    with pytest.raises(SplitConflict, match="already listed on 2026-06-02"):
        split_repo.confirm_steward(
            db,
            b.id,
            ratio_from=Decimal(5),
            ratio_to=Decimal(1),
            first_session=d2,
            cited_url="https://example.test/tst1/8-k",
            note=None,
            tape_why=None,
            override_tape=False,
            tenant_id=DEFAULT_TENANT_ID,
            today=ASOF,
        )
    db.rollback()
    assert _n(db) == n


def test_restore_refuses_when_another_live_split_holds_effective_date(db):
    """Revoking Split A, landing Split B on A's effective_date, then restoring A must raise ``SplitConflict``
    and write nothing; once B is revoked, restoring A succeeds."""
    sid = _security(db, "TST2")
    d0, d1 = date(2026, 6, 30), date(2026, 7, 1)
    a = _listed(db, sid, d1, 4, 1, status=STATUS_CONFIRMED)
    rev_a = split_repo.revoke(db, a.id, tenant_id=DEFAULT_TENANT_ID)
    db.commit()
    b = _listed(db, sid, d0, 4, 1, status=STATUS_CONFIRMED, effective=d1)
    n = _n(db)
    with pytest.raises(SplitConflict, match="already listed on 2026-07-01"):
        split_repo.restore(db, rev_a.id, tenant_id=DEFAULT_TENANT_ID)
    db.rollback()
    assert _n(db) == n
    split_repo.revoke(db, b.id, tenant_id=DEFAULT_TENANT_ID)
    db.commit()
    restored = split_repo.restore(db, rev_a.id, tenant_id=DEFAULT_TENANT_ID)
    db.commit()
    assert (restored.status, restored.effective_date) == (STATUS_CONFIRMED, d1)
    assert _n(db) == n + 2


def test_restore_of_auto_set_aside_refuses_when_another_live_split_holds_effective_date(db):
    """Restoring a system-rejected split returns it to ``needs_review`` (a live status), so it must also be
    refused when another live split already holds its ``effective_date``."""
    sid = _security(db, "TST3")
    d0, d1 = date(2026, 7, 31), date(2026, 8, 1)
    auto_rej = _listed(db, sid, d1, 10, 9, status=STATUS_REJECTED)
    assert split_repo.is_auto_set_aside(auto_rej)
    _listed(db, sid, d0, 2, 1, status=STATUS_CONFIRMED, effective=d1)
    n = _n(db)
    with pytest.raises(SplitConflict, match="already listed on 2026-08-01"):
        split_repo.restore(db, auto_rej.id, tenant_id=DEFAULT_TENANT_ID)
    db.rollback()
    assert _n(db) == n
