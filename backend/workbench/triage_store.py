"""The TRIAGE-stage prune session: one mutable JSON blob per thesis, the operator's resumable
working state.

The editor autosaves its whole working state here and rehydrates from it. It takes no database
connection, so it cannot write the spine; ``state`` is opaque. One ``latest.json`` per thesis,
overwritten on every save. Fail-loud: an I/O error propagates, so a failed save is visible. The path
is built from the thesis UUID and a fixed filename only."""

from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

# Sessions live under the repo's gitignored data/ (== the container's volume-mounted /data), a SEPARATE,
# explicitly-MUTABLE store from data/draft_runs/. Tests pass an explicit base_dir (unit) or monkeypatch this
# constant (the app-suite conftest redirect), exactly as the draft-run home does.
_DEFAULT_TRIAGE = Path(__file__).resolve().parents[2] / "data" / "triage_sessions"

_FILENAME = "latest.json"
# Serializes the final rename in-process so concurrent writers don't hit Windows MoveFileExW PermissionError.
_replace_lock = threading.Lock()


def _session_path(thesis_id: UUID, base_dir: Path | None) -> Path:
    """``<base>/<thesis_id>/latest.json``. ``thesis_id`` is a UUID (no separators possible) and the filename is
    a fixed literal, so the path is traversal-safe by construction."""
    return (base_dir or _DEFAULT_TRIAGE) / str(thesis_id) / _FILENAME


def write_session(
    thesis_id: UUID, schema_version: int, state: dict[str, Any], *, base_dir: Path | None = None
) -> dict[str, Any]:
    """Overwrite this thesis's session with ``state`` (opaque); return the stored envelope with a
    server-stamped ``updated_at``. An I/O fault propagates. The write goes to a temp file, then
    replaces ``latest.json``, so a crash never leaves a truncated session."""
    envelope: dict[str, Any] = {
        "thesis_id": str(thesis_id),
        "schema_version": schema_version,
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "state": state,
    }
    path = _session_path(thesis_id, base_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        tmp.write_text(json.dumps(envelope), encoding="utf-8")
        with _replace_lock:
            tmp.replace(path)  # atomic on the same filesystem — no half-written latest.json
    except BaseException:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return envelope


def read_session(thesis_id: UUID, *, base_dir: Path | None = None) -> dict[str, Any] | None:
    """This thesis's stored session envelope, or ``None`` if none exists. ``None`` means GENUINELY-ABSENT — the
    caller must not confuse it with a load error (the route returns ``session: null`` for absent and a 5xx for a
    read fault, so the FE distinguishes "no session yet" from "load failed")."""
    path = _session_path(thesis_id, base_dir)
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def delete_session(thesis_id: UUID, *, base_dir: Path | None = None) -> bool:
    """Remove this thesis's session (the operator's explicit "start over"); return whether a file was removed.
    Idempotent — deleting an absent session is a no-op that returns ``False``."""
    path = _session_path(thesis_id, base_dir)
    if not path.exists():
        return False
    path.unlink()
    return True
