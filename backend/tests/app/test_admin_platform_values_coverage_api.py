"""FACT COVERAGE (``GET /admin/platform-values/coverage``), proven with REAL sign-ins.

Built like the queue's proof (``tests/app/test_admin_platform_values_queue_api.py``): plain users A (on W_A) and B
(on W_B) and the steward S (on W_S), none of them the data tenant. A and B hold the companies on cards in their own
workspaces, written straight to the tables so each card carries a recognizable secret name.

- One row per company on at least one live card in any workspace, with the ``ValueState`` of each value exactly as
  ``domain/platform_values.py`` names it: one seeded row per state, plus ``pending`` beside a shown value.
- Another workspace's card is a count: no thesis id or name, workspace id, link label or user is in the body.
- The state filter, the sorts and the page; the header totals never depend on them.
- A plain user gets 403; the read writes nothing (the tables are counted before and after).
- The number of SQL statements does not grow with the number of companies.

DB-backed (the shared ``db`` fixture; skips when Postgres is unreachable).
"""

from __future__ import annotations

import uuid
from datetime import date, timedelta

import psycopg
import pytest
from fastapi.testclient import TestClient

from app import auth
from app.deps import get_conn
from app.main import app
from dashboards.cache import CACHE
from domain.scopes import DATA_TENANT_ID
from domain.settings import get_settings
from ingest.cash_burn import ingest_cash_burn
from ingest.shares import ingest_shares_outstanding
from platform_values import flags as user_flags
from repositories import platform_value_repo as repo
from tests.auth_fixtures import sign_out

PASSWORD = "correct horse battery"
COVERAGE = "/admin/platform-values/coverage"
OLD_REF = "https://www.sec.gov/Archives/edgar/data/7/0001-q1.htm"
NEW_REF = "https://www.sec.gov/Archives/edgar/data/7/0002-q2.htm"
STEWARD = "s@cov.test"
TABLES = (
    "fact_shares_outstanding",
    "fact_cash_burn",
    "platform_value_decision",
    "extraction_candidate",
    "steward_pin",
    "value_flag",
    "thesis",
    "basket_member",
    "security_master",
    "security_change",
)


def _workspace(db, label: str) -> uuid.UUID:
    wid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO tenant (id, name, kind) VALUES (%s, %s, 'workspace')", (wid, label)
        )
    return wid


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
        cur.execute("TRUNCATE app_user CASCADE")  # the auth tables are not in the shared truncate
    auth.reset_throttle()
    monkeypatch.delenv("ALPHADECK_SYSTEM_TOKEN", raising=False)
    monkeypatch.delenv("ALPHADECK_COOKIE_SECURE", raising=False)
    get_settings.cache_clear()
    CACHE.clear()
    w_a, w_b, w_s = (_workspace(db, f"coverage proof {x}") for x in ("A", "B", "S"))
    users = {}
    for key, workspace, role in (("a", w_a, "user"), ("b", w_b, "user"), ("s", w_s, "super_admin")):
        users[key] = auth.create_user(
            db,
            email=f"{key}@cov.test",
            display_name=key.upper(),
            password=PASSWORD,
            role=role,
            workspace_id=workspace,
        )
    db.commit()
    yield {
        "asof": pinned_today,
        "w_a": w_a,
        "w_b": w_b,
        "w_s": w_s,
        "users": users,
        "a": _client("a@cov.test"),
        "b": _client("b@cov.test"),
        "s": _client(STEWARD),
        "cards": [],  # (thesis id, thesis name) of every card made
    }
    app.dependency_overrides.clear()
    auth.reset_throttle()
    get_settings.cache_clear()
    CACHE.clear()


def _company(db, ticker: str | None, *, name: str | None = None) -> uuid.UUID:
    sid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, name, cik, valid_from) "
            "VALUES (%s, %s, %s, %s, '0000000007', '2026-01-01')",
            (sid, DATA_TENANT_ID, ticker, name or (f"{ticker} Corp" if ticker else None)),
        )
    db.commit()
    return sid


def _card(world, db, who: str, rows: list[tuple[uuid.UUID, str | None]], *, archived=False):
    """A card in ``who``'s workspace holding ``rows`` = (company, link label or None)."""
    tid = uuid.uuid4()
    name = f"secret card of {who} {tid.hex[:8]}"
    workspace = world[f"w_{who}"]
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO thesis (id, tenant_id, name, narrative, archived_at) "
            "VALUES (%s, %s, %s, 'a secret narrative', CASE WHEN %s THEN now() END)",
            (tid, workspace, name, archived),
        )
        for i, (sid, segment) in enumerate(rows):
            cur.execute(
                "INSERT INTO basket_member (tenant_id, thesis_id, ordinal, ticker, role, security_id, "
                "segment) VALUES (%s, %s, %s, 'T', 'secret role', %s, %s)",
                (workspace, tid, i, sid, segment),
            )
    db.commit()
    world["cards"].append((tid, name))
    return tid


