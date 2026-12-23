"""The background extraction's run artifact: one JSON file per run in ``data/extraction_runs/``.

The backfill CLI, the onboarding extraction step and the nightly extraction leg write it; the Admin
reads the newest run. A file, not a fact: no database, atomic writes, fail-open (a failed write is a
logged ``None``). Its own directory keeps a nightly-pass reader from mistaking it for a pass. The
file name leads with the start instant, so the name sort is the time sort.
"""

from __future__ import annotations

import re
import secrets
from datetime import datetime
from pathlib import Path
from typing import Any

from pipeline import run_files
from pipeline.run_files import UnreadFile

# the repo's gitignored data/ == the container's /data (the compose `appdata` volume the backend shares)
EXTRACTION_RUNS_DIR = Path(__file__).resolve().parents[2] / "data" / "extraction_runs"

KIND = "platform_extraction"
JOB = "Share-count and cash extraction"  # the name an unsaved run is reported under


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
    """Write one run artifact. ``None`` = it could not be written (``run_files.save``)."""
    run_dir = base_dir or EXTRACTION_RUNS_DIR
    return run_files.save(
        run_dir,
        lambda: artifact_path(
            run_dir, datetime.fromisoformat(payload["started_at"]), run_kind=payload.get("run_kind")
        ).name,
        payload,
        job=JOB,
        indent=1,
    )


def latest_extraction_run(
    *,
    base_dir: Path | None = None,
    run_kind: str | None = None,
    unread: list[UnreadFile] | None = None,
) -> dict[str, Any] | None:
    """The newest readable artifact (of ``run_kind`` when given), or ``None``. ``unread`` collects the newer files
    that could not be read. No database, no network."""
    for doc in run_files.newest_first(base_dir or EXTRACTION_RUNS_DIR, unread):
        if doc.get("kind") != KIND:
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
