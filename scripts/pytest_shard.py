#!/usr/bin/env python3
"""Partition ``backend/tests/`` test files into balanced, deterministic shards for CI.

Stdlib only: no project imports, no database, no network. Discovers every ``test_*.py`` and ``*_test.py``
under ``backend/tests/`` and assigns each file to one shard using greedy largest-first bin packing by file
size (ties broken by POSIX path). Every file lands in exactly one shard, so running ``-m "not slow"`` across
all shards plus a dedicated ``-m slow`` job covers every test pytest collects.

``python scripts/pytest_shard.py --shard 1 --total 4``   print backend-relative paths for shard 1 of 4
``python scripts/pytest_shard.py --verify --total 4``    assert 100% disjoint coverage across 4 shards
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path


def discover_test_files(tests_dir: Path) -> list[Path]:
    """Every ``test_*.py`` or ``*_test.py`` under ``tests_dir``, sorted by POSIX path."""
    files = [
        p
        for p in tests_dir.rglob("*.py")
        if p.is_file() and (p.name.startswith("test_") or p.name.endswith("_test.py"))
    ]
    return sorted(files, key=lambda p: p.relative_to(tests_dir).as_posix())


def assign_shards(files: list[Path], total: int) -> list[list[Path]]:
    """Assign ``files`` across ``total`` shards by greedy largest-first byte-size bin packing."""
    if total < 1:
        raise ValueError("total must be >= 1")
    ranked = sorted(files, key=lambda p: (-p.stat().st_size, p.as_posix()))
    loads = [0] * total
    buckets: list[list[Path]] = [[] for _ in range(total)]
    for path in ranked:
        idx = min(range(total), key=lambda i: (loads[i], i))
        buckets[idx].append(path)
        loads[idx] += max(path.stat().st_size, 1)
    for bucket in buckets:
        bucket.sort(key=lambda p: p.as_posix())
    return buckets


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--total", type=int, required=True, help="total number of shards (>= 1)")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--shard", type=int, help="1-indexed shard number to print")
    mode.add_argument("--verify", action="store_true", help="check disjoint 100%% coverage")
    parser.add_argument(
        "--backend",
        help="path to backend/ directory (default: <repo>/backend)",
    )
    args = parser.parse_args(argv)
    if args.total < 1:
        parser.error("--total must be >= 1")
    if args.shard is not None and not (1 <= args.shard <= args.total):
        parser.error(f"--shard must be between 1 and {args.total}")

    backend_dir = (
        Path(args.backend).resolve()
        if args.backend
        else Path(__file__).resolve().parents[1] / "backend"
    )
    tests_dir = backend_dir / "tests"
    if not tests_dir.is_dir():
        print(f"ERROR: tests directory not found: {tests_dir}", file=sys.stderr)
        return 1

    files = discover_test_files(tests_dir)
    buckets = assign_shards(files, args.total)

    if args.verify:
        seen = [p for bucket in buckets for p in bucket]
        if len(seen) != len(files) or set(seen) != set(files):
            print("FAIL: shards do not partition all test files", file=sys.stderr)
            return 1
        sizes = ", ".join(f"{i + 1}:{len(b)}" for i, b in enumerate(buckets))
        print(f"OK: {len(files)} test files partitioned across {args.total} shards ({sizes})")
        return 0

    for path in buckets[args.shard - 1]:
        print(path.relative_to(backend_dir).as_posix())
    return 0


if __name__ == "__main__":
    sys.exit(main())
