"""The split confirmation guards (2026-12-08) in the nightly detector: the demote over the stored list
(``plan_against``: a call-off read tonight, or Massive.com withdrawing the row) and the pull marks that feed the
withdrawal test (``SplitDetector._withdrawn``, migration 0236).

The AIRI shapes are ``tests/domain/test_split_calloffs``'s (AIRI's own call-off sentence; its Massive.com row id is
SYNTHETIC). The withdrawal nights are DIRECT-INPUT CONTRACTS: Massive.com's pull is given as rows, never fetched.
"""

from __future__ import annotations

import uuid
from dataclasses import replace
from datetime import date, timedelta

import pytest

from db.session import DEFAULT_TENANT_ID
from domain.splits import (
    STATUS_ANNOUNCED,
    STATUS_CONFIRMED,
    STATUS_NEEDS_REVIEW,
    decide,
)
from pipeline import backfill_splits as bf
from pipeline import detect_splits as ds
from repositories import split_repo, split_vendor_pull_repo
from tests.domain.test_split_calloffs import AIRI_ROW, FORMS, airi_8k, airi_announcing

AIRI_SESSION = date(2026, 11, 20)


def _member(sid: uuid.UUID | None = None) -> bf.Member:
    return bf.Member(DEFAULT_TENANT_ID, sid or uuid.uuid4(), "AIRI", None, "0001009891")


def _listed(m, *, author=split_repo.AUTHOR_DETECT, action=None):
    """AIRI's 1-for-5 as the system listed it before the call-off: confirmed by SEC + Massive.com."""
    d = decide(AIRI_ROW, [airi_announcing()], asof=AIRI_SESSION)
    assert d.status == STATUS_CONFIRMED
    v = ds._as_version(m, d).model_copy(update={"id": uuid.uuid4(), "author": author})
    if action is not None:
        v = v.model_copy(update={"action": action})
    return v


def _plan(det, stored, *, withdrawn=None, demote_forms=FORMS, asof=date(2026, 12, 8)):
    return ds.plan_against(
        det,
        list(stored),
        asof=asof,
        distribution_max_factor=None,
        label_overrides_abstain=False,
        demote_forms=demote_forms,
        withdrawn=withdrawn,
    )


# --- AIRI: the call-off, with no decision tonight about the split ----------------------------------------------------


def test_airi_a_call_off_read_tonight_demotes_the_confirmed_row_even_with_no_decision_about_it():
    """Massive.com withdrew AIRI's row and its announcing 8-K left the lookback: no decision tonight is about the
    split, but its call-off (filed 11-19, the day before its first session) was read. ONE demote version: its own
    content at needs_review, never applied until the steward decides."""
    m = _member()
    listed = _listed(m)
    det = ds.SecurityDetection(member=m, read=[airi_8k()])
    (p,) = _plan(det, [listed])
    assert (p.action, p.reason, p.stored) == (ds.APPEND, ds.CALLED_OFF, listed)
    assert p.version_action == split_repo.ACTION_DEMOTE
    v = p.values
    assert (v["status"], v["confirmed_via"]) == (STATUS_NEEDS_REVIEW, None)
    assert (v["ratio_from"], v["effective_date"], v["polygon_id"], v["sec_accession"]) == (
        listed.ratio_from,
        listed.effective_date,
        listed.polygon_id,
        listed.sec_accession,
    )
    assert v["note"].startswith(listed.note) and "Called off: 8-K 0001213900-26-122096" in v["note"]
    # the switch off: nothing
    assert _plan(det, [listed], demote_forms=None) == []


def test_a_demoted_row_and_the_stewards_rows_are_never_demoted_again():
    m = _member()
    det = ds.SecurityDetection(member=m, read=[airi_8k()])
    demoted = _listed(m, action=split_repo.ACTION_DEMOTE).model_copy(
        update={"status": STATUS_NEEDS_REVIEW}
    )
    assert _plan(det, [demoted]) == []
    steward = _listed(m, author=split_repo.AUTHOR_OPERATOR, action=split_repo.ACTION_CONFIRM)
    assert _plan(det, [steward], withdrawn={steward.key_date: date(2026, 11, 25)}) == []


# --- Massive.com withdrawing the row ------------------------------------------------------------------------------


