"""The nightly's bounded retry of a first load that failed or never finished (``pipeline/onboard_retry.py``), on the
real test Postgres with the real ingest legs and only their network seams faked. Duplicates are proved absent by
counting the fact table and the requests, never by the as-of read."""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone

import pytest

from db.session import connect
from db.write_lock import acquire_company_lock
from pipeline import cron_run_log, daily, onboard_retry, onboarding
from pipeline import ingest_thesis as IT
from tests.pipeline.test_daily import _prime_pass, _Silent
from tests.pipeline.test_onboarding import (  # noqa: F401 — offline / other_session are fixtures
    _F4_PER_ACCESSION,
    _FILINGS,
    _add_master,
    _count,
    _FakeClient,
    _FakePrices,
    _queue_rows,
    _row,
    _subs,
    _thesis,
    offline,
    other_session,
)

_NIGHT = date(2026, 6, 10)
_WHOLE_TAPE = _F4_PER_ACCESSION * len(_FILINGS)


class _CountingClient(_FakeClient):
    def __init__(self):
        self.requests = 0

    def get_text(self, url, cache_key):
        self.requests += 1
        return super().get_text(url, cache_key)


@pytest.fixture
def submissions(monkeypatch, offline):  # noqa: F811
    """Count the submissions reads, and fail them while ``down`` holds a reason."""
    state = {"reads": 0, "down": None}

    def fetch(client, cik):
        state["reads"] += 1
        if state["down"]:
            raise RuntimeError(state["down"])
        return _subs()

    monkeypatch.setattr(IT, "fetch_submissions", fetch)
    return state


def _put(db, sid, status, *, hours_ago=48, attempts=0, nights=0):
    db.execute(
        "INSERT INTO security_onboarding (tenant_id, security_id, status, attempts, last_error, source, "
        "enqueued_at, nightly_retries) VALUES (%s, %s, %s, %s, %s, 'promote', now() - %s, %s)",
        (
            onboarding.DATA_TENANT_ID,
            sid,
            status,
            attempts,
            "form4: SEC said 503" if status == "failed" else None,
            timedelta(hours=hours_ago),
            nights,
        ),
    )
    db.commit()


def _run(**kw):
    kw.setdefault("live", True)
    kw.setdefault("run_kind", "cron")
    kw.setdefault("asof", _NIGHT)
    kw.setdefault("connect", connect)
    kw.setdefault("pass_started_at", datetime.now(timezone.utc))
    kw.setdefault("client", _FakeClient())
    kw.setdefault("price_source", _FakePrices())
    return onboard_retry.run(**kw)


def _live(db, ticker, cik):
    sid = _add_master(db, ticker=ticker, cik=cik)
    _thesis(db, [(ticker, sid)], name=f"card {ticker}")
    return sid


def test_a_failed_and_a_stuck_name_load_and_a_second_run_does_no_work(db, submissions):
    failed = _live(db, "AAA", "0001000001")
    stuck = _live(db, "BBB", "0001000002")
    _put(db, failed, "failed", attempts=3)
    _put(db, stuck, "in_progress")
    client = _CountingClient()

    first = _run(client=client)

    assert (first["status"], first["due"], first["loaded"], first["errors"]) == ("ok", 2, 2, [])
    for sid in (failed, stuck):
        row = _row(db, sid)
        assert (row.status, row.nightly_retries, row.last_error) == ("done", 1, None)
        assert _count(db, "fact_insider_txn", sid) == _WHOLE_TAPE
    requests, reads = client.requests, submissions["reads"]
    prices = [_count(db, "fact_price_eod", s) for s in (failed, stuck)]
    assert requests and reads

    for night in (_NIGHT, _NIGHT + timedelta(days=1)):  # the same night again, and the next one
        assert _run(client=client, asof=night)["due"] == 0
    assert (client.requests, submissions["reads"]) == (requests, reads)
    assert [_count(db, "fact_insider_txn", s) for s in (failed, stuck)] == [_WHOLE_TAPE] * 2
    assert [_count(db, "fact_price_eod", s) for s in (failed, stuck)] == prices
    assert _queue_rows(db) == 2


