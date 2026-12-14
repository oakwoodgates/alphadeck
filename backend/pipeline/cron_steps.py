"""The scheduled jobs' STATUS FILES: the reader for the steward's issue log (docs/OPERATIONS.md, "Issue log").

The cron sidecar (``scripts/daily_cron.sh``, ``note_step``) rewrites one ``<step>.json`` per scheduled step after
every run of it, success included::

    {"step": "signin_prune", "rc": 0, "at": "2026-12-14T03:41:07Z", "seconds": 2, "state": "ran"}

in ``data/cron_steps``, beside the nightly's run artifacts (``data/cron_runs``). They are files, not database rows,
on purpose: a step that failed because Postgres was down could not report into Postgres, and a killed process
writes nothing itself (the shell that ran it does).

``read_steps`` is pure file reads and FAIL-OPEN: a missing directory is an empty list, and a malformed,
half-written or unreadable file is skipped, never raised. A temp file in flight (``.<step>.XXXXXX``) is never
read. ``failing`` keeps the steps whose last exit was not 0 and is not one of the step's ``REFUSAL_CODES``
(124 / 137: the step's ``timeout`` stopped it); ``refused`` keeps the ones that ended on a refusal code, for a
quiet line. ``state`` is ``ran``, or ``off`` when a kill switch skipped the step (written with rc 0).

``stale(steps, now)`` keeps the steps whose file is older than their cadence allows (``CADENCE``,
``STALE_AFTER``). These are DISPLAY thresholds for the Admin page, not alarms: a pure reader cannot know the
market calendar, so a nightly step gets a plain 5 days (a Thursday-night to Monday-night closure is exactly 4), a
weekly one 9 days, the onboarding interval three intervals (at least 2 hours); a failure page and the boot's gated
backup are never stale (their age means nothing), and neither is a step that is ``off``. ``now`` is the caller's:
this module reads no clock.

What the Admin Issues tab (``app/routers/admin_issues.py``) shows as open, also pure: ``open_failures`` (a failed
``backup_boot`` is superseded by a later good ``backup``, and ``failure_page`` is never open: ``failed_alert``
shows a failed one for ``FAILED_ALERT_DAYS``), ``newest_good_backup`` and ``backup_missing``.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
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

# Every step name the script writes, and its cadence class, read from ``scripts/daily_cron.sh`` (a test pins
# this set equal to the names ``note_step`` is called with, so a new step cannot be added without a cadence):
#   nightly: backup (``snapshot "${target}" "nightly"``), editions_nightly, signin_prune (``prune_expired``),
#     change_log_prune (``prune_change_log``) and warm_dashboards, all in the nightly wake block after the pass;
#     warm_dashboards also runs after a weekly job, which only makes it fresher
#   interval: onboarding (``onboard_loop``: ``wait_until "$(( $(date +%s) + ONBOARD_EVERY_S ))"``, default
#     ``ONBOARD_EVERY_S`` 1800)
#   weekly: master_refresh, term_mentions, vendor_share_check (each loop waits on ``next_weekly_epoch``)
#   on_failure: failure_page (``page`` runs only when something failed)
#   boot: backup_boot (``snapshot "${_boot_target}" "boot" gated``, once per container start)
CADENCE: dict[str, str] = {
    "backup": "nightly",
    "editions_nightly": "nightly",
    "signin_prune": "nightly",
    "change_log_prune": "nightly",
    "warm_dashboards": "nightly",
    "onboarding": "interval",
    "master_refresh": "weekly",
    "term_mentions": "weekly",
    "vendor_share_check": "weekly",
    "failure_page": "on_failure",
    "backup_boot": "boot",
}

# The display thresholds per cadence class (None = never stale). ``interval`` is computed from the interval.
STALE_AFTER: dict[str, timedelta | None] = {
    "nightly": timedelta(days=5),
    "weekly": timedelta(days=9),
    "on_failure": None,
    "boot": None,
}
ONBOARD_EVERY_S_DEFAULT = 1800  # the script's ``ONBOARD_EVERY_S`` default
INTERVAL_FLOOR = timedelta(hours=2)

_STEP_NAME = re.compile(r"[a-z][a-z0-9_]*")
_MAX_BYTES = 4096  # one status line is under 120 bytes; anything larger is not ours


@dataclass(frozen=True)
class StepStatus:
    """One step's last run as the cron sidecar saw it: its exit status, when it ended (UTC; ``None`` when the
    file's time did not parse) and how long it took in whole seconds. ``state`` is ``ran`` or ``off`` (a kill
    switch skipped it)."""

    step: str
    rc: int
    at: datetime | None
    seconds: int
    state: str = "ran"


def _parse_at(raw: object) -> datetime | None:
    """An aware UTC datetime, or ``None``. A value with no zone is read as UTC (the script writes UTC)."""
    if not isinstance(raw, str) or not raw:
        return None
    try:
        at = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if at.tzinfo is None:
        return at.replace(tzinfo=timezone.utc)
    return at.astimezone(timezone.utc)


def _read_one(path: Path) -> StepStatus | None:
    """One status file, or ``None`` for anything that is not a well-formed one. Never raises."""
    try:
        if path.stat().st_size > _MAX_BYTES:
            return None
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (
        Exception
    ):  # noqa: BLE001 — any unreadable file (a RecursionError from a nested one too) is skipped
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
    state = doc.get("state", "ran")
    if state not in ("ran", "off"):
        state = "ran"
    return StepStatus(step=step, rc=rc, at=_parse_at(doc.get("at")), seconds=seconds, state=state)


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


def _limit(cadence: str | None, onboard_every_s: int) -> timedelta | None:
    if cadence == "interval":
        return max(3 * timedelta(seconds=max(0, onboard_every_s)), INTERVAL_FLOOR)
    if cadence is None:
        return None
    return STALE_AFTER.get(cadence)


def stale(
    steps: list[StepStatus], now: datetime, *, onboard_every_s: int = ONBOARD_EVERY_S_DEFAULT
) -> list[StepStatus]:
    """The steps whose file is older than their cadence allows (DISPLAY thresholds, not alarms; see the module).
    Never stale: an ``off`` step, a step with no cadence class (``on_failure``, ``boot``, an unknown name). A file
    whose time did not parse counts as stale (its age cannot be shown). ``now`` must be aware."""
    out: list[StepStatus] = []
    for s in steps:
        if s.state == "off":
            continue
        limit = _limit(CADENCE.get(s.step), onboard_every_s)
        if limit is None:
            continue
        if s.at is None or now - s.at > limit:
            out.append(s)
    return out


# --- what the Admin Issues tab shows as open (pure) -------------------------------------------------------------

BACKUP_STEPS = ("backup", "backup_boot")
FAILED_ALERT_DAYS = 7  # how long a failure page that was not delivered stays on the recent list


def _by_step(steps: list[StepStatus]) -> dict[str, StepStatus]:
    return {s.step: s for s in steps}


def _good(s: StepStatus | None) -> bool:
    """A run that ended 0 (not a kill switch's ``off`` line) at a readable time."""
    return s is not None and s.state == "ran" and s.rc == 0 and s.at is not None


def superseded(steps: list[StepStatus]) -> set[str]:
    """The steps whose failure a later run made moot: a failed ``backup_boot`` once a later nightly ``backup``
    ended 0 (the boot's gated dump exists only to cover a missed nightly one)."""
    by = _by_step(steps)
    boot, nightly = by.get("backup_boot"), by.get("backup")
    out: set[str] = set()
    if boot is not None and _good(nightly) and (boot.at is None or nightly.at > boot.at):  # type: ignore[union-attr]
        out.add("backup_boot")
    return out


def open_failures(steps: list[StepStatus]) -> list[StepStatus]:
    """``failing`` less what is never open: a superseded failure and ``failure_page`` (a failed alert is a past
    event, ``failed_alert``)."""
    moot = superseded(steps) | {"failure_page"}
    return [s for s in failing(steps) if s.step not in moot]


def failed_alert(
    steps: list[StepStatus], now: datetime, *, days: int = FAILED_ALERT_DAYS
) -> StepStatus | None:
    """The ``failure_page`` run when it did not exit 0 and ended within ``days`` of ``now``; else ``None``."""
    page = _by_step(steps).get("failure_page")
    if page is None or page.rc == 0 or page.at is None:
        return None
    return page if now - page.at <= timedelta(days=days) else None


def newest_good_backup(steps: list[StepStatus]) -> StepStatus | None:
    """The newer of the last ``backup`` and the last ``backup_boot`` that ended 0, or ``None``."""
    good = [s for s in steps if s.step in BACKUP_STEPS and _good(s)]
    return max(good, key=lambda s: s.at) if good else None  # type: ignore[arg-type, return-value]


def backup_missing(steps: list[StepStatus], now: datetime) -> bool:
    """True when the cron has written a backup status and neither backup step ended 0 inside the nightly limit:
    both failing or stale (the boot's backup has no cadence of its own, so its age is judged on the nightly limit
    here). No backup file at all says nothing: a stack without the cron has none."""
    if not any(s.step in BACKUP_STEPS for s in steps):
        return False
    good = newest_good_backup(steps)
    limit = STALE_AFTER["nightly"]
    return good is None or limit is None or now - good.at > limit  # type: ignore[operator]
