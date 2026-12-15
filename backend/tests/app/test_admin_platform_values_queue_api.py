"""V2 W4a: the steward's QUEUE (``GET /admin/platform-values/queue``), proven with REAL sign-ins.

Built WITHOUT the suite's signed-in override (the ``world`` pattern of ``tests/app/test_workspace_isolation.py``):
plain users A (on W_A) and B (on W_B) and the steward S (super admin, on W_S), none of them the data tenant. A and
B hold the companies on cards in their own workspaces, written straight to the tables so each card carries a
recognisable secret name.

- A plain user gets 403 and nothing is written.
- One row per company with anything waiting (approved B3 (a)): the share count and/or cash/burn (B2 (a)), each with
  its state and candidate (and the value shown beside a pending one); a flag older than the value shown waits for
  nothing and is not listed, the same as ``/awaiting``.
- The order: pen-only companies last (B5 (a): every row is the Discovered link), then most cards first, then the
  longest wait first, then the id. ``total`` counts every company waiting, ``pen_only_total`` the pen-only ones.
- Paging and every query parameter are bounded (422 outside the bounds).
- The card count crosses workspaces, and the answer carries no thesis id or name, no workspace id and no user of A
  or B.
- The number of SQL statements per request does not grow with the number of rows.
- USERS' FLAGS (V2 W5c, the W5 plan's Q6): a company with an open user flag is in the queue even when no candidate
  waits, with ``open_flags`` (a number only, never whose or what note); its ``waiting_since`` is the older of its
  oldest waiting candidate and its oldest open flag; the order's keys are unchanged; a closed or withdrawn flag
  waits for nothing; the statement count is the same with 0 and 25 open flags.

DB-backed (the shared ``db`` fixture; skips when Postgres is unreachable).
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta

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
QUEUE = "/admin/platform-values/queue"
OLD_REF = "https://www.sec.gov/Archives/edgar/data/7/0001-q1.htm"
NEW_REF = "https://www.sec.gov/Archives/edgar/data/7/0002-q2.htm"
TABLES = (
    "fact_shares_outstanding",
    "fact_cash_burn",
    "platform_value_decision",
    "extraction_candidate",
    "steward_pin",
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
    w_a, w_b, w_s = (_workspace(db, f"queue proof {x}") for x in ("A", "B", "S"))
    auth.create_user(db, email="a@q.test", display_name="A", password=PASSWORD, workspace_id=w_a)
    auth.create_user(db, email="b@q.test", display_name="B", password=PASSWORD, workspace_id=w_b)
    auth.create_user(
        db,
        email="s@q.test",
        display_name="S",
        password=PASSWORD,
        role="super_admin",
        workspace_id=w_s,
    )
    db.commit()
    yield {
        "asof": pinned_today,
        "w_a": w_a,
        "w_b": w_b,
        "w_s": w_s,
        "a": _client("a@q.test"),
        "b": _client("b@q.test"),
        "s": _client("s@q.test"),
        "cards": [],  # (thesis id, thesis name) of every card made
    }
    app.dependency_overrides.clear()
    auth.reset_throttle()
    get_settings.cache_clear()
    CACHE.clear()


_UNSET = object()


def _company(db, ticker: str | None, *, name: str | None | object = _UNSET) -> uuid.UUID:
    sid = uuid.uuid4()
    resolved_name = f"{ticker} Corp" if name is _UNSET else name
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, name, cik, valid_from) "
            "VALUES (%s, %s, %s, %s, '0000000007', '2026-01-01')",
            (sid, DATA_TENANT_ID, ticker, resolved_name),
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


def _flag(
    db,
    sid,
    d: date,
    *,
    fact_type: str = "shares_outstanding",
    flags: tuple[str, ...] = ("dual-class",),
):
    """A flagged candidate, in its own transaction (so a later one is recorded later)."""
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
        flags=list(flags),
        source="cover",
        source_ref=NEW_REF,
        event_date=d,
        **values,
    )
    db.commit()
    return cid


def _value(db, sid, d: date, *, fact_type: str = "shares_outstanding"):
    common = dict(source_ref=OLD_REF, event_date=d, ratified_by="auto", tenant_id=DATA_TENANT_ID)
    if fact_type == "shares_outstanding":
        ingest_shares_outstanding(db, sid, shares=10_000_000, source="cover", **common)
    else:
        ingest_cash_burn(
            db, sid, cash_usd=5_000_000, quarterly_burn_usd=1_000_000, source="10-Q", **common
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
    """Six companies waiting, one not. Candidates are written in this order (so ``waiting_since`` grows):
    PEN, OLD1, BOTH (cash/burn), BIG, NEW1, BOTH (shares), ZERO."""
    asof = world["asof"]
    d_old, d_new = asof - timedelta(days=40), asof - timedelta(days=10)
    ids = {t: _company(db, t) for t in ("BIG", "OLD1", "NEW1", "BOTH", "PEN", "ZERO", "STALE")}
    _card(world, db, "a", [(ids["BIG"], "Fuel"), (ids["PEN"], "Discovered")])
    _card(world, db, "a", [(ids["BIG"], "Reactors"), (ids["OLD1"], None), (ids["STALE"], "Fuel")])
    _card(world, db, "b", [(ids["BIG"], "Discovered"), (ids["NEW1"], "Fuel")])
    _card(world, db, "b", [(ids["BOTH"], "Fuel"), (ids["STALE"], "Fuel")])
    _card(world, db, "b", [(ids["PEN"], "Fuel"), (ids["ZERO"], "Fuel")], archived=True)
    _value(db, ids["BOTH"], d_old, fact_type="cash_burn")
    _value(db, ids["STALE"], d_new)
    _flag(db, ids["PEN"], d_new)
    _flag(db, ids["OLD1"], d_new)
    _flag(db, ids["BOTH"], d_new, fact_type="cash_burn")  # newer than the value shown: pending
    _flag(db, ids["BIG"], d_new)
    _flag(db, ids["NEW1"], d_new)
    _flag(db, ids["BOTH"], d_new)
    _flag(db, ids["ZERO"], d_new)
    _flag(db, ids["STALE"], d_old)  # older than the value shown: waits for nothing
    return ids


# --- a plain user ----------------------------------------------------------------------------------------------


def test_a_plain_user_gets_403_and_nothing_is_written(world, db):
    _scene(world, db)
    before = _counts(db)
    for who in ("a", "b"):
        for params in ({}, {"pen": "only"}, {"limit": 1, "offset": 1}):
            r = world[who].get(QUEUE, params=params)
            assert r.status_code == 403, f"{who} {params}: {r.status_code} {r.text}"
    assert _counts(db) == before


# --- the steward ---------------------------------------------------------------------------------------------


def test_one_row_per_company_in_the_approved_order(world, db):
    ids = _scene(world, db)
    r = world["s"].get(QUEUE)
    assert r.status_code == 200, r.text
    got = r.json()
    assert (got["total"], got["pen_only_total"]) == (6, 1)
    rows = [(i["ticker"], i["cards"], i["pen_only"]) for i in got["items"]]
    assert rows == [
        ("BIG", 3, False),  # most cards first: two of A's and one of B's
        ("OLD1", 1, False),  # then the longest wait first
        ("BOTH", 1, False),  # its older candidate (cash/burn) is its wait
        ("NEW1", 1, False),
        ("ZERO", 0, False),  # on no live card (only an archived one): still shown, before the pen
        ("PEN", 1, True),  # only in a Discovered pen: last
    ]
    by = {i["ticker"]: i for i in got["items"]}
    assert "STALE" not in by  # a flag older than the value shown waits for nothing
    both = by["BOTH"]
    assert both["shares"]["state"] == "awaiting_steward" and both["shares"]["value"] is None
    assert both["cash_burn"]["state"] == "from_filing"
    assert (
        both["cash_burn"]["value"]["source_ref"] == OLD_REF
    )  # the value shown beside the pending flag
    assert both["cash_burn"]["candidate"]["source_ref"] == NEW_REF
    assert both["waiting_since"] == both["cash_burn"]["candidate"]["recorded_at"]
    assert by["BIG"]["cash_burn"] is None and by["BIG"]["security_id"] == str(ids["BIG"])
    assert by["BIG"]["name"] == "BIG Corp"


def test_the_pen_parameter_and_paging(world, db):
    _scene(world, db)
    s = world["s"]

    def tickers(**params):
        r = s.get(QUEUE, params=params)
        assert r.status_code == 200, r.text
        body = r.json()
        assert (body["total"], body["pen_only_total"]) == (
            6,
            1,
        )  # the totals never depend on the page
        return [i["ticker"] for i in body["items"]]

    assert tickers(pen="exclude") == ["BIG", "OLD1", "BOTH", "NEW1", "ZERO"]
    assert tickers(pen="only") == ["PEN"]
    assert tickers(limit=2) == ["BIG", "OLD1"]
    assert tickers(limit=2, offset=2) == ["BOTH", "NEW1"]
    assert tickers(limit=2, offset=4) == ["ZERO", "PEN"]
    assert tickers(offset=100) == []
    assert tickers(pen="only", offset=1) == []


@pytest.mark.parametrize(
    "params",
    [
        {"limit": 0},
        {"limit": 201},
        {"offset": -1},
        {"offset": 100_001},
        {"pen": "all"},
        {"pen": "x" * 5000},
        {"limit": "many"},
        {"section": "everything"},
        {"flag": ""},
        {"flag": "Newer-Filing"},
        {"flag": "has space"},
        {"flag": "x" * 65},
        {"sort": "unknown"},
        {"sort": "x" * 100},
        {"order": "up"},
        {"order": ""},
    ],
)
def test_every_query_parameter_is_bounded(world, db, params):
    r = world["s"].get(QUEUE, params=params)
    assert r.status_code == 422, r.text
    (name,) = params
    assert [d["loc"] for d in r.json()["detail"]] == [
        ["query", name]
    ]  # the bound refused it, not the path


def test_the_answer_leaks_no_card_workspace_or_user(world, db):
    _scene(world, db)
    text = world["s"].get(QUEUE).text
    assert '"BIG"' in text  # the read did answer
    forbidden = [str(world[k]) for k in ("w_a", "w_b", "w_s")] + ["a@q.test", "b@q.test"]
    for tid, name in world["cards"]:
        forbidden += [str(tid), name]
    forbidden += ["secret", "Discovered", "Fuel", "Reactors"]
    for word in forbidden:
        assert word not in text, word


def test_the_queue_matches_the_awaiting_list(world, db):
    """The queue and ``/awaiting`` read the same open flags: every (company, type) on one is on the other."""
    _scene(world, db)
    s = world["s"]
    queue = s.get(QUEUE).json()["items"]
    awaiting = s.get("/admin/platform-values/awaiting").json()["items"]
    in_queue = {
        (i["security_id"], ft, i[key]["candidate"]["id"])
        for i in queue
        for key, ft in (("shares", "shares_outstanding"), ("cash_burn", "cash_burn"))
        if i[key] is not None
    }
    assert in_queue == {(a["security_id"], a["fact_type"], a["candidate"]["id"]) for a in awaiting}
    assert len(in_queue) == 7


def _statements(monkeypatch) -> list[str]:
    seen: list[str] = []
    real = psycopg.Cursor.execute

    def counting(self, query, *args, **kwargs):
        seen.append(str(query)[:60])
        return real(self, query, *args, **kwargs)

    monkeypatch.setattr(psycopg.Cursor, "execute", counting)
    return seen


def test_the_statement_count_does_not_grow_with_the_rows(world, db, monkeypatch):
    _scene(world, db)
    s = world["s"]
    assert s.get(QUEUE).status_code == 200  # warm-up: the session's first touch
    seen = _statements(monkeypatch)
    assert len(s.get(QUEUE).json()["items"]) == 6
    few = len(seen)
    d = world["asof"] - timedelta(days=10)
    for n in range(12):  # twelve more companies, each with both values waiting, on cards of A and B
        sid = _company(db, f"MORE{n}")
        _card(world, db, "a" if n % 2 else "b", [(sid, "Fuel")])
        _value(db, sid, d - timedelta(days=30), fact_type="cash_burn")
        _flag(db, sid, d)
        _flag(db, sid, d, fact_type="cash_burn")
    seen.clear()
    assert len(s.get(QUEUE).json()["items"]) == 18
    assert len(seen) == few, seen


# --- users' flags (V2 W5c) -------------------------------------------------------------------------------------


def _user_id(db, who: str) -> uuid.UUID:
    db.rollback()
    with db.cursor() as cur:
        cur.execute("SELECT id FROM app_user WHERE email = %s", (f"{who}@q.test",))
        uid = cur.fetchone()["id"]
    db.rollback()
    return uid


def _user_flag(db, who: str, sid, value_type: str = "shares_outstanding", note: str | None = None):
    """A user's open flag, raised and committed through ``platform_values.flags`` (the route's own path after its
    own-card check)."""
    row = user_flags.raise_flag(
        db,
        user_id=_user_id(db, who),
        security_id=sid,
        value_type=value_type,
        note=note,
        charge=lambda: True,
    ).flag
    db.commit()
    return row


def test_a_company_with_only_a_user_flag_is_in_the_queue(world, db):
    ids = _scene(world, db)
    only = _company(db, "ONLYFLAG")
    _card(world, db, "a", [(only, "Fuel")])
    first = _user_flag(db, "a", only, note="a secret note of A")
    _user_flag(db, "b", only, "cash_burn")
    _user_flag(db, "b", ids["BIG"])  # beside a waiting candidate
    got = world["s"].get(QUEUE).json()
    assert (got["total"], got["pen_only_total"]) == (7, 1)
    by = {i["ticker"]: i for i in got["items"]}
    row = by["ONLYFLAG"]
    assert (row["open_flags"], row["shares"], row["cash_burn"], row["cards"]) == (2, None, None, 1)
    assert (
        datetime.fromisoformat(row["waiting_since"]) == first["opened_at"]
    )  # its oldest open flag
    assert by["BIG"]["open_flags"] == 1
    # BIG's candidate is older than its flag: its wait is unchanged
    assert by["BIG"]["waiting_since"] == by["BIG"]["shares"]["candidate"]["recorded_at"]
    assert by["OLD1"]["open_flags"] == 0
    # the order's keys are unchanged: ONLYFLAG has one card and the newest wait, so it sorts after the other
    # one-card companies and before the company on no live card and the pen-only one
    assert [i["ticker"] for i in got["items"]] == [
        "BIG",
        "OLD1",
        "BOTH",
        "NEW1",
        "ONLYFLAG",
        "ZERO",
        "PEN",
    ]


def test_a_flag_older_than_the_candidates_sets_the_wait(world, db):
    sid = _company(db, "EARLY")
    _card(world, db, "b", [(sid, "Fuel")])
    flag = _user_flag(db, "b", sid)
    _flag(db, sid, world["asof"] - timedelta(days=10))
    (row,) = world["s"].get(QUEUE).json()["items"]
    assert row["ticker"] == "EARLY" and row["open_flags"] == 1
    assert row["shares"] is not None
    assert datetime.fromisoformat(row["waiting_since"]) == flag["opened_at"]


def test_a_closed_or_withdrawn_flag_waits_for_nothing(world, db):
    kept, withdrawn = _company(db, "KEPT"), _company(db, "GONE")
    _card(world, db, "a", [(kept, "Fuel"), (withdrawn, "Fuel")])
    k = _user_flag(db, "a", kept)
    w = _user_flag(db, "a", withdrawn)
    assert world["s"].get(QUEUE).json()["total"] == 2
    a_id = _user_id(db, "a")  # (it ends the read's transaction: before the writes below)
    user_flags.close(
        db, k["id"], outcome="kept", note="right", decision_id=None, closed_by="s@q.test"
    )
    user_flags.withdraw(db, w["id"], user_id=a_id)
    db.commit()
    assert world["s"].get(QUEUE).json() == {
        "items": [],
        "total": 0,
        "pen_only_total": 0,
        "section_counts": {
            "facts": 0,
            "user_flags": 0,
            "audit_findings": 0,
            "superseded_findings": 0,
            "audit_must_see": 0,
            "audit_must_see_listed": 0,
            "cash_burn": 0,
            "shares_outstanding": 0,
        },
        "flag_counts": {"cash_burn": [], "shares_outstanding": []},
        "size_counts": None,  # a request that neither sorts nor groups by size reads no section caps
    }


def test_the_queue_names_no_flagging_user_or_note(world, db):
    sid = _company(db, "QUIET")
    _card(world, db, "a", [(sid, "Fuel")])
    f = _user_flag(db, "a", sid, note="a secret note of A")
    text = world["s"].get(QUEUE).text
    assert '"QUIET"' in text
    for word in ("a secret note", "a@q.test", str(f["id"]), str(_user_id(db, "a"))):
        assert word not in text, word


def test_the_statement_count_is_the_same_with_0_and_25_flags(world, db, monkeypatch):
    _scene(world, db)
    s = world["s"]
    assert s.get(QUEUE).status_code == 200  # warm-up
    seen = _statements(monkeypatch)
    assert s.get(QUEUE).json()["total"] == 6
    none = len(seen)
    for n in range(
        25
    ):  # 25 open flags: 20 on companies with only a flag, 5 beside a waiting candidate
        sid = _company(db, f"FLAGGED{n}")
        _card(world, db, "a" if n % 2 else "b", [(sid, "Fuel")])
        if n >= 20:
            _flag(db, sid, world["asof"] - timedelta(days=10))
        _user_flag(db, "a" if n % 2 else "b", sid)
    seen.clear()
    assert s.get(QUEUE).json()["total"] == 31
    assert len(seen) == none, seen


# --- sections and flags (the split Shared facts card) -------------------------------------------------------------

SECTIONS = ("all", "user_flags", "audit_findings", "cash_burn", "shares_outstanding")


def _tickers(world, **params) -> list[str]:
    r = world["s"].get(QUEUE, params=params)
    assert r.status_code == 200, r.text
    return [i["ticker"] for i in r.json()["items"]]


def _body(world, **params) -> dict:
    r = world["s"].get(QUEUE, params=params)
    assert r.status_code == 200, r.text
    return r.json()


def test_the_scene_counts_sections_and_flags_without_the_pen(world, db):
    _scene(world, db)
    got = _body(world)
    # PEN (shares) is pen-only: not counted. Shares waits: OLD1, BOTH, BIG, NEW1, ZERO; cash waits: BOTH
    assert got["section_counts"] == {
        "facts": 5,  # each company once: BOTH's cash and burn is not counted again
        "user_flags": 0,
        "audit_findings": 0,
        "superseded_findings": 0,
        "audit_must_see": 0,
        "audit_must_see_listed": 0,
        "cash_burn": 1,
        "shares_outstanding": 5,
    }
    assert got["flag_counts"] == {
        "cash_burn": [{"flag": "dual-class", "count": 1}, {"flag": "newer-filing", "count": 1}],
        "shares_outstanding": [{"flag": "dual-class", "count": 5}],
    }


def test_the_default_section_is_all_and_changes_nothing(world, db):
    _scene(world, db)
    assert _body(world, section="all") == _body(world)
    assert _tickers(world, section="all", pen="exclude") == ["BIG", "OLD1", "BOTH", "NEW1", "ZERO"]


def test_a_section_lists_only_the_companies_waiting_on_it(world, db):
    _scene(world, db)
    got = _body(world, section="cash_burn")
    assert [i["ticker"] for i in got["items"]] == ["BOTH"]
    assert (got["total"], got["pen_only_total"]) == (1, 0)
    got = _body(world, section="shares_outstanding")
    assert [i["ticker"] for i in got["items"]] == ["BIG", "OLD1", "NEW1", "BOTH", "ZERO", "PEN"]
    assert (got["total"], got["pen_only_total"]) == (6, 1)
    assert _tickers(world, section="shares_outstanding", pen="only") == ["PEN"]
    assert _tickers(world, section="shares_outstanding", pen="exclude", limit=2, offset=1) == [
        "OLD1",
        "NEW1",
    ]
    got = _body(world, section="user_flags")
    assert (got["items"], got["total"], got["pen_only_total"]) == ([], 0, 0)


def test_the_counts_ignore_section_flag_pen_and_page(world, db):
    _scene(world, db)
    baseline = _body(world)
    for params in (
        {"section": "cash_burn"},
        {"section": "shares_outstanding", "flag": "nothing-has-this"},
        {"section": "all", "pen": "only"},
        {"section": "user_flags", "limit": 1, "offset": 3},
        {"section": "shares_outstanding", "flag": "dual-class", "pen": "exclude", "offset": 99},
    ):
        got = _body(world, **params)
        for key in ("section_counts", "flag_counts"):
            assert got[key] == baseline[key], params


def test_the_wait_and_the_order_are_the_sections_own(world, db):
    _scene(world, db)
    both_all = next(i for i in _body(world)["items"] if i["ticker"] == "BOTH")
    cash = next(i for i in _body(world, section="cash_burn")["items"] if i["ticker"] == "BOTH")
    shares_items = _body(world, section="shares_outstanding")["items"]
    shares = next(i for i in shares_items if i["ticker"] == "BOTH")
    assert both_all["waiting_since"] == both_all["cash_burn"]["candidate"]["recorded_at"]
    assert cash["waiting_since"] == both_all["cash_burn"]["candidate"]["recorded_at"]
    assert shares["waiting_since"] == both_all["shares"]["candidate"]["recorded_at"]
    assert shares["waiting_since"] > cash["waiting_since"]
    # BOTH's shares candidate is the newest of the one-card companies: in "all" its older cash candidate puts it
    # before NEW1, in the shares section it sorts after it
    assert _tickers(world, pen="exclude")[:4] == ["BIG", "OLD1", "BOTH", "NEW1"]
    assert _tickers(world, section="shares_outstanding", pen="exclude")[:4] == [
        "BIG",
        "OLD1",
        "NEW1",
        "BOTH",
    ]
    waits = [i["waiting_since"] for i in shares_items if i["ticker"] in ("OLD1", "NEW1", "BOTH")]
    assert waits == sorted(waits)


def test_the_user_flags_section_waits_by_its_oldest_flag(world, db):
    u1, u2 = _company(db, "UONE"), _company(db, "UTWO")
    _card(world, db, "a", [(u1, "Fuel"), (u2, "Fuel")])
    _flag(db, u1, world["asof"] - timedelta(days=10))  # UONE: a candidate first
    second = _user_flag(db, "a", u2)  # then UTWO's flag
    first = _user_flag(db, "a", u1)  # then UONE's flag
    # all: UONE's candidate is the oldest wait; user_flags: UTWO's flag is older than UONE's
    assert _tickers(world) == ["UONE", "UTWO"]
    got = _body(world, section="user_flags")
    assert [i["ticker"] for i in got["items"]] == ["UTWO", "UONE"]
    waits = {i["ticker"]: datetime.fromisoformat(i["waiting_since"]) for i in got["items"]}
    assert waits == {"UTWO": second["opened_at"], "UONE": first["opened_at"]}
    assert (got["total"], got["section_counts"]["user_flags"]) == (2, 2)
    # the shares section lists only the company with a candidate, and its wait is the candidate's
    got = _body(world, section="shares_outstanding")
    (row,) = got["items"]
    assert row["ticker"] == "UONE"
    assert row["waiting_since"] == row["shares"]["candidate"]["recorded_at"]
    assert _body(world, section="cash_burn")["items"] == []


def _flag_scene(world, db) -> None:
    """Candidates written in this order: F1 shares + cash, F2 cash (pending) + shares, F3 shares (pending), PENCO
    (shares). F2 and F3 have an older value shown, so their candidate is pending beside it (``newer-filing``).
    """
    asof = world["asof"]
    d_old, d_new = asof - timedelta(days=40), asof - timedelta(days=10)
    ids = {t: _company(db, t) for t in ("F1", "F2", "F3", "PENCO")}
    for t in ("F1", "F2", "F3"):
        _card(world, db, "a", [(ids[t], "Fuel")])
    _card(world, db, "b", [(ids["PENCO"], "Discovered")])
    _value(db, ids["F2"], d_old, fact_type="cash_burn")
    _value(db, ids["F3"], d_old)
    _flag(db, ids["F1"], d_new, flags=("annual-cover", "stale-cover"))
    _flag(db, ids["F1"], d_new, fact_type="cash_burn", flags=("ytd-raw",))
    _flag(db, ids["F2"], d_new, fact_type="cash_burn", flags=("ytd-raw",))
    _flag(db, ids["F2"], d_new, flags=("annual-cover",))
    _flag(db, ids["F3"], d_new, flags=("stale-cover",))
    _flag(db, ids["PENCO"], d_new, flags=("annual-cover",))
    _user_flag(db, "a", ids["F2"])
    _user_flag(db, "a", ids["F3"], "cash_burn")


def test_flag_counts_count_each_flag_and_newer_filing(world, db):
    _flag_scene(world, db)
    got = _body(world)
    # F2's user flag is on its share count (User flags); F3's is on its cash and burn, so F3 waits under cash and
    # burn too (a flag lists under the value it is about)
    assert got["section_counts"] == {
        "facts": 3,
        "user_flags": 1,
        "audit_findings": 0,
        "superseded_findings": 0,
        "audit_must_see": 0,
        "audit_must_see_listed": 0,
        "cash_burn": 3,
        "shares_outstanding": 3,
    }
    assert got["flag_counts"] == {
        "cash_burn": [{"flag": "ytd-raw", "count": 2}, {"flag": "newer-filing", "count": 1}],
        # PENCO's annual-cover is left out (pen-only); ties by count are sorted by flag
        "shares_outstanding": [
            {"flag": "annual-cover", "count": 2},
            {"flag": "stale-cover", "count": 2},
            {"flag": "newer-filing", "count": 1},
        ],
    }


@pytest.mark.parametrize(
    ("params", "want", "total", "pen_only_total"),
    [
        ({"section": "shares_outstanding", "flag": "annual-cover"}, ["F1", "F2", "PENCO"], 3, 1),
        (
            {"section": "shares_outstanding", "flag": "annual-cover", "pen": "exclude"},
            ["F1", "F2"],
            3,
            1,
        ),
        (
            {"section": "shares_outstanding", "flag": "annual-cover", "pen": "only"},
            ["PENCO"],
            3,
            1,
        ),
        ({"section": "shares_outstanding", "flag": "stale-cover"}, ["F1", "F3"], 2, 0),
        ({"section": "shares_outstanding", "flag": "newer-filing"}, ["F3"], 1, 0),
        ({"section": "cash_burn", "flag": "ytd-raw"}, ["F1", "F2"], 2, 0),
        ({"section": "cash_burn", "flag": "newer-filing"}, ["F2"], 1, 0),
        ({"section": "cash_burn", "flag": "annual-cover"}, [], 0, 0),
        # "all" matches a flag on either value
        ({"section": "all", "flag": "newer-filing"}, ["F2", "F3"], 2, 0),
        ({"section": "all", "flag": "annual-cover"}, ["F1", "F2", "PENCO"], 3, 1),
        ({"section": "all", "flag": "ytd-raw"}, ["F1", "F2"], 2, 0),
        ({"flag": "ytd-raw"}, ["F1", "F2"], 2, 0),  # the default section is all
        ({"section": "shares_outstanding", "flag": "no-such-flag"}, [], 0, 0),
        (
            {"section": "shares_outstanding", "flag": "annual-cover", "limit": 1, "offset": 1},
            ["F2"],
            3,
            1,
        ),
    ],
)
def test_a_flag_narrows_items_total_and_pen_total(world, db, params, want, total, pen_only_total):
    _flag_scene(world, db)
    got = _body(world, **params)
    assert [i["ticker"] for i in got["items"]] == want
    assert (got["total"], got["pen_only_total"]) == (total, pen_only_total)
    # whatever was asked, the counts are those of the whole queue
    assert got["section_counts"] == {
        "facts": 3,
        "user_flags": 1,
        "audit_findings": 0,
        "superseded_findings": 0,
        "audit_must_see": 0,
        "audit_must_see_listed": 0,
        "cash_burn": 3,
        "shares_outstanding": 3,
    }


def test_a_flag_never_matches_user_flags_only_companies(world, db):
    _flag_scene(world, db)
    only = _company(db, "ONLYFLAG")
    _card(world, db, "a", [(only, "Fuel")])
    _user_flag(db, "a", only)
    assert "ONLYFLAG" in _tickers(world)
    assert "ONLYFLAG" in _tickers(world, section="user_flags")
    assert "ONLYFLAG" not in _tickers(world, flag="annual-cover")
    assert (
        _body(world)["section_counts"]["user_flags"] == 2
    )  # F2's and ONLYFLAG's (F3's is on cash and burn)


def _audit_finding(db, sid, note: str = "Audit: [key ab] stale-18m: old"):
    """An audit finding (``origin='audit'``, 0228) raised under the steward, as ``--apply`` raises it."""
    row = user_flags.raise_audit_finding(
        db,
        steward_user_id=_user_id(db, "s"),
        security_id=sid,
        value_type="shares_outstanding",
        note=note,
    ).flag
    db.commit()
    return row


def test_an_audit_finding_waits_in_its_own_section_never_in_user_flags(world, db):
    ids = _scene(world, db)
    only = _company(db, "ONLYAUDIT")
    _card(world, db, "a", [(only, "Fuel")])
    finding = _audit_finding(db, only)
    _audit_finding(db, ids["BIG"])  # beside a waiting candidate
    _user_flag(db, "b", ids["BIG"])
    got = _body(world)
    assert (
        got["total"] == 7
    )  # the company with only a finding waits: the Admin tab's owed count includes it
    by = {i["ticker"]: i for i in got["items"]}
    row = by["ONLYAUDIT"]
    assert (row["open_flags"], row["open_findings"], row["shares"], row["cash_burn"]) == (
        0,
        1,
        None,
        None,
    )
    assert datetime.fromisoformat(row["waiting_since"]) == finding["opened_at"]
    assert (by["BIG"]["open_flags"], by["BIG"]["open_findings"]) == (1, 1)
    assert got["section_counts"]["user_flags"] == 1
    assert got["section_counts"]["audit_findings"] == 2
    assert _tickers(world, section="user_flags") == ["BIG"]
    audit = _body(world, section="audit_findings")
    assert sorted(i["ticker"] for i in audit["items"]) == ["BIG", "ONLYAUDIT"]
    assert audit["total"] == 2
    only_row = next(i for i in audit["items"] if i["ticker"] == "ONLYAUDIT")
    assert datetime.fromisoformat(only_row["waiting_since"]) == finding["opened_at"]
    text = world["s"].get(QUEUE).text
    for word in ("Audit:", "s@q.test", str(finding["id"])):
        assert word not in text, word  # a number only, never whose or what note


def test_a_finding_on_a_replaced_value_waits_in_its_own_quiet_section_never_owed(world, db):
    """A finding whose share count has since been replaced (the as-of read picks a newer fact) is listed under
    ``superseded_findings`` with the value it was about and the value shown now; it is not an audit finding owed,
    not in ``facts``, and the row stays open (``open_by_company`` still counts it)."""
    asof = world["asof"]
    sup = _company(db, "SUPERSEDED")
    cur = _company(db, "CURRENT")
    _card(world, db, "a", [(sup, "Fuel"), (cur, "Fuel")])
    _value(db, sup, asof - timedelta(days=40))
    _value(db, cur, asof - timedelta(days=40))
    finding = _audit_finding(db, sup)
    _audit_finding(db, cur)
    ingest_shares_outstanding(
        db,
        sup,
        shares=12_000_000,
        source="cover",
        source_ref=NEW_REF,
        event_date=asof - timedelta(days=5),
        ratified_by="auto",
        tenant_id=DATA_TENANT_ID,
    )  # a newer filing replaces the value the finding was about
    db.commit()
    got = _body(world)
    sc = got["section_counts"]
    assert (sc["audit_findings"], sc["superseded_findings"], sc["facts"]) == (1, 1, 1)
    by = {i["ticker"]: i for i in got["items"]}
    assert by["SUPERSEDED"]["open_findings"] == 0 and by["CURRENT"]["open_findings"] == 1
    assert by["CURRENT"]["superseded_findings"] == []
    (s,) = by["SUPERSEDED"]["superseded_findings"]
    assert datetime.fromisoformat(s["opened_at"]) == finding["opened_at"]
    assert (
        s["seen_value"]["id"] == str(finding["seen_fact_id"])
        and s["seen_value"]["shares"] == 10_000_000
    )
    assert s["shown_value"]["shares"] == 12_000_000
    assert _tickers(world, section="audit_findings") == ["CURRENT"]
    quiet = _body(world, section="superseded_findings")
    assert [i["ticker"] for i in quiet["items"]] == ["SUPERSEDED"] and quiet["total"] == 1
    assert datetime.fromisoformat(quiet["items"][0]["waiting_since"]) == finding["opened_at"]
    db.rollback()
    assert user_flags.open_by_company(db, [sup])[sup].audit.shares == 1  # still open
    db.rollback()
    r = world["s"].get(QUEUE, params={"section": "superseded_findings", "flag": "annual-cover"})
    assert r.status_code == 422, r.text
    # the same steward's finding on the value shown now opens beside the old one (one per fact, 0241): owed
    _audit_finding(db, sup)
    got = _body(world)
    sc = got["section_counts"]
    assert (sc["audit_findings"], sc["superseded_findings"], sc["facts"]) == (2, 1, 2)
    row = next(i for i in got["items"] if i["ticker"] == "SUPERSEDED")
    assert row["open_findings"] == 1 and len(row["superseded_findings"]) == 1


def test_a_superseded_finding_never_sets_a_companys_wait_beside_anything_owed(world, db):
    """In the whole queue (``all``), a company's wait is that of what it owes: an older finding on a value since
    replaced does not set it. A company listed for nothing else waits since that finding."""
    asof = world["asof"]
    both = _company(db, "BOTHWAIT")
    only = _company(db, "ONLYSUP")
    _card(world, db, "a", [(both, "Fuel"), (only, "Fuel")])
    for sid in (both, only):
        _value(db, sid, asof - timedelta(days=40))
    old_both = _audit_finding(db, both)
    old_only = _audit_finding(db, only)
    for i, sid in enumerate((both, only)):
        ingest_shares_outstanding(
            db,
            sid,
            shares=12_000_000,
            source="cover",
            source_ref=f"{NEW_REF}?{i}",
            event_date=asof - timedelta(days=5),
            ratified_by="auto",
            tenant_id=DATA_TENANT_ID,
        )
    db.commit()
    cid = _flag(
        db, both, asof - timedelta(days=1)
    )  # a newer filing waits beside the value shown: owed
    db.rollback()
    with db.cursor() as cur:
        cur.execute("SELECT recorded_at FROM extraction_candidate WHERE id = %s", (cid,))
        cand_at = cur.fetchone()["recorded_at"]
    db.rollback()
    by = {i["ticker"]: i for i in _body(world)["items"]}
    assert len(by["BOTHWAIT"]["superseded_findings"]) == 1 and by["BOTHWAIT"]["shares"] is not None
    assert datetime.fromisoformat(by["BOTHWAIT"]["waiting_since"]) == cand_at
    assert cand_at > old_both["opened_at"]
    assert datetime.fromisoformat(by["ONLYSUP"]["waiting_since"]) == old_only["opened_at"]


def test_flag_with_the_audit_findings_section_is_a_clean_422(world, db):
    r = world["s"].get(QUEUE, params={"section": "audit_findings", "flag": "annual-cover"})
    assert r.status_code == 422, r.text
    assert [d["loc"] for d in r.json()["detail"]] == [["query", "flag"]]
    assert world["s"].get(QUEUE, params={"section": "audit_findings"}).status_code == 200


def test_flag_with_the_user_flags_section_is_a_clean_422(world, db):
    _flag_scene(world, db)
    r = world["s"].get(QUEUE, params={"section": "user_flags", "flag": "annual-cover"})
    assert r.status_code == 422, r.text
    assert [d["loc"] for d in r.json()["detail"]] == [["query", "flag"]]
    assert "input" not in r.json()["detail"][0]
    for params in ({"section": "user_flags"}, {"section": "cash_burn", "flag": "annual-cover"}):
        assert world["s"].get(QUEUE, params=params).status_code == 200


def test_a_plain_user_gets_403_for_sections_and_flags(world, db):
    _flag_scene(world, db)
    for who in ("a", "b"):
        for params in ({"section": "cash_burn"}, {"section": "all", "flag": "newer-filing"}):
            assert world[who].get(QUEUE, params=params).status_code == 403


def test_sections_and_flags_leak_no_card_workspace_or_user(world, db):
    _scene(world, db)
    _flag_scene(world, db)
    texts = [world["s"].get(QUEUE, params=p).text for p in ({"section": s} for s in SECTIONS)] + [
        world["s"].get(QUEUE, params={"section": "shares_outstanding", "flag": "annual-cover"}).text
    ]
    forbidden = [str(world[k]) for k in ("w_a", "w_b", "w_s")] + ["a@q.test", "b@q.test"]
    for tid, name in world["cards"]:
        forbidden += [str(tid), name]
    forbidden += ["secret", "Discovered", "Fuel", "Reactors"]
    for text in texts:
        for word in forbidden:
            assert word not in text, word


def test_the_statement_count_does_not_depend_on_section_or_flag(world, db, monkeypatch):
    _scene(world, db)
    _flag_scene(world, db)
    s = world["s"]
    assert s.get(QUEUE).status_code == 200  # warm-up
    seen = _statements(monkeypatch)
    assert s.get(QUEUE).status_code == 200
    base = len(seen)
    assert base > 0
    for params in (
        {"section": "user_flags"},
        {"section": "audit_findings"},
        {"section": "cash_burn"},
        {"section": "shares_outstanding", "flag": "annual-cover"},
        {"section": "all", "flag": "newer-filing", "pen": "only", "limit": 1, "offset": 1},
    ):
        seen.clear()
        assert s.get(QUEUE, params=params).status_code == 200
        assert len(seen) == base, (params, seen)
    # and it does not grow with the rows, whatever the section
    d = world["asof"] - timedelta(days=10)
    for n in range(8):
        sid = _company(db, f"GROW{n}")
        _card(world, db, "a", [(sid, "Fuel")])
        _flag(db, sid, d, fact_type="cash_burn", flags=("ytd-raw",))
        _flag(db, sid, d, flags=("annual-cover",))
        _user_flag(db, "a", sid)
    seen.clear()
    assert (
        len(s.get(QUEUE, params={"section": "cash_burn", "flag": "ytd-raw"}).json()["items"]) == 10
    )
    assert len(seen) == base, seen


# --- server-side sorting (cards, ticker, name, waiting) -----------------------------------------------------------


def test_default_sort_is_cards_desc_and_cards_asc_puts_fewest_first(world, db):
    _scene(world, db)
    baseline = _body(world)
    assert _body(world, sort="cards") == baseline
    assert _body(world, sort="cards", order="desc") == baseline
    # cards asc: 0 cards first, then 1-card companies by longest wait, then 3-card BIG; pen-only STILL last
    assert _tickers(world, sort="cards", order="asc") == [
        "ZERO",
        "OLD1",
        "BOTH",
        "NEW1",
        "BIG",
        "PEN",
    ]
    assert _tickers(world, sort="cards", order="asc", pen="exclude") == [
        "ZERO",
        "OLD1",
        "BOTH",
        "NEW1",
        "BIG",
    ]


def test_sort_by_waiting_orders_by_section_wait_with_pen_last(world, db):
    _scene(world, db)
    # _scene candidate order: PEN, OLD1, BOTH (cash), BIG, NEW1, BOTH (shares), ZERO
    # waiting default (desc) = longest wait (oldest waiting_since) first; pen-only STILL last
    assert _tickers(world, sort="waiting") == ["OLD1", "BOTH", "BIG", "NEW1", "ZERO", "PEN"]
    assert _tickers(world, sort="waiting", order="desc") == [
        "OLD1",
        "BOTH",
        "BIG",
        "NEW1",
        "ZERO",
        "PEN",
    ]
    # waiting asc = shortest wait (newest waiting_since) first; pen-only STILL last
    assert _tickers(world, sort="waiting", order="asc") == [
        "ZERO",
        "NEW1",
        "BIG",
        "BOTH",
        "OLD1",
        "PEN",
    ]
    # per-section wait: in shares_outstanding, BOTH's shares candidate came AFTER NEW1
    assert _tickers(world, section="shares_outstanding", sort="waiting", order="desc") == [
        "OLD1",
        "BIG",
        "NEW1",
        "BOTH",
        "ZERO",
        "PEN",
    ]
    assert _tickers(world, section="shares_outstanding", sort="waiting", order="asc") == [
        "ZERO",
        "BOTH",
        "NEW1",
        "BIG",
        "OLD1",
        "PEN",
    ]


def test_sort_by_ticker_and_name_case_insensitive_with_nulls_and_pen_last(world, db):
    d = world["asof"] - timedelta(days=10)
    z = _company(db, "ZZZ", name="alpha holdings")
    b = _company(db, "beta", name="Beta Corp")
    a = _company(db, "AAA", name="Zebra Inc")
    dup_name = _company(db, "MMM", name="Beta Corp")  # same name as beta, tie-break by ticker
    no_ticker = _company(db, None, name="Middle Co")
    blank_name = _company(db, "CCC", name="   ")
    no_name = _company(db, "DDD", name=None)
    pen = _company(db, "AAA0", name="000 Pen Corp")

    _card(
        world,
        db,
        "a",
        [
            (z, "Fuel"),
            (b, "Fuel"),
            (a, "Fuel"),
            (dup_name, "Fuel"),
            (no_ticker, "Fuel"),
            (blank_name, "Fuel"),
            (no_name, "Fuel"),
            (pen, "Discovered"),
        ],
    )
    for sid in (z, b, a, dup_name, no_ticker, blank_name, no_name, pen):
        _flag(db, sid, d)

    def ids(**params) -> list[str]:
        return [i["security_id"] for i in _body(world, **params)["items"]]

    # ticker asc (default): AAA, beta, CCC, DDD, MMM, ZZZ, then null ticker, then pen-only
    want_ticker_asc = [str(s) for s in (a, b, blank_name, no_name, dup_name, z, no_ticker, pen)]
    assert ids(sort="ticker") == want_ticker_asc
    assert ids(sort="ticker", order="asc") == want_ticker_asc
    # ticker desc: ZZZ, MMM, DDD, CCC, beta, AAA, then null ticker STILL last before pen-only
    want_ticker_desc = [str(s) for s in (z, dup_name, no_name, blank_name, b, a, no_ticker, pen)]
    assert ids(sort="ticker", order="desc") == want_ticker_desc

    # name asc (default): alpha holdings, Beta Corp (beta before MMM), Middle Co, Zebra Inc,
    # then blank/null names (tie-break by ticker: CCC before DDD), then pen-only
    want_name_asc = [str(s) for s in (z, b, dup_name, no_ticker, a, blank_name, no_name, pen)]
    assert ids(sort="name") == want_name_asc
    assert ids(sort="name", order="asc") == want_name_asc
    # name desc: Zebra Inc, Middle Co, Beta Corp (tie-break ticker asc: beta before MMM), alpha holdings,
    # then blank/null names STILL last before pen-only
    want_name_desc = [str(s) for s in (a, no_ticker, b, dup_name, z, blank_name, no_name, pen)]
    assert ids(sort="name", order="desc") == want_name_desc


def test_the_statement_count_does_not_depend_on_sort_or_order(world, db, monkeypatch):
    _scene(world, db)
    s = world["s"]
    assert s.get(QUEUE).status_code == 200  # warm-up
    seen = _statements(monkeypatch)
    assert s.get(QUEUE).status_code == 200
    base = len(seen)
    assert base > 0
    for sort in ("cards", "ticker", "name", "waiting"):
        for order in (None, "asc", "desc"):
            params = {"sort": sort} if order is None else {"sort": sort, "order": order}
            seen.clear()
            assert s.get(QUEUE, params=params).status_code == 200
            assert len(seen) == base, (params, seen)


# --- a share count shown past the age limit (steward W3, S20) -----------------------------------------------------


def _aged_scene(world, db) -> dict[str, uuid.UUID]:
    """Share counts on file, no candidate: OLD 549 days old (past the 548-day limit), EDGE exactly 548 (not past),
    GONE 900 days old on no live card."""
    asof = world["asof"]
    ids = {t: _company(db, t) for t in ("OLD", "EDGE", "GONE")}
    _card(world, db, "a", [(ids["OLD"], "Fuel"), (ids["EDGE"], "Fuel")])
    _value(db, ids["OLD"], asof - timedelta(days=549))
    _value(db, ids["EDGE"], asof - timedelta(days=548))
    _value(db, ids["GONE"], asof - timedelta(days=900))
    return ids


def test_a_share_count_past_the_age_limit_is_listed_and_stays_shown(world, db):
    """Rule zero: an approved or applied count past 18 months is never dropped; the queue lists it for review as
    ``past-age-limit`` with its age, and the value shown is unchanged. A count at the limit is not listed, nor one
    on no live card (no meter shows it)."""
    ids = _aged_scene(world, db)
    before = _counts(db)
    got = _body(world, section="shares_outstanding")
    assert [i["ticker"] for i in got["items"]] == ["OLD"]
    (row,) = got["items"]
    assert row["shares"] is None
    aged = row["aged_shares"]
    assert (aged["age_days"], aged["limit_days"]) == (549, 548)
    assert aged["value"]["shares"] == 10_000_000
    assert aged["value"]["valid_from"] == (world["asof"] - timedelta(days=549)).isoformat()
    assert got["section_counts"]["shares_outstanding"] == 1
    assert {"flag": "past-age-limit", "count": 1} in got["flag_counts"]["shares_outstanding"]
    assert _tickers(world, flag="past-age-limit") == ["OLD"]
    assert _tickers(world, section="shares_outstanding", flag="newer-filing") == []
    # the read writes nothing, and the value is still the one shown
    assert _counts(db) == before
    from platform_values import state

    assert (
        state.read_state(db, ids["OLD"], "shares_outstanding", asof=world["asof"]).value["shares"]
        == 10_000_000
    )


def test_an_aged_count_waits_from_the_day_it_passed_the_limit(world, db):
    _aged_scene(world, db)
    """549 days old today: it passed the 548-day limit today, so it has waited since today."""
    (row,) = _body(world, section="shares_outstanding")["items"]
    assert row["waiting_since"].startswith(world["asof"].isoformat())


def test_an_aged_count_stays_listed_when_a_newer_version_was_undone(world, db):
    """The prefilter must ignore set-aside (undone) versions: an undone newer fix never hides an aged standing count."""
    from platform_values import steward

    ids = _aged_scene(world, db)
    fixed = steward.correct(
        db,
        ids["OLD"],
        "shares_outstanding",
        values={"shares": 12_000_000},
        source_ref="https://sec.example/newer",
        event_date=world["asof"] - timedelta(days=10),
        by="steward@example.test",
        note="test: the filing cover states this count; vendor agrees",
    )
    steward.undo(db, fixed.decision_id, by="steward@example.test")
    assert _tickers(world, flag="past-age-limit") == ["OLD"]


def test_an_aged_count_with_a_newer_waiting_shares_candidate_waits_from_the_older_aged_date(
    world, db
):
    """When a company has BOTH an aged share count and a newer waiting shares candidate, the
    ``shares_outstanding`` section's wait is ``min(aged.since, candidate.recorded_at)``, matching
    ``section=all`` and preserving oldest-first order under ``flag=past-age-limit&sort=waiting``."""
    asof = world["asof"]
    both = _company(db, "TST1")
    only = _company(db, "TST2")
    _card(world, db, "a", [(both, "Fuel"), (only, "Fuel")])
    # TST1 passed the 548-day limit 11 days ago (valid_from = asof - 560 -> since = asof - 11d)
    # TST2 passed the 548-day limit 3 days ago (valid_from = asof - 552 -> since = asof - 3d)
    _value(db, both, asof - timedelta(days=560))
    _value(db, only, asof - timedelta(days=552))
    # TST1 also has a newer waiting shares candidate recorded today
    _flag(db, both, asof - timedelta(days=5), flags=("no-current-sec-count",))

    want_both_since = (asof - timedelta(days=11)).isoformat()
    all_rows = {i["ticker"]: i for i in _body(world, section="all")["items"]}
    shares_rows = {i["ticker"]: i for i in _body(world, section="shares_outstanding")["items"]}
    assert shares_rows["TST1"]["waiting_since"].startswith(want_both_since)
    assert shares_rows["TST1"]["waiting_since"] == all_rows["TST1"]["waiting_since"]

    # Unfiltered shares_outstanding sorted by waiting: TST1 (11d) waited longer than TST2 (3d)
    assert _tickers(world, section="shares_outstanding", sort="waiting", order="desc") == [
        "TST1",
        "TST2",
    ]
    assert _tickers(world, section="shares_outstanding", sort="waiting", order="asc") == [
        "TST2",
        "TST1",
    ]
    # Filtered to past-age-limit and sorted by waiting: TST1 still sorts ahead of TST2
    paged = _body(
        world,
        section="shares_outstanding",
        flag="past-age-limit",
        sort="waiting",
        order="desc",
    )
    assert [i["ticker"] for i in paged["items"]] == ["TST1", "TST2"]
    assert paged["items"][0]["waiting_since"].startswith(want_both_since)
    assert _tickers(
        world,
        section="shares_outstanding",
        flag="past-age-limit",
        sort="waiting",
        order="asc",
    ) == ["TST2", "TST1"]
