"""``scripts/agent_hooks.py`` and ``.agents/hooks.json``: Antigravity PreToolUse and Stop hook guards."""

from __future__ import annotations

import importlib.util
import io
import json
import sys
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[3]
_SCRIPT = _REPO / "scripts" / "agent_hooks.py"
_HOOKS_JSON = _REPO / ".agents" / "hooks.json"


@pytest.fixture(scope="module")
def ah():
    spec = importlib.util.spec_from_file_location("agent_hooks", _SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["agent_hooks"] = module
    spec.loader.exec_module(module)
    return module


def test_hooks_json_is_valid_and_points_to_agent_hooks():
    data = json.loads(_HOOKS_JSON.read_text(encoding="utf-8"))
    pre = data["safety-gate"]["PreToolUse"][0]
    assert pre["matcher"] == "run_command"
    assert "../scripts/agent_hooks.py pre-tool-use" in pre["hooks"][0]["command"]
    stop = data["agent-sync-guard"]["Stop"][0]
    assert "../scripts/agent_hooks.py stop" in stop["command"]


@pytest.mark.parametrize(
    "cmd",
    [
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
    ],
)
def test_pre_tool_use_denies_dangerous_commands(ah, cmd):
    res = ah.handle_pre_tool_use(
        {"toolCall": {"name": "run_command", "args": {"CommandLine": cmd}}}
    )
    assert res["decision"] == "deny"
    assert res["reason"].startswith("Blocked:")


@pytest.mark.parametrize(
    "cmd",
    [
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
    ],
)
def test_pre_tool_use_allows_safe_commands_and_heredocs(ah, cmd):
    res = ah.handle_pre_tool_use(
        {"toolCall": {"name": "run_command", "args": {"CommandLine": cmd}}}
    )
    assert res == {"decision": "allow"}


def test_pre_tool_use_ignores_other_tools(ah):
    res = ah.handle_pre_tool_use({"toolCall": {"name": "read_file", "args": {"Path": "AGENTS.md"}}})
    assert res == {"decision": "allow"}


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
    monkeypatch.setattr(sys, "stdin", io.StringIO(payload))
    assert ah.main(["pre-tool-use"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["decision"] == "deny"
