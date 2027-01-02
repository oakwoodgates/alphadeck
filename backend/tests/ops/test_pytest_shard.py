"""``scripts/pytest_shard.py``: balanced, deterministic sharding of ``backend/tests/`` test files."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[3]
_SCRIPT = _REPO / "scripts" / "pytest_shard.py"


@pytest.fixture(scope="module")
def ps():
    spec = importlib.util.spec_from_file_location("pytest_shard", _SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["pytest_shard"] = module
    spec.loader.exec_module(module)
    return module


def test_repo_shards_partition_every_test_file(ps, capsys):
    assert ps.main(["--verify", "--total", "4"]) == 0
    assert "OK:" in capsys.readouterr().out

    seen: list[str] = []
    for shard in range(1, 5):
        assert ps.main(["--shard", str(shard), "--total", "4"]) == 0
        lines = [line for line in capsys.readouterr().out.splitlines() if line.strip()]
        assert lines, f"shard {shard} must not be empty"
        assert all(line.startswith("tests/") and line.endswith(".py") for line in lines)
        seen.extend(lines)

    expected = [
        p.relative_to(_REPO / "backend").as_posix()
        for p in ps.discover_test_files(_REPO / "backend" / "tests")
    ]
    assert len(seen) == len(set(seen)) == len(expected)
    assert set(seen) == set(expected)


def test_assign_shards_balances_heavy_files_across_buckets(ps, tmp_path):
    tests_dir = tmp_path / "backend" / "tests"
    tests_dir.mkdir(parents=True)
    sizes = {"test_a.py": 5000, "test_b.py": 4900, "test_c.py": 100, "test_d.py": 100}
    for name, size in sizes.items():
        (tests_dir / name).write_bytes(b"x" * size)

    files = ps.discover_test_files(tests_dir)
    buckets = ps.assign_shards(files, 2)
    names = [{p.name for p in b} for b in buckets]
    assert names[0] != {"test_a.py", "test_b.py"}
    assert names[1] != {"test_a.py", "test_b.py"}
    assert names[0] | names[1] == set(sizes)


def test_discover_ignores_helpers_and_conftest(ps, tmp_path):
    tests_dir = tmp_path / "tests"
    tests_dir.mkdir()
    for name in ("conftest.py", "factories.py", "test_alpha.py", "beta_test.py", "notes.md"):
        (tests_dir / name).write_text("", encoding="utf-8")
    found = [p.name for p in ps.discover_test_files(tests_dir)]
    assert found == ["beta_test.py", "test_alpha.py"]
