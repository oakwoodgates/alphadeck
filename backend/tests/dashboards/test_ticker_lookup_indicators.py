"""The Ticker Lookup indicator read (``GET /dashboards/ticker-lookup/{security_id}/indicators``) and its catalog
(``GET /dashboards/ticker-lookup/indicators``).

Pure: the read floor holds at least ``points + L`` sessions and is a Monday; the weekly "week finished" rule on the
session calendar (a holiday Friday included, a Friday as-of without its own bar partial); the catalog route answers and is declared before the
``/{security_id}`` routes; no other route takes a ``spec`` query parameter.

DB-backed (needs the tests' Postgres), on made-up companies: a past as-of ignores a bar version recorded after it while
the live read shows it, and no bar dated after the as-of is returned; a 63-point read is the tail of a 504-point
read value for value; a spec outside the catalog is a 422 naming the range, a ninth spec a 422, an unknown id a 404;
a flagged company carries its flag; a company with no bars answers with the "0 bars" notes; weekly bars carry the
partial label only while the week is unfinished and the first week read is whole.
"""

from __future__ import annotations

import math
import uuid
from datetime import date, datetime, time, timedelta, timezone
from uuid import UUID

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from app.deps import get_conn
from app.main import app
from app.routers.dashboards import ticker_lookup as router_mod
from db.bitemporal import append_fact
from db.session import DEFAULT_TENANT_ID
from domain.text_types import INDICATOR_POINTS_MAX, INDICATOR_SPECS_MAX
from domain.trading_days import is_scheduled_day
from indicators.catalog import CATALOG, parse_spec

UTC = timezone.utc
BASE = "/dashboards/ticker-lookup"
END = date(2026, 6, 12)  # the last seeded session (a Friday)
PAST = date(2026, 6, 3)  # a past as-of (a Wednesday): its week is unfinished
PAST_FRI = date(2026, 6, 5)  # the same week's Friday: finished
INGESTED = datetime(
    2026, 9, 1, tzinfo=UTC
)  # a later restatement's record instant, after both as-ofs
SESSIONS = 800
DEFAULT_SPECS = ["rsi(14)", "ema(20)", "macd(12,26,9)", "bollinger(20,2)"]


# ---------------------------------------------------------------------------------------------------------
# pure
# ---------------------------------------------------------------------------------------------------------


def _sessions_between(a: date, b: date) -> int:
    return sum(1 for i in range((b - a).days + 1) if is_scheduled_day(a + timedelta(days=i)))


@pytest.mark.parametrize("points", [1, 63, 252, 504, INDICATOR_POINTS_MAX])
@pytest.mark.parametrize("spec", ["sma(2)", "rsi(14)", "macd(12,26,9)", "ema(200)"])
def test_the_read_floor_is_a_monday_holding_points_plus_the_window_in_sessions(points, spec):
    window = parse_spec(spec).window
    for asof in (date(2026, 1, 2), date(2026, 6, 3), date(2026, 11, 27), date(2026, 12, 31)):
        daily = router_mod.indicator_floor(asof, points, window, "daily")
        assert daily.weekday() == 0
        assert _sessions_between(daily, asof) >= points + window
        weekly = router_mod.indicator_floor(asof, points, window, "weekly")
        assert weekly.weekday() == 0
        assert math.ceil((asof - weekly).days / 7) >= points + window


def test_the_last_week_is_finished_when_its_last_bar_ends_it_or_the_asof_is_a_later_week():
    wed, thu, fri = date(2026, 6, 3), date(2026, 6, 4), date(2026, 6, 5)
    assert router_mod.last_week_complete(wed, wed) is False  # a normal Wednesday as-of
    assert router_mod.last_week_complete(thu, thu) is False
    assert router_mod.last_week_complete(fri, fri) is True  # a Friday as-of with its Friday bar
    assert router_mod.last_week_complete(fri, date(2026, 6, 6)) is True  # a Saturday as-of
    # a Friday as-of whose own bar is not stored yet: the last bar is Thursday, the week is unfinished
    assert router_mod.last_week_complete(thu, fri) is False
    # Good Friday 2026-04-03 is a closure: the week ends on its Thursday
    assert router_mod.last_week_complete(date(2026, 4, 2), date(2026, 4, 2)) is True
    # a tape that ended weeks before the as-of: its last week is long over
    assert router_mod.last_week_complete(wed, date(2026, 6, 24)) is True
    assert router_mod.last_week_complete(None, wed) is None


