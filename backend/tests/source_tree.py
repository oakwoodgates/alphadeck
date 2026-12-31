"""The source files a guard test scans: what git calls the project's, so a build tree, a virtualenv or local data
that git ignores is never read as code. Stdlib only: ``tests/ops`` uses it without the backend installed.
"""

from __future__ import annotations

import subprocess
from functools import lru_cache
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
BACKEND = REPO / "backend"


def git_files(repo: Path) -> tuple[Path, ...]:
    """Every file under ``repo`` that exists and git does not ignore, committed or not, sorted. A new module is
    scanned before its first commit; one deleted from the disk but still in the index is not listed. Raises when
    git fails or names nothing: a scan of no files would pass every guard."""
    run = subprocess.run(
        ["git", "-C", str(repo), "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        capture_output=True,
        timeout=60,
    )
    if run.returncode != 0:
        raise RuntimeError(f"git ls-files failed in {repo}: {run.stderr.decode(errors='replace')}")
    names = {n for n in run.stdout.decode("utf-8").split("\0") if n}
    files = tuple(sorted(p for p in (repo / n for n in names) if p.is_file()))
    if not files:
        raise RuntimeError(f"git ls-files names no file in {repo}")
    return files


@lru_cache(maxsize=1)
def _repo_files() -> tuple[Path, ...]:
    return git_files(REPO)


def source_files(root: Path, *suffixes: str) -> list[Path]:
    """The project's files under ``root`` (a directory of this checkout) with one of ``suffixes``, sorted."""
    return [p for p in _repo_files() if p.suffix in suffixes and p.is_relative_to(root)]


def product_files(*suffixes: str) -> list[Path]:
    """``source_files`` for the backend without its tests."""
    tests = BACKEND / "tests"
    return [p for p in source_files(BACKEND, *suffixes) if not p.is_relative_to(tests)]
