"""V2 W2c: the steward's six actions on a platform value (``platform_values.steward``), from real rows.

Every action takes the company write lock, re-reads the state under it, appends (never updates), stamps the
company changed in the same transaction and records the steward's EMAIL. Each test counts the TABLES, not only the
read: a refused action writes nothing in any of them.

DB-backed (the shared ``db`` fixture; skips when Postgres is unreachable). A steward action commits on its own
connection and must start with no open transaction, so every seed is committed first.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from fractions import Fraction
from uuid import UUID, uuid4

import pytest

from db.session import connect, name_session
from db.write_lock import CompanyLockBusy, acquire_company_lock
from domain.market_time import market_today
from domain.platform_values import ValueState
from domain.scopes import DATA_TENANT_ID
from ingest.shares import ingest_shares_outstanding
from platform_values import state, steward
from platform_values.steward import PlatformValueConflict, PlatformValueInvalid
from repositories import platform_value_repo as repo

STEWARD = "steward@example.test"
OLD_REF = "https://www.sec.gov/Archives/edgar/data/7/0001-q1.htm"
NEW_REF = "https://www.sec.gov/Archives/edgar/data/7/0002-q2.htm"
OTHER_REF = "https://www.sec.gov/Archives/edgar/data/7/0003-a.htm"
D1, D2 = date(2026, 3, 31), date(2026, 6, 30)
T0 = datetime(2026, 7, 1, tzinfo=timezone.utc)

TABLES = (
    "fact_shares_outstanding",
    "fact_cash_burn",
    "platform_value_decision",
    "extraction_candidate",
    "steward_pin",
)


@pytest.fixture
def no_wait(monkeypatch):
    """A busy company answers at once (the request wait is 15 s in production)."""
    from domain.settings import get_settings

    monkeypatch.setenv("ALPHADECK_INGEST_LOCK_REQUEST_WAIT_S", "0")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _company(db, ticker: str = "STEW") -> UUID:
    sid = uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, name, cik, valid_from) "
            "VALUES (%s, %s, %s, %s, %s, %s)",
            (sid, DATA_TENANT_ID, ticker, f"{ticker} Corp", "0000000007", date(2026, 1, 1)),
        )
    db.commit()
    return sid


def _shares(db, sid: UUID, ref: str, d: date, count: float, by: str | None = "auto"):
    fid = ingest_shares_outstanding(
        db,
        sid,
        shares=count,
        source="cover",
        source_ref=ref,
        event_date=d,
        ratified_by=by,
        tenant_id=DATA_TENANT_ID,
        recorded_at=T0,
    )
    db.commit()
    return fid


def _flag(db, sid: UUID, d: date = D2, *, fact_type: str = "shares_outstanding", **values):
    if not values:
        values = (
            {"shares": 30_000_000}
            if fact_type == "shares_outstanding"
            else {"cash_usd": 9_000_000, "quarterly_burn_usd": 1_500_000}
        )
    cid = repo.append_candidate(
        db,
        security_id=sid,
        fact_type=fact_type,
        outcome="flag",
        flags=["dual-class"],
        source="cover",
        source_ref=NEW_REF,
        event_date=d,
        located_passages=[{"text": "Class A common stock", "url": NEW_REF}],
        **values,
    )
    db.commit()
    return cid


def _nothing(db, sid: UUID, fact_type: str = "cash_burn") -> UUID:
    cid = repo.append_candidate(
        db, security_id=sid, fact_type=fact_type, outcome="nothing", reason="cash-generative"
    )
    db.commit()
    return cid


def _counts(db) -> dict[str, int]:
    db.rollback()
    out = {}
    with db.cursor() as cur:
        for t in TABLES:
            cur.execute(f"SELECT count(*) AS n FROM {t}")  # noqa: S608 — a fixed list
            out[t] = cur.fetchone()["n"]
    db.rollback()
    return out


def _stamps(db, sid: UUID) -> int:
    db.rollback()
    with db.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM security_change WHERE security_id = %s", (sid,))
        n = cur.fetchone()["n"]
    db.rollback()
    return n


def _state(db, sid: UUID, fact_type: str = "shares_outstanding"):
    db.rollback()
    got = state.read_state(db, sid, fact_type)
    db.rollback()
    return got


def _decision(db, did: UUID) -> dict:
    db.rollback()
    d = repo.decision(db, did)
    db.rollback()
    return d


# --- approve -------------------------------------------------------------------------------------------------


def test_approve_a_flag_writes_the_value_with_the_stewards_email(db):
    sid = _company(db)
    cid = _flag(db, sid)
    before, stamps = _counts(db), _stamps(db, sid)
    out = steward.approve(db, cid, by=STEWARD, note="read the cover myself")
    after = _counts(db)
    assert after["fact_shares_outstanding"] == before["fact_shares_outstanding"] + 1
    assert after["platform_value_decision"] == before["platform_value_decision"] + 1
    assert _stamps(db, sid) > stamps
    got = _state(db, sid)
    assert (got.state, got.ratifier, got.awaiting) == (ValueState.VERIFIED, "steward", None)
    assert got.value["id"] == out.fact_id
    assert float(got.value["shares"]) == 30_000_000
    assert (got.value["ratified_by"], got.value["source_ref"], got.value["valid_from"]) == (
        STEWARD,
        NEW_REF,
        D2,
    )
    d = _decision(db, out.decision_id)
    assert (d["action"], d["candidate_id"], d["fact_id"], d["decided_by"], d["tenant_id"]) == (
        "approve",
        cid,
        out.fact_id,
        STEWARD,
        DATA_TENANT_ID,
    )


def test_approve_a_cash_flag(db):
    sid = _company(db)
    cid = _flag(db, sid, fact_type="cash_burn")
    out = steward.approve(
        db, cid, by=STEWARD, note="test: the filing cover states this count; vendor agrees"
    )
    got = _state(db, sid, "cash_burn")
    assert (got.state, got.value["id"]) == (ValueState.VERIFIED, out.fact_id)
    assert (float(got.value["cash_usd"]), float(got.value["quarterly_burn_usd"])) == (
        9_000_000,
        1_500_000,
    )


@pytest.mark.parametrize("kind", ["nothing", "no_value"])
def test_approve_refuses_a_candidate_with_no_value(db, kind):
    sid = _company(db)
    if kind == "nothing":
        cid = _nothing(db, sid)
    else:
        cid = _flag(db, sid, fact_type="cash_burn", cash_usd=9_000_000)  # the burn was not read
    before = _counts(db)
    with pytest.raises(PlatformValueInvalid) as exc:
        steward.approve(
            db, cid, by=STEWARD, note="test: the filing cover states this count; vendor agrees"
        )
    assert exc.value.kind == kind
    assert _counts(db) == before


def test_approve_twice_is_refused(db):
    sid = _company(db)
    cid = _flag(db, sid)
    steward.approve(
        db, cid, by=STEWARD, note="test: the filing cover states this count; vendor agrees"
    )
    before = _counts(db)
    with pytest.raises(PlatformValueConflict) as exc:
        steward.approve(
            db, cid, by=STEWARD, note="test: the filing cover states this count; vendor agrees"
        )
    assert exc.value.kind == "already_decided"
    assert _counts(db) == before


def test_approve_a_stale_candidate_names_the_blocking_date(db):
    sid = _company(db)
    cid = _flag(db, sid, D1)
    _shares(db, sid, OTHER_REF, D2, 10_000_000)  # a newer value on file
    before = _counts(db)
    with pytest.raises(PlatformValueConflict) as exc:
        steward.approve(
            db, cid, by=STEWARD, note="test: the filing cover states this count; vendor agrees"
        )
    assert exc.value.kind == "older_than_shown"
    assert D2.isoformat() in str(exc.value) and OTHER_REF in str(exc.value)
    assert _counts(db) == before


def test_approve_an_unknown_candidate_is_a_lookup_error(db):
    with pytest.raises(LookupError):
        steward.approve(
            db, uuid4(), by=STEWARD, note="test: the filing cover states this count; vendor agrees"
        )


# --- correct -------------------------------------------------------------------------------------------------


def _correct(db, sid, *, ref=NEW_REF, d=D2, count=40_000_000, **kw):
    kw.setdefault("note", "test: the filing cover states this count; vendor agrees")
    return steward.correct(
        db,
        sid,
        "shares_outstanding",
        {"shares": count},
        source_ref=ref,
        event_date=d,
        by=STEWARD,
        **kw,
    )


def test_correct_with_the_same_date_and_another_filing_wins(db):
    """D1 (a): on a date tie the newest write wins, whatever the URLs' order."""
    sid = _company(db)
    _shares(db, sid, "https://www.sec.gov/zzz-sorts-last.htm", D2, 10_000_000)
    out = _correct(db, sid, ref="https://www.sec.gov/aaa-sorts-first.htm")
    got = _state(db, sid)
    assert (got.state, got.value["id"], float(got.value["shares"])) == (
        ValueState.VERIFIED,
        out.fact_id,
        40_000_000,
    )
    assert got.value["source"] == "ratified"
    d = _decision(db, out.decision_id)
    assert (d["action"], d["candidate_id"], d["fact_id"]) == ("correct", None, out.fact_id)


