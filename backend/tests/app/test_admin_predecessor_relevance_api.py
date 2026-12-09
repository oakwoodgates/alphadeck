"""S31 relevance on the Admin "Price feed repairs" panel: each predecessor row's relevance fields, the steward's "No
link needed" (``POST /admin/price-feed/{id}/no-predecessor``) and its Revoke
(``POST /admin/price-feed/predecessor-acks/{id}/revoke``), the steward-only gate. The night runs the REAL scan over
the measured UROY shapes (``tests/fixtures/edgar/successor_cik_2026_10.json``, the successor's 8-K12B 2026-07-28,
accession 0001493152-26-034947) on a pass whose asof is chosen around the relevance window."""

from __future__ import annotations

import time
import uuid
from datetime import date, datetime, timedelta, timezone

from fastapi.testclient import TestClient

from app import auth
from app.main import app
from db.session import DEFAULT_TENANT_ID, connect
from domain.scopes import FOUNDING_WORKSPACE_ID
from ingest.edgar.submissions import edgar_tickers
from ingest.edgar.succession import (
    FilingRef,
    SuccessionContext,
    succession_context,
    succession_filings,
)
from pipeline.cron_run_log import write_cron_run_log
from pipeline.daily import ThesisRunResult
from pipeline.ingest_thesis import NameResult
from pipeline.successor_cik import run_successor_scan
from tests import successor_cik_fixtures as fx
from tests.auth_fixtures import sign_out

NEW = "0002143673"
ACCN = "0001493152-26-034947"
EDGE = date(2026, 7, 28) + timedelta(days=1461)
_AT = datetime(2026, 12, 2, 2, 30, tzinfo=timezone.utc)


