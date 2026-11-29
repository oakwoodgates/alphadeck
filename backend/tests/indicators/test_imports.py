"""The indicator kernel is a stdlib-only leaf, and the call path cannot reach it.

Direction one: no module in ``indicators/`` imports the call path, the database, the app or a third-party
library (pydantic included); every absolute import is the standard library or ``indicators`` itself.
Direction two: nothing under ``calls/``, ``pipeline/``, ``editions/``, ``replay/``, ``backtest/`` or ``signals/``
outside ``signals/display/`` imports ``indicators``, so no indicator value can reach a call (invariants 3, 5).
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

import indicators

BACKEND = Path(indicators.__file__).resolve().parent.parent
PKG = Path(indicators.__file__).resolve().parent

_FORBIDDEN = (
    "domain",
    "signals",
    "calls",
    "pipeline",
    "repositories",
    "db",
    "psycopg",
    "editions",
    "replay",
    "app",
    "pydantic",
)


def _imports(path: Path) -> list[tuple[str, int]]:
    """(module, level) for every import; a relative import has level > 0."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    out: list[tuple[str, int]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out.extend((alias.name, 0) for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            out.append((node.module or "", node.level))
    return out


def test_kernel_imports_only_the_stdlib_and_itself():
    files = sorted(PKG.glob("*.py"))
    assert {f.name for f in files} >= {
        "__init__.py",
        "catalog.py",
        "kernel.py",
        "resample.py",
        "serve.py",
    }
    for src in files:
        for mod, level in _imports(src):
            if level:
                continue  # relative: inside the package
            top = mod.split(".")[0]
            for forbidden in _FORBIDDEN:
                assert top != forbidden, f"{src.name} imports {mod!r}"
            assert (
                top == "indicators" or top in sys.stdlib_module_names
            ), f"{src.name} imports {mod!r}, which is not the standard library"


def test_the_call_path_does_not_import_indicators():
    roots = ["calls", "pipeline", "editions", "replay", "backtest", "signals"]
    checked = 0
    for root in roots:
        base = BACKEND / root
        assert base.is_dir(), f"{root}/ not found under {BACKEND}"
        for src in base.rglob("*.py"):
            rel = src.relative_to(BACKEND).parts
            if rel[:2] == ("signals", "display"):
                continue
            checked += 1
            for mod, level in _imports(src):
                if level:
                    continue
                assert mod != "indicators" and not mod.startswith(
                    "indicators."
                ), f"{src.relative_to(BACKEND)} imports {mod!r}: the call path must not read indicators"
    assert checked > 50  # the scan really walked the call path
