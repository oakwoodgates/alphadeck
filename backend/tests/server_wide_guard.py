"""The check a test run makes before it opens a connection: no test file it is about to run spells out a
statement that reaches past its own test database.

Every worktree's test databases share the tests' one Postgres server, and the test login is a superuser on it. An
agent's command guard reads command lines, so SQL inside a test file is invisible to it. This check reads the
text of the files the run names, and of the modules under ``tests/`` they import, and stops the run when one
holds such a statement. The statements, and the files allowed to hold them, are defined once in
``scripts/agent_hooks.py`` (``check_text``, ``text_exempt``).

What it does not read: a statement a test builds from pieces at run time, a module outside ``tests/`` that a
test imports, and any run that names only files outside ``tests/``, because pytest then never loads the
``conftest.py`` that calls this.
"""

from __future__ import annotations

import importlib.util
import re
from collections.abc import Sequence
from pathlib import Path
from types import ModuleType

import pytest

TESTS_ROOT = Path(__file__).resolve().parent
GUARD_SCRIPT = TESTS_ROOT.parents[1] / "scripts" / "agent_hooks.py"

# The key under which the process that starts an xdist run tells each worker that it has made the check.
CHECKED = "server_wide_statements_checked"

# `from tests.a.b import x, y`, `from tests import a` and `import tests.a.b`, wherever they stand in a file
_FROM_TESTS = re.compile(
    r"^[ \t]*from[ \t]+(tests(?:\.\w+)*)[ \t]+import[ \t]+(\([^)]*\)|[^\n]*)", re.MULTILINE
)
_IMPORT_TESTS = re.compile(r"^[ \t]*import[ \t]+([^\n]*\btests\.[^\n]*)", re.MULTILINE)


def _guard(script: Path) -> ModuleType:
    """The guard script as a module. It lives outside ``backend/``, so it is loaded by path."""
    spec = importlib.util.spec_from_file_location("alphadeck_agent_hooks", script)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {script}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _module_files(dotted: str, root: Path) -> list[Path]:
    """The files importing ``dotted`` (``tests.a.b``) runs: the module, or the package's ``__init__.py``."""
    target = root.joinpath(*dotted.split(".")[1:])
    return [p for p in (target.with_suffix(".py"), target / "__init__.py") if p.is_file()]


def _imported(text: str, root: Path) -> list[Path]:
    """The files under ``root`` that a module with this ``text`` imports by a ``tests.`` name. Comments are
    dropped and continued lines joined first, so neither hides a name."""
    code = re.sub(r"\\\r?\n", " ", re.sub(r"#[^\n]*", "", text))
    found: list[Path] = []
    for package, names in _FROM_TESTS.findall(code):
        found.extend(_module_files(package, root))
        for name in re.findall(r"\w+", names):  # a name may be a module of that package
            found.extend(_module_files(f"{package}.{name}", root))
    for names in _IMPORT_TESTS.findall(code):
        for dotted in re.findall(r"\btests(?:\.\w+)+", names):
            found.extend(_module_files(dotted, root))
    return found


def files_of_run(
    args: Sequence[str], invocation_dir: Path, tests_root: Path = TESTS_ROOT
) -> list[Path]:
    """The Python files a run executes, as far as text can tell: the files and folders ``args`` names (pytest's
    positional arguments, relative to ``invocation_dir``); what every run loads, which is each ``conftest.py``
    and ``__init__.py`` under ``tests_root`` and the modules at its top level; and every module under
    ``tests_root`` that one of those imports by a ``tests.`` name, followed until nothing new turns up. A folder
    that holds ``tests_root`` stands for it, and so does an argument that is neither a file nor a folder.
    """
    root = tests_root.resolve()
    files = set(root.glob("*.py")) | set(root.rglob("conftest.py")) | set(root.rglob("__init__.py"))
    whole = False
    for arg in args:
        target = Path(arg.split("::", 1)[0])
        target = (target if target.is_absolute() else invocation_dir / target).resolve()
        if target.is_file():
            files.add(target)
        elif target.is_dir() and not root.is_relative_to(target):
            files.update(target.rglob("*.py"))
        else:
            whole = True
            files.update(root.rglob("*.py"))
    pending = [] if whole else [path for path in files if path.is_relative_to(root)]
    while pending:
        text = pending.pop().read_text(encoding="utf-8", errors="replace")
        for path in _imported(text, root):
            if path not in files:
                files.add(path)
                pending.append(path)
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
    """Run the check once for a whole run, from ``pytest_configure``. The process that starts the run makes it.
    An xdist worker makes it only when that process did not say it had (``mark_checked``), which is the case
    when it never loaded the ``conftest.py`` that calls this."""
    if getattr(config, "workerinput", {}).get(CHECKED):
        return
    refuse_server_wide_statements(config.args, config.invocation_params.dir)


def mark_checked(workerinput: dict) -> None:
    """Tell one xdist worker, through the input its starting process hands it, that the check has been made."""
    workerinput[CHECKED] = True


def refuse_server_wide_statements(
    args: Sequence[str],
    invocation_dir: Path,
    tests_root: Path = TESTS_ROOT,
    script: Path = GUARD_SCRIPT,
) -> None:
    """Stop the run, before any connection, when a file it executes holds a server-wide statement or the check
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
            "database. Every worktree's tests share that server; ask the operator before running it.\n  "
            + "\n  ".join(found)
        )
