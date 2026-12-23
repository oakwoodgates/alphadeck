"""The background extraction's run artifact: one JSON file per run in ``data/extraction_runs/``.

The backfill CLI, the onboarding extraction step and the nightly extraction leg write it; the Admin
reads the newest run. A file, not a fact: no database, atomic writes, fail-open (a failed write is a
logged ``None``). Its own directory keeps a nightly-pass reader from mistaking it for a pass. The
file name leads with the start instant, so the name sort is the time sort.
"""

from __future__ import annotations

import json
import logging
import os
import re
import secrets
from datetime import datetime
from pathlib import Path
from typing import Any

_log = logging.getLogger("alphadeck.platform_extraction")

# the repo's gitignored data/ == the container's /data (the compose `appdata` volume the backend shares)
EXTRACTION_RUNS_DIR = Path(__file__).resolve().parents[2] / "data" / "extraction_runs"

KIND = "platform_extraction"


def artifact_path(
    base_dir: Path, started_at: datetime, *, run_kind: str | None = None, token: str | None = None
) -> Path:
    """``<YYYYmmddTHHMMSS.ffffff>Z-<run kind>-<token>.json``. The start instant (to the microsecond, no colons:
    legal on Windows too) leads, fixed-width, so the name sort is the time sort; the run kind and a short random
    token (``secrets.token_hex(3)`` unless given) make two runs that start in the same instant two files, never
    one overwriting the other."""
    kind = re.sub(r"[^a-z_]", "", (run_kind or "run").lower()) or "run"
    tag = token if token is not None else secrets.token_hex(3)
    return base_dir / f"{started_at.strftime('%Y%m%dT%H%M%S.%fZ')}-{kind}-{tag}.json"


def write_extraction_run(payload: dict[str, Any], *, base_dir: Path | None = None) -> Path | None:
    """Write one run artifact atomically. Fail-open: returns ``None`` (logged) when the write fails."""
    run_dir = base_dir or EXTRACTION_RUNS_DIR
    try:
        run_dir.mkdir(parents=True, exist_ok=True)
        path = artifact_path(
            run_dir, datetime.fromisoformat(payload["started_at"]), run_kind=payload.get("run_kind")
        )
        tmp = path.with_name(f".{path.name}.tmp")
        tmp.write_text(json.dumps(payload, indent=1, default=str), encoding="utf-8")
        os.replace(tmp, path)
        return path
    except (
        Exception
    ):  # noqa: BLE001 — the record is best-effort; the values it describes are already written
        _log.exception("platform extraction run artifact write failed (fail-open)")
        return None


def latest_extraction_run(
    *, base_dir: Path | None = None, run_kind: str | None = None
) -> dict[str, Any] | None:
    """The newest parseable artifact (of ``run_kind`` when given), or ``None``. Fail-open per file (an unreadable
    one is skipped); no database, no network."""
    run_dir = base_dir or EXTRACTION_RUNS_DIR
    if not run_dir.exists():
        return None
    for p in sorted(run_dir.glob("*.json"), reverse=True):
        try:
            doc = json.loads(p.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001 — skip-unreadable, never a failed read
            continue
        if not isinstance(doc, dict) or doc.get("kind") != KIND:
            continue  # quiet: another job's file, not an extraction run
        if run_kind is None or doc.get("run_kind") == run_kind:
            return doc
    return None


__all__ = [
    "EXTRACTION_RUNS_DIR",
    "KIND",
    "artifact_path",
    "latest_extraction_run",
    "write_extraction_run",
]
