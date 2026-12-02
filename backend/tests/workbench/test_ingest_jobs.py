"""The in-process on-promote ingest-job registry (no DB, no HTTP, no thread) — run jobs INLINE via the
executor seam and assert the state machine: done carries the summary, failures are VISIBLE messages
(fail-visible, never silent), the thesis slot ALWAYS frees, and the QUEUE-AS-ONE-FOLLOW-UP in-flight
design: a kick while a job runs queues (never parallels, never drops), further kicks MERGE into that one
queued job, and the finishing run chains straight into it with the merged scope.
"""

from __future__ import annotations

import re
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from workbench import ingest_jobs


@pytest.fixture(autouse=True)
def _clean():
    ingest_jobs.reset_state()
    yield
    ingest_jobs.reset_state()


def _inline(job):
    """Executor that runs the job synchronously (the prod default spawns a daemon thread)."""
    ingest_jobs._run_job(job)


def _noop(job):
    """Executor that never runs the job — it stays 'running' so the thesis slot stays claimed."""


def _settings(running: float = 600.0, finished: float = 1800.0) -> SimpleNamespace:
    return SimpleNamespace(
        ingest_job_running_ttl_s=running,
        ingest_job_finished_ttl_s=finished,
        ingest_jobs_max_running=0,
    )


def test_start_runs_with_the_scope_and_stores_result():
    ids = {uuid4(), uuid4()}
    seen: list[frozenset[UUID]] = []

    def runner(scope: frozenset[UUID]):
        seen.append(scope)
        return {"members": len(scope)}

    job = ingest_jobs.start_ingest_job(uuid4(), ids, runner, executor=_inline)
    assert seen == [frozenset(ids)]  # the runner received EXACTLY the kicked scope
    got = ingest_jobs.get_job(job.job_id)
    assert got is not None
    assert got.status == "done" and got.result == {"members": 2} and got.error is None


def test_ingest_error_is_a_visible_failed_message():
    def boom(scope):
        raise ingest_jobs.IngestJobError("ingested 1 of 2 new names; 1 failed — X: price: down")

    job = ingest_jobs.start_ingest_job(uuid4(), {uuid4()}, boom, executor=_inline)
    got = ingest_jobs.get_job(job.job_id)
    assert got.status == "failed" and got.result is None
    # verbatim, operator-facing (the partial-failure summary travels to the poll untouched)
    assert got.error == "ingested 1 of 2 new names; 1 failed — X: price: down"


def test_unexpected_exception_is_a_fixed_sentence_with_a_reference():
    """The error contract (app/errors.py): an unexpected fault stores the fixed sentence, a reference and the
    steward-only description, never the exception text in ``error``."""
    from app import errors

    def boom(scope):
        raise RuntimeError("kaboom")

    job = ingest_jobs.start_ingest_job(uuid4(), {uuid4()}, boom, executor=_inline)
    got = ingest_jobs.get_job(job.job_id)
    assert got.status == "failed"
    assert got.error == errors.SENTENCES["fetch"] and "kaboom" not in got.error
    assert got.error_ref is not None and re.fullmatch(r"[0-9a-f]{8}", got.error_ref)
    assert got.error_detail == "RuntimeError: kaboom"


def test_a_curated_error_with_detail_keeps_the_detail_apart_under_a_reference():
    """D10: the partial-failure summary is shown as is; the raw per-leg text rides apart (a steward's detail)."""

    def boom(scope):
        raise ingest_jobs.IngestJobError(
            "ingested 1 of 2 new names; 1 failed — X: prices.", detail="X: price: down"
        )

    job = ingest_jobs.start_ingest_job(uuid4(), {uuid4()}, boom, executor=_inline)
    got = ingest_jobs.get_job(job.job_id)
    assert got.error == "ingested 1 of 2 new names; 1 failed — X: prices."
    assert got.error_ref is not None and got.error_detail == "X: price: down"


def test_slot_released_on_success_and_failure_allows_a_new_job():
    tid = uuid4()
    ingest_jobs.start_ingest_job(tid, {uuid4()}, lambda s: {}, executor=_inline)

    def boom(scope):
        raise RuntimeError("x")

    ingest_jobs.start_ingest_job(tid, {uuid4()}, boom, executor=_inline)  # slot STILL freed
    job3 = ingest_jobs.start_ingest_job(tid, {uuid4()}, lambda s: {}, executor=_inline)
    assert job3.status == "done"  # started immediately — nothing queued, nothing bricked


