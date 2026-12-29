"""The cron sidecar's guards, run for real under ``sh`` with stubs (nightly-pass audit, 2026-12).

``scripts/daily_cron.sh`` runs whole, with ``CRON_EXIT_AFTER_BOOT=1`` (its test seam: the boot block, then exit),
a stub ``python`` first on PATH and tiny waits. The stub answers ``pipeline.schedule is-session`` as plain
Mon-Fri (no test date here is a holiday), passes the DB probe, logs every ``pipeline.daily``, ``notify.page`` and
``pipeline.backup`` call to a file, and exits each ``pipeline.daily`` call with the next scripted code; a scripted
call can also write a run artifact into the cron runs directory, as a real recording pass does. A stub ``curl``
logs the heartbeat. Nothing here touches a database.

RUN_AT is set twelve hours away from the wall clock, so the boot never crosses it while a test runs (the
crossed-RUN_AT catch-up stays empty and the heartbeat's "last expected night" is the boot target).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
from datetime import datetime
from pathlib import Path

import pytest

from pipeline import cron_run_log, cron_steps
from tests.shell_support import needs_sh, path_with, sh_path

BACKEND = Path(__file__).resolve().parents[2]
SCRIPT_PATH = BACKEND / "scripts" / "daily_cron.sh"
SCRIPT = SCRIPT_PATH.read_text(encoding="utf-8")

_STUB_PYTHON = r"""#!/bin/sh
case "$1 $2" in
  "-m pipeline.schedule")
    [ "$(date -d "$4" +%u)" -le 5 ] && exit 0
    exit 1
    ;;
  "-m pipeline.daily")
    shift 2
    n=$(cat "$STUB_DIR/daily_n" 2>/dev/null || echo 0)
    n=$((n + 1))
    echo "$n" > "$STUB_DIR/daily_n"
    echo "daily $* | CRON_AT=${ALPHADECK_CRON_AT:-unset}" >> "$STUB_DIR/log"
    line=$(sed -n "${n}p" "$STUB_DIR/daily_plan")
    rc=${line%% *}
    case "$line" in
      *" write") : > "$CRON_RUNS_DIR/20990101T0000$(printf '%02d' "$n")Z.json" ;;
    esac
    exit "${rc:-0}"
    ;;
  "-m notify.page")
    shift 2
    echo "page $*" >> "$STUB_DIR/log"
    [ -f "$STUB_DIR/page_rc" ] && exit "$(cat "$STUB_DIR/page_rc")"
    ;;
  "-m pipeline.backup")
    shift 2
    echo "backup $*" >> "$STUB_DIR/log"
    exit "$(cat "$STUB_DIR/backup_rc" 2>/dev/null || echo 0)"
    ;;
  "-c "*) ;;
  *)
    echo "other $*" >> "$STUB_DIR/log"
    ;;