def test_correct_with_an_older_date_is_refused_with_the_blocking_date(db):
    sid = _company(db)
    _shares(db, sid, OLD_REF, D2, 10_000_000)
    before = _counts(db)
    with pytest.raises(PlatformValueConflict) as exc:
        _correct(db, sid, ref=OTHER_REF, d=D1)
    assert exc.value.kind == "older_than_shown"
    assert exc.value.blocking["valid_from"] == D2
    assert D2.isoformat() in str(exc.value)
    assert _counts(db) == before


def test_correct_dated_after_today_is_refused(db):
    sid = _company(db)
    before = _counts(db)
    with pytest.raises(PlatformValueInvalid) as exc:
        _correct(db, sid, d=market_today() + timedelta(days=1))
    assert exc.value.kind == "after_today"
    assert _counts(db) == before


def test_correct_of_the_same_filing_replaces_its_value(db):
    sid = _company(db)
    _shares(db, sid, NEW_REF, D2, 10_000_000)
    out = _correct(db, sid, ref=NEW_REF, d=D2)
    assert _state(db, sid).value["id"] == out.fact_id


def test_correct_with_a_candidate_closes_it(db):
    sid = _company(db)
    cid = _flag(db, sid)
    out = _correct(db, sid, candidate_id=cid, note="the other class added")
    got = _state(db, sid)
    assert (got.state, got.awaiting, got.pending) == (ValueState.VERIFIED, None, None)
    assert _decision(db, out.decision_id)["candidate_id"] == cid
    assert awaiting_ids(db) == []


def awaiting_ids(db) -> list[UUID]:
    db.rollback()
    ids = [i.candidate["id"] for i in state.awaiting(db)]
    db.rollback()
    return ids


def test_correct_with_another_companys_candidate_is_refused(db):
    sid, other = _company(db), _company(db, "OTHR")
    cid = _flag(db, other)
    before = _counts(db)
    with pytest.raises(PlatformValueConflict) as exc:
        _correct(db, sid, candidate_id=cid)
    assert exc.value.kind == "wrong_candidate"
    assert _counts(db) == before


def test_correct_with_a_decided_candidate_is_refused(db):
    sid = _company(db)
    cid = _flag(db, sid)
    steward.dismiss(db, cid, by=STEWARD, reason="the other class")
    before = _counts(db)
    with pytest.raises(PlatformValueConflict) as exc:
        _correct(db, sid, candidate_id=cid)
    assert exc.value.kind == "already_decided"
    assert _counts(db) == before


