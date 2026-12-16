"""In-process job registry for the on-promote new-member ingest: kick off, then poll, so a promote
never blocks on the data fetch for its new members.

The ingest runs ``pipeline.ingest_thesis`` scoped to the new ids, after the spine commit, in a
daemon thread with its own connection. One running ingest per thesis; a promote landing meanwhile
queues one follow-up job that later promotes merge into. Facts only, never a call record. Its own
registry, so an ingest never 409s a draft."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from time import monotonic
from typing import Any, Literal
from uuid import UUID, uuid4

from app import errors
from domain.settings import get_settings

_log = logging.getLogger("alphadeck.workbench")

JobStatus = Literal["queued", "running", "done", "failed"]

# The runner receives the job's member scope AT EXECUTION time, not kick time — a queued follow-up may
# have merged in more ids since it was created (see ``start_ingest_job``).
Runner = Callable[[frozenset[UUID]], Any]

_lock = threading.Lock()
_jobs: dict[str, "IngestJob"] = {}  # job_id -> IngestJob
_active_by_thesis: dict[str, str] = {}  # thesis_id -> the RUNNING job_id (the in-flight guard)
_queued_by_thesis: dict[str, str] = (
    {}
)  # thesis_id -> the ONE queued follow-up job_id (merge target)
# job_ids of the workers that have not returned yet (one per started thread; a queued follow-up runs in its
# predecessor's thread and is not counted again). What holds a database connection right now; the global cap
# (``Settings.ingest_jobs_max_running``) counts this. A job the reaper marked failed stays until its thread ends.
_live: set[str] = set()


@dataclass
class IngestJob:
    """One ingest job's state. ``security_ids`` is the member scope (a queued job's set may GROW by
    merge until it starts). ``result`` is the runner's return value (a small summary dict) — typed
    ``Any`` so this workbench module never imports the ``app`` wire schema (the layering stays one-way,
    the draft-jobs pattern)."""

    job_id: str
    thesis_id: str
    security_ids: set[UUID]
    runner: Runner
    status: JobStatus = "running"
    result: Any = None  # set iff status == "done" (the summary the poll serves)
    error: str | None = None  # set iff status == "failed" — the operator-facing message
    # The error contract (app/errors.py): for an UNEXPECTED fault ``error`` is the fixed sentence; for a curated
    # failure that carries raw detail (the partial-failure summary's per-leg text) it is the curated message. Then
    # ``error_ref`` is the reference the detail was logged under and ``error_detail`` the steward-only text; the poll
    # builds the shown text (``errors.message``) once it knows the caller. Both None otherwise.
    error_ref: str | None = None
    error_detail: str | None = None
    created_at: float = field(default_factory=lambda: monotonic())
    started_at: float | None = None
    finished_at: float | None = None
    last_polled_at: float | None = None


class IngestCapReached(RuntimeError):
    """``Settings.ingest_jobs_max_running`` ingest workers are already running across all theses;
    each holds a database connection, so no new one starts. The promote sends its new names to the
    onboarding queue instead."""


def _cap() -> int:
    return int(get_settings().ingest_jobs_max_running)


def has_room(thesis_id: UUID) -> bool:
    """Would ``start_ingest_job`` for ``thesis_id`` succeed now? Yes when the thesis already has a running ingest
    (the new names queue behind it, on its thread), or fewer than the cap are running (0 = no cap).
    """
    with _lock:
        _reap_locked()
        if str(thesis_id) in _active_by_thesis:
            return True
        cap = _cap()
        return cap <= 0 or len(_live) < cap


class IngestJobError(Exception):
    """An ingest run failed with an operator-facing message, shown verbatim on the poll; any other
    exception becomes a fixed sentence and a reference. ``detail`` is raw text a plain user must not
    see: logged under the reference and shown to a steward only."""

    def __init__(self, message: str, *, detail: str | None = None) -> None:
        super().__init__(message)
        self.detail = detail


# The executor seam (the testability hinge, same as draft_jobs): prod spawns a daemon thread; tests
# monkeypatch ``_DEFAULT_EXECUTOR`` to run the job INLINE (synchronously), so a job is terminal by the
# time ``start_ingest_job`` returns — no thread-timing flakiness, no race with the test-DB teardown.
_Executor = Callable[["IngestJob"], None]


def _thread_executor(job: IngestJob) -> None:
    threading.Thread(target=_run_job, args=(job,), daemon=True, name=f"ingest-{job.job_id}").start()


_DEFAULT_EXECUTOR: _Executor = _thread_executor


def reset_state() -> None:
    """Clear the in-process registry. For TESTS only (the state persists across tests in one process) —
    never called on the request path."""
    with _lock:
        _jobs.clear()
        _active_by_thesis.clear()
        _queued_by_thesis.clear()
        _live.clear()


_ABANDONED_QUEUED_ERROR = (
    "queued ingest was abandoned (the prior run stalled) — the nightly cron will pick the names up"
)


def _reap_locked() -> None:
    """Bound the registry; call it holding ``_lock``. Drop a finished job past
    ``ingest_job_finished_ttl_s``; fail a running job past ``ingest_job_running_ttl_s`` and free its
    slot; fail a queued job past the running TTL too, so it is never stranded silently."""
    s = get_settings()
    now = monotonic()
    for jid in list(_jobs):
        job = _jobs[jid]
        if job.status == "queued":
            if now - job.created_at > s.ingest_job_running_ttl_s:
                job.status, job.error, job.finished_at = "failed", _ABANDONED_QUEUED_ERROR, now
                if _queued_by_thesis.get(job.thesis_id) == jid:
                    del _queued_by_thesis[job.thesis_id]
        elif job.finished_at is None:
            started = job.started_at if job.started_at is not None else job.created_at
            if now - started > s.ingest_job_running_ttl_s:
                job.status, job.error, job.finished_at = "failed", "ingest timed out", now
                if _active_by_thesis.get(job.thesis_id) == jid:
                    del _active_by_thesis[job.thesis_id]
                    qid = _queued_by_thesis.pop(job.thesis_id, None)
                    if qid is not None:
                        queued = _jobs.get(qid)
                        if queued is not None and queued.status == "queued":
                            queued.status, queued.error, queued.finished_at = (
                                "failed",
                                _ABANDONED_QUEUED_ERROR,
                                now,
                            )
        elif now - job.finished_at > s.ingest_job_finished_ttl_s:
            del _jobs[jid]


def start_ingest_job(
    thesis_id: UUID,
    security_ids: set[UUID],
    runner: Runner,
    *,
    executor: _Executor | None = None,
) -> IngestJob:
    """Claim the thesis's ingest slot atomically and start the job, or, when one is running for this
    thesis, queue the ids as the single follow-up (merging into a queued job). Returns the job to
    reference; never raises for an in-flight run. ``runner`` executes outside the lock.
    ``IngestCapReached`` (nothing started) at ``Settings.ingest_jobs_max_running``."""
    tid = str(thesis_id)
    with _lock:
        _reap_locked()
        if tid in _active_by_thesis:
            qid = _queued_by_thesis.get(tid)
            if qid is not None:
                queued = _jobs.get(qid)
                if queued is not None and queued.status == "queued":
                    # merge: ONE follow-up run per thesis — this promote's new ids join it
                    queued.security_ids |= set(security_ids)
                    return queued
            job = IngestJob(uuid4().hex, tid, set(security_ids), runner, status="queued")
            _jobs[job.job_id] = job
            _queued_by_thesis[tid] = job.job_id
            return job
        cap = _cap()
        if cap > 0 and len(_live) >= cap:
            raise IngestCapReached(tid)
        job = IngestJob(uuid4().hex, tid, set(security_ids), runner, started_at=monotonic())
        _jobs[job.job_id] = job
        _active_by_thesis[tid] = job.job_id
        _live.add(job.job_id)
    try:
        (executor or _DEFAULT_EXECUTOR)(job)
    except BaseException:
        with _lock:
            _jobs.pop(job.job_id, None)
            if _active_by_thesis.get(tid) == job.job_id:
                del _active_by_thesis[tid]
            _live.discard(job.job_id)
        raise
    return job


def _run_job(job: IngestJob) -> None:
    """The worker body (daemon thread, or inline under the test executor): run the job, then any queued
    follow-up this thread inherits, sequentially — so the follow-up needs no second thread and the
    inline test executor drives the whole chain synchronously."""
    current: IngestJob | None = job
    try:
        while current is not None:
            current = _run_one(current)
    finally:
        with _lock:
            _live.discard(job.job_id)  # the worker (and its connection) is done


def _run_one(job: IngestJob) -> "IngestJob | None":
    """Run ONE job: store the result or a failure message (WARNING-logged — fail-visible, never silent)
    and ALWAYS release the thesis slot; if a queued follow-up exists, claim the slot for it and return it
    for the caller to run next."""
    status: JobStatus = "failed"
    result: Any = None
    error: str | None = errors.SENTENCES["fetch"]
    ref: str | None = None
    detail: str | None = None
    try:
        result = job.runner(frozenset(job.security_ids))
        status, error = "done", None
    except (
        IngestJobError
    ) as exc:  # a curated, operator-facing message (the partial-failure summary)
        error = str(exc)
        if exc.detail:
            # the raw per-leg text: logged under a reference, shown to a steward only (the error contract)
            ref, detail = errors.new_reference(), exc.detail
            errors.log_failure(500, error, ref, exc, detail=detail)
        else:
            _log.warning("ingest job %s (thesis %s) failed: %s", job.job_id, job.thesis_id, exc)
    except Exception as exc:  # noqa: BLE001 — an unexpected fault becomes a visible failed job
        # the error contract: the fixed sentence + a reference for everyone, the description for a steward only;
        # the traceback is logged under the reference (logger ``alphadeck.errors``)
        ref, detail = errors.new_reference(), errors.describe(exc)
        errors.log_failure(500, errors.SENTENCES["fetch"], ref, exc)
    next_job: IngestJob | None = None
    with _lock:
        job.status, job.result, job.error, job.finished_at = status, result, error, monotonic()
        job.error_ref, job.error_detail = ref, detail
        # release the slot ONLY if it still points at THIS job — a reaper timeout may have already freed
        # it and a newer job claimed the thesis; never release (or chain off) the newer job's claim.
        if _active_by_thesis.get(job.thesis_id) == job.job_id:
            del _active_by_thesis[job.thesis_id]
            qid = _queued_by_thesis.pop(job.thesis_id, None)
            if qid is not None:
                queued = _jobs.get(qid)
                if queued is not None and queued.status == "queued":
                    queued.status = "running"
                    queued.started_at = monotonic()
                    _active_by_thesis[job.thesis_id] = queued.job_id
                    next_job = queued
    return next_job


def get_job(job_id: str) -> IngestJob | None:
    """The poll read: stamp ``last_polled_at``, run the reaper, return the job (or ``None`` — unknown/
    expired, or wiped by a restart → the FE shows a visible "lost from view" line; the nightly cron
    still ingests everything)."""
    with _lock:
        _reap_locked()
        job = _jobs.get(job_id)
        if job is not None:
            job.last_polled_at = monotonic()
        return job
