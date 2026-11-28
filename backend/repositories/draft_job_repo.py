"""Private WORKSPACE-scope repository for durable Postgres ``draft_job`` records.

Replaces the volatile in-memory draft job dict with Postgres persistence carrying live ``stage``
and ``progress_json`` so jobs survive restarts and expose exact phase progress on poll.

Callers own the transaction (commit / rollback).
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any, Literal
from uuid import UUID, uuid4

import psycopg
from psycopg.types.json import Json
from pydantic import BaseModel, Field

from domain.scopes import WorkspaceScope, workspace_filter

JobKind = Literal["discovery", "blueprint", "probe"]
JobStatus = Literal["running", "done", "failed"]
VALID_JOB_KINDS: frozenset[str] = frozenset({"discovery", "blueprint", "probe"})


class DraftJobRecord(BaseModel):
    """One row from ``draft_job``."""

    job_id: str
    tenant_id: UUID
    thesis_id: UUID
    job_kind: JobKind = "discovery"
    status: JobStatus
    stage: str = "queued"
    progress_json: dict[str, Any] = Field(default_factory=dict)
    result_json: dict[str, Any] | None = None
    error: str | None = None
    error_ref: str | None = None
    error_detail: str | None = None
    created_at: datetime
    updated_at: datetime
    finished_at: datetime | None = None


def _row_to_job(row: Mapping[str, Any]) -> DraftJobRecord:
    return DraftJobRecord(
        job_id=row["job_id"],
        tenant_id=row["tenant_id"],
        thesis_id=row["thesis_id"],
        job_kind=row["job_kind"],
        status=row["status"],
        stage=row["stage"],
        progress_json=dict(row["progress_json"] or {}),
        result_json=dict(row["result_json"]) if row["result_json"] is not None else None,
        error=row["error"],
        error_ref=row["error_ref"],
        error_detail=row["error_detail"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        finished_at=row["finished_at"],
    )


def create_job(
    conn: psycopg.Connection,
    *,
    thesis_id: UUID,
    workspace: UUID,
    job_kind: JobKind = "discovery",
    stage: str = "queued",
    progress_json: Mapping[str, Any] | None = None,
    job_id: str | None = None,
) -> DraftJobRecord:
    """Insert a new ``running`` job row in ``draft_job`` for ``(workspace, thesis_id)``."""
    if job_kind not in VALID_JOB_KINDS:
        raise ValueError(f"job_kind must be one of {sorted(VALID_JOB_KINDS)}, got {job_kind!r}")
    jid = (job_id or uuid4().hex).strip()
    if not jid:
        raise ValueError("job_id cannot be blank")
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO draft_job (job_id, tenant_id, thesis_id, job_kind, status, stage, progress_json)
            VALUES (%s, %s, %s, %s, 'running', %s, %s)
            RETURNING *
            """,
            (
                jid,
                workspace,
                thesis_id,
                job_kind,
                stage.strip() or "queued",
                Json(dict(progress_json or {})),
            ),
        )
        return _row_to_job(cur.fetchone())


def update_progress(
    conn: psycopg.Connection,
    job_id: str,
    *,
    stage: str | None = None,
    progress_json: Mapping[str, Any] | None = None,
    merge_progress: bool = True,
    workspace: UUID | None = None,
) -> DraftJobRecord | None:
    """Update ``stage`` and/or ``progress_json`` on a ``running`` job; returns ``None`` if absent or finished."""
    sets: list[str] = ["updated_at = now()"]
    params: list[Any] = []
    if stage is not None:
        sets.append("stage = %s")
        params.append(stage.strip() or "running")
    if progress_json is not None:
        if merge_progress:
            sets.append("progress_json = progress_json || %s::jsonb")
        else:
            sets.append("progress_json = %s::jsonb")
        params.append(Json(dict(progress_json)))

    where = "job_id = %s AND status = 'running'"
    params.append(job_id)
    if workspace is not None:
        where += " AND tenant_id = %s"
        params.append(workspace)

    with conn.cursor() as cur:
        cur.execute(
            f"UPDATE draft_job SET {', '.join(sets)} WHERE {where} RETURNING *",  # noqa: S608
            tuple(params),
        )
        row = cur.fetchone()
    return _row_to_job(row) if row is not None else None


def complete_job(
    conn: psycopg.Connection,
    job_id: str,
    *,
    result_json: Mapping[str, Any] | None = None,
    stage: str = "done",
    progress_json: Mapping[str, Any] | None = None,
    workspace: UUID | None = None,
) -> DraftJobRecord | None:
    """Mark a job ``done``, store ``result_json``, and stamp ``finished_at``."""
    sets = [
        "status = 'done'",
        "stage = %s",
        "result_json = %s",
        "error = NULL",
        "error_ref = NULL",
        "error_detail = NULL",
        "updated_at = now()",
        "finished_at = now()",
    ]
    params: list[Any] = [
        stage.strip() or "done",
        Json(dict(result_json)) if result_json is not None else None,
    ]
    if progress_json is not None:
        sets.append("progress_json = progress_json || %s::jsonb")
        params.append(Json(dict(progress_json)))

    where = "job_id = %s"
    params.append(job_id)
    if workspace is not None:
        where += " AND tenant_id = %s"
        params.append(workspace)

    with conn.cursor() as cur:
        cur.execute(
            f"UPDATE draft_job SET {', '.join(sets)} WHERE {where} RETURNING *",  # noqa: S608
            tuple(params),
        )
        row = cur.fetchone()
    return _row_to_job(row) if row is not None else None


