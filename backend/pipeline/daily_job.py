"""In-process single-slot job registry for the admin "Run daily now" trigger: kick off, then poll.

The kick-then-poll state machine of ``workbench/ingest_jobs.py``, on its own TTLs
(``daily_job_running_ttl_s`` / ``daily_job_finished_ttl_s``) sized for a cold pass. One slot process-wide: a second claim raises ``DailyRunInFlight`` (HTTP 409).
Another process's pass is caught by the run lock (``pipeline/run_lock.py``), not here. The in-memory
``result`` is a convenience copy; a restart wipes the registry. The reaper fails a job past its
running TTL.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from time import monotonic
from typing import Any, Literal
from uuid import uuid4

from domain.settings import get_settings

_log = logging.getLogger("alphadeck.admin")

JobStatus = Literal["running", "done", "failed"]

_lock = threading.Lock()
_jobs: dict[str, "DailyJob"] = {}  # job_id -> DailyJob
_active_job_id: str | None = None  # the ONE running job (the single-slot 409 guard)


@dataclass
class DailyJob:
    """One daily-run job's state. ``result`` is the ``run()`` return value — typed ``Any`` so this
    pipeline module never imports the ``app`` wire schema (the layering stays one-way; the route builds
    and stores its own wire object, exactly the draft-jobs pattern)."""

    job_id: str
    status: JobStatus = "running"
    result: Any = None  # set iff status == "done"
    error: str | None = None  # set iff status == "failed" — the operator-facing message
    created_at: float = field(default_factory=monotonic)
    finished_at: float | None = None
    last_polled_at: float | None = None


class DailyRunInFlight(RuntimeError):
    """A daily run is already in progress — the kick-off endpoint maps it to HTTP 409."""


# The executor seam (the testability hinge, as in ingest_jobs): prod spawns a daemon thread; tests
# monkeypatch ``_DEFAULT_EXECUTOR`` to run the job INLINE, so a job is terminal by the time
# ``start_daily_job`` returns — no thread-timing flakiness, no race with the test-DB teardown.
_Executor = Callable[["DailyJob", Callable[[], Any]], None]


def _thread_executor(job: DailyJob, run: Callable[[], Any]) -> None:
    threading.Thread(
        target=_run_job, args=(job, run), daemon=True, name=f"daily-{job.job_id}"
    ).start()


_DEFAULT_EXECUTOR: _Executor = _thread_executor


def reset_state() -> None:
    """Clear the in-process registry. For TESTS only (the state persists across tests in one process) —
    never called on the request path."""
    global _active_job_id
    with _lock:
        _jobs.clear()
        _active_job_id = None


def _reap_locked() -> None:
    """Bound the registry. MUST be called holding ``_lock``. Drop a finished job past
    ``daily_job_finished_ttl_s``; flip a still-running job past ``daily_job_running_ttl_s`` to ``failed``
    and free the slot (the abandoned-thread backstop — sized ABOVE the worst cold pass, see Settings).
    """
    global _active_job_id
    s = get_settings()
    now = monotonic()
    for jid in list(_jobs):
        job = _jobs[jid]
        if job.finished_at is None:
            if now - job.created_at > s.daily_job_running_ttl_s:
                job.status, job.error, job.finished_at = "failed", "daily run timed out", now
                if _active_job_id == jid:
                    _active_job_id = None
        elif now - job.finished_at > s.daily_job_finished_ttl_s:
            del _jobs[jid]


def start_daily_job(run: Callable[[], Any], *, executor: _Executor | None = None) -> str:
    """Claim THE daily-run slot ATOMICALLY and start the job; return its ``job_id``. Raises
    ``DailyRunInFlight`` if a run is already in progress. ``run`` (the full daily pass) executes in the
    executor — a daemon thread in prod, inline under tests — OUTSIDE the lock (the inline executor
    re-enters ``_run_job`` → ``_lock``, so the executor must never be called while holding it)."""
    global _active_job_id
    job = DailyJob(job_id=uuid4().hex)
    with _lock:
        _reap_locked()
        if _active_job_id is not None:
            raise DailyRunInFlight(_active_job_id)
        _jobs[job.job_id] = job
        _active_job_id = job.job_id
    (executor or _DEFAULT_EXECUTOR)(job, run)
    return job.job_id


def _run_job(job: DailyJob, run: Callable[[], Any]) -> None:
    """The worker body (daemon thread, or inline under the test executor). Stores the result or a failure
    message and ALWAYS frees the slot in ``finally`` — a failed/raising run never bricks the trigger.
    """
    global _active_job_id
    status: JobStatus = "failed"
    result: Any = None
    error: str | None = "daily run failed"
    try:
        result = run()
        status, error = "done", None
    except (
        Exception
    ) as exc:  # noqa: BLE001 — an unexpected fault becomes a visible failed job, never a 500 # quiet: the job's error says so, which Admin shows
        _log.exception("daily run job %s failed", job.job_id)
        error = f"daily run failed: {exc}"
    finally:
        with _lock:
            job.status, job.result, job.error, job.finished_at = (
                status,
                result,
                error,
                monotonic(),
            )
            # free the slot ONLY if it still points at THIS job — a reaper timeout may have already freed
            # it and a newer job claimed the slot; never release the newer job's claim.
            if _active_job_id == job.job_id:
                _active_job_id = None


def get_job(job_id: str) -> DailyJob | None:
    """The poll read: stamp ``last_polled_at``, run the reaper, return the job (or ``None`` — unknown /
    expired, or wiped by a restart → the FE shows a visible "lost from view", never a spinner)."""
    with _lock:
        _reap_locked()
        job = _jobs.get(job_id)
        if job is not None:
            job.last_polled_at = monotonic()
        return job
