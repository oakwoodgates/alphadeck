"""The run store: where runs live, and the registry that lists them.

    data/backtest/
      index.json                     the registry: one summary row per completed run, newest first
      runs/<run_id>/
        manifest.json                what this run is (backtest/manifest.py)
        episodes.parquet             the arm episodes
        outcomes.parquet             those episodes scored against realized prices
        metrics.json                 the metric set
        *.parquet                    the frozen fact mirror the sweep read

A run directory is never reused; the registry is rewritten atomically under a lock.
"""

from __future__ import annotations

import json
import logging
import os
import time
from collections.abc import Collection, Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from backtest import manifest as mf

_log = logging.getLogger("alphadeck.backtest")

# The store's home: the repo's gitignored ``data/backtest`` (``/data/backtest`` in a container).
DEFAULT_ROOT = Path(__file__).resolve().parents[2] / "data" / "backtest"
RUNS_DIRNAME = "runs"
INDEX_NAME = "index.json"
INDEX_LOCK_NAME = "index.json.lock"


class RunSummary(BaseModel):
    """One registry row — enough to pick a run without opening it."""

    run_id: str
    # the curve this run is a point of — see `manifest.make_pass_id`; None for a standalone run
    pass_id: str | None = None
    created_at: str
    hypothesis: str | None = None
    decision_rule: str | None = None
    config_short: str
    config_hash: str
    clock: str
    known_at_mode: str
    window_start: str
    window_end: str
    n_theses: int = 0
    n_episodes: int = 0
    # Which dials this run moved off the default, so trials per dial can be counted from the
    # listing.
    dials_moved: list[str] = Field(default_factory=list)
    # The value each moved dial took (`overlay_diff[dial]["run"]`), so the registry can name a run's
    # arm without opening its manifest. Empty on a row written before this field existed.
    dial_values: dict[str, Any] = Field(default_factory=dict)


class RunIndex(BaseModel):
    runs: list[RunSummary] = Field(default_factory=list)


def runs_root(root: str | Path | None = None) -> Path:
    return Path(root or DEFAULT_ROOT) / RUNS_DIRNAME


def index_path(root: str | Path | None = None) -> Path:
    return Path(root or DEFAULT_ROOT) / INDEX_NAME


class RunDirExists(FileExistsError):
    """This run id already has a directory.

    A ``FileExistsError`` whose message names every component of the run id that had to agree."""


def create_run_dir(run_id: str, root: str | Path | None = None) -> Path:
    """Create this run's directory. RAISES ``RunDirExists`` if it already exists — a run is immutable, so
    silently reusing one would overwrite an artifact somebody may already have cited."""
    path = runs_root(root) / run_id
    try:
        path.mkdir(parents=True, exist_ok=False)
    except FileExistsError as exc:
        parts = " - ".join(mf.RUN_ID_PARTS)
        raise RunDirExists(
            f"run {run_id!r} already exists at {path}. A run id is composed of: {parts} — so this "
            f"collided only because EVERY one of those agreed with an existing run, inside the same "
            f"second. A run is immutable and may already have been cited, so this refuses rather than "
            f"overwriting it: change the hypothesis, move a dial, or wait a second. IN A TEST, pass "
            f"distinct `now=` values to `execute` — two runs of identical inputs inside one second "
            f"became reachable once the tape memo made a seed-sized run sub-second."
        ) from exc
    return path


