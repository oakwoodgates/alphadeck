"""S28 risk 6 — a DEAD master row that still holds a ticker another company now trades under.

The case: company A (CIK out of SEC's file: delisted) keeps its master row on ticker XMPL, sits in a live basket
and has no price symbol. The exchange later gives XMPL to an unrelated company B, and the price vendor serves B's
series under XMPL. The company-list refresh never touches A's row (rule 5), so A's price leg still asks the vendor
for XMPL every night.

These tests PIN TODAY'S BEHAVIOR, read from the code and run through the real nightly unit
(``pipeline.ingest_thesis``, network legs faked): the leg walks every resolved basket member with no skip for a
closed tape, fetches ``price_symbol or ticker`` and appends whatever the vendor serves after the stored edge. So A's
tape RESUMES on B's bars, with nothing on the write path to stop it. A price symbol on A's row (a pin) keeps the leg
off the reused ticker. They are a finding, not a desired behavior: a fix flips the first test.
"""

from __future__ import annotations

import uuid
from datetime import date

from db.session import DEFAULT_TENANT_ID
from ingest.prices.eod_loader import ingest_prices
from pipeline import ingest_thesis as IT

DEAD_CIK = "0001990040"
A_LAST = [date(2026, 3, d) for d in (2, 3, 4, 5, 6)]  # A's own tape, before it delisted
B_BARS = [
    date(2026, 11, d) for d in (2, 3, 4, 5, 6)
]  # what the vendor serves for XMPL now: company B


def _bar(d: date, close: float) -> dict:
    return {"d": d, "open": close, "high": close, "low": close, "close": close, "volume": 1000.0}


class _NoFilings:
    def __init__(self, **kwargs):
        pass

    def get_text(self, url: str, cache_key: str) -> str:  # pragma: no cover — no filing is listed
        raise AssertionError("no filing should be fetched")


class _Vendor:
    """The vendor today: XMPL is company B's series; A's old line is gone (anything else 404s as empty)."""

    def __init__(self):
        self.asked: list[str] = []

    def get_bars(self, ticker, *, allow_live=False, force_refresh=False):
        self.asked.append(ticker)
        return [_bar(d, 2.0) for d in B_BARS] if ticker == "XMPL" else []


def _setup(db, monkeypatch, *, price_symbol: str | None):
    vendor = _Vendor()
    monkeypatch.setattr(IT, "EdgarClient", _NoFilings)
    monkeypatch.setattr(
        IT,
        "fetch_submissions",
        lambda client, cik: {
            "filings": {
                "recent": {
                    "form": [],
                    "accessionNumber": [],
                    "primaryDocument": [],
                    "filingDate": [],
                    "items": [],
                }
            }
        },
    )
    monkeypatch.setattr(IT, "YahooPriceSource", lambda: vendor)
    sid, tid = uuid.uuid4(), uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, cik, ticker, name, is_primary, valid_from, "
            "price_symbol, price_symbol_basis) VALUES (%s, %s, %s, 'XMPL', 'Example Dead Co', TRUE, %s, %s, %s)",
            (
                sid,
                DEFAULT_TENANT_ID,
                DEAD_CIK,
                date(2025, 1, 2),
                price_symbol,
                "operator:set" if price_symbol else None,
            ),
        )
        cur.execute(
            "INSERT INTO thesis (id, tenant_id, name, narrative) VALUES (%s, %s, 't', 'n')",
            (tid, DEFAULT_TENANT_ID),
        )
        cur.execute(
            "INSERT INTO basket_member (id, tenant_id, thesis_id, ordinal, ticker, role, security_id) "
            "VALUES (%s, %s, %s, 0, 'XMPL', '—', %s)",
            (uuid.uuid4(), DEFAULT_TENANT_ID, tid, sid),
        )
    ingest_prices(db, sid, [_bar(d, 10.0) for d in A_LAST])
    db.commit()
    return sid, tid, vendor


def _tape(db, sid) -> list[tuple[date, float]]:
    with db.cursor() as cur:
        cur.execute("SELECT d, close FROM fact_price_eod WHERE security_id = %s ORDER BY d", (sid,))
        return [(r["d"], float(r["close"])) for r in cur.fetchall()]


def test_a_dead_basket_row_without_a_price_symbol_resumes_on_the_new_companys_bars(db, monkeypatch):
    sid, tid, vendor = _setup(db, monkeypatch, price_symbol=None)

    (r,) = IT.ingest_thesis(db, tid, allow_live=False)

    assert vendor.asked == ["XMPL"]  # the nightly asked the vendor for the reused ticker
    assert r.price_bars_appended == len(B_BARS) and r.tape_edge == B_BARS[-1]
    tape = _tape(db, sid)
    assert len(tape) == len(A_LAST) + len(B_BARS)
    # A's tape now runs on into B's series: a 10.00 -> 2.00 seam, stored under A's own id
    assert tape[len(A_LAST) - 1] == (A_LAST[-1], 10.0) and tape[len(A_LAST)] == (B_BARS[0], 2.0)


def test_a_price_symbol_on_the_dead_row_keeps_the_leg_off_the_reused_ticker(db, monkeypatch):
    sid, tid, vendor = _setup(db, monkeypatch, price_symbol="XMPLQ")

    (r,) = IT.ingest_thesis(db, tid, allow_live=False)

    assert vendor.asked == ["XMPLQ"] and r.price_bars_appended == 0
    assert _tape(db, sid) == [(d, 10.0) for d in A_LAST]
