"""The check a test run makes before it opens a connection: no test file it is about to run spells out a
statement that reaches past its own test database.

Prod and every worktree's test databases share one Postgres server, and the test login is a superuser on it. An
agent's command guard reads command lines, so SQL inside a test file is invisible to it. This check reads the
text of the files the run names and stops the run when one holds such a statement. The statements, and the files
allowed to hold them, are defined once in ``scripts/agent_hooks.py`` (``check_text``, ``text_exempt``). It
reads text only: a statement a test builds from pieces at run time is not seen.
"""

from __future__ import annotations

import importlib.util
from collections.abc import Sequence
from pathlib import Path
from types import ModuleType

import pytest

TESTS_ROOT = Path(__file__).resolve().parent
GUARD_SCRIPT = TESTS_ROOT.parents[1] / "scripts" / "agent_hooks.py"


def _guard(script: Path) -> ModuleType:
    """The guard script as a module. It lives outside ``backend/``, so it is loaded by path."""
    spec = importlib.util.spec_from_file_location("alphadeck_agent_hooks", script)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {script}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def files_of_run(
    args: Sequence[str], invocation_dir: Path, tests_root: Path = TESTS_ROOT
) -> list[Path]:
    """The Python files a run can execute: the files and folders ``args`` names (pytest's positional arguments,
    relative to ``invocation_dir``), plus what every run loads, which is each ``conftest.py`` under ``tests_root``
    and the helper modules at its top level. A folder that holds ``tests_root`` stands for ``tests_root``. Every
    file under ``tests_root`` when ``args`` names something that is not a file or a folder.
    """
    root = tests_root.resolve()
    files = set(root.glob("*.py")) | set(root.rglob("conftest.py"))
    for arg in args:
        target = Path(arg.split("::", 1)[0])
        target = (target if target.is_absolute() else invocation_dir / target).resolve()
        if target.is_file():
            files.add(target)
        elif target.is_dir():
            files.update((root if root.is_relative_to(target) else target).rglob("*.py"))
        else:
            return sorted(root.rglob("*.py"))
    return sorted(files)


def offenders(files: Sequence[Path], script: Path = GUARD_SCRIPT) -> list[str]:
    """One line for each of ``files`` that holds a server-wide statement: its path and the reason."""
    guard = _guard(script)
    found = []
    for path in files:
        if guard.text_exempt(path):
            continue  # quiet: not code, or a file the guard lists as holding such a statement by design
        reason = guard.check_text(path.read_text(encoding="utf-8", errors="replace"))
        if reason:
            found.append(f"{path}: {reason}")
    return found


def check_at_start(config: pytest.Config) -> None:
    """Run the check once for a whole run, from ``pytest_configure``. The process that starts the run does it; an
    xdist worker, which that process starts afterward, does nothing."""
    if hasattr(config, "workerinput"):
        return
    refuse_server_wide_statements(config.args, config.invocation_params.dir)


def refuse_server_wide_statements(
    args: Sequence[str],
    invocation_dir: Path,
    tests_root: Path = TESTS_ROOT,
    script: Path = GUARD_SCRIPT,
) -> None:
    """Stop the run, before any connection, when a file it can execute holds a server-wide statement or the check
    itself cannot run."""
    try:
        found = offenders(files_of_run(args, invocation_dir, tests_root), script)
    except (OSError, ImportError, SyntaxError) as exc:
        raise pytest.UsageError(
            f"refusing to start the test run: the server-wide statement check could not run ({exc})."
        ) from exc
    if found:
        raise pytest.UsageError(
            "refusing to start the test run: a test file holds a statement that reaches past its own test "
            "database. The Postgres server is shared with prod; ask the operator before running it.\n  "
            + "\n  ".join(found)
        )