@pytest.mark.parametrize(
    "ads",
    [
        {"ads_ratio": 5},  # a ratio with no status
        {"ads_ratio_status": "known"},  # known with no ratio
        {"ads_ratio": 5, "ads_ratio_status": "unread"},  # unread with a ratio
        {"ads_ratio_status": "terminated"},  # W4: a termination needs its day
        {
            "ads_ratio": 1,
            "ads_ratio_status": "terminated",
            "ads_ratio_changes_on": D2,
        },  # and no ratio
        {"ads_ratio_status": "unread", "ads_ratio_changes_on": D2},  # a change date with unread
        {"ads_ratio": Fraction(1, 3), "ads_ratio_status": "known"},  # no exact decimal form
        {"ads_ratio": 0, "ads_ratio_status": "known"},  # not above zero
    ],
)
def test_correct_refuses_a_bad_ads_pairing(db, ads):
    sid = _company(db)
    before = _counts(db)
    with pytest.raises(PlatformValueInvalid) as exc:
        steward.correct(
            db,
            sid,
            "shares_outstanding",
            {"shares": 1_000_000, **ads},
            source_ref=NEW_REF,
            event_date=D2,
            by=STEWARD,
            note="test: the filing cover states this count; vendor agrees",
        )
    assert exc.value.kind == "bad_ads"
    assert _counts(db) == before


def _stored_ads(db, fact_id) -> tuple:
    db.rollback()
    with db.cursor() as cur:
        cur.execute(
            "SELECT ads_ratio, ads_ratio_status, ads_shares_per_ads, ads_ratio_changes_on "
            "FROM fact_shares_outstanding WHERE id = %s",
            (fact_id,),
        )
        r = cur.fetchone()
    db.rollback()
    return (
        r["ads_ratio"],
        r["ads_ratio_status"],
        r["ads_shares_per_ads"],
        r["ads_ratio_changes_on"],
    )


def test_correct_stores_a_fractional_ratio_exactly_and_a_termination_with_its_day(db):
    """W4: Genmab's ADS is one-tenth of a share: 0.1 stored exact (no integer); a terminated program stores its
    day and no ratio; a whole ratio with a later change keeps its integer and the change's date."""
    sid = _company(db)
    frac = steward.correct(
        db,
        sid,
        "shares_outstanding",
        {"shares": 64_000_000, "ads_ratio": 0.1, "ads_ratio_status": "known"},
        source_ref=NEW_REF,
        event_date=D1,
        by=STEWARD,
        note="test: the filing cover states this count; vendor agrees",
    )
    assert _stored_ads(db, frac.fact_id) == (None, "known", Decimal("0.1"), None)
    changed = steward.correct(
        db,
        sid,
        "shares_outstanding",
        {
            "shares": 39_165_806,
            "ads_ratio": 2,
            "ads_ratio_status": "known",
            "ads_ratio_changes_on": date(2026, 7, 1),
        },
        source_ref=OTHER_REF,
        event_date=D2,
        by=STEWARD,
        note="test: the filing cover states this count; vendor agrees",
    )
    assert _stored_ads(db, changed.fact_id) == (2, "known", Decimal(2), date(2026, 7, 1))


def test_correct_stores_a_termination_with_its_day(db):
    sid = _company(db)
    out = steward.correct(
        db,
        sid,
        "shares_outstanding",
        {
            "shares": 1_550_907_927,
            "ads_ratio_status": "terminated",
            "ads_ratio_changes_on": D1,
        },
        source_ref=NEW_REF,
        event_date=D2,
        by=STEWARD,
        note="test: the filing cover states this count; vendor agrees",
    )
    assert _stored_ads(db, out.fact_id) == (None, "terminated", None, D1)


def test_approve_carries_the_candidates_exact_fraction(db):
    """The approve path reads the candidate's EXACT column (0222): an integer column alone would drop 0.1."""
    sid = _company(db)
    cid = _flag(
        db,
        sid,
        shares=64_000_000,
        ads_ratio=None,
        ads_ratio_status="known",
        ads_shares_per_ads=Decimal("0.1"),
    )
    out = steward.approve(
        db, cid, by=STEWARD, note="test: the filing cover states this count; vendor agrees"
    )
    assert _stored_ads(db, out.fact_id) == (None, "known", Decimal("0.1"), None)


@pytest.mark.parametrize(
    "ads_cols",
    [
        {"ads_ratio_status": "known"},  # known with no ratio
        {"ads_ratio_status": "terminated"},  # terminated with no ads_ratio_changes_on
        {"ads_ratio_status": "unread", "ads_ratio_changes_on": D2},  # unread with a change date
        {"ads_ratio_status": "known", "ads_shares_per_ads": Decimal("0")},  # non-positive ratio
        {"ads_ratio_status": "known", "ads_shares_per_ads": Decimal("-2")},  # negative ratio
        {"ads_ratio": 5, "ads_ratio_status": "unread"},  # unread with a ratio
        {"ads_ratio": 5},  # ratio with no status
        {
            "ads_ratio_status": "terminated",
            "ads_ratio_changes_on": D2,
            "ads_shares_per_ads": Decimal("1"),
        },  # terminated with a ratio
    ],
)
def test_approve_refuses_a_bad_ads_pairing(db, ads_cols):
    sid = _company(db)
    cid = _flag(db, sid, shares=1_000_000, **ads_cols)
    before = _counts(db)
    with pytest.raises(PlatformValueInvalid) as exc:
        steward.approve(
            db, cid, by=STEWARD, note="test: the filing cover states this count; vendor agrees"
        )
    assert exc.value.kind == "bad_ads"
    assert _counts(db) == before


def test_approve_checks_missing_shares_before_ads_validation(db):
    sid = _company(db)
    cid = _flag(db, sid, shares=None, ads_ratio_status="known")
    before = _counts(db)
    with pytest.raises(PlatformValueInvalid) as exc:
        steward.approve(
            db, cid, by=STEWARD, note="test: the filing cover states this count; vendor agrees"
        )
    assert exc.value.kind == "no_value"
    assert _counts(db) == before


def test_correct_cash_burn(db):
    sid = _company(db)
    out = steward.correct(
        db,
        sid,
        "cash_burn",
        {"cash_usd": 12_000_000, "quarterly_burn_usd": 2_000_000},
        source_ref=NEW_REF,
        event_date=D2,
        by=STEWARD,
        note="test: the filing cover states this count; vendor agrees",
    )
    got = _state(db, sid, "cash_burn")
    assert (got.state, got.value["id"], got.value["ratified_by"]) == (
        ValueState.VERIFIED,
        out.fact_id,
        STEWARD,
    )


