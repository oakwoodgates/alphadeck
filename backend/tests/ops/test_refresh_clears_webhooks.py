"""The refresh scripts clear every restored Slack webhook on the target stack, and never on prod; behind the same
guards they then empty the copied steward's issue log (``ops_issue``), so prod's issue history never shows there.

A restored prod dump carries every user's ``user_meta.slack_webhook_url``; a hand ``pipeline.daily`` on dev, a fork
or sig would post to those real webhooks. ``scripts/refresh-dev.sh``, ``refresh-fork.sh`` and ``refresh-sig.sh``
(and ``fork.sh``, through ``refresh-fork.sh``) source one helper, ``scripts/clear-webhooks.sh``, after the
migrate step.

The real scripts run under bash in a throwaway root with fake ``docker`` and ``git`` first on PATH (the
``test_deploy_script.py`` idiom): the launcher refuses to start unless both resolve to the shims, and
``DOCKER_HOST`` points at a dead port. The fake logs every call, so a test asserts what the script DID.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest

from tests.shell_support import NO_SHELL_REASON, find_shell

_REPO = Path(__file__).resolve().parents[3]
_SCRIPTS = _REPO / "scripts"
_HELPER = _SCRIPTS / "clear-webhooks.sh"

_BASH = find_shell("bash")
needs_bash = pytest.mark.skipif(_BASH is None, reason=NO_SHELL_REASON)

# The psql stand-in prints what psql 16 prints: a statement that returns no rows (the DO block) puts its command tag
# on stdout unless psql is quiet (-q); -t and -A do not suppress it.
_FAKE_DOCKER = r"""#!/usr/bin/env bash
echo "docker $*" >> "$SHIM_LOG"
psql_is_quiet() {
  local a
  for a in "$@"; do
    case "$a" in
      --quiet) return 0 ;;
      --*) ;;
      -*q*) return 0 ;;
      *" "*) return 1 ;;  # the SQL itself: the options are over
    esac
  done
  return 1
}
case "$1" in
  compose)
    case " $* " in
      *" ps -q postgres "*) echo "pg-ctr" ;;
      *" ps -q backend "*)  echo "be-ctr" ;;
      *) echo "fake docker: unexpected compose: $*" >&2; exit 64 ;;
    esac ;;
  inspect)
    [ -z "${FAKE_INSPECT_FAIL-}" ] || { echo "Error: No such object" >&2; exit 1; }
    echo "${FAKE_PG_PROJECT}" ;;
  exec)
    shift
    if [ "$1" = "-i" ]; then shift; cat > /dev/null; fi
    case "$*" in
      *"UPDATE user_meta"*)
        [ -z "${FAKE_CLEAR_FAIL-}" ] || { echo 'ERROR:  relation "user_meta" does not exist' >&2; exit 1; }
        echo "${FAKE_CLEARED:-3}" ;;
      *"DELETE FROM ops_issue"*)
        [ -z "${FAKE_EMPTY_FAIL-}" ] || { echo 'ERROR:  canceling statement' >&2; exit 1; }
        psql_is_quiet "$@" || echo "DO"
        if [ -n "${FAKE_NO_ISSUE_TABLE-}" ]; then echo "none"; else echo "${FAKE_EMPTIED:-4}"; fi ;;
      *"FROM thesis"*) echo "5" ;;
      *"FROM calls"*)  echo "7" ;;
      *) : ;;
    esac ;;
  run) : ;;
  *) echo "fake docker: unexpected: $*" >&2; exit 64 ;;
esac
"""

# No repository here: `git rev-parse --git-common-dir` fails and the scripts fall back to this root.
_FAKE_GIT = r"""#!/usr/bin/env bash
echo "git $*" >> "$SHIM_LOG"
exit 1
"""

_LAUNCH = r"""
shim="$1"; shift
if [ -x /usr/bin/cygpath ]; then shim="$(/usr/bin/cygpath -u "$shim")"; fi
export PATH="$shim:/usr/bin:/bin:$PATH"
for c in git docker; do
  if [ "$(command -v "$c")" != "$shim/$c" ]; then
    echo "LAUNCHER: $c resolves to '$(command -v "$c")', not the shim; refusing to run the script" >&2
    exit 99
  fi
