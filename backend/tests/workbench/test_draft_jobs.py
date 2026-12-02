"""The in-process draft-job registry (no DB, no HTTP, no thread) — run jobs INLINE via the executor seam and
assert the state machine: done carries the result, failures are VISIBLE messages, the thesis slot ALWAYS frees
(so a thesis never bricks), the 409 in-flight guard, and the reaper (stale-running -> failed; finished -> dropped).
"""

from __future__ import annotations

import re
from types import SimpleNamespace
from uuid import uuid4

import pytest

from workbench import draft_jobs


@pytest.fixture(autouse=True)
def _clean():
    draft_jobs.reset_state()
    yield
    draft_jobs.reset_state()


def _inline(job, run):
    """Executor that runs the job synchronously (the prod default spawns a daemon thread)."""
    draft_jobs._run_job(job, run)


def _noop(job, run):
    """Executor that never runs the job — it stays 'running' so the thesis slot stays claimed."""


def _settings(running: float = 600.0, finished: float = 1800.0) -> SimpleNamespace:
    return SimpleNamespace(
        draft_job_running_ttl_s=running, draft_job_finished_ttl_s=finished, draft_jobs_max_running=0
    )


def test_start_runs_and_stores_result():
    sentinel = object()  # result is Any — the registry never inspects it
    jid = draft_jobs.start_draft_job(uuid4(), lambda: sentinel, executor=_inline)
    job = draft_jobs.get_job(jid)
    assert job is not None
    assert job.status == "done" and job.result is sentinel and job.error is None


def test_draft_error_is_a_visible_failed_message():
    def boom():
        raise draft_jobs.DraftError("term set is empty — produce or seed it first")

    job = draft_jobs.get_job(draft_jobs.start_draft_job(uuid4(), boom, executor=_inline))
    assert job.status == "failed" and job.result is None
    assert job.error == "term set is empty — produce or seed it first"  # verbatim, operator-facing


def test_unexpected_exception_is_a_fixed_sentence_with_a_reference():
    """The error contract (app/errors.py): an unexpected fault stores the fixed sentence, a reference and the
    steward-only description, never the exception text in ``error`` (the poll decides who sees the detail).
    """
    from app import errors

    def boom():
        raise RuntimeError("kaboom")

    job = draft_jobs.get_job(draft_jobs.start_draft_job(uuid4(), boom, executor=_inline))
    assert job.status == "failed"
    assert job.error == errors.SENTENCES["draft"] and "kaboom" not in job.error
    assert job.error_ref is not None and re.fullmatch(r"[0-9a-f]{8}", job.error_ref)
    assert job.error_detail == "RuntimeError: kaboom"


def test_a_curated_draft_error_carries_no_reference():
    def boom():
        raise draft_jobs.DraftError("term set is empty — produce or seed it first")

    job = draft_jobs.get_job(draft_jobs.start_draft_job(uuid4(), boom, executor=_inline))
    assert job.error_ref is None and job.error_detail is None


def test_slot_released_on_success_allows_a_new_job():
    tid = uuid4()
    draft_jobs.start_draft_job(
        tid, lambda: object(), executor=_inline
    )  # finishes inline -> slot freed
    jid2 = draft_jobs.start_draft_job(tid, lambda: object(), executor=_inline)  # no DraftInFlight
    assert draft_jobs.get_job(jid2).status == "done"


def test_slot_released_on_failure_allows_a_new_job():
    tid = uuid4()

    def boom():
        raise RuntimeError("x")

    draft_jobs.start_draft_job(tid, boom, executor=_inline)  # failed -> slot STILL freed (finally)
    jid2 = draft_jobs.start_draft_job(tid, lambda: object(), executor=_inline)
    assert draft_jobs.get_job(jid2).status == "done"


def test_second_start_while_running_raises_draft_inflight():
    tid = uuid4()
    draft_jobs.start_draft_job(tid, lambda: object(), executor=_noop)  # stays running, slot held
    with pytest.raises(draft_jobs.DraftInFlight):
        draft_jobs.start_draft_job(tid, lambda: object(), executor=_inline)


def test_reaper_fails_a_stale_running_job_and_frees_the_slot(monkeypatch):
    monkeypatch.setattr(
        draft_jobs, "get_settings", lambda: _settings(running=-1.0)
    )  # any running -> stale
    tid = uuid4()
    jid = draft_jobs.start_draft_job(tid, lambda: object(), executor=_noop)  # left running
    job = draft_jobs.get_job(jid)  # the poll triggers the reaper
    assert job.status == "failed" and "timed out" in job.error  # the abandoned-job backstop
    # the slot was freed -> a new draft can start (the thesis isn't bricked)
    jid2 = draft_jobs.start_draft_job(tid, lambda: object(), executor=_inline)
    assert draft_jobs.get_job(jid2).status == "done"