esac
exit 0
"""

_STUB_CURL = '#!/bin/sh\necho "curl" >> "$STUB_DIR/log"\nexit 0\n'


def _far_run_at() -> str:
    """A RUN_AT twelve hours from now (local wall clock, the shell's TZ when none is set)."""
    return f"{(datetime.now().hour + 12) % 24:02d}:00"


def _stub_dir(tmp_path: Path, plan: list[str]) -> Path:
    d = tmp_path / "stub"
    d.mkdir()
    for name, body in (("python", _STUB_PYTHON), ("curl", _STUB_CURL)):
        (d / name).write_text(body, encoding="utf-8", newline="\n")
        (d / name).chmod(0o755)
    (d / "daily_plan").write_text("".join(f"{p}\n" for p in plan), encoding="utf-8", newline="\n")
    return d


def _env(tmp_path: Path, stub: Path, **extra: str) -> tuple[dict, Path]:
    runs = tmp_path / "cron_runs"
    runs.mkdir(exist_ok=True)
    env = {
        **os.environ,
        "PATH": path_with(stub),
        "STUB_DIR": stub.as_posix(),
        "CRON_RUNS_DIR": runs.as_posix(),
        "CRON_EXIT_AFTER_BOOT": "1",
        "RUN_AT": _far_run_at(),
        "SLICE_S": "1",
        "RETRY_DELAY_S": "1",
        "DB_WAIT_S": "1",
        "DB_POLL_S": "1",
        "RUN_TIMEOUT_S": "60",
        "HEARTBEAT_URL": "http://heartbeat.invalid/ping",
        "HEARTBEAT_BACKUP_URL": "",
        "ONBOARD_EVERY_S": "0",
        "MASTER_REFRESH": "0",
        "TERM_MENTIONS": "0",
        "VENDOR_SHARE_CHECK": "0",
    }
    env.pop("ALPHADECK_CRON_AT", None)
    env.update(extra)
    return env, runs


def _boot(
    tmp_path: Path, plan: list[str], **extra: str
) -> tuple[subprocess.CompletedProcess, list]:
    stub = _stub_dir(tmp_path, plan)
    env, _ = _env(tmp_path, stub, **extra)
    r = subprocess.run(
        [sh_path(), SCRIPT_PATH.as_posix()],
        capture_output=True,
        text=True,
        timeout=240,
        env=env,
        cwd=BACKEND,
    )
    log = (stub / "log").read_text(encoding="utf-8").splitlines() if (stub / "log").exists() else []
    return r, log


def _daily(log: list[str]) -> list[str]:
    return [ln.split(" | ")[0].removeprefix("daily ") for ln in log if ln.startswith("daily ")]


def _function(name: str) -> str:
    m = re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", SCRIPT, flags=re.S | re.M)
    assert m, name
    return m.group(0)


# --- RUN_AT is validated before the boot block ------------------------------------------------------------


@needs_sh
@pytest.mark.parametrize("bad", ["25:99", "24:00", "9:05", "22:30x", "noon", "22:60"])
def test_an_invalid_RUN_AT_falls_back_to_2230_pages_once_and_still_runs_the_boot(tmp_path, bad):
    r, log = _boot(tmp_path, ["0"], RUN_AT=bad)
    out = r.stdout + r.stderr
    assert r.returncode == 0, out  # never a crash loop
    assert (
        f"RUN_AT '{bad}' is NOT a valid HH:MM" in r.stdout and "FALLING BACK to 22:30" in r.stdout
    )
    pages = [ln for ln in log if ln.startswith("page ")]
    assert len(pages) == 1 and f"RUN_AT '{bad}' is not a valid HH:MM" in pages[0], log
    assert "scheduled for 22:30" in r.stdout
    # the boot pass ran with a real as-of, and the child saw the same wall time as the shell
    (daily_line,) = [ln for ln in log if ln.startswith("daily ")]
    assert re.search(r"--asof \d{4}-\d{2}-\d{2} \| CRON_AT=22:30$", daily_line), daily_line


@needs_sh
@pytest.mark.parametrize("good", ["00:00", "09:05", "23:59"])
def test_a_valid_RUN_AT_is_kept_and_never_paged(tmp_path, good):
    r, log = _boot(tmp_path, ["0"], RUN_AT=good)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "NOT a valid HH:MM" not in r.stdout
    assert f"scheduled for {good}" in r.stdout
    assert not [ln for ln in log if ln.startswith("page ")], log


@needs_sh
def test_the_loop_never_fires_a_pass_when_date_cannot_compute_the_next_run(tmp_path):
    """``date`` itself failing (a stub that refuses ``today`` / ``tomorrow``): the loop logs, waits one slice
    and tries again; it never calls ``pipeline.daily`` with an empty as-of."""
    stub = _stub_dir(tmp_path, ["0"])
    real_date = Path(
        subprocess.run(
            [sh_path(), "-c", "command -v date"],
            capture_output=True,
            text=True,
            env={**os.environ, "PATH": path_with(None)},
            timeout=60,
        ).stdout.strip()
    )
    (stub / "date").write_text(
        '#!/bin/sh\ncase "$*" in *today*|*tomorrow*) exit 1 ;; esac\n'
        f'exec "{real_date.as_posix()}" "$@"\n',
        encoding="utf-8",
        newline="\n",
    )
    (stub / "date").chmod(0o755)
    env, _ = _env(tmp_path, stub, CRON_EXIT_AFTER_BOOT="")
    proc = subprocess.Popen(
        [sh_path(), SCRIPT_PATH.as_posix()],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        env=env,
        cwd=BACKEND,
    )
    lines: list[str] = []
    deadline = time.monotonic() + 120
    try:
        assert proc.stdout is not None
        while time.monotonic() < deadline:
            ln = proc.stdout.readline()
            if not ln:
                break
            lines.append(ln)
            if sum("could not compute the next run" in x for x in lines) >= 2:
                break
    finally:
        proc.kill()
        proc.wait(timeout=60)
    out = "".join(lines)
    assert sum("could not compute the next run" in x for x in lines) >= 2, out
    log = (stub / "log").read_text(encoding="utf-8").splitlines()
    assert len(_daily(log)) == 1, log  # the boot catch-up only; the loop fired nothing
    assert all(re.search(r"--asof \d{4}-\d{2}-\d{2}$", d) for d in _daily(log)), log


# --- a partial night (exit 3) is recorded, pings, never pages, and gets ONE retry of the missing theses ----


def _boot_target(log: list[str]) -> str:
    first = _daily(log)[0]
    return first.rsplit(" ", 1)[1]


@needs_sh
def test_a_PARTIAL_boot_pass_pings_then_runs_ONE_retry_partial_and_never_pages(tmp_path):
    r, log = _boot(tmp_path, ["3 write", "0"])
    assert r.returncode == 0, r.stdout + r.stderr
    d = _boot_target(log)
    assert _daily(log) == [
        f"--run-kind cron --catch-up --asof {d}",
        f"--run-kind cron --catch-up --retry-partial --late-ok --asof {d}",
    ]
    # the heartbeat pinged BEFORE the retry (the night is recorded), once
    order = [ln.split(" ")[0] for ln in log if ln.startswith(("daily ", "curl"))]
    assert order == ["daily", "curl", "daily"], log
    assert not [ln for ln in log if ln.startswith("page ")], log
    assert f"boot catch-up {d} was PARTIAL (exit 3)" in r.stdout
    assert "may have no call-of-record" not in r.stdout


@needs_sh
@pytest.mark.parametrize("retry_rc", ["1", "3", "124"])
def test_a_failed_or_again_partial_retry_is_one_line_and_no_page(tmp_path, retry_rc):
    r, log = _boot(tmp_path, ["3 write", retry_rc])
    assert r.returncode == 0, r.stdout + r.stderr
    assert len(_daily(log)) == 2  # exactly one retry
    assert not [ln for ln in log if ln.startswith("page ")], log
    assert f"ended with exit {retry_rc} (not paged" in r.stdout


@needs_sh
def test_the_G2a_retry_that_lands_PARTIAL_pings_and_does_not_page(tmp_path):
    """A failed boot catch-up (exit 1) whose one retry records some theses (exit 3): the night has a record,
    so the heartbeat pings and nothing pages; it was the night's one retry, so no third pass."""
    r, log = _boot(tmp_path, ["1", "3 write"])
    assert r.returncode == 0, r.stdout + r.stderr
    d = _boot_target(log)
    assert _daily(log) == [f"--run-kind cron --catch-up --asof {d}"] * 2
    assert len([ln for ln in log if ln == "curl"]) == 1
    assert not [ln for ln in log if ln.startswith("page ")], log
    assert "was PARTIAL (exit 3) (no further retry" in r.stdout


@needs_sh
def test_a_boot_night_that_fails_twice_still_pages(tmp_path):
    r, log = _boot(tmp_path, ["1", "1"])
    assert r.returncode == 0, r.stdout + r.stderr
    pages = [ln for ln in log if ln.startswith("page ")]
    assert len(pages) == 1 and "both FAILED (last exit 1)" in pages[0], log
    assert not [ln for ln in log if ln == "curl"]


_LOCK = "another pass held the run lock"


@needs_sh
@pytest.mark.parametrize(
    "plan, says, not_run",
    [
        (
            ["75", "75"],
            f"neither the boot catch-up nor its ONE retry ran: {_LOCK} both times",
            True,
        ),
        (["75", "1"], f"did not run ({_LOCK}, exit 75) and its ONE retry FAILED (exit 1)", False),
        (["1", "75"], f"FAILED (exit 1) and its ONE retry did not run ({_LOCK}, exit 75)", False),
    ],
)
def test_a_night_the_run_lock_kept_out_still_pages_and_says_so(tmp_path, plan, says, not_run):
    r, log = _boot(tmp_path, plan)
    assert r.returncode == 0, r.stdout + r.stderr
    assert len(_daily(log)) == 2  # the retry is kept
    (sent,) = [ln for ln in log if ln.startswith("page ")]
    assert says in sent and "the night may have no call-of-record" in sent
    assert "both FAILED" not in sent and sent.endswith("--not-run") is not_run
    assert "did NOT RUN: another pass holds the run lock (exit 75)" in r.stdout
    assert "FAILED (exit 75)" not in r.stdout


@needs_sh
def test_a_retry_after_the_lock_that_finds_the_night_recorded_pages_nothing(tmp_path):
    r, log = _boot(tmp_path, ["75", "0"])
    assert r.returncode == 0, r.stdout + r.stderr
    assert len(_daily(log)) == 2 and not [ln for ln in log if ln.startswith("page ")], log


def test_the_SCHEDULED_run_words_its_second_failure_like_the_boot():
    assert 'night_failed "${target}" "scheduled run" "${_first_rc}" "${_rc}"' in SCRIPT
    assert 'night_failed "${_boot_target}" "boot catch-up" "${_first_rc}" "${_rc}"' in SCRIPT


@needs_sh
@pytest.mark.parametrize(
    "rc, pings, pages", [(0, 1, 0), (3, 1, 0), (1, 0, 1), (4, 0, 0), (75, 0, 1)]
)
def test_catch_up_between_reads_3_as_recorded(tmp_path, rc, pings, pages):
    """The late-wake / crossed-RUN_AT catch-up: exit 3 pings and never pages (no retry there: one per night
    would hold the loop); any other failure still pages."""
    body = (
        "set -u\n"
        "catch_up_days() { echo 2026-12-10; }\n"
        f'run_pass() {{ echo "run_pass $*"; return {rc}; }}\n'
        'beat_if_current() { echo "beat $1"; }\n'
        'page() { echo "PAGE $1: $2"; }\n'
        + _function("run_words")
        + _function("catch_up_between")
        + 'catch_up_between 2026-12-09 2026-12-10 "late wake"\n'
    )
    script = tmp_path / "cub.sh"
    script.write_text(body, encoding="utf-8", newline="\n")
    r = subprocess.run(
        [sh_path(), str(script)],
        capture_output=True,
        text=True,
        timeout=60,
        env={**os.environ, "PATH": path_with(None)},
    )
    assert "run_pass --run-kind cron --catch-up --asof 2026-12-10" in r.stdout, r.stdout + r.stderr
    assert r.stdout.count("beat 2026-12-10") == pings
    assert r.stdout.count("PAGE ") == pages
    assert ("FAILED" in r.stdout) is (rc == 1)
    assert ("another pass held the run lock" in r.stdout) is (rc == 75)


def test_the_SCHEDULED_run_handles_3_like_the_boot():
    """The loop never ends, so its branch is checked statically: the scheduled run's exit 3 pings and calls
    the same `retry_partial` the boot test above runs for real."""
    code = [ln.strip() for ln in SCRIPT.splitlines() if not ln.strip().startswith("#")]
    loop = code.index("while :; do", code.index('if [ "${CRON_EXIT_AFTER_BOOT:-}" = 1 ]; then'))
    at = code.index('run_pass --run-kind cron --late-ok --asof "${target}"', loop)
    branch = code[at : at + 10]
    assert branch[1].startswith("_rc=$?")
    i = branch.index('elif [ "${_rc}" = 3 ]; then')
    assert branch[i + 1 : i + 3] == [
        'beat_if_current "${target}"',
        'retry_partial "${target}" "scheduled run"',
    ]


# --- the boot snapshot is ungated when the boot recorded a night (audit 2026-12) ------------------------------


def _backups(log: list[str]) -> list[str]:
    return [ln.removeprefix("backup").strip() for ln in log if ln.startswith("backup")]


@needs_sh
@pytest.mark.parametrize(
    "plan, gated",
    [
        (["0 write"], False),  # the boot recorded the night: dump now
        (["3 write", "0"], False),  # a partial night is recorded too
        (["1", "0 write"], False),  # the G2a retry recorded it
        (["0"], True),  # a no-op catch-up: no new artifact, the gate as before
        (
            ["1 write", "1"],
            True,
        ),  # a crashed pass's start artifact is new, but the night has no record
    ],
)
def test_the_boot_snapshot_is_ungated_only_when_the_boot_recorded_a_night(tmp_path, plan, gated):
    r, log = _boot(tmp_path, plan)
    assert r.returncode == 0, r.stdout + r.stderr
    assert _backups(log) == (["--if-older-than-h 20"] if gated else [""]), log
    assert ("boot snapshot NOT age-gated" in r.stdout) is (not gated)


@needs_sh
def test_an_OLDER_artifact_alone_keeps_the_gate(tmp_path):
    """Last night's artifact is already in the directory; a no-op boot leaves it the newest: gated."""
    runs = tmp_path / "cron_runs"
    runs.mkdir()
    (runs / "20261201T033000Z.json").write_text("{}", encoding="utf-8")
    r, log = _boot(tmp_path, ["0"])
    assert _backups(log) == ["--if-older-than-h 20"], r.stdout + r.stderr


def test_the_shells_runs_directory_is_the_one_the_pass_writes():
    """The script's default (two levels above it, then data/cron_runs) and ``cron_run_log``'s must agree, or
    the boot would never see a new artifact and always gate."""
    m = re.search(
        r'^CRON_RUNS_DIR="\$\{CRON_RUNS_DIR:-\$\(dirname "\$0"\)/(.+)\}"$', SCRIPT, flags=re.M
    )
    assert m is not None
    shell_default = (SCRIPT_PATH.parent / m.group(1)).resolve()
    # the module's own default (the suite's conftest redirects the attribute, so read its definition)
    src = Path(cron_run_log.__file__).read_text(encoding="utf-8")
    assert '_DEFAULT_CRON_RUNS = Path(__file__).resolve().parents[2] / "data" / "cron_runs"' in src
    assert shell_default == Path(cron_run_log.__file__).resolve().parents[2] / "data" / "cron_runs"


# --- exit 4: not a session by Python's calendar (the shell fell back to Mon-Fri) -----------------------------


@needs_sh
def test_a_NOT_A_SESSION_boot_pass_pings_nothing_retries_nothing_pages_nothing(tmp_path):
    r, log = _boot(tmp_path, ["4"])
    assert r.returncode == 0, r.stdout + r.stderr
    assert len(_daily(log)) == 1  # no retry
    assert not [ln for ln in log if ln == "curl"], log  # nothing recorded: no "night recorded" ping
    assert not [ln for ln in log if ln.startswith("page ")], log
    assert _backups(log) == [
        "--if-older-than-h 20"
    ]  # the gate, as for any boot that recorded nothing
    assert "is not a market session by Python's calendar (exit 4)" in r.stdout


def test_the_SCHEDULED_run_on_exit_4_skips_the_ping_the_retry_and_the_wake():
    code = [ln.strip() for ln in SCRIPT.splitlines() if not ln.strip().startswith("#")]
    loop = code.index("while :; do", code.index('if [ "${CRON_EXIT_AFTER_BOOT:-}" = 1 ]; then'))
    at = code.index('run_pass --run-kind cron --late-ok --asof "${target}"', loop)
    i = code.index('elif [ "${_rc}" = 4 ]; then', at)
    assert code[i + 1] == "_night_rc=4" and "beat_if_current" not in code[i + 2]
    assert code[loop + 2].startswith('_night_rc=""')
    assert (
        'if { is_session "${target}" && [ "${_night_rc}" != 4 ]; } || '
        '[ -n "$(catch_up_days "${target}" "${_last}")" ]; then'
    ) in code


# --- the scheduled steps' status files (the steward's issue log; `note_step`) ----------------------------------

_AT = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")

# every step function and the fixed name(s) its status file carries
_STEPS = {
    "page": {"failure_page"},
    "snapshot": {"backup", "backup_boot"},
    "editions_nightly": {"editions_nightly"},
    "warm_dashboards": {"warm_dashboards"},
    "share_audit": {"share_audit"},
    "prune_change_log": {"change_log_prune"},
    "prune_expired": {"signin_prune"},
    "onboard_loop": {"onboarding"},
    "master_refresh_run": {"master_refresh"},
    "term_mentions_run": {"term_mentions"},
    "vendor_share_check_run": {"vendor_share_check"},
}


def _status(steps_dir: Path, step: str) -> dict:
    doc = json.loads((steps_dir / f"{step}.json").read_text(encoding="utf-8"))
    assert set(doc) == {"step", "rc", "at", "seconds", "state"}
    assert doc["step"] == step and _AT.match(doc["at"]) and doc["seconds"] >= 0
    assert doc["state"] in ("ran", "off")
    return doc


def _names_in(text: str) -> set[str]:
    """The step names ``note_step`` is called with: literal names, plus the ``_sn_step`` choices of ``snapshot``."""
    return set(re.findall(r"^\s*note_step ([a-z_]+) ", text, re.M)) | set(
        re.findall(r"_sn_step=([a-z_]+)", text)
    )


def test_every_step_function_notes_its_status_under_fixed_names():
    for fn, steps in _STEPS.items():
        assert _names_in(_function(fn)) == steps, fn
    assert _names_in(SCRIPT) == set().union(*_STEPS.values())


def test_the_readers_cadence_table_names_exactly_the_steps_the_script_writes():
    """A new ``note_step`` name cannot ship without a cadence class in ``pipeline/cron_steps.py``."""
    assert set(cron_steps.CADENCE) == _names_in(SCRIPT)


def _hook(
    tmp_path: Path, fn: str, call: str, rc: int, steps_dir: Path, pre: str = ""
) -> subprocess.CompletedProcess:
    """ONE step function, run alone with the real ``note_step`` and a stub ``python`` exiting ``rc``."""
    stub = tmp_path / "bin"
    stub.mkdir(exist_ok=True)
    (stub / "python").write_text(
        f'#!/bin/sh\necho "stub $*"\nexit {rc}\n', encoding="utf-8", newline="\n"
    )
    (stub / "python").chmod(0o755)
    body = (
        "set -u\n"
        f'STEPS_DIR="{steps_dir.as_posix()}"\n'
        "EDITIONS_NIGHTLY=1\nEDITIONS_TIMEOUT_S=30\nWARM_DASHBOARDS_TIMEOUT_S=30\n"
        "MASTER_REFRESH_TIMEOUT_S=30\nVENDOR_SHARE_CHECK_TIMEOUT_S=30\n"
        "SHARE_AUDIT=1\nSHARE_AUDIT_TIMEOUT_S=30\n"
        + pre
        + _function("note_step")
        + _function("elapsed_since")
        + _function(fn)
        + f'{call}\necho "hook-rc=$?"\n'
    )
    script = tmp_path / f"{fn}.sh"
    script.write_text(body, encoding="utf-8", newline="\n")
    return subprocess.run(
        [sh_path(), str(script)],
        capture_output=True,
        text=True,
        timeout=60,
        env={**os.environ, "PATH": path_with(stub)},
    )


_HOOKS = [
    ("prune_expired", "prune_expired", "signin_prune", "sign-in housekeeping FAILED (exit 1)"),
    (
        "prune_change_log",
        "prune_change_log",
        "change_log_prune",
        "change log prune FAILED (exit 1)",
    ),
    (
        "editions_nightly",
        "editions_nightly 2026-07-10",
        "editions_nightly",
        "editions nightly FAILED",
    ),
    (
        "warm_dashboards",
        "warm_dashboards 2026-07-10",
        "warm_dashboards",
        "dashboard warm-up FAILED",
    ),
    ("vendor_share_check_run", "vendor_share_check_run", "vendor_share_check", "stopped early"),
    ("share_audit", "share_audit 2026-07-10", "share_audit", "share-audit: FAILED (exit 1)"),
]


@needs_sh
@pytest.mark.parametrize("fn, call, step, says", _HOOKS, ids=[h[0] for h in _HOOKS])
def test_a_failing_step_writes_its_rc_and_the_hook_goes_on_exactly_as_before(
    tmp_path, fn, call, step, says
):
    steps = tmp_path / "cron_steps"
    r = _hook(tmp_path, fn, call, 1, steps)
    assert "hook-rc=0" in r.stdout and says in r.stdout, r.stdout + r.stderr
    assert r.stderr == ""
    doc = _status(steps, step)
    assert doc["rc"] == 1 and doc["state"] == "ran"
    assert [p.name for p in steps.iterdir()] == [f"{step}.json"]  # no temp file left behind


@needs_sh
@pytest.mark.parametrize("fn, call, step, says", _HOOKS, ids=[h[0] for h in _HOOKS])
def test_a_passing_step_writes_rc_0(tmp_path, fn, call, step, says):
    steps = tmp_path / "cron_steps"
    r = _hook(tmp_path, fn, call, 0, steps)
    assert "hook-rc=0" in r.stdout and says not in r.stdout, r.stdout + r.stderr
    assert _status(steps, step)["rc"] == 0


@needs_sh
@pytest.mark.parametrize(
    "fn, call, switch, step",
    [
        (
            "editions_nightly",
            "editions_nightly 2026-07-10",
            "EDITIONS_NIGHTLY=0\n",
            "editions_nightly",
        ),
        (
            "warm_dashboards",
            "warm_dashboards 2026-07-10",
            "ALPHADECK_WARM_DASHBOARDS=0\n",
            "warm_dashboards",
        ),
        ("share_audit", "share_audit 2026-07-10", "SHARE_AUDIT=0\n", "share_audit"),
    ],
    ids=["editions", "warm-up", "share-audit"],
)
def test_a_kill_switch_notes_the_step_off_and_runs_nothing(tmp_path, fn, call, switch, step):
    steps = tmp_path / "cron_steps"
    r = _hook(tmp_path, fn, call, 1, steps, pre=switch)
    assert "hook-rc=0" in r.stdout and "OFF" in r.stdout, r.stdout + r.stderr
    assert "stub " not in r.stdout  # the job never started
    doc = _status(steps, step)
    assert (doc["rc"], doc["state"], doc["seconds"]) == (0, "off", 0)
    (st,) = cron_steps.read_steps(steps)
    assert st.state == "off" and cron_steps.failing([st]) == []


def test_the_schedules_kill_switches_note_their_step_off():
    code = [ln.strip() for ln in SCRIPT.splitlines() if not ln.strip().startswith("#")]
    for off_line, step in (
        ('echo "onboard-cron: ONBOARD_EVERY_S=0', "onboarding"),
        ('echo "master-refresh: MASTER_REFRESH=0', "master_refresh"),
        ('echo "term-mentions: TERM_MENTIONS=0', "term_mentions"),
        ('echo "vendor-share-check: VENDOR_SHARE_CHECK=0', "vendor_share_check"),
    ):
        (i,) = [k for k, ln in enumerate(code) if ln.startswith(off_line)]
        assert code[i + 1] == f"note_step {step} 0 0 off", step


@needs_sh
def test_the_status_file_is_readable_by_any_user(tmp_path):
    steps = tmp_path / "cron_steps"
    _hook(tmp_path, "prune_expired", "prune_expired", 0, steps)
    if os.name == "nt":
        assert (steps / "signin_prune.json").is_file()  # no POSIX mode bits to read on Windows
    else:
        assert (steps / "signin_prune.json").stat().st_mode & 0o777 == 0o644


@needs_sh
def test_a_timed_out_step_writes_124(tmp_path):
    steps = tmp_path / "cron_steps"
    r = _hook(tmp_path, "prune_expired", "prune_expired", 124, steps)
    assert "TIMED OUT after 300s" in r.stdout and "hook-rc=0" in r.stdout
    assert _status(steps, "signin_prune")["rc"] == 124


@needs_sh
def test_the_master_refresh_keeps_its_return_status(tmp_path):
    steps = tmp_path / "cron_steps"
    r = _hook(tmp_path, "master_refresh_run", "master_refresh_run", 75, steps)
    assert "hook-rc=75" in r.stdout and "REFUSED" in r.stdout, r.stdout + r.stderr
    assert _status(steps, "master_refresh")["rc"] == 75


@needs_sh
@pytest.mark.parametrize("rc", [0, 1])
def test_an_unwritable_steps_dir_changes_nothing(tmp_path, rc):
    blocker = tmp_path / "a_file"
    blocker.write_text("not a directory", encoding="utf-8")
    (tmp_path / "ok").mkdir()
    ok = _hook(tmp_path / "ok", "prune_expired", "prune_expired", rc, tmp_path / "ok" / "steps")
    bad = _hook(tmp_path, "prune_expired", "prune_expired", rc, blocker / "steps")
    assert (bad.stdout, bad.stderr) == (ok.stdout, ok.stderr)
    assert (tmp_path / "ok" / "steps" / "signin_prune.json").is_file()
    assert "hook-rc=0" in bad.stdout
    assert blocker.read_text(encoding="utf-8") == "not a directory"


@needs_sh
def test_a_gated_boot_backup_writes_backup_boot_and_its_json_parses(tmp_path):
    r, log = _boot(tmp_path, ["0"])  # a no-op catch-up: the age-gated snapshot
    assert r.returncode == 0, r.stdout + r.stderr
    assert _backups(log) == ["--if-older-than-h 20"]
    steps = tmp_path / "cron_steps"  # beside the run artifacts (tmp_path / "cron_runs")
    assert _status(steps, "backup_boot")["rc"] == 0
    assert not (steps / "backup.json").exists()
    (st,) = cron_steps.read_steps(steps)
    assert (st.step, st.rc, st.state) == ("backup_boot", 0, "ran") and st.at is not None
    assert cron_steps.failing([st]) == []


@needs_sh
def test_an_ungated_boot_backup_is_a_real_dump_and_writes_backup(tmp_path):
    r, log = _boot(tmp_path, ["0 write"])  # the boot recorded a night: dump now, ungated
    assert r.returncode == 0, r.stdout + r.stderr
    assert _backups(log) == [""]
    steps = tmp_path / "cron_steps"
    assert _status(steps, "backup")["rc"] == 0
    assert not (steps / "backup_boot.json").exists()


@needs_sh
def test_a_gated_boot_never_hides_a_failed_nightly_backup(tmp_path):
    """The must-fix: a failed nightly dump (rc 2 in backup.json), then a container restart whose gated boot
    snapshot skips (exit 0): backup.json still reads rc 2; the boot wrote its own backup_boot.json.
    """
    steps = tmp_path / "cron_steps"
    steps.mkdir()
    failed = (
        '{"step": "backup", "rc": 2, "at": "2026-12-10T03:31:00Z", "seconds": 40, "state": "ran"}\n'
    )
    (steps / "backup.json").write_text(failed, encoding="utf-8")
    r, log = _boot(tmp_path, ["0"])
    assert r.returncode == 0, r.stdout + r.stderr
    assert _backups(log) == ["--if-older-than-h 20"]
    assert (steps / "backup.json").read_text(encoding="utf-8") == failed
    assert _status(steps, "backup_boot")["rc"] == 0
    assert [s.step for s in cron_steps.failing(cron_steps.read_steps(steps))] == ["backup"]


@needs_sh
def test_a_failed_boot_backup_writes_its_rc_and_still_pages(tmp_path):
    stub = _stub_dir(tmp_path, ["0"])
    (stub / "backup_rc").write_text("2\n", encoding="utf-8", newline="\n")
    env, _ = _env(tmp_path, stub)
    r = subprocess.run(
        [sh_path(), SCRIPT_PATH.as_posix()],
        capture_output=True,
        text=True,
        timeout=240,
        env=env,
        cwd=BACKEND,
    )
    assert r.returncode == 0, r.stdout + r.stderr
    log = (stub / "log").read_text(encoding="utf-8").splitlines()
    pages = [ln for ln in log if ln.startswith("page ")]
    assert len(pages) == 1 and "backup FAILED (exit 2)" in pages[0], log
    steps = tmp_path / "cron_steps"
    assert _status(steps, "backup_boot")["rc"] == 2
    assert _status(steps, "failure_page")["rc"] == 0
    assert [s.step for s in cron_steps.failing(cron_steps.read_steps(steps))] == ["backup_boot"]


@needs_sh
@pytest.mark.parametrize("page_rc, kept", [("0", 3), ("4", 4)], ids=["later-went", "later-lost"])
def test_an_undelivered_page_stays_on_file_until_a_newer_one_is_lost(tmp_path, page_rc, kept):
    steps = tmp_path / "cron_steps"
    steps.mkdir()
    (steps / "failure_page.json").write_text(
        '{"step": "failure_page", "rc": 3, "at": "2026-12-10T03:31:00Z", "seconds": 1, "state": "ran"}\n',
        encoding="utf-8",
        newline="\n",
    )
    stub = _stub_dir(tmp_path, ["1", "1"])
    (stub / "page_rc").write_text(page_rc, encoding="utf-8", newline="\n")
    env, _ = _env(tmp_path, stub)
    r = subprocess.run(
        [sh_path(), SCRIPT_PATH.as_posix()],
        capture_output=True,
        text=True,
        timeout=240,
        env=env,
        cwd=BACKEND,
    )
    assert r.returncode == 0, r.stdout + r.stderr
    log = (stub / "log").read_text(encoding="utf-8").splitlines()
    assert len([ln for ln in log if ln.startswith("page ")]) == 1, log
    assert _status(steps, "failure_page")["rc"] == kept


@needs_sh
def test_an_unwritable_steps_dir_leaves_the_boot_unchanged(tmp_path):
    blocker = tmp_path / "a_file"
    blocker.write_text("x", encoding="utf-8")
    r, log = _boot(tmp_path, ["1", "1"], STEPS_DIR=(blocker / "steps").as_posix())
    assert r.returncode == 0, r.stdout + r.stderr
    pages = [ln for ln in log if ln.startswith("page ")]
    assert len(pages) == 1 and "both FAILED (last exit 1)" in pages[0], log
    assert _backups(log) == ["--if-older-than-h 20"]
    assert not (tmp_path / "cron_steps").exists()
