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
import time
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


def test_hooks_json_is_valid_and_points_to_agent_hooks(ah):
    data = json.loads(_HOOKS_JSON.read_text(encoding="utf-8"))
    pre = data["safety-gate"]["PreToolUse"][0]
    assert set(pre["matcher"].split("|")) == {"run_command"} | ah._ANTIGRAVITY_WRITE_TOOLS
    assert "../scripts/agent_hooks.py pre-tool-use" in pre["hooks"][0]["command"]
    stop = data["agent-sync-guard"]["Stop"][0]
    assert "../scripts/agent_hooks.py stop" in stop["command"]


def test_claude_settings_run_the_guard_on_every_tool_it_judges_and_fail_closed(ah):
    """One ``PreToolUse`` entry names exactly the tools the script judges. Any failure of the command becomes
    exit 2, the blocking error every Claude Code version honors, and ``onFailure`` blocks on a hook that cannot
    start or times out. The command is one shell string: a version without the ``args`` form would run a bare
    ``python`` that reads the payload as a script and exits 0."""
    entries = json.loads(_CLAUDE_SETTINGS.read_text(encoding="utf-8"))["hooks"]["PreToolUse"]
    assert len(entries) == 1
    guarded = ah._CLAUDE_COMMAND_TOOLS | ah._CLAUDE_WRITE_TOOLS
    assert set(entries[0]["matcher"].split("|")) == guarded
    (hook,) = entries[0]["hooks"]
    assert hook["type"] == "command"
    script = '"${CLAUDE_PROJECT_DIR}/scripts/agent_hooks.py"'
    assert hook["command"] == f"python {script} claude-pre-tool-use || exit 2"
    assert "args" not in hook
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

# `psql` wherever it is run, not only first in a command or right after `docker exec`.
_PSQL_BEHIND_SOMETHING = [
    "PGPASSWORD=x psql -h localhost -p 5544 -U alphadeck",
    "/usr/bin/psql -p 5544",
    "sudo -u postgres psql",
    "bash -c \"psql -c 'select 1'\"",
    "python -c \"import subprocess; subprocess.run(['psql', '-c', 'select 1'])\"",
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
    # a message command on the same line does not make another command's heredoc message text
    "python - <<'PY' && git commit -am done\nALTER SYSTEM SET x = 1\nPY",
    "git commit -m wip && python - <<'PY'\nALTER SYSTEM SET x = 1\nPY",
    "gh pr view 1; docker exec -i pg python - <<'PY'\nALTER SYSTEM SET x = 1\nPY",
    "python - <<'PY' | git commit -F -\ncur.execute('ALTER SYSTEM SET x = 1')\nPY",
    # a statement that runs over lines
    "python - <<'PY'\ncur.execute('UPDATE'\n  ' pg_database SET datconnlimit = 0')\nUPDATE\n  pg_database\nPY",
    "python - <<'PY'\nDELETE FROM\n  pg_authid\nPY",
    # other spellings of a catalog write
    'python -c "cur.execute(\'UPDATE \\"pg_database\\" SET datconnlimit = 0\')"',
    "python -c \"cur.execute('MERGE INTO pg_database d USING t ON true WHEN MATCHED THEN DELETE')\"",
    "python -c \"cur.execute('COPY pg_authid FROM stdin')\"",
    # what a search is piped into is a command
    "grep -l foo x.sql | docker exec -i pg python -c \"cur.execute('ALTER SYSTEM SET x = 1')\"",
    "rg x f | python -c \"cur.execute('UPDATE pg_database SET datconnlimit = -2')\"",
    # the same acts through the programs Postgres ships
    "docker exec alphadeck-postgres-1 dropdb -U alphadeck --force alphadeck",
    "docker exec alphadeck-postgres-1 createdb -U alphadeck scratch",
    "docker exec alphadeck-postgres-1 createuser -U alphadeck -s probe",
    "docker exec alphadeck-postgres-1 pg_ctl reload",
    'docker exec pg sh -c "dropdb alphadeck"',
    "PGPASSWORD=x createdb scratch",
    "python -c \"import subprocess; subprocess.run(['dropdb', 'alphadeck'])\"",
    "docker exec -i pg pg_restore --clean --create -d postgres x.dump",
    # a heredoc inside a substitution is message text only when `cat` reads it
    "gh pr create --body \"$(python - <<'PY'\nALTER SYSTEM SET x = 1\nPY\n)\"",
    "git commit -m $(python - <<'PY'\nALTER SYSTEM SET x = 1\nPY\n)",
    "git commit -F <(python - <<'PY'\nALTER SYSTEM SET x = 1\nPY\n)",
    # a body the shell runs part of is not message text
    "git commit -F - <<MSG\n$(python -c \"cur.execute('ALTER SYSTEM SET x = 1')\")\nMSG",
    "@\"\n$(python -c 'cur.execute(1); ALTER SYSTEM')\n\"@ | git commit -F -",
    # the git word counts only as the subcommand
    "git diff merge <<'E' | python -\nALTER SYSTEM SET x = 1\nE",
    # a heredoc ends at the first line that starts with its tag, even when it is empty or tab-indented
    "git commit -F - <<'MSG'\nMSG\npython -c 'ALTER SYSTEM'\ncat <<'MSG'\nx\nMSG",
    "git commit -F - <<-'MSG'\n\tx\n\tMSG\npython -c 'ALTER SYSTEM'\ncat <<'MSG'\nx\nMSG",
    # what a search itself runs is a command
    "grep \"$(python -c 'ALTER SYSTEM')\" f",
    "grep x <(python -c 'ALTER SYSTEM')",
    "Select-String x (docker exec pg dropdb alphadeck)",
    # a line of code that starts with the word grep is not a search
    "python - <<'PY'\ngrep = cur.execute('ALTER SYSTEM SET x = 1')\nPY",
    'python -c \'c.execute("alter role \\"a b\\" superuser")\'',
    # a program behind a quoted shell command, a keyword, or a program that runs another
    "bash -c 'dropdb alphadeck'",
    'bash -c "createdb scratch"',
    "sudo -u postgres dropdb alphadeck",
    "su postgres -c 'pg_ctl reload'",
    "timeout 30 dropdb alphadeck",
    "cat names | xargs -I{} dropdb {}",
    "if dropdb x; then echo; fi",
    "! dropdb x",
    "ssh h 'dropdb x'",
    "for d in a b; do dropdb $d; done",
    "kubectl exec pod -- dropdb alphadeck",
    # a line that ends in a backtick or in a backslash and a space is not continued: the next line is a command
    "git commit -m `x`\npython - <<'PY'\nALTER SYSTEM SET x = 1\nPY",
    "git commit -m x \\ \npython - <<'PY'\nALTER SYSTEM SET x = 1\nPY",
]