def test_kick_while_running_queues_one_follow_up_and_merges_further_kicks():
    """The in-flight design: a second kick QUEUES (a distinct job, status 'queued' — never a parallel
    run, never a drop), and a third kick MERGES its ids into that SAME queued job (one follow-up run
    per thesis — the cost bound)."""
    tid = uuid4()
    a, b, c = uuid4(), uuid4(), uuid4()
    running = ingest_jobs.start_ingest_job(tid, {a}, lambda s: {}, executor=_noop)
    assert running.status == "running"

    queued = ingest_jobs.start_ingest_job(tid, {b}, lambda s: {}, executor=_noop)
    assert queued.status == "queued" and queued.job_id != running.job_id
    merged = ingest_jobs.start_ingest_job(tid, {c}, lambda s: {}, executor=_noop)
    assert merged.job_id == queued.job_id  # the SAME follow-up job — merged, not a convoy
    assert queued.security_ids == {b, c}
    # the poll sees the queued job honestly (not 'running' — it hasn't started)
    assert ingest_jobs.get_job(queued.job_id).status == "queued"


def test_finishing_run_chains_into_the_queued_job_with_the_merged_scope():
    """When the running job's worker finishes, it promotes the queued follow-up and runs it in the same
    thread — with the ids as merged AT EXECUTION time (not kick time)."""
    tid = uuid4()
    a, b, c = uuid4(), uuid4(), uuid4()
    seen: list[frozenset[UUID]] = []

    def runner(scope: frozenset[UUID]):
        seen.append(scope)
        return {"members": len(scope)}

    first = ingest_jobs.start_ingest_job(tid, {a}, runner, executor=_noop)  # held running
    queued = ingest_jobs.start_ingest_job(tid, {b}, runner, executor=_noop)
    ingest_jobs.start_ingest_job(tid, {c}, runner, executor=_noop)  # merges into `queued`

    ingest_jobs._run_job(first)  # the worker body: runs first, then chains into the follow-up

    assert seen == [frozenset({a}), frozenset({b, c})]  # exactly one follow-up run, merged scope
    assert ingest_jobs.get_job(first.job_id).status == "done"
    assert ingest_jobs.get_job(queued.job_id).status == "done"
    # both slots are free again — a fresh kick starts immediately
    fresh = ingest_jobs.start_ingest_job(tid, {uuid4()}, runner, executor=_inline)
    assert fresh.status == "done"


def test_reaper_fails_a_stale_running_job_and_its_stranded_queued_follow_up(monkeypatch):
    """The abandoned-thread backstop: a running job past the TTL flips to failed AND its queued
    follow-up flips to a VISIBLE failed too (nothing else would ever start it) — never a silent
    strand; the message points at the cron backstop."""
    tid = uuid4()
    running = ingest_jobs.start_ingest_job(tid, {uuid4()}, lambda s: {}, executor=_noop)
    queued = ingest_jobs.start_ingest_job(tid, {uuid4()}, lambda s: {}, executor=_noop)
    monkeypatch.setattr(ingest_jobs, "get_settings", lambda: _settings(running=-1.0))

    got_running = ingest_jobs.get_job(running.job_id)  # the poll triggers the reaper
    got_queued = ingest_jobs.get_job(queued.job_id)
    assert got_running.status == "failed" and "timed out" in got_running.error
    assert got_queued.status == "failed" and "cron" in got_queued.error  # visible, cron-backstopped
    # the slot was freed — a new kick starts immediately (the thesis isn't bricked)
    fresh = ingest_jobs.start_ingest_job(tid, {uuid4()}, lambda s: {}, executor=_inline)
    assert fresh.status == "done"


def test_reaper_drops_a_finished_job_past_its_ttl(monkeypatch):
    job = ingest_jobs.start_ingest_job(uuid4(), {uuid4()}, lambda s: {}, executor=_inline)
    monkeypatch.setattr(ingest_jobs, "get_settings", lambda: _settings(finished=-1.0))
    assert ingest_jobs.get_job(job.job_id) is None  # reaped -> the FE 404s -> visible


def test_get_job_unknown_returns_none():
    assert ingest_jobs.get_job("does-not-exist") is None


def test_different_theses_never_queue_on_each_other():
    t1, t2 = uuid4(), uuid4()
    ingest_jobs.start_ingest_job(t1, {uuid4()}, lambda s: {}, executor=_noop)  # t1 held running
    job2 = ingest_jobs.start_ingest_job(t2, {uuid4()}, lambda s: {}, executor=_inline)
    assert job2.status == "done"  # t2 ran immediately — the guard is per thesis


