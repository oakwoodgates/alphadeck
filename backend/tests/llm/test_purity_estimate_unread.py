"""Invariant 3 guard: nothing on the call, signal or scoring path reads the model's purity estimate.

The estimate (``thesis_candidate.est_purity_*``) is a stored, labeled hint for the Purity Sprint modal. It
reaches a fact only when a person confirms it (``POST /workbench/facts``). A source scan, so a future read of it
by the call path, a replay or a scoring module fails here instead of leaking a model figure into a result.
"""

from __future__ import annotations

from pathlib import Path

_BACKEND = Path(__file__).resolve().parents[2]
_DIRS = (
    "calls",
    "signals",
    "pipeline",
    "scoreboard",
    "editions",
    "replay",
    "backtest",
    "dashboards",
    "domain",
    "platform_values",
    "notify",
)
_FILES = ("workbench/scoring.py",)
_NEEDLE = "est_purity"


def _guarded() -> list[Path]:
    files: list[Path] = []
    for d in _DIRS:
        files.extend(sorted((_BACKEND / d).rglob("*.py")))
    files.extend(_BACKEND / f for f in _FILES)
    return files


def test_guard_scans_real_files() -> None:
    files = _guarded()
    # A renamed or removed package would otherwise scan nothing and pass.
    assert all((_BACKEND / d).is_dir() for d in _DIRS)
    assert len(files) > 50
    assert all(f.exists() for f in files)


def test_no_call_or_scoring_module_reads_the_purity_estimate() -> None:
    hits = [
        str(f.relative_to(_BACKEND)) for f in _guarded() if _NEEDLE in f.read_text(encoding="utf-8")
    ]
    assert (
        hits == []
    ), f"the purity estimate must not be read outside the Workbench modal path: {hits}"