def fail_job(
    conn: psycopg.Connection,
    job_id: str,
    *,
    error: str,
    error_ref: str | None = None,
    error_detail: str | None = None,
    stage: str | None = None,
    workspace: UUID | None = None,
) -> DraftJobRecord | None:
    """Mark a job ``failed`` with operator-facing ``error`` and optional steward diagnostics."""
    sets = [
        "status = 'failed'",
        "error = %s",
        "error_ref = %s",
        "error_detail = %s",
        "updated_at = now()",
        "finished_at = now()",
    ]
    params: list[Any] = [error, error_ref, error_detail]
    if stage is not None:
        sets.append("stage = %s")
        params.append(stage.strip() or "failed")

    where = "job_id = %s"
    params.append(job_id)
    if workspace is not None:
        where += " AND tenant_id = %s"
        params.append(workspace)

    with conn.cursor() as cur:
        cur.execute(
            f"UPDATE draft_job SET {', '.join(sets)} WHERE {where} RETURNING *",  # noqa: S608
            tuple(params),
        )
        row = cur.fetchone()
    return _row_to_job(row) if row is not None else None


def get_job(
    conn: psycopg.Connection,
    job_id: str,
    *,
    workspace: WorkspaceScope,
) -> DraftJobRecord | None:
    """Fetch one job by ``job_id`` in ``workspace``, or ``None``."""
    clause, params = workspace_filter(workspace)
    with conn.cursor() as cur:
        cur.execute(
            f"SELECT * FROM draft_job WHERE job_id = %s{clause}",  # noqa: S608
            (job_id, *params),
        )
        row = cur.fetchone()
    return _row_to_job(row) if row is not None else None


STALE_JOB_ERROR = "draft job timed out or interrupted by restart"


def reap_stale_jobs(
    conn: psycopg.Connection,
    *,
    running_ttl_s: float,
    workspace: WorkspaceScope | None = None,
) -> int:
    """Mark abandoned ``running`` jobs whose ``updated_at`` is older than ``running_ttl_s`` as ``failed``."""
    if running_ttl_s <= 0:
        return 0
    params: list[Any] = [STALE_JOB_ERROR, float(running_ttl_s)]
    ws_clause = ""
    if workspace is not None:
        ws_clause, ws_params = workspace_filter(workspace)
        params.extend(ws_params)

    with conn.cursor() as cur:
        cur.execute(
            f"""
            UPDATE draft_job
            SET status = 'failed',
                error = %s,
                updated_at = now(),
                finished_at = now()
            WHERE status = 'running'
              AND updated_at < now() - (%s * interval '1 second'){ws_clause}
            """,  # noqa: S608 — static parameterized clause
            tuple(params),
        )
        return int(cur.rowcount or 0)


def active_job_for_thesis(
    conn: psycopg.Connection,
    thesis_id: UUID,
    *,
    workspace: WorkspaceScope,
    job_kind: JobKind | None = None,
    running_ttl_s: float | None = None,
) -> DraftJobRecord | None:
    """Return the newest ``running`` job for ``thesis_id`` in ``workspace`` (optionally filtered by ``job_kind`` and ``running_ttl_s``)."""
    clause, w_params = workspace_filter(workspace)
    params: list[Any] = [thesis_id]
    kind_clause = ""
    if job_kind is not None:
        if job_kind not in VALID_JOB_KINDS:
            raise ValueError(f"invalid job_kind: {job_kind!r}")
        kind_clause = " AND job_kind = %s"
        params.append(job_kind)
    ttl_clause = ""
    if running_ttl_s is not None and running_ttl_s > 0:
        ttl_clause = " AND updated_at >= now() - (%s * interval '1 second')"
        params.append(float(running_ttl_s))
    params.extend(w_params)

    with conn.cursor() as cur:
        cur.execute(
            f"""
            SELECT *
            FROM draft_job
            WHERE thesis_id = %s AND status = 'running'{kind_clause}{ttl_clause}{clause}
            ORDER BY created_at DESC
            LIMIT 1
            """,  # noqa: S608 — static parameterized clauses
            tuple(params),
        )
        row = cur.fetchone()
    return _row_to_job(row) if row is not None else None


def latest_completed_job_for_thesis(
    conn: psycopg.Connection,
    thesis_id: UUID,
    *,
    workspace: WorkspaceScope,
    job_kind: JobKind = "discovery",
) -> DraftJobRecord | None:
    """Return the newest completed (``status = 'done'``) job for ``thesis_id`` in ``workspace``."""
    if job_kind not in VALID_JOB_KINDS:
        raise ValueError(f"invalid job_kind: {job_kind!r}")
    clause, w_params = workspace_filter(workspace)
    with conn.cursor() as cur:
        cur.execute(
            f"""
            SELECT *
            FROM draft_job
            WHERE thesis_id = %s
              AND status = 'done'
              AND job_kind = %s{clause}
            ORDER BY finished_at DESC NULLS LAST, created_at DESC
            LIMIT 1
            """,  # noqa: S608 — static parameterized clause
            (thesis_id, job_kind, *w_params),
        )
        row = cur.fetchone()
    return _row_to_job(row) if row is not None else None
