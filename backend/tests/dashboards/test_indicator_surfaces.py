"""One bar reads the same number on every surface that shows it (``docs/INDICATORS.md``, the cross-surface test).

Every comparison here is between two REAL reads through the app's routes and views, never against a value the test
computes itself. On made-up companies (needs the tests' Postgres):

- at one as-of, the last RSI(14), ATR(14), ATR% and SMA(50) / SMA(200) are the identical wire number on the per-name
  indicator read, the name panel's display signals (``/display-signals`` and ``/member-panel``), the Ticker Lookup
  page's tape figures and the MCP ``compute_indicator`` view applied to the read's own JSON;
- an earlier as-of gives, for every bar up to it, exactly the values the later read gives for those bars;
- across a listed split between two as-ofs the price-unit lines (SMA, ATR) move by the split factor (the bars by
  exactly that factor, each rounded line within its last decimal) while RSI and ATR% stay identical;
- the RSI display member's crossing wording is the indicator read's event label for the same crossing.
"""

from __future__ import annotations

import math
import uuid
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from uuid import UUID

from fastapi.testclient import TestClient

from agent_tools.views.indicators import view_indicator
from app.deps import get_conn
from app.main import app
from db.bitemporal import append_fact
from db.session import DEFAULT_TENANT_ID
from domain.thesis import BasketMember, Thesis
from domain.trading_days import is_scheduled_day
from repositories import split_repo, thesis_repo

UTC = timezone.utc
BASE = "/dashboards/ticker-lookup"
END = date(2026, 6, 12)  # the last seeded session (a Friday), a past as-of: the public clock
EARLIER = date(2026, 5, 6)  # an earlier past as-of (a Wednesday)
SESSIONS = 520
SPECS = ["rsi(14)", "atr(14)", "sma(50)", "sma(200)"]
POINTS = 300  # wide enough to hold the RSI member's ~206-bar read and the earlier as-of's bars

# the split case: a 2-for-1 forward split whose first session is Monday 05-18, read before and after it
SPLIT_EFFECTIVE = date(2026, 5, 18)
BEFORE_SPLIT = date(2026, 5, 13)
AFTER_SPLIT = END
SPLIT_FACTOR = 0.5  # the price multiplier the split list states (ratio_from / ratio_to)


def _security(db, ticker: str) -> UUID:
    sid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, instrument_kind, name, valid_from) "
            "VALUES (%s, %s, %s, 'equity', %s, %s)",
            (sid, DEFAULT_TENANT_ID, ticker, f"{ticker} Test Co", "2020-01-01"),
        )
    return sid


def _card(db, sid: UUID, ticker: str) -> UUID:
    thesis = Thesis(
        id=uuid.uuid4(),
        tenant_id=DEFAULT_TENANT_ID,
        name="indicator surfaces fixture",
        narrative="tape context on every surface",
        ticker=ticker,
        basket=[BasketMember(ticker=ticker, role="the name", security_id=sid)],
    )
    thesis_repo.upsert(db, thesis)
    db.commit()
    return thesis.id


def _sessions(end: date, n: int) -> list[date]:
    out: list[date] = []
    d = end
    while len(out) < n:
        if is_scheduled_day(d):
            out.append(d)
        d -= timedelta(days=1)
    return out[::-1]


def _bar(i: int, scale: float = 1.0) -> dict:
    """A deterministic swinging tape (the RSI crosses both guide levels), four decimals as stored."""
    close = 40 + 6 * math.sin(i / 11) + 3 * math.sin(i / 3.7) + i * 0.005
    opn = close - 0.3 * math.cos(i)
    return {
        "open": round(opn * scale, 4),
        "high": round((max(opn, close) + 0.4 + 0.1 * (i % 3)) * scale, 4),
        "low": round((min(opn, close) - 0.4 - 0.1 * (i % 5)) * scale, 4),
        "close": round(close * scale, 4),
        "volume": 100_000.0 + (i % 7) * 5_000,
    }


def _tape(db, sid: UUID, days: list[date], scale_from: date | None = None) -> None:
    """One version per session, public at its own session. From ``scale_from`` on the sessions trade on the
    post-split scale (``SPLIT_FACTOR``): the tape as traded, never rescaled by the test."""
    for i, d in enumerate(days):
        scale = SPLIT_FACTOR if scale_from is not None and d >= scale_from else 1.0
        append_fact(
            db,
            "fact_price_eod",
            {
                "tenant_id": DEFAULT_TENANT_ID,
                "security_id": sid,
                "d": d,
                **_bar(i, scale),
                "valid_from": d,
                "recorded_at": datetime.combine(d, time.min, tzinfo=UTC),
            },
        )
    db.commit()


