"""Steward decisions per week (``GET /admin/queue-decisions``, ``app/routers/admin_queues.py``).

Real sign-ins (a steward and a plain user, each on a workspace of their own) and rows written straight into each
append-only decision log with a chosen stamp, so every count is checked against rows this file put there:

- per table: a steward's decision counts in its week, the system's own rows never count;
- an undo of a steward's decision counts as ``undone`` in the week of the UNDO; a steward's undo of a SYSTEM row
  counts as a decision made;
- a row older than the twelve weeks is not counted;
- a queue that cannot be counted honestly carries ``countable: false``, its reason and no numbers;
- a plain user gets 403, and the read writes nothing (the tables are counted before and after).

DB-backed (the shared ``db`` fixture; skips when Postgres is unreachable).
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, time, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

from app import auth
from app.deps import get_conn
from app.main import app
from app.routers import admin_queues
from domain.market_time import market_tz
from domain.price_feed_basis import BASIS_AUTO_ADOPT
from domain.scopes import DATA_TENANT_ID
from domain.settings import get_settings
from repositories import platform_value_repo
from tests.auth_fixtures import sign_out
from tests.workspaces import new_workspace

PASSWORD = "correct horse battery"
ROUTE = "/admin/queue-decisions"
TABLES = (
    "insider_amendment_decision",
    "insider_txn_hold_decision",
    "price_symbol_change",
    "price_feed_ack",
    "security_cik_change",
    "security_predecessor",
    "split_jump_dismissal",
    "split_filing_dismissal",
    "platform_value_decision",
    "value_flag",
    "security_split",
    "security_onboarding",
    "account_audit",
)


def _client(email: str) -> TestClient:
    c = TestClient(app, base_url="https://testserver", raise_server_exceptions=False)
    r = c.post("/auth/login", json={"email": email, "password": PASSWORD})
    assert r.status_code == 200, r.text
    return c


@pytest.fixture
def world(db, pinned_today, monkeypatch):
    sign_out(app)
    app.dependency_overrides[get_conn] = lambda: db
    with db.cursor() as cur:
        # the shared truncate of security_master cascades to every decision log; the auth tables are not in it
        cur.execute("TRUNCATE app_user CASCADE")
    auth.reset_throttle()
    monkeypatch.delenv("ALPHADECK_SYSTEM_TOKEN", raising=False)
    monkeypatch.delenv("ALPHADECK_COOKIE_SECURE", raising=False)
    get_settings.cache_clear()
    users = {}
    for key, role in (("s", "super_admin"), ("p", "user")):
        users[key] = auth.create_user(
            db,
            email=f"{key}@queues.test",
            display_name=key.upper(),
            password=PASSWORD,
            role=role,
            workspace_id=new_workspace(db, f"queues {key} {uuid.uuid4().hex[:6]}"),
        )
    sid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, name, cik, valid_from) "
            "VALUES (%s, %s, 'QQQQ', 'Queues Corp', '0000000007', '2026-01-01')",
            (sid, DATA_TENANT_ID),
        )
    db.commit()
    weeks = admin_queues.week_starts(pinned_today)
    yield {
        "weeks": weeks,
        "sid": sid,
        "users": users,
        "s": _client("s@queues.test"),
        "p": _client("p@queues.test"),
    }
    app.dependency_overrides.clear()
    auth.reset_throttle()
    get_settings.cache_clear()


def _at(world, weeks_ago: int, *, day: int = 2) -> datetime:
    """Noon on the market clock, ``day`` days into the week ``weeks_ago`` weeks before the one in progress."""
    monday = world["weeks"][-1] - timedelta(weeks=weeks_ago)
    return datetime.combine(monday + timedelta(days=day), time(12, 0), tzinfo=market_tz())


def _insert(db, table: str, **cols) -> uuid.UUID:
    """One row into a decision log, with the data tenant unless the table has none. Returns its id."""
    if table != "value_flag":
        cols = {"tenant_id": DATA_TENANT_ID, **cols}
    else:
        cols = {"origin": "user", **cols}  # the column has no default (0228)
    names = ", ".join(cols)
    marks = ", ".join(["%s"] * len(cols))
    with db.cursor() as cur:
        cur.execute(
            f"INSERT INTO {table} ({names}) VALUES ({marks}) RETURNING id",  # noqa: S608 — fixed names
            tuple(cols.values()),
        )
        rid = cur.fetchone()["id"]
    db.commit()
    return rid


def _counts(db) -> dict[str, int]:
    db.rollback()
    out = {}
    with db.cursor() as cur:
        for t in TABLES:
            cur.execute(f"SELECT count(*) AS n FROM {t}")  # noqa: S608 — a fixed list
            out[t] = cur.fetchone()["n"]
    db.rollback()
    return out


def _read(world) -> dict:
    r = world["s"].get(ROUTE)
    assert r.status_code == 200, r.text
    return r.json()


def _weeks(world, key: str) -> dict[int, tuple[int, int]]:
    """``{weeks ago: (made, undone)}`` for one queue, only the weeks with anything in them."""
    body = _read(world)
    row = next(q for q in body["queues"] if q["key"] == key)
    assert row["countable"] is True and row["reason"] is None
    assert [w["week_start"] for w in row["weeks"]] == body["weeks"]
    out = {}
    for i, w in enumerate(reversed(row["weeks"])):
        if w["made"] or w["undone"]:
            out[i] = (w["made"], w["undone"])
    return out


# --- the shape ---------------------------------------------------------------------------------------------------


def test_week_starts_are_twelve_mondays_ending_in_the_week_in_progress():
    weeks = admin_queues.week_starts(
        date(2027, 1, 3)
    )  # a Sunday: still the week of Monday 2026-12-28
    assert len(weeks) == 12 and weeks[-1] == date(2026, 12, 28)
    assert all(w.weekday() == 0 for w in weeks)
    assert [b - a for a, b in zip(weeks, weeks[1:], strict=False)] == [timedelta(weeks=1)] * 11
    assert admin_queues.week_starts(date(2026, 12, 28))[-1] == date(
        2026, 12, 28
    )  # a Monday is its own week


def test_an_empty_platform_answers_twelve_zero_weeks_per_counted_queue(world, db):
    body = _read(world)
    assert body["weeks"] == [w.isoformat() for w in world["weeks"]]
    assert body["time_zone"] == market_tz().key
    assert [q["key"] for q in body["queues"]] == [
        "insider_amendments",
        "insider_holds",
        "price_feed",
        "split_list",
        "split_dismissals",
        "shared_facts",
        "value_flags",
        "audit_findings",
        "onboarding",
    ]
    for q in body["queues"]:
        if q["countable"]:
            assert len(q["weeks"]) == 12
            assert all((w["made"], w["undone"]) == (0, 0) for w in q["weeks"])


def test_a_queue_that_cannot_be_counted_carries_its_reason_and_no_numbers(world, db):
    by = {q["key"]: q for q in _read(world)["queues"]}
    for key, table, word in (
        ("split_list", "security_split", "revoke and restore"),
        ("onboarding", "security_onboarding", "retry"),
    ):
        q = by[key]
        assert q["countable"] is False and q["weeks"] == []
        assert q["reason"].startswith("Not counted:") and word in q["reason"]
        assert q["tables"] == [table]
    assert all(by[k]["reason"] is None for k in by if by[k]["countable"])


# --- the counts, per table ---------------------------------------------------------------------------------------


def test_insider_amendment_decisions(world, db):
    sid = world["sid"]

    def decide(action: str, basis: str, weeks_ago: int, *, revokes=None, acc="0001-26-000001"):
        return _insert(
            db,
            "insider_amendment_decision",
            security_id=sid,
            amendment_accession=acc,
            action=action,
            reason="a reason",
            basis=basis,
            revokes=revokes,
            recorded_at=_at(world, weeks_ago),
        )

    mine = decide("apply", "operator:apply", 3)
    decide(
        "revoke", "operator:revoke", 0, revokes=mine
    )  # my undo of my decision, three weeks later
    decide("keep", "operator:keep", 3, acc="0001-26-000002")
    theirs = decide(
        "apply", "system:filer-correction", 1, acc="0001-26-000003"
    )  # the system's: never
    decide(
        "revoke", "operator:revoke", 1, revokes=theirs, acc="0001-26-000003"
    )  # overruling it: a decision
    again = decide("apply", "system:filer-correction", 2, acc="0001-26-000004")
    decide(
        "revoke", "system:relink", 2, revokes=again, acc="0001-26-000004"
    )  # the system's own undo: never
    decide("keep", "operator:keep", 12, acc="0001-26-000005")  # older than the twelve weeks
    assert _weeks(world, "insider_amendments") == {3: (2, 0), 1: (1, 0), 0: (0, 1)}


def test_insider_hold_decisions(world, db):
    sid = world["sid"]

    def decide(action: str, weeks_ago: int, *, seq: int, revokes=None, day: int = 2):
        return _insert(
            db,
            "insider_txn_hold_decision",
            security_id=sid,
            accession="0001-26-000009",
            txn_seq=seq,
            form="4",
            action=action,
            ratified_date=date(2026, 6, 1) if action == "approve" else None,
            reason="a reason",
            basis=f"steward:{action}",
            revokes=revokes,
            recorded_at=_at(world, weeks_ago, day=day),
        )

    approved = decide("approve", 2, seq=1, day=1)
    decide(
        "revoke", 2, seq=1, revokes=approved, day=3
    )  # decided and undone in one week: one of each
    decide("dismiss", 0, seq=2)
    assert _weeks(world, "insider_holds") == {2: (1, 1), 0: (1, 0)}


def test_price_feed_decisions_across_its_three_logs(world, db):
    sid = world["sid"]

    def symbol(action: str, basis: str, weeks_ago: int, *, undoes=None):
        return _insert(
            db,
            "price_symbol_change",
            security_id=sid,
            action=action,
            new_symbol="NEWQ" if action != "undo" else None,
            basis=basis,
            undoes=undoes,
            created_at=_at(world, weeks_ago),
        )

    def ack(action: str, weeks_ago: int, *, revokes=None):
        return _insert(
            db,
            "price_feed_ack",
            security_id=sid,
            action=action,
            reason="a reason",
            basis=f"operator:{action.replace('_', '-')}",
            revokes=revokes,
            created_at=_at(world, weeks_ago),
        )

    adopted = symbol("adopt", "operator:adopt", 5)
    symbol("undo", "operator:undo", 4, undoes=adopted)
    auto = symbol("adopt", BASIS_AUTO_ADOPT, 4)  # the nightly's own adopt: never counted
    symbol("undo", "operator:undo", 3, undoes=auto)  # the steward overruling it: a decision
    kept = ack("acknowledge", 5)
    ack("limited_history", 0)
    ack("revoke", 0, revokes=kept)
    _insert(
        db,
        "security_cik_change",
        security_id=sid,
        action="adopt",
        prior_cik="0000000007",
        new_cik="0000000008",
        prior_values=Jsonb({"cik": "0000000007"}),
        new_values=Jsonb({"cik": "0000000008"}),
        basis="operator:adopt-cik",
        created_at=_at(world, 1),
    )
    assert _weeks(world, "price_feed") == {5: (2, 0), 4: (0, 1), 3: (1, 0), 1: (1, 0), 0: (1, 1)}


def test_price_feed_counts_the_predecessor_links_and_their_undos(world, db):
    """S31 — a steward's predecessor link is a price-feed decision; its undo counts as undone."""
    sid = world["sid"]

    def link(action: str, weeks_ago: int, *, undoes=None):
        return _insert(
            db,
            "security_predecessor",
            security_id=sid,
            action=action,
            predecessor_cik="0000000007",
            successor_cik="0000000008",
            basis="operator:undo" if undoes else "operator:link-predecessor",
            undoes=undoes,
            created_at=_at(world, weeks_ago),
        )

    first = link("link", 4)
    link("undo", 2, undoes=first)
    link("link", 0)
    assert _weeks(world, "price_feed") == {4: (1, 0), 2: (0, 1), 0: (1, 0)}