def test_a_vendor_withdrawal_demotes_a_live_system_row_once():
    m = _member()
    listed = _listed(m)
    det = ds.SecurityDetection(member=m)
    (p,) = _plan(det, [listed], withdrawn={listed.key_date: date(2026, 11, 25)})
    assert (p.action, p.reason, p.version_action) == (
        ds.APPEND,
        ds.VENDOR_WITHDRAWN,
        split_repo.ACTION_DEMOTE,
    )
    assert p.values["status"] == STATUS_NEEDS_REVIEW
    assert "Withdrawn by Massive.com" in p.values["note"] and "(by 2026-11-25)" in p.values["note"]
    line = ds.Detected(
        m.security_id,
        "AIRI",
        p.decision.key_date,
        p.decision.effective_date,
        "1-for-5 reverse split",
        p.decision.status,
        None,
        ds._sources(p.decision),
        p.reason,
        p.decision.note,
    ).line
    assert line == "AIRI 1-for-5 reverse split needs review (Massive.com; withdrawn by Massive.com)"
    # nothing withdrawn: nothing
    assert _plan(det, [listed], withdrawn={}) == []


def test_a_demote_takes_the_place_of_tonights_other_version_of_the_split():
    """An announced system row tonight's decision would update (its first session came), while Massive.com has
    withdrawn it: one version a night, and the demote wins."""
    m = _member()
    d = decide(AIRI_ROW, [airi_announcing()], asof=date(2026, 11, 15))
    assert d.status == STATUS_ANNOUNCED
    listed = ds._as_version(m, d).model_copy(update={"id": uuid.uuid4()})
    tonight = decide(AIRI_ROW, [airi_announcing()], asof=AIRI_SESSION)
    det = ds.SecurityDetection(member=m, decisions=[tonight])
    plan = _plan(det, [listed], withdrawn={listed.key_date: AIRI_SESSION}, demote_forms=None)
    assert [(p.action, p.reason) for p in plan] == [
        (ds.KEPT, f"demoted tonight ({ds.VENDOR_WITHDRAWN})"),
        (ds.APPEND, ds.VENDOR_WITHDRAWN),
    ]


# --- the pull marks on a real database (migration 0236) -------------------------------------------------------------


def _seed(db) -> tuple[bf.Member, split_repo.SplitVersion]:
    sid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, valid_from) VALUES (%s, %s, %s, %s)",
            (sid, DEFAULT_TENANT_ID, "AIRI", date(2025, 1, 1)),
        )
    m = _member(sid)
    d = decide(AIRI_ROW, [airi_announcing()], asof=AIRI_SESSION)
    v = split_repo.append_version(
        db,
        tenant_id=DEFAULT_TENANT_ID,
        security_id=sid,
        key_date=d.key_date,
        values=split_repo.decision_values(d),
        action=split_repo.ACTION_DETECT,
        author=split_repo.AUTHOR_DETECT,
    )
    db.commit()
    return m, v


def _night(
    asof: date, rows, *, whole: bool = True, apply: bool = True, fetched_on: date | None = None
) -> ds.SplitDetector:
    return ds.SplitDetector(
        asof=asof,
        polygon_rows=rows,
        polygon_status="on" if whole else "failed: HTTP 502",
        apply=apply,
        pull_since=asof - timedelta(days=ds.POLYGON_LOOKBACK_DAYS) if whole else None,
        fetched_on=(fetched_on or asof) if whole else None,
    )


def _marks(db) -> int:
    with db.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM split_vendor_pull")
        return int(cur.fetchone()["n"])


@pytest.mark.usefixtures("db")
def test_three_complete_pulls_without_the_row_withdraw_it_and_a_failed_pull_never_counts(db):
    m, v = _seed(db)
    stored = [v]
    # 11-21: the pull still lists it
    assert _night(date(2026, 11, 21), [AIRI_ROW])._withdrawn(db, m, stored) == {}
    # 11-23 and 11-24: complete pulls without it; 11-25: the pull FAILED (no rows, no mark); 11-26: dry run reads only
    assert _night(date(2026, 11, 23), [])._withdrawn(db, m, stored) == {}
    assert _night(date(2026, 11, 24), [])._withdrawn(db, m, stored) == {}
    assert _night(date(2026, 11, 25), None, whole=False)._withdrawn(db, m, stored) == {}
    db.commit()
    assert _marks(db) == 3
    dry = _night(date(2026, 11, 26), [], apply=False)._withdrawn(db, m, stored)
    assert dry == {v.key_date: date(2026, 11, 26)}
    assert _marks(db) == 3  # a dry run writes nothing
    # the third complete absence, applied
    assert _night(date(2026, 11, 26), [])._withdrawn(db, m, stored) == {
        v.key_date: date(2026, 11, 26)
    }
    db.commit()
    assert _marks(db) == 4
    # a re-run of the same night writes no second mark (the table is counted, not the read)
    _night(date(2026, 11, 26), [])._withdrawn(db, m, stored)
    db.commit()
    assert _marks(db) == 4
    # the demote lands as action ``demote`` (the 0236 constraint) and nothing is deleted
    (p,) = _plan(
        ds.SecurityDetection(member=m),
        stored,
        withdrawn={v.key_date: date(2026, 11, 26)},
        demote_forms=None,
    )
    n = split_repo.count_rows(db)
    split_repo.append_version(
        db,
        tenant_id=DEFAULT_TENANT_ID,
        security_id=m.security_id,
        key_date=p.decision.key_date,
        values=p.values,
        action=p.version_action,
        author=split_repo.AUTHOR_DETECT,
    )
    db.commit()
    assert split_repo.count_rows(db) == n + 1
    (now,) = split_repo.latest_versions(
        db, tenant_id=DEFAULT_TENANT_ID, security_ids=[m.security_id]
    )
    assert (now.status, now.action, now.polygon_id) == (
        STATUS_NEEDS_REVIEW,
        split_repo.ACTION_DEMOTE,
        v.polygon_id,
    )
    # the needs-review row is still marked, never demoted twice (it is no longer live)
    assert (
        _plan(ds.SecurityDetection(member=m), [now], withdrawn={now.key_date: date(2026, 11, 27)})
        == []
    )


