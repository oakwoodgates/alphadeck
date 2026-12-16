"""Read saved draft-run artifacts back for the run-loader picker, so a saved run can seed the editor
instead of a fresh draft.

Read-only and non-spine: it seeds editor state only and opens no database connection. Returns plain
dicts and never imports the ``app`` wire schema. A corrupt artifact is skipped, a missing one is
``None``. ``read_run`` serves only a ``run_id`` that is an actual entry in the runs dir. The path is
``draft_run_log._DEFAULT_RUNS``, read at call time."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any
from uuid import UUID

from workbench import draft_run_log

_log = logging.getLogger("alphadeck.workbench")


def _runs_dir(thesis_id: UUID, base_dir: Path | None) -> Path:
    # read the writer's default at call time so a monkeypatch of it (tests) redirects the reader too
    return (base_dir or draft_run_log._DEFAULT_RUNS) / str(thesis_id)


def list_runs(thesis_id: UUID, *, base_dir: Path | None = None) -> list[dict[str, Any]]:
    """List a thesis's saved draft-run artifacts, NEWEST-FIRST. Pure directory read → plain summary dicts
    (``run_id`` = filename stem, plus the cheap label fields already in the payload: ``written_at``,
    ``job_id``, and placement/segment counts). No runs (missing dir) → ``[]``; a corrupt file is skipped.
    """
    d = _runs_dir(thesis_id, base_dir)
    if not d.is_dir():
        return []
    out: list[dict[str, Any]] = []
    # filenames are ``<UTC-timestamp>-<job_id>.json`` → reverse-lexicographic == newest-first
    for f in sorted(d.glob("*.json"), reverse=True):
        try:
            payload = json.loads(f.read_text(encoding="utf-8"))
            if not isinstance(payload, dict) or payload.get("format") == "build_studio_v2":
                continue
            draft = payload.get("draft") or {}
            out.append(
                {
                    "run_id": f.stem,
                    "written_at": payload.get("written_at"),
                    "job_id": payload.get("job_id"),
                    "placement_count": len(draft.get("placements") or []),
                    "segment_count": len(draft.get("segments") or []),
                }
            )
        except Exception:  # noqa: BLE001 — a corrupt/partial artifact is skipped, never fatal
            _log.warning("skipping unreadable draft-run artifact %s", f, exc_info=True)
    return out


def read_run(
    thesis_id: UUID, run_id: str, *, base_dir: Path | None = None
) -> dict[str, Any] | None:
    """Return one saved run's INNER DRAFT object (``payload['draft']``) as a plain dict for the router to
    validate into ``ChainDraftOut``. TRAVERSAL-SAFE: ``run_id`` must be an actual ``<run_id>.json`` entry in
    the runs dir (membership guard — a ``../`` id can't match), else ``None`` → the endpoint 404s. ``None``
    also for a missing dir / absent ``draft`` key / Build Studio v2 artifact."""
    d = _runs_dir(thesis_id, base_dir)
    if not d.is_dir():
        return None
    allowed = {f.stem for f in d.glob("*.json")}  # only real entries — defeats path traversal
    if run_id not in allowed:
        return None
    try:
        payload = json.loads((d / f"{run_id}.json").read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        _log.warning("unreadable draft-run artifact %s/%s", thesis_id, run_id, exc_info=True)
        return None
    if not isinstance(payload, dict) or payload.get("format") == "build_studio_v2":
        return None
    return payload.get("draft")


def list_build_runs(thesis_id: UUID, *, base_dir: Path | None = None) -> list[dict[str, Any]]:
    """List BOTH Build Studio ``v2`` and legacy Workbench ``v1`` artifacts for ``thesis_id``, newest-first.

    Fail-open on corrupt or unrecognized JSON files. Each summary carries:
    ``run_id``, ``written_at``, ``job_id``, ``format`` (``"v2"`` | ``"v1"``),
    ``candidate_count``, ``term_count``, and ``scope_segment``.
    """
    d = _runs_dir(thesis_id, base_dir)
    if not d.is_dir():
        return []
    out: list[dict[str, Any]] = []
    for f in sorted(d.glob("*.json"), reverse=True):
        try:
            payload = json.loads(f.read_text(encoding="utf-8"))
            if not isinstance(payload, dict):
                continue
            if payload.get("format") == "build_studio_v2":
                candidates = payload.get("candidates")
                out.append(
                    {
                        "run_id": f.stem,
                        "written_at": payload.get("written_at"),
                        "job_id": payload.get("job_id"),
                        "format": "v2",
                        "candidate_count": len(candidates) if isinstance(candidates, list) else 0,
                        "term_count": len(payload.get("term_set") or []),
                        "scope_segment": payload.get("scope_segment"),
                    }
                )
            elif isinstance(payload.get("draft"), dict) and isinstance(
                payload["draft"].get("placements"), list
            ):
                out.append(
                    {
                        "run_id": f.stem,
                        "written_at": payload.get("written_at"),
                        "job_id": payload.get("job_id"),
                        "format": "v1",
                        "candidate_count": len(payload["draft"]["placements"]),
                        "term_count": len(payload.get("term_set") or []),
                        "scope_segment": None,
                    }
                )
        except Exception:  # noqa: BLE001 — fail-open on corrupt artifact
            _log.warning("skipping unreadable build-run artifact %s", f, exc_info=True)
    return out


def read_build_run(
    thesis_id: UUID, run_id: str, *, base_dir: Path | None = None
) -> dict[str, Any] | None:
    """Return the full parsed JSON payload for a Build Studio ``v2`` or legacy ``v1`` run, traversal-safe.

    Normalizes ``"format"`` to ``"v2"`` or ``"v1"``. Returns ``None`` if missing, invalid, or traversal.
    """
    d = _runs_dir(thesis_id, base_dir)
    if not d.is_dir():
        return None
    allowed = {f.stem for f in d.glob("*.json")}
    if run_id not in allowed:
        return None
    try:
        payload = json.loads((d / f"{run_id}.json").read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        _log.warning("unreadable build-run artifact %s/%s", thesis_id, run_id, exc_info=True)
        return None
    if not isinstance(payload, dict):
        return None
    if payload.get("format") == "build_studio_v2":
        return {**payload, "format": "v2"}
    if isinstance(payload.get("draft"), dict) and isinstance(
        payload["draft"].get("placements"), list
    ):
        return {**payload, "format": "v1"}
    return None