# Inputs the guard refused before it read heredoc bodies, or let through by a loophole it no longer has.
_STILL_DENIED = [
    "grep x f & docker compose down -v",
    "docker compose <<EOF\nx\nEOF down -v",
    "docker exec pg @'\nx\n'@ psql",
    "git commit -F - <<'MSG' && git push --force\nmsg\nMSG",
    "python -c \"cur.execute('DROP DATABASE alphadeck /* alphadeck_test_ */')\"",
    # a command that does not start with a search is judged whole, as before
    'git log --oneline | grep "DROP DATABASE"',
    "ps aux | grep '(psql'",
    # a continued line is one command
    "git push \\\n  --force origin main",
    "docker compose -f infra/docker-compose.yml \\\n  down -v",
    "git push `\n  --force origin main",
]


@pytest.mark.parametrize("cmd", _SHELL_DENIED + _SERVER_WIDE_DENIED + _STILL_DENIED)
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
    "cat <<'EOF' | git commit -F -\nRefuse CREATE DATABASE typed by hand\nEOF",
    "GIT_AUTHOR_DATE=now git commit -F - <<'MSG'\nRefuse pg_reload_conf() from a test\nMSG",
    # a read, a search pattern and a sentence are not statements
    "python -c \"cur.execute('COPY pg_database TO stdout')\"",
    'grep -E "a|ALTER SYSTEM" notes.md',
    'git commit -m "We alter user settings and alter group order here"',
    # a commit inside a group or after a shell keyword, and git's own options before the subcommand
    "(git commit -F - <<'MSG'\nRefuse ALTER SYSTEM\nMSG\n)",
    "if true; then git commit -F - <<'MSG'\nRefuse ALTER SYSTEM\nMSG\nfi",
    "git -C backend commit -F - <<'MSG'\nRefuse ALTER SYSTEM\nMSG",
    "git commit -F - <<MSG\nRefuse ALTER SYSTEM from a test\nMSG",
    # a program's name where it is only mentioned
    "git checkout -b fix/dropdb-guard",
    "python -m pytest tests/ops -k createdb",
    "git log --grep createdb",
    "which createdb",
    "docker exec pg pg_ctl status",
    "cat > notes.md <<'EOF'\nuse createdb for that\nEOF",
    "docker exec -i pg pg_restore -U alphadeck -d alphadeck x.dump",
    'grep -l "foo" $(git ls-files "*.py")',
    "command -v psql",
    "which psql",
    "docker logs alphadeck-postgres-1 | grep psql",
    # a search for a statement, wherever it stands in a pipeline, and whatever quotes its pattern
    "git diff | grep 'ALTER SYSTEM'",
    "cat a.py | grep -n 'ALTER SYSTEM'",
    "git show HEAD:a.py | grep 'pg_terminate_backend('",
    "grep -rn '`ALTER SYSTEM`' docs",
    "rg -n '`ALTER DATABASE`' AGENTS.md",
    "Select-String -Path (git ls-files '*.py') -Pattern 'ALTER SYSTEM'",
    # a git option whose value holds a quoted space
    "git -C \"C:/a b/c\" commit -F - <<'MSG'\nRefuse ALTER SYSTEM\nMSG",
    "git -c user.name=\"A B\" commit -F - <<'MSG'\nRefuse ALTER SYSTEM\nMSG",
    # Markdown written through a heredoc: a line that ends in a backtick is not continued
    "cat > a.md <<'E'\nrun `git push`\nnever --force\nE",
    "cat > a.md <<'E'\nrun `git branch`\nnot -D\nE",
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


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        (
            "write_file",
            {
                "Path": "backend/tests/db/test_probe.py",
                "Content": 'conn.execute("ALTER SYSTEM SET max_connections = 5")\n',
            },
        ),
        (
            "edit_file",
            {
                "Path": "scripts/helper.py",
                "Target": "pass",
                "Replacement": 'cur.execute("SELECT pg_terminate_backend(pid)")',
            },
        ),
        (
            "edit_file",
            {
                "Path": "backend/db/helper.py",
                "Edits": [
                    {"Target": "a", "Replacement": "b"},
                    {"Target": "c", "Replacement": 'cur.execute("CREATE ROLE evil SUPERUSER")'},
                ],
            },
        ),
    ],
)
def test_antigravity_denies_server_wide_statement_written_to_code(ah, tool, args):
    res = ah.handle_pre_tool_use({"toolCall": {"name": tool, "args": args}})
    assert res["decision"] == "deny"
    assert res["reason"].startswith("Blocked:")


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        (
            "write_file",
            {"Path": "docs/OPERATIONS.md", "Content": "Never run `ALTER SYSTEM`.\n"},
        ),
        (
            "edit_file",
            {
                "Path": "backend/db/testdb.py",
                "Target": "x",
                "Replacement": "CREATE DATABASE alphadeck_test_1",
            },
        ),
        (
            "write_file",
            {"Path": "backend/tests/db/test_ok.py", "Content": "def test_ok(): assert True\n"},
        ),
    ],
)
def test_antigravity_allows_exempt_paths_and_safe_writes(ah, tool, args):
    res = ah.handle_pre_tool_use({"toolCall": {"name": tool, "args": args}})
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