def test_correct_an_unknown_company_is_a_lookup_error(db):
    with pytest.raises(LookupError):
        _correct(db, uuid4())


# --- dismiss -------------------------------------------------------------------------------------------------


def test_dismiss_closes_the_candidate_and_leaves_the_value(db):
    sid = _company(db)
    fid = _shares(db, sid, OLD_REF, D1, 10_000_000)
    cid = _flag(db, sid)
    assert _state(db, sid).pending["id"] == cid
    before = _counts(db)
    out = steward.dismiss(db, cid, by=STEWARD, reason="the other class is not listed")
    after = _counts(db)
    assert after["platform_value_decision"] == before["platform_value_decision"] + 1
    assert after["fact_shares_outstanding"] == before["fact_shares_outstanding"]
    got = _state(db, sid)
    assert (got.value["id"], got.pending) == (fid, None)
    d = _decision(db, out.decision_id)
    assert (d["action"], d["reason"], d["decided_by"]) == (
        "dismiss",
        "the other class is not listed",
        STEWARD,
    )


def test_dismiss_needs_a_reason(db):
    sid = _company(db)
    cid = _flag(db, sid)
    before = _counts(db)
    with pytest.raises(PlatformValueInvalid) as exc:
        steward.dismiss(db, cid, by=STEWARD, reason="   ")
    assert exc.value.kind == "blank_reason"
    assert _counts(db) == before


def test_dismiss_twice_is_refused(db):
    sid = _company(db)
    cid = _flag(db, sid)
    steward.dismiss(db, cid, by=STEWARD, reason="no")
    with pytest.raises(PlatformValueConflict) as exc:
        steward.dismiss(db, cid, by=STEWARD, reason="no")
    assert exc.value.kind == "already_decided"


# --- undo ----------------------------------------------------------------------------------------------------


def test_undo_an_approve_reads_the_earlier_value_and_the_candidate_again(db):
    sid = _company(db)
    old = _shares(db, sid, OLD_REF, D1, 10_000_000)
    cid = _flag(db, sid)
    out = steward.approve(
        db, cid, by=STEWARD, note="test: the filing cover states this count; vendor agrees"
    )
    assert _state(db, sid).value["id"] == out.fact_id
    undone = steward.undo(db, out.decision_id, by=STEWARD, reason="misread the cover")
    got = _state(db, sid)
    assert (got.state, got.value["id"], got.pending["id"]) == (ValueState.FROM_FILING, old, cid)
    d = _decision(db, undone.decision_id)
    assert (d["action"], d["revokes"], d["decided_by"]) == ("undo", out.decision_id, STEWARD)
    assert _decision(db, out.decision_id)["undone"] is True


def test_undo_a_correct_of_the_same_filing_reads_the_earlier_version(db):
    sid = _company(db)
    old = _shares(db, sid, NEW_REF, D2, 10_000_000)
    out = _correct(db, sid, ref=NEW_REF, d=D2)
    assert _state(db, sid).value["id"] == out.fact_id
    steward.undo(db, out.decision_id, by=STEWARD)
    got = _state(db, sid)
    assert (got.value["id"], float(got.value["shares"])) == (old, 10_000_000)


def test_undo_a_dismiss_makes_the_candidate_awaiting_again(db):
    sid = _company(db)
    cid = _flag(db, sid)
    out = steward.dismiss(db, cid, by=STEWARD, reason="no")
    assert _state(db, sid).reason == "dismissed"
    steward.undo(db, out.decision_id, by=STEWARD)
    got = _state(db, sid)
    assert (got.state, got.awaiting["id"]) == (ValueState.AWAITING_STEWARD, cid)
    assert awaiting_ids(db) == [cid]


def test_an_undo_cannot_be_undone(db):
    sid = _company(db)
    cid = _flag(db, sid)
    out = steward.dismiss(db, cid, by=STEWARD, reason="no")
    undone = steward.undo(db, out.decision_id, by=STEWARD)
    before = _counts(db)
    with pytest.raises(PlatformValueConflict) as exc:
        steward.undo(db, undone.decision_id, by=STEWARD)
    assert exc.value.kind == "undo_of_undo"
    assert _counts(db) == before


def test_a_second_undo_of_one_decision_is_refused(db):
    sid = _company(db)
    cid = _flag(db, sid)
    out = steward.approve(
        db, cid, by=STEWARD, note="test: the filing cover states this count; vendor agrees"
    )
    steward.undo(db, out.decision_id, by=STEWARD)
    before = _counts(db)
    with pytest.raises(PlatformValueConflict) as exc:
        steward.undo(db, out.decision_id, by=STEWARD)
    assert exc.value.kind == "already_undone"
    assert _counts(db) == before


def test_undo_an_unknown_decision_is_a_lookup_error(db):
    with pytest.raises(LookupError):
        steward.undo(db, uuid4(), by=STEWARD)


# --- pin / unpin ---------------------------------------------------------------------------------------------


def test_pin_and_unpin(db):
    sid = _company(db)
    stamps = _stamps(db, sid)
    steward.pin(db, sid, "shares_outstanding", by=STEWARD, note="a dual-class name")
    assert _state(db, sid).pinned and not _state(db, sid, "cash_burn").pinned
    assert _stamps(db, sid) > stamps
    with pytest.raises(PlatformValueConflict) as exc:
        steward.pin(db, sid, "shares_outstanding", by=STEWARD)
    assert exc.value.kind == "already_pinned"
    steward.unpin(db, sid, "shares_outstanding", by=STEWARD)
    assert not _state(db, sid).pinned
    before = _counts(db)
    with pytest.raises(PlatformValueConflict) as exc:
        steward.unpin(db, sid, "shares_outstanding", by=STEWARD)
    assert exc.value.kind == "not_pinned"
    assert _counts(db) == before
    db.rollback()
    pin = repo.latest_pin(db, sid, "shares_outstanding")
    assert (pin["action"], pin["decided_by"], pin["tenant_id"]) == (
        "unpin",
        STEWARD,
        DATA_TENANT_ID,
    )