def _candidate(db, sid, d: date, *, fact_type: str = "shares_outstanding"):
    """A flagged candidate dated ``d``."""
    values = (
        {"shares": 30_000_000}
        if fact_type == "shares_outstanding"
        else {"cash_usd": 9_000_000, "quarterly_burn_usd": 1_500_000}
    )
    repo.append_candidate(
        db,
        security_id=sid,
        fact_type=fact_type,
        outcome="flag",
        flags=["dual-class"],
        source="cover",
        source_ref=NEW_REF,
        event_date=d,
        **values,
    )
    db.commit()


def _nothing(db, sid, reason: str, *, fact_type: str = "shares_outstanding"):
    repo.append_candidate(
        db, security_id=sid, fact_type=fact_type, outcome="nothing", reason=reason
    )
    db.commit()


def _value(db, sid, d: date, *, fact_type: str = "shares_outstanding", by: str = "auto"):
    common = dict(source_ref=OLD_REF, event_date=d, ratified_by=by, tenant_id=DATA_TENANT_ID)
    if fact_type == "shares_outstanding":
        ingest_shares_outstanding(db, sid, shares=10_000_000, source="cover", **common)
    else:
        ingest_cash_burn(
            db, sid, cash_usd=5_000_000, quarterly_burn_usd=1_000_000, source="10-Q", **common
        )
    db.commit()


def _user_flag(world, db, who: str, sid, value_type: str = "shares_outstanding"):
    user_flags.raise_flag(
        db,
        user_id=world["users"][who],
        security_id=sid,
        value_type=value_type,
        note="a secret note",
        charge=lambda: True,
    )
    db.commit()


def _counts(db) -> dict[str, int]:
    db.rollback()
    out = {}
    with db.cursor() as cur:
        for t in TABLES:
            cur.execute(f"SELECT count(*) AS n FROM {t}")  # noqa: S608 — a fixed list
            out[t] = cur.fetchone()["n"]
    db.rollback()
    return out


def _scene(world, db) -> dict[str, uuid.UUID]:
    """One company per state of the share count, on cards of A and B; GONE sits only on an archived card and
    LOOSE on no card, so neither is a row. PEN sits only in a Discovered pen."""
    asof = world["asof"]
    d_old, d_new = asof - timedelta(days=40), asof - timedelta(days=10)
    ids = {
        t: _company(db, t)
        for t in ("NOV", "NOTH", "FIL", "AWT", "VER", "PEND", "PEN", "GONE", "LOOSE")
    }
    _card(world, db, "a", [(ids["FIL"], "Fuel"), (ids["NOV"], None), (ids["PEN"], "Discovered")])
    _card(world, db, "a", [(ids["FIL"], "Reactors"), (ids["AWT"], "Fuel"), (ids["VER"], "Fuel")])
    _card(world, db, "b", [(ids["FIL"], "Discovered"), (ids["NOTH"], "Fuel"), (ids["PEND"], None)])
    _card(world, db, "b", [(ids["VER"], "Fuel"), (ids["PEND"], "Fuel")])
    _card(world, db, "b", [(ids["GONE"], "Fuel"), (ids["FIL"], "Fuel")], archived=True)
    _nothing(db, ids["NOTH"], "no-annual-filing")
    _value(db, ids["FIL"], d_old)
    _value(db, ids["FIL"], d_new, fact_type="cash_burn")
    _candidate(db, ids["AWT"], d_new)
    _value(db, ids["VER"], d_old, by=STEWARD)
    _value(db, ids["PEND"], d_old)
    _candidate(db, ids["PEND"], d_new)  # newer than the value shown: pending beside it
    _value(db, ids["GONE"], d_old)
    _value(db, ids["LOOSE"], d_old)
    _user_flag(world, db, "a", ids["FIL"])
    _user_flag(world, db, "b", ids["FIL"])
    _user_flag(world, db, "b", ids["PEND"], "cash_burn")
    return ids


def _body(world, **params) -> dict:
    r = world["s"].get(COVERAGE, params=params)
    assert r.status_code == 200, r.text
    return r.json()


