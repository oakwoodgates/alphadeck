#!/usr/bin/env python3
"""Classify changed repo paths into CI job flags (``backend``, ``frontend``, ``ops``).

Stdlib only: no project imports, no database, no network. Used by ``.github/workflows/ci.yml`` so docs,
agent-config, and script-only PRs skip the full backend Postgres suite and frontend Vite build while still
running the fast ``docs`` and ``ops`` jobs. Pushes to ``main`` and ``workflow_dispatch`` pass ``--all`` so
every full suite runs.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from collections.abc import Iterable
from pathlib import Path

BACKEND_IGNORED = frozenset({"backend/AGENTS.md", "backend/CLAUDE.md"})
FRONTEND_IGNORED = frozenset({"frontend/AGENTS.md", "frontend/CLAUDE.md"})
CI_META_FILES = frozenset(
    {".github/workflows/ci.yml", "scripts/ci_changes.py", "scripts/pytest_shard.py"}
)


def _is_docker_compose(path: str) -> bool:
    return path.startswith("docker-compose") and path.endswith(".yml")


def _needs_backend(path: str) -> bool:
    if path in CI_META_FILES or _is_docker_compose(path) or path.startswith("infra/"):
        return True
    if not path.startswith("backend/"):
        return False
    if path in BACKEND_IGNORED or path.startswith("backend/tests/ops/"):
        return False
    return True


def _needs_frontend(path: str) -> bool:
    if path in CI_META_FILES or _is_docker_compose(path):
        return True
    if path.startswith("infra/nginx"):
        return True
    if path == "backend/openapi.json" or path.startswith("backend/app/"):
        return True
    if path.startswith("frontend/") and path not in FRONTEND_IGNORED:
        return True
    return False


def _needs_ops(path: str) -> bool:
    if path in CI_META_FILES or _is_docker_compose(path) or path.startswith("infra/"):
        return True
    return (
        path.startswith(("scripts/", "backend/tests/ops/", ".agents/", ".claude/"))
        or path == "backend/tests/shell_support.py"
    )


def classify(paths: Iterable[str]) -> dict[str, bool]:
    """Return ``{'backend': ..., 'frontend': ..., 'ops': ...}`` for a set of repo-relative POSIX paths.

    ``ops`` is ``False`` whenever ``backend`` is ``True``, because the full ``backend`` job already runs
    every test under ``backend/tests/ops/`` along with ``ruff`` and ``black``.
    """
    norm = [p.replace("\\", "/").removeprefix("./") for p in paths if p.strip()]
    backend = any(_needs_backend(p) for p in norm)
    frontend = any(_needs_frontend(p) for p in norm)
    ops = (not backend) and any(_needs_ops(p) for p in norm)
    return {"backend": backend, "frontend": frontend, "ops": ops}


def _git_changed(base: str, head: str, root: Path) -> list[str]:
    proc = subprocess.run(
        ["git", "-C", str(root), "diff", "--name-only", f"{base}...{head}"],
        capture_output=True,
        text=True,
        check=True,
    )
    return [line.strip() for line in proc.stdout.splitlines() if line.strip()]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument(
        "--all", action="store_true", help="enable full backend and frontend suites"
    )
    source.add_argument("--base", help="base git ref or sha to diff against --head")
    source.add_argument("--files", nargs="*", help="explicit repo-relative paths to classify")
    parser.add_argument("--head", default="HEAD", help="head git ref or sha (with --base)")
    parser.add_argument("--root", help="repo root (default: the parent of scripts/)")
    args = parser.parse_args(argv)

    if args.all:
        flags = {"backend": True, "frontend": True, "ops": False}
    elif args.base is not None:
        root = Path(args.root).resolve() if args.root else Path(__file__).resolve().parents[1]
        flags = classify(_git_changed(args.base, args.head, root))
    else:
        flags = classify(args.files or [])

    for key in ("backend", "frontend", "ops"):
        print(f"{key}={'true' if flags[key] else 'false'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