def test_the_catalog_route_answers_and_is_not_swallowed_by_the_security_id_routes():
    body = TestClient(app).get(f"{BASE}/indicators")
    assert body.status_code == 200, body.text
    got = body.json()
    assert [i["name"] for i in got["indicators"]] == list(CATALOG)
    rsi = next(i for i in got["indicators"] if i["name"] == "rsi")
    assert rsi["default_spec"] == "rsi(14)" and rsi["default_window"] == 69
    assert rsi["params"][0] == {
        "key": "period",
        "label": "period",
        "default": 14.0,
        "min": 2.0,
        "max": 50.0,
        "integer": True,
        "range": "a whole number from 2 to 50",
    }
    assert rsi["guides"] == [30.0, 70.0] and rsi["lines"][0]["unit"] is None
    assert got["timeframes"] == ["daily", "weekly"]
    assert (got["points_max"], got["specs_max"]) == (INDICATOR_POINTS_MAX, INDICATOR_SPECS_MAX)

    # the order is what keeps it reachable: declared before every ``/{security_id}`` route
    paths = [r.path for r in app.routes if isinstance(r, APIRoute) and r.path.startswith(BASE)]
    catalog = paths.index(f"{BASE}/indicators")
    for i, p in enumerate(paths):
        if p.startswith(f"{BASE}/{{security_id}}"):
            assert catalog < i, p


def test_no_other_route_takes_a_spec_query_parameter():
    taking = sorted(
        path
        for path, ops in app.openapi()["paths"].items()
        for op in ops.values()
        if isinstance(op, dict)
        for p in op.get("parameters", [])
        if p.get("in") == "query" and p.get("name") == "spec"
    )
    assert taking == [f"{BASE}/{{security_id}}/indicators"]


# ---------------------------------------------------------------------------------------------------------
# DB-backed (needs the tests' Postgres)
# ---------------------------------------------------------------------------------------------------------


def _security(db, ticker: str) -> UUID:
    sid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, instrument_kind, name, valid_from) "
            "VALUES (%s, %s, %s, 'equity', %s, %s)",
            (sid, DEFAULT_TENANT_ID, ticker, f"{ticker} Test Co", "2020-01-01"),
        )
    return sid


def _sessions(end: date, n: int) -> list[date]:
    out: list[date] = []
    d = end
    while len(out) < n:
        if is_scheduled_day(d):
            out.append(d)
        d -= timedelta(days=1)
    return out[::-1]


def _bar(i: int) -> dict:
    close = 40 + 6 * math.sin(i / 11) + 3 * math.sin(i / 3.7) + i * 0.005
    opn = close - 0.3 * math.cos(i)
    return {
        "open": round(opn, 4),
        "high": round(max(opn, close) + 0.4 + 0.1 * (i % 3), 4),
        "low": round(min(opn, close) - 0.4 - 0.1 * (i % 5), 4),
        "close": round(close, 4),
        "volume": 100_000.0 + (i % 7) * 5_000,
    }


def _tape(db, sid: UUID, days: list[date]) -> dict[date, dict]:
    bars = {}
    for i, d in enumerate(days):
        bar = _bar(i)
        append_fact(
            db,
            "fact_price_eod",
            {
                "tenant_id": DEFAULT_TENANT_ID,
                "security_id": sid,
                "d": d,
                **bar,
                "valid_from": d,
                "recorded_at": datetime.combine(
                    d, time.min, tzinfo=UTC
                ),  # public at its own session
            },
        )
        bars[d] = bar
    db.commit()
    return bars


def _get(db, sid: UUID | str, *, spec=DEFAULT_SPECS, **params):
    app.dependency_overrides[get_conn] = lambda: db
    try:
        return TestClient(app).get(f"{BASE}/{sid}/indicators", params={**params, "spec": spec})
    finally:
        app.dependency_overrides.clear()


