"""The scheduled jobs' STATUS FILES: the reader for the steward's issue log (docs/OPERATIONS.md, "Issue log").

The cron sidecar (``scripts/daily_cron.sh``, ``note_step``) rewrites one ``<step>.json`` per scheduled step after
every run of it, success included::

    {"step": "signin_prune", "rc": 0, "at": "2026-12-14T03:41:07Z", "seconds": 2}

in ``data/cron_steps``, beside the nightly's run artifacts (``data/cron_runs``). They are files, not database rows,
on purpose: a step that failed because Postgres was down could not report into Postgres, and a killed process
writes nothing itself (the shell that ran it does).

``read_steps`` is pure file reads and FAIL-OPEN: a missing directory is an empty list, and a malformed,
half-written or unreadable file is skipped, never raised. A temp file in flight (``.<step>.XXXXXX``) is never
read. ``failing`` keeps the steps whose last exit was not 0 and is not one of the step's ``REFUSAL_CODES``
(124 / 137: the step's ``timeout`` stopped it); ``refused`` keeps the ones that ended on a refusal code, for a
quiet line. Nothing here is wired into a route yet: the Admin page that shows them is not built.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

_DEFAULT_STEPS_DIR = Path(__file__).resolve().parents[2] / "data" / "cron_steps"

# The exit codes the cron script itself treats as a refusal, not a failure (its own ``case`` line logs them as
# REFUSED and goes on, or its loop retries them). Only codes the script already handles that way:
#   editions_nightly 75: ``75) echo "daily-cron: editions nightly REFUSED ..."`` in ``editions_nightly``
#   master_refresh 75: ``75) echo "master-refresh: REFUSED ..."``; the loop retries only on 75
#   term_mentions 75: ``75) echo "term-mentions: REFUSED or STOPPED ..."``; the loop retries only on 75
#   vendor_share_check 75: ``75) echo "vendor-share-check: refused or stopped for the nightly window ..."``
# vendor_share_check's exit 1 is NOT here: the script says it is "three vendor reads failed in a row, or the run
# itself did", so a crash exits 1 too and must stay visible as a failure.
REFUSAL_CODES: dict[str, frozenset[int]] = {
    "editions_nightly": frozenset({75}),
    "master_refresh": frozenset({75}),
    "term_mentions": frozenset({75}),
    "vendor_share_check": frozenset({75}),
}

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


def _is_refusal(s: StepStatus) -> bool:
    return s.rc in REFUSAL_CODES.get(s.step, frozenset())


def failing(steps: list[StepStatus]) -> list[StepStatus]:
    """The steps whose last run did not exit 0 and did not end on one of the step's refusal codes."""
    return [s for s in steps if s.rc != 0 and not _is_refusal(s)]


def refused(steps: list[StepStatus]) -> list[StepStatus]:
    """The steps whose last run ended on a refusal code (``REFUSAL_CODES``): shown quietly, never as a failure."""
    return [s for s in steps if _is_refusal(s)]
