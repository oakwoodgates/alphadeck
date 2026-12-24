"""The new-member ingest kick (``start_member_load``): a basket write that ADDS a member starts its
back-half ingest as a background job (the write's ``ingest`` ref + the poll endpoint), scoped to EXACTLY
the newly-added security_ids. Driven here through Build Studio's add-manual write. The cost thread made
testable: re-adding a name already on the card kicks NOTHING and appends ZERO rows (COUNT THE TABLE), a
failure lands VISIBLE on the poll while the write itself succeeded, and an add landing while an ingest
runs queues one follow-up (never a parallel run, never a drop).

The ingest unit itself (``pipeline.ingest_thesis``) is monkeypatched — these tests assert the KICK
seam (diff → job → poll), not EDGAR/price ingestion (its own suite covers that).
"""

from __future__ import annotations

import uuid

import pytest

from db.session import DEFAULT_TENANT_ID
from pipeline.ingest_thesis import NameResult
from tests.cards import save_card
from workbench import ingest_jobs


@pytest.fixture(autouse=True)
def _inline_ingest_jobs(monkeypatch):
    """Run ingest jobs INLINE (synchronously) so a kicked job is terminal by the time the write
    returns — no thread-timing flakiness, no race with the test-DB teardown. Reset the in-process
    registry per test."""
    ingest_jobs.reset_state()
    monkeypatch.setattr(ingest_jobs, "_DEFAULT_EXECUTOR", lambda job: ingest_jobs._run_job(job))
    yield
    ingest_jobs.reset_state()


def _add_security(db, ticker: str, cik: str) -> uuid.UUID:
    sid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, cik, valid_from) "
            "VALUES (%s, %s, %s, %s, %s)",
            (sid, DEFAULT_TENANT_ID, ticker, cik, "2026-01-01"),
        )
    db.commit()
    return sid


def _card(db) -> str:
    return str(save_card(db, DEFAULT_TENANT_ID, {"name": "Nuclear (ingest kick)"}))


def _add(client, tid: str, sid: uuid.UUID):
    r = client.post(f"/build/theses/{tid}/candidates/add-manual", json={"security_id": str(sid)})
    assert r.status_code == 200, r.text
    return r.json()


@pytest.fixture
def fake_ingest(monkeypatch):
    """Replace the ingest unit with a recorder: appends each call's scoped id-set to ``calls`` and
    returns one clean ``NameResult`` per scoped id. Patched on the module attribute the router resolves
    at call time (``pipeline.ingest_thesis.ingest_thesis``)."""
    calls: list[set[uuid.UUID]] = []

    def fake(conn, thesis_id, *, only_security_ids=None, **kw):
        ids = set(only_security_ids or [])
        calls.append(ids)
        return [NameResult("FAKE", sid, 1, 2) for sid in ids]

    monkeypatch.setattr("pipeline.ingest_thesis.ingest_thesis", fake)
    return calls


def test_an_add_kicks_a_job_for_exactly_the_new_member(client, db, security_id, fake_ingest):
    """Add one name, then another — the second job's scope is EXACTLY the added id, never the established
    one (the cost thread: only new names pay)."""
    tid = _card(db)
    body1 = _add(client, tid, security_id)
    assert body1["ingest"] is not None and body1["ingest"]["new_members"] == 1
    assert fake_ingest == [{security_id}]

    added = _add_security(db, "NEWCO", "0009876543")
    body2 = _add(client, tid, added)
    assert body2["ingest"] is not None and body2["ingest"]["new_members"] == 1
    assert fake_ingest[-1] == {added}  # ONLY the added name — DEVCO is not re-walked

    # the poll serves the done summary (the inline executor made the job terminal already)
    polled = client.get(f"/workbench/theses/{tid}/ingest/jobs/{body2['ingest']['job_id']}")
    assert polled.status_code == 200, polled.text
    assert polled.json()["status"] == "done"
    assert polled.json()["result"] == {
        "members": 1,
        "form4": 1,
        "price_bars": 2,
        "form8k": 0,
        "sched13": 0,
        "fund_shares": 0,
    }


