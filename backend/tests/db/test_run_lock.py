"""One pytest run at a time in a checkout (``db/run_lock.py``), proved with real child runs.

Most children run in a throwaway checkout: a copy of the few ``db/`` files a run loads, with a lock file of its own.
It has no ``conftest.py``, so they make and open no database, and they cannot meet the run these tests are part of.
The children that run in this checkout are refused, or only collect.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from db import run_lock
from tests.source_tree import BACKEND

REFUSED = 4  # pytest's exit code for a usage error
IN_FLIGHT = "another pytest run is in flight in this checkout"
LEFT_ALIVE = "a worker of a killed run is still alive in this checkout"
_LOCKS = ("pytest_run.lock", "pytest_workers.lock")
_COPIED = ("__init__.py", "pytest_guard.py", "run_lock.py", "testdb.py", *_LOCKS)
_WAIT_S = 50  # the bound on a child that never answers; every wait ends on a signal before it

_CHILD_TESTS = {
    "test_quick.py": "def test_quick():\n    pass\n",
    # says it is running, then runs until it is told to go
    "test_held.py": """
import os, pathlib, time
import pytest

@pytest.mark.parametrize("n", range(int(os.environ.get("HELD", "1"))))
def test_held(n):
    pathlib.Path(f"ready-{os.getpid()}").touch()
    deadline = time.monotonic() + 100
    while not pathlib.Path("go").exists():
        assert time.monotonic() < deadline
        time.sleep(0.05)
""",
    # a worker in a test that nothing interrupts: xdist's own ways to end a worker whose starter died wait too
    "test_stuck.py": """
import os, pathlib, time
import pytest

def wait():
    deadline = time.monotonic() + 100
    while not pathlib.Path("go").exists() and time.monotonic() < deadline:
        try:
            time.sleep(0.05)
        except KeyboardInterrupt:
            pass

real_exit = os._exit

def late_exit(code):
    wait()
    real_exit(code)

@pytest.mark.parametrize("n", range(2))
def test_stuck(n):
    os._exit = late_exit
    pathlib.Path(f"ready-{os.getpid()}").touch()
    wait()
""",
    "test_dies.py": "import os\n\ndef test_dies():\n    os._exit(9)\n",
    # starts a run of its own, as tests/db/test_testdb.py does
    "test_nested.py": """
import os, subprocess, sys

def test_nested():
    target = os.environ.get("NESTED", "t/test_quick.py")
    r = subprocess.run([sys.executable, "-m", "pytest", target], capture_output=True, text=True)
    assert r.returncode == 0 and "1 passed" in r.stdout, r.stdout + r.stderr
""",
    "test_token.py": f"""
import os, pathlib

def test_token():
    pathlib.Path("token").write_text(os.environ[{run_lock.TOKEN!r}])
""",
}


def _env(**extra: str) -> dict[str, str]:
    """This process's environment as a shell apart from any run would have it."""
    dropped = (run_lock.TOKEN, "ALPHADECK_TEST_DB", "DATABASE_URL", "PYTEST_ADDOPTS")
    env = {
        k: v for k, v in os.environ.items() if k not in dropped and not k.startswith("PYTEST_XDIST")
    }
    return {**env, **extra}


