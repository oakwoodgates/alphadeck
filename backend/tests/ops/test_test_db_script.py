"""``scripts/test-db.sh``, which makes the backend tests' own Postgres, run for real against a stand-in ``docker``.

Every test runs the real script under bash with a fake ``docker`` first on PATH. The server it manages is shared by
every worktree, so no test may reach a Docker daemon: the launcher refuses to start the script unless ``docker``
resolves to the fake, and ``DOCKER_HOST`` points at a dead port besides.

The fake keeps one container and one volume as files: what each file holds is its state or its label, and a file
that is absent is a container or volume that does not exist. It logs every call, so a test asserts what the script
did and not only what it said.
"""

from __future__ import annotations

import ast
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest

from tests.shell_support import NO_SHELL_REASON, find_shell

_REPO = Path(__file__).resolve().parents[3]
_SCRIPT = _REPO / "scripts" / "test-db.sh"
_TESTDB = _REPO / "backend" / "db" / "testdb.py"

CONTAINER = "alphadeck-test-postgres"
VOLUME = "alphadeck_test_pgdata"
# The label a container made with today's settings carries.
SPEC = (
    "postgres:16 port=5599 user=alphadeck_test db=alphadeck_test_maint memory=2g "
    "-c synchronous_commit=off -c max_connections=200"
)

_BASH = find_shell("bash")
pytestmark = pytest.mark.skipif(_BASH is None, reason=NO_SHELL_REASON)

_FAKE_DOCKER = r"""#!/usr/bin/env bash
echo "$*" >> "$SHIM_LOG"
[ -z "${FAKE_NO_DAEMON-}" ] || { echo "Cannot connect to the Docker daemon" >&2; exit 1; }
cd "$SHIM_STATE"
case "$1 $2" in
  "container ls")      if [ -f state ]; then cat state; fi ;;
  "container inspect") cat label ;;
  "volume inspect")    [ -f volume ] || exit 1; cat volume ;;
  "volume create")     echo data > volume ;;
  "volume rm")         rm volume ;;
  "run --detach")
    if [ -n "${FAKE_RUN_FAIL-}" ]; then echo "port is already allocated" >&2; exit 125; fi
    for a in "$@"; do case "$a" in alphadeck.test-db=*) echo "${a#*=}" > label ;; esac; done
    echo running > state ;;
  "start "*)           echo running > state ;;
  "stop "*)            echo exited > state ;;
  "rm --force")        rm state label ;;
  "logs --tail")       echo "the server's last words" ;;
  "exec "*)
    case "$3" in
      pg_isready) [ -z "${FAKE_SILENT-}" ] ;;
      psql)       [ -z "${FAKE_NO_COUNT-}" ] || { echo "connection refused" >&2; exit 2; }
                  echo "${FAKE_SESSIONS:-0}" ;;
      *)          echo "fake docker: unexpected exec: $*" >&2; exit 64 ;;
    esac ;;
  *) echo "fake docker: unexpected: $*" >&2; exit 64 ;;
esac
"""

_LAUNCH = r"""
shim="$1"; shift
if [ -x /usr/bin/cygpath ]; then shim="$(/usr/bin/cygpath -u "$shim")"; fi
export PATH="$shim:/usr/bin:/bin:$PATH"
if [ "$(command -v docker)" != "$shim/docker" ]; then
  echo "LAUNCHER: docker resolves to '$(command -v docker)', not the fake; refusing to run the script" >&2
  exit 99
fi
exec "$BASH" "$@"
"""

# The docker calls that only read. Everything else changes the container or the volume.
_READS = ("container ls", "container inspect", "volume inspect", "exec ", "logs ")


@dataclass
class Result:
    code: int
    out: str  # stdout and stderr, merged
    calls: list[str]

    @property
    def changes(self) -> list[str]:
        return [c for c in self.calls if not c.startswith(_READS)]


