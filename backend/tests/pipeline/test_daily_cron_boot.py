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

import os
import re
import subprocess
import time
from datetime import datetime
from pathlib import Path

import pytest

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
    ;;
  "-m pipeline.backup")
    shift 2
    echo "backup $*" >> "$STUB_DIR/log"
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