def _night(db, *, asof: date = EDGE, ctx: SuccessionContext | None = None) -> uuid.UUID:
    sid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, cik, name, valid_from) "
            "VALUES (%s, %s, 'UROY', %s, 'Uranium Royalty Corp.', '2026-01-01')",
            (sid, DEFAULT_TENANT_ID, NEW),
        )
    db.commit()
    doc = fx.successor_doc("UROY")
    results = [
        ThesisRunResult(
            thesis_id=uuid.uuid4(),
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
                    succession_context=ctx if ctx is not None else succession_context(doc),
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
        asof=asof,
        relevance_days=1461,
    )
    write_cron_run_log(
        results,
        asof=asof,
        allow_live=True,
        started_at=_AT,
        finished_at=_AT + timedelta(minutes=40),
        tape_evaluated=True,
        tape_stale_days=5,
        successor=scan,
    )
    return sid


def _row(client) -> dict:
    (row,) = client.get("/admin/status").json()["price_repairs"]["predecessor"]
    return row


def _acks(db) -> int:
    with db.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM predecessor_link_ack")
        return cur.fetchone()["n"]


def test_a_row_inside_the_window_is_owed_with_its_relevance_fields(client, db):
    _night(db)
    row = _row(client)
    assert row["owed"] is True and row["relevant"] is True and row["relevance_days"] == 1461
    assert row["quiet_reason"] is None and row["wrong_direction"] is False
    assert row["own_history"] is None and row["exit_filing"] is None
    assert row["history_window_short"] is False and row["acknowledgment"] is None
    assert row["latest_exit_filing"] is None and row["reporting_after_exit"] is None


def test_an_exit_form_the_company_outlived_is_shown_with_why_it_does_not_count(client, db):
    """Rule 3's stand-down (direct-input context: a placeholder Form 25 and a later 10-Q beside the real UROY
    report): the row is not wrong direction, stays owed by rules 1 and 2 and carries both filings.
    """
    real = succession_context(fx.successor_doc("UROY"))
    assert real is not None
    exit_ = FilingRef("25", date(2026, 8, 3), "0000000001-26-000002")
    later = FilingRef("10-Q", date(2026, 8, 14), "0000000001-26-000003")
    ctx = SuccessionContext(
        **{
            **real.__dict__,
            "exit_filing": exit_,
            "latest_exit": exit_,
            "reporting_after_exit": later,
        }
    )
    _night(db, ctx=ctx)
    row = _row(client)
    assert row["wrong_direction"] is False and row["owed"] is True and row["quiet_reason"] is None
    assert row["exit_filing"]["form"] == "25" and row["latest_exit_filing"]["filed"] == "2026-08-03"
    assert (row["reporting_after_exit"]["form"], row["reporting_after_exit"]["filed"]) == (
        "10-Q",
        "2026-08-14",
    )


def test_a_row_past_the_window_is_listed_QUIET_and_still_linkable(client, db):
    sid = _night(db, asof=EDGE + timedelta(days=1))
    row = _row(client)
    assert (row["owed"], row["relevant"], row["quiet_reason"]) == (False, False, "stale_report")
    r = client.post(f"/admin/price-feed/{sid}/link-predecessor", json={"cik": "1711570"})
    assert r.status_code == 200, r.text  # a quiet row still links (WB#2)
    assert _row(client)["linked"] is not None


def test_no_link_needed_then_revoke_round_trip(client, db):
    sid = _night(db)
    r = client.post(f"/admin/price-feed/{sid}/no-predecessor", json={"reason": "kept its own CIK"})
    assert r.status_code == 200, r.text
    ack = r.json()
    assert (ack["member_cik"], ack["succession_accession"], ack["action"]) == (
        NEW,
        ACCN,
        "acknowledge",
    )
    assert ack["actor"] and ack["reason"] == "kept its own CIK" and ack["ticker"] == "UROY"
    row = _row(client)
    assert row["owed"] is False and row["acknowledgment"]["id"] == ack["id"]

    again = client.post(f"/admin/price-feed/{sid}/no-predecessor", json={"reason": "twice"})
    assert again.status_code == 200 and again.json()["id"] == ack["id"] and _acks(db) == 1

    rv = client.post(f"/admin/price-feed/predecessor-acks/{ack['id']}/revoke")
    assert rv.status_code == 200, rv.text
    assert rv.json()["action"] == "revoke" and rv.json()["revokes"] == ack["id"]
    row = _row(client)
    assert row["owed"] is True and row["acknowledgment"] is None and _acks(db) == 2
    assert client.post(f"/admin/price-feed/predecessor-acks/{ack['id']}/revoke").status_code == 409
    assert (
        client.post(f"/admin/price-feed/predecessor-acks/{uuid.uuid4()}/revoke").status_code == 404
    )


def test_no_link_needed_refusals(client, db):
    sid = _night(db)
    assert (
        client.post(f"/admin/price-feed/{sid}/no-predecessor", json={"reason": ""}).status_code
        == 422
    )
    long = client.post(f"/admin/price-feed/{sid}/no-predecessor", json={"reason": "x" * 501})
    assert long.status_code == 422
    assert (
        client.post(
            f"/admin/price-feed/{uuid.uuid4()}/no-predecessor", json={"reason": "r"}
        ).status_code
        == 404
    )
    other = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, cik, valid_from) VALUES (%s, %s, 'ZZZ', %s, %s)",
            (other, DEFAULT_TENANT_ID, "0000000009", "2026-01-01"),
        )
    db.commit()
    assert (
        client.post(f"/admin/price-feed/{other}/no-predecessor", json={"reason": "r"}).status_code
        == 409
    )
    assert (
        client.post(
            f"/admin/price-feed/{sid}/link-predecessor", json={"cik": "1711570"}
        ).status_code
        == 200
    )
    linked = client.post(f"/admin/price-feed/{sid}/no-predecessor", json={"reason": "r"})
    assert linked.status_code == 409 and "undo the link" in linked.json()["detail"]
    assert _acks(db) == 0


def test_a_plain_user_gets_403_on_both_routes(db):
    sign_out(app)
    from app.deps import get_conn

    app.dependency_overrides[get_conn] = lambda: db
    try:
        with db.cursor() as cur:
            cur.execute("TRUNCATE app_user CASCADE")
        db.commit()
        auth.reset_throttle()
        auth.create_user(
            db,
            email="plain-pred@test.invalid",
            display_name="plain",
            password="correct horse battery staple",
            role="user",
            workspace_id=FOUNDING_WORKSPACE_ID,
        )
        db.commit()
        c = TestClient(app, base_url="https://testserver", raise_server_exceptions=False)
        login = c.post(
            "/auth/login",
            json={"email": "plain-pred@test.invalid", "password": "correct horse battery staple"},
        )
        assert login.status_code == 200
        sid = uuid.uuid4()
        assert (
            c.post(f"/admin/price-feed/{sid}/no-predecessor", json={"reason": "r"}).status_code
            == 403
        )
        assert c.post(f"/admin/price-feed/predecessor-acks/{sid}/revoke").status_code == 403
    finally:
        app.dependency_overrides.clear()