class Server:
    """The stand-in Docker's one container and one volume, and the script run against them."""

    def __init__(self, tmp_path: Path) -> None:
        self.shims = tmp_path / "shims"
        self.shims.mkdir()
        fake = self.shims / "docker"
        fake.write_bytes(_FAKE_DOCKER.encode("utf-8"))  # LF: a text-mode write adds CRs on Windows
        fake.chmod(0o755)
        self.dir = tmp_path / "state"
        self.dir.mkdir()
        self.log = tmp_path / "docker.log"

    def has(self, state: str, label: str = SPEC, volume: str | None = "data") -> Server:
        """Start from a container in this state; an empty label is one the script did not make."""
        self.put("state", state)
        self.put("label", label)
        if volume is not None:
            self.put("volume", volume)
        return self

    def put(self, name: str, text: str) -> None:
        (self.dir / name).write_bytes(f"{text}\n".encode())

    def held(self) -> dict[str, str]:
        return {p.name: p.read_text(encoding="utf-8").strip() for p in self.dir.iterdir()}

    def run(self, *args: str, **fake: str) -> Result:
        dropped = ("FAKE_", "SHIM_", "DOCKER_", "TEST_DB_")
        env = {k: v for k, v in os.environ.items() if not k.startswith(dropped)}
        env.update(
            SHIM_LOG=self.log.as_posix(),
            SHIM_STATE=self.dir.as_posix(),
            TEST_DB_WAIT_S="0",  # one try: a server that does not answer fails at once
            DOCKER_HOST="tcp://127.0.0.1:9",
            **fake,
        )
        proc = subprocess.run(
            [_BASH, "-c", _LAUNCH, "launch", str(self.shims), _SCRIPT.as_posix(), *args],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            encoding="utf-8",
            errors="replace",
            timeout=60,
        )
        assert proc.returncode != 99, proc.stdout  # the launcher's guard
        assert "fake docker: unexpected" not in proc.stdout, proc.stdout
        calls = self.log.read_text(encoding="utf-8").splitlines() if self.log.exists() else []
        return Result(proc.returncode, proc.stdout, calls)


@pytest.fixture
def server(tmp_path) -> Server:
    return Server(tmp_path)


def _last_line(r: Result) -> str:
    return r.out.strip().splitlines()[-1]


# ---- up ----


def test_up_makes_the_volume_and_the_container_on_loopback_only(server):
    r = server.run("up")
    assert r.code == 0, r.out
    assert _last_line(r) == f"OK: {CONTAINER} answers on localhost:5599"
    volume, run = r.changes
    assert volume == f"volume create --label alphadeck.test-db=data {VOLUME}"
    assert run.startswith(f"run --detach --name {CONTAINER} ")
    published = [w for w in run.split() if w.endswith(":5432")]
    assert published == ["127.0.0.1:5599:5432", "[::1]:5599:5432"]
    assert f"--volume {VOLUME}:/var/lib/postgresql/data" in run
    assert server.held() == {"state": "running", "label": SPEC, "volume": "data"}


def test_up_again_changes_nothing(server):
    r = server.has("running").run("up")
    assert r.code == 0, r.out
    assert _last_line(r).startswith("OK:")
    assert r.changes == []


def test_up_starts_a_stopped_container_and_keeps_its_volume(server):
    r = server.has("exited").run("up")
    assert r.code == 0, r.out
    assert r.changes == [f"start {CONTAINER}"]


def test_up_mounts_a_volume_it_made_before(server):
    server.put("volume", "data")
    r = server.run("up")
    assert r.code == 0, r.out
    assert [c.split()[0] for c in r.changes] == ["run"]


@pytest.mark.parametrize(
    "label, says", [("", "did not make it"), ("postgres:15 port=5599", "made with other settings")]
)
def test_up_refuses_a_container_it_did_not_make_as_it_is_now(server, label, says):
    r = server.has("exited", label=label).run("up")
    assert r.code == 1
    assert _last_line(r).startswith("FAIL:") and says in r.out
    assert r.changes == []


def test_up_refuses_to_mount_a_volume_it_did_not_make(server):
    server.put("volume", "")
    r = server.run("up")
    assert r.code == 1
    assert f"the volume {VOLUME} exists and this script did not make it" in r.out
    assert r.changes == []


@pytest.mark.parametrize(
    "fake, says",
    [
        ({"FAKE_NO_DAEMON": "1"}, "Docker did not answer"),
        ({"FAKE_RUN_FAIL": "1"}, "was not created (is port 5599 taken?)"),
        ({"FAKE_SILENT": "1"}, "did not answer within 0s"),
    ],
)
def test_up_fails_when_the_server_does_not_come_up(server, fake, says):
    r = server.run("up", **fake)
    assert r.code == 1
    assert _last_line(r).startswith("FAIL:") and says in r.out
    assert "OK:" not in r.out


# ---- stop and reset: what they refuse ----