def test_split_dismissals_of_jumps_and_filings(world, db):
    sid = world["sid"]
    jump = _insert(
        db,
        "split_jump_dismissal",
        security_id=sid,
        step_date=date(2026, 9, 1),
        action="dismiss",
        reason="a real move",
        author="operator:dismiss",
        recorded_at=_at(world, 6),
    )
    _insert(
        db,
        "split_jump_dismissal",
        security_id=sid,
        step_date=date(2026, 9, 1),
        action="undo",
        undoes=jump,
        reason="undone",
        author="operator:undo",
        recorded_at=_at(world, 5),
    )
    _insert(
        db,
        "split_filing_dismissal",
        security_id=sid,
        accession="0001234567-26-000001",
        action="dismiss",
        reason="not a split",
        author="operator:dismiss",
        recorded_at=_at(world, 6),
    )
    assert _weeks(world, "split_dismissals") == {6: (2, 0), 5: (0, 1)}


def test_shared_fact_decisions(world, db):
    sid = world["sid"]
    cand = platform_value_repo.append_candidate(
        db,
        security_id=sid,
        fact_type="shares_outstanding",
        outcome="flag",
        flags=["dual-class"],
        source="cover",
        source_ref="https://www.sec.gov/Archives/edgar/data/7/0002-q2.htm",
        event_date=date(2026, 9, 30),
        shares=30_000_000,
    )
    db.commit()

    def decide(action: str, weeks_ago: int, *, revokes=None):
        return _insert(
            db,
            "platform_value_decision",
            security_id=sid,
            fact_type="shares_outstanding",
            action=action,
            candidate_id=cand if action == "dismiss" else None,
            revokes=revokes,
            reason="a reason",
            decided_by="s@queues.test",
            recorded_at=_at(world, weeks_ago),
        )

    dismissed = decide("dismiss", 1)
    decide("undo", 0, revokes=dismissed)
    decide("dismiss", 0)
    assert _weeks(world, "shared_facts") == {1: (1, 0), 0: (1, 1)}


