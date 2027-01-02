"""The Front Page's route and reads (``docs/dashboards/front-page.md``) over the real ``calls`` log: the same lines as
What Changed, a past as-of that reads nothing published later, a company with no ticker, one whose prices break, an
empty workspace, the "since" rules and the cache. The rules themselves: ``test_front_page.py``."""

from __future__ import annotations

import uuid
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from app.deps import get_conn
from app.main import app
from app.routers.dashboards import front_page as router_mod
from dashboards.cache import CACHE
from db.bitemporal import append_fact
from db.session import DEFAULT_TENANT_ID
from domain.enums import State
from domain.market_time import current_night, market_clock
from domain.thesis import CONTEXT_LABEL, BasketMember, Segment, Thesis
from repositories import calls_repo, thesis_repo
from tests.dashboards.front_page_cards import PREV, SESSIONS, T, breakdown, breakout, card, stake

UTC = timezone.utc
LATER = date(2026, 11, 5)


@pytest.fixture(autouse=True)
def _empty_cache():
    CACHE.clear()
    yield
    CACHE.clear()


def _security(
    db, ticker: str | None, name: str | None = "EXAMPLE ONE INC", etf: bool = False
) -> UUID:
    s = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, name, cik, valid_from, instrument_kind) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (
                s,
                DEFAULT_TENANT_ID,
                ticker,
                name,
                None if etf else "0001112223",
                "2026-01-01",
                "etf" if etf else "equity",
            ),
        )
    return s


def _bar(db, s: UUID, day: date, close: float, recorded: datetime | None = None) -> None:
    append_fact(
        db,
        "fact_price_eod",
        {
            "tenant_id": DEFAULT_TENANT_ID,
            "security_id": s,
            "d": day,
            "close": close,
            "volume": 1000.0,
            "valid_from": day,
            "recorded_at": recorded or datetime.combine(day, time(22), tzinfo=UTC),
        },
    )


def _tape(db, s: UUID, closes: dict[date, float] | float) -> None:
    for day in SESSIONS[-50:]:
        _bar(db, s, day, closes.get(day, 10.0) if isinstance(closes, dict) else closes)


def _card(
    db, name: str, members: list[UUID], segment: str = "Core", tid: UUID | None = None
) -> UUID:
    t = Thesis(
        id=tid or uuid.uuid4(),
        tenant_id=DEFAULT_TENANT_ID,
        name=name,
        narrative="x",
        segments=[Segment(label=segment)],
        basket=[
            BasketMember(ticker="X", role="the name", security_id=s, segment=segment)
            for s in members
        ],
    )
    thesis_repo.upsert(db, t)
    with (
        db.cursor() as cur
    ):  # the card and its roster existed on every night below (a fixture backdate)
        cur.execute("UPDATE thesis SET created_at = '2026-01-02' WHERE id = %s", (t.id,))
        if tid is None:
            cur.execute(
                "UPDATE basket_snapshot SET taken_at = '2026-01-02' WHERE thesis_id = %s", (t.id,)
            )
    return t.id


def _record(db, t: UUID, night: date, state: State, **kw) -> None:
    calls_repo.append(db, card(t, state, asof=night, **kw), DEFAULT_TENANT_ID)


def _ask(db, path: str, **params):
    app.dependency_overrides[get_conn] = lambda: db
    try:
        return TestClient(app).get(f"/dashboards/{path}", params=params)
    finally:
        app.dependency_overrides.clear()


def _get(db, asof: date = T, **params) -> dict:
    r = _ask(db, "front-page", asof=asof.isoformat(), **params)
    assert r.status_code == 200, r.text
    return r.json()