def test_pin_an_unknown_company_is_a_lookup_error(db):
    with pytest.raises(LookupError):
        steward.pin(db, uuid4(), "shares_outstanding", by=STEWARD)


# --- the lock ------------------------------------------------------------------------------------------------


def test_a_held_company_is_busy_and_nothing_is_written(db, no_wait):
    sid = _company(db)
    cid = _flag(db, sid)
    other = connect()
    name_session(other, "alphadeck-writer:daily-pass")
    try:
        hold = acquire_company_lock(other, sid, wait_s=0)
        before = _counts(db)
        for act in (
            lambda: steward.approve(
                db, cid, by=STEWARD, note="test: the filing cover states this count; vendor agrees"
            ),
            lambda: _correct(db, sid),
            lambda: steward.dismiss(db, cid, by=STEWARD, reason="no"),
            lambda: steward.pin(db, sid, "shares_outstanding", by=STEWARD),
        ):
            with pytest.raises(CompanyLockBusy):
                act()
        assert _counts(db) == before
        hold.release()
        steward.approve(
            db, cid, by=STEWARD, note="test: the filing cover states this count; vendor agrees"
        )  # the company is free again
    finally:
        other.close()


def test_a_running_repair_makes_every_company_busy(db, no_wait):
    from pipeline.run_lock import acquire_repair_lock

    sid = _company(db)
    before = _counts(db)
    repair = acquire_repair_lock(holder="test repair", wait_s=0)
    try:
        with pytest.raises(CompanyLockBusy) as exc:
            _correct(db, sid)
        assert exc.value.gate is True
    finally:
        repair.release()
    assert _counts(db) == before


def test_an_open_transaction_is_refused(db):
    """A steward action owns its transaction: started after the lock, so its write is the newest."""
    sid = _company(db)
    with db.cursor() as cur:
        cur.execute("SELECT 1")
    with pytest.raises(RuntimeError, match="open transaction"):
        _correct(db, sid)
    db.rollback()


# --- 0229: the count's share basis and the ratio's read day ----------------------------------------------------------


def _stored_0229(db, fact_id) -> tuple:
    db.rollback()
    with db.cursor() as cur:
        cur.execute(
            "SELECT count_basis_date, ads_ratio_read_on FROM fact_shares_outstanding WHERE id = %s",
            (fact_id,),
        )
        r = cur.fetchone()
    db.rollback()
    return r["count_basis_date"], r["ads_ratio_read_on"]


def test_approve_carries_the_candidates_basis_and_read_day(db):
    """SMX-shaped: the candidate's count is stated on the post-split basis of a day after its date; approve writes
    both 0229 fields as the candidate holds them, one fact and one decision."""
    sid = _company(db)
    cid = _flag(
        db,
        sid,
        D1,
        shares=1_795_943,
        ads_ratio=20,
        ads_ratio_status="known",
        count_basis_date=date(2026, 4, 2),
        ads_ratio_read_on=date(2026, 4, 30),
    )
    before = _counts(db)
    out = steward.approve(
        db, cid, by=STEWARD, note="test: the filing cover states this count; vendor agrees"
    )
    assert _stored_0229(db, out.fact_id) == (date(2026, 4, 2), date(2026, 4, 30))
    after = _counts(db)
    assert after["fact_shares_outstanding"] == before["fact_shares_outstanding"] + 1
    assert after["platform_value_decision"] == before["platform_value_decision"] + 1


def test_correct_sets_the_basis_including_the_counts_own_date(db):
    """The steward's Fix settles a withheld cap: a later day (post-split) or the count's own date (pre-split)."""
    sid = _company(db)
    later = steward.correct(
        db,
        sid,
        "shares_outstanding",
        {"shares": 1_795_943, "count_basis_date": date(2026, 4, 2)},
        source_ref=NEW_REF,
        event_date=D1,
        by=STEWARD,
        note="test: the filing cover states this count; vendor agrees",
    )
    assert _stored_0229(db, later.fact_id) == (date(2026, 4, 2), None)
    own = steward.correct(
        db,
        sid,
        "shares_outstanding",
        {"shares": 1_795_943, "count_basis_date": D2},
        source_ref=NEW_REF,
        event_date=D2,
        by=STEWARD,
        note="test: the filing cover states this count; vendor agrees",
    )
    assert _stored_0229(db, own.fact_id) == (D2, None)


# stands for "the day after today's market date", resolved inside the test
_TOMORROW = object()


@pytest.mark.parametrize(
    ("values", "kind"),
    [
        ({"count_basis_date": date(2026, 3, 30)}, "bad_values"),  # a basis before the count's date
        # a basis after today would skip every split before it
        ({"count_basis_date": _TOMORROW}, "bad_values"),
        (  # a read day after today, even with a known ratio
            {
                "ads_ratio": 2,
                "ads_ratio_status": "known",
                "ads_ratio_read_on": _TOMORROW,
            },
            "bad_values",
        ),
        ({"ads_ratio_read_on": D1}, "bad_ads"),  # a read day with no known ratio
        (
            {"ads_ratio_status": "unread", "ads_ratio_read_on": D1},
            "bad_ads",
        ),  # nor with an unread one
    ],
)
def test_correct_refuses_a_bad_basis_or_read_day(db, values, kind):
    # the clock is read here, inside the test, never at import (tests/test_no_import_clock)
    tomorrow = market_today() + timedelta(days=1)
    values = {k: (tomorrow if v is _TOMORROW else v) for k, v in values.items()}
    sid = _company(db)
    before = _counts(db)
    with pytest.raises(PlatformValueInvalid) as exc:
        steward.correct(
            db,
            sid,
            "shares_outstanding",
            {"shares": 1_000_000, **values},
            source_ref=NEW_REF,
            event_date=D1,
            by=STEWARD,
            note="test: the filing cover states this count; vendor agrees",
        )
    assert exc.value.kind == kind
    assert _counts(db) == before


