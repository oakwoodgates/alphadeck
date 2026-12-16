"""In-process job registry for the narrative-to-chain draft: kick off, then poll, so a multi-minute
draft is never a held-open request.

An atomic check-and-claim (one running job per thesis, ``DraftInFlight`` -> 409) and a ``finally``
release. Single-process by design, guarded at startup by ``assert_single_worker``. The result lives
only in memory and writes no fact; a successful job fires ``on_success`` (the run-of-record
artifact), fail-open. The reaper drops finished jobs past their TTL and fails running jobs past
theirs."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from time import monotonic
from typing import Any, Literal
from uuid import UUID, uuid4

from app import errors
from domain.settings import get_settings

_log = logging.getLogger("alphadeck.workbench")

JobStatus = Literal["running", "done", "failed"]

_lock = threading.Lock()
_jobs: dict[str, "DraftJob"] = {}  # job_id -> DraftJob
_active_by_thesis: dict[str, str] = {}  # thesis_id -> the RUNNING job_id (the 409 in-flight guard)
# job_ids whose worker has not returned yet: what holds a database connection right now. A job the reaper marked
# failed stays here until its thread really ends (the reaper never stops a thread). The global cap counts this.
_live: set[str] = set()


@dataclass
class DraftJob:
    """One draft job's state. ``result`` is the ``run()`` return value (a ``ChainDraftOut``) — typed ``Any`` so
    this workbench module never imports the ``app`` wire schema (the layering stays one-way). ``on_success``
    is the caller's completed-run hook (the run-of-record artifact write) — fired by ``_run_job`` on a done
    job only, AFTER the result is published, and fail-open (see there)."""

    job_id: str
    thesis_id: str
    status: JobStatus = "running"
    result: Any = None  # set iff status == "done" (a ChainDraftOut)
    error: str | None = None  # set iff status == "failed" — the operator-facing message
    # An UNEXPECTED fault (the error contract, app/errors.py): ``error`` is the fixed sentence, ``error_ref`` the
    # reference it was logged under and ``error_detail`` the steward-only description. The poll builds the text
    # (``errors.message``) once it knows the caller. Both None for a curated failure (DraftError, a timeout).
    error_ref: str | None = None
    error_detail: str | None = None
    created_at: float = field(default_factory=monotonic)
    finished_at: float | None = None
    last_polled_at: float | None = None
    on_success: Callable[["DraftJob", Any], None] | None = (
        None  # (job, result) — never fails the draft
    )


class DraftInFlight(RuntimeError):
    """A draft job for this thesis is already running — the kick-off endpoint maps it to HTTP 409. A
    double-click or a stray retry must NEVER launch a parallel (expensive) Opus pass."""


class DraftCapReached(RuntimeError):
    """``Settings.draft_jobs_max_running`` drafts are already running across all theses; each holds
    a database connection, so a new one waits. The kick-off endpoint maps it to HTTP 429."""


class DraftError(Exception):
    """A draft failed with an OPERATOR-FACING message (e.g. discovery not ready). ``str(exc)`` is shown to the
    operator verbatim on the poll, so the kick-off thunk raises it with the curated text (NOT a stack-leak). Any
    OTHER exception becomes a generic failed message + a logged traceback."""


def assert_single_worker(env: Mapping[str, str]) -> None:
    """Refuse to boot with more than one web worker: the in-process registries (this module and
    ``research_runner``) are per-process, so the 409 guard and job polls would break silently.
    Checks ``WEB_CONCURRENCY`` and ``UVICORN_WORKERS`` (an unparseable value warns); a CLI
    ``--workers`` flag is invisible here, so the Dockerfile pins ``--workers 1``. Takes a mapping so
    it is pure."""
    for var in ("WEB_CONCURRENCY", "UVICORN_WORKERS"):
        raw = env.get(var)
        if raw is None or not raw.strip():
            continue
        try:
            workers = int(raw.strip())
        except ValueError:
            _log.warning("%s=%r is not an integer — ignoring (uvicorn would too)", var, raw)
            continue
        if workers > 1:
            raise RuntimeError(
                f"{var}={workers}: alphadeck runs SINGLE-WORKER by design — the in-process draft-job and "
                "research registries (workbench/draft_jobs, workbench/research_runner) are per-process, so "
                ">1 worker silently breaks the 409 in-flight guard and job polls. Unset the variable, or "
                "build the DB-backed job store first."
            )


# The executor seam (the testability hinge): prod spawns a daemon thread; tests monkeypatch ``_DEFAULT_EXECUTOR``
# to run the job INLINE (synchronously), so a job is ``done``/``failed`` by the time ``start_draft_job`` returns
# — no thread-timing flakiness, no race with the test DB teardown.
_Executor = Callable[["DraftJob", Callable[[], Any]], None]


def _thread_executor(job: DraftJob, run: Callable[[], Any]) -> None:
    threading.Thread(
        target=_run_job, args=(job, run), daemon=True, name=f"draft-{job.job_id}"
    ).start()


_DEFAULT_EXECUTOR: _Executor = _thread_executor


def reset_state() -> None:
    """Clear the in-process registry. For TESTS only (the state persists across tests in one process) — never
    called on the request path."""
    with _lock:
        _jobs.clear()
        _active_by_thesis.clear()
        _live.clear()


def _reap_locked() -> None:
    """Bound the registry. MUST be called holding ``_lock``. Drop a finished job past ``draft_job_finished_ttl_s``;
    flip a still-running job past ``draft_job_running_ttl_s`` to ``failed`` and free its slot (the abandoned-job
    backstop, set ABOVE the FE poll-cap so the operator sees "timed out, try again" before the reaper acts).
    """
    s = get_settings()
    now = monotonic()
    for jid in list(_jobs):
        job = _jobs[jid]
        if job.finished_at is None:
            if now - job.created_at > s.draft_job_running_ttl_s:
                job.status, job.error, job.finished_at = "failed", "draft timed out", now
                if _active_by_thesis.get(job.thesis_id) == jid:
                    del _active_by_thesis[job.thesis_id]
        elif now - job.finished_at > s.draft_job_finished_ttl_s:
            del _jobs[jid]


def has_room() -> bool:
    """Fewer than ``Settings.draft_jobs_max_running`` drafts are running across all theses (0 = no cap)."""
    cap = int(get_settings().draft_jobs_max_running)
    with _lock:
        return cap <= 0 or len(_live) < cap


def start_draft_job(
    thesis_id: UUID,
    run: Callable[[], Any],
    *,
    executor: _Executor | None = None,
    on_success: Callable[[DraftJob, Any], None] | None = None,
) -> str:
    """Claim the thesis's draft slot atomically and start the job; return its ``job_id``.
    ``DraftInFlight`` when a draft for this thesis runs; ``DraftCapReached`` at
    ``Settings.draft_jobs_max_running`` (0 = no cap). ``run`` executes in the executor outside the
    lock. ``on_success`` is called with ``(job, result)`` on a done job only, fail-open."""
    tid = str(thesis_id)
    job = DraftJob(job_id=uuid4().hex, thesis_id=tid, on_success=on_success)
    with _lock:
        _reap_locked()
        if tid in _active_by_thesis:
            raise DraftInFlight(tid)
        cap = int(get_settings().draft_jobs_max_running)
        if cap > 0 and len(_live) >= cap:
            raise DraftCapReached(tid)
        _jobs[job.job_id] = job
        _active_by_thesis[tid] = job.job_id
        _live.add(job.job_id)
    try:
        (executor or _DEFAULT_EXECUTOR)(job, run)
    except BaseException:
        with _lock:
            _jobs.pop(job.job_id, None)
            if _active_by_thesis.get(tid) == job.job_id:
                del _active_by_thesis[tid]
            _live.discard(job.job_id)
        raise
    return job.job_id


def _run_job(job: DraftJob, run: Callable[[], Any]) -> None:
    """The worker body (daemon thread, or inline under the test executor). Stores the result or a failure message
    and ALWAYS releases the thesis slot in ``finally`` — a failed/raising job never bricks a thesis.
    """
    status: JobStatus = "failed"
    result: Any = None
    error: str | None = errors.SENTENCES["draft"]
    ref: str | None = None
    detail: str | None = None
    try:
        result = run()
        status, error = "done", None
    except DraftError as exc:  # a curated, operator-facing message (e.g. discovery not ready)
        error = str(exc)
    except (
        Exception
    ) as exc:  # noqa: BLE001 — an unexpected fault becomes a visible failed job, never a 500
        # the error contract: the fixed sentence + a reference for everyone, the description for a steward only;
        # the traceback is logged under the reference (logger ``alphadeck.errors``)
        ref, detail = errors.new_reference(), errors.describe(exc)
        errors.log_failure(500, errors.SENTENCES["draft"], ref, exc)
    finally:
        with _lock:
            job.status, job.result, job.error, job.error_ref, job.error_detail, job.finished_at = (
                status,
                result,
                error,
                ref,
                detail,
                monotonic(),
            )
            # free the slot ONLY if it still points at THIS job — a reaper-timeout may have already freed it and a
            # newer job claimed the thesis; never delete the newer job's slot.
            if _active_by_thesis.get(job.thesis_id) == job.job_id:
                del _active_by_thesis[job.thesis_id]
            _live.discard(job.job_id)  # the worker is done with its connection
    # The completed-run hook (the run-of-record artifact write) fires AFTER the publish above, outside the
    # lock — the job is already visible as done, so nothing the hook does (raise, hang) can fail or delay the
    # draft's delivery: STRUCTURALLY fail-open, with the belt of a logged catch (an accountability record must
    # never cost the operator the draft it records).
    if status == "done" and job.on_success is not None:
        try:
            job.on_success(job, result)
        except Exception:  # noqa: BLE001 — the hook is best-effort by contract
            _log.exception(
                "on_success hook failed for draft job %s (fail-open — the draft is unaffected)",
                job.job_id,
            )


def get_job(job_id: str) -> DraftJob | None:
    """The poll read: stamp ``last_polled_at``, run the reaper, return the job (or ``None`` — unknown/expired, or
    wiped by a restart → the FE shows a visible "draft was lost")."""
    with _lock:
        _reap_locked()
        job = _jobs.get(job_id)
        if job is not None:
            job.last_polled_at = monotonic()
        return job
