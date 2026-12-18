"""Read saved discovery-run artifacts back for Build Studio's saved-runs list and its load into
Inbox: both formats, Build Studio ``v2`` and the retired Workbench's ``v1``.

Read-only and non-spine: it opens no database connection, returns plain dicts and never imports the
``app`` wire schema. A corrupt artifact is skipped, a missing one is ``None``. A ``run_id`` is
served only when it is an actual entry in the runs dir. The path is ``draft_run_log._DEFAULT_RUNS``,
read at call time."""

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
