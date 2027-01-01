"""``scripts/agent_hooks.py``, the command guard, and the three places that call it: ``.agents/hooks.json``
(Antigravity), ``.claude/settings.json`` (Claude Code) and the suite's own start check
(``tests/server_wide_guard.py``). Every case is a string; nothing here runs a command or sends a statement.
"""

from __future__ import annotations

import importlib.util
import io
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests import server_wide_guard

_REPO = Path(__file__).resolve().parents[3]
_SCRIPT = _REPO / "scripts" / "agent_hooks.py"
_HOOKS_JSON = _REPO / ".agents" / "hooks.json"
_CLAUDE_SETTINGS = _REPO / ".claude" / "settings.json"


@pytest.fixture(scope="module")
def ah():
    spec = importlib.util.spec_from_file_location("agent_hooks", _SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["agent_hooks"] = module
    spec.loader.exec_module(module)
    return module


def _bash(command: str, tool: str = "Bash") -> dict:
    return {
        "hook_event_name": "PreToolUse",
        "tool_name": tool,
        "tool_input": {"command": command},
    }


def _write(path: str, content: str) -> dict:
    return {"tool_name": "Write", "tool_input": {"file_path": path, "content": content}}


def test_hooks_json_is_valid_and_points_to_agent_hooks():
    data = json.loads(_HOOKS_JSON.read_text(encoding="utf-8"))
    pre = data["safety-gate"]["PreToolUse"][0]
    assert pre["matcher"] == "run_command"
    assert "../scripts/agent_hooks.py pre-tool-use" in pre["hooks"][0]["command"]
    stop = data["agent-sync-guard"]["Stop"][0]
    assert "../scripts/agent_hooks.py stop" in stop["command"]


def test_claude_settings_run_the_guard_on_every_tool_it_judges_and_fail_closed(ah):
    """One ``PreToolUse`` entry names exactly the tools the script judges, and a hook that cannot start, exits
    with an error or times out blocks the call."""
    entries = json.loads(_CLAUDE_SETTINGS.read_text(encoding="utf-8"))["hooks"]["PreToolUse"]
    assert len(entries) == 1
    assert (
        set(entries[0]["matcher"].split("|")) == ah._CLAUDE_COMMAND_TOOLS | ah._CLAUDE_WRITE_TOOLS
    )
    (hook,) = entries[0]["hooks"]
    assert hook["type"] == "command"
    assert hook["args"] == [
        "${CLAUDE_PROJECT_DIR}/scripts/agent_hooks.py",
        "claude-pre-tool-use",
    ]
    assert hook["onFailure"] == "block"
    assert 0 < hook["timeout"] <= 15


_SHELL_DENIED = [
    "docker compose down -v",
    "docker compose -f docker-compose.prod.yml down --volumes",
    "psql postgresql://alphadeck:alphadeck@localhost:5544/alphadeck",
    "docker exec alphadeck-db-1 psql -U alphadeck",
    "DATABASE_URL=postgresql://u:p@localhost:5544/alphadeck python -m pipeline.daily",
    "$env:DATABASE_URL='postgresql://u:p@localhost:5545/alphadeck'; pytest",
    "python -c \"cur.execute('DROP DATABASE alphadeck')\"",
    "git push --force origin main",
    "git push -f origin feature",
    "git reset --hard HEAD~1",
    "git branch -D stale-branch",
    "git worktree remove --force .claude/worktrees/foo",
]

_SERVER_WIDE_DENIED = [
    "python -c \"cur.execute('UPDATE pg_database SET datconnlimit=-2 WHERE datname=%s', (name,))\"",
    "python -c \"conn.execute('DELETE FROM pg_authid WHERE rolname = %s', (role,))\"",
    "python -c \"conn.execute('insert into pg_catalog.pg_db_role_setting values (0, 0, NULL)')\"",
    "python -c \"cur.execute('ALTER SYSTEM SET autovacuum_naptime = 1')\"",
    "python -c \"cur.execute('SELECT pg_reload_conf()')\"",
    "python -c \"cur.execute('ALTER DATABASE alphadeck_test_ab12cd34 CONNECTION LIMIT 0')\"",
    "python -c \"cur.execute('SELECT pg_terminate_backend(pid) FROM pg_stat_activity')\"",
    "python -c \"cur.execute('SELECT pg_cancel_backend(%s)', (pid,))\"",
    "python -c \"cur.execute('alter role alphadeck SET statement_timeout = 0')\"",
    "python -c \"cur.execute('CREATE ROLE tester SUPERUSER LOGIN')\"",
    "python -c \"cur.execute('DROP USER alphadeck_ro')\"",
    "python -c \"cur.execute('CREATE DATABASE scratch')\"",
    "python -c \"cur.execute('DROP DATABASE alphadeck_test_ab12cd34 WITH (FORCE)')\"",
    # the same statements inside a heredoc or a here-string that feeds an interpreter or a file
    ".venv/Scripts/python.exe - <<'PY'\ncur.execute(\"UPDATE pg_database SET datallowconn = false\")\nPY",
    "$sql = @'\nALTER SYSTEM SET max_connections = 5\n'@\ndocker exec pg psql -c $sql",
    "cat > tests/db/test_probe.py <<'EOF'\nconn.execute('SELECT pg_terminate_backend(%s)', (pid,))\nEOF",
    "bash <<'EOF'\ngit push --force origin main\nEOF",
]


@pytest.mark.parametrize("cmd", _SHELL_DENIED + _SERVER_WIDE_DENIED)
def test_pre_tool_use_denies_dangerous_commands(ah, cmd):
    res = ah.handle_pre_tool_use(
        {"toolCall": {"name": "run_command", "args": {"CommandLine": cmd}}}
    )
    assert res["decision"] == "deny"
    assert res["reason"].startswith("Blocked:")


_ALLOWED = [
    'bash scripts/prod-sql.sh "SELECT count(*) FROM securities"',
    "git status --short",
    "git branch -d merged-branch",
    "git worktree remove .claude/worktrees/foo",
    "git push -u origin chore/hooks",
    "python -c \"cur.execute('DROP DATABASE alphadeck_test_12345678')\"",
    'git grep "DROP DATABASE"',
    'Select-String -Path AGENTS.md -Pattern "docker compose down -v"',
    "@'\nBlock docker compose down -v and git push --force\n'@ | git commit -F -",
    "git commit -F - <<'MSG'\nBlock psql and DROP DATABASE\nMSG",
    # reading a catalog is not a write to it
    'bash scripts/prod-sql.sh "SELECT datname, datconnlimit FROM pg_database"',
    'bash scripts/prod-sql.sh "SELECT pid, state FROM pg_stat_activity WHERE datname = current_database()"',
    "python -m db.drop_test_dbs --dry-run",
    ".venv/Scripts/python.exe -m pytest tests/db/test_db_reset.py -n 6",
    # message text that names a statement, through the sinks the guard knows
    "git commit -F - <<'MSG'\nRefuse UPDATE pg_database, ALTER SYSTEM and ALTER DATABASE\nMSG",
    "cd backend && git commit -F - <<'MSG'\nRefuse pg_terminate_backend(pid) from a test\nMSG",
    'gh pr create --title "Guard" \\\n  --body "$(cat <<\'EOF\'\nRefuses ALTER SYSTEM and DROP ROLE.\nEOF\n)"',
    "$msg = @'\nRefuse CREATE DATABASE typed by hand\n'@; $msg | git commit -F -",
    # plain English that shares words with a statement
    'git commit -m "Create user workspace on sign-up; drop role column from the export"',
    'gh issue create --title "Update pg_dump flags and pg_hba notes"',
]


@pytest.mark.parametrize("cmd", _ALLOWED)
def test_pre_tool_use_allows_safe_commands_and_heredocs(ah, cmd):
    res = ah.handle_pre_tool_use(
        {"toolCall": {"name": "run_command", "args": {"CommandLine": cmd}}}
    )
    assert res == {"decision": "allow"}


def test_pre_tool_use_ignores_other_tools(ah):
    res = ah.handle_pre_tool_use({"toolCall": {"name": "read_file", "args": {"Path": "AGENTS.md"}}})
    assert res == {"decision": "allow"}


@pytest.mark.parametrize("cmd", _SERVER_WIDE_DENIED)
@pytest.mark.parametrize("tool", ["Bash", "PowerShell", "mcp__terminal__run_in_terminal"])
def test_claude_denies_a_server_wide_statement_on_every_shell_tool(ah, tool, cmd):
    verdict, reason = ah.claude_decision(_bash(cmd, tool))
    if "CREATE DATABASE" in cmd or "WITH (FORCE)" in cmd:
        assert verdict == "ask"  # typed by hand in a restore or a reseed, on the operator's go
    else:
        assert verdict == "deny"
        assert reason.startswith("Blocked:")


@pytest.mark.parametrize(
    "cmd",
    [
        "docker compose down -v",
        "DATABASE_URL=postgresql://u:p@localhost:5544/alphadeck python -m pipeline.daily",
        "git push --force origin main",
        "git reset --hard HEAD~1",
        "git worktree remove --force .claude/worktrees/foo",
        # a refusal outranks a prompt when one command trips both
        'docker exec alphadeck-postgres-1 psql -U alphadeck -c "ALTER SYSTEM SET autovacuum = off"',
    ],
)
def test_claude_denies_what_no_skill_runs(ah, cmd):
    verdict, reason = ah.claude_decision(_bash(cmd))
    assert verdict == "deny"
    assert reason.startswith("Blocked:")


@pytest.mark.parametrize(
    "cmd",
    [
        # prune-stale: the survey and the drop of one test database
        "docker exec alphadeck-postgres-1 psql -U alphadeck -d postgres -tAc "
        "\"SELECT datname FROM pg_database WHERE datname LIKE 'alphadeck_test%'\"",
        "docker exec alphadeck-postgres-1 psql -U alphadeck -d postgres -c "
        "'DROP DATABASE \"alphadeck_test_ab12cd34\"'",
        "git branch -D superseded-branch",
        # backup-restore and dev-stack
        "docker exec alphadeck-postgres-1 psql -U alphadeck -d postgres -v ON_ERROR_STOP=1 "
        '-c "DROP DATABASE IF EXISTS alphadeck WITH (FORCE)" -c "CREATE DATABASE alphadeck"',
        'psql -U alphadeck -d postgres -c "DROP DATABASE IF EXISTS alphadeck_dev WITH (FORCE)"',
        # data-repair: the read-only ledger read
        "docker exec -e PGOPTIONS='-c default_transaction_read_only=on' alphadeck-postgres-1 "
        'psql -U alphadeck -d alphadeck -c "SELECT tool, action FROM repair_ledger"',
    ],
)
def test_claude_asks_the_operator_for_what_a_skill_runs_on_their_go(ah, cmd):
    verdict, reason = ah.claude_decision(_bash(cmd))
    assert verdict == "ask"
    assert reason.startswith("The command guard stopped")


@pytest.mark.parametrize("cmd", _ALLOWED)
def test_claude_has_no_objection_to_safe_commands(ah, cmd):
    assert ah.claude_decision(_bash(cmd)) is None


def test_claude_ignores_tools_it_does_not_guard(ah):
    assert (
        ah.claude_decision({"tool_name": "Read", "tool_input": {"file_path": "AGENTS.md"}}) is None
    )
    assert (
        ah.claude_decision({"tool_name": "mcp__alphadeck-prod__get_clock", "tool_input": {}})
        is None
    )


@pytest.mark.parametrize(
    "path",
    [
        "backend/tests/db/test_probe.py",
        "C:\\repo\\.claude\\worktrees\\x\\backend\\tests\\db\\test_probe.py",
        "backend/db/migrations/0999_limits.sql",
        "scripts/probe.sh",
        "scripts/probe.ps1",
    ],
)
@pytest.mark.parametrize(
    "text",
    [
        "conn.execute(\"UPDATE pg_database SET datconnlimit = -2 WHERE datname = 'x'\")",
        "ALTER SYSTEM SET autovacuum = off;",
        "SELECT pg_reload_conf();",
        "ALTER DATABASE alphadeck_test_ab12cd34 SET autovacuum_naptime = 1;",
        "SELECT pg_terminate_backend(pid) FROM pg_stat_activity;",
        "CREATE ROLE probe LOGIN;",
        "drop database alphadeck_test_ab12cd34",
        "CREATE DATABASE scratch",
    ],
)
def test_claude_denies_a_code_file_that_spells_out_a_server_wide_statement(ah, path, text):
    verdict, reason = ah.claude_decision(_write(path, f"# a probe\n{text}\n"))
    assert verdict == "deny"
    assert reason.startswith("Blocked:")
    edit = {
        "tool_name": "Edit",
        "tool_input": {"file_path": path, "old_string": "x", "new_string": text},
    }
    assert ah.claude_decision(edit) == (verdict, reason)


def test_claude_allows_the_files_that_hold_a_statement_by_design_and_text_that_is_not_code(
    ah,
):
    statement = 'conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(target)))'
    for path in (
        "backend/db/testdb.py",
        "C:\\repo\\backend\\db\\drop_test_dbs.py",
        "scripts/refresh-dev.sh",
        "docs/OPERATIONS.md",
        ".agents/skills/backup-restore/SKILL.md",
    ):
        assert ah.claude_decision(_write(path, statement)) is None, path
    # a file of the same name elsewhere is not on the list
    assert ah.claude_decision(_write("backend/tests/testdb.py", statement)) is not None


def test_claude_allows_code_that_reads_a_catalog_or_sets_a_table_option(ah):
    text = (
        "cur.execute('SELECT datname FROM pg_database WHERE datname = current_database()')\n"
        "cur.execute('SELECT 1 FROM pg_stat_activity WHERE backend_type = %s', (kind,))\n"
        "conn.execute('ALTER TABLE thesis SET (autovacuum_enabled = false)')\n"
        '"""Create user accounts, then drop role grants the test no longer needs."""\n'
    )
    assert ah.claude_decision(_write("backend/tests/db/test_reset_probe.py", text)) is None
    assert ah.check_text(text) is None


@pytest.mark.parametrize(
    "payload",
    [
        {"tool_name": "Bash"},
        {"tool_name": "Bash", "tool_input": {}},
        {"tool_name": "PowerShell", "tool_input": {"command": ["git", "status"]}},
        {"tool_name": "Write", "tool_input": "backend/x.py"},
    ],
)
def test_claude_cannot_judge_a_call_with_nothing_to_read(ah, payload):
    with pytest.raises(ValueError):
        ah.claude_decision(payload)


def _run_cli(ah, monkeypatch, capsys, stdin, event="claude-pre-tool-use"):
    monkeypatch.setattr(sys, "stdin", stdin)
    code = ah.main([event])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_claude_cli_prints_a_deny_an_ask_or_nothing(ah, monkeypatch, capsys):
    code, out, _ = _run_cli(ah, monkeypatch, capsys, io.StringIO(json.dumps(_bash("git push -f"))))
    decision = json.loads(out)["hookSpecificOutput"]
    assert code == 0
    assert decision["hookEventName"] == "PreToolUse"
    assert decision["permissionDecision"] == "deny"
    assert decision["permissionDecisionReason"].startswith("Blocked:")

    code, out, _ = _run_cli(
        ah, monkeypatch, capsys, io.StringIO(json.dumps(_bash("psql --version")))
    )
    assert code == 0
    assert json.loads(out)["hookSpecificOutput"]["permissionDecision"] == "ask"

    # no objection prints nothing: the guard never approves a call, the harness's own permission flow decides
    code, out, _ = _run_cli(ah, monkeypatch, capsys, io.StringIO(json.dumps(_bash("git status"))))
    assert (code, out) == (0, "")


@pytest.mark.parametrize("raw", ["", "not json", "[]", json.dumps({"tool_name": "Bash"})])
def test_claude_cli_blocks_a_call_it_cannot_read(ah, monkeypatch, capsys, raw):
    """Exit 2 is the harness's blocking error: a payload the guard cannot judge does not go through."""
    code, out, err = _run_cli(ah, monkeypatch, capsys, io.StringIO(raw))
    assert code == 2
    assert out == ""
    assert "could not be checked" in err


def test_cli_reads_the_payload_as_utf8_bytes(ah, monkeypatch, capsys):
    """A command with characters a Windows console code page cannot decode is still read and judged."""
    command = "git commit -m \u201cfix \u2014 \U0001f600\u201d && git push --force"
    raw = json.dumps(_bash(command), ensure_ascii=False).encode("utf-8")
    stdin = SimpleNamespace(buffer=io.BytesIO(raw))
    code, out, _ = _run_cli(ah, monkeypatch, capsys, stdin)
    assert code == 0
    assert json.loads(out)["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_no_other_tracked_source_holds_a_server_wide_statement(ah):
    """Outside ``tests/``, which a run checks as it starts, the only code files that spell out a server-wide
    statement are the ones the guard lists, and each listed file does hold one."""
    skipped = {".venv", "node_modules", "__pycache__", "tests"}
    found = []
    for top in ("backend", "scripts", "infra"):
        for folder, subfolders, names in os.walk(_REPO / top):
            subfolders[:] = [name for name in subfolders if name not in skipped]
            for path in (Path(folder) / name for name in names):
                if ah.text_exempt(path):
                    continue
                if ah.check_text(path.read_text(encoding="utf-8", errors="replace")):
                    found.append(path.relative_to(_REPO).as_posix())
    assert found == []
    for name in ah._TEXT_EXEMPT:
        assert ah.check_text((_REPO / name).read_text(encoding="utf-8")), name


def test_stop_allows_when_continuation_active_or_non_normal_stop(ah):
    assert ah.handle_stop({"continuationActive": True, "terminationReason": "NO_TOOL_CALL"}) == {
        "decision": "allow"
    }
    assert ah.handle_stop({"continuationActive": False, "terminationReason": "USER_CANCELED"}) == {
        "decision": "allow"
    }


def test_stop_allows_when_agent_sources_are_clean(ah, monkeypatch):
    monkeypatch.setattr(ah, "_agents_sources_dirty", lambda _root: False)
    assert ah.handle_stop(
        {"continuationActive": False, "terminationReason": "NO_TOOL_CALL", "cwd": str(_REPO)}
    ) == {"decision": "allow"}


def test_stop_blocks_once_when_canonical_agents_drifted(ah, tmp_path, monkeypatch):
    # Minimal repo with a canonical skill and no generated adapters yet.
    skill = tmp_path / ".agents" / "skills" / "demo"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        "---\nname: demo\ndescription: Demo.\n---\n\n# Demo\n", encoding="utf-8"
    )
    scripts_dir = tmp_path / "scripts"
    scripts_dir.mkdir()
    (scripts_dir / "sync_agents.py").write_text(
        (_REPO / "scripts" / "sync_agents.py").read_text(encoding="utf-8"), encoding="utf-8"
    )
    monkeypatch.setattr(ah, "_agents_sources_dirty", lambda _root: True)

    res = ah.handle_stop(
        {"continuationActive": False, "terminationReason": "NO_TOOL_CALL", "cwd": str(tmp_path)}
    )
    assert res["decision"] == "continue"
    assert "sync_agents.py --write" in res["reason"]


def test_cli_stdin_stdout_contract(ah, monkeypatch, capsys):
    payload = json.dumps(
        {"toolCall": {"name": "run_command", "args": {"CommandLine": "git push -f"}}}
    )
    code, out, _ = _run_cli(ah, monkeypatch, capsys, io.StringIO(payload), event="pre-tool-use")
    assert code == 0
    assert json.loads(out)["decision"] == "deny"


def _tests_tree(tmp_path: Path) -> Path:
    """A small ``tests`` folder: a shared conftest and helper, a clean test, and one that holds a statement."""
    root = tmp_path / "backend" / "tests"
    (root / "db").mkdir(parents=True)
    (root / "app").mkdir()
    (root / "conftest.py").write_text("import pytest\n", encoding="utf-8")
    (root / "helper.py").write_text("ROOTS = ('thesis',)\n", encoding="utf-8")
    (root / "app" / "test_clean.py").write_text(
        "def test_ok():\n    assert True\n", encoding="utf-8"
    )
    (root / "db" / "test_probe.py").write_text(
        "SQL = \"UPDATE pg_database SET datconnlimit = -2 WHERE datname = 'x'\"\n",
        encoding="utf-8",
    )
    return root.resolve()


def test_start_check_reads_the_files_a_run_names_and_what_every_run_loads(tmp_path):
    root = _tests_tree(tmp_path)
    backend = root.parent

    def names(args: list[str]) -> set[str]:
        return {
            p.relative_to(root).as_posix()
            for p in server_wide_guard.files_of_run(args, backend, root)
        }

    shared = {"conftest.py", "helper.py"}
    everything = shared | {"app/test_clean.py", "db/test_probe.py"}
    assert names(["tests/app/test_clean.py::test_ok"]) == shared | {"app/test_clean.py"}
    assert names(["tests/db"]) == shared | {"db/test_probe.py"}
    # the whole suite, named as its folder, as the folder above it, or by a name that is not a path
    assert names(["tests"]) == everything
    assert names(["."]) == everything
    assert names(["tests.app.test_clean"]) == everything


def test_start_check_stops_a_run_that_names_a_file_with_a_server_wide_statement(
    tmp_path,
):
    root = _tests_tree(tmp_path)
    backend = root.parent
    server_wide_guard.refuse_server_wide_statements(
        ["tests/app"], backend, root
    )  # a clean folder runs
    with pytest.raises(pytest.UsageError) as refusal:
        server_wide_guard.refuse_server_wide_statements(["tests/db/test_probe.py"], backend, root)
    message = str(refusal.value)
    assert "test_probe.py" in message
    assert "a write to a system catalog" in message
    assert "ask the operator" in message
    with pytest.raises(pytest.UsageError):
        server_wide_guard.refuse_server_wide_statements(["tests"], backend, root)


def test_start_check_stops_the_run_when_the_guard_script_is_missing(tmp_path):
    root = _tests_tree(tmp_path)
    with pytest.raises(pytest.UsageError, match="could not run"):
        server_wide_guard.refuse_server_wide_statements(
            ["tests/app"],
            root.parent,
            root,
            script=tmp_path / "scripts" / "agent_hooks.py",
        )


def test_start_check_runs_once_per_run_not_once_per_xdist_worker(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(
        server_wide_guard,
        "refuse_server_wide_statements",
        lambda args, invocation_dir: calls.append((args, invocation_dir)),
    )
    params = SimpleNamespace(dir=tmp_path)
    worker = SimpleNamespace(
        args=["tests"], invocation_params=params, workerinput={"workerid": "gw0"}
    )
    server_wide_guard.check_at_start(worker)
    assert calls == []
    server_wide_guard.check_at_start(SimpleNamespace(args=["tests"], invocation_params=params))
    assert calls == [(["tests"], tmp_path)]