def _tickers(world, **params) -> list[str]:
    return [i["ticker"] for i in _body(world, **params)["items"]]


# --- the rows ----------------------------------------------------------------------------------------------------


def test_one_row_per_company_on_a_live_card_with_each_state(world, db):
    ids = _scene(world, db)
    body = _body(world)
    by = {i["ticker"]: i for i in body["items"]}
    # the rows are the companies on a live card: not the archived-only one, not the one on no card
    assert set(by) == {"NOV", "NOTH", "FIL", "AWT", "VER", "PEND", "PEN"}
    assert body["total"] == 7 and body["market_day"] == world["asof"].isoformat()
    assert by["FIL"]["security_id"] == str(ids["FIL"]) and by["FIL"]["name"] == "FIL Corp"

    def shares(t: str, *keys: str) -> tuple:
        return tuple(by[t]["shares"][k] for k in keys)

    blank = (None, None, None, None)
    who = ("ratifier", "ratified_by", "valid_from", "age_days")
    assert shares("NOV", "state", "reason", "pending") == ("no_value", "not-extracted", False)
    assert shares("NOV", *who) == blank
    assert shares("NOTH", "state", "reason") == ("no_value", "no-annual-filing")
    assert shares("AWT", "state", "reason", "pending") == ("awaiting_steward", None, False)
    assert shares("AWT", *who) == blank  # a candidate is never the value: nobody set one
    d_old = (world["asof"] - timedelta(days=40)).isoformat()
    assert shares("FIL", "state", "reason", "pending") == ("from_filing", None, False)
    assert shares("FIL", *who) == ("machine", "auto", d_old, 40)
    assert shares("VER", "state", *who) == ("verified", "steward", STEWARD, d_old, 40)
    assert shares("PEND", "state", "pending", "age_days") == ("from_filing", True, 40)
    # the other value type has its own state on the same row
    assert (
        by["FIL"]["cash_burn"]["state"] == "from_filing"
        and by["FIL"]["cash_burn"]["age_days"] == 10
    )
    assert by["VER"]["cash_burn"]["state"] == "no_value"
    # open user flags: a number per value, never whose or what note
    assert (by["FIL"]["shares"]["open_flags"], by["FIL"]["cash_burn"]["open_flags"]) == (2, 0)
    assert (by["PEND"]["shares"]["open_flags"], by["PEND"]["cash_burn"]["open_flags"]) == (0, 1)
    # the card count crosses workspaces: FIL is on two of A's and one of B's (the archived one never counts)
    assert (by["FIL"]["cards"], by["FIL"]["pen_only"]) == (3, False)
    assert (by["PEN"]["cards"], by["PEN"]["pen_only"]) == (1, True)
    assert (by["VER"]["cards"], by["PEND"]["cards"], by["NOV"]["cards"]) == (2, 2, 1)


def test_an_audit_finding_counts_apart_from_the_users_flags(world, db):
    """``open_findings`` (0228) counts the share-count audit's open findings per value; ``open_flags`` stays the
    users' own."""
    _scene(world, db)
    by = {i["ticker"]: i for i in _body(world)["items"]}
    fil = uuid.UUID(by["FIL"]["security_id"])
    user_flags.raise_audit_finding(
        db,
        steward_user_id=world["users"]["s"],
        security_id=fil,
        value_type="shares_outstanding",
        note="Audit: [key ab] stale-18m: old",
    )
    db.commit()
    got = _body(world)
    by = {i["ticker"]: i for i in got["items"]}
    assert (by["FIL"]["shares"]["open_flags"], by["FIL"]["shares"]["open_findings"]) == (2, 1)
    assert by["FIL"]["cash_burn"]["open_findings"] == 0
    assert got["totals"]["shares_outstanding"]["open_findings"] == 1
    assert got["totals"]["shares_outstanding"]["open_flags"] == 1
    assert "Audit:" not in _body_text(world)