def test_a_load_that_keeps_failing_is_tried_on_three_nights_then_waits_for_the_steward(
    db, submissions
):
    sid = _live(db, "AAA", "0001000001")
    _put(db, sid, "failed", attempts=3)
    submissions["down"] = "SEC is down"

    for i in range(onboard_retry.MAX_NIGHTS):
        night = _NIGHT + timedelta(days=i)
        block = _run(asof=night)
        reads = submissions["reads"]
        assert block["failed"] == 1 and "SEC is down" in block["errors"][0]
        assert _run(asof=night)["due"] == 0  # a second pass for one night
        assert submissions["reads"] == reads
        assert (_row(db, sid).status, _row(db, sid).nightly_retries) == ("failed", i + 1)
    assert block["exhausted"] == 1

    later = _run(asof=_NIGHT + timedelta(days=30))
    row = _row(db, sid)
    assert later["due"] == 0 and submissions["reads"] == reads
    assert row.status == "failed" and "SEC is down" in row.last_error
    assert "has stopped" in onboard_retry.retry_note(row)
    assert [r.security_id for r in onboarding.readout(db).pending] == [sid]  # still on Admin

    submissions["down"] = None
    assert onboarding.retry(db, sid, tenant_id=row.tenant_id)
    db.commit()
    assert (_row(db, sid).status, _row(db, sid).nightly_retries) == ("queued", 0)


def test_a_killed_run_counts_its_night_and_the_third_leaves_the_name_failed(
    db, submissions, monkeypatch
):
    """A leg that dies with its process never reaches ``finish``: the night must already be on the row, or the staged
    job and the nightly would both start the name again without end."""
    sid = _live(db, "AAA", "0001000001")
    _put(db, sid, "in_progress")

    def killed(*a, **k):
        raise KeyboardInterrupt

    monkeypatch.setattr(IT, "_form4_leg", killed)
    for i in range(onboard_retry.MAX_NIGHTS):
        assert _row(db, sid).status == "in_progress"
        with pytest.raises(KeyboardInterrupt):
            _run(asof=_NIGHT + timedelta(days=i))
    row = _row(db, sid)
    assert (row.status, row.nightly_retries) == ("failed", onboard_retry.MAX_NIGHTS)
    assert "did not finish" in row.last_error
    assert onboarding.work_list(db) == []


def test_a_name_missing_from_the_master_uses_its_nights_too(db, submissions, monkeypatch):
    sid = _live(db, "AAA", "0001000001")
    _put(db, sid, "failed", attempts=3)
    monkeypatch.setattr(onboarding.master, "get", lambda *a, **k: None)
    for i in range(onboard_retry.MAX_NIGHTS):
        assert _run(asof=_NIGHT + timedelta(days=i))["failed"] == 1
    assert _run(asof=_NIGHT + timedelta(days=9))["due"] == 0
    assert "not in the tenant master" in _row(db, sid).last_error


def test_parked_recent_and_finished_names_are_left_alone(db, submissions):
    parked = _add_master(db, ticker="AAA", cik="0001000001")
    parked_failed = _add_master(db, ticker="BBB", cik="0001000002")
    recent = _live(db, "CCC", "0001000003")
    done = _live(db, "DDD", "0001000004")
    _put(db, parked, "queued", hours_ago=24 * 60)
    _put(db, parked_failed, "failed", attempts=3)
    _put(db, recent, "queued", hours_ago=1)
    _put(db, done, "done")

    assert _run()["due"] == 0
    assert submissions["reads"] == 0
    assert all(_row(db, s).nightly_retries == 0 for s in (parked, parked_failed, recent, done))
    assert "no live basket" in onboard_retry.retry_note(_row(db, parked_failed))


def test_only_the_crons_live_pass_tries_anything(db, submissions):
    sid = _live(db, "AAA", "0001000001")
    _put(db, sid, "failed", attempts=3)
    assert _run(run_kind="manual")["status"] == onboard_retry.STATUS_NOT_CRON
    assert _run(live=False)["status"] == onboard_retry.STATUS_NO_LIVE
    assert submissions["reads"] == 0 and _row(db, sid).nightly_retries == 0


def test_the_nights_name_cap_leaves_the_rest_for_the_next_night(db, submissions):
    n = onboard_retry.MAX_NAMES_PER_NIGHT + 2
    sids = [_live(db, f"T{i}", f"{1000001 + i:010d}") for i in range(n)]
    for i, sid in enumerate(sids):
        _put(db, sid, "failed", attempts=3, hours_ago=100 - i)
    first = _run()
    assert (first["loaded"], first["left"]) == (onboard_retry.MAX_NAMES_PER_NIGHT, 2)
    second = _run(asof=_NIGHT + timedelta(days=1))
    assert (second["due"], second["loaded"], second["left"]) == (2, 2, 0)