def test_db_a_past_asof_reads_each_bar_as_it_was_public_then_and_nothing_after_it(db, pinned_today):
    sid = _security(db, "IXQA")
    days = _sessions(END, SESSIONS)
    bars = _tape(db, sid, days)
    old = days[days.index(PAST) - 20]
    append_fact(  # a later restatement of an old bar: recorded long after the past as-of became knowable
        db,
        "fact_price_eod",
        {
            "tenant_id": DEFAULT_TENANT_ID,
            "security_id": sid,
            "d": old,
            **{**bars[old], "close": 99.5},
            "valid_from": old,
            "recorded_at": INGESTED,
        },
    )
    db.commit()

    past = _get(db, sid, asof=PAST.isoformat(), points=63)
    live = _get(db, sid, asof=pinned_today.isoformat(), points=INDICATOR_POINTS_MAX)
    assert past.status_code == 200, past.text
    assert live.status_code == 200, live.text
    past, live = past.json(), live.json()
    assert (past["clock"], live["clock"]) == ("public", "record")

    def close_on(body, d):
        return next(b["close"] for b in body["bars"] if b["d"] == d.isoformat())

    assert close_on(past, old) == pytest.approx(bars[old]["close"])  # the restatement is not read
    assert close_on(live, old) == pytest.approx(99.5)  # the live read holds it
    assert all(b["d"] <= PAST.isoformat() for b in past["bars"])
    assert past["bars"][-1]["d"] == PAST.isoformat() and past["basis"]["window_end"] == "2026-06-03"
    assert live["bars"][-1]["d"] == END.isoformat()
    assert len(past["bars"]) == 63 and all(len(ln["values"]) == 63 for ln in past["lines"])
    b = past["bars"][-1]
    assert (b["open"], b["high"], b["low"], b["volume"]) == pytest.approx(
        (bars[PAST]["open"], bars[PAST]["high"], bars[PAST]["low"], bars[PAST]["volume"])
    )
    assert past["flag"] is None and past["basis"]["stale"] is None
    assert (
        past["basis"]["read_from"] == past["basis"]["data_start"]
    )  # the seed reaches back past the floor
    # the live read is long after the tape's last bar: the kernel's stale note and the page's price flag say so
    assert live["basis"]["stale"].startswith("stale: the last bar is 2026-06-12")
    assert live["flag"] is not None and "no longer priced" in live["flag"]


def test_db_a_short_read_is_the_tail_of_a_long_one_value_for_value(db):
    sid = _security(db, "IXQB")
    _tape(db, sid, _sessions(END, SESSIONS))
    short = _get(db, sid, asof=PAST.isoformat(), points=63).json()
    long = _get(db, sid, asof=PAST.isoformat(), points=504).json()

    assert short["bars"] == long["bars"][-63:]
    assert [(ln["spec"], ln["key"]) for ln in short["lines"]] == [
        (ln["spec"], ln["key"]) for ln in long["lines"]
    ]
    assert {ln["spec"] for ln in short["lines"]} == set(DEFAULT_SPECS)
    for s, lg in zip(short["lines"], long["lines"]):
        assert len(lg["values"]) == 504
        assert None not in lg["values"], (lg["spec"], lg["key"], lg["notes"])  # never vacuous
        assert s["values"] == lg["values"][-63:], (s["spec"], s["key"])
        assert s["notes"] == [] and lg["notes"] == []
    rsi = next(ln for ln in short["lines"] if ln["spec"] == "rsi(14)")
    assert (rsi["window"], rsi["guides"], rsi["unit"], rsi["decimals"]) == (
        69,
        [30.0, 70.0],
        None,
        1,
    )
    specs = {s["spec"]: s for s in short["basis"]["specs"]}
    assert specs["macd(12,26,9)"]["params"] == {"fast": 12.0, "slow": 26.0, "signal": 9.0}
    assert specs["macd(12,26,9)"]["window"] == 104
    # the crossings on the shared bars are the same (a state's "since" may reach back further on the long read)
    first = short["basis"]["window_start"]
    assert short["events"] == [e for e in long["events"] if e["d"] >= first]
    assert [s["label"] for s in short["states"]] == [s["label"] for s in long["states"]]
    assert short["basis"]["scale_note"].startswith("Price-unit lines")


def test_db_a_spec_outside_the_catalog_is_a_422_naming_the_range_and_an_unknown_id_a_404(db):
    sid = _security(db, "IXQC")
    db.commit()
    asof = PAST.isoformat()

    bad_number = _get(db, sid, spec=["rsi(500)"], asof=asof)
    assert bad_number.status_code == 422
    assert bad_number.json()["detail"] == "RSI period must be a whole number from 2 to 50; got 500"

    unknown = _get(db, sid, spec=["rsi(14)", "zzz(3)"], asof=asof)
    assert unknown.status_code == 422
    assert unknown.json()["detail"].startswith("unknown indicator 'zzz'; the catalog has sma, ema")

    ninth = _get(db, sid, spec=[f"sma({p})" for p in range(2, 11)], asof=asof)
    assert ninth.status_code == 422 and "8" in ninth.text
    assert _get(db, sid, spec=[f"sma({p})" for p in range(2, 10)], asof=asof).status_code == 200

    assert _get(db, sid, spec=["rsi(abc)"], asof=asof).status_code == 422  # the shape check
    assert _get(db, sid, spec=[], asof=asof).status_code == 422  # at least one spec
    assert _get(db, sid, asof=asof, points=INDICATOR_POINTS_MAX + 1).status_code == 422
    assert _get(db, sid, asof=asof, tf="monthly").status_code == 422

    missing = _get(db, uuid.uuid4(), asof=asof)
    assert missing.status_code == 404 and missing.json()["detail"] == "no company with this id"