def _get(db, path: str, **params):
    app.dependency_overrides[get_conn] = lambda: db
    try:
        r = TestClient(app).get(path, params=params)
    finally:
        app.dependency_overrides.clear()
    assert r.status_code == 200, (path, r.text)
    return r.json()


def _indicators(db, sid: UUID, asof: date, specs=SPECS, points: int = POINTS) -> dict:
    return _get(db, f"{BASE}/{sid}/indicators", spec=specs, asof=asof.isoformat(), points=points)


def _line(body: dict, spec: str, key: str) -> dict:
    return next(ln for ln in body["lines"] if ln["spec"] == spec and ln["key"] == key)


def _by_date(body: dict, spec: str, key: str) -> dict[str, float | None]:
    values = _line(body, spec, key)["values"]
    return {b["d"]: v for b, v in zip(body["bars"], values, strict=True)}


def _metric(signals: list[dict], kind: str, key: str):
    sig = next(s for s in signals if s["kind"] == kind)
    return next(m for m in sig["metrics"] if m["key"] == key)["value"]


def _figure(page: dict, member: str, key: str):
    return next(f for f in page["tape"]["figures"] if f["member"] == member and f["key"] == key)[
        "value"
    ]


def test_db_the_last_value_is_the_same_wire_number_on_every_surface(db):
    sid = _security(db, "IXSA")
    _tape(db, sid, _sessions(END, SESSIONS))
    tid = _card(db, sid, "IXSA")
    asof = END.isoformat()

    read = _indicators(db, sid, END)
    assert read["clock"] == "public" and read["bars"][-1]["d"] == asof
    last = {
        (spec, key): _line(read, spec, key)["values"][-1]
        for spec, key in (
            ("rsi(14)", "rsi"),
            ("atr(14)", "atr"),
            ("atr(14)", "atr_pct"),
            ("sma(50)", "sma"),
            ("sma(200)", "sma"),
        )
    }
    assert None not in last.values(), last  # never vacuous

    # the name panel's display signals, both routes that carry them
    listed = _get(db, f"/theses/{tid}/display-signals", asof=asof)
    (member,) = listed["members"]
    panel = _get(db, f"/theses/{tid}/member-panel", name="IXSA", asof=asof)
    for signals in (member["signals"], panel["display"]["signals"]):
        assert _metric(signals, "rsi", "rsi") == last[("rsi(14)", "rsi")]
        assert _metric(signals, "atr", "atr") == last[("atr(14)", "atr")]
        assert _metric(signals, "atr", "atr_pct") == last[("atr(14)", "atr_pct")]
        assert _metric(signals, "sma_position", "ma_fast") == last[("sma(50)", "sma")]
        assert _metric(signals, "sma_position", "ma_slow") == last[("sma(200)", "sma")]

    # the Ticker Lookup page's tape figures: RSI and ATR% as numbers; the SMAs as the close's distance from them
    # (the page shows no SMA level), the same figures the panel's SMA member states
    page = _get(db, f"{BASE}/{sid}", asof=asof)
    assert _figure(page, "rsi", "rsi") == last[("rsi(14)", "rsi")]
    assert _figure(page, "atr", "atr_pct") == last[("atr(14)", "atr_pct")]
    for key in ("close", "pct_vs_fast", "pct_vs_slow"):
        assert _figure(page, "sma_position", key) == _metric(member["signals"], "sma_position", key)
    assert _figure(page, "sma_position", "close") == read["bars"][-1]["close"]

    # the MCP view, on the read's own JSON the way compute_indicator asks for it (one spec, its default 20 points)
    resolved = {"ticker": "IXSA", "name": "IXSA Test Co", "security_id": str(sid)}
    for spec, name in (("rsi(14)", "rsi"), ("atr(14)", "atr"), ("sma(50)", "sma")):
        one = _indicators(db, sid, END, specs=[spec], points=20)
        reply = view_indicator(one, resolved=resolved, asof=asof, indicator=name)
        for line in reply["lines"]:
            assert line["last"] == [asof, last[(spec, line["key"])]], (spec, line["key"])
            assert line["values"][-1] == line["last"]


