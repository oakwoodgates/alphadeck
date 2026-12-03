"""S31 — the predecessor link on the Admin "Price feed repairs" panel: the pass's recommendation on the panel,
the steward's Link (the recommended CIK, or a typed one when none was recommended) and its Undo. The night runs
the REAL scan over the measured UROY shapes (``tests/fixtures/edgar/successor_cik_2026_10.json``) with the
master in STATE B: the new CIK's row (0002143673) beside the old one (0001711570), same ticker."""

from __future__ import annotations

import time
import uuid
from datetime import date, datetime, timedelta, timezone

import pytest

from db.session import DEFAULT_TENANT_ID, connect
from ingest.edgar.submissions import edgar_tickers
from ingest.edgar.succession import succession_filings
from pipeline.cron_run_log import write_cron_run_log
from pipeline.daily import ThesisRunResult
from pipeline.ingest_thesis import NameResult
from pipeline.successor_cik import run_successor_scan
from tests import successor_cik_fixtures as fx

OLD = "0001711570"
NEW = "0002143673"
_AT = datetime(2026, 10, 17, 2, 30, tzinfo=timezone.utc)


def _row(db, ticker: str, cik: str) -> uuid.UUID:
    sid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, cik, name, valid_from) "
            "VALUES (%s, %s, %s, %s, %s, %s)",
            (sid, DEFAULT_TENANT_ID, ticker, cik, "Uranium Royalty Corp.", "2026-01-01"),
        )
    db.commit()
    return sid


def _night(db, *, sibling: bool = True) -> dict:
    """Seed STATE B (or the new row alone), run the REAL scan, write the night's artifact."""
    sid = _row(db, "UROY", NEW)
    old = _row(db, "UROY", OLD) if sibling else None
    doc = fx.successor_doc("UROY")
    thesis = uuid.uuid4()
    results = [
        ThesisRunResult(
            thesis_id=thesis,
            name="T1",
            recorded=False,
            ingested=[
                NameResult(
                    "UROY",
                    sid,
                    0,
                    0,
                    edgar_tickers=edgar_tickers(doc),
                    succession_filings=succession_filings(doc),
                )
            ],
        )
    ]
    scan = run_successor_scan(
        results=results,
        allow_live=True,
        connect=connect,
        previous=lambda: None,
        clock=time.perf_counter,
        live_client=fx.FixtureEdgar(fx.network_docs("UROY")),
        cache_client=fx.FixtureEdgar(fx.cache_docs("UROY")),
    )
    write_cron_run_log(
        results,
        asof=date(2026, 10, 16),
        allow_live=True,
        started_at=_AT,
        finished_at=_AT + timedelta(minutes=40),
        tape_evaluated=True,
        tape_stale_days=5,
        successor=scan,
    )
    return {"sid": sid, "old": old, "thesis": thesis}


def _panel(client) -> dict:
    return client.get("/admin/status").json()["price_repairs"]


def _count(db) -> int:
    with db.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM security_predecessor")
        return cur.fetchone()["n"]


def _master(db, sid) -> dict:
    with db.cursor() as cur:
        cur.execute("SELECT * FROM security_master WHERE id = %s", (sid,))
        return dict(cur.fetchone())


@pytest.fixture
def no_network(monkeypatch):
    """Any EDGAR / HTTP request during the test fails it: the Link click must make none."""

    def _boom(*a, **k):
        raise AssertionError("the Link click made a network request")

    monkeypatch.setattr("ingest.edgar.client.EdgarClient._fetch", _boom)
    monkeypatch.setattr("ingest.http.polite_get", _boom)
    monkeypatch.setattr("httpx.get", _boom)


def test_the_panel_shows_the_RECOMMENDATION_with_its_evidence_and_links_nothing(client, db):
    ids = _night(db)

    p = _panel(client)

    (row,) = p["predecessor"]
    assert row["security_id"] == str(ids["sid"]) and row["ticker"] == "UROY"
    assert (row["member_cik"], row["current_cik"], row["recommended"]) == (NEW, NEW, OLD)
    assert row["theses"] == [{"id": str(ids["thesis"]), "name": "T1"}]
    assert [(f["form"], f["filed"]) for f in row["succession_filings"]] == [
        ("8-K12B", "2026-07-28")
    ]
    (c,) = row["candidates"]
    assert (c["cik"], c["security_id"], c["listed"], c["qualifies"]) == (
        OLD,
        str(ids["old"]),
        [],
        True,
    )
    assert c["entity_name"] == "Uranium Royalty Corp. /CA"
    assert [(d["form"], d["filed"]) for d in c["deregistrations"]] == [("15-12G", "2026-07-31")]
    assert row["linked"] is None and p["predecessor_linked"] == [] and _count(db) == 0
    assert p["successor"] == []  # the T7 rule does not fire on this shape
    problems = client.get("/admin/status").json()["last_run"]["problems"]
    assert any("link predecessor CIK 0001711570" in x for x in problems)