class Checkout:
    def __init__(self, root: Path):
        self.root, self.temp = root / "checkout", root / "temp"
        self.started: list[subprocess.Popen] = []
        self.temp.mkdir()
        (self.root / "db").mkdir(parents=True)
        for name in _COPIED:
            shutil.copy(BACKEND / "db" / name, self.root / "db" / name)
        (self.root / "t").mkdir()
        for name, text in _CHILD_TESTS.items():
            (self.root / "t" / name).write_text(text, encoding="utf-8")

    def _kwargs(self, extra: dict[str, str]) -> dict:
        temp = dict.fromkeys(("TMPDIR", "TEMP", "TMP"), str(self.temp))
        return {"cwd": self.root, "env": _env(**temp, **extra), "text": True}

    def run(self, *args: str, **extra: str) -> tuple[int, str]:
        """Run pytest here to its end: the exit code and all it printed."""
        r = subprocess.run(
            [sys.executable, "-m", "pytest", *args],
            capture_output=True,
            timeout=_WAIT_S,
            **self._kwargs(extra),
        )
        return r.returncode, r.stdout + r.stderr

    def start(
        self, *args: str, held: int = 1, file: str = "test_held.py", **extra: str
    ) -> tuple[subprocess.Popen, list[int]]:
        """Start a run of ``file`` and wait until ``held`` processes are in one of its tests. Returns it with their
        pids."""
        proc = subprocess.Popen(
            [sys.executable, "-m", "pytest", f"t/{file}", *args],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            **self._kwargs({"HELD": str(held), **extra}),
        )
        self.started.append(proc)
        until(lambda: len(self.ready()) >= held or proc.poll() is not None)
        assert proc.poll() is None, proc.communicate()[0]
        return proc, self.ready()

    def ready(self) -> list[int]:
        return [int(p.name.split("-")[1]) for p in self.root.glob("ready-*")]

    def finish(self, proc: subprocess.Popen) -> tuple[int, str]:
        """Let a started run go on to its end."""
        (self.root / "go").touch()
        out = proc.communicate(timeout=_WAIT_S)[0]
        return proc.returncode, out

    def record(self) -> Path:
        return next(self.temp.glob("alphadeck-pytest-*.json"))

    def starter(self) -> int:
        """The pid of the process that holds the run lock."""
        return json.loads(self.record().read_text(encoding="utf-8"))["pid"]


def until(true) -> None:
    deadline = time.monotonic() + _WAIT_S
    while not true():
        assert time.monotonic() < deadline, "the child never answered"
        time.sleep(0.02)


def kill(pid: int) -> None:
    """End one process with no chance to clean up (on Windows, SIGTERM does that)."""
    os.kill(pid, getattr(signal, "SIGKILL", signal.SIGTERM))


@pytest.fixture
def checkout(tmp_path):
    made = Checkout(tmp_path)
    yield made
    (made.root / "go").touch()
    for proc in made.started:
        proc.communicate(timeout=_WAIT_S)


# ---- a second run ----


def test_a_second_run_is_refused_and_the_first_goes_on(checkout):
    first, [pid] = checkout.start()
    code, said = checkout.run("t/test_quick.py")
    assert code == REFUSED and IN_FLIGHT in said, said
    assert re.search(rf"pid: +{pid}\n", said), said
    assert re.search(r"started: +\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d", said), said
    assert re.search(r"command: .*-m pytest t/test_held\.py", said), said
    assert "passed" not in said
    code, said = checkout.finish(first)
    assert code == 0 and "1 passed" in said, said


def test_no_way_of_starting_a_second_run_gets_past_the_lock(checkout):
    checkout.start()
    for args, extra in (
        (("--noconftest", "-o", "addopts="), {}),
        (("--setup-only",), {}),
        ((), {"ALPHADECK_TEST_DB": "alphadeck_test_pinned"}),
        ((), {"PYTEST_XDIST_WORKER": "gw0"}),
        ((), {run_lock.TOKEN: "made-up"}),
    ):
        code, said = checkout.run("t/test_quick.py", *args, **extra)
        assert code == REFUSED and IN_FLIGHT in said, (args, extra, said)


def test_a_second_run_is_refused_when_the_holder_left_no_record(checkout):
    checkout.start()
    checkout.record().unlink()
    code, said = checkout.run("t/test_quick.py")
    assert code == REFUSED and IN_FLIGHT in said, said
    assert "details could not be read" in said


def test_a_collect_only_run_neither_takes_the_lock_nor_is_refused(checkout):
    first, _ = checkout.start()
    code, said = checkout.run("t/test_quick.py", "--collect-only", "-q")
    assert code == 0 and "1 test collected" in said, said
    code, said = checkout.run("t/test_quick.py")  # the first run still holds the lock
    assert code == REFUSED, said
    assert checkout.finish(first)[0] == 0
    checkout.run("t/test_quick.py", "--collect-only")
    assert not list(checkout.temp.glob("alphadeck-pytest-*"))  # a holder would have left a record