done
exec "$BASH" "$@"
"""

# (script, args, target project/db, the fake Postgres container's project label)
STACKS = {
    "dev": ("refresh-dev.sh", [], "alphadeck_dev"),
    "fork": ("refresh-fork.sh", ["--reset", "--no-cache"], "alphadeck_bench"),
    "sig": ("refresh-sig.sh", ["--no-cache"], "alphadeck_sig"),
}

UPDATE = "UPDATE user_meta SET slack_webhook_url = NULL"
DELETE = "DELETE FROM ops_issue"


@dataclass
class Result:
    code: int
    out: str
    log: list[str]

    def index(self, needle: str) -> int:
        for i, ln in enumerate(self.log):
            if needle in ln:
                return i
        raise AssertionError(f"no logged call contains {needle!r}:\n" + "\n".join(self.log))

    def updates(self) -> list[str]:
        return [ln for ln in self.log if UPDATE in ln]

    def deletes(self) -> list[str]:
        return [ln for ln in self.log if DELETE in ln]


@pytest.fixture
def stage(tmp_path):
    root = tmp_path / "repo"
    (root / "scripts").mkdir(parents=True)
    for name in ("refresh-dev.sh", "refresh-fork.sh", "refresh-sig.sh"):
        shutil.copyfile(_SCRIPTS / name, root / "scripts" / name)
    shutil.copyfile(_HELPER, root / "scripts" / "clear-webhooks.sh")
    (root / "data" / "backups").mkdir(parents=True)
    (root / "data" / "backups" / "alphadeck-20261212T000000.sql").write_text("-- a dump\n")
    (root / ".env.fork").write_text("FORK_NAME=bench\n", encoding="utf-8")
    shims = tmp_path / "shims"
    shims.mkdir()
    for name, body in (("docker", _FAKE_DOCKER), ("git", _FAKE_GIT)):
        p = shims / name
        p.write_bytes(body.encode("utf-8"))
        p.chmod(0o755)
    log = tmp_path / "shim.log"

    def run(script: str, *args: str, **fake: str) -> Result:
        if log.exists():
            log.unlink()
        env = {
            k: v for k, v in os.environ.items() if not k.startswith(("FAKE_", "SHIM_", "DOCKER_"))
        }
        env.update(
            SHIM_LOG=log.as_posix(), DOCKER_HOST="tcp://127.0.0.1:9", PYTHONIOENCODING="utf-8"
        )
        env.update(fake)
        proc = subprocess.run(
            [_BASH, "-c", _LAUNCH, "launch", str(shims), f"scripts/{script}", *args],
            cwd=root,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            encoding="utf-8",
            errors="replace",
            timeout=60,
        )
        assert proc.returncode != 99, proc.stdout
        lines = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
        return Result(proc.returncode, proc.stdout, lines)

    run.root = root  # type: ignore[attr-defined]
    return run


def test_the_update_lives_in_one_helper_only():
    """Read as TEXT: the statement is written once; each refresh script sources the helper and calls it once."""
    holders = [p.name for p in _SCRIPTS.rglob("*.sh") if UPDATE in p.read_text(encoding="utf-8")]
    assert holders == ["clear-webhooks.sh"], holders
    holders = [p.name for p in _SCRIPTS.rglob("*.sh") if DELETE in p.read_text(encoding="utf-8")]
    assert holders == ["clear-webhooks.sh"], holders
    for script, _args, _target in STACKS.values():
        text = (_SCRIPTS / script).read_text(encoding="utf-8")
        assert 'source "$SCRIPT_DIR/clear-webhooks.sh"' in text, script
        assert text.count("clear_restored_webhooks ") == 1, script
    assert b"\r" not in _HELPER.read_bytes()


@needs_bash
@pytest.mark.parametrize("stack", sorted(STACKS))
def test_a_refresh_clears_the_webhooks_on_its_own_database_after_the_migrate(stage, stack):
    script, args, target = STACKS[stack]
    r = stage(script, *args, FAKE_PG_PROJECT=target)
    assert r.code == 0, r.out
    updates = r.updates()
    assert len(updates) == 1, r.log
    assert updates[0].startswith(f"docker exec pg-ctr psql -U alphadeck -d {target} ")
    # restore, then migrate, then the label check, then the clear
    restore = r.index(f"exec -i pg-ctr psql -U alphadeck -d {target}")
    migrate = r.index("exec be-ctr python -m db.migrate")
    inspect = r.index("docker inspect")
    assert restore < migrate < inspect < r.index(UPDATE) < r.index(DELETE)
    assert (
        f"--> cleared 3 restored Slack webhook(s) (user_meta.slack_webhook_url) in {target}"
        in r.out
    )
    deletes = r.deletes()
    assert len(deletes) == 1, r.log
    assert deletes[0].startswith(f"docker exec pg-ctr psql -U alphadeck -d {target} ")
    assert f"--> emptied 4 restored issue-log row(s) (ops_issue) in {target}" in r.out
    assert r.out.rstrip().splitlines()[-1].startswith("OK: ")


@needs_bash
@pytest.mark.parametrize("stack", sorted(STACKS))
def test_a_postgres_container_of_another_project_is_refused(stage, stack):
    """The container the UPDATE would run in carries prod's project label: refused, nothing cleared, no OK."""
    script, args, target = STACKS[stack]
    r = stage(script, *args, FAKE_PG_PROJECT="alphadeck")
    assert r.code == 1, r.out
    assert f"container pg-ctr belongs to project 'alphadeck', not '{target}' - refusing" in r.out
    assert r.updates() == [] and r.deletes() == []
    assert "OK: " not in r.out


