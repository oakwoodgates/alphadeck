"""The vendor share check's schedule and its fence.

- THE FIFTH SCHEDULE of the cron sidecar (``backend/scripts/daily_cron.sh``): the weekly sweep, Saturday 12:00,
  bounded at 8 hours, with a kill switch, fail-open. Read from the script's text and from compose (no shell), then
  exercised in a real shell with a stub ``python`` (those tests skip where no POSIX shell can be launched; CI runs
  them).
- THE FENCE: a vendor reading is steward evidence, and so is the search of the vendor's number in SEC filings. No
  module on the call path, in replay, editions, the backtest, the Scoreboard or a dashboard imports the store of
  either (one module, ``repositories/vendor_share_repo.py``), the comparison, the steward's read, the sweep, the
  nightly unit or the filing search unit (AST, the ``tests/calls/test_layering.py`` pattern).
"""

from __future__ import annotations

import ast
import os
import re
import subprocess
from pathlib import Path

import pytest

from tests.shell_support import NO_SHELL_REASON, find_shell, path_with

_BACKEND = Path(__file__).resolve().parents[2]
_BASH = find_shell("bash")


def _script() -> str:
    return (_BACKEND / "scripts" / "daily_cron.sh").read_text(encoding="utf-8")


def _fn(name: str) -> str:
    """One shell function of the script, by name, as text."""
    src = _script()
    start = src.index(f"\n{name}() {{") + 1
    return src[start : src.index("\n}\n", start) + 3]


# --- the schedule, read from the text ---------------------------------------------------------------------------


def test_the_SIDECAR_runs_the_vendor_share_sweep_weekly_bounded_after_the_other_weekly_jobs():
    code = [ln.strip() for ln in _script().splitlines() if not ln.strip().startswith("#")]
    runs = [ln for ln in code if "python -m pipeline.vendor_share_check" in ln]
    assert runs == [
        'timeout -k 60 "${VENDOR_SHARE_CHECK_TIMEOUT_S}" python -m pipeline.vendor_share_check --apply'
    ]
    start = code.index("vendor_share_check_loop &")
    assert start > code.index(
        "term_mentions_loop &"
    )  # after the boot block, beside the other schedules
    assert start > code.index('if [ "${CRON_EXIT_AFTER_BOOT:-}" = 1 ]; then')
    assert start < code.index("while :; do", start)  # ... and before the nightly loop
    assert (
        'wait_until "$(next_weekly_epoch "$(date +%s)" "${VENDOR_SHARE_CHECK_DOW}" '
        '"${VENDOR_SHARE_CHECK_AT}")"' in code
    )
    assert 'if [ "${VENDOR_SHARE_CHECK}" != 0 ]; then' in code  # the kill switch
    compose = (_BACKEND.parent / "docker-compose.yml").read_text(encoding="utf-8")
    found = {}
    for var in (
        "VENDOR_SHARE_CHECK",
        "VENDOR_SHARE_CHECK_DOW",
        "VENDOR_SHARE_CHECK_AT",
        "VENDOR_SHARE_CHECK_TIMEOUT_S",
    ):
        c = re.search(rf"\n\s+{var}: \$\{{ALPHADECK_{var}:-([0-9:]+)\}}", compose)
        s = re.search(rf'\n{var}="\$\{{{var}:-([0-9:]+)\}}"', _script())
        assert c and s and c.group(1) == s.group(1), var
        found[var] = c.group(1)
    assert found == {
        "VENDOR_SHARE_CHECK": "1",
        "VENDOR_SHARE_CHECK_DOW": "6",
        "VENDOR_SHARE_CHECK_AT": "12:00",
        "VENDOR_SHARE_CHECK_TIMEOUT_S": "28800",  # 8 hours
    }


def test_saturday_noon_starts_after_the_term_mentions_count_and_ends_before_the_nightly_window():
    from domain.settings import Settings

    term_bound = re.search(
        r'TERM_MENTIONS_TIMEOUT_S="\$\{TERM_MENTIONS_TIMEOUT_S:-(\d+)\}"', _script()
    )
    assert 10 * 3600 + int(term_bound.group(1)) + 60 <= 12 * 3600  # + its `timeout -k 60`
    s = Settings()
    assert s.cron_run_at == "22:30"
    window_opens = 22 * 3600 + 30 * 60 - s.onboard_window_before_min * 60
    assert 12 * 3600 + 28800 + 60 <= window_opens  # the bound, + its `timeout -k 60`


