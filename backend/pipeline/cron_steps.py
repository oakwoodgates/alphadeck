"""The scheduled jobs' STATUS FILES: the reader for the steward's issue log (docs/OPERATIONS.md, "Issue log").

The cron sidecar (``scripts/daily_cron.sh``, ``note_step``) rewrites one ``<step>.json`` per scheduled step after
every run of it, success included::

    {"step": "signin_prune", "rc": 0, "at": "2026-12-14T03:41:07Z", "seconds": 2}

in ``data/cron_steps``, beside the nightly's run artifacts (``data/cron_runs``). They are files, not database rows,
on purpose: a step that failed because Postgres was down could not report into Postgres, and a killed process
writes nothing itself (the shell that ran it does).

``read_steps`` is pure file reads and FAIL-OPEN: a missing directory is an empty list, and a malformed,
half-written or unreadable file is skipped, never raised. A temp file in flight (``.<step>.XXXXXX``) is never
read. ``failing`` keeps the steps whose last exit was not 0 (124 / 137: the step's ``timeout`` stopped it; some
steps have expected non-zero outcomes, such as 75 for a run refused by the nightly window, which the reader
shows as they are). Nothing here is wired into a route yet: the Admin page that shows them is not built.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

_DEFAULT_STEPS_DIR = Path(__file__).resolve().parents[2] / "data" / "cron_steps"

_STEP_NAME = re.compile(r"[a-z][a-z0-9_]*")
_MAX_BYTES = 4096  # one status line is under 120 bytes; anything larger is not ours


@dataclass(frozen=True)
class StepStatus:
    """One step's last run as the cron sidecar saw it: its exit status, when it ended (UTC; ``None`` when the
    file's time did not parse) and how long it took in whole seconds."""

    step: str
    rc: int
    at: datetime | None
    seconds: int


def _parse_at(raw: object) -> datetime | None:
    if not isinstance(raw, str) or not raw:
        return None
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None


def _read_one(path: Path) -> StepStatus | None:
    """One status file, or ``None`` for anything that is not a well-formed one. Never raises."""
    try:
        if path.stat().st_size > _MAX_BYTES:
            return None
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(doc, dict):
        return None
    step, rc, seconds = doc.get("step"), doc.get("rc"), doc.get("seconds", 0)
    if not isinstance(step, str) or not _STEP_NAME.fullmatch(step) or step != path.stem:
        return None
    if isinstance(rc, bool) or not isinstance(rc, int):
        return None
    if isinstance(seconds, bool) or not isinstance(seconds, int) or seconds < 0:
        seconds = 0
    return StepStatus(step=step, rc=rc, at=_parse_at(doc.get("at")), seconds=seconds)


def read_steps(dir: Path | str | None = None) -> list[StepStatus]:  # noqa: A002 — the caller's word
    """Every readable step status in ``dir`` (default ``data/cron_steps``), sorted by step name. Never raises."""
    base = Path(dir) if dir is not None else _DEFAULT_STEPS_DIR
    try:
        paths = sorted(p for p in base.glob("*.json") if not p.name.startswith("."))
    except OSError:
        return []
    out: list[StepStatus] = []
    for p in paths:
        st = _read_one(p)
        if st is not None:
            out.append(st)
    return out


def failing(steps: list[StepStatus]) -> list[StepStatus]:
    """The steps whose last run did not exit 0."""
    return [s for s in steps if s.rc != 0]