@needs_bash
def test_a_database_without_the_issue_log_table_still_refreshes(stage):
    """A dump and branch older than migration 0240: the guarded statement checks ``to_regclass`` and reports
    ``none``; the refresh goes on and says so."""
    r = stage("refresh-dev.sh", FAKE_PG_PROJECT="alphadeck_dev", FAKE_NO_ISSUE_TABLE="1")
    assert r.code == 0, r.out
    assert "--> no issue-log table in alphadeck_dev" in r.out
    assert "emptied" not in r.out
    assert r.out.rstrip().splitlines()[-1].startswith("OK: ")
    (stmt,) = r.deletes()
    assert "to_regclass('public.ops_issue') IS NULL" in stmt
    assert stmt.index("to_regclass") < stmt.index("DELETE FROM ops_issue")


@needs_bash
@pytest.mark.parametrize("printed", ["DO4", "DO", "4 rows"])
def test_an_issue_log_answer_that_is_not_a_count_fails_the_refresh(stage, printed):
    """The parse stays strict: a command tag, or any other text, is never read as a count."""
    r = stage("refresh-dev.sh", FAKE_PG_PROJECT="alphadeck_dev", FAKE_EMPTIED=printed)
    assert r.code == 1, r.out
    assert f"printed '{printed.replace(' ', '')}', not a count" in r.out
    assert "OK: " not in r.out


@needs_bash
def test_a_failed_issue_log_clear_fails_the_refresh(stage):
    r = stage("refresh-dev.sh", FAKE_PG_PROJECT="alphadeck_dev", FAKE_EMPTY_FAIL="1")
    assert r.code == 1, r.out
    assert "emptying the restored issue log (ops_issue) in alphadeck_dev failed" in r.out
    assert "OK: " not in r.out