@pytest.fixture
def world(db):
    """Card One arms A and a name the master has no ticker for; Card Two drops B on a close below its level."""
    a, b = _security(db, "AAA"), _security(db, "BBB", "EXAMPLE TWO CORP")
    _tape(db, _security(db, "IWM", "Index fund", etf=True), 200.0)
    _tape(db, a, {PREV: 10.0, T: 11.0})
    _tape(db, b, {PREV: 10.0, T: 9.0})
    nameless = _security(db, None, None)
    one, two = _card(db, "Card One", [a, nameless]), _card(db, "Card Two", [b])
    _record(db, one, PREV, State.WARMING)
    _record(db, one, T, State.ARMED, armed=[a, nameless], fired=[breakout(a), stake(nameless)])
    _record(db, two, PREV, State.ARMED, armed=[b], fired=[breakout(b, PREV)])
    risk = breakdown(b)
    reason = {"effect": "de_armed", "label": risk.label, "kind": risk.kind, "event_date": T}
    _record(
        db,
        two,
        T,
        State.WARMING,
        risks=[risk],
        risk_withheld_members=[{"security_id": b, "reasons": [reason]}],
    )
    db.commit()
    return {"a": a, "b": b, "nameless": nameless, "one": one, "two": two}


def _company(body: dict, s: UUID) -> dict:
    return next(c for c in body["companies"] if c["security_id"] == str(s))


def test_the_night_reads_as_stories_with_the_figures_and_the_days_move(db, world):
    body = _get(db)
    assert (body["latest"], body["baseline"], body["session"]) == (
        T.isoformat(),
        PREV.isoformat(),
        T.isoformat(),
    )
    a, b = _company(body, world["a"]), _company(body, world["b"])
    assert (a["ticker"], a["name"], a["tier"]) == ("AAA", "Example One", "newly_armed")
    assert a["move"]["ret"] == pytest.approx(0.1)
    assert len(a["chart"]["closes"]) == 44 and a["chart"]["last"] == T.isoformat()
    left = b["cards"][0]["left"]
    assert (b["tier"], left["code"]) == ("left_armed", "below_level")
    assert left["reasons"][0]["figures"]["level"] == 9.5
    assert body["lead"]["thesis_id"] == str(world["one"])
    c = body["counts"]
    assert (c["armed_before"], c["entered"], c["left"], c["armed"]) == (1, 2, 1, 2)


def test_a_company_with_no_ticker_and_no_price_keeps_its_story(db, world):
    got = _company(_get(db), world["nameless"])
    assert (got["ticker"], got["name"], got["registered_name"]) == (None, None, None)
    assert (got["tier"], got["move"]["gap"]["code"]) == ("newly_armed", "no_price")
    assert got["chart"]["gap"]["code"] == "no_price"
    assert [e["figures"]["filer"] for e in got["events"]] == ["Example Fund"]


def test_the_live_view_has_every_line_what_changed_has(db, world):
    """What Changed is a live page: the same two nights, asked for live."""
    page, lines = _get(db, current_night()), _ask(db, "what-changed").json()
    assert (page["latest"], page["baseline"]) == (lines["latest"], lines["baseline"])
    assert page["lines"] == len(lines["items"]) > 0
    on_cards = sum(c["lines"] for c in page["cards"])
    assert on_cards == page["lines"]