def test_approve_refuses_a_candidate_whose_basis_is_after_today(db):
    """The same check on approve: a candidate holding a basis after today writes nothing."""
    sid = _company(db)
    cid = _flag(db, sid, D1, shares=1_000_000, count_basis_date=market_today() + timedelta(days=1))
    before = _counts(db)
    with pytest.raises(PlatformValueInvalid) as exc:
        steward.approve(
            db, cid, by=STEWARD, note="test: the filing cover states this count; vendor agrees"
        )
    assert exc.value.kind == "bad_values"
    assert _counts(db) == before


# --- 0229: a Fix never lifts a withheld basis by dropping the acceptance ----------------------------------------------

COUNT_DAY = date(2026, 1, 10)  # test dates: a count dated before a 1-for-10 split, filed after it
SPLIT_DAY = date(2026, 2, 20)
FILED = datetime(2026, 3, 10, 21, 0, tzinfo=timezone.utc)


def _split_1_for_10(db, sid: UUID) -> None:
    _listed_split(db, sid, SPLIT_DAY, 10, 1)


def _listed_split(db, sid: UUID, day: date, old: int, new: int, status: str = "confirmed") -> None:
    from repositories import split_repo

    split_repo.append_version(
        db,
        tenant_id=DATA_TENANT_ID,
        security_id=sid,
        key_date=day,
        values={
            "effective_date": day,
            "ratio_from": old,
            "ratio_to": new,
            "status": status,
            "confirmed_via": "auto:sec+polygon" if status == "confirmed" else None,
            "value_source": "sec",
            "valid_from": day,
        },
        action=split_repo.ACTION_DETECT,
        author=split_repo.AUTHOR_DETECT,
    )
    db.commit()


def _filed_count(db, sid: UUID, **ads_fields) -> None:
    ingest_shares_outstanding(
        db,
        sid,
        shares=50_000_000,
        source="cover",
        source_ref=OLD_REF,
        event_date=COUNT_DAY,
        ratified_by="auto",
        tenant_id=DATA_TENANT_ID,
        recorded_at=T0,
        filing_accession="0000000007-26-000001",
        filing_accepted=FILED,
        **ads_fields,
    )
    db.commit()


def _ratio_fix(db, sid: UUID, cache, **extra):
    return steward.correct(
        db,
        sid,
        "shares_outstanding",
        {"shares": 50_000_000, "ads_ratio": 2, "ads_ratio_status": "known", **extra},
        source_ref=NEW_REF,
        event_date=COUNT_DAY,
        by=STEWARD,
        cache_dir=cache,
        note="test: the filing cover states this count; vendor agrees",
    )


def _stored(db, fact_id) -> dict:
    db.rollback()
    with db.cursor() as cur:
        cur.execute("SELECT * FROM fact_shares_outstanding WHERE id = %s", (fact_id,))
        r = cur.fetchone()
    db.rollback()
    return r


def test_a_ratio_only_fix_on_a_count_whose_basis_is_withheld_is_refused(db, tmp_path):
    """The stored count was filed after a split dated after it, with no basis: the reader withholds its cap. A
    ratio-only Fix takes no acceptance (another statement), so with no basis it would read as unfiled and put the
    split on the count unasked: refused, nothing written. The cache is empty, so no filing could date it.
    """
    sid = _company(db)
    _split_1_for_10(db, sid)
    _filed_count(db, sid)
    before = _counts(db)
    with pytest.raises(PlatformValueInvalid) as exc:
        _ratio_fix(db, sid, tmp_path)
    assert exc.value.kind == "bad_values"
    assert "count basis in the same Fix" in str(exc.value)
    assert _counts(db) == before


def test_the_same_fix_with_a_basis_is_written_and_prices_the_split_once(db, tmp_path):
    from domain import ads
    from domain.splits import listed_from_row
    from repositories import split_repo

    sid = _company(db)
    _split_1_for_10(db, sid)
    _filed_count(db, sid)
    before = _counts(db)
    out = _ratio_fix(
        db, sid, tmp_path, count_basis_date=COUNT_DAY
    )  # pre-split: the count's own date
    assert _counts(db)["fact_shares_outstanding"] == before["fact_shares_outstanding"] + 1
    row = _stored(db, out.fact_id)
    assert (row["filing_accepted"], row["count_basis_date"]) == (None, COUNT_DAY)
    splits = [
        listed_from_row(v.model_dump())
        for v in split_repo.latest_versions(db, tenant_id=DATA_TENANT_ID, security_ids=[sid])
    ]
    db.rollback()
    scale = ads.count_scale(row, splits, market_today())
    assert scale.k == 10  # the 1-for-10 once, from the count's basis


def test_a_ratio_only_fix_with_no_split_between_count_and_filing_is_written_as_today(db, tmp_path):
    sid = _company(db)
    _filed_count(db, sid)
    before = _counts(db)
    out = _ratio_fix(db, sid, tmp_path)
    assert _counts(db)["fact_shares_outstanding"] == before["fact_shares_outstanding"] + 1
    row = _stored(db, out.fact_id)
    assert (row["filing_accepted"], row["count_basis_date"]) == (None, None)  # counts from its save


def test_approve_of_a_ratio_only_candidate_on_a_withheld_count_is_refused(db, tmp_path):
    """The approve path writes through the same writer: a candidate that restates the count with another ratio and
    no basis is refused the same way; correct it with a basis instead."""
    sid = _company(db)
    _split_1_for_10(db, sid)
    _filed_count(db, sid)
    cid = _flag(db, sid, COUNT_DAY, shares=50_000_000, ads_ratio=2, ads_ratio_status="known")
    before = _counts(db)
    with pytest.raises(PlatformValueInvalid) as exc:
        steward.approve(
            db,
            cid,
            by=STEWARD,
            cache_dir=tmp_path,
            note="test: the filing cover states this count; vendor agrees",
        )
    assert exc.value.kind == "bad_values"
    assert _counts(db) == before


# --- the general rule: no acceptance and no basis, with a live split after the count's date ---------------------


def _fix(db, sid: UUID, cache, shares: float, day: date, **extra):
    return steward.correct(
        db,
        sid,
        "shares_outstanding",
        {"shares": shares, **extra},
        source_ref=NEW_REF,
        event_date=day,
        by=STEWARD,
        cache_dir=cache,
        note="test: the filing cover states this count; vendor agrees",
    )