def test_the_sweep_has_no_retry_and_no_run_at_boot_and_never_pages():
    """A refused, stopped or failed week waits for the next one: a re-run on a later market day would read every
    company again. The loop is the wait and one run; the run never calls ``page``."""
    loop = [ln.strip() for ln in _fn("vendor_share_check_loop").splitlines()]
    body = [ln for ln in loop if ln and not ln.startswith("#")]
    assert body[2:] == [
        "while :; do",
        'wait_until "$(next_weekly_epoch "$(date +%s)" "${VENDOR_SHARE_CHECK_DOW}" '
        '"${VENDOR_SHARE_CHECK_AT}")"',
        "vendor_share_check_run",
        "done",
        "}",
    ]
    run = _fn("vendor_share_check_run")
    assert "page " not in run and "ping_url" not in run and "warm_dashboards" not in run
    assert run.rstrip().endswith("return 0\n}")


def test_the_schedule_is_off_outside_prod_because_no_other_stack_starts_the_sidecar():
    """Dev, fork and sig put the whole ``cron`` service in a profile their ``up`` never enables, so none of the
    sidecar's schedules runs there; prod's overlay leaves the service alone."""
    root = _BACKEND.parent
    for name in ("dev", "fork", "sig"):
        text = (root / f"docker-compose.{name}.yml").read_text(encoding="utf-8")
        block = text[text.index("\n  cron:\n") :]
        lines = [ln.strip() for ln in block.splitlines() if not ln.strip().startswith("#")]
        assert lines[1:4] == ["cron:", "profiles:", "- donotstart"], name
    prod = (root / "docker-compose.prod.yml").read_text(encoding="utf-8")
    assert "\n  cron:" not in prod and "donotstart" not in prod


# --- the schedule, in a real shell ------------------------------------------------------------------------------


@pytest.mark.skipif(_BASH is None, reason=NO_SHELL_REASON)
@pytest.mark.parametrize(
    "now, expected",
    [
        ("2026-12-02 12:00", "2026-12-05 12:00"),  # a Wednesday -> that Saturday noon
        ("2026-12-05 11:59", "2026-12-05 12:00"),  # Saturday before noon -> today
        ("2026-12-05 12:00", "2026-12-12 12:00"),  # AT noon -> strictly after: next week
        ("2026-12-05 12:01", "2026-12-12 12:00"),  # a run that ended at once never fires twice
    ],
)
def test_next_weekly_epoch_is_the_next_saturday_noon(now, expected):
    prog = (
        f"MASTER_REFRESH_DOW=6\nMASTER_REFRESH_AT=09:00\n{_fn('next_weekly_epoch')}\n"
        f'e=$(date -d "{now}" +%s)\n'
        'date -d "@$(next_weekly_epoch "$e" "6" "12:00")" "+%Y-%m-%d %H:%M"\n'
    )
    out = subprocess.run(
        [_BASH, "-c", prog],
        capture_output=True,
        text=True,
        timeout=30,
        env={**os.environ, "PATH": path_with(), "TZ": "America/New_York"},
    )
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == expected