def test_a_finding_on_a_replaced_value_is_not_counted(world, db):
    """A finding whose share count has since been replaced (the as-of read picks a newer fact,
    ``flags.is_replaced``) is not counted in ``open_findings``, as on the queue's Audit findings card; it stays
    open. A finding on the value shown today counts."""
    ids = _scene(world, db)
    fil = ids["FIL"]
    user_flags.raise_audit_finding(
        db,
        steward_user_id=world["users"]["s"],
        security_id=fil,
        value_type="shares_outstanding",
        note="Audit: [key ab] stale-18m: old",
    )
    db.commit()
    ingest_shares_outstanding(
        db,
        fil,
        shares=12_000_000,
        source="cover",
        source_ref=NEW_REF,
        event_date=world["asof"] - timedelta(days=5),
        ratified_by="auto",
        tenant_id=DATA_TENANT_ID,
    )  # a newer filing replaces the value the finding was about
    db.commit()
    got = _body(world)
    by = {i["ticker"]: i for i in got["items"]}
    assert by["FIL"]["shares"]["open_findings"] == 0
    assert got["totals"]["shares_outstanding"]["open_findings"] == 0
    db.rollback()
    assert user_flags.open_by_company(db, [fil])[fil].audit.shares == 1  # still open
    db.rollback()
    # a finding on the value shown now counts
    user_flags.raise_audit_finding(
        db,
        steward_user_id=world["users"]["s"],
        security_id=fil,
        value_type="shares_outstanding",
        note="Audit: [key cd] stale-18m: new",
    )
    db.commit()
    got = _body(world)
    assert {i["ticker"]: i for i in got["items"]}["FIL"]["shares"]["open_findings"] == 1
    assert got["totals"]["shares_outstanding"]["open_findings"] == 1


def _body_text(world) -> str:
    r = world["s"].get(COVERAGE)
    assert r.status_code == 200, r.text
    return r.text


def test_the_header_totals_count_every_company_whatever_the_filter_and_page(world, db):
    _scene(world, db)
    want = {
        "companies": 7,
        "pen_only": 1,
        "shares_outstanding": {
            "no_value": 3,  # NOV, NOTH and PEN
            "from_filing": 2,  # FIL and PEND
            "awaiting_steward": 1,
            "verified": 1,
            "pending": 1,
            "open_flags": 1,
            "open_findings": 0,
        },
        "cash_burn": {
            "no_value": 6,
            "from_filing": 1,
            "awaiting_steward": 0,
            "verified": 0,
            "pending": 0,
            "open_flags": 1,
            "open_findings": 0,
        },
    }
    assert _body(world)["totals"] == want
    for params in (
        {"state": "verified"},
        {"state": "no_value", "value": "cash_burn"},
        {"limit": 1, "offset": 3},
        {"sort": "name", "order": "desc"},
    ):
        assert _body(world, **params)["totals"] == want, params


def test_another_workspaces_card_is_only_a_count(world, db):
    _scene(world, db)
    text = world["s"].get(COVERAGE).text
    assert '"FIL"' in text  # the read did answer
    forbidden = [str(world[k]) for k in ("w_a", "w_b", "w_s")] + ["a@cov.test", "b@cov.test"]
    forbidden += [str(u) for u in world["users"].values()]
    for tid, name in world["cards"]:
        forbidden += [str(tid), name]
    forbidden += ["secret", "Discovered", "Fuel", "Reactors"]
    for word in forbidden:
        assert word not in text, word


# --- filter, sort and page ---------------------------------------------------------------------------------------


def test_the_state_filter_reads_either_value_or_the_one_named(world, db):
    _scene(world, db)
    assert set(_tickers(world, state="from_filing")) == {"FIL", "PEND"}
    assert set(_tickers(world, state="verified")) == {"VER"}
    assert set(_tickers(world, state="awaiting_steward")) == {"AWT"}
    assert set(_tickers(world, state="pending")) == {"PEND"}
    # "any" value: a company with either value missing; FIL has both, so it is the one left out
    assert set(_tickers(world, state="no_value")) == {"NOV", "NOTH", "AWT", "VER", "PEND", "PEN"}
    assert set(_tickers(world, state="no_value", value="shares_outstanding")) == {
        "NOV",
        "NOTH",
        "PEN",
    }
    assert set(_tickers(world, state="from_filing", value="cash_burn")) == {"FIL"}
    assert _tickers(world, state="verified", value="cash_burn") == []
    body = _body(world, state="no_value", value="shares_outstanding")
    assert body["total"] == 3 and body["totals"]["companies"] == 7