@pytest.mark.parametrize("cmd", _PSQL_BEHIND_SOMETHING)
def test_psql_is_stopped_wherever_it_is_run(ah, cmd):
    """A prompt in Claude Code, a refusal in Antigravity."""
    verdict, _ = ah.claude_decision(_bash(cmd))
    assert verdict == "ask"
    res = ah.handle_pre_tool_use(
        {"toolCall": {"name": "run_command", "args": {"CommandLine": cmd}}}
    )
    assert res["decision"] == "deny"


@pytest.mark.parametrize("cmd", _ALLOWED)
def test_claude_has_no_objection_to_safe_commands(ah, cmd):
    assert ah.claude_decision(_bash(cmd)) is None


def test_claude_ignores_tools_it_does_not_guard(ah):
    for tool, tool_input in (
        ("Read", {"file_path": "AGENTS.md"}),
        ("mcp__alphadeck-prod__get_clock", {}),
    ):
        assert ah.claude_decision({"tool_name": tool, "tool_input": tool_input}) is None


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
        "alter role alphadeck with password 'x';",
        'UPDATE\n    "pg_database" SET datconnlimit = 0',
        "docker exec alphadeck-postgres-1 dropdb --force alphadeck",
        "subprocess.run(['dropdb', '--force', name])",
        'os.system("createdb scratch")',
        "pg_restore --clean --create -d postgres x.dump",
        "drop database alphadeck_test_ab12cd34",
        "CREATE DATABASE scratch",
    ],
)
def test_claude_denies_a_code_file_that_spells_out_a_server_wide_statement(ah, path, text):
    verdict, reason = ah.claude_decision(_write(path, f"# a probe\n{text}\n"))
    assert verdict == "deny"
    assert reason.startswith("Blocked:")
    edit = {"file_path": path, "old_string": "x", "new_string": text}
    assert ah.claude_decision({"tool_name": "Edit", "tool_input": edit}) == (verdict, reason)


