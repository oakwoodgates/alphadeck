"""Reader for the cron steps' status files, one ``<step>.json`` per step in ``data/cron_steps``.

They are files, not rows, so a step that failed because Postgres was down can still report. Reads
are fail-open: a missing directory is empty and a bad file is named in the caller's ``unread``. ``failing`` keeps nonzero
exits that are not one of the step's ``REFUSAL_CODES``; ``refused`` keeps those. ``stale`` uses
display thresholds per cadence, not alarms. ``now`` is the caller's: this module reads no clock.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from pipeline.run_files import UnreadFile, names

_DEFAULT_STEPS_DIR = Path(__file__).resolve().parents[2] / "data" / "cron_steps"

# The exit codes the cron script itself treats as a refusal, not a failure (its own ``case`` line logs them as
# REFUSED and goes on, or its loop retries them). Only codes the script already handles that way:
#   editions_nightly 75: ``75) echo "daily-cron: editions nightly REFUSED ..."`` in ``editions_nightly``
#   master_refresh 75: ``75) echo "master-refresh: REFUSED ..."``; the loop retries only on 75
#   term_mentions 75: ``75) echo "term-mentions: REFUSED or STOPPED ..."``; the loop retries only on 75
#   vendor_share_check 75: ``75) echo "vendor-share-check: refused or stopped for the nightly window ..."``
#   share_audit 75: ``75) echo "share-audit: REFUSED for night ... (a pass holds the call-of-record lock) ..."``
# vendor_share_check's exit 1 is NOT here: the script says it is "three vendor reads failed in a row, or the run
# itself did", so a crash exits 1 too and must stay visible as a failure.
REFUSAL_CODES: dict[str, frozenset[int]] = {
    "editions_nightly": frozenset({75}),
    "master_refresh": frozenset({75}),
    "term_mentions": frozenset({75}),
    "vendor_share_check": frozenset({75}),
    "share_audit": frozenset({75}),
}

# Every step name the script writes, and its cadence class, read from ``scripts/daily_cron.sh`` (a test pins
# this set equal to the names ``note_step`` is called with, so a new step cannot be added without a cadence):
#   nightly: backup (``snapshot "${target}" "nightly"``), editions_nightly, signin_prune (``prune_expired``),
#     change_log_prune (``prune_change_log``), warm_dashboards and share_audit (``share_audit``, the share-count
#     audit, last), all in the nightly wake block after the pass; warm_dashboards also runs after a weekly job,
#     which only makes it fresher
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
    "share_audit": "nightly",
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
        return None  # quiet: the step then shows as stale, or ``read_steps`` names its file
    if at.tzinfo is None:
        return at.replace(tzinfo=timezone.utc)
    return at.astimezone(timezone.utc)


def _read_one(path: Path) -> StepStatus | None:
    """One status file, or ``None`` for anything that is not a well-formed one. Never raises."""
    try:
        if path.stat().st_size > _MAX_BYTES:
            return None
        doc = json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 — any unreadable file (a RecursionError from a nested one too)
        return None  # quiet: ``read_steps`` names the file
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


def read_steps(
    dir: Path | str | None = None, unread: list[str] | None = None  # noqa: A002 — the caller's word
) -> list[StepStatus]:
    """Every readable step status in ``dir`` (default ``data/cron_steps``), sorted by step name. Never raises.
    ``unread`` collects the step of each file that could not be read, and the folder's name when it could not be
    opened. A step that never goes stale is named there too when its time did not parse: nothing else would say so.
    """
    base = Path(dir) if dir is not None else _DEFAULT_STEPS_DIR
    unread = [] if unread is None else unread
    folder: list[UnreadFile] = []
    out: list[StepStatus] = []
    for name in names(base, folder):
        st = _read_one(base / name)
        if st is None:
            unread.append(name.removesuffix(".json"))
            continue
        if (
            st.at is None
            and st.state != "off"
            and CADENCE.get(st.step) in (None, "on_failure", "boot")
        ):
            unread.append(st.step)
        out.append(st)
    unread.extend(f.name for f in folder)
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
            continue  # quiet: Admin's facts list says the job is off
        limit = _limit(CADENCE.get(s.step), onboard_every_s)
        if limit is None:
            continue  # quiet: it runs only at boot or on a failure, so its age says nothing
        if s.at is None or now - s.at > limit:
            out.append(s)
    return out


# --- what the Admin Issues tab shows as open (pure) -------------------------------------------------------------

BACKUP_STEPS = ("backup", "backup_boot")
FAILED_ALERT_DAYS = 7  # how long a failure page that was not delivered stays on the recent list
# why, by exit code: ``notify.page``'s own (a test pins them), then the shell's ``timeout``
PAGE_EXITS: dict[int, str] = {
    1: "it failed before it reached Slack",
    3: "Slack refused it",
    4: "Slack could not be reached",
    124: "it timed out",
    137: "it timed out",
}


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
    """The ``failure_page`` run when it did not exit 0 and ended within ``days`` of ``now``; else ``None``.
    The shell keeps a failed one on file over a later page that went, so it is the newest undelivered page.
    """
    page = _by_step(steps).get("failure_page")
    if page is None or page.rc == 0 or page.at is None:
        return None
    return page if now - page.at <= timedelta(days=days) else None