def test_a_past_asof_reads_nothing_recorded_or_published_after_it(db, world):
    """Everything below arrives after the night: a correction of the night's close, a split, a newer recorded
    night, a card, and a roster that moved a name to Context. The past page is byte-identical."""
    before = _get(db)
    a, one = world["a"], world["one"]
    _bar(db, a, T, 55.0, recorded=datetime.combine(LATER, time(22), tzinfo=UTC))
    for i in range(1, 6):
        day = T + timedelta(days=i)
        if day.weekday() < 5:
            _bar(db, a, day, 5.5)
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_split (tenant_id, security_id, key_date, effective_date, ratio_from, ratio_to, "
            "status, confirmed_via, value_source, action, author, valid_from, recorded_at) "
            "VALUES (%s, %s, %s, %s, %s, %s, 'confirmed', 'operator', 'both', 'confirm', 'operator', %s, %s)",
            (
                DEFAULT_TENANT_ID,
                a,
                LATER,
                LATER,
                Decimal("1"),
                Decimal("2"),
                LATER,
                datetime.combine(LATER, time(13), tzinfo=UTC),
            ),
        )
    _record(db, one, LATER, State.WARMING)
    _card(db, "Card One", [a], segment=CONTEXT_LABEL, tid=one)
    newer = _card(db, "Card Three", [a])
    with db.cursor() as cur:
        cur.execute("UPDATE thesis SET created_at = %s WHERE id = %s", (LATER, newer))
    _record(db, newer, LATER, State.ARMED, armed=[a])
    db.commit()
    CACHE.clear()

    after = _get(db)
    assert after["not_yet_created"] == 1
    for body in (before, after):
        for key in ("cache", "compute_ms", "not_yet_created"):
            body.pop(key)
    assert after == before
    later = _get(db, LATER)  # and a view after all of it does read it
    assert (later["latest"], later["not_yet_created"]) == (LATER.isoformat(), 0)


def test_a_name_off_the_roster_that_night_left_because_it_left_the_card(db, world):
    """B moved to Context on the night; the card recorded no withheld reason for it."""
    b, two = world["b"], world["two"]
    _record(db, two, T, State.WARMING, risk_withheld_members=[])
    _card(db, "Card Two", [b], segment=CONTEXT_LABEL, tid=two)
    with db.cursor() as cur:
        cur.execute(
            "UPDATE basket_snapshot SET taken_at = %s WHERE thesis_id = %s "
            "AND taken_at > '2026-06-01'",
            (datetime.combine(T, time(18), tzinfo=UTC), two),
        )
    db.commit()
    assert _company(_get(db), b)["cards"][0]["left"]["code"] == "off_card"


THURSDAY, FRIDAY = date(2026, 10, 22), date(2026, 10, 23)


def _record_at(db, t: UUID, night: date, at: datetime, state: State, **kw) -> None:
    """A row recorded at ``at`` (a fixture backdate: the log stamps its own clock)."""
    c = card(t, state, asof=night, **kw)
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO calls (tenant_id, thesis_id, asof, state, verdict, card, recorded_at) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (
                DEFAULT_TENANT_ID,
                t,
                night,
                c.state.value,
                c.verdict.value,
                c.model_dump_json(exclude_unset=True),
                at,
            ),
        )


def _benched(db, name: str, sid: UUID, at: datetime) -> UUID:
    """A card whose one name armed on Thursday, lost its signal on Friday's row and went to Context at ``at``."""
    t = _card(db, name, [sid])
    for night, state, kw in (
        (THURSDAY - timedelta(days=1), State.WARMING, {}),
        (THURSDAY, State.ARMED, {"armed": [sid], "fired": [breakout(sid, THURSDAY)]}),
        (FRIDAY, State.WARMING, {"risk_withheld_members": []}),
    ):
        _record_at(db, t, night, datetime.combine(night, time(23), tzinfo=UTC), state, **kw)
    _card(db, name, [sid], segment=CONTEXT_LABEL, tid=t)
    with db.cursor() as cur:
        cur.execute(
            "UPDATE basket_snapshot SET taken_at = %s WHERE thesis_id = %s "
            "AND taken_at > '2026-06-01'",
            (at, t),
        )
    db.commit()
    return t


