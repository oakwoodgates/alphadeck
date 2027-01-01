"""One pytest run at a time in a checkout: every run there uses the same test databases and empties their tables.

The process that starts a run holds an operating system lock on ``pytest_run.lock``. The system drops the lock when
that process dies, so a killed or crashed run leaves no lock behind. One exception, on Linux: a child made by a plain
fork shares its parent's locks, so when the parent is killed they stay held until that child ends too.

The files are tracked and only ever opened for reading: a shell that may not write in the checkout still takes the
lock. A run that cannot take it stops before it opens a connection, and so does one whose lock file is missing.

A killed process can leave its xdist workers alive, and they still write to the databases. Each worker therefore holds
a share of ``pytest_workers.lock`` until it dies, and a run does not start while any share is held.

``claim`` is called by the installed plugin (``db/pytest_guard.py``) and again by ``tests/conftest.py``, for a run
that did not load the plugin.

The records in the temporary folder say who holds a lock, for the refusal's message. They never decide whether a lock
is held. The holder's record does decide whether a run that finds the run lock held was started by the holder, and so
may go on. A test that starts a run must therefore pass on its own environment, the temporary folder included, or that
run is refused.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import stat
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from datetime import datetime, timezone
from functools import partial
from pathlib import Path

import pytest

RUN_LOCK = Path(__file__).resolve().with_name("pytest_run.lock")
WORKERS_LOCK = RUN_LOCK.with_name("pytest_workers.lock")
# Set by a run for the processes it starts. The record holds only its hash, so nobody can look a valid one up.
TOKEN = "ALPHADECK_TEST_RUN_TOKEN"
_RECORD_WAIT_S = 1.0  # a run writes its record just after it takes the lock
# How long a share may stay held before a new run is refused: a worker can still be exiting as the next run starts.
_SETTLE_S = 2.0
_CLAIMED: pytest.StashKey[bool] = pytest.StashKey()

if sys.platform == "win32":
    import msvcrt

    # Windows refuses reads of a locked byte, so the lock sits far past the end of the file. ``msvcrt`` has no shared
    # lock: a share is one byte of the range, and the whole lock is all of them.
    _FIRST_BYTE = 1 << 30
    _SHARES = 256

    def _lock_bytes(fd: int, mode: int, first: int, count: int) -> bool:
        os.lseek(fd, first, os.SEEK_SET)
        try:
            msvcrt.locking(fd, mode, count)
        except PermissionError:
            return False  # quiet: another process holds one of them, which the caller reports
        return True

    def _try_lock(fd: int) -> bool:
        return _lock_bytes(fd, msvcrt.LK_NBLCK, _FIRST_BYTE, _SHARES)

    def _try_share(fd: int) -> bool:
        return any(_lock_bytes(fd, msvcrt.LK_NBLCK, _FIRST_BYTE + n, 1) for n in range(_SHARES))

    def _unlock(fd: int) -> None:
        _lock_bytes(fd, msvcrt.LK_UNLCK, _FIRST_BYTE, _SHARES)

else:
    import fcntl

    def _flock(fd: int, mode: int) -> bool:
        try:
            fcntl.flock(fd, mode | fcntl.LOCK_NB)
        except BlockingIOError:
            return False  # quiet: another process holds it, which the caller reports
        return True

    def _try_lock(fd: int) -> bool:
        return _flock(fd, fcntl.LOCK_EX)

    def _try_share(fd: int) -> bool:
        return _flock(fd, fcntl.LOCK_SH)

    def _unlock(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_UN)


def claim(config: pytest.Config) -> None:
    """Take the checkout's run lock for this run, or stop the run. Call it before anything connects.

    Three kinds of process pass without taking it: a ``--collect-only`` run, which runs no test and empties no table;
    an xdist worker, known by what xdist puts on its config; and a run started by the run that holds the lock.
    The last two can outlive a killed holder, so each takes a share of the workers' lock.
    """
    if config.option.collectonly or config.stash.get(_CLAIMED, False):
        return
    if hasattr(config, "workerinput"):
        _take_share(config)
    else:
        _take_run_lock(config)
    config.stash[_CLAIMED] = True


def _take_run_lock(config: pytest.Config) -> None:
    fd = _open(RUN_LOCK)
    if not _locked(_try_lock, fd, RUN_LOCK):
        os.close(fd)
        holder = _read_record()
        if _started_this_process(holder):
            _take_share(config)
            return
        raise pytest.UsageError(_held_message(holder))
    config.add_cleanup(partial(_release, fd))
    token = secrets.token_hex(16)
    os.environ[TOKEN] = token
    _write_record(
        {
            "pid": os.getpid(),
            "started": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
            "command": subprocess.list2cmdline(sys.orig_argv),
            "token_sha256": _sha256(token),
        }
    )
    _refuse_live_workers()


def _take_share(config: pytest.Config) -> None:
    """Hold a share of the workers' lock. Nothing here releases it: the system does when this process dies."""
    fd = _open(WORKERS_LOCK)
    if not _settled(_try_share, fd):  # a starting run holds the whole lock for an instant
        raise pytest.UsageError("refusing to start: no share of the workers' lock could be taken")
    note = _worker_note(os.getpid())
    try:
        note.touch()
    except OSError:
        pass  # quiet: the lock holds without it; a refusal then cannot name this pid
    config.add_cleanup(partial(_remove, note))


