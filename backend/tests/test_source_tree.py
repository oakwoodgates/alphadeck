"""What the guard tests scan (``tests/source_tree.py``)."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from tests.source_tree import BACKEND, git_files, product_files, source_files


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, timeout=60)


def _write(repo: Path, rel: str) -> Path:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("x = 1\n", encoding="utf-8")
    return path


def test_ignored_and_deleted_files_are_left_out_and_a_new_file_is_in(tmp_path):
    _git(tmp_path, "init", "-q")
    (tmp_path / ".gitignore").write_text("build/\n.venv\n", encoding="utf-8")
    kept = _write(tmp_path, "pkg/kept.py")
    gone = _write(tmp_path, "pkg/gone.py")
    _git(tmp_path, "add", ".")
    gone.unlink()  # still in the index
    new = _write(tmp_path, "pkg/new.py")  # never added
    _write(tmp_path, "build/lib/pkg/kept.py")
    _write(tmp_path, ".venv/Lib/site-packages/other.py")
    assert git_files(tmp_path) == (tmp_path / ".gitignore", kept, new)


def test_a_failed_or_empty_listing_raises(tmp_path):
    with pytest.raises(RuntimeError, match="git ls-files failed"):
        git_files(tmp_path / "missing")
    _git(tmp_path, "init", "-q")
    with pytest.raises(RuntimeError, match="names no file"):
        git_files(tmp_path)


def test_the_backend_listing_holds_the_product_and_not_its_tests():
    rel = {p.relative_to(BACKEND).as_posix() for p in product_files(".py")}
    assert {"pipeline/daily.py", "app/routers/theses.py", "db/testdb.py"} <= rel
    assert not [r for r in rel if r.startswith(("tests/", "build/", ".venv/"))]
    assert Path(__file__).resolve() in source_files(BACKEND / "tests", ".py")