def read_index(root: str | Path | None = None, unread: list[str] | None = None) -> RunIndex:
    """The registry, or an EMPTY one when it is absent or unreadable.

    A missing registry means "no runs on this stack". An unreadable one is logged and named in
    ``unread``, so a caller that reports on the list can tell the two apart."""
    path = index_path(root)
    if not path.is_file():
        return RunIndex()
    try:
        return RunIndex.model_validate_json(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001 - any fault: the caller is told, never failed
        _log.warning("the backtest run list could not be read (%s)", type(exc).__name__)
        if unread is not None:
            unread.append(INDEX_NAME)
        return RunIndex()


def _write_index(index: RunIndex, root: str | Path | None = None) -> Path:
    """Rewrite the registry ATOMICALLY: a temp file in the same directory, then ``os.replace``.

    Same directory so the replace is a rename within one filesystem (atomic on POSIX and on Windows for an
    existing destination). A reader therefore sees either the whole old registry or the whole new one, never
    a truncated middle — which would read as runs having disappeared."""
    path = index_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(index.model_dump_json(indent=2) + "\n", encoding="utf-8", newline="\n")
    os.replace(tmp, path)
    return path


@contextmanager
def _index_lock(root: str | Path | None = None, *, timeout_s: float = 30.0) -> Iterator[None]:
    """Serialize the registry's read-modify-write across processes, so concurrent runs keep every
    row.

    An exclusive-create lock file, which behaves the same on Windows and POSIX. A lock older than
    ``timeout_s`` is treated as abandoned and broken, so a run that died holding it wedges
    nothing."""
    path = Path(root or DEFAULT_ROOT) / INDEX_LOCK_NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + timeout_s
    fd: int | None = None
    while fd is None:
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:  # quiet: another run holds the lock; the loop waits and tries again
            if time.monotonic() > deadline:
                # abandoned, not contended: break it and take the lock on the next turn
                try:
                    age = time.time() - path.stat().st_mtime
                    if age > timeout_s:
                        path.unlink(missing_ok=True)
                except OSError:
                    pass  # quiet: the lock file moved under us; the loop tries again
                deadline = time.monotonic() + timeout_s
            time.sleep(0.05)
    try:
        yield
    finally:
        os.close(fd)
        path.unlink(missing_ok=True)


def register_run(
    summary: RunSummary, root: str | Path | None = None, unread: list[str] | None = None
) -> Path:
    """Add (or replace) this run's row and rewrite the registry, newest first.

    Replaces by run_id, so re-registering a run never duplicates a trial. Runs under
    ``_index_lock``. An unreadable registry is REPLACED by one holding only this row; ``unread``
    then names it, and the caller must say so."""
    with _index_lock(root):
        index = read_index(root, unread)
        rows = [r for r in index.runs if r.run_id != summary.run_id]
        rows.append(summary)
        rows.sort(key=lambda r: (r.created_at, r.run_id), reverse=True)
        return _write_index(RunIndex(runs=rows), root)


def list_runs(root: str | Path | None = None, unread: list[str] | None = None) -> list[RunSummary]:
    """Every registered run, newest first; ``unread`` as in ``read_index``."""
    return list(read_index(root, unread).runs)


def left_out_note(
    run_ids: Collection[str], matched: Sequence[RunSummary], found: Sequence[Path]
) -> str | None:
    """What a re-read tool prints when it reads fewer runs than it was asked for; ``None`` when it reads
    them all. ``run_ids`` are the ids asked for by name, empty when a whole pass was asked for."""
    asked = len(set(run_ids)) or len(matched)
    if asked == len(found):
        return None
    return (
        f"WARNING: {asked - len(found)} of {asked} runs asked for are not in the run list or have no "
        f"folder in the store, and were left out"
    )


def run_dir(run_id: str, root: str | Path | None = None) -> Path | None:
    """The directory for ``run_id``, or ``None`` when it does not exist or the id is empty, holds a
    path separator or starts with ``.``, so a caller's id cannot walk out of the store."""
    if not run_id or "/" in run_id or "\\" in run_id or run_id.startswith("."):
        return None
    path = runs_root(root) / run_id
    return path if path.is_dir() else None


def write_metrics(run_dir_path: str | Path, payload: Any, name: str = "metrics.json") -> Path:
    """Write one JSON artifact into the run directory (a Pydantic model or a plain mapping).

    One writer for ``metrics.json``, ``pooled.json`` and the like, so all share one encoding and
    LF."""
    path = Path(run_dir_path) / name
    text = (
        payload.model_dump_json(indent=2)
        if isinstance(payload, BaseModel)
        else json.dumps(payload, indent=2, sort_keys=True, default=str)
    )
    path.write_text(text + "\n", encoding="utf-8", newline="\n")
    return path