def _refuse_live_workers() -> None:
    """Stop this run while a process of an earlier one holds a share."""
    fd = _open(WORKERS_LOCK)
    free = _settled(_try_lock, fd)
    notes = list(_record_path().parent.glob(_worker_note("*").name))
    if free:
        _unlock(fd)
    os.close(fd)
    if not free:
        raise pytest.UsageError(_workers_message(sorted(n.suffix[1:] for n in notes)))
    for note in notes:
        _remove(note)  # left by workers that were killed


def _settled(take: Callable[[int], bool], fd: int) -> bool:
    deadline = time.monotonic() + _SETTLE_S
    while not _locked(take, fd, WORKERS_LOCK):
        if time.monotonic() > deadline:
            return False
        time.sleep(0.05)
    return True


def _release(fd: int) -> None:
    os.environ.pop(TOKEN, None)
    _remove(_record_path())
    _unlock(fd)
    os.close(fd)


def _open(path: Path) -> int:
    """Open a lock file for reading, or stop the run. Linux also opens and locks a directory, so the kind is checked."""
    try:
        fd = os.open(path, os.O_RDONLY)
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            os.close(fd)
            raise OSError(f"not a regular file: {path}")
        return fd
    except OSError as exc:
        raise pytest.UsageError(_unusable_message(path, exc)) from exc


def _locked(take: Callable[[int], bool], fd: int, path: Path) -> bool:
    try:
        return take(fd)
    except OSError as exc:
        os.close(fd)
        raise pytest.UsageError(_unusable_message(path, exc)) from exc


def _unusable_message(path: Path, exc: OSError) -> str:
    return (
        f"refusing to start the test run: its lock file cannot be used ({exc}).\n"
        f"Restore it from the checkout's root: git checkout HEAD -- backend/db/{path.name}"
    )


def _held_message(holder: dict | None) -> str:
    if holder is None:
        who = "  (its details could not be read: look for a running python -m pytest)"
    else:
        who = (
            f"  pid:     {holder.get('pid')}\n"
            f"  started: {holder.get('started')}\n"
            f"  command: {holder.get('command')}"
        )
    return (
        "refusing to start the test run: another pytest run is in flight in this checkout, and both would empty "
        f"the same test databases.\n{who}\nWait for it to end, or stop it if it is yours."
    )


def _workers_message(pids: list[str]) -> str:
    who = ", ".join(pids) or "not known: look for a leftover python process"
    return (
        "refusing to start the test run: a worker of a killed run is still alive in this checkout, or a run that "
        "one of its tests started, and it can still write to the same test databases.\n"
        f"  pids (some may have ended): {who}\n"
        "Wait for them to exit, or stop them if they are yours."
    )


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _started_this_process(holder: dict | None) -> bool:
    token = os.environ.get(TOKEN)
    return bool(token and holder and holder.get("token_sha256") == _sha256(token))


def _record_path() -> Path:
    checkout = _sha256(str(RUN_LOCK))[:12]
    return Path(tempfile.gettempdir()) / f"alphadeck-pytest-{checkout}.json"


def _worker_note(pid: int | str) -> Path:
    """An empty file that says ``pid`` took a share. A killed process leaves its own behind."""
    return _record_path().with_suffix(f".worker.{pid}")


def _read_record() -> dict | None:
    """The holder's record, or ``None`` when there is none to read."""
    deadline = time.monotonic() + _RECORD_WAIT_S
    while True:
        try:
            record = json.loads(_record_path().read_text(encoding="utf-8"))
            return record if isinstance(record, dict) else None
        except (OSError, ValueError):
            if time.monotonic() > deadline:
                return None  # quiet: the message says the details could not be read
            time.sleep(0.05)  # quiet: tried again


def _write_record(record: dict) -> None:
    """Replace the record in one step. Windows refuses that while another process reads the old one, so it is tried
    again. When it still fails, the old record goes, so it cannot name the wrong run."""
    path = _record_path()
    fresh = path.with_suffix(f".{os.getpid()}")
    for _ in range(20):
        try:
            fresh.write_text(json.dumps(record), encoding="utf-8")
            os.replace(fresh, path)
            return
        except OSError:
            time.sleep(0.05)  # quiet: the lock holds without a record, and the message says so
    _remove(fresh)
    _remove(path)


def _remove(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass  # quiet: a file left in the temporary folder decides nothing