@pytest.mark.parametrize("plugin", [(), ("-p", "no:alphadeck_db_guard")])
def test_this_very_run_refuses_a_second_one(plugin):
    """In this checkout, against the run this test is part of. With the plugin off, ``tests/conftest.py`` alone
    refuses. The child names a file that opens no database, so it would do no harm if it ran."""
    child = [sys.executable, "-m", "pytest", "tests/ops/test_packaging.py", *plugin]
    r = subprocess.run(
        child, cwd=BACKEND, env=_env(), capture_output=True, text=True, timeout=_WAIT_S
    )
    assert r.returncode == REFUSED and IN_FLIGHT in r.stderr, r.stdout + r.stderr


# ---- the processes of one run ----


def test_a_runs_own_workers_are_not_refused(checkout):
    code, said = checkout.run("t/test_quick.py", "t/test_token.py", "-n", "2")
    assert code == 0 and "2 passed" in said, said


@pytest.mark.parametrize("args", [(), ("-n", "1")])
def test_a_run_started_by_a_test_passes(checkout, args):
    code, said = checkout.run("t/test_nested.py", *args)
    assert code == 0 and "1 passed" in said, said


def test_the_token_of_a_run_that_ended_opens_nothing(checkout):
    assert checkout.run("t/test_token.py")[0] == 0
    token = (checkout.root / "token").read_text()
    checkout.start()
    code, said = checkout.run("t/test_quick.py", **{run_lock.TOKEN: token})
    assert code == REFUSED and IN_FLIGHT in said, said


# ---- a run that ended badly ----


def test_a_killed_run_blocks_nothing(checkout):
    first, [pid] = checkout.start()
    kill(pid)
    first.wait(timeout=_WAIT_S)
    assert checkout.record().exists()  # it cleaned nothing up
    code, said = checkout.run("t/test_quick.py")
    assert code == 0 and "1 passed" in said, said


def test_a_crashed_run_blocks_nothing(checkout):
    assert checkout.run("t/test_dies.py")[0] == 9
    code, said = checkout.run("t/test_quick.py")
    assert code == 0 and "1 passed" in said, said


# ---- what a killed run leaves alive ----


def _refused_until_killed(checkout, first, pids):
    """The starter is killed and ``pids`` live on: the next run is refused and names them, and one after they
    are gone passes."""
    kill(checkout.starter())
    first.wait(timeout=_WAIT_S)
    for _ in range(2):  # a refused run changes nothing for the next
        code, said = checkout.run("t/test_quick.py")
        assert code == REFUSED and LEFT_ALIVE in said, said
        named = re.search(r"pids .*: (.*)", said)[1]
        assert set(map(str, pids)) <= set(named.split(", ")), said
    for pid in pids:
        kill(pid)
    code, said = checkout.run("t/test_quick.py")
    assert code == 0 and "1 passed" in said, said
    assert not list(checkout.temp.glob("alphadeck-pytest-*"))  # nor a file of the killed run


def test_live_workers_of_a_killed_run_block_the_next_until_they_are_gone(checkout):
    first, pids = checkout.start("-n", "2", held=2, file="test_stuck.py")
    _refused_until_killed(checkout, first, pids)


def test_a_run_a_killed_runs_test_started_blocks_the_next_too(checkout):
    first, pids = checkout.start(file="test_nested.py", NESTED="t/test_held.py")
    _refused_until_killed(checkout, first, pids)


def test_runs_started_back_to_back_are_never_refused(checkout):
    for n in range(4):
        code, said = checkout.run("t/test_quick.py", "t/test_token.py", "-n", "2")
        assert code == 0 and "2 passed" in said, (n, said)


# ---- the lock files ----


@pytest.mark.parametrize("name", _LOCKS)
def test_a_run_without_its_lock_file_stops_and_says_how_to_restore_it(checkout, name):
    lock = checkout.root / "db" / name
    lock.unlink()
    code, said = checkout.run("t/test_quick.py")
    assert code == REFUSED and "passed" not in said, said
    assert f"git checkout HEAD -- backend/db/{name}" in said
    lock.mkdir()  # there, and not a file that opens
    code, said = checkout.run("t/test_quick.py")
    assert code == REFUSED and "its lock file cannot be used" in said, said


def test_the_lock_files_are_in_git():
    tracked = subprocess.run(
        ["git", "ls-files", "--", "db/*.lock"], cwd=BACKEND, capture_output=True, text=True
    )
    assert tracked.stdout.split() == [f"db/{name}" for name in _LOCKS]