@pytest.mark.parametrize("command", ["stop", "reset"])
@pytest.mark.parametrize("state", ["running", "paused", "exited"])
def test_a_container_without_the_label_is_left_alone(server, command, state):
    before = server.has(state, label="").held()
    r = server.run(command)
    assert r.code == 1
    assert f"the container {CONTAINER} exists and this script did not make it" in r.out
    assert r.changes == [] and server.held() == before


@pytest.mark.parametrize("state", ["running", "exited", None])
def test_reset_leaves_a_volume_without_the_label_and_its_container_alone(server, state):
    """``stop`` never touches the volume, so only ``reset`` asks."""
    if state is None:
        server.put("volume", "")
    else:
        server.has(state, volume="")
    before = server.held()
    r = server.run("reset")
    assert r.code == 1
    assert f"the volume {VOLUME} exists and this script did not make it" in r.out
    assert r.changes == [] and server.held() == before


@pytest.mark.parametrize("command", ["stop", "reset"])
@pytest.mark.parametrize("state", ["running", "paused", "restarting"])
def test_sessions_that_cannot_be_counted_refuse_and_name_the_step_by_hand(server, command, state):
    before = server.has(state).held()
    r = server.run(command, FAKE_NO_COUNT="1")
    assert r.code == 1
    assert "could not count the sessions" in r.out
    assert f"docker stop {CONTAINER}" in _last_line(r)
    assert r.changes == [] and server.held() == before


@pytest.mark.parametrize("command", ["stop", "reset"])
def test_a_connected_session_refuses(server, command):
    before = server.has("running").held()
    r = server.run(command, FAKE_SESSIONS="3")
    assert r.code == 1
    assert f"3 session(s) connected to {CONTAINER}" in r.out
    assert r.changes == [] and server.held() == before


# ---- stop and reset: what they do when nothing is connected ----


def test_stop_keeps_the_databases(server):
    r = server.has("running").run("stop")
    assert r.code == 0, r.out
    assert r.changes == [f"stop {CONTAINER}"]
    assert server.held()["volume"] == "data"


def test_stop_has_nothing_to_do_when_nothing_runs(server):
    assert server.run("stop").code == 0
    r = server.has("exited").run("stop", FAKE_NO_COUNT="1")  # no server to count on, and no need
    assert r.code == 0, r.out
    assert r.changes == []


@pytest.mark.parametrize("state, count", [("running", {}), ("exited", {"FAKE_NO_COUNT": "1"})])
def test_reset_removes_both_and_makes_them_again(server, state, count):
    r = server.has(state, label="postgres:15 port=5599").run("reset", **count)
    assert r.code == 0, r.out
    assert [" ".join(c.split()[:2]) for c in r.changes] == [
        "rm --force",
        "volume rm",
        "volume create",
        "run --detach",
    ]
    assert r.changes[0].endswith(f" {CONTAINER}") and r.changes[1].endswith(f" {VOLUME}")
    assert server.held()["label"] == SPEC


# ---- status, usage and the file itself ----


def test_status_says_whether_it_answers(server):
    assert "is not there; run: bash scripts/test-db.sh up" in server.run("status").out
    r = server.has("running").run("status", FAKE_SESSIONS="2")
    assert r.code == 0 and "2 session(s) connected" in r.out
    assert server.run("status", FAKE_SILENT="1").code == 1


@pytest.mark.parametrize("args", [(), ("down",), ("up", "now")])
def test_a_wrong_command_line_reaches_no_docker(server, args):
    r = server.run(*args)
    assert r.code == 2
    assert r.calls == []


def test_the_script_and_the_harness_name_the_same_server():
    """Read as text: the harness imports psycopg, which the job that runs these tests does not install."""
    constants = {}
    for node in ast.parse(_TESTDB.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant):
            constants[node.targets[0].id] = str(node.value.value)
    script = _SCRIPT.read_text(encoding="utf-8")
    for shell_name, constant in {
        "PORT": "TEST_PORT",
        "DB_USER": "TEST_USER",
        "DB_PASSWORD": "TEST_PASSWORD",
        "MAINT_DB": "TEST_MAINTENANCE_DB",
    }.items():
        assert f'\n{shell_name}="{constants[constant]}"\n' in script


def test_the_script_is_lf_with_an_env_bash_shebang():
    raw = _SCRIPT.read_bytes()
    assert raw.startswith(b"#!/usr/bin/env bash\n")
    assert b"\r" not in raw