def _live_splits(db, sid: UUID) -> list:
    from domain.splits import listed_from_row
    from repositories import split_repo

    out = [
        listed_from_row(v.model_dump())
        for v in split_repo.latest_versions(db, tenant_id=DATA_TENANT_ID, security_ids=[sid])
    ]
    db.rollback()
    return out


@pytest.mark.parametrize(
    ("shares", "day"),
    [(50_000_001, COUNT_DAY), (50_000_000, COUNT_DAY + timedelta(days=1))],
    ids=["one-share-off", "one-day-off"],
)
def test_a_fix_near_a_filed_count_dated_before_a_live_split_is_refused(db, tmp_path, shares, day):
    """No stored version matches it and the empty cache finds no filing: it would be stored with no acceptance and
    no basis, and the reader would put the 1-for-10 on it unasked (it may already be post-split). Refused, nothing
    written."""
    sid = _company(db)
    _split_1_for_10(db, sid)
    _filed_count(db, sid)
    before = _counts(db)
    with pytest.raises(PlatformValueInvalid) as exc:
        _fix(db, sid, tmp_path, shares, day)
    assert exc.value.kind == "bad_values"
    assert (
        f"a split listed on {SPLIT_DAY.isoformat()} (its first trading session) falls after"
        in str(exc.value)
    )
    assert _counts(db) == before


@pytest.mark.parametrize(
    ("basis", "k"),
    [(COUNT_DAY + timedelta(days=1), 10), (SPLIT_DAY, 1)],
    ids=["pre-split", "post-split"],
)
def test_the_same_fix_with_a_basis_is_written_and_scaled_once(db, tmp_path, basis, k):
    from domain import ads

    sid = _company(db)
    _split_1_for_10(db, sid)
    _filed_count(db, sid)
    before = _counts(db)
    out = _fix(db, sid, tmp_path, 50_000_000, COUNT_DAY + timedelta(days=1), count_basis_date=basis)
    assert _counts(db)["fact_shares_outstanding"] == before["fact_shares_outstanding"] + 1
    row = _stored(db, out.fact_id)
    assert ads.count_scale(row, _live_splits(db, sid), market_today()).k == k


def test_a_derived_count_dated_after_the_split_is_written(db, tmp_path):
    sid = _company(db)
    _split_1_for_10(db, sid)
    _filed_count(db, sid)
    out = _fix(db, sid, tmp_path, 4_999_000, date(2026, 3, 31))
    row = _stored(db, out.fact_id)
    assert (row["filing_accepted"], row["count_basis_date"]) == (None, None)


def test_a_bway_shaped_fix_is_not_refused(db, tmp_path):
    """BWAY's shape (test dates): a count at ratio 2 with its stated change on 2026-03-03, the ADS's 2-for-1 listed as
    a split that day. That split is the ADS's, not the ordinary count's: it leaves no basis open."""
    sid = _company(db)
    _listed_split(db, sid, date(2026, 3, 3), 1, 2)
    out = _fix(
        db,
        sid,
        tmp_path,
        39_165_806,
        date(2026, 1, 30),
        ads_ratio=2,
        ads_ratio_status="known",
        ads_ratio_changes_on=date(2026, 3, 3),
    )
    row = _stored(db, out.fact_id)
    assert (row["filing_accepted"], row["count_basis_date"]) == (None, None)


# --- a basis on a split's legal date, and a split still in review ------------------------------------------------
#
# Real shapes, modeled with test counts and a test 1-for-10 (the rules read only the dates): a split legally effective
# Friday 2026-09-11, listed Monday 2026-09-14; a filing that says "effected on August 17, 2026", listed 2026-08-20.


@pytest.mark.parametrize(
    ("legal", "listed"),
    [(date(2026, 9, 11), date(2026, 9, 14)), (date(2026, 8, 17), date(2026, 8, 20))],
    ids=["friday-to-monday", "three-sessions"],
)
def test_a_basis_on_the_legal_date_before_the_listed_session_is_refused(
    db, tmp_path, legal, listed
):
    """Stored, the reader would apply the split again (the cap ten times too low): refused, naming the listed date;
    the same Fix with the listed date is written and scales by 1."""
    from domain import ads

    sid = _company(db)
    _listed_split(db, sid, listed, 10, 1)
    before = _counts(db)
    with pytest.raises(PlatformValueInvalid) as exc:
        _fix(db, sid, tmp_path, 5_000_000, date(2026, 6, 30), count_basis_date=legal)
    assert exc.value.kind == "bad_values"
    assert legal.isoformat() in str(exc.value) and f"Choose one: {listed.isoformat()}" in str(
        exc.value
    )
    assert _counts(db) == before
    out = _fix(db, sid, tmp_path, 5_000_000, date(2026, 6, 30), count_basis_date=listed)
    assert ads.count_scale(_stored(db, out.fact_id), _live_splits(db, sid), market_today()).k == 1


def test_a_basis_on_the_counts_own_date_before_the_listed_session_is_written(db, tmp_path):
    """The 10-Q shape: the count dated 2026-09-11 (the legal date), split listed 2026-09-14. A basis equal to the
    count's date is the documented "pre-split": written, the split applied once."""
    from domain import ads

    sid = _company(db)
    _listed_split(db, sid, date(2026, 9, 14), 10, 1)
    counted = date(2026, 9, 11)
    out = _fix(db, sid, tmp_path, 50_000_000, counted, count_basis_date=counted)
    assert ads.count_scale(_stored(db, out.fact_id), _live_splits(db, sid), market_today()).k == 10


def test_approve_of_a_candidate_whose_basis_is_the_legal_date_is_refused(db, tmp_path):
    """A candidate stored before the machine moved a basis to the listed date: Approve is refused the same way; the
    Fix with the listed date is the way through."""
    sid = _company(db)
    _listed_split(db, sid, date(2026, 9, 14), 10, 1)
    cid = _flag(db, sid, date(2026, 6, 30), shares=5_000_000, count_basis_date=date(2026, 9, 11))
    with pytest.raises(PlatformValueInvalid) as exc:
        steward.approve(
            db,
            cid,
            by=STEWARD,
            cache_dir=tmp_path,
            note="test: the filing cover states this count; vendor agrees",
        )
    assert "2026-09-14" in str(exc.value)


