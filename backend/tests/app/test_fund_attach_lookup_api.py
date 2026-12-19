from __future__ import annotations

import uuid
from datetime import date

from db.session import DEFAULT_TENANT_ID
from tests.cards import save_card

# The steward's fund attach (POST /radar/funds/attach) looks the symbol up or creates it in the master, marked
# instrument_kind='etf', then adds it to the card's ETFs link. Two branches: a ticker ALREADY present (marked in
# place, offline) and one ABSENT from SEC (created cik=None, figi/SEC monkeypatched so the suite never hits live).


def _insert_equity(db, ticker, name, cik):
    sid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, name, cik, valid_from) "
            "VALUES (%s, %s, %s, %s, %s, %s)",
            (sid, DEFAULT_TENANT_ID, ticker, name, cik, date(2026, 1, 1)),
        )
    db.commit()
    return sid


def _kind(db, ticker):
    with db.cursor() as cur:
        cur.execute("SELECT instrument_kind FROM security_master WHERE ticker = %s", (ticker,))
        return cur.fetchone()["instrument_kind"]


def _count(db, ticker):
    with db.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM security_master WHERE ticker = %s", (ticker,))
        return cur.fetchone()["n"]


def _card(db) -> uuid.UUID:
    return save_card(db, DEFAULT_TENANT_ID, {"name": f"Fund card {uuid.uuid4().hex[:8]}"})


def test_a_stewards_attach_marks_a_present_row_in_place(client, db):
    """The HIT path (offline — the row is already present, so no live OpenFIGI): an equity row already in
    the master (a large fund listed as an equity) is flipped to instrument_kind='etf' IN PLACE and lands in
    the card's ETFs link (case-insensitive symbol). Count-the-table: the mark never duplicates the row.
    """
    sid = _insert_equity(db, "SPY", "SPDR S&P 500 ETF Trust", "0000884394")
    tid = _card(db)

    r = client.post("/radar/funds/attach", json={"thesis_id": str(tid), "symbol": "spy"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["security_id"] == str(sid)  # the SAME row, not a new insert
    assert body["ticker"] == "SPY" and body["added"] is True

    assert _kind(db, "SPY") == "etf"  # marked in place
    assert _count(db, "SPY") == 1  # UPDATE-in-place — no duplicate append
    detail = client.get(f"/theses/{tid}").json()
    assert [(m["ticker"], m["segment"]) for m in detail["basket"]] == [("SPY", "ETFs")]


def test_a_stewards_attach_creates_a_null_cik_row(client, db, monkeypatch):
    """The CREATE path (a thematic fund absent from SEC — a fund-trust series, not an operating-company CIK)
    is INSERTED marked 'etf' with cik=None; OpenFIGI names it. figi/SEC are monkeypatched OFFLINE.
    """
    monkeypatch.setattr(
        "securities.figi.map_ticker",
        lambda ticker, **kw: {
            "ticker": ticker,
            "figi": "BBG000000URA",
            "name": "Global X Uranium ETF",
        },
    )
    monkeypatch.setattr("securities.sec_tickers.cik_for", lambda ticker, **kw: None)  # SEC-absent
    tid = _card(db)

    r = client.post("/radar/funds/attach", json={"thesis_id": str(tid), "symbol": "URA"})
    assert r.status_code == 200, r.text
    assert _kind(db, "URA") == "etf" and _count(db, "URA") == 1
    with db.cursor() as cur:
        cur.execute("SELECT cik, name FROM security_master WHERE ticker = 'URA'")
        row = cur.fetchone()
    assert row["cik"] is None  # cik=None is fine for a price-only sleeve
    assert row["name"] == "Global X Uranium ETF"
    detail = client.get(f"/theses/{tid}").json()
    assert [(m["ticker"], m["segment"]) for m in detail["basket"]] == [("URA", "ETFs")]