def test_user_flags_closed_and_reopened(world, db):
    sid, user = world["sid"], world["users"]["p"]

    def closed(outcome: str, weeks_ago: int, value_type: str) -> uuid.UUID:
        when = _at(world, weeks_ago)
        return _insert(
            db,
            "value_flag",
            user_id=user,
            security_id=sid,
            value_type=value_type,
            opened_at=when - timedelta(days=1),
            closed_at=when,
            closed_by="user" if outcome == "withdrawn" else "s@queues.test",
            outcome=outcome,
            outcome_note="kept: the filing says so" if outcome == "kept" else None,
        )

    kept = closed("kept", 2, "shares_outstanding")
    closed("withdrawn", 2, "cash_burn")  # the user's own withdrawal is not a steward's decision
    _insert(  # the steward reopened the kept one a week later: a NEW open row naming it
        db,
        "value_flag",
        user_id=user,
        security_id=sid,
        value_type="shares_outstanding",
        opened_at=_at(world, 1),
        reopens=kept,
        reopened_by="s@queues.test",
    )
    _insert(  # an open flag nobody decided
        db,
        "value_flag",
        user_id=user,
        security_id=sid,
        value_type="cash_burn",
        opened_at=_at(world, 0),
    )
    assert _weeks(world, "value_flags") == {2: (1, 0), 1: (0, 1)}
    assert _weeks(world, "audit_findings") == {}  # a user's flag never counts as a finding