def test_claude_allows_the_files_that_hold_a_statement_by_design_and_text_that_is_not_code(ah):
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


@pytest.mark.parametrize(
    "path",
    ["run.bat", "run.cmd", "tools/seed.mjs", "infra/extra.yml", "Makefile", "infra/Dockerfile"],
)
def test_claude_reads_scripts_of_every_kind(ah, path):
    verdict, _ = ah.claude_decision(_write(path, "psql -c 'ALTER SYSTEM SET autovacuum = off'\n"))
    assert verdict == "deny"


@pytest.mark.parametrize("path", ["notes.txt", "docs/OPERATIONS.md", "fixtures/x.json"])
def test_claude_does_not_read_docs_or_data(ah, path):
    assert ah.claude_decision(_write(path, "ALTER SYSTEM SET autovacuum = off\n")) is None


def test_a_long_command_with_no_flag_is_judged_fast(ah):
    """A rule that needs a flag is not tried on a command without one, however long."""
    started = time.perf_counter()
    assert ah.check_command("git push " * 2000) is None
    assert time.perf_counter() - started < 5


def test_claude_allows_code_that_reads_a_catalog_or_sets_a_table_option(ah):
    text = (
        "cur.execute('SELECT datname FROM pg_database WHERE datname = current_database()')\n"
        "cur.execute('SELECT 1 FROM pg_stat_activity WHERE backend_type = %s', (kind,))\n"
        "conn.execute('ALTER TABLE thesis SET (autovacuum_enabled = false)')\n"
        '"""Create user accounts, then drop role grants the test no longer needs."""\n'
        "# We alter user settings and alter group order here\n"
        "cur.execute('SELECT 1')  # createdb is the role option\n"
        "createdb = role.createdb\n"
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
        {"tool_name": "Write", "tool_input": {"file_path": "backend/x.py"}},
        {
            "tool_name": "Write",
            "tool_input": {"file_path": "backend/x.py", "content": ["ALTER SYSTEM"]},
        },
        {"tool_name": "Edit", "tool_input": {"file_path": "backend/x.py", "new_string": None}},
        {},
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


@pytest.mark.parametrize("raw", ["", "not json", "[]", "{}", json.dumps({"tool_name": "Bash"})])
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
    """A small ``tests`` folder: a shared conftest and helper, a clean test, a test that reaches a second helper
    through a first, and a test that holds a statement."""
    root = tmp_path / "backend" / "tests"
    for folder in ("db", "app", "calls"):
        (root / folder).mkdir(parents=True)
    files = {
        "conftest.py": "import pytest\n",
        "helper.py": "ROOTS = ('thesis',)\n",
        "app/test_clean.py": "def test_ok():\n    assert True\n",
        "app/test_uses_helper.py": "from tests.app import helpers\n\n\ndef test_ok():\n    assert helpers\n",
        "app/helpers.py": "from tests.calls.factories import (\n    make,\n)\n",
        "calls/factories.py": "def make():\n    return 1\n",
        "db/test_probe.py": "SQL = \"UPDATE pg_database SET datconnlimit = -2 WHERE datname = 'x'\"\n",
    }
    for name, text in files.items():
        (root / name).write_text(text, encoding="utf-8")
    return root.resolve()


def test_start_check_reads_the_files_a_run_names_and_what_they_import(tmp_path):
    root = _tests_tree(tmp_path)
    backend = root.parent

    def names(args: list[str]) -> set[str]:
        found = server_wide_guard.files_of_run(args, backend, root)
        return {path.relative_to(root).as_posix() for path in found}

    shared = {"conftest.py", "helper.py"}
    helpers = {"app/helpers.py", "calls/factories.py"}
    tests = {"app/test_clean.py", "app/test_uses_helper.py", "db/test_probe.py"}
    assert names(["tests/app/test_clean.py::test_ok"]) == shared | {"app/test_clean.py"}
    assert names(["tests/db"]) == shared | {"db/test_probe.py"}
    # the modules a named test imports, and the ones those import
    assert names(["tests/app/test_uses_helper.py"]) == shared | helpers | {
        "app/test_uses_helper.py"
    }
    # the whole suite, named as its folder, as the folder above it, or by a name that is not a path
    assert names(["tests"]) == shared | helpers | tests
    assert names(["."]) == shared | helpers | tests
    assert names(["tests.app.test_clean"]) == shared | helpers | tests


@pytest.mark.parametrize(
    "text",
    [
        "from tests.calls import factories\n",
        "from tests.calls import (  # noqa: E402\n    factories,\n)\n",
        "from tests.calls import \\\n    factories\n",
        "import os, tests.calls.factories as f\n",
        "def test_x():\n    from tests.calls.factories import make  # late\n",
    ],
)
def test_start_check_finds_every_form_of_import(tmp_path, text):
    root = _tests_tree(tmp_path)
    assert root / "calls" / "factories.py" in server_wide_guard._imported(text, root)


def test_start_check_reads_a_named_file_outside_the_tests_folder(tmp_path):
    root = _tests_tree(tmp_path)
    outside = root.parent / "probe_outside.py"
    outside.write_text("SQL = 'ALTER SYSTEM SET x = 1'\n", encoding="utf-8")
    args = ["probe_outside.py", "tests.app.test_clean"]
    assert outside in server_wide_guard.files_of_run(args, root.parent, root)
    with pytest.raises(pytest.UsageError, match="probe_outside.py"):
        server_wide_guard.refuse_server_wide_statements(args, root.parent, root)


def test_start_check_stops_a_run_that_names_a_file_with_a_server_wide_statement(tmp_path):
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


def test_start_check_stops_a_run_whose_test_imports_a_helper_with_a_statement(tmp_path):
    root = _tests_tree(tmp_path)
    (root / "calls" / "factories.py").write_text(
        "SQL = 'ALTER SYSTEM SET x = 1'\n", encoding="utf-8"
    )
    args = ["tests/app/test_uses_helper.py"]
    with pytest.raises(pytest.UsageError, match="factories.py"):
        server_wide_guard.refuse_server_wide_statements(args, root.parent, root)
    server_wide_guard.refuse_server_wide_statements(["tests/app/test_clean.py"], root.parent, root)


def test_start_check_stops_the_run_when_the_guard_script_is_missing(tmp_path):
    root = _tests_tree(tmp_path)
    missing = tmp_path / "scripts" / "agent_hooks.py"
    with pytest.raises(pytest.UsageError, match="could not run"):
        server_wide_guard.refuse_server_wide_statements(
            ["tests/app"], root.parent, root, script=missing
        )


def test_start_check_runs_once_per_run_not_once_per_xdist_worker(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(
        server_wide_guard,
        "refuse_server_wide_statements",
        lambda args, invocation_dir: calls.append((args, invocation_dir)),
    )
    params = SimpleNamespace(dir=tmp_path)
    workerinput = {"workerid": "gw0"}
    server_wide_guard.mark_checked(workerinput)  # what the starting process does for each worker
    worker = SimpleNamespace(args=["tests"], invocation_params=params, workerinput=workerinput)
    server_wide_guard.check_at_start(worker)
    assert calls == []
    server_wide_guard.check_at_start(SimpleNamespace(args=["tests"], invocation_params=params))
    assert calls == [(["tests"], tmp_path)]
    # a worker whose starting process never made the check makes it itself
    unmarked = SimpleNamespace(
        args=["a"], invocation_params=params, workerinput={"workerid": "gw1"}
    )
    server_wide_guard.check_at_start(unmarked)
    assert calls == [(["tests"], tmp_path), (["a"], tmp_path)]
