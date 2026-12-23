"""The editions nightly job's run artifact: one JSON file per run in ``data/edition_runs/``.

``editions.nightly`` writes it; the Admin reads the newest applied run. It lives outside
``editions/`` so the Admin can read the file without loading the engine. A file, not a fact, read and
written through ``pipeline.run_files``. Its own
directory keeps a nightly-pass reader from mistaking an editions run for a pass. The keys:
``editions.nightly.NightlyResult.payload``.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from pipeline import run_files
from pipeline.run_files import UnreadFile

# the repo's gitignored data/ == the container's /data (the compose `appdata` volume the backend shares)
EDITION_RUNS_DIR = Path(__file__).resolve().parents[2] / "data" / "edition_runs"

KIND = "editions_nightly"
JOB = "Editions nightly job"  # the names an unsaved run is reported under
JOB_CUT = "Editions cut"
MODE_APPLY = "apply"
MODE_DRY_RUN = "dry_run"


def artifact_path(base_dir: Path, started_at: datetime, *, tenant_id: str | None = None) -> Path:
    # %H%M%S, no colons — legal on Windows too; the started-at instant names the run (the name sort is the
    # time sort)
    stamp = started_at.strftime("%Y%m%dT%H%M%SZ")
    if tenant_id:
        return base_dir / f"{stamp}-{str(tenant_id)[:8]}.json"
    return base_dir / f"{stamp}.json"


def write_edition_run(payload: dict[str, Any], *, base_dir: Path | None = None) -> Path | None:
    """Write one run artifact. ``None`` = it could not be written (``run_files.save``)."""
    run_dir = base_dir or EDITION_RUNS_DIR
    return run_files.save(
        run_dir,
        lambda: artifact_path(
            run_dir,
            datetime.fromisoformat(payload["started_at"]),
            tenant_id=payload.get("tenant_id"),
        ).name,
        payload,
        job=JOB if payload.get("kind") == KIND else JOB_CUT,
        indent=1,
    )


def _in_batch(f: UnreadFile, batch_id: str) -> bool:
    """Is this file of the batch, or newer? ``batch_id`` is the instant the batch started."""
    try:
        return f.is_since(datetime.fromisoformat(batch_id))
    except ValueError:
        return True  # quiet: not ruled out, so the file is still reported


def latest_edition_run(
    *,
    base_dir: Path | None = None,
    mode: str = MODE_APPLY,
    unread: list[UnreadFile] | None = None,
) -> dict[str, Any] | None:
    """The newest readable artifact of ``mode`` (default: an APPLIED run; a dry run is a look, never what
    the Admin reports), or ``None``. A batch (one run, a file per workspace) answers with the file that most needs
    a look. ``unread`` collects the files of that run, or newer, that could not be read. No DB, no network.
    """
    passed_over: list[UnreadFile] = []
    batch_id: str | None = None
    batch_docs: list[dict[str, Any]] = []
    for doc in run_files.newest_first(base_dir or EDITION_RUNS_DIR, passed_over):
        if not (doc.get("kind") == KIND and doc.get("mode") == mode):
            continue  # quiet: a dry run or another job's file, not the run asked for
        if batch_id is None:
            batch_docs.append(doc)
            batch_id = doc.get("batch_id")
            if not batch_id:
                break
        elif doc.get("batch_id") == batch_id:
            batch_docs.append(doc)
        else:
            break
    if unread is not None:
        unread.extend(f for f in passed_over if not batch_id or _in_batch(f, batch_id))
    if not batch_docs:
        return None
    return max(
        batch_docs,
        key=lambda d: (bool(d.get("attention")), d.get("edition") is not None),
    )