@pytest.mark.parametrize(
    "benched_at,asof,since,said",
    [
        # Friday's row was recorded from a roster that still had the name: the weekend move is a second fact
        (datetime(2026, 10, 24, 15, tzinfo=UTC), FRIDAY, "last_night", ("stopped", True)),
        # taken off before the row was recorded
        (datetime(2026, 10, 23, 15, tzinfo=UTC), FRIDAY, "last_night", ("off_card", False)),
        # seen from a later night, over a longer span: still Friday's row
        (datetime(2026, 10, 24, 15, tzinfo=UTC), T, "2026-10-22", ("stopped", True)),
    ],
)
def test_the_roster_is_judged_as_the_leaving_row_was_recorded_from(
    db, benched_at, asof, since, said
):
    s = _security(db, "AAA")
    t = _benched(db, "Card One", s, benched_at)
    if asof == T:
        late = datetime.combine(T, time(23), tzinfo=UTC)
        _record_at(db, t, T, late, State.INCUBATING, risk_withheld_members=[])
        db.commit()
    got = _company(_get(db, asof, since=since), s)["cards"][0]["left"]
    assert (got["code"], got["off_since"]) == said
    assert (got["armed_on"], got["left_on"]) == (THURSDAY.isoformat(), FRIDAY.isoformat())


def test_the_page_names_the_next_open_on_the_live_view_only(db, world):
    """The live view is for the action day, which is a scheduled session; a past view is for none, whatever day of
    the week it is asked for."""
    live = _get(db, current_night())
    assert live["opens_on"] == market_clock().action_day.isoformat()
    saturday = date(2026, 10, 31)
    past = _get(db, saturday)
    assert (past["latest"], past["opens_on"]) == (T.isoformat(), None)


@pytest.mark.parametrize("breaks", ["read_tape", "read_price_flags"])
def test_one_bad_price_series_costs_only_its_own_chart(db, world, monkeypatch, breaks):
    real = getattr(router_mod, breaks)
    bad = world["a"]

    def broken(first, second, *args, **kw):
        if bad == second or (isinstance(second, list) and bad in second):
            raise ValueError("bad series")
        return real(first, second, *args, **kw)

    monkeypatch.setattr(router_mod, breaks, broken)
    body = _get(db)
    a, b = _company(body, bad), _company(body, world["b"])
    assert a["tier"] == "newly_armed" and a["move"]["gap"]["code"] == "read_failed"
    assert a["chart"]["gap"]["code"] == "read_failed"
    assert b["move"]["ret"] == pytest.approx(-0.1)


def test_a_call_that_would_not_load_is_counted_and_costs_no_other_card(db, world):
    bad = _card(db, "Card Bad", [world["a"]])
    _record(db, bad, PREV, State.ARMED, armed=[world["b"]])
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO calls (tenant_id, thesis_id, asof, state, verdict, card) "
            "VALUES (%s, %s, %s, 'warming', 'not_yet', '{\"junk\": 1}')",
            (DEFAULT_TENANT_ID, bad, T),
        )
    db.commit()
    body = _get(db)
    assert [c["thesis_name"] for c in body["unreadable"]] == ["Card Bad"]
    c = body["counts"]
    assert c["armed_before"] + c["entered"] - c["left"] == c["armed"] == 2


def test_an_empty_workspace_and_a_card_with_no_call_are_honest_pages(db):
    body = _get(db)
    assert (body["live_cards"], body["latest"], body["lead"]) == (0, None, None)
    assert (body["companies"], body["cards"], body["nights"]) == ([], [], [])
    _card(db, "Card One", [])
    db.commit()
    CACHE.clear()
    body = _get(db, since="2026-10-01")  # no record to bound the date against
    assert [c["thesis_name"] for c in body["unrecorded"]] == ["Card One"]


@pytest.mark.parametrize("since", ["yesterday", "2026-13-40", "2020-01-01", "2026-10-29"])
def test_a_since_outside_the_choices_or_the_record_is_a_422(db, world, since):
    assert _ask(db, "front-page", asof=T.isoformat(), since=since).status_code == 422


def test_each_since_is_its_own_cached_read(db, world):
    assert [_get(db)["cache"] for _ in range(2)] == ["computed", "hit"]
    same = _get(db, since=T.isoformat())
    assert (same["cache"], same["lines"], same["baseline"]) == ("computed", 0, T.isoformat())