def test_audit_findings_count_on_their_own_row(world, db):
    """An audit finding (``origin='audit'``, 0228) closed and reopened counts under "Audit findings", never under
    "Flags from users"."""
    sid, user = world["sid"], world["users"]["p"]
    when = _at(world, 3)
    kept = _insert(
        db,
        "value_flag",
        origin="audit",
        user_id=user,
        security_id=sid,
        value_type="shares_outstanding",
        note="Audit: [key ab] stale-18m: old",
        opened_at=when - timedelta(days=1),
        closed_at=when,
        closed_by="s@queues.test",
        outcome="kept",
        outcome_note="for the record",
    )
    _insert(
        db,
        "value_flag",
        origin="audit",
        user_id=user,
        security_id=sid,
        value_type="shares_outstanding",
        note="Audit: [key ab] stale-18m: old",
        opened_at=_at(world, 0),
        reopens=kept,
        reopened_by="s@queues.test",
    )
    by = {q["key"]: q for q in _read(world)["queues"]}
    assert by["audit_findings"]["label"] == "Audit findings"
    assert by["audit_findings"]["tables"] == ["value_flag"]
    assert _weeks(world, "audit_findings") == {3: (1, 0), 0: (0, 1)}
    assert _weeks(world, "value_flags") == {}


def test_a_week_is_cut_on_the_market_clock(world, db):
    """A decision stamped 03:00 UTC on a Monday is still Sunday evening in New York: the week before."""
    monday = world["weeks"][-1] - timedelta(weeks=2)
    stamp = datetime.combine(monday, time(3, 0), tzinfo=timezone.utc)
    assert stamp.astimezone(market_tz()).date() == monday - timedelta(days=1)
    _insert(
        db,
        "split_filing_dismissal",
        security_id=world["sid"],
        accession="0001234567-26-000002",
        action="dismiss",
        reason="not a split",
        author="operator:dismiss",
        recorded_at=stamp,
    )
    assert _weeks(world, "split_dismissals") == {3: (1, 0)}


# --- who may read, and what a read writes ------------------------------------------------------------------------


def test_a_plain_user_gets_403_and_no_credential_401(world, db):
    assert world["p"].get(ROUTE).status_code == 403
    bare = TestClient(app, base_url="https://testserver", raise_server_exceptions=False)
    assert bare.get(ROUTE).status_code == 401


def test_the_read_writes_nothing(world, db):
    _insert(
        db,
        "split_filing_dismissal",
        security_id=world["sid"],
        accession="0001234567-26-000003",
        action="dismiss",
        reason="not a split",
        author="operator:dismiss",
        recorded_at=_at(world, 0),
    )
    world["s"].get(ROUTE)  # the gate's own first touch, if any, is behind us
    before = _counts(db)
    assert before["split_filing_dismissal"] == 1
    assert world["s"].get(ROUTE).status_code == 200
    assert _counts(db) == before