def test_no_name_starts_near_the_passs_time_bound(db, submissions):
    sid = _live(db, "AAA", "0001000001")
    _put(db, sid, "failed", attempts=3)
    block = _run(pass_started_at=datetime.now(timezone.utc) - timedelta(hours=2))
    assert (block["stopped"], block["left"]) == (onboard_retry.STOP_NO_TIME, 1)
    assert submissions["reads"] == 0 and _row(db, sid).nightly_retries == 0


def test_time_running_out_inside_a_leg_rolls_the_leg_back_and_keeps_the_row_failed(
    db, submissions, monkeypatch
):
    sid = _live(db, "AAA", "0001000001")
    _put(db, sid, "failed", attempts=3)
    real = IT._form8k_leg

    def runs_out(conn, client, sec, **k):
        real(conn, client, sec, **k)
        conn.execute("UPDATE security_onboarding SET source = 'half-done leg'")
        raise onboard_retry.TimeUp

    monkeypatch.setattr(IT, "_form8k_leg", runs_out)
    block = _run()
    row = _row(db, sid)
    assert (block["status"], block["unfinished"]) == ("ok", 1)
    assert (row.status, row.source, row.legs_done) == ("failed", "promote", ("form4",))
    assert "ran out of time" in row.last_error

    monkeypatch.setattr(IT, "_form8k_leg", real)
    assert _run(asof=_NIGHT + timedelta(days=1))["loaded"] == 1
    assert _count(db, "fact_insider_txn", sid) == _WHOLE_TAPE  # the checkpointed leg ran once


def test_the_bounded_client_starts_no_request_past_its_deadline():
    left = {"s": 0.0}
    client = onboard_retry._BoundedClient(lambda: left["s"])
    assert client.recurring  # the recurring lane of the shared SEC budget
    with pytest.raises(onboard_retry.TimeUp):
        client._acquire()


def test_a_held_company_or_a_running_batch_uses_no_night(
    db, submissions, other_session  # noqa: F811
):
    sid = _live(db, "AAA", "0001000001")
    _put(db, sid, "failed", attempts=3)
    other = other_session()
    with acquire_company_lock(other, sid, wait_s=0):
        block = _run()
    assert (block["left"], block["names"][0]["outcome"]) == (1, "busy")
    assert onboarding.try_job_lock(other)
    assert _run()["stopped"] == onboard_retry.STOP_BUSY
    onboarding.release_job_lock(other)
    assert submissions["reads"] == 0 and _row(db, sid).nightly_retries == 0
    assert _run()["loaded"] == 1


def _pass(monkeypatch, tmp_path, **kw):
    monkeypatch.setattr(cron_run_log, "_DEFAULT_CRON_RUNS", tmp_path / "cron_runs")
    _prime_pass(monkeypatch)
    monkeypatch.setattr(daily, "write_cron_run_log", cron_run_log.write_cron_run_log)
    from pipeline import nightly_extraction

    monkeypatch.setattr(
        nightly_extraction,
        "run_nightly_extraction",
        lambda **k: nightly_extraction.skipped_no_live_block(),
    )
    out = daily.run_daily_pass(asof=_NIGHT, allow_live=True, notifier=_Silent(), **kw)
    return json.loads(out.log_path.read_text(encoding="utf-8"))


def test_the_outcome_goes_on_the_nights_run_record(monkeypatch, tmp_path):
    seen = {}

    def fake(**k):
        seen.update(k)
        return {"status": "ok", "errors": ["AAA: form4: SEC is down"], "admin_line": "x"}

    monkeypatch.setattr(onboard_retry, "run", fake)
    doc = _pass(monkeypatch, tmp_path, run_kind="cron")
    assert (seen["run_kind"], seen["live"], seen["asof"]) == ("cron", True, _NIGHT)
    assert doc[onboard_retry.BLOCK_KEY]["errors"] == ["AAA: form4: SEC is down"]
    (leg,) = doc["passenger_failures"]["legs"]
    assert (leg["leg"], leg["raised"], leg["errors"]) == (onboard_retry.LEG, False, 1)
    assert doc["late_steps"] == {"finished": True}


@pytest.mark.parametrize("raises", [True, False])
def test_a_fault_in_the_step_never_fails_the_pass(monkeypatch, tmp_path, raises):
    if raises:
        monkeypatch.setattr(onboard_retry, "run", lambda **k: 1 / 0)
    # else: the real step on the primed pass's fake connection, whose reads fail inside it
    doc = _pass(monkeypatch, tmp_path, run_kind="cron")
    (leg,) = doc["passenger_failures"]["legs"]
    assert (leg["leg"], leg["raised"]) == (onboard_retry.LEG, True)
    assert doc["late_steps"] == {"finished": True}
