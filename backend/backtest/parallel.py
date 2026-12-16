"""Per-thesis parallel replay over one frozen mirror.

Each thesis replays independently in its own process (the work is CPU-bound Python), opening DuckDB
read-only over the shared Parquet mirror. Wall clock is bounded by the largest thesis, since
``assemble_call`` needs every member of a basket. Results are reassembled in the caller's order, so
``--workers N`` produces the same episodes as ``--workers 1``.
"""

from __future__ import annotations

import os
from concurrent.futures import ProcessPoolExecutor
from datetime import date, datetime
from pathlib import Path
from uuid import UUID

import psycopg

from db.session import DEFAULT_TENANT_ID
from domain.config import CallConfig
from replay.harness import ReplayResult, RosterSource, replay_thesis_with_roster
from replay.schema import CallSnapshot

# The worker's payload: everything it needs, all picklable. `spawn` is the start method on Windows, so a
# worker re-imports this module and gets nothing from the parent's memory -- which is also why the mirror
# is passed as a PATH rather than an open connection.
_Job = tuple[str, str, str, str, str, str, str, str]


def _worker(job: _Job) -> tuple[str, list[str], tuple[str, int, int]]:
    """Replay ONE thesis in a fresh process. Returns JSON-ish primitives so nothing depends on the parent
    and the child's imports stay minimal."""
    mirror, thesis_id, start, end, pin, cfg_json, tenant_id, known_at_mode = job

    from db.session import connect
    from replay.pit import connect_mirror
    from repositories import thesis_repo

    cfg = CallConfig.model_validate_json(cfg_json)
    conn = connect()
    con = connect_mirror(mirror)
    try:
        thesis = thesis_repo.get(conn, UUID(thesis_id), workspace=UUID(tenant_id))
        if thesis is None:
            return thesis_id, [], ("no_sessions", 0, 0)
        snaps, source = replay_thesis_with_roster(
            con,
            thesis,
            start=date.fromisoformat(start),
            end=date.fromisoformat(end),
            known_at=datetime.fromisoformat(pin),
            cfg=cfg,
            tenant_id=UUID(tenant_id),
            conn=conn,
            known_at_mode=known_at_mode,
        )
        return (
            thesis_id,
            [s.model_dump_json() for s in snaps],
            (source.source, source.fallback_days, source.total_days),
        )
    finally:
        con.close()
        conn.close()


def replay_all_parallel(
    conn: psycopg.Connection,
    mirror_dir: str | Path,
    *,
    start: date,
    end: date,
    known_at: datetime,
    cfg: CallConfig,
    tenant_id: UUID = DEFAULT_TENANT_ID,
    known_at_mode: str = "pin",
    workers: int = 1,
) -> ReplayResult:
    """The parallel twin of ``replay.harness.replay_all`` — same inputs, byte-identical output.

    ``workers <= 1`` runs the serial harness untouched, so the default path is the code that is already
    proven rather than a one-worker special case of a new one.
    """
    from repositories import thesis_repo

    theses = thesis_repo.list_all(
        conn, workspace=tenant_id
    )  # archived EXCLUDED (the locked default)
    if workers <= 1 or len(theses) <= 1:
        from replay.harness import replay_all
        from replay.pit import connect_mirror

        con = connect_mirror(mirror_dir)
        try:
            return replay_all(
                conn,
                con,
                start=start,
                end=end,
                known_at=known_at,
                cfg=cfg,
                tenant_id=tenant_id,
                known_at_mode=known_at_mode,
            )
        finally:
            con.close()

    mirror = str(Path(mirror_dir))
    cfg_json = cfg.model_dump_json()
    jobs: list[_Job] = [
        (
            mirror,
            str(t.id),
            start.isoformat(),
            end.isoformat(),
            known_at.isoformat(),
            cfg_json,
            str(tenant_id),
            known_at_mode,
        )
        # Biggest basket first: the wall clock is the longest single thesis, so starting it last
        # would leave the other workers idle waiting on it.
        for t in sorted(theses, key=lambda t: len(t.basket), reverse=True)
    ]

    collected: dict[str, tuple[list[str], tuple[str, int, int]]] = {}
    with ProcessPoolExecutor(max_workers=min(workers, len(jobs))) as pool:
        for thesis_id, snaps, source in pool.map(_worker, jobs):
            collected[thesis_id] = (snaps, source)

    # REASSEMBLED IN THE CALLER'S ORDER, never completion order -- a run is an addressable artifact and
    # its episode file must not depend on which worker finished first.
    timelines: dict[UUID, list[CallSnapshot]] = {}
    roster_sources: dict[UUID, RosterSource] = {}
    for t in theses:
        snaps, source = collected.get(str(t.id), ([], ("no_sessions", 0, 0)))
        timelines[t.id] = [CallSnapshot.model_validate_json(s) for s in snaps]
        roster_sources[t.id] = RosterSource(
            source=source[0], fallback_days=source[1], total_days=source[2]
        )
    return ReplayResult(timelines=timelines, roster_sources=roster_sources)


def default_workers() -> int:
    """A sane default when the operator does not say: one per core, capped at 6 — the same `-n 6` the test
    suite settled on, and past that the shared Postgres roster reads become the contended resource rather
    than the CPU."""
    return max(1, min(6, os.cpu_count() or 1))
