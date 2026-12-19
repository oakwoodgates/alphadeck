"""No request sits idle in a transaction across the network (security hardening PR 2, item 4).

Each route that reads and then calls SEC, a vendor or an LLM ends its (read-only) transaction before the first
outbound call, so the request connection's ``idle_in_transaction_session_timeout`` (``db.session.connect_request``)
can never cut off a legitimate request, and no snapshot is pinned (vacuum, DDL) while the network is slow.

Every outbound seam below is a fake that records the request connection's transaction status at the moment it is
called (the suite's ``client`` shares the test's ``db`` connection with the app, so ``db.info`` IS the request's).
"""

from __future__ import annotations

import uuid

import pytest
from psycopg.pq import TransactionStatus

from domain.extraction import ExtractionResult
from tests.cards import save_card_for

DATA = "00000000-0000-0000-0000-000000000001"
IDLE = TransactionStatus.IDLE


class Seen:
    def __init__(self, db) -> None:
        self.db = db
        self.statuses: list[TransactionStatus] = []

    def mark(self) -> None:
        self.statuses.append(self.db.info.transaction_status)


@pytest.fixture
def seen(db) -> Seen:
    return Seen(db)


def _security(db, ticker: str, *, cik: str | None = "0000999101", exchange: str | None = None):
    sid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, name, cik, exchange, valid_from) "
            "VALUES (%s, %s, %s, %s, %s, %s, '2026-01-01')",
            (sid, DATA, ticker, f"{ticker} Inc", cik, exchange),
        )
    db.commit()
    return sid


def _thesis(client, db, sid: uuid.UUID | None = None, ticker: str = "RTC") -> uuid.UUID:
    basket = [] if sid is None else [{"ticker": ticker, "role": "r", "security_id": str(sid)}]
    return save_card_for(
        db, client, {"name": "Read then call", "narrative": "grid batteries", "basket": basket}
    )


def test_extract_ends_the_read_before_sec(client, db, seen, monkeypatch):
    from app.routers import workbench as wb

    sid = _security(db, "RTC")
    tid = _thesis(client, db, sid)

    def fake(client_, cik):
        seen.mark()
        return ExtractionResult(facts=[])

    monkeypatch.setattr(wb, "extract_with_annual_fallback", fake)
    r = client.get(f"/workbench/securities/{sid}/extract", params={"thesis_id": str(tid)})
    assert r.status_code == 200, r.text
    assert seen.statuses == [IDLE]


def test_a_stewards_fund_attach_ends_the_read_before_openfigi_and_sec(
    client, db, seen, monkeypatch
):
    def fake_figi(ticker, *, cache_dir=None, allow_live=False):
        seen.mark()
        return {"figi": "BBG000TEST01", "name": "Test Fund"}

    def fake_cik(ticker, *, cache_dir=None, allow_live=False):
        seen.mark()
        return None

    monkeypatch.setattr("securities.figi.map_ticker", fake_figi)
    monkeypatch.setattr("securities.sec_tickers.cik_for", fake_cik)
    tid = _thesis(client, db)
    r = client.post("/radar/funds/attach", json={"thesis_id": str(tid), "symbol": "RTCX"})
    assert r.status_code == 200, r.text
    assert r.json()["added"] is True
    assert seen.statuses == [IDLE, IDLE]