def test_the_sorts_keep_pen_only_last_and_blanks_last(world, db):
    _scene(world, db)
    # default: most cards first, then the ticker; the pen-only company last
    assert _tickers(world) == ["FIL", "PEND", "VER", "AWT", "NOTH", "NOV", "PEN"]
    assert _tickers(world, sort="cards", order="asc")[-3:] == ["VER", "FIL", "PEN"]
    assert _tickers(world, sort="ticker") == ["AWT", "FIL", "NOTH", "NOV", "PEND", "VER", "PEN"]
    assert _tickers(world, sort="ticker", order="desc") == [
        "VER",
        "PEND",
        "NOV",
        "NOTH",
        "FIL",
        "AWT",
        "PEN",
    ]
    assert _tickers(world, sort="name") == _tickers(world, sort="ticker")
    # a value's age: the three shown share counts (all 40 days old) first, the companies with none after
    assert set(_tickers(world, sort="shares_age")[:3]) == {"FIL", "PEND", "VER"}
    assert _tickers(world, sort="cash_burn_age")[0] == "FIL"
    assert (
        _tickers(world, sort="cash_burn_age", order="asc")[0] == "FIL"
    )  # no age sorts last either way
    assert _tickers(world, sort="open_flags")[:2] == ["FIL", "PEND"]
    assert _tickers(world, sort="open_flags")[-1] == "PEN"


def test_paging_cuts_the_ordered_list(world, db):
    _scene(world, db)
    whole = _tickers(world)
    assert _tickers(world, limit=3) == whole[:3]
    assert _tickers(world, limit=3, offset=3) == whole[3:6]
    assert _tickers(world, limit=3, offset=6) == whole[6:]
    assert _tickers(world, offset=100) == []
    assert _body(world, limit=1, offset=5)["total"] == 7
    assert _tickers(world, state="from_filing", limit=1, offset=1) == ["PEND"]


@pytest.mark.parametrize(
    "params",
    [
        {"limit": 0},
        {"limit": 201},
        {"offset": -1},
        {"offset": 100_001},
        {"state": "flagged"},
        {"state": "x" * 5000},
        {"value": "catalyst"},
        {"sort": "waiting"},
        {"order": "up"},
    ],
)
def test_every_query_parameter_is_bounded(world, db, params):
    r = world["s"].get(COVERAGE, params=params)
    assert r.status_code == 422, r.text
    (name,) = params
    assert [d["loc"] for d in r.json()["detail"]] == [["query", name]]


# --- who may read, and what a read costs -------------------------------------------------------------------------


def test_a_plain_user_gets_403(world, db):
    _scene(world, db)
    for who in ("a", "b"):
        for params in ({}, {"state": "verified"}, {"limit": 1, "offset": 1}):
            r = world[who].get(COVERAGE, params=params)
            assert r.status_code == 403, f"{who} {params}: {r.status_code} {r.text}"


def test_the_read_writes_nothing(world, db):
    _scene(world, db)
    world["s"].get(COVERAGE)  # the gate's own first touch, if any, is behind us
    before = _counts(db)
    for params in ({}, {"state": "pending"}, {"sort": "shares_age", "limit": 2, "offset": 1}):
        assert world["s"].get(COVERAGE, params=params).status_code == 200
    assert _counts(db) == before


def test_an_empty_platform_answers_an_empty_page(world, db):
    body = _body(world)
    assert body["items"] == [] and body["total"] == 0
    assert body["totals"]["companies"] == 0


def _statements(monkeypatch) -> list[str]:
    seen: list[str] = []
    real = psycopg.Cursor.execute

    def counting(self, query, *args, **kwargs):
        seen.append(str(query)[:60])
        return real(self, query, *args, **kwargs)

    monkeypatch.setattr(psycopg.Cursor, "execute", counting)
    return seen


def test_the_statement_count_does_not_grow_with_the_companies(world, db, monkeypatch):
    _scene(world, db)
    s = world["s"]
    assert s.get(COVERAGE).status_code == 200  # warm-up: the session's first touch
    seen = _statements(monkeypatch)
    assert len(s.get(COVERAGE).json()["items"]) == 7
    few = list(seen)
    d = world["asof"] - timedelta(days=10)
    for n in range(
        12
    ):  # twelve more companies with both values and a waiting candidate, on cards of A and B
        sid = _company(db, f"MORE{n}")
        _card(world, db, "a" if n % 2 else "b", [(sid, "Fuel")])
        _value(db, sid, d - timedelta(days=30))
        _value(db, sid, d - timedelta(days=30), fact_type="cash_burn")
        _candidate(db, sid, d)
    seen.clear()
    assert len(s.get(COVERAGE).json()["items"]) == 19
    assert len(seen) == len(few), (few, seen)
    # the same count whatever the filter, the sort and the page
    seen.clear()
    assert (
        s.get(COVERAGE, params={"state": "pending", "sort": "name", "limit": 2}).status_code == 200
    )
    assert len(seen) == len(few)
    # measured: 13 for the read (the card counts, the master names, five per value type, the open flags) + the gate