def test_re_adding_a_name_on_the_card_kicks_no_job_and_appends_zero_rows(
    client, db, security_id, monkeypatch
):
    """The idempotency discipline, COUNTING THE TABLE: the fake ingest genuinely appends a price bar per
    scoped id, so a leaked second kick WOULD grow fact_price_eod — the re-add must kick nothing and the
    table must not move (assert count(*), not just the read)."""
    from datetime import date

    from ingest.prices.eod_loader import ingest_prices

    calls: list[set[uuid.UUID]] = []

    def fake(conn, thesis_id, *, only_security_ids=None, **kw):
        ids = set(only_security_ids or [])
        calls.append(ids)
        for sid in ids:
            ingest_prices(
                conn,
                sid,
                [
                    {
                        "d": date(2026, 6, 1),
                        "open": 10.0,
                        "high": 10.0,
                        "low": 10.0,
                        "close": 10.0,
                        "volume": 1000,
                    }
                ],
            )
        conn.commit()
        return [NameResult("DEVCO", sid, 0, 1) for sid in ids]

    monkeypatch.setattr("pipeline.ingest_thesis.ingest_thesis", fake)

    tid = _card(db)
    assert _add(client, tid, security_id)["ingest"] is not None
    with db.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM fact_price_eod")
        before = cur.fetchone()["n"]
    assert before == 1  # the first kick's ingest landed (the fake really writes)

    assert _add(client, tid, security_id)["ingest"] is None  # nothing added -> nothing kicked
    assert calls == [{security_id}]  # the ingest unit ran ONCE, ever
    with db.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM fact_price_eod")
        assert cur.fetchone()["n"] == before  # the TABLE did not grow


def test_an_add_while_an_ingest_runs_queues_one_follow_up(
    client, db, security_id, fake_ingest, monkeypatch
):
    """The in-flight design end-to-end: add #2 lands while #1's job still runs → its new member is QUEUED
    as a single follow-up job (a real job_id on the response, 'queued' on the poll — never a parallel run,
    never a silent drop); when the running worker finishes it chains into the follow-up with exactly the
    queued ids."""
    monkeypatch.setattr(ingest_jobs, "_DEFAULT_EXECUTOR", lambda job: None)  # hold jobs un-run

    tid = _card(db)
    job1_id = _add(client, tid, security_id)["ingest"]["job_id"]
    assert (
        client.get(f"/workbench/theses/{tid}/ingest/jobs/{job1_id}").json()["status"] == "running"
    )

    added = _add_security(db, "NEWCO", "0009876543")
    job2_id = _add(client, tid, added)["ingest"]["job_id"]
    assert job2_id != job1_id
    assert client.get(f"/workbench/theses/{tid}/ingest/jobs/{job2_id}").json()["status"] == "queued"
    assert fake_ingest == []  # nothing has actually run yet — held by the no-op executor

    ingest_jobs._run_job(
        ingest_jobs.get_job(job1_id)
    )  # the worker finishes -> chains the follow-up

    assert fake_ingest == [
        {security_id},
        {added},
    ]  # first the running scope, then EXACTLY the queued
    assert client.get(f"/workbench/theses/{tid}/ingest/jobs/{job1_id}").json()["status"] == "done"
    assert client.get(f"/workbench/theses/{tid}/ingest/jobs/{job2_id}").json()["status"] == "done"


def test_a_failed_ingest_is_a_failed_job_on_the_poll_but_the_write_succeeded(
    client, db, security_id, monkeypatch
):
    """Fail-visible: the write itself returns 200 (the spine write landed) while the background job lands
    FAILED on the poll with the per-name cause — never a silent nothing."""

    def fake(conn, thesis_id, *, only_security_ids=None, **kw):
        return [
            NameResult("DEVCO", sid, 0, 0, error="price: boom") for sid in only_security_ids or []
        ]

    monkeypatch.setattr("pipeline.ingest_thesis.ingest_thesis", fake)

    tid = _card(db)
    ref = _add(client, tid, security_id)["ingest"]  # the write is never failed by the ingest
    assert ref is not None and ref["new_members"] == 1

    polled = client.get(f"/workbench/theses/{tid}/ingest/jobs/{ref['job_id']}").json()
    assert polled["status"] == "failed" and polled["result"] is None
    assert "DEVCO" in polled["error"] and "price: boom" in polled["error"]  # the cause travels


def test_poll_404s_for_an_unknown_job_or_the_wrong_thesis(client, db, security_id, fake_ingest):
    tid = _card(db)
    job_id = _add(client, tid, security_id)["ingest"]["job_id"]
    # unknown job id -> 404 (expired / restart-wiped: the FE shows a visible "lost from view")
    assert client.get(f"/workbench/theses/{tid}/ingest/jobs/{uuid.uuid4().hex}").status_code == 404
    # a real job under the WRONG thesis -> 404 (the job_id must belong to the thesis)
    assert client.get(f"/workbench/theses/{uuid.uuid4()}/ingest/jobs/{job_id}").status_code == 404


def test_a_load_that_cannot_start_is_said_on_the_write_and_reported(
    client, db, security_id, monkeypatch, ops_issue_sink
):
    def broken(job):
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(ingest_jobs, "_DEFAULT_EXECUTOR", broken)
    body = _add(client, _card(db), security_id)  # the write itself succeeds
    assert body["ingest"] is None
    ref = body["onboarding"]
    assert ref["not_started"] is True and ref["new_members"] == 1
    assert "could not be started" in ref["reason"]
    (rep,) = [r for r in ops_issue_sink.reports if r.kind == "member_load_not_started"]
    assert (rep.message, rep.security_id, rep.user_id) == ("RuntimeError", None, None)
