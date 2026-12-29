"""``scripts/deploy.sh`` (I4) — the prod deploy wrapper, run for real against PATH-shimmed fakes.

Every test runs the REAL script under bash, in a throwaway copy of the repo root (``tmp_path``: the
script, a ``.git`` directory, a ``.env``), with fake ``git`` / ``docker`` / ``curl`` / ``date`` first on
PATH. No Docker daemon, no prod endpoint and no real repository is ever touched: the launcher refuses
to start the script unless all four commands resolve to the shims, and ``DOCKER_HOST`` points at a dead
port in case anything slipped past it.

The fakes log every call (``SHIM_LOG``), so a test asserts what the script DID, not only what it printed.
``docker exec -i <backend> python -c <parse>`` runs the script's own /admin/status parser on this
interpreter, so the parse under test is the real one; the pg_locks read is canned (``FAKE_LOCK``).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest

from tests.shell_support import NO_SHELL_REASON, find_shell

_REPO = Path(__file__).resolve().parents[3]
_SCRIPT = _REPO / "scripts" / "deploy.sh"

HEAD = "4f1c0de5" * 5  # the checkout's HEAD in every test (40 hex chars, like `git rev-parse HEAD`)
OTHER = "b0b0cafe" * 5
OLD = "0ld5ha00" * 5  # the sha a container NOT rebuilt by the test still carries
_QUIET_HOUR = "2026-10-16 14:05 EDT"
# The two loopback addresses every local read tries, IPv6 first (never plain `localhost`).
ADMIN_V6 = "http://[::1]:8000/admin/status"
ADMIN_V4 = "http://127.0.0.1:8000/admin/status"
PROXY_V6 = "http://[::1]:8080/api/health"
PROXY_V4 = "http://127.0.0.1:8080/api/health"


_BASH = find_shell("bash")
pytestmark = pytest.mark.skipif(_BASH is None, reason=NO_SHELL_REASON)

# --- the fakes ----------------------------------------------------------------------------------------

_FAKE_GIT = r"""#!/usr/bin/env bash
echo "git $*" >> "$SHIM_LOG"
case "$1" in
  status)       printf '%s' "${FAKE_GIT_STATUS-}" ;;
  symbolic-ref) [ -n "${FAKE_GIT_BRANCH-main}" ] || exit 1; echo "${FAKE_GIT_BRANCH-main}" ;;
  rev-parse)
    case "$2" in
      HEAD)        echo "$FAKE_HEAD" ;;
      origin/main) echo "${FAKE_ORIGIN_MAIN:-$FAKE_HEAD}" ;;
      *)           echo "fake git: unexpected: $*" >&2; exit 64 ;;
    esac ;;
  fetch)        [ -z "${FAKE_GIT_FETCH_FAIL-}" ] || { echo "fatal: unable to access origin" >&2; exit 128; } ;;
  ls-remote)    printf '%s\trefs/heads/main\n' "${FAKE_ORIGIN_MAIN:-$FAKE_HEAD}" ;;
  *)            echo "fake git: unexpected: $*" >&2; exit 64 ;;
esac
"""

# Answers per zone, ignoring the format: the script asks for "%Y-%m-%d %H:%M %Z".
_FAKE_DATE = r"""#!/usr/bin/env bash
echo "date TZ=${TZ-} $*" >> "$SHIM_LOG"
case "${TZ-}" in
  America/New_York)         echo "${FAKE_DATE_IANA-$FAKE_NOW}" ;;
  'EST5EDT,M3.2.0,M11.1.0') echo "${FAKE_DATE_POSIX-$FAKE_NOW}" ;;
  *) echo "fake date: unexpected TZ='${TZ-}'" >&2; exit 64 ;;
esac
"""

# Per-address behavior (the Docker Desktop IPv4-loopback flake, 2026-10-29): FAKE_ADMIN_DOWN / FAKE_PROXY_DOWN
# list the hosts (e.g. "[::1]") whose connection RESETS on that endpoint (curl 56, like the real flake), and
# FAKE_ADMIN_FLAKY=N resets the first N /admin/status attempts at ANY address, then answers.
# /admin/status: the Nth ANSWERED read serves $SHIM_STATE/status_N.json (else status.json); no file = unreachable.
_FAKE_CURL = r"""#!/usr/bin/env bash
echo "curl $*" >> "$SHIM_LOG"
url="${!#}"
host="${url#http://}"; host="${host%%/*}"; host="${host%:*}"   # http://[::1]:8000/x -> [::1]
reset() { echo "curl: (56) Recv failure: Connection was reset" >&2; exit 56; }
down() { case " $1 " in *" $host "*) return 0 ;; esac; return 1; }
case "$url" in
  */admin/status)
    if down "${FAKE_ADMIN_DOWN-}"; then reset; fi
    if [ -n "${FAKE_ADMIN_CODE-}" ]; then
      echo "curl: (22) The requested URL returned error: ${FAKE_ADMIN_CODE}" >&2; exit 22
    fi
    t=$(( $(cat "$SHIM_STATE/tries" 2>/dev/null || echo 0) + 1 ))
    echo "$t" > "$SHIM_STATE/tries"
    if [ "$t" -le "${FAKE_ADMIN_FLAKY:-0}" ]; then reset; fi
    n=$(( $(cat "$SHIM_STATE/reads" 2>/dev/null || echo 0) + 1 ))
    echo "$n" > "$SHIM_STATE/reads"
    for f in "$SHIM_STATE/status_$n.json" "$SHIM_STATE/status.json"; do
      if [ -f "$f" ]; then cat "$f"; exit 0; fi
    done
    echo "curl: (7) Failed to connect to $host port 8000" >&2; exit 7 ;;
  */api/health)
    if down "${FAKE_PROXY_DOWN-}"; then echo "curl: (56) Recv failure: Connection was reset" >&2; printf '\n000'; exit 56; fi
    code="${FAKE_PROXY_CODE:-200}"
    case " $* " in
      *" -fsS "*) if [ "$code" -ge 400 ]; then
                    echo "curl: (22) The requested URL returned error: $code" >&2; printf '\n%s' "$code"; exit 22
                  fi ;;
    esac
    printf '{"status":"ok"}\n%s' "$code" ;;
  *) echo "fake curl: unexpected: $*" >&2; exit 64 ;;
esac
"""

# A `compose build` records the GIT_SHA each rebuilt backend/cron image would carry; `printenv` reads it back
# (FAKE_BUILT_SHA simulates an image that did not pick it up). Containers not rebuilt carry FAKE_OLD_SHA.
_FAKE_DOCKER = r"""#!/usr/bin/env bash
echo "docker[GIT_SHA=${GIT_SHA-<unset>}] $*" >> "$SHIM_LOG"
# FAKE_<X>_LATER: what a lock or the process list answers once the backup or the build has run
later() { if [ -f "$SHIM_STATE/acted" ] && [ -n "$1" ]; then echo "$1"; else echo "$2"; fi; }
case "$1" in
  compose)
    case " $* " in
      *" exec "*)
        : > "$SHIM_STATE/acted"
        [ -z "${FAKE_BACKUP_FAIL-}" ] || { echo "pg_dump: error: connection refused" >&2; exit 1; }
        echo "backup: wrote alphadeck-20261016T180500-label.sql (123 bytes)" ;;
      *" build "*)
        : > "$SHIM_STATE/acted"
        [ -z "${FAKE_BUILD_FAIL-}" ] || { echo "failed to solve: process did not complete" >&2; exit 17; }
        for s in backend cron; do
          built="${FAKE_BUILT_SHA-$GIT_SHA}"
          if [ "$s" = cron ]; then built="${FAKE_BUILT_SHA_CRON-$built}"; fi   # the cron alone picks up a wrong sha
          case " $* " in *" $s "*) printf '%s' "$built" > "$SHIM_STATE/image_$s" ;; esac
        done ;;
      *" up "*)
        : > "$SHIM_STATE/upped"
        for s in backend cron; do
          case " $* " in *" $s "*) ;; *) continue ;; esac
          if [ -f "$SHIM_STATE/image_$s" ]; then cp "$SHIM_STATE/image_$s" "$SHIM_STATE/sha_$s"; fi
          # FAKE_RECREATED_SHA: a no-build recreate that came up on a DIFFERENT image (the env-only check)
          if [ -n "${FAKE_RECREATED_SHA-}" ]; then printf '%s' "$FAKE_RECREATED_SHA" > "$SHIM_STATE/sha_$s"; fi
        done ;;
      *) echo "fake docker: unexpected compose: $*" >&2; exit 64 ;;
    esac ;;
  inspect)
    case "$3" in
      *Health*)       echo "${FAKE_HEALTH:-healthy}" ;;
      *State.Status*)
        [ -z "${FAKE_CRON_INSPECT_ERR-}" ] || [ -f "$SHIM_STATE/upped" ] || { printf '\n%s\n' "$FAKE_CRON_INSPECT_ERR" >&2; exit 1; }
        # FAKE_CRON_STATE_AFTER_UP: the cron's state once a `compose up` ran (a held cron that came up)
        if [ -f "$SHIM_STATE/upped" ] && [ -n "${FAKE_CRON_STATE_AFTER_UP-}" ]; then
          echo "$FAKE_CRON_STATE_AFTER_UP"
        else
          echo "${FAKE_CRON_STATE:-running}"
        fi ;;
      *) echo "fake docker: unexpected inspect: $*" >&2; exit 64 ;;
    esac ;;
  exec)
    shift
    if [ "$1" = "-i" ]; then shift; fi
    name="$1"; shift
    case "$1" in
      printenv)
        svc="${name#alphadeck-}"; svc="${svc%-1}"
        if [ -f "$SHIM_STATE/sha_$svc" ]; then cat "$SHIM_STATE/sha_$svc"; echo; else echo "${FAKE_OLD_SHA}"; fi ;;
      python)
        case "$3" in
          *LOCK_ID_EDITIONS*)
            [ -z "${FAKE_EDITIONS_LOCK_FAIL-}" ] || { echo "OperationalError: connection refused" >&2; exit 1; }
            later "${FAKE_EDITIONS_LOCK_LATER-}" "${FAKE_EDITIONS_LOCK:-free}" ;;
          *run_lock*) later "${FAKE_LOCK_LATER-}" "${FAKE_LOCK:-free}" ;;
          *) exec "$SHIM_PYTHON" -c "$3" ;;
        esac ;;
      *) echo "fake docker: unexpected exec: $*" >&2; exit 64 ;;
    esac ;;
  top)
    [ -z "${FAKE_TOP_FAIL-}" ] || { echo "Error response from daemon: ps: exit status 1" >&2; exit 1; }
    echo "PID                 COMMAND"
    later "${FAKE_TOP_LATER-}" "${FAKE_TOP-20729               sh /app/scripts/daily_cron.sh}" ;;
  logs)
    echo "daily-cron: scheduled for 22:30 (America/New_York), Mon-Fri"
    echo "${FAKE_CRON_BOOT_LINE-daily-cron: each pass bounded at 5400s - heartbeat on - backup heartbeat on}" ;;
  restart) echo "$2" ;;
  *) echo "fake docker: unexpected: $*" >&2; exit 64 ;;