def test_reaper_drops_a_finished_job_past_its_ttl(monkeypatch):
    monkeypatch.setattr(draft_jobs, "get_settings", lambda: _settings(finished=-1.0))
    jid = draft_jobs.start_draft_job(
        uuid4(), lambda: object(), executor=_inline
    )  # done, finished_at set
    assert (
        draft_jobs.get_job(jid) is None
    )  # the next registry touch reaps it (the FE then 404s -> visible)


def test_get_job_unknown_returns_none():
    assert draft_jobs.get_job("does-not-exist") is None


# --- the completed-run hook (the run-of-record artifact seam) ---


def test_on_success_hook_fires_with_the_job_and_result():
    seen: list[tuple[str, object]] = []
    sentinel = object()
    jid = draft_jobs.start_draft_job(
        uuid4(),
        lambda: sentinel,
        executor=_inline,
        on_success=lambda job, result: seen.append((job.job_id, result)),
    )
    assert seen == [(jid, sentinel)]  # fired once, with THIS job + the published result
    assert draft_jobs.get_job(jid).status == "done"


def test_on_success_hook_failure_never_fails_the_draft():
    """The invariant-grade guardrail: an artifact-write fault is fail-open — the job stays DONE with its
    result (the hook fires after publish, structurally unable to flip it) and the thesis slot stays freed.
    """

    def boom_hook(job, result):
        raise RuntimeError("disk full")

    tid = uuid4()
    sentinel = object()
    jid = draft_jobs.start_draft_job(tid, lambda: sentinel, executor=_inline, on_success=boom_hook)
    job = draft_jobs.get_job(jid)
    assert job.status == "done" and job.result is sentinel and job.error is None
    # the slot was freed -> a new draft can start (the failing hook didn't brick the thesis either)
    jid2 = draft_jobs.start_draft_job(tid, lambda: object(), executor=_inline)
    assert draft_jobs.get_job(jid2).status == "done"


def test_on_success_hook_not_fired_on_a_failed_job():
    seen: list[object] = []

    def boom():
        raise RuntimeError("x")

    draft_jobs.start_draft_job(
        uuid4(), boom, executor=_inline, on_success=lambda job, result: seen.append(result)
    )
    assert seen == []  # a failed run writes no run-of-record


# --- the single-worker startup guard (the honest-discovery slice fold) ---


def test_assert_single_worker_passes_on_empty_env_and_one():
    """The normal states boot: no scaling vars at all, an explicit '1', and blank/whitespace values."""
    draft_jobs.assert_single_worker({})
    draft_jobs.assert_single_worker({"WEB_CONCURRENCY": "1", "UVICORN_WORKERS": "1"})
    draft_jobs.assert_single_worker({"WEB_CONCURRENCY": "  "})  # blank -> ignored


def test_assert_single_worker_refuses_env_driven_scaling():
    """>1 worker via either env knob REFUSES to boot, naming the per-process registries — with multiple
    workers the 409 in-flight guard evaporates and job polls 404 on the wrong worker, SILENTLY (the exact
    failure shape the guard exists to make impossible-or-loud)."""
    for env in ({"WEB_CONCURRENCY": "4"}, {"UVICORN_WORKERS": "2"}):
        with pytest.raises(RuntimeError, match="SINGLE-WORKER by design"):
            draft_jobs.assert_single_worker(env)


def test_assert_single_worker_warns_not_raises_on_garbage():
    """An unparseable value only warns (uvicorn ignores it under the Dockerfile's explicit --workers 1) —
    a typo'd deploy var must not brick the boot when the effective worker count is still one."""
    draft_jobs.assert_single_worker({"WEB_CONCURRENCY": "lots"})  # no raise


def test_executor_failure_rolls_back_registration_and_cap(monkeypatch):
    """If spawning the worker fails, neither the thesis slot nor the global cap is leaked."""
    monkeypatch.setattr(
        draft_jobs,
        "get_settings",
        lambda: SimpleNamespace(
            draft_job_running_ttl_s=600.0,
            draft_job_finished_ttl_s=1800.0,
            draft_jobs_max_running=1,
        ),
    )

    def _boom_executor(job, run):
        raise RuntimeError("can't start new thread")

    tid = uuid4()
    with pytest.raises(RuntimeError, match="can't start new thread"):
        draft_jobs.start_draft_job(tid, lambda: object(), executor=_boom_executor)

    assert draft_jobs.has_room()
    assert draft_jobs._jobs == {}
    # Same thesis starts immediately and cap=1 has room.
    jid = draft_jobs.start_draft_job(tid, lambda: "ok", executor=_inline)
    assert draft_jobs.get_job(jid).status == "done"