def test_a_count_before_a_split_still_in_review_needs_a_basis(db, tmp_path):
    """A split in review is not applied today, but once confirmed it is: a count stored with no acceptance and no
    basis would then be scaled by it unasked. Refused until the Fix says which basis; with one, written.
    """
    sid = _company(db)
    _listed_split(db, sid, SPLIT_DAY, 10, 1, status="needs_review")
    before = _counts(db)
    with pytest.raises(PlatformValueInvalid) as exc:
        _fix(db, sid, tmp_path, 50_000_000, COUNT_DAY)
    assert exc.value.kind == "bad_values" and SPLIT_DAY.isoformat() in str(exc.value)
    assert _counts(db) == before
    out = _fix(db, sid, tmp_path, 50_000_000, COUNT_DAY, count_basis_date=COUNT_DAY)
    assert _stored(db, out.fact_id)["count_basis_date"] == COUNT_DAY


# --- round 3: a count the share basis holds is never approved as it stands ---------------------------------------
#
# The machine holds a count (``count-basis-unread`` / ``count-basis-open``) when it cannot say which share basis the
# count is on. Approved as it stands, the count would be stored with no basis; once the split is in force the reader
# applies it (it cannot tell a held post-split count from a pre-split one), the cap off by the ratio, no flag. The
# refusal never depends on the candidate's filing acceptance.

HELD_FILED = datetime(2026, 11, 25, 15, 0, tzinfo=timezone.utc)


def _held(db, sid: UUID, flag: str, accepted: datetime | None) -> UUID:
    cid = repo.append_candidate(
        db,
        security_id=sid,
        fact_type="shares_outstanding",
        outcome="flag",
        flags=["annual-cover", flag],
        source="annual-cover",
        source_ref=NEW_REF,
        event_date=D2,
        shares=30_000_000,
        filing_accession="0000000007-26-000002" if accepted is not None else None,
        filing_accepted=accepted,
    )
    db.commit()
    return cid


@pytest.mark.parametrize("accepted", [HELD_FILED, None], ids=["with-acceptance", "no-acceptance"])
@pytest.mark.parametrize("flag", ["count-basis-unread", "count-basis-open"])
def test_approve_of_a_basis_held_candidate_is_refused(db, tmp_path, flag, accepted):
    sid = _company(db)
    cid = _held(db, sid, flag, accepted)
    before = _counts(db)
    with pytest.raises(PlatformValueInvalid) as exc:
        steward.approve(
            db,
            cid,
            by=STEWARD,
            cache_dir=tmp_path,
            note="test: the filing cover states this count; vendor agrees",
        )
    assert exc.value.kind == "no_basis"
    assert "count basis" in str(exc.value) and "Fix" in str(exc.value)
    assert _counts(db) == before


def test_approve_after_an_undone_fix_of_a_held_candidate_is_still_refused(db, tmp_path):
    """WB#1: the Fix that settles the basis can be undone; the candidate reads as awaiting again, and its Approve is
    refused exactly as before the Fix."""
    sid = _company(db)
    cid = _held(db, sid, "count-basis-unread", HELD_FILED)
    fixed = steward.correct(
        db,
        sid,
        "shares_outstanding",
        {"shares": 30_000_000, "count_basis_date": D2},
        source_ref=NEW_REF,
        event_date=D2,
        by=STEWARD,
        candidate_id=cid,
        cache_dir=tmp_path,
        note="test: the filing cover states this count; vendor agrees",
    )
    steward.undo(db, fixed.decision_id, by=STEWARD)
    before = _counts(db)
    with pytest.raises(PlatformValueInvalid) as exc:
        steward.approve(
            db,
            cid,
            by=STEWARD,
            cache_dir=tmp_path,
            note="test: the filing cover states this count; vendor agrees",
        )
    assert exc.value.kind == "no_basis"
    assert _counts(db) == before


def _announced_ahead(db, sid: UUID) -> date:
    """A split announced with its first session ten days after today: not in force yet."""
    day = market_today() + timedelta(days=10)
    _listed_split(db, sid, day, 10, 1, status="announced")
    return day


@pytest.mark.parametrize("action", ["approve", "fix"])
def test_a_count_with_no_basis_before_a_split_not_yet_in_force_is_refused_with_an_acceptance(
    db, tmp_path, action
):
    """A count stored now with no basis has every later split put on it once that split takes effect, and nothing
    on the read side tells a post-split count from a pre-split one. The write is refused whatever its acceptance;
    with the basis set (the count's own date: pre-split) it is written."""
    sid = _company(db)
    ahead = _announced_ahead(db, sid)
    cid = _held(db, sid, "dual-class", HELD_FILED)
    before = _counts(db)
    with pytest.raises(PlatformValueInvalid) as exc:
        if action == "approve":
            steward.approve(
                db,
                cid,
                by=STEWARD,
                cache_dir=tmp_path,
                note="test: the filing cover states this count; vendor agrees",
            )
        else:
            steward.correct(
                db,
                sid,
                "shares_outstanding",
                {"shares": 30_000_000},
                source_ref=NEW_REF,
                event_date=D2,
                by=STEWARD,
                candidate_id=cid,
                cache_dir=tmp_path,
                note="test: the filing cover states this count; vendor agrees",
            )
    assert exc.value.kind == "bad_values"
    assert ahead.isoformat() in str(exc.value) and "not in force yet" in str(exc.value)
    assert _counts(db) == before
    out = steward.correct(
        db,
        sid,
        "shares_outstanding",
        {"shares": 30_000_000, "count_basis_date": D2},
        source_ref=NEW_REF,
        event_date=D2,
        by=STEWARD,
        candidate_id=cid,
        cache_dir=tmp_path,
        note="test: the filing cover states this count; vendor agrees",
    )
    assert _stored(db, out.fact_id)["count_basis_date"] == D2