@pytest.mark.usefixtures("db")
def test_a_row_the_vendor_lists_again_ends_the_run(db):
    m, v = _seed(db)
    for day in (21, 23, 24):
        _night(date(2026, 11, day), [])._withdrawn(db, m, [v])
    _night(date(2026, 11, 25), [AIRI_ROW])._withdrawn(db, m, [v])
    db.commit()
    marks = split_vendor_pull_repo.marks_for(
        db, tenant_id=DEFAULT_TENANT_ID, security_ids=[m.security_id]
    )
    assert marks[(m.security_id, v.key_date)][0] == (date(2026, 11, 25), True)
    assert _night(date(2026, 11, 26), [], apply=False)._withdrawn(db, m, [v]) == {}


@pytest.mark.usefixtures("db")
def test_the_row_found_anywhere_in_the_pull_or_moved_a_session_is_still_present(db):
    """The whole pull is searched for the Massive.com id (a row listed under another ticker), and a re-issued id
    on a date one session off, same ratio, is the same split: neither counts as an absence."""
    m, v = _seed(db)
    elsewhere = replace(
        AIRI_ROW, ticker="AIRJ"
    )  # same id, another ticker: not matched to the company
    reissued = replace(AIRI_ROW, id="E-AIRI-REISSUED", execution_date=date(2026, 11, 23))
    for day, rows in ((21, [elsewhere]), (23, [reissued]), (24, [elsewhere])):
        _night(date(2026, 11, day), rows)._withdrawn(db, m, [v])
    db.commit()
    marks = split_vendor_pull_repo.marks_for(
        db, tenant_id=DEFAULT_TENANT_ID, security_ids=[m.security_id]
    )
    assert [p for _, p in marks[(m.security_id, v.key_date)]] == [True, True, True]


@pytest.mark.usefixtures("db")
def test_catch_up_passes_on_one_fetch_count_as_one_pull(db):
    """Three catch-up passes run on 11-26 (as-of 11-24, 11-25, 11-26) all read the one fetch made on 11-26: only the
    pass whose as-of is the fetch day writes a mark, so one bad fetch is one absence, never three.
    """
    m, v = _seed(db)
    for asof in (date(2026, 11, 24), date(2026, 11, 25), date(2026, 11, 26)):
        _night(asof, [], fetched_on=date(2026, 11, 26))._withdrawn(db, m, [v])
    db.commit()
    assert _marks(db) == 1
    marks = split_vendor_pull_repo.marks_for(
        db, tenant_id=DEFAULT_TENANT_ID, security_ids=[m.security_id]
    )
    assert marks[(m.security_id, v.key_date)] == [(date(2026, 11, 26), False)]


def test_start_names_the_fetch_day_and_a_past_asof_counts_no_pull():
    class _Pull:
        rows, live_pages, unlabeled, skipped = [AIRI_ROW], 1, 0, 0

    class _Source:
        def splits_since(self, since, *, allow_live):
            return _Pull()

    today = date(2026, 11, 26)
    now = ds.SplitDetector.start(asof=today, allow_live=True, source=_Source(), today=today)
    assert (now.fetched_on, now.pull_since) == (today, today - timedelta(days=30))
    past = ds.SplitDetector.start(
        asof=date(2026, 11, 24), allow_live=True, source=_Source(), today=today
    )
    assert past.pull_since is None