@pytest.mark.skipif(_BASH is None, reason=NO_SHELL_REASON)
@pytest.mark.parametrize(
    "rc, line",
    [
        (0, ""),
        (1, "vendor-share-check: stopped early (exit 1"),
        (75, "vendor-share-check: refused or stopped for the nightly window (exit 75)"),
        (124, "vendor-share-check: TIMED OUT after 28800s"),
        (2, "vendor-share-check: FAILED (exit 2)"),
    ],
)
def test_every_outcome_of_a_run_is_one_line_and_never_ends_the_loop(tmp_path, rc, line):
    """A stub ``python`` records its arguments and exits ``rc``; the run function prints one line for anything but
    success and returns 0 either way."""
    stub = tmp_path / "bin"
    stub.mkdir()
    seen = tmp_path / "args"
    (stub / "python").write_text(
        f'#!/bin/sh\necho "$@" > "{seen.as_posix()}"\nexit {rc}\n', encoding="utf-8", newline="\n"
    )
    (stub / "python").chmod(0o755)
    prog = (
        f"VENDOR_SHARE_CHECK_TIMEOUT_S=28800\n{_fn('vendor_share_check_run')}\n"
        'vendor_share_check_run\necho "returned $?"\n'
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
    assert seen.read_text(encoding="utf-8").strip() == "-m pipeline.vendor_share_check --apply"
    if rc == 0:
        assert lines == ["returned 0"]
    else:
        assert len(lines) == 2 and lines[0].startswith(line), lines


# --- the fence: nothing that makes or scores a call imports a reading ---------------------------------------------

_FENCED_DIRS = ("calls", "signals", "replay", "editions", "backtest", "scoreboard", "dashboards")
_FENCED_FILES = (
    "pipeline/core.py",
    "pipeline/call_for_thesis.py",
)  # the call path inside pipeline/
_FORBIDDEN = (
    "repositories.vendor_share_repo",
    "platform_values.vendor_check",
    "pipeline.vendor_share_evidence",
    "pipeline.vendor_share_check",
    "pipeline.vendor_share_filing_search",
    "platform_values.vendor_evidence",  # the steward's read, which carries the stored filing search
)


def _imports(path: Path) -> list[tuple[int, str]]:
    """Every module a file imports anywhere, as ``(line, dotted name)``; ``from a import b`` yields ``a`` and
    ``a.b`` (``b`` may be a submodule)."""
    out: list[tuple[int, str]] = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            out += [(node.lineno, a.name) for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            out.append((node.lineno, node.module))
            out += [(node.lineno, f"{node.module}.{a.name}") for a in node.names]
    return out


def _hits(path: Path) -> list[tuple[int, str]]:
    return [
        (line, mod)
        for line, mod in _imports(path)
        if any(mod == f or mod.startswith(f + ".") for f in _FORBIDDEN)
    ]


def _fenced() -> list[Path]:
    files = [p for d in _FENCED_DIRS for p in sorted((_BACKEND / d).rglob("*.py"))]
    return files + [_BACKEND / f for f in _FENCED_FILES]


def test_nothing_that_makes_or_scores_a_call_imports_a_vendor_reading():
    found = [
        f"{p.relative_to(_BACKEND).as_posix()}:{line} imports {mod}"
        for p in _fenced()
        for line, mod in _hits(p)
    ]
    assert not found, (
        "a vendor share reading is steward evidence: never a call input, never in replay or editions "
        "(docs/VENDOR_SHARE_CHECK.md):\n  " + "\n  ".join(found)
    )


def test_the_fence_walks_every_named_package():
    files = _fenced()
    for d in _FENCED_DIRS:
        assert any(p.is_relative_to(_BACKEND / d) for p in files), d
    assert all(p.exists() for p in files)
    names = {p.relative_to(_BACKEND).as_posix() for p in files}
    assert {"calls/assembler.py", "pipeline/core.py"} <= names


def test_the_fence_actually_detects_each_import_form(tmp_path):
    bad = tmp_path / "bad.py"
    bad.write_text(
        '"""Mentions repositories.vendor_share_repo in prose only: fine."""\n'
        "from repositories import vendor_share_repo\n"
        "import platform_values.vendor_check\n"
        "def f():\n"
        "    from pipeline.vendor_share_evidence import run_vendor_share_evidence\n"
        "    from pipeline import vendor_share_check as sweep\n"
        "    from pipeline import vendor_share_filing_search\n"
        "    from repositories.vendor_share_repo import filing_searches\n"
        "import platform_values.vendor_evidence as ev\n"
        "from repositories import calls_repo  # another store: fine\n",
        encoding="utf-8",
    )
    assert sorted({mod for _line, mod in _hits(bad)}) == [
        "pipeline.vendor_share_check",
        "pipeline.vendor_share_evidence",
        "pipeline.vendor_share_evidence.run_vendor_share_evidence",
        "pipeline.vendor_share_filing_search",
        "platform_values.vendor_check",
        "platform_values.vendor_evidence",
        "repositories.vendor_share_repo",
        "repositories.vendor_share_repo.filing_searches",
    ]


def test_the_filing_search_table_is_touched_only_by_the_fenced_store_module():
    """The search's table has one writer and one reader, both in ``repositories/vendor_share_repo.py``, which the
    fence names: no second module can hand a stored search to the call path."""
    touching = [
        p.relative_to(_BACKEND).as_posix()
        for p in sorted(_BACKEND.rglob("*.py"))
        if not {".venv", "tests"} & set(p.relative_to(_BACKEND).parts)
        and re.search(
            r"(INTO|FROM|UPDATE|JOIN)\s+vendor_share_filing_search\b", p.read_text(encoding="utf-8")
        )
    ]
    assert touching == ["repositories/vendor_share_repo.py"]