def test_executor_failure_rolls_back_registration_and_cap(monkeypatch):
    """If the executor raises before starting a worker, thesis slot and _live cap are restored."""
    monkeypatch.setattr(
        ingest_jobs,
        "get_settings",
        lambda: SimpleNamespace(
            ingest_job_running_ttl_s=600.0,
            ingest_job_finished_ttl_s=1800.0,
            ingest_jobs_max_running=1,
        ),
    )

    def _boom_executor(job):
        raise RuntimeError("can't start new thread")

    tid = uuid4()
    with pytest.raises(RuntimeError, match="can't start new thread"):
        ingest_jobs.start_ingest_job(tid, {uuid4()}, lambda s: {}, executor=_boom_executor)

    assert ingest_jobs.has_room(tid)
    assert ingest_jobs.has_room(uuid4())
    assert ingest_jobs._jobs == {}
    job = ingest_jobs.start_ingest_job(tid, {uuid4()}, lambda s: {"ok": True}, executor=_inline)
    assert job.status == "done"


def test_promoted_follow_up_gets_fresh_started_at_clock(monkeypatch):
    """A follow-up promoted after waiting in the queue must be timed from started_at, not created_at."""
    clock = [1000.0]
    monkeypatch.setattr(ingest_jobs, "monotonic", lambda: clock[0])
    monkeypatch.setattr(ingest_jobs, "get_settings", lambda: _settings(running=600.0))

    tid = uuid4()
    first = ingest_jobs.start_ingest_job(tid, {uuid4()}, lambda s: {"first": True}, executor=_noop)
    assert first.started_at == 1000.0

    # Follow-up queues at t=1050 (started_at remains None while queued).
    clock[0] = 1050.0
    queued = ingest_jobs.start_ingest_job(tid, {uuid4()}, lambda s: {"next": True}, executor=_noop)
    assert queued.status == "queued"
    assert queued.created_at == 1050.0
    assert queued.started_at is None

    # Predecessor completes at t=1500 and promotes the follow-up to running with started_at=1500.
    clock[0] = 1500.0
    promoted = ingest_jobs._run_one(first)
    assert promoted is queued
    assert queued.status == "running"
    assert queued.started_at == 1500.0

    # At t=1800: 750s after created_at (> 600s TTL) but only 300s after started_at (<= 600s TTL).
    clock[0] = 1800.0
    polled = ingest_jobs.get_job(queued.job_id)
    assert polled is not None and polled.status == "running"

    # At t=2101: 601s after started_at -> now legitimately times out.
    clock[0] = 2101.0
    timed_out = ingest_jobs.get_job(queued.job_id)
    assert timed_out is not None and timed_out.status == "failed" and "timed out" in timed_out.error


def test_reaper_fails_freshly_queued_follow_up_when_predecessor_times_out(monkeypatch):
    """When a running job times out, a recently-queued follow-up (younger than TTL) is failed immediately."""
    clock = [1000.0]
    monkeypatch.setattr(ingest_jobs, "monotonic", lambda: clock[0])
    monkeypatch.setattr(ingest_jobs, "get_settings", lambda: _settings(running=600.0))

    tid = uuid4()
    running = ingest_jobs.start_ingest_job(tid, {uuid4()}, lambda s: {}, executor=_noop)

    # Queue a follow-up right before the predecessor times out.
    clock[0] = 1590.0
    queued = ingest_jobs.start_ingest_job(tid, {uuid4()}, lambda s: {}, executor=_noop)
    assert queued.status == "queued"
    assert queued.created_at == 1590.0

    # At t=1601: predecessor is 601s old (> TTL), while queued is only 11s old (< TTL).
    clock[0] = 1601.0
    got_running = ingest_jobs.get_job(running.job_id)
    got_queued = ingest_jobs.get_job(queued.job_id)
    assert got_running is not None and got_running.status == "failed"
    assert got_queued is not None and got_queued.status == "failed"
    assert "nightly cron" in (got_queued.error or "")
    assert str(tid) not in ingest_jobs._queued_by_thesis
    # Slot and queue are clear: a fresh job starts immediately.
    fresh = ingest_jobs.start_ingest_job(tid, {uuid4()}, lambda s: {}, executor=_inline)
    assert fresh.status == "done"