esac
"""

# Puts the shims first on PATH and REFUSES to start the script unless git/docker/curl/date resolve to
# them: the guard that keeps a PATH mistake from ever reaching a real Docker daemon.
_LAUNCH = r"""
shim="$1"; shift
if [ -x /usr/bin/cygpath ]; then shim="$(/usr/bin/cygpath -u "$shim")"; fi
export PATH="$shim:/usr/bin:/bin:$PATH"
for c in git docker curl date; do
  if [ "$(command -v "$c")" != "$shim/$c" ]; then
    echo "LAUNCHER: $c resolves to '$(command -v "$c")', not the shim; refusing to run the script" >&2
    exit 99
  fi
done
exec "$BASH" "$@"
"""

_SHIMS = {"git": _FAKE_GIT, "date": _FAKE_DATE, "curl": _FAKE_CURL, "docker": _FAKE_DOCKER}


@dataclass
class Result:
    code: int
    out: str  # stdout + stderr, merged
    log: list[str]

    def calls(self, prefix: str) -> list[str]:
        return [ln for ln in self.log if ln.startswith(prefix)]

    def index(self, needle: str) -> int:
        """The position of the first logged call containing ``needle`` (fails the test if none)."""
        for i, ln in enumerate(self.log):
            if needle in ln:
                return i
        raise AssertionError(f"no logged call contains {needle!r}:\n" + "\n".join(self.log))


def _status(status: str = "healthy", alarms: tuple[str, ...] = (), unfinished=None) -> dict:
    return {
        "record": {"edge": "2026-10-15"},
        "cron": {"status": status, "detail": "a detail", "alarms": list(alarms)},
        "unfinished_run": unfinished,
    }


@pytest.fixture
def deploy(tmp_path):
    """A staged repo root + shims; returns ``run(*args, statuses=..., **env) -> Result``.

    ``statuses``: one /admin/status body for every read (a dict), or a list (the Nth read gets the Nth),
    or ``None`` for an unreachable endpoint. Default: healthy, no alarms."""
    root = tmp_path / "repo"
    (root / "scripts").mkdir(parents=True)
    shutil.copyfile(_SCRIPT, root / "scripts" / "deploy.sh")
    (root / ".git").mkdir()  # the MAIN checkout: .git is a directory (a worktree's is a file)
    (root / ".env").write_text("SLACK_WEBHOOK_URL=\n", encoding="utf-8")
    shims = tmp_path / "shims"
    shims.mkdir()
    for name, body in _SHIMS.items():
        p = shims / name
        p.write_bytes(body.encode("utf-8"))  # LF bytes: a text-mode write would add CRs on Windows
        p.chmod(0o755)
    state = tmp_path / "state"
    state.mkdir()
    log = tmp_path / "shim.log"

    def run(*args: str, statuses: object = "default", **fake: str) -> Result:
        if statuses == "default":
            statuses = _status()
        if isinstance(statuses, dict):
            (state / "status.json").write_text(json.dumps(statuses), encoding="utf-8")
        elif isinstance(statuses, list):
            for i, body in enumerate(statuses, start=1):
                (state / f"status_{i}.json").write_text(json.dumps(body), encoding="utf-8")
        env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith(("FAKE_", "DEPLOY_", "SHIM_", "DOCKER_")) and k != "GIT_SHA"
        }
        env.update(
            SHIM_LOG=log.as_posix(),
            SHIM_STATE=state.as_posix(),
            SHIM_PYTHON=Path(sys.executable).as_posix(),
            FAKE_HEAD=HEAD,
            FAKE_NOW=_QUIET_HOUR,
            FAKE_OLD_SHA=OLD,
            DEPLOY_WAIT_S="0",  # one try per readiness poll: a failing fake fails at once
            DEPLOY_POLL_S="0",
            DEPLOY_RETRY_S="0",  # no pause before the one retry of a local read
            DOCKER_HOST="tcp://127.0.0.1:9",  # belt and suspenders: no daemon answers here
            PYTHONIOENCODING="utf-8",
        )
        env.update(fake)
        proc = subprocess.run(
            [_BASH, "-c", _LAUNCH, "launch", str(shims), "scripts/deploy.sh", *args],
            cwd=root,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            encoding="utf-8",
            errors="replace",
            timeout=90,
        )
        assert proc.returncode != 99, proc.stdout  # the launcher's shim guard tripped
        lines = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
        return Result(proc.returncode, proc.stdout, lines)

    run.root = root  # type: ignore[attr-defined]
    return run


def _no_stack_change(r: Result) -> None:
    """Nothing that changes the stack ran: no backup, no build/recreate, no restart."""
    assert not [c for c in r.calls("docker") if " compose " in c or " restart " in c], r.log


# --- the file itself ------------------------------------------------------------------------------------


def test_the_script_is_LF_with_an_env_bash_shebang():
    """A CRLF checkout breaks bash on the `\\r` (the cron-sidecar lesson); .gitattributes pins *.sh to LF."""
    raw = _SCRIPT.read_bytes()
    assert raw.startswith(b"#!/usr/bin/env bash\n")
    assert b"\r" not in raw


# --- refusals: usage (exit 2, before anything runs) ------------------------------------------------------


@pytest.mark.parametrize(
    "args, says",
    [
        (["--label", "pre-deploy", "worker"], "unknown service 'worker'"),
        (["backend"], "a build needs --label"),
        (["--label", "---", "backend"], "UNLABELED, prunable dump"),
        (["--env-only", "frontend"], "--env-only recreates ONE service, cron or backend"),
        (["--env-only", "cron", "frontend"], "--env-only recreates ONE service, cron or backend"),
        (["--env-only", "backend", "cron"], "--env-only recreates ONE service, cron or backend"),
        (
            ["--env-only", "--backend-only", "backend"],
            "--backend-only cannot be combined with --env-only",
        ),
        (
            ["--env-only", "--hold-cron", "backend"],
            "--hold-cron cannot be combined with --env-only",
        ),
        (["--label", "x"], "name at least one service"),
        (["--label", "x", "--force", "backend"], "unknown option: --force"),
        (["--label", "x", "--backend-only", "frontend"], "--backend-only needs backend named"),
        (
            ["--label", "x", "--backend-only", "backend", "cron"],
            "--backend-only keeps the cron out of the deploy, so it cannot also deploy cron",
        ),
        (
            ["--env-only", "--backend-only", "cron"],
            "--backend-only cannot be combined with --env-only",
        ),
        (
            ["--label", "x", "--backend-only", "--hold-cron", "backend"],
            "--backend-only cannot be combined with --hold-cron",
        ),
    ],
)
def test_a_bad_invocation_refuses_before_running_anything(deploy, args, says):
    r = deploy(*args)
    assert r.code == 2, r.out
    assert "REFUSE: " in r.out and says in r.out
    assert r.log == []  # not even git ran


def test_help_prints_the_usage(deploy):
    r = deploy("--help")
    assert r.code == 0
    assert "scripts/deploy.sh --label <label> <service>..." in r.out
    assert "--backend-only" in r.out and "--hold-cron" in r.out
    assert r.log == []


# --- refusals: state (exit 3, nothing changed) ----------------------------------------------------------


def test_refuses_a_dirty_tree(deploy):
    r = deploy(
        "--label", "pre-deploy", "backend", FAKE_GIT_STATUS=" M backend/app/main.py\n?? x.txt"
    )
    assert r.code == 3, r.out
    assert "REFUSE: the tree is dirty" in r.out
    assert "M backend/app/main.py" in r.out
    _no_stack_change(r)


@pytest.mark.parametrize(
    "branch, says", [("claude/i4-deploy-wrapper", "claude/i4-deploy-wrapper"), ("", "detached")]
)
def test_refuses_anything_but_main(deploy, branch, says):
    r = deploy("--label", "pre-deploy", "frontend", FAKE_GIT_BRANCH=branch)
    assert r.code == 3, r.out
    assert "REFUSE: on " in r.out and says in r.out and "not main" in r.out
    _no_stack_change(r)


def test_refuses_a_HEAD_that_is_not_origin_main_after_a_fetch(deploy):
    r = deploy("--label", "pre-deploy", "frontend", FAKE_ORIGIN_MAIN=OTHER)
    assert r.code == 3, r.out
    assert (
        f"REFUSE: HEAD {HEAD[:12]} != origin/main {OTHER[:12]} (after git fetch origin main)"
        in r.out
    )
    assert r.index("git fetch --quiet origin main") < r.index("git rev-parse origin/main")
    _no_stack_change(r)


def test_refuses_when_the_fetch_fails(deploy):
    r = deploy("--label", "pre-deploy", "frontend", FAKE_GIT_FETCH_FAIL="1")
    assert r.code == 3, r.out
    assert "REFUSE: could not read HEAD and origin/main" in r.out
    _no_stack_change(r)


def test_refuses_from_a_worktree(deploy):
    root = deploy.root
    (root / ".git").rmdir()
    (root / ".git").write_text("gitdir: /elsewhere/.git/worktrees/x\n", encoding="utf-8")
    r = deploy("--label", "pre-deploy", "frontend")
    assert r.code == 3, r.out
    assert "REFUSE: this is a linked worktree" in r.out
    _no_stack_change(r)


def test_refuses_without_the_dot_env(deploy):
    (deploy.root / ".env").unlink()
    r = deploy("--label", "pre-deploy", "frontend")
    assert r.code == 3, r.out
    assert "REFUSE: no .env at" in r.out
    _no_stack_change(r)


@pytest.mark.parametrize(
    "now, refused",
    [
        ("2026-10-16 22:19 EDT", False),
        ("2026-10-16 22:20 EDT", True),
        ("2026-10-16 22:50 EDT", True),
        ("2026-10-16 22:51 EDT", False),
        ("2026-12-01 22:35 EST", True),  # the same wall-clock window in winter time
    ],
)
def test_the_nightly_window_boundary(deploy, now, refused):
    r = deploy("--label", "pre-deploy", "frontend", FAKE_NOW=now)
    if refused:
        assert r.code == 3, r.out
        assert f"REFUSE: it is {now} — inside 22:20-22:50 America/New_York" in r.out
        assert r.calls("docker") == [] and r.calls("curl") == []  # the stack is not even read
    else:
        assert r.code == 0, r.out
        assert f"ok: outside 22:20-22:50 America/New_York (now {now})" in r.out


def test_the_window_is_New_York_time_even_where_the_IANA_zone_is_missing(deploy):
    """Git for Windows ships no zoneinfo: `TZ=America/New_York date` silently prints UTC as "GMT" (MEASURED on
    the deploy host). That answer is rejected and the EST5EDT rule read instead — here it says 22:25, inside.
    """
    r = deploy(
        "--label",
        "pre-deploy",
        "frontend",
        FAKE_DATE_IANA="2026-10-17 02:25 GMT",
        FAKE_DATE_POSIX="2026-10-16 22:25 EDT",
    )
    assert r.code == 3, r.out
    assert "REFUSE: it is 2026-10-16 22:25 EDT" in r.out
    assert r.index("date TZ=America/New_York") < r.index("date TZ=EST5EDT,M3.2.0,M11.1.0")


def test_refuses_when_no_New_York_clock_can_be_read(deploy):
    r = deploy(
        "--label",
        "pre-deploy",
        "frontend",
        FAKE_DATE_IANA="2026-10-17 02:25 GMT",
        FAKE_DATE_POSIX="2026-10-17 02:25 UTC",
    )
    assert r.code == 3, r.out
    assert "REFUSE: cannot read the America/New_York clock" in r.out


def test_refuses_while_a_pass_is_running(deploy):
    r = deploy("--label", "pre-deploy", "backend", statuses=_status("running"))
    assert r.code == 3, r.out
    assert "REFUSE: a pass is running (cron.status=running)" in r.out
    _no_stack_change(r)


def test_refuses_a_pass_in_flight_behind_a_louder_verdict(deploy):
    """The verdict ranks unhealthy ABOVE running, so a pass in flight on an alarmed stack reads `unhealthy`;
    only `unfinished_run` (still running, inside its timeout) shows it."""
    running = {"status": "running", "past_timeout": False, "started_at": "x", "asof": "2026-10-16"}
    body = _status("unhealthy", ("the newest unlabeled DB dump is 30 h old",), running)
    r = deploy("--label", "pre-deploy", "backend", statuses=body)
    assert r.code == 3, r.out
    assert "REFUSE: a pass is running (cron.status=unhealthy)" in r.out
    _no_stack_change(r)


def test_a_KILLED_pass_past_its_timeout_does_not_block_a_deploy(deploy):
    """A `running` artifact past the run timeout is a dead pass (its alarm says so): the deploy may be the fix."""
    dead = {"status": "running", "past_timeout": True, "started_at": "x", "asof": "2026-10-15"}
    body = _status("unhealthy", ("the last pass did not finish",), dead)
    r = deploy("--label", "pre-deploy", "backend", statuses=body)
    assert r.code == 0, r.out
    assert "ok: no pass running (cron.status=unhealthy" in r.out


def test_refuses_while_the_call_of_record_lock_is_held(deploy):
    holder = "held: pid 4242 (alphadeck-pass:backfill, connected 2026-10-16T14:00:00+00:00)"
    r = deploy("--label", "pre-deploy", "backend", FAKE_LOCK=holder)
    assert r.code == 3, r.out
    assert "REFUSE: the call-of-record lock is held: pid 4242 (alphadeck-pass:backfill" in r.out
    _no_stack_change(r)


def test_refuses_when_admin_status_cannot_be_read(deploy):
    """Fail-closed: no /admin/status means a running pass cannot be ruled out."""
    r = deploy("--label", "pre-deploy", "backend", statuses=None)
    assert r.code == 3, r.out
    assert f"REFUSE: cannot read cron.status from {ADMIN_V6} or {ADMIN_V4}" in r.out
    assert "stack-recovery" in r.out
    _no_stack_change(r)


# --- local reads: [::1] then 127.0.0.1 (the Docker Desktop IPv4-loopback flake, 2026-10-29) -----------


def _admin_urls(r: Result) -> list[str]:
    """The /admin/status URL of each curl the script made, in order."""
    return [c.split()[-1] for c in r.calls("curl") if c.endswith("/admin/status")]


def test_every_local_read_goes_to_an_explicit_loopback_address_never_localhost(deploy):
    r = deploy("--label", "pre-deploy", "backend")
    assert r.code == 0, r.out
    urls = [c.split()[-1] for c in r.calls("curl")]
    assert urls and all(u.startswith(("http://[::1]:", "http://127.0.0.1:")) for u in urls), urls
    assert "localhost" not in r.out
    # the IPv6 literal has to survive curl's URL globbing
    assert all(" -g " in c for c in r.calls("curl")), r.calls("curl")


def test_the_first_address_answering_is_named_and_the_second_is_never_asked(deploy):
    r = deploy("--label", "pre-deploy", "backend")
    assert r.code == 0, r.out
    assert set(_admin_urls(r)) == {ADMIN_V6}
    assert "ok: no pass running (cron.status=healthy" in r.out
    assert "/admin/status answered at [::1]" in r.out
    assert f"ok: {PROXY_V6} -> 200 (the /api proxy) — answered at [::1]" in r.out
    assert "ok: /admin/status reads; cron.status=healthy — answered at [::1]" in r.out


def test_a_reset_ipv6_loopback_falls_through_to_ipv4(deploy):
    """The plain fallback: the first address resets on both endpoints, the second answers every read."""
    r = deploy("--label", "pre-deploy", "backend", FAKE_ADMIN_DOWN="[::1]", FAKE_PROXY_DOWN="[::1]")
    assert r.code == 0, r.out
    # pre-check and post-deploy verify: two tries at [::1], then 127.0.0.1 answers (x2 reads)
    assert _admin_urls(r) == [ADMIN_V6, ADMIN_V6, ADMIN_V4, ADMIN_V6, ADMIN_V6, ADMIN_V4]
    assert "/admin/status answered at 127.0.0.1" in r.out
    assert f"ok: {PROXY_V4} -> 200 (the /api proxy) — answered at 127.0.0.1" in r.out
    assert "ok: /admin/status reads; cron.status=healthy — answered at 127.0.0.1" in r.out


def test_the_2026_10_29_flake_ipv4_resets_ipv6_answers(deploy):
    """MEASURED on the deploy host: 127.0.0.1:8000 reset while [::1]:8000 answered. IPv6 is tried first, so
    the wrapper never even reaches the dead address."""
    r = deploy("--label", "pre-deploy", "backend", FAKE_ADMIN_DOWN="127.0.0.1")
    assert r.code == 0, r.out
    assert ADMIN_V4 not in _admin_urls(r)
    assert "/admin/status answered at [::1]" in r.out


def test_one_transient_reset_is_retried_at_the_same_address(deploy):
    r = deploy("--label", "pre-deploy", "frontend", FAKE_ADMIN_FLAKY="1")
    assert r.code == 0, r.out
    urls = _admin_urls(r)
    assert urls[:2] == [ADMIN_V6, ADMIN_V6], urls  # the retry stays on [::1] ...
    assert ADMIN_V4 not in urls  # ... and it succeeds there
    assert "/admin/status answered at [::1]" in r.out


def test_refuses_only_when_every_address_fails_and_names_each_failure(deploy):
    r = deploy(
        "--label", "pre-deploy", "backend", FAKE_ADMIN_DOWN="[::1] 127.0.0.1"
    )  # both reset, as a dead listener would
    assert r.code == 3, r.out
    assert _admin_urls(r) == [ADMIN_V6, ADMIN_V6, ADMIN_V4, ADMIN_V4]  # two tries at EACH address
    assert (
        f"REFUSE: cannot read cron.status from {ADMIN_V6} or {ADMIN_V4} "
        "([::1]: curl: (56) Recv failure: Connection was reset; "
        "127.0.0.1: curl: (56) Recv failure: Connection was reset)"
    ) in r.out
    assert "stack-recovery" in r.out
    _no_stack_change(r)


def test_an_address_that_answers_with_garbage_refuses_instead_of_falling_through(deploy):
    """Fail-closed: the fallback walks ADDRESSES that fail to answer; it never second-guesses an answer
    that arrived but cannot be read as a known verdict."""
    r = deploy("--label", "pre-deploy", "backend", statuses=_status("surprise"))
    assert r.code == 3, r.out
    assert "REFUSE: cannot read cron.status from http://[::1]:8000/admin/status (" in r.out
    assert "unrecognized cron.status 'surprise'" in r.out
    assert set(_admin_urls(r)) == {ADMIN_V6}  # 127.0.0.1 was never asked
    _no_stack_change(r)


def test_verification_fails_when_the_proxy_answers_nothing_at_any_address(deploy):
    r = deploy("--label", "pre-deploy", "backend", FAKE_PROXY_DOWN="[::1] 127.0.0.1")
    assert r.code == 5, r.out
    assert f"FAIL: {PROXY_V6} or {PROXY_V4}: no 200 after 0s — [::1]: 000; 127.0.0.1: 000" in r.out
    proxy = [c.split()[-1] for c in r.calls("curl") if c.endswith("/api/health")]
    assert proxy == [PROXY_V6, PROXY_V6, PROXY_V4, PROXY_V4]


def test_verification_fails_when_the_post_deploy_status_read_fails_at_every_address(deploy):
    """Only the first read (the pre-check) has a canned status; the one after the rebuild gets nothing."""
    r = deploy("--label", "pre-deploy", "frontend", statuses=[_status("healthy")])
    assert r.code == 5, r.out
    assert f"FAIL: cannot read cron.status from {ADMIN_V6} or {ADMIN_V4} after the deploy" in r.out


def test_every_refusal_is_reported_at_once(deploy):
    r = deploy(
        "--label",
        "pre-deploy",
        "backend",
        FAKE_GIT_STATUS="?? x.txt",
        FAKE_GIT_BRANCH="feature",
        FAKE_NOW="2026-10-16 22:30 EDT",
    )
    assert r.code == 3, r.out
    refusals = [ln for ln in r.out.splitlines() if ln.startswith("REFUSE: ")]
    assert len(refusals) == 3, refusals  # dirty tree, branch, window: one run reports them all
    assert "FAIL: refused — 3 check(s) failed" in r.out


# --- dry run --------------------------------------------------------------------------------------------

_NO_OPS_TOKEN = "with NO Authorization header (.env sets no ALPHADECK_OPS_TOKEN, so /admin/status will answer 401)"


def test_the_dry_run_prints_every_command_and_changes_nothing(deploy):
    r = deploy("--label", "pre-deploy", "--backend-only", "backend", "--dry-run")
    assert r.code == 0, r.out
    pc = "docker compose -f docker-compose.yml -f docker-compose.prod.yml"
    for line in [
        f"would run: {pc} exec -T backend python -m pipeline.backup --label pre-deploy",
        f"would run: GIT_SHA={HEAD} {pc} up -d --no-deps --no-build backend",
        "would run: docker restart alphadeck-frontend-1",
        "would verify: docker inspect --format '{{.State.Health.Status}}' alphadeck-backend-1 -> healthy",
        f"would verify: curl -fsS -g --max-time 10 -w '\\n%{{http_code}}' {PROXY_V6} or {PROXY_V4} "
        "(tried in turn, 2 tries each) -> 200",
        f"would verify: docker exec alphadeck-backend-1 printenv ALPHADECK_IMAGE_SHA -> {HEAD}",
        "would show:   docker exec alphadeck-cron-1 printenv ALPHADECK_IMAGE_SHA (not rebuilt",
        f"would verify: curl -fsS -g --connect-timeout 5 --max-time 60 {ADMIN_V6} or {ADMIN_V4} "
        f"{_NO_OPS_TOKEN} (tried in turn, 2 tries each)",
        f"would read: curl -fsS -g --connect-timeout 5 --max-time 60 {ADMIN_V6} or {ADMIN_V4} "
        f"{_NO_OPS_TOKEN} (tried in turn, 2 tries each; refuse only if every address fails)",
        "would read: docker exec alphadeck-backend-1 python -c <pg_locks read>",
        "OK: dry-run",
    ]:
        assert line in r.out, line
    # the backup comes before the build, the build before the restart
    assert (
        r.out.index("pipeline.backup")
        < r.out.index("prod.yml build ")
        < r.out.index("docker restart")
    )
    # it touched no Docker, read no endpoint, and fetched nothing (ls-remote moves no ref)
    assert r.calls("docker") == [] and r.calls("curl") == []
    assert "git ls-remote origin refs/heads/main" in r.log
    assert not [c for c in r.log if c.startswith("git fetch")]


def test_the_dry_run_of_a_backend_deploy_prints_both_images(deploy):
    r = deploy("--label", "pre-deploy", "backend", "--dry-run")
    assert r.code == 0, r.out
    pc = "docker compose -f docker-compose.yml -f docker-compose.prod.yml"
    for line in [
        "deploy PLAN for backend cron (rebuild)",
        _CRON_WITH_BACKEND,
        f"would run: GIT_SHA={HEAD} {pc} up -d --no-deps --no-build backend cron",
        "would run: docker restart alphadeck-frontend-1",  # the backend was recreated without the frontend
        f"would verify: docker exec alphadeck-backend-1 printenv ALPHADECK_IMAGE_SHA -> {HEAD}",
        f"would verify: docker exec alphadeck-cron-1 printenv ALPHADECK_IMAGE_SHA -> {HEAD}",
        "would verify: docker inspect --format '{{.State.Status}}' alphadeck-cron-1 -> running, and docker logs",
        "would read: docker exec alphadeck-backend-1 python -c <pg_locks read> — refuse if the editions lock is held",
        "OK: dry-run",
    ]:
        assert line in r.out, line
    assert (
        r.out.index("pipeline.backup")
        < r.out.index("prod.yml build ")
        < r.out.index("docker restart")
    )
    assert "would show:   docker exec alphadeck-cron-1" not in r.out  # the cron is no bystander now
    assert r.calls("docker") == [] and r.calls("curl") == []


def test_a_dry_run_still_reports_what_the_real_run_would_refuse(deploy):
    r = deploy("--label", "pre-deploy", "frontend", "--dry-run", FAKE_NOW="2026-10-16 22:45 EDT")
    assert r.code == 3, r.out
    assert "REFUSE: it is 2026-10-16 22:45 EDT" in r.out
    assert "would run: GIT_SHA=" in r.out  # the plan is still shown
    assert "FAIL: dry-run — the real run would REFUSE: 1 check(s)" in r.out
    assert r.calls("docker") == [] and r.calls("curl") == []


# --- the happy path ---------------------------------------------------------------------------------------


def test_the_happy_path_backs_up_builds_at_HEAD_restarts_and_verifies(deploy):
    # a stale GIT_SHA exported in the caller's shell must never reach the build
    r = deploy("--label", "pre-deploy", "backend", "cron", GIT_SHA=OTHER)
    assert r.code == 0, r.out
    assert f"OK: deployed {HEAD[:12]} to prod: backend cron (rebuild)" in r.out

    backup = r.index("exec -T backend python -m pipeline.backup --label pre-deploy")
    build = r.index("up -d --no-deps --no-build backend cron")
    restart = r.index("docker[GIT_SHA=<unset>] restart alphadeck-frontend-1")
    assert backup < build < restart
    assert r.log[build].startswith(f"docker[GIT_SHA={HEAD}] compose ")
    assert r.log[backup].startswith(
        "docker[GIT_SHA=<unset>] compose "
    )  # the sha rides the build only

    # verification ran after the restart, and checked the sha in BOTH rebuilt containers
    assert restart < r.index("inspect --format {{.State.Health.Status}} alphadeck-backend-1")
    assert restart < r.index(PROXY_V6)
    assert restart < r.index("exec alphadeck-backend-1 printenv ALPHADECK_IMAGE_SHA")
    assert restart < r.index("exec alphadeck-cron-1 printenv ALPHADECK_IMAGE_SHA")
    assert f"ok: alphadeck-backend-1 ALPHADECK_IMAGE_SHA={HEAD} (the sha just built)" in r.out
    assert f"ok: alphadeck-cron-1 ALPHADECK_IMAGE_SHA={HEAD} (the sha just built)" in r.out
    assert "ok: alphadeck-cron-1 is running and printed its boot lines" in r.out
    assert "daily-cron: each pass bounded at" in r.out  # the boot log tail is shown
    assert "ok: /admin/status reads; cron.status=healthy" in r.out
    assert _admin_urls(r) == [
        ADMIN_V6,
        ADMIN_V6,
    ]  # the pre-check and the post-deploy read, one try each


@pytest.mark.parametrize(
    "services, restarts",
    [
        (["backend"], True),
        (["backend", "cron"], True),
        (["frontend", "backend"], False),  # the frontend recreate re-resolves the backend itself
        (["frontend"], False),
        (["cron"], False),
    ],
)
def test_the_frontend_restart_rule(deploy, services, restarts):
    r = deploy("--label", "pre-deploy", *services)
    assert r.code == 0, r.out
    restarted = [c for c in r.calls("docker") if " restart alphadeck-frontend-1" in c]
    assert bool(restarted) is restarts, r.log
    if restarts:
        assert r.index(" up -d --no-deps --no-build ") < r.index(" restart alphadeck-frontend-1")


def test_a_frontend_only_deploy_checks_no_sha_it_did_not_build(deploy):
    r = deploy("--label", "pre-deploy", "frontend")
    assert r.code == 0, r.out
    assert (
        f"info: alphadeck-backend-1 ALPHADECK_IMAGE_SHA={OLD} (not rebuilt by this deploy)" in r.out
    )
    assert "ok: alphadeck-cron-1 is running (not recreated by this deploy)" in r.out


def test_env_only_recreates_cron_with_no_build_and_no_backup(deploy):
    r = deploy("--env-only", "cron")
    assert r.code == 0, r.out
    compose = [c for c in r.calls("docker") if " compose " in c]
    assert compose == [
        "docker[GIT_SHA=<unset>] compose -f docker-compose.yml -f docker-compose.prod.yml "
        "up -d --no-deps --no-build cron"
    ]
    assert "skipped: --env-only without --label" in r.out
    assert (
        f"ok: alphadeck-cron-1 ALPHADECK_IMAGE_SHA={OLD} (unchanged: the env-only recreate kept the image)"
        in r.out
    )
    assert "ok: alphadeck-cron-1 is running and printed its boot lines" in r.out


def test_env_only_backend_recreates_the_backend_alone_restarts_the_frontend_and_keeps_the_image(
    deploy,
):
    """A backend env change (an LLM seam's provider or model): no build, no backup without --label, the cron is
    left alone (no recreate, no editions-lock read), nginx is restarted, and the backend's image sha is unchanged.
    """
    r = deploy("--env-only", "backend")
    assert r.code == 0, r.out
    assert "deploy backend (env-only: recreate with no build; the image is kept)" in r.out
    compose = [c for c in r.calls("docker") if " compose " in c]
    assert compose == [
        "docker[GIT_SHA=<unset>] compose -f docker-compose.yml -f docker-compose.prod.yml "
        "up -d --no-deps --no-build backend"
    ]
    assert "skipped: --env-only without --label" in r.out
    # the pass refusals are still read before anything changes; the editions lock is not (the cron stays)
    assert r.index("LOCK_ID_CALL_OF_RECORD") < r.index(" up -d --no-deps --no-build backend")
    assert not _editions_reads(r)
    # the sha is read before the recreate and again after it
    shas = [i for i, c in enumerate(r.log) if "exec alphadeck-backend-1 printenv" in c]
    assert len(shas) == 2 and shas[0] < r.index(" up -d --no-deps --no-build backend") < shas[1]
    assert r.index(" up -d --no-deps --no-build backend") < r.index("restart alphadeck-frontend-1")
    assert (
        f"ok: alphadeck-backend-1 ALPHADECK_IMAGE_SHA={OLD} (unchanged: the env-only recreate kept the image)"
        in r.out
    )
    assert f"info: alphadeck-cron-1 ALPHADECK_IMAGE_SHA={OLD} (not rebuilt by this deploy)" in r.out
    assert "ok: alphadeck-cron-1 is running (not recreated by this deploy)" in r.out
    assert "ok: alphadeck-backend-1 is healthy" in r.out
    assert f"ok: {PROXY_V6} -> 200 (the /api proxy)" in r.out
    assert "ok: /admin/status reads; cron.status=healthy" in r.out
    assert (
        "OK: deployed" in r.out
        and "backend (env-only: recreate with no build" in r.out.splitlines()[-1]
    )


def test_env_only_backend_with_a_label_takes_the_labeled_backup_first(deploy):
    r = deploy("--env-only", "backend", "--label", "pre-llm-switch")
    assert r.code == 0, r.out
    assert (
        r.index("exec -T backend python -m pipeline.backup --label pre-llm-switch")
        < r.index(" up -d --no-deps --no-build backend")
        < r.index("restart alphadeck-frontend-1")
    )


def test_env_only_backend_fails_verification_when_the_image_changed(deploy):
    r = deploy("--env-only", "backend", FAKE_RECREATED_SHA=OTHER)
    assert r.code == 5, r.out
    assert (
        f"FAIL: alphadeck-backend-1 ALPHADECK_IMAGE_SHA={OTHER}, was {OLD} before the env-only recreate"
        in r.out
    )


@pytest.mark.parametrize(
    "fake, says",
    [
        (
            {"FAKE_NOW": "2026-10-16 22:30 EDT"},
            "REFUSE: it is 2026-10-16 22:30 EDT",
        ),
        (
            {
                "FAKE_LOCK": "held: pid 4242 (alphadeck-pass:daily, connected 2026-10-16T14:00:00+00:00)"
            },
            "REFUSE: the call-of-record lock is held: pid 4242",
        ),
    ],
)
def test_env_only_backend_keeps_the_clock_and_lock_refusals(deploy, fake, says):
    r = deploy("--env-only", "backend", **fake)
    assert r.code == 3, r.out
    assert says in r.out
    _no_stack_change(r)


def test_env_only_backend_refuses_while_a_pass_is_running(deploy):
    r = deploy("--env-only", "backend", statuses=_status("running"))
    assert r.code == 3, r.out
    assert "REFUSE: a pass is running" in r.out
    _no_stack_change(r)


def test_the_dry_run_of_env_only_backend_prints_the_plan(deploy):
    r = deploy("--env-only", "backend", "--dry-run")
    assert r.code == 0, r.out
    pc = "docker compose -f docker-compose.yml -f docker-compose.prod.yml"
    for line in [
        "deploy PLAN for backend (env-only: recreate with no build; the image is kept)",
        f"would run: {pc} up -d --no-deps --no-build backend",
        "would run: docker restart alphadeck-frontend-1",
        "would verify: docker exec alphadeck-backend-1 printenv ALPHADECK_IMAGE_SHA -> unchanged from before",
        "would show:   docker exec alphadeck-cron-1 printenv ALPHADECK_IMAGE_SHA (not rebuilt",
        "would verify: docker inspect --format '{{.State.Status}}' alphadeck-cron-1 -> running (the log tail",
        "OK: dry-run",
    ]:
        assert line in r.out, line
    assert "editions lock" not in r.out
    assert r.calls("docker") == [] and r.calls("curl") == []


# --- verification failures (deployed, exit 5) -------------------------------------------------------------


def test_a_sha_mismatch_fails_verification(deploy):
    r = deploy("--label", "pre-deploy", "backend", "cron", FAKE_BUILT_SHA=OTHER)
    assert r.code == 5, r.out
    assert f"FAIL: alphadeck-backend-1 ALPHADECK_IMAGE_SHA={OTHER}, expected {HEAD}" in r.out
    assert f"FAIL: alphadeck-cron-1 ALPHADECK_IMAGE_SHA={OTHER}, expected {HEAD}" in r.out
    assert "2 verification check(s) failed" in r.out
    assert "stack-recovery" in r.out


@pytest.mark.parametrize(
    "fake, says",
    [
        ({"FAKE_HEALTH": "starting"}, "alphadeck-backend-1 health is 'starting', not healthy"),
        (
            {"FAKE_PROXY_CODE": "502"},
            f"{PROXY_V6} or {PROXY_V4}: no 200 after 0s — [::1]: 502; 127.0.0.1: 502",
        ),
        ({"FAKE_CRON_STATE": "restarting"}, "alphadeck-cron-1 is 'restarting', not running"),
        (
            {"FAKE_CRON_BOOT_LINE": "daily-cron: DB not ready"},
            "alphadeck-cron-1 never printed its boot line",
        ),
    ],
)
def test_a_failed_readiness_check_fails_verification(deploy, fake, says):
    r = deploy("--label", "pre-deploy", "backend", "cron", **fake)
    assert r.code == 5, r.out
    assert f"FAIL: {says}" in r.out
    assert "stack-recovery" in r.out


def test_a_new_alarm_fails_verification(deploy):
    before = _status("healthy")
    after = _status("unhealthy", ("the cron's code_sha differs from this backend's",))
    r = deploy("--label", "pre-deploy", "backend", statuses=[before, after])
    assert r.code == 5, r.out
    assert "FAIL: cron.alarms grew from 0 to 1 during the deploy" in r.out
    assert "alarm: the cron's code_sha differs from this backend's" in r.out


def test_a_quiet_to_loud_status_fails_verification(deploy):
    r = deploy("--label", "pre-deploy", "cron", statuses=[_status("healthy"), _status("stale")])
    assert r.code == 5, r.out
    assert "FAIL: cron.status went healthy -> stale during the deploy" in r.out


def test_a_pre_existing_alarm_is_shown_but_does_not_fail_the_deploy(deploy):
    body = _status("unhealthy", ("the newest unlabeled DB dump is 30 h old",))
    r = deploy("--label", "pre-deploy", "frontend", statuses=body)
    assert r.code == 0, r.out
    assert "cron.status=unhealthy was already unhealthy before the deploy" in r.out
    assert "alarm: the newest unlabeled DB dump is 30 h old" in r.out


# --- a failed step (exit 4) -------------------------------------------------------------------------------


def test_a_failed_backup_stops_before_the_build(deploy):
    r = deploy("--label", "pre-deploy", "backend", FAKE_BACKUP_FAIL="1")
    assert r.code == 4, r.out
    assert "FAIL: the pre-deploy backup failed — nothing was rebuilt" in r.out
    assert not [c for c in r.calls("docker") if " up " in c or " restart " in c]


def test_a_failed_build_stops_before_the_restart_and_the_checks(deploy):
    r = deploy("--label", "pre-deploy", "backend", FAKE_BUILD_FAIL="1")
    assert r.code == 4, r.out
    assert "FAIL: the image build failed" in r.out and "stack-recovery" in r.out
    assert not [
        c for c in r.calls("docker") if " up " in c or " restart " in c or " printenv " in c
    ]


# --- the login door: the /admin/status probes carry ALPHADECK_OPS_TOKEN (docs/AUTH.md) --------------------

_OPS = "ops-token-for-the-deploy-test"


def test_the_admin_probes_send_the_ops_token_from_dotenv(deploy):
    deploy.root.joinpath(".env").write_text(
        f"SLACK_WEBHOOK_URL=\nALPHADECK_OPS_TOKEN={_OPS}\n", encoding="utf-8"
    )
    r = deploy("--label", "pre-deploy", "backend")
    assert r.code == 0, r.out
    admin = [c for c in r.calls("curl") if c.endswith("/admin/status")]
    assert len(admin) >= 2  # the running-pass check AND the post-deploy verify
    assert all(f"Authorization: Bearer {_OPS}" in c for c in admin), admin
    health = [c for c in r.calls("curl") if c.endswith("/api/health")]
    assert health and not any("Authorization" in c for c in health)  # the open probe is unchanged
    assert _OPS not in r.out  # the token never reaches the output


def test_the_dry_run_names_the_token_presence_never_its_value(deploy):
    deploy.root.joinpath(".env").write_text(f"ALPHADECK_OPS_TOKEN='{_OPS}'\n", encoding="utf-8")
    r = deploy("--label", "pre-deploy", "backend", "--dry-run")
    assert r.code == 0, r.out
    assert "with Authorization: Bearer <ALPHADECK_OPS_TOKEN from .env>" in r.out
    assert _OPS not in r.out


def test_a_401_from_admin_status_refuses_with_one_line_naming_the_fix(deploy):
    r = deploy("--label", "pre-deploy", "backend", FAKE_ADMIN_CODE="401")
    assert r.code == 3, r.out
    fix = [ln for ln in r.out.splitlines() if "answered 401" in ln]
    assert len(fix) == 1, r.out
    assert "pipeline.users token create" in fix[0] and "ALPHADECK_OPS_TOKEN" in fix[0]
    # a 401 is an answer: no retry, no walk to the next address
    assert len([c for c in r.calls("curl") if c.endswith("/admin/status")]) == 1
    _no_stack_change(r)


# --- --hold-cron: deploy with the cron sidecar held STOPPED (the V2 cutover, step 4) -------------------------

_PC = "docker compose -f docker-compose.yml -f docker-compose.prod.yml"


def test_hold_cron_refuses_while_the_cron_runs(deploy):
    """The cron must already be stopped: a running V1 cron would keep writing with V1 code under a V2 backend."""
    r = deploy("--label", "pre-v2-cutover", "--hold-cron", "backend", "frontend")
    assert r.code == 3, r.out
    assert (
        "REFUSE: alphadeck-cron-1 is 'running' — --hold-cron deploys with the cron held stopped"
        in r.out
    )
    assert f"stop it first: {_PC} stop cron" in r.out
    _no_stack_change(r)


def test_hold_cron_refuses_with_cron_named(deploy):
    r = deploy("--label", "pre-v2-cutover", "--hold-cron", "backend", "cron")
    assert r.code == 2, r.out
    assert "REFUSE: --hold-cron keeps the cron stopped, so it cannot also deploy cron" in r.out
    assert r.log == []  # not even git ran


def test_hold_cron_refuses_with_env_only(deploy):
    r = deploy("--env-only", "--hold-cron", "cron")
    assert r.code == 2, r.out
    assert "REFUSE: --hold-cron cannot be combined with --env-only" in r.out
    assert r.log == []


def test_hold_cron_deploys_and_verifies_the_cron_stayed_down(deploy):
    r = deploy(
        "--label", "pre-v2-cutover", "--hold-cron", "backend", "frontend", FAKE_CRON_STATE="exited"
    )
    assert r.code == 0, r.out
    assert "ok: alphadeck-cron-1 is 'exited' (held stopped by --hold-cron)" in r.out
    # the backup, then a build that never names (so never starts) the cron
    backup = r.index("exec -T backend python -m pipeline.backup --label pre-v2-cutover")
    build = r.index("up -d --no-deps --no-build frontend backend")
    assert backup < build
    compose = [c for c in r.calls("docker") if " compose " in c]
    assert not [c for c in compose if c.endswith(" cron") or " cron " in c], compose
    assert f"ok: alphadeck-backend-1 ALPHADECK_IMAGE_SHA={HEAD} (the sha just built)" in r.out
    assert not [
        c for c in r.calls("docker") if "exec alphadeck-cron-1" in c
    ]  # a stopped cron is not exec'd
    assert "ok: alphadeck-cron-1 is stopped (held by --hold-cron)" in r.out
    assert "cron log tail:" in r.out  # the tail and the status comparison stay
    assert "ok: /admin/status reads; cron.status=healthy" in r.out
    assert (
        f"OK: deployed {HEAD[:12]} to prod: frontend backend (rebuild) (cron held stopped)" in r.out
    )


def test_hold_cron_fails_verification_if_the_cron_came_up(deploy):
    r = deploy(
        "--label",
        "pre-v2-cutover",
        "--hold-cron",
        "backend",
        FAKE_CRON_STATE="exited",
        FAKE_CRON_STATE_AFTER_UP="running",
    )
    assert r.code == 5, r.out
    assert "FAIL: alphadeck-cron-1 is 'running', but --hold-cron holds it stopped" in r.out
    assert f"{_PC} stop cron" in r.out
    assert "1 verification check(s) failed" in r.out and "stack-recovery" in r.out


def test_hold_cron_dry_run_prints_the_plan(deploy):
    r = deploy("--label", "pre-v2-cutover", "--hold-cron", "--dry-run", "backend", "frontend")
    assert r.code == 0, r.out
    for line in [
        "deploy PLAN for frontend backend (rebuild) (cron held stopped)",
        "would read: docker inspect --format '{{.State.Status}}' alphadeck-cron-1 — refuse unless "
        "it is stopped (--hold-cron)",
        f"would run: {_PC} exec -T backend python -m pipeline.backup --label pre-v2-cutover",
        f"would run: GIT_SHA={HEAD} {_PC} up -d --no-deps --no-build frontend backend",
        "would skip:   docker exec alphadeck-cron-1 printenv ALPHADECK_IMAGE_SHA (held stopped by "
        "--hold-cron)",
        "would verify: docker inspect --format '{{.State.Status}}' alphadeck-cron-1 -> NOT running "
        "(held by --hold-cron; fail if it came up), and the log tail is shown",
        "OK: dry-run",
    ]:
        assert line in r.out, line
    assert r.calls("docker") == [] and r.calls("curl") == []


# --- backend and cron deploy together (W5-3) --------------------------------------------------------------
# /admin/status alarms "one image is stale" when the cron's last pass ran a different sha than the backend, and
# recreating the cron kills a running editions job: so a backend deploy brings the cron from the same sha, and
# whenever the cron is recreated the editions lock must be free.

_CRON_WITH_BACKEND = (
    "cron rebuilt with the backend: one sha for both images; /admin/status alarms on a mismatch"
)
_EDITIONS_HOLDER = (
    "held: pid 4343 (alphadeck-pass:editions cut, connected 2026-10-16T14:00:00+00:00)"
)


def _editions_reads(r: Result) -> list[str]:
    """The docker calls that read the editions lock (the python one-liner names LOCK_ID_EDITIONS)."""
    return [c for c in r.calls("docker") if "LOCK_ID_EDITIONS" in c]


def _compose_up(r: Result) -> list[str]:
    return [c for c in r.calls("docker") if " compose " in c and " up " in c]


def test_naming_backend_rebuilds_the_cron_from_the_same_sha_and_verifies_both(deploy):
    r = deploy("--label", "pre-deploy", "backend", GIT_SHA=OTHER)
    assert r.code == 0, r.out
    assert f"note: {_CRON_WITH_BACKEND}" in r.out
    assert f"OK: deployed {HEAD[:12]} to prod: backend cron (rebuild)" in r.out
    ups = _compose_up(r)
    assert len(ups) == 1, ups  # one build: both images from one sha, one command
    assert ups[0].startswith(f"docker[GIT_SHA={HEAD}] compose ")
    assert ups[0].endswith(" up -d --no-deps --no-build backend cron")
    # both containers' ALPHADECK_IMAGE_SHA were read back, after the build
    build = r.index(" up -d --no-deps --no-build ")
    assert build < r.index("exec alphadeck-backend-1 printenv ALPHADECK_IMAGE_SHA")
    assert build < r.index("exec alphadeck-cron-1 printenv ALPHADECK_IMAGE_SHA")
    assert f"ok: alphadeck-backend-1 ALPHADECK_IMAGE_SHA={HEAD} (the sha just built)" in r.out
    assert f"ok: alphadeck-cron-1 ALPHADECK_IMAGE_SHA={HEAD} (the sha just built)" in r.out
    assert "ok: alphadeck-cron-1 is running and printed its boot lines" in r.out
    assert "run different code" not in r.out
    # the backend was recreated without the frontend: nginx still needs its restart
    assert build < r.index("restart alphadeck-frontend-1")


@pytest.mark.parametrize(
    "args, built, implicit",
    [
        (["backend"], "backend cron", True),
        (["frontend", "backend"], "frontend backend cron", True),
        (["backend", "cron"], "backend cron", False),  # named by the operator: no note
        (["cron"], "cron", False),
        (["frontend"], "frontend", False),
        (["--backend-only", "backend"], "backend", False),
        (["--backend-only", "frontend", "backend"], "frontend backend", False),
        (["--hold-cron", "backend"], "backend", False),  # held stopped: never started
        (["--hold-cron", "frontend", "backend"], "frontend backend", False),
    ],
)
def test_which_services_a_deploy_builds(deploy, args, built, implicit):
    fake = {"FAKE_CRON_STATE": "exited"} if "--hold-cron" in args else {}
    r = deploy("--label", "pre-deploy", *args, **fake)
    assert r.code == 0, r.out
    ups = _compose_up(r)
    assert len(ups) == 1 and ups[0].endswith(f" up -d --no-deps --no-build {built}"), ups
    assert (_CRON_WITH_BACKEND in r.out) is implicit, r.out


def test_backend_only_rebuilds_the_backend_alone_and_warns_up_front(deploy):
    r = deploy("--label", "pre-deploy", "--backend-only", "backend")
    assert r.code == 0, r.out
    assert "warning: --backend-only rebuilds the backend alone" in r.out
    assert "one image is stale" in r.out  # the alarm the operator is choosing to risk
    assert r.out.index("--backend-only rebuilds the backend alone") < r.out.index(
        "--> local checks"
    )
    assert _CRON_WITH_BACKEND not in r.out
    assert f"OK: deployed {HEAD[:12]} to prod: backend (rebuild)" in r.out
    assert f"ok: alphadeck-backend-1 ALPHADECK_IMAGE_SHA={HEAD} (the sha just built)" in r.out
    assert f"info: alphadeck-cron-1 ALPHADECK_IMAGE_SHA={OLD} (not rebuilt by this deploy)" in r.out
    assert "ok: alphadeck-cron-1 is running (not recreated by this deploy)" in r.out
    assert f"note: backend and cron run different code ({HEAD[:12]} vs {OLD[:12]})" in r.out
    assert not _editions_reads(
        r
    )  # the cron is untouched, so an editions job is no reason to refuse


def test_the_dry_run_of_backend_only_prints_the_warning_and_no_cron(deploy):
    r = deploy("--label", "pre-deploy", "--backend-only", "backend", "--dry-run")
    assert r.code == 0, r.out
    assert "warning: --backend-only rebuilds the backend alone" in r.out
    assert "deploy PLAN for backend (rebuild)" in r.out
    assert [ln for ln in r.out.splitlines() if ln.endswith(" up -d --no-deps --no-build backend")]
    assert (
        "would show:   docker exec alphadeck-cron-1 printenv ALPHADECK_IMAGE_SHA (not rebuilt"
        in r.out
    )
    assert "editions lock" not in r.out
    assert r.calls("docker") == [] and r.calls("curl") == []


def test_a_wrong_sha_in_the_cron_alone_fails_verification(deploy):
    """Both containers are checked: the backend's sha being right does not excuse the cron's."""
    r = deploy("--label", "pre-deploy", "backend", FAKE_BUILT_SHA_CRON=OTHER)
    assert r.code == 5, r.out
    assert f"ok: alphadeck-backend-1 ALPHADECK_IMAGE_SHA={HEAD} (the sha just built)" in r.out
    assert f"FAIL: alphadeck-cron-1 ALPHADECK_IMAGE_SHA={OTHER}, expected {HEAD}" in r.out
    assert "1 verification check(s) failed" in r.out and "stack-recovery" in r.out


# --- the editions lock: refuse while an editions job holds it and the cron would be recreated ---------------


def test_a_free_editions_lock_is_read_before_anything_changes_and_again_before_the_recreate(deploy):
    r = deploy("--label", "pre-deploy", "backend")
    assert r.code == 0, r.out
    assert "ok: the editions lock is free" in r.out
    reads = _editions_reads(r)
    assert len(reads) == 2, reads
    assert "pg_locks" in reads[0] and "pg_try_advisory_lock" not in reads[0]  # a READ, never a take
    assert "LOCK_ID_CALL_OF_RECORD" not in reads[0]
    assert (
        r.index("LOCK_ID_CALL_OF_RECORD")
        < r.index("LOCK_ID_EDITIONS")
        < r.index("pipeline.backup")
        < r.index(" up -d --no-deps --no-build ")
    )


@pytest.mark.parametrize(
    "args",
    [
        ["backend"],  # brings the cron
        ["frontend", "backend"],
        ["backend", "cron"],
        ["cron"],
        ["--env-only", "cron"],  # recreates the cron with no build
    ],
)
def test_refuses_while_an_editions_job_holds_its_lock_and_the_cron_would_be_recreated(deploy, args):
    r = deploy("--label", "pre-deploy", *args, FAKE_EDITIONS_LOCK=_EDITIONS_HOLDER)
    assert r.code == 3, r.out
    assert (
        "REFUSE: the editions lock is held: pid 4343 (alphadeck-pass:editions cut, connected"
        in r.out
    )
    assert "recreating the cron would kill it" in r.out
    assert "FAIL: refused — 1 check(s) failed" in r.out
    assert len(_editions_reads(r)) == 1
    _no_stack_change(r)  # no backup, no build, no restart: nothing changed


@pytest.mark.parametrize(
    "args, fake",
    [
        (["frontend"], {}),
        (["--backend-only", "backend"], {}),
        (["--env-only", "backend"], {}),  # recreates the backend alone, with no build
        (["--hold-cron", "backend"], {"FAKE_CRON_STATE": "exited"}),
        (["--hold-cron", "frontend", "backend"], {"FAKE_CRON_STATE": "exited"}),
    ],
)
def test_a_deploy_that_leaves_the_cron_alone_reads_no_editions_lock(deploy, args, fake):
    r = deploy("--label", "pre-deploy", *args, FAKE_EDITIONS_LOCK=_EDITIONS_HOLDER, **fake)
    assert r.code == 0, r.out
    assert not _editions_reads(r)
    assert "editions lock" not in r.out
    assert not [c for c in _compose_up(r) if c.endswith(" cron") or " cron " in c]


@pytest.mark.parametrize(
    "fake, says",
    [
        (
            {"FAKE_EDITIONS_LOCK_FAIL": "1"},
            "REFUSE: cannot read the editions lock (OperationalError: connection refused)",
        ),
        ({"FAKE_EDITIONS_LOCK": "perhaps"}, "REFUSE: the editions lock read gave 'perhaps'"),
    ],
)
def test_an_unreadable_editions_lock_refuses_fail_closed(deploy, fake, says):
    r = deploy("--label", "pre-deploy", "backend", **fake)
    assert r.code == 3, r.out
    assert says in r.out
    _no_stack_change(r)


def test_both_locks_held_reports_both_refusals_at_once(deploy):
    r = deploy(
        "--label",
        "pre-deploy",
        "backend",
        FAKE_LOCK="held: pid 4242 (alphadeck-pass:backfill, connected 2026-10-16T14:00:00+00:00)",
        FAKE_EDITIONS_LOCK=_EDITIONS_HOLDER,
    )
    assert r.code == 3, r.out
    assert "REFUSE: the call-of-record lock is held: pid 4242" in r.out
    assert "REFUSE: the editions lock is held: pid 4343" in r.out
    assert "FAIL: refused — 2 check(s) failed" in r.out
    _no_stack_change(r)


def test_the_dry_run_names_the_editions_lock_read_when_the_cron_is_recreated(deploy):
    for args in (["backend"], ["cron"], ["--env-only", "cron"]):
        r = deploy("--label", "pre-deploy", *args, "--dry-run")
        assert r.code == 0, r.out
        assert (
            "would read: docker exec alphadeck-backend-1 python -c <pg_locks read> — refuse if the "
            "editions lock is held" in r.out
        ), args
        assert r.calls("docker") == [] and r.calls("curl") == []
    r = deploy("--label", "pre-deploy", "frontend", "--dry-run")
    assert r.code == 0, r.out
    assert "editions lock" not in r.out  # the frontend deploy leaves the cron alone


# --- the vendor share sweep: refuse while it runs in the cron container and the cron would be recreated ------

# `docker top alphadeck-cron-1 -eo pid,args` as prod printed it during a sweep.
_SWEEP_TOP = """20729               sh /app/scripts/daily_cron.sh
21023               sh /app/scripts/daily_cron.sh
18623               timeout -k 60 28800 python -m pipeline.vendor_share_check --apply
18624               python -m pipeline.vendor_share_check --apply
42293               sleep 60"""


def _top_reads(r: Result) -> list[str]:
    return [c for c in r.calls("docker") if "] top " in c]


@pytest.mark.parametrize(
    "args",
    [["backend"], ["frontend", "backend"], ["backend", "cron"], ["cron"], ["--env-only", "cron"]],
)
def test_refuses_while_the_share_sweep_runs_and_the_cron_would_be_recreated(deploy, args):
    r = deploy("--label", "pre-deploy", *args, FAKE_TOP=_SWEEP_TOP)
    assert r.code == 3, r.out
    assert "REFUSE: the weekly vendor share sweep (pipeline.vendor_share_check) is running" in r.out
    assert "no retry until next week; wait for it to finish" in r.out
    assert "--backend-only backend, or frontend by itself" in r.out
    assert "FAIL: refused — 1 check(s) failed" in r.out
    _no_stack_change(r)


@pytest.mark.parametrize(
    "args, fake",
    [
        (["frontend"], {}),
        (["--backend-only", "backend"], {}),
        (["--env-only", "backend"], {}),
        (["--hold-cron", "backend"], {"FAKE_CRON_STATE": "exited"}),
    ],
)
def test_a_deploy_that_leaves_the_cron_alone_goes_through_during_the_share_sweep(
    deploy, args, fake
):
    r = deploy("--label", "pre-deploy", *args, FAKE_TOP=_SWEEP_TOP, **fake)
    assert r.code == 0, r.out
    assert not _top_reads(r)
    assert "share sweep" not in r.out


def test_no_share_sweep_is_read_before_anything_changes_and_again_before_the_recreate(deploy):
    r = deploy("--label", "pre-deploy", "backend")
    assert r.code == 0, r.out
    assert "ok: no vendor share sweep is running (not among alphadeck-cron-1's processes)" in r.out
    assert len(_top_reads(r)) == 2
    assert r.index("] top alphadeck-cron-1") < r.index("pipeline.backup")


@pytest.mark.parametrize(
    "fake, says",
    [
        ({"FAKE_TOP_FAIL": "1"}, "docker top alphadeck-cron-1 failed: Error response from daemon"),
        ({"FAKE_TOP": ""}, "docker top alphadeck-cron-1 did not list daily_cron.sh"),
        (
            {"FAKE_CRON_INSPECT_ERR": "error during connect: the pipe is gone"},
            "alphadeck-cron-1's state read gave 'error during connect: the pipe is gone'",
        ),
    ],
)
def test_an_unreadable_share_sweep_refuses_fail_closed(deploy, fake, says):
    r = deploy("--label", "pre-deploy", "cron", **fake)
    assert r.code == 3, r.out
    assert f"REFUSE: cannot tell whether the vendor share sweep is running ({says}" in r.out
    _no_stack_change(r)


@pytest.mark.parametrize(
    "fake, says",
    [
        (
            {"FAKE_CRON_STATE": "exited", "FAKE_CRON_STATE_AFTER_UP": "running"},
            "alphadeck-cron-1 is 'exited'",
        ),
        (
            {"FAKE_CRON_INSPECT_ERR": "error: no such object: alphadeck-cron-1"},
            "there is no alphadeck-cron-1 container",
        ),
    ],
)
def test_a_cron_that_is_not_running_can_be_started_again(deploy, fake, says):
    """`docker top` fails on a stopped container; a held or missing cron must still be deployable."""
    r = deploy("--label", "pre-deploy", "cron", FAKE_TOP_FAIL="1", **fake)
    assert r.code == 0, r.out
    assert f"ok: no vendor share sweep is running ({says})" in r.out
    assert not _top_reads(r)


def test_the_dry_run_names_the_share_sweep_read_when_the_cron_is_recreated(deploy):
    for args in (["backend"], ["cron"], ["--env-only", "cron"]):
        r = deploy("--label", "pre-deploy", *args, "--dry-run", FAKE_TOP=_SWEEP_TOP)
        assert r.code == 0, r.out
        assert (
            "docker top alphadeck-cron-1 -eo pid,args — refuse if the vendor share sweep is running"
            in r.out
        ), args
        assert r.calls("docker") == [] and r.calls("curl") == []
    r = deploy("--label", "pre-deploy", "frontend", "--dry-run")
    assert r.code == 0, r.out
    assert "share sweep" not in r.out


# --- the same reads again just before the recreate ---------------------------------------------------------

_HELD = "held: pid 4242 (alphadeck-pass:daily, connected 2026-10-16T14:00:00+00:00)"
_LATER = [
    ({"FAKE_LOCK_LATER": _HELD}, "REFUSE: the call-of-record lock is held: pid 4242"),
    ({"FAKE_EDITIONS_LOCK_LATER": _EDITIONS_HOLDER}, "REFUSE: the editions lock is held: pid 4343"),
    ({"FAKE_TOP_LATER": _SWEEP_TOP}, "REFUSE: the weekly vendor share sweep"),
]


@pytest.mark.parametrize("fake, says", _LATER)
def test_work_that_started_during_the_build_refuses_before_any_container_changes(
    deploy, fake, says
):
    r = deploy("--label", "pre-deploy", "backend", **fake)
    assert r.code == 3, r.out
    assert says in r.out
    assert "no container was changed (the backup was taken and the new images are built" in r.out
    assert r.index("pipeline.backup") < r.index("prod.yml build backend cron")
    assert not [c for c in r.calls("docker") if " up " in c or " restart " in c]


@pytest.mark.parametrize("fake, says", _LATER)
def test_work_that_started_during_an_env_only_backup_refuses_too(deploy, fake, says):
    r = deploy("--env-only", "cron", "--label", "pre-env", **fake)
    assert r.code == 3, r.out
    assert says in r.out and "no container was changed" in r.out
    assert not [c for c in r.calls("docker") if " up " in c]


def test_a_deploy_that_leaves_the_cron_alone_reads_only_the_pass_lock_again(deploy):
    fake = {"FAKE_EDITIONS_LOCK_LATER": _EDITIONS_HOLDER, "FAKE_TOP_LATER": _SWEEP_TOP}
    r = deploy("--label", "pre-deploy", "frontend", **fake)
    assert r.code == 0, r.out
    assert not _editions_reads(r) and not _top_reads(r)
    assert len([c for c in r.calls("docker") if "LOCK_ID_CALL_OF_RECORD" in c]) == 2


def test_the_dry_run_lists_the_second_reads_between_the_build_and_the_recreate(deploy):
    r = deploy("--label", "pre-deploy", "backend", "--dry-run")
    assert r.code == 0, r.out
    again = r.out.index("the two locks and the share sweep again, just before the recreate")
    assert r.out.index("prod.yml build ") < again < r.out.index("up -d --no-deps --no-build")
    for words in ("the call-of-record lock is held", "the editions lock is held", "docker top"):
        assert r.out.count(words) == 2, words
