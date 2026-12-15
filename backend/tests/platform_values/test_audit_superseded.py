"""An audit finding on a share count SINCE REPLACED (``platform_values.flags.audit_findings_by_company``) and what
the audit's ``--apply`` (``platform_values.audit.apply_flags``) does about it, from real rows.

What these tests pin:

- "replaced" is read through the as-of read: a finding is superseded when the fact it saw is not the fact the read
  path picks today; a newer filing replaces it, and an undo that sets the newer version aside makes it current again;
- a superseded finding stays open (nothing closes or deletes it) and carries the value it was about and the value
  shown now;
- ``apply_flags``: an open USER flag still blocks, even on a replaced value; an open audit finding blocks only when it
  is on the value shown today; a superseded finding does not block, the running steward's own included (one open
  finding per fact, 0241), and a second run raises nothing (the table's rows counted, not the read); a user still
  holds one open flag per value;
- the split costs a fixed number of statements whatever the number of findings.

DB-backed (the shared ``db`` fixture; skips when Postgres is unreachable).
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from uuid import UUID, uuid4

import psycopg
import pytest

from db.session import connect
from domain.scopes import DATA_TENANT_ID
from ingest.shares import ingest_shares_outstanding
from platform_values import audit as au
from platform_values import flags, steward
from tests.workspaces import new_workspace

STEWARD = "steward@example.test"
OLD_REF = "https://www.sec.gov/Archives/edgar/data/7/0001-q1.htm"
NEW_REF = "https://www.sec.gov/Archives/edgar/data/7/0002-q2.htm"
D1, D2 = date(2026, 3, 31), date(2026, 6, 30)
T0 = datetime(2026, 7, 1, tzinfo=timezone.utc)


@pytest.fixture
def no_wait(monkeypatch):
    from domain.settings import get_settings

    monkeypatch.setenv("ALPHADECK_INGEST_LOCK_REQUEST_WAIT_S", "0")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _company(db, ticker: str) -> UUID:
    sid = uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, name, cik, valid_from) "
            "VALUES (%s, %s, %s, %s, %s, %s)",
            (sid, DATA_TENANT_ID, ticker, f"{ticker} Corp", "0000000007", date(2026, 1, 1)),
        )
    return sid


def _user(db, role: str = "super_admin") -> UUID:
    uid = uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO app_user (id, email, display_name, password_hash, role, workspace_id) "
            "VALUES (%s, %s, 'u', 'x', %s, %s)",
            (uid, f"{uid.hex}@example.test", role, new_workspace(db, "superseded")),
        )
    return uid


def _shares(db, sid: UUID, ref: str, d: date, count: float) -> UUID:
    return ingest_shares_outstanding(
        db,
        sid,
        shares=count,
        source="cover",
        source_ref=ref,
        event_date=d,
        ratified_by="auto",
        tenant_id=DATA_TENANT_ID,
        recorded_at=T0,
    )


def _finding(db, raiser: UUID, sid: UUID) -> dict:
    row = flags.raise_audit_finding(
        db,
        steward_user_id=raiser,
        security_id=sid,
        value_type="shares_outstanding",
        note="Audit: [key ab] stale-18m: old",
    ).flag
    db.commit()
    return row


def _count(db, table: str = "value_flag") -> int:
    db.rollback()
    with db.cursor() as cur:
        cur.execute(f"SELECT count(*) AS n FROM {table}")  # noqa: S608 — fixed names
        n = cur.fetchone()["n"]
    db.rollback()
    return n


def _report(sid: UUID, fact_id: UUID, ticker: str) -> au.AuditReport:
    """A report with one LOUD row on the company's share count (direct input: the findings' words do not matter
    here, only that the row is loud and names the fact)."""
    row = au.AuditRow(
        security_id=sid,
        ticker=ticker,
        fact_id=fact_id,
        value=30_000_000,
        valid_from=D2,
        source="cover",
        source_ref=NEW_REF,
        ratified_by="auto",
        ads_ratio=None,
        ads_ratio_status=None,
        findings=[au.Finding("stale-18m", au.HIGH, "old")],
    )
    assert row.loud
    return au.AuditReport(today=date(2026, 12, 14), rows=[row], database="test", cache_dir="")


def _split(db, sid: UUID) -> flags.AuditFindings:
    db.rollback()
    got = flags.audit_findings_by_company(db, [sid]).get(sid)
    db.rollback()
    assert got is not None
    return got


# --- the read ----------------------------------------------------------------------------------------------------


def test_a_finding_on_a_replaced_value_is_superseded_and_stays_open(db):
    sid = _company(db, "SUPER")
    steward_id = _user(db)
    old = _shares(db, sid, OLD_REF, D1, 10_000_000)
    db.commit()
    finding = _finding(db, steward_id, sid)
    assert finding["seen_fact_id"] == old
    got = _split(db, sid)
    assert got.superseded == () and got.current is not None and got.current.shares == 1

    new = _shares(
        db, sid, NEW_REF, D2, 30_000_000
    )  # a newer filing: the machine replaces the value
    db.commit()
    got = _split(db, sid)
    assert got.current is None
    (sup,) = got.superseded
    assert (sup.id, sup.seen_fact_id, sup.opened_at) == (
        finding["id"],
        old,
        finding["opened_at"],
    )
    assert sup.seen is not None and float(sup.seen["shares"]) == 10_000_000
    assert (
        sup.shown is not None
        and sup.shown["id"] == new
        and float(sup.shown["shares"]) == 30_000_000
    )
    # read-side only: the row is still open and nothing else was written
    assert _count(db) == 1
    db.rollback()
    still = flags.open_by_company(db, [sid])[sid]
    db.rollback()
    assert still.audit is not None and still.audit.shares == 1


def test_an_undo_that_brings_the_old_value_back_makes_the_finding_current_again(db, no_wait):
    sid = _company(db, "UNDO")
    steward_id = _user(db)
    old = _shares(db, sid, OLD_REF, D1, 10_000_000)
    db.commit()
    _finding(db, steward_id, sid)
    fixed = steward.correct(
        db,
        sid,
        "shares_outstanding",
        {"shares": 30_000_000},
        source_ref=NEW_REF,
        event_date=D2,
        by=STEWARD,
        note="test: the filing cover states this count; vendor agrees",
    )
    got = _split(db, sid)
    assert [s.seen_fact_id for s in got.superseded] == [old]
    assert got.superseded[0].shown is not None and got.superseded[0].shown["id"] == fixed.fact_id

    assert fixed.decision_id is not None
    steward.undo(db, fixed.decision_id, by=STEWARD, reason="wrong filing")
    got = _split(db, sid)
    assert got.superseded == ()
    assert got.current is not None and got.current.shares == 1


def test_the_split_costs_a_fixed_number_of_statements(db, monkeypatch):
    steward_id = _user(db)

    def scene(n: int) -> list[UUID]:
        ids = []
        for i in range(n):
            sid = _company(db, f"S{n}X{i}")
            # one filing per company (a filing's link and record time are unique in the table)
            _shares(db, sid, OLD_REF.replace("0001", f"1{n}{i}"), D1, 10_000_000)
            db.commit()
            _finding(db, steward_id, sid)
            _shares(db, sid, NEW_REF.replace("0002", f"2{n}{i}"), D2, 30_000_000)
            db.commit()
            ids.append(sid)
        return ids

    one, five = scene(1), scene(5)
    seen: list[str] = []
    real = psycopg.Cursor.execute

    def counting(self, query, *args, **kwargs):
        seen.append(str(query)[:60])
        return real(self, query, *args, **kwargs)

    monkeypatch.setattr(psycopg.Cursor, "execute", counting)
    db.rollback()
    assert len(flags.audit_findings_by_company(db, one)[one[0]].superseded) == 1
    few = len(seen)
    seen.clear()
    got = flags.audit_findings_by_company(db, five)
    db.rollback()
    assert sum(len(g.superseded) for g in got.values()) == 5
    assert len(seen) == few, seen


# --- apply ---------------------------------------------------------------------------------------------------------


def test_apply_raises_over_another_stewards_superseded_finding_once(db):
    sid = _company(db, "OTHER")
    first, second = _user(db), _user(db)
    _shares(db, sid, OLD_REF, D1, 10_000_000)
    db.commit()
    _finding(db, first, sid)
    new = _shares(db, sid, NEW_REF, D2, 30_000_000)
    db.commit()
    rep = _report(sid, new, "OTHER")

    before = _count(db)
    res, stopped = au.apply_flags(connect, rep, steward_user_id=second)
    assert stopped is None and res.raised == [f"OTHER ({sid})"] and res.skipped_open == []
    assert _count(db) == before + 1
    got = _split(db, sid)
    assert got.current is not None and got.current.shares == 1  # the new one, on the value shown
    assert len(got.superseded) == 1  # the old one stays open, never closed by the audit

    # a second run raises nothing: the new finding is on the value shown today
    res, stopped = au.apply_flags(connect, rep, steward_user_id=second)
    assert stopped is None and res.raised == []
    assert res.skipped_open == [(f"OTHER ({sid})", au.SKIP_FINDING)]
    assert _count(db) == before + 1


def _row(db, flag_id: UUID) -> dict:
    db.rollback()
    with db.cursor() as cur:
        cur.execute("SELECT * FROM value_flag WHERE id = %s", (flag_id,))
        row = dict(cur.fetchone())
    db.rollback()
    return row


def test_the_same_steward_raises_on_the_new_value_beside_the_old_finding(db, no_wait):
    """The real case: steward S's finding on F1; F2 replaces F1; S's apply raises on F2 and both stay open (one per
    fact, 0241). A second apply raises nothing. An undo that brings F1 back makes the F1 finding current and the F2
    one superseded. Closing the F2 finding leaves the F1 row untouched, and its reopen works beside it (WB#1).
    """
    sid = _company(db, "REAL")
    s_id = _user(db)
    f1 = _shares(db, sid, OLD_REF, D1, 10_000_000)
    db.commit()
    first = _finding(db, s_id, sid)
    fixed = steward.correct(
        db,
        sid,
        "shares_outstanding",
        {"shares": 30_000_000},
        source_ref=NEW_REF,
        event_date=D2,
        by=STEWARD,
        note="test: the filing cover states this count; vendor agrees",
    )
    f2 = fixed.fact_id
    assert f2 is not None and f2 != f1

    before = _count(db)
    res, stopped = au.apply_flags(connect, _report(sid, f2, "REAL"), steward_user_id=s_id)
    assert stopped is None and res.raised == [f"REAL ({sid})"] and res.skipped_open == []
    assert _count(db) == before + 1  # two open rows of the same steward on one value
    got = _split(db, sid)
    assert [x.id for x in got.superseded] == [first["id"]]  # F1's: the quiet fold, not owed
    assert got.current is not None and got.current.shares == 1  # F2's: owed
    db.rollback()
    with db.cursor() as cur:
        cur.execute(
            "SELECT id, seen_fact_id FROM value_flag WHERE security_id = %s AND closed_at IS NULL "
            "ORDER BY opened_at",
            (sid,),
        )
        open_rows = [dict(r) for r in cur.fetchall()]
    db.rollback()
    assert [r["seen_fact_id"] for r in open_rows] == [f1, f2]
    second = open_rows[1]["id"]

    res, _ = au.apply_flags(connect, _report(sid, f2, "REAL"), steward_user_id=s_id)
    assert res.raised == [] and res.skipped_open == [(f"REAL ({sid})", au.SKIP_FINDING)]
    assert _count(db) == before + 1

    # an undo brings F1 back: the F1 finding is current (owed) again, the F2 one superseded
    assert fixed.decision_id is not None
    steward.undo(db, fixed.decision_id, by=STEWARD, reason="wrong filing")
    got = _split(db, sid)
    assert [x.id for x in got.superseded] == [second]
    assert got.current is not None and got.current.shares == 1
    res, _ = au.apply_flags(connect, _report(sid, f1, "REAL"), steward_user_id=s_id)
    assert res.raised == [] and res.skipped_open == [(f"REAL ({sid})", au.SKIP_FINDING)]

    # closing the F2 finding closes that row by id; the F1 row is untouched
    f1_row = _row(db, first["id"])
    flags.close(
        db,
        second,
        outcome="kept",
        note="value set aside: the fix from the 10-Q cover stands",
        decision_id=None,
        closed_by=STEWARD,
    )
    db.commit()
    assert _row(db, first["id"]) == f1_row
    assert _row(db, second)["outcome"] == "kept"
    # its inverse: the reopen is refused only by an open finding on the SAME fact
    reopened = flags.reopen(db, second, reopened_by=STEWARD)
    db.commit()
    assert reopened["seen_fact_id"] == f2 and _count(db) == before + 2
    with pytest.raises(flags.FlagConflict):
        flags.raise_audit_finding(
            db,
            steward_user_id=s_id,
            security_id=sid,
            value_type="shares_outstanding",
            note="Audit: [key ab] again",
        )  # F1 is shown and S's finding on F1 is open
    db.rollback()


def test_a_user_still_cannot_hold_two_open_flags_on_one_value(db):
    sid = _company(db, "ONEUSER")
    plain = _user(db, role="user")
    _shares(db, sid, OLD_REF, D1, 10_000_000)
    db.commit()

    def raise_one():
        return flags.raise_flag(
            db,
            user_id=plain,
            security_id=sid,
            value_type="shares_outstanding",
            note=None,
            charge=lambda: True,
        )

    raise_one()
    db.commit()
    _shares(db, sid, NEW_REF, D2, 30_000_000)  # a new value: a user's flag is still one per value
    db.commit()
    with pytest.raises(flags.FlagConflict):
        raise_one()
    db.rollback()
    with pytest.raises(psycopg.errors.UniqueViolation):  # the index itself (0241's user index)
        with db.cursor() as cur:
            cur.execute(
                "INSERT INTO value_flag (user_id, security_id, value_type, origin) "
                "VALUES (%s, %s, 'shares_outstanding', 'user')",
                (plain, sid),
            )
    db.rollback()
    assert _count(db) == 1


def test_apply_still_skips_a_users_open_flag_on_a_replaced_value(db):
    sid = _company(db, "USER")
    me, plain = _user(db), _user(db, role="user")
    _shares(db, sid, OLD_REF, D1, 10_000_000)
    db.commit()
    flags.raise_flag(
        db,
        user_id=plain,
        security_id=sid,
        value_type="shares_outstanding",
        note="looks off",
        charge=lambda: True,
    )
    db.commit()
    new = _shares(db, sid, NEW_REF, D2, 30_000_000)
    db.commit()
    before = _count(db)
    res, _ = au.apply_flags(connect, _report(sid, new, "USER"), steward_user_id=me)
    assert res.raised == [] and res.skipped_open == [(f"USER ({sid})", au.SKIP_USER_FLAG)]
    assert _count(db) == before


def test_apply_still_skips_an_open_finding_on_the_value_shown(db):
    sid = _company(db, "CUR")
    first, second = _user(db), _user(db)
    fact = _shares(db, sid, OLD_REF, D1, 10_000_000)
    db.commit()
    _finding(db, first, sid)
    before = _count(db)
    res, _ = au.apply_flags(connect, _report(sid, fact, "CUR"), steward_user_id=second)
    assert res.raised == [] and res.skipped_open == [(f"CUR ({sid})", au.SKIP_FINDING)]
    assert _count(db) == before


# --- what is NOT superseded ----------------------------------------------------------------------------------------


def test_a_finding_stays_current_when_the_company_now_shows_no_value(db, no_wait):
    """Only "another fact is shown now" supersedes: a finding whose value was set aside and nothing replaced it is
    still current and owed."""
    sid = _company(db, "GONE")
    s_id = _user(db)
    db.commit()
    fixed = steward.correct(
        db,
        sid,
        "shares_outstanding",
        {"shares": 30_000_000},
        source_ref=NEW_REF,
        event_date=D2,
        by=STEWARD,
        note="test: the filing cover states this count; vendor agrees",
    )
    finding = _finding(db, s_id, sid)
    assert finding["seen_fact_id"] == fixed.fact_id
    assert fixed.decision_id is not None
    steward.undo(db, fixed.decision_id, by=STEWARD, reason="wrong filing")  # no value shown now
    got = _split(db, sid)
    assert got.superseded == ()
    assert got.current is not None and got.current.shares == 1


def test_a_finding_that_saw_no_value_stays_current_when_one_is_applied_later(db):
    sid = _company(db, "LATE")
    s_id = _user(db)
    db.commit()
    finding = _finding(db, s_id, sid)
    assert finding["seen_fact_id"] is None
    _shares(db, sid, OLD_REF, D1, 10_000_000)
    db.commit()
    got = _split(db, sid)
    assert got.superseded == ()
    assert got.current is not None and got.current.shares == 1


# --- reopen: per fact for a finding, per value for a user's flag -------------------------------------------------


def _refusal(db, sid: UUID, flag_id: UUID, origin: str) -> str | None:
    db.rollback()
    company = flags.for_company(db, sid, origin=origin)  # type: ignore[arg-type]
    row = next(r for r in company.closed if r["id"] == flag_id)
    db.rollback()
    return flags.reopen_refusal(row, company)


def test_a_closed_finding_is_not_reopened_beside_an_open_one_on_the_same_fact(db):
    sid = _company(db, "SAME")
    s_id = _user(db)
    _shares(db, sid, OLD_REF, D1, 10_000_000)
    db.commit()
    first = _finding(db, s_id, sid)
    flags.close(
        db,
        first["id"],
        outcome="kept",
        note="kept: the 10-K cover states this count; vendor agrees",
        decision_id=None,
        closed_by=STEWARD,
    )
    db.commit()
    _finding(db, s_id, sid)  # a new one on the same fact
    assert _refusal(db, sid, first["id"], "audit") == "newer_finding_open"
    with pytest.raises(flags.FlagConflict) as refused:
        flags.reopen(db, first["id"], reopened_by=STEWARD)
    assert refused.value.kind == "newer_finding_open"
    db.rollback()


def test_a_closed_finding_is_reopened_beside_an_open_one_on_another_fact(db):
    sid = _company(db, "OTHERFACT")
    s_id = _user(db)
    _shares(db, sid, OLD_REF, D1, 10_000_000)
    db.commit()
    first = _finding(db, s_id, sid)
    flags.close(
        db,
        first["id"],
        outcome="kept",
        note="kept: the 10-K cover states this count; vendor agrees",
        decision_id=None,
        closed_by=STEWARD,
    )
    db.commit()
    _shares(db, sid, NEW_REF, D2, 30_000_000)
    db.commit()
    _finding(db, s_id, sid)  # open, on the new fact
    assert _refusal(db, sid, first["id"], "audit") is None
    flags.reopen(db, first["id"], reopened_by=STEWARD)
    db.commit()


def test_a_users_flag_keeps_its_per_value_reopen_rule_beside_an_audit_finding(db):
    """The page and the route agree for a user's flag exactly as before 0241: any open row of the same user on the
    value blocks its reopen, whatever its origin (here the same steward's own flag and finding)."""
    sid = _company(db, "MIXED")
    s_id = _user(db)
    _shares(db, sid, OLD_REF, D1, 10_000_000)
    db.commit()
    own = flags.raise_flag(
        db,
        user_id=s_id,
        security_id=sid,
        value_type="shares_outstanding",
        note="mine",
        charge=lambda: True,
    ).flag
    db.commit()
    flags.close(
        db,
        own["id"],
        outcome="kept",
        note="kept: the 10-K cover states this count; vendor agrees",
        decision_id=None,
        closed_by=STEWARD,
    )
    db.commit()
    _finding(db, s_id, sid)
    assert _refusal(db, sid, own["id"], "user") == "user_has_open_flag"
    with pytest.raises(flags.FlagConflict) as refused:
        flags.reopen(db, own["id"], reopened_by=STEWARD)
    assert refused.value.kind == "user_has_open_flag"
    db.rollback()