def test_LINK_then_UNDO_appends_two_rows_and_changes_no_master_column(client, db, no_network):
    ids = _night(db)
    before = {k: _master(db, ids[k]) for k in ("sid", "old")}

    r = client.post(f"/admin/price-feed/{ids['sid']}/link-predecessor", json={"cik": "1711570"})

    assert r.status_code == 200, r.text
    link = r.json()
    assert (link["action"], link["basis"], link["ticker"]) == (
        "link",
        "operator:link-predecessor",
        "UROY",
    )
    assert (link["predecessor_cik"], link["successor_cik"]) == (OLD, NEW)
    assert {k: _master(db, ids[k]) for k in ("sid", "old")} == before
    with db.cursor() as cur:
        cur.execute("SELECT detail FROM security_predecessor WHERE id = %s", (link["id"],))
        detail = cur.fetchone()["detail"]
    assert detail["recommended"] == OLD and detail["typed"] is False and detail["member_cik"] == NEW
    assert detail["candidate"]["deregistrations"][0]["form"] == "15-12G"
    assert (
        detail["succession_filings"][0]["form"] == "8-K12B" and detail["pass_asof"] == "2026-10-16"
    )
    p = _panel(client)
    assert p["predecessor"][0]["linked"]["id"] == link["id"]
    assert [(x["id"], x["current_cik"]) for x in p["predecessor_linked"]] == [(link["id"], NEW)]
    # a second Link of the same predecessor is refused
    again = client.post(f"/admin/price-feed/{ids['sid']}/link-predecessor", json={"cik": OLD})
    assert again.status_code == 409 and _count(db) == 1

    u = client.post(f"/admin/price-feed/predecessor-links/{link['id']}/undo")
    assert u.status_code == 200, u.text
    assert (u.json()["action"], u.json()["basis"]) == ("undo", "operator:undo")
    assert _count(db) == 2 and {k: _master(db, ids[k]) for k in ("sid", "old")} == before
    p = _panel(client)
    assert p["predecessor"][0]["linked"] is None and p["predecessor_linked"] == []
    assert client.post(f"/admin/price-feed/predecessor-links/{link['id']}/undo").status_code == 409


def test_LINK_is_REFUSED_for_a_CIK_the_detector_did_not_recommend(client, db, no_network):
    ids = _night(db)
    r = client.post(f"/admin/price-feed/{ids['sid']}/link-predecessor", json={"cik": "0002136387"})
    assert (
        r.status_code == 409
        and "not the predecessor the detector recommended" in r.json()["detail"]
    )
    assert _count(db) == 0


def test_with_NO_recommendation_the_steward_TYPES_the_predecessor_cik(client, db, no_network):
    ids = _night(db, sibling=False)
    (row,) = _panel(client)["predecessor"]
    assert row["recommended"] is None and row["candidates"] == []

    bad = client.post(f"/admin/price-feed/{ids['sid']}/link-predecessor", json={"cik": "abc"})
    assert bad.status_code == 422
    own = client.post(f"/admin/price-feed/{ids['sid']}/link-predecessor", json={"cik": NEW})
    assert own.status_code == 409 and _count(db) == 0

    r = client.post(f"/admin/price-feed/{ids['sid']}/link-predecessor", json={"cik": OLD})
    assert r.status_code == 200, r.text
    assert r.json()["basis"] == "operator:link-typed"
    with db.cursor() as cur:
        cur.execute("SELECT detail FROM security_predecessor WHERE id = %s", (r.json()["id"],))
        detail = cur.fetchone()["detail"]
    assert detail["typed"] is True and detail["recommended"] is None and detail["candidate"] is None


def test_LINK_is_409_for_a_name_with_no_link_row_and_404_for_an_unknown_one(client, db, no_network):
    _night(db)
    stranger = _row(db, "ZZZZ", "0000000999")
    r = client.post(f"/admin/price-feed/{stranger}/link-predecessor", json={"cik": OLD})
    assert r.status_code == 409 and "no predecessor-link row" in r.json()["detail"]
    r = client.post(f"/admin/price-feed/{uuid.uuid4()}/link-predecessor", json={"cik": OLD})
    assert r.status_code == 404
    assert (
        client.post(f"/admin/price-feed/predecessor-links/{uuid.uuid4()}/undo").status_code == 404
    )
    assert _count(db) == 0


def test_LINK_is_409_when_the_master_moved_since_the_pass(client, db, no_network):
    ids = _night(db)
    with db.cursor() as cur:
        cur.execute("UPDATE security_master SET cik = %s WHERE id = %s", ("0000000777", ids["sid"]))
    db.commit()
    r = client.post(f"/admin/price-feed/{ids['sid']}/link-predecessor", json={"cik": OLD})
    assert r.status_code == 409 and "changed since the pass" in r.json()["detail"]
    assert _count(db) == 0
