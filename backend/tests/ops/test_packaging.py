"""The install list names every backend package.

`pyproject.toml` lists the packages explicitly (flat layout, no auto-discovery), and an editable install maps only
the top-level names on that list. A package left off it imports under pytest (the working directory is `backend/`)
and in the containers, but not from an installed console script: `alphadeck-mcp` died at start with
`No module named 'notify'` once `agent_tools.server` imported `notify.logsafe`.
"""

from __future__ import annotations

import tomllib
from pathlib import Path

from tests.source_tree import product_files

BACKEND = Path(__file__).resolve().parents[2]


def _packages_on_disk() -> set[str]:
    found: set[str] = set()
    for path in product_files(".py"):
        parts = path.parent.relative_to(BACKEND).parts
        if path.name == "__init__.py" and parts:
            found.add(".".join(parts))
    return found


def _packages_listed() -> set[str]:
    with (BACKEND / "pyproject.toml").open("rb") as fh:
        return set(tomllib.load(fh)["tool"]["setuptools"]["packages"])


def test_every_package_on_disk_is_on_the_install_list() -> None:
    missing = sorted(_packages_on_disk() - _packages_listed())
    assert not missing, f"add to [tool.setuptools] packages in backend/pyproject.toml: {missing}"


def test_the_install_list_names_no_package_that_is_gone() -> None:
    gone = sorted(_packages_listed() - _packages_on_disk())
    assert not gone, f"remove from [tool.setuptools] packages in backend/pyproject.toml: {gone}"
