"""The share-count audit's cron step (``share_audit`` in ``backend/scripts/daily_cron.sh``): read from the script's
text and from compose, then run in a real shell with a stub ``python`` (skipped where no POSIX shell can be
launched; CI runs them). Its status file and kill switch are pinned with the other steps in
``tests/pipeline/test_daily_cron_boot.py``.

- it runs once, LAST in the nightly wake (after the warm-up), never in the boot block and never inside a pass;
- bounded by ``SHARE_AUDIT_TIMEOUT_S``, with a kill switch ``SHARE_AUDIT``, both in the cron service's
  ``environment:`` list with fallbacks equal to the script's defaults (and off outside prod: no other stack starts
  the sidecar, ``tests/pipeline/test_vendor_share_schedule.py``);
- every outcome is one line (75 refused, 124 timed out, anything else failed), it returns 0 and never pages.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest

from pipeline import cron_steps
from tests.shell_support import NO_SHELL_REASON, find_shell, path_with

_BACKEND = Path(__file__).resolve().parents[2]
_BASH = find_shell("bash")
SCRIPT = (_BACKEND / "scripts" / "daily_cron.sh").read_text(encoding="utf-8")


def _fn(name: str) -> str:
    start = SCRIPT.index(f"\n{name}() {{") + 1
    return SCRIPT[start : SCRIPT.index("\n}\n", start) + 3]


def _code() -> list[str]:
    return [ln.strip() for ln in SCRIPT.splitlines() if not ln.strip().startswith("#")]


def test_it_runs_once_last_in_the_nightly_wake_bounded():
    code = _code()
    calls = [i for i, ln in enumerate(code) if ln == 'share_audit "${_last}"']
    assert len(calls) == 1
    (at,) = calls
    boot_end = code.index('if [ "${CRON_EXIT_AFTER_BOOT:-}" = 1 ]; then')
    assert at > code.index("while :; do", boot_end)  # never in the boot block
    assert code[at - 1] == 'warm_dashboards "${_last}"' and code[at + 1 : at + 3] == ["fi", "done"]
    assert [ln for ln in code if "pipeline.share_audit" in ln] == [
        'timeout -k 60 "${SHARE_AUDIT_TIMEOUT_S}" python -m pipeline.share_audit'
    ]
    assert "share_audit" not in "\n".join(ln for ln in code if ln.startswith("run_pass"))
    body = _fn("share_audit")
    assert "page " not in body and "ping_url" not in body and body.rstrip().endswith("return 0\n}")
    assert cron_steps.CADENCE["share_audit"] == "nightly"


def test_the_kill_switch_and_the_bound_reach_the_cron_service_with_the_scripts_defaults():
    compose = (_BACKEND.parent / "docker-compose.yml").read_text(encoding="utf-8")
    cron = compose[compose.index("\n  cron:\n") : compose.index("\n  frontend:\n")]
    for var, want in (("SHARE_AUDIT", "1"), ("SHARE_AUDIT_TIMEOUT_S", "3600")):
        c = re.search(rf"\n\s+{var}: \$\{{ALPHADECK_{var}:-(\d+)\}}", cron)
        s = re.search(rf'\n{var}="\$\{{{var}:-(\d+)\}}"', SCRIPT)
        assert c and s and c.group(1) == s.group(1) == want, var
    code = _code()
    (i,) = [k for k, ln in enumerate(code) if ln.startswith('echo "daily-cron: SHARE_AUDIT=0')]
    assert code[i + 1] == "note_step share_audit 0 0 off"


@pytest.mark.skipif(_BASH is None, reason=NO_SHELL_REASON)
@pytest.mark.parametrize(
    "rc, line",
    [
        (0, ""),
        (75, "share-audit: REFUSED for night 2026-12-14"),
        (124, "share-audit: TIMED OUT after 3600s"),
        (1, "share-audit: FAILED (exit 1)"),
    ],
)
def test_every_outcome_is_one_line_and_never_ends_the_loop(tmp_path, rc, line):
    stub = tmp_path / "bin"
    stub.mkdir()
    seen = tmp_path / "args"
    (stub / "python").write_text(
        f'#!/bin/sh\necho "$@" > "{seen.as_posix()}"\nexit {rc}\n', encoding="utf-8", newline="\n"
    )
    (stub / "python").chmod(0o755)
    prog = (
        f'STEPS_DIR="{(tmp_path / "steps").as_posix()}"\nSHARE_AUDIT=1\nSHARE_AUDIT_TIMEOUT_S=3600\n'
        f"{_fn('note_step')}\n{_fn('elapsed_since')}\n{_fn('share_audit')}\n"
        'share_audit 2026-12-14\necho "returned $?"\n'
    )
    out = subprocess.run(
        [_BASH, "-c", prog],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        env={**os.environ, "PATH": path_with(stub)},
    )
    assert out.returncode == 0, out.stderr
    lines = out.stdout.strip().splitlines()
    assert lines[-1] == "returned 0"
    assert seen.read_text(encoding="utf-8").strip() == "-m pipeline.share_audit"
    if rc == 0:
        assert lines == ["returned 0"]
    else:
        assert len(lines) == 2 and lines[0].startswith(line), lines
    (st,) = cron_steps.read_steps(tmp_path / "steps")
    assert (st.step, st.rc) == ("share_audit", rc)
    assert (cron_steps.refused([st]) != []) is (rc == 75)