@needs_bash
def test_a_failed_clear_fails_the_refresh(stage):
    r = stage("refresh-dev.sh", FAKE_PG_PROJECT="alphadeck_dev", FAKE_CLEAR_FAIL="1")
    assert r.code == 1, r.out
    assert "clearing the restored Slack webhooks in alphadeck_dev failed" in r.out
    assert "OK: " not in r.out


@needs_bash
@pytest.mark.parametrize("stack", sorted(STACKS))
def test_the_dry_run_names_the_clear(stage, stack):
    script, args, target = STACKS[stack]
    r = stage(script, *args, "--dry-run", FAKE_PG_PROJECT=target)
    assert r.code == 0, r.out
    assert f"step (webhooks): set every user_meta.slack_webhook_url to NULL in {target}" in r.out
    assert f"step (issue log): delete every copied ops_issue row in {target}" in r.out
    assert [ln for ln in r.log if ln.startswith("docker")] == []


@needs_bash
@pytest.mark.parametrize(
    "db, project, says",
    [
        ("alphadeck", "alphadeck_dev", "target database 'alphadeck' is not alphadeck_<name>"),
        ("alphadeck_dev", "alphadeck", "target project 'alphadeck' is not alphadeck_<name>"),
        ("", "alphadeck_dev", "target database '' is not alphadeck_<name>"),
        # a value with a newline: a line-by-line grep passed it, a whole-string match refuses it
        # (passed as a literal backslash-n and expanded inside bash: a Windows argv does not carry a newline whole)
        ("alphadeck_dev\\nalphadeck", "alphadeck_dev", "is not alphadeck_<name>"),
        ("alphadeck_dev", "alphadeck_dev\\nalphadeck", "is not alphadeck_<name>"),
    ],
)
def test_the_helper_refuses_prods_names_before_any_docker_call(stage, db, project, says):
    root = stage.root
    snippet = (
        'say() { echo "--> $*"; }; fail() { echo "FAIL: $*" >&2; exit 1; }; '
        'printf -v db "%b" "$1"; printf -v project "%b" "$2"; '
        'source scripts/clear-webhooks.sh; clear_restored_webhooks pg-ctr "$db" "$project"'
    )
    shims_log = root.parent / "shim.log"
    if shims_log.exists():
        shims_log.unlink()
    env = {k: v for k, v in os.environ.items() if not k.startswith(("FAKE_", "SHIM_", "DOCKER_"))}
    env.update(
        SHIM_LOG=shims_log.as_posix(),
        DOCKER_HOST="tcp://127.0.0.1:9",
        FAKE_PG_PROJECT="alphadeck_dev",
    )
    proc = subprocess.run(
        [
            _BASH,
            "-c",
            _LAUNCH,
            "launch",
            str(root.parent / "shims"),
            "-c",
            snippet,
            "x",
            db,
            project,
        ],
        cwd=root,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )
    assert proc.returncode == 1, proc.stdout
    assert says in proc.stdout
    logged = shims_log.read_text(encoding="utf-8") if shims_log.exists() else ""
    assert "docker" not in logged


@needs_bash
@pytest.mark.parametrize(
    "fake, says",
    [
        (
            {"FAKE_INSPECT_FAIL": "1"},
            "cannot read the Compose project of container pg-ctr - refusing",
        ),
        (
            {"FAKE_PG_PROJECT": ""},
            "container pg-ctr belongs to project '<none>', not 'alphadeck_dev'",
        ),
    ],
    ids=["inspect-fails", "inspect-prints-nothing"],
)
def test_an_unreadable_project_label_is_refused(stage, fake, says):
    env = {"FAKE_PG_PROJECT": "alphadeck_dev", **fake}
    r = stage("refresh-dev.sh", **env)
    assert r.code == 1, r.out
    assert says in r.out
    assert r.updates() == [] and r.deletes() == [] and "OK: " not in r.out