def test_db_an_earlier_asof_reads_every_shared_bar_as_the_later_read_does(db):
    sid = _security(db, "IXSB")
    _tape(db, sid, _sessions(END, SESSIONS))
    later = _indicators(db, sid, END)
    earlier = _indicators(db, sid, EARLIER, points=120)
    assert earlier["bars"][-1]["d"] == EARLIER.isoformat()
    shared = [b["d"] for b in earlier["bars"]]
    assert shared[0] >= later["bars"][0]["d"]  # every earlier bar is drawn on the later read too
    for spec, key in (
        ("rsi(14)", "rsi"),
        ("atr(14)", "atr_pct"),
        ("atr(14)", "atr"),
        ("sma(50)", "sma"),
        ("sma(200)", "sma"),
    ):
        a, b = _by_date(earlier, spec, key), _by_date(later, spec, key)
        assert None not in a.values(), (spec, key)
        assert {d: b[d] for d in shared} == a, (spec, key)


def test_db_a_split_between_two_asofs_moves_price_lines_by_its_factor_and_leaves_rsi_alone(db):
    sid = _security(db, "IXSC")
    _tape(db, sid, _sessions(END, SESSIONS), scale_from=SPLIT_EFFECTIVE)
    split_repo.append_version(  # the split list's own writer: a confirmed 2-for-1 forward split
        db,
        tenant_id=DEFAULT_TENANT_ID,
        security_id=sid,
        key_date=SPLIT_EFFECTIVE,
        values={
            "effective_date": SPLIT_EFFECTIVE,
            "ratio_from": Decimal(1),
            "ratio_to": Decimal(2),
            "status": "confirmed",
            "confirmed_via": "operator",
            "value_source": "polygon",
            "valid_from": SPLIT_EFFECTIVE,
        },
        action=split_repo.ACTION_BACKFILL,
        author=split_repo.AUTHOR_BACKFILL,
    )
    db.commit()

    before = _indicators(db, sid, BEFORE_SPLIT, points=120)
    after = _indicators(db, sid, AFTER_SPLIT)
    shared = [b["d"] for b in before["bars"]]
    assert shared[-1] == BEFORE_SPLIT.isoformat() and shared[0] >= after["bars"][0]["d"]

    # the bars themselves: the view puts every pre-split bar on the later as-of's scale, by exactly the factor
    closes_before = {b["d"]: b["close"] for b in before["bars"]}
    closes_after = {b["d"]: b["close"] for b in after["bars"]}
    assert all(closes_after[d] == closes_before[d] * SPLIT_FACTOR for d in shared)

    # scale-free lines: identical
    for spec, key in (("rsi(14)", "rsi"), ("atr(14)", "atr_pct")):
        a, b = _by_date(before, spec, key), _by_date(after, spec, key)
        assert None not in a.values(), (spec, key)
        assert {d: b[d] for d in shared} == a, (spec, key)

    # price-unit lines: the factor, each side rounded once to the line's 4 decimals, so the two wire values agree
    # within half a unit of the last decimal on each side (the unrounded floats scale exactly: the factor is 1/2)
    bound = 0.5 * 10**-4 * (1 + SPLIT_FACTOR) + 1e-12
    for spec, key in (("sma(50)", "sma"), ("sma(200)", "sma"), ("atr(14)", "atr")):
        a, b = _by_date(before, spec, key), _by_date(after, spec, key)
        assert _line(before, spec, key)["decimals"] == 4
        for d in shared:
            assert a[d] is not None and b[d] is not None, (spec, d)
            assert abs(b[d] - a[d] * SPLIT_FACTOR) <= bound, (spec, d, a[d], b[d])
        # and not vacuously: the two reads are on different scales
        assert abs(b[shared[-1]] - a[shared[-1]]) > 1.0, spec


def test_db_the_rsi_members_crossing_words_are_the_reads_event_labels(db):
    sid = _security(db, "IXSD")
    _tape(db, sid, _sessions(END, SESSIONS))
    tid = _card(db, sid, "IXSD")
    read = _indicators(db, sid, END, specs=["rsi(14)"])
    (member,) = _get(db, f"/theses/{tid}/display-signals", asof=END.isoformat())["members"]
    rsi = next(s for s in member["signals"] if s["kind"] == "rsi")
    assert {e["key"] for e in rsi["events"]} == {
        "cross_below_30",
        "cross_above_70",
    }  # never vacuous
    for e in rsi["events"]:
        # the member states the LAST crossing of each level; the read's last event with that wording is it
        same = [ev for ev in read["events"] if ev["label"] == e["label"]]
        assert same, e
        assert (same[-1]["d"], same[-1]["label"]) == (e["date"], e["label"])
        assert same[-1]["spec"] == "rsi(14)" and same[-1]["line"] == "rsi"