def test_db_a_company_with_no_bars_answers_with_the_zero_bar_notes(db):
    sid = _security(db, "IXQD")
    db.commit()
    got = _get(db, sid, asof=PAST.isoformat())
    assert got.status_code == 200, got.text
    body = got.json()
    assert body["bars"] == [] and body["events"] == [] and body["states"] == []
    assert body["basis"]["stale"] == "no price bars" and body["basis"]["bars_used"] == 0
    notes = {(ln["spec"], ln["key"]): ln["notes"] for ln in body["lines"]}
    assert notes[("rsi(14)", "rsi")] == ["n/a: 0/69 bars"]
    assert notes[("macd(12,26,9)", "signal")] == ["n/a: 0/104 bars"]
    assert all(ln["values"] == [] for ln in body["lines"])


def test_db_a_short_tape_reads_na_with_its_bar_count(db):
    sid = _security(db, "IXQE")
    _tape(db, sid, _sessions(PAST, 40))
    body = _get(db, sid, spec=["rsi(14)", "sma(20)"], asof=PAST.isoformat(), points=40).json()
    rsi = next(ln for ln in body["lines"] if ln["spec"] == "rsi(14)")
    sma = next(ln for ln in body["lines"] if ln["spec"] == "sma(20)")
    assert rsi["notes"] == ["n/a: 40/69 bars"] and set(rsi["values"]) == {None}
    assert sma["values"][:19] == [None] * 19 and sma["values"][-1] is not None


def test_db_weekly_bars_label_an_unfinished_week_and_start_on_a_whole_week(db):
    sid = _security(db, "IXQF")
    bars = _tape(db, sid, _sessions(END, SESSIONS))
    mid = _get(db, sid, spec=["rsi(14)"], asof=PAST.isoformat(), tf="weekly", points=20)
    fri = _get(db, sid, spec=["rsi(14)"], asof=PAST_FRI.isoformat(), tf="weekly", points=20)
    assert mid.status_code == 200, mid.text
    mid, fri = mid.json(), fri.json()
    assert mid["timeframe"] == "weekly" and mid["basis"]["timeframe"] == "weekly"

    last = mid["bars"][-1]
    assert (last["d"], last["week_start"], last["sessions"], last["partial"]) == (
        "2026-06-03",
        "2026-06-01",
        3,
        True,
    )
    assert last["label"] == "week of 2026-06-01, partial: 3 sessions"
    week = [bars[d] for d in (date(2026, 6, 1), date(2026, 6, 2), date(2026, 6, 3))]
    assert last["open"] == pytest.approx(week[0]["open"])
    assert last["close"] == pytest.approx(week[-1]["close"])
    assert last["high"] == pytest.approx(max(b["high"] for b in week))
    assert last["volume"] == pytest.approx(sum(b["volume"] for b in week))

    done = fri["bars"][-1]
    assert (done["d"], done["sessions"], done["partial"], done["label"]) == (
        "2026-06-05",
        5,
        False,
        "week of 2026-06-01",
    )
    assert all(b["partial"] is False for b in fri["bars"])  # only the last week can be partial

    # the read starts on a Monday and the first bar held is that Monday: the first week is whole
    for body in (mid, fri):
        basis = body["basis"]
        start = date.fromisoformat(basis["read_from"])
        assert start.weekday() == 0 and basis["data_start"] is not None
        first_week = [d for d in bars if start <= d < start + timedelta(days=7)]
        assert min(first_week) == start  # the Monday is a session holding a bar
        assert basis["bars_used"] == ((date.fromisoformat(body["asof"]) - start).days // 7) + 1
        assert basis["daily_bars_used"] == sum(
            1 for d in bars if start <= d <= date.fromisoformat(body["asof"])
        )
