"""``scripts/sync_agents.py``: generated harness adapters and index, run in-process against a throwaway tree.

No subprocess, no database, no network. The script is loaded from the repo root with importlib, as CI runs it.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[3]
_SCRIPT = _REPO / "scripts" / "sync_agents.py"


@pytest.fixture(scope="module")
def sa():
    spec = importlib.util.spec_from_file_location("sync_agents", _SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["sync_agents"] = module
    spec.loader.exec_module(module)
    return module


def _skill(root: Path, name: str, front: str, body: str | None = None) -> None:
    folder = root / ".agents" / "skills" / name
    folder.mkdir(parents=True, exist_ok=True)
    text = f"---\n{front}---\n\n{body or f'# {name}'}\n"
    (folder / "SKILL.md").write_text(text, encoding="utf-8")


def _role(root: Path, file: str, front: str, body: str | None = None) -> None:
    folder = root / ".agents" / "roles"
    folder.mkdir(parents=True, exist_ok=True)
    text = f"---\n{front}---\n\n{body or f'You are {file}.'}\n"
    (folder / f"{file}.md").write_text(text, encoding="utf-8")


def _index(sa, root: Path) -> str:
    return (root / sa.INDEX_PATH).read_text(encoding="utf-8")


def _tree(root: Path) -> Path:
    _skill(root, "beta", "name: beta\ndescription: >-\n  Use when beta\n  runs in two lines.\n")
    _skill(root, "alpha", "name: alpha\ndescription: Use when alpha runs.\n")
    return root


def test_write_then_check_passes_and_mirrors_skills_with_banner(sa, tmp_path):
    root = _tree(tmp_path)
    _skill(
        root,
        "alpha",
        "name: alpha\ndescription: Use when alpha runs.\n",
        "Brief a [scout](../../roles/scout.md).",
    )
    assert sa.main(["--root", str(root), "--write"]) == 0
    assert sa.main(["--root", str(root), "--check"]) == 0
    text = _index(sa, root)
    assert text.index("## alpha") < text.index("## beta")
    assert "Use when beta runs in two lines." in text
    assert ".agents/skills/beta/SKILL.md" in text
    claude_alpha = (root / ".claude" / "skills" / "alpha" / "SKILL.md").read_text(encoding="utf-8")
    assert (
        "<!-- Generated from .agents/skills/alpha/SKILL.md by scripts/sync_agents.py; "
        "do not edit by hand. -->"
    ) in claude_alpha
    assert "[scout](../../agents/scout.md)" in claude_alpha


def test_binary_asset_in_skill_folder_mirrors_without_utf8_crash(sa, tmp_path, capsys):
    root = _tree(tmp_path)
    asset = root / ".agents" / "skills" / "alpha" / "diagram.png"
    payload = b"\x89PNG\r\n\x1a\n\xff\x00\xfe"
    asset.write_bytes(payload)
    assert sa.main(["--root", str(root), "--write"]) == 0
    assert sa.main(["--root", str(root), "--check"]) == 0
    mirrored = root / ".claude" / "skills" / "alpha" / "diagram.png"
    assert mirrored.read_bytes() == payload

    mirrored.write_bytes(b"\x89PNG\x00")
    capsys.readouterr()
    assert sa.main(["--root", str(root), "--check"]) == 1
    assert "DIFF: binary asset .claude/skills/alpha/diagram.png" in capsys.readouterr().out


def test_missing_generated_files_fail(sa, tmp_path):
    assert sa.main(["--root", str(_tree(tmp_path)), "--check"]) == 1


def test_crlf_generated_files_pass(sa, tmp_path):
    root = _tree(tmp_path)
    sa.main(["--root", str(root), "--write"])
    index = root / sa.INDEX_PATH
    index.write_bytes(index.read_bytes().replace(b"\n", b"\r\n"))
    assert sa.main(["--root", str(root), "--check"]) == 0


def test_changed_description_fails_with_a_diff(sa, tmp_path, capsys):
    root = _tree(tmp_path)
    sa.main(["--root", str(root), "--write"])
    _skill(root, "alpha", "name: alpha\ndescription: Use when alpha changed.\n")
    capsys.readouterr()
    assert sa.main(["--root", str(root), "--check"]) == 1
    out = capsys.readouterr().out
    assert "-Use when alpha runs." in out
    assert "+Use when alpha changed." in out


@pytest.mark.parametrize(
    ("front", "missing"),
    [("name: alpha\n", "description"), ("description: Use when alpha runs.\n", "name")],
)
def test_missing_skill_front_matter_key_fails(sa, tmp_path, capsys, front, missing):
    root = _tree(tmp_path)
    sa.main(["--root", str(root), "--write"])
    _skill(root, "alpha", front)
    capsys.readouterr()
    assert sa.main(["--root", str(root), "--check"]) == 1
    assert f"lacks {missing}" in capsys.readouterr().err


def test_folder_without_skill_file_fails(sa, tmp_path, capsys):
    root = _tree(tmp_path)
    (root / ".agents" / "skills" / "empty").mkdir()
    assert sa.main(["--root", str(root), "--check"]) == 1
    assert "empty has no SKILL.md" in capsys.readouterr().err


def test_roles_compile_for_antigravity_claude_and_index(sa, tmp_path):
    root = _tree(tmp_path)
    _role(
        root,
        "reader",
        "name: reader\ndescription: Read only.\ntier: strong\ncapabilities: read\nmcp: none\n",
    )
    _role(
        root,
        "reviewer",
        "name: reviewer\ndescription: Review diffs.\ntier: strong\ncapabilities: read, shell\nmcp: none\n",
    )
    _role(
        root,
        "builder",
        "name: builder\ndescription: Build: scoped work.\ntier: inherit\ncapabilities: read, edit, shell, web, agent\nmcp: none\n",
    )
    _role(
        root,
        "researcher",
        "name: researcher\ndescription: Research rows.\ntier: standard\ncapabilities: read, shell, web\nmcp: read\n",
    )
    assert sa.main(["--root", str(root), "--write"]) == 0
    assert sa.main(["--root", str(root), "--check"]) == 0

    index = _index(sa, root)
    assert index.index("## beta") < index.index("# Roles\n") < index.index("## builder")
    assert "## reader\n\nRead only.\n\n`.agents/roles/reader.md`\n" in index

    agy_reader = (root / ".agents" / "agents" / "reader.md").read_text(encoding="utf-8")
    assert "model: pro\n" in agy_reader
    assert "subagent: true\nmainAgent: false\n" in agy_reader
    assert "tools: [read_file, run_command]\n" in agy_reader

    claude_reader = (root / ".claude" / "agents" / "reader.md").read_text(encoding="utf-8")
    assert "model: opus\ntools: Read, Grep, Glob\n" in claude_reader

    agy_reviewer = (root / ".agents" / "agents" / "reviewer.md").read_text(encoding="utf-8")
    assert "tools: [read_file, run_command, manage_task]\n" in agy_reviewer

    claude_reviewer = (root / ".claude" / "agents" / "reviewer.md").read_text(encoding="utf-8")
    assert (
        "disallowedTools: Agent, Edit, Write, NotebookEdit, "
        "mcp__alphadeck-prod__*, mcp__alphadeck-steward__*\n"
    ) in claude_reviewer

    claude_builder = (root / ".claude" / "agents" / "builder.md").read_text(encoding="utf-8")
    assert "model:" not in claude_builder
    assert "description: >-\n  Build: scoped work.\n" in claude_builder
    assert "disallowedTools: mcp__alphadeck-prod__*, mcp__alphadeck-steward__*\n" in claude_builder

    claude_researcher = (root / ".claude" / "agents" / "researcher.md").read_text(encoding="utf-8")
    assert "model: sonnet\ndisallowedTools: Agent, Edit, Write, NotebookEdit\n" in claude_researcher


@pytest.mark.parametrize("empty_folder", [False, True])
def test_no_role_files_gets_no_roles_part(sa, tmp_path, empty_folder):
    root = _tree(tmp_path)
    if empty_folder:
        (root / ".agents" / "roles").mkdir()
    assert sa.main(["--root", str(root), "--write"]) == 0
    assert sa.main(["--root", str(root), "--check"]) == 0
    assert "# Roles" not in _index(sa, root)


def test_stale_generated_files_stay_until_explicit_prune(sa, tmp_path, capsys):
    root = _tree(tmp_path)
    _role(
        root,
        "scout",
        "name: scout\ndescription: Use when scouting.\ntier: standard\ncapabilities: read\nmcp: none\n",
    )
    assert sa.main(["--root", str(root), "--write"]) == 0
    (root / ".agents" / "roles" / "scout.md").unlink()
    stale_index = root / ".claude" / "skills" / sa.INDEX_NAME
    stale_index.write_text("stale\n", encoding="utf-8")
    capsys.readouterr()

    assert sa.main(["--root", str(root), "--check"]) == 1
    err = capsys.readouterr().err
    assert "STALE: .agents/agents/scout.md" in err
    assert "STALE: .claude/agents/scout.md" in err
    assert f"STALE: .claude/skills/{sa.INDEX_NAME}" in err
    assert "--write --prune" in err

    # Bare --write must never silently delete untracked/stale files in generated folders.
    assert sa.main(["--root", str(root), "--write"]) == 1
    err = capsys.readouterr().err
    assert "WARN: stale file left in place: .agents/agents/scout.md" in err
    assert ".agents/skills/<name>/" in err
    assert ".agents/roles/<name>.md" in err
    assert (root / ".agents" / "agents" / "scout.md").exists()
    assert (root / ".claude" / "agents" / "scout.md").exists()
    assert stale_index.exists()

    # --write --prune removes them and prints every deleted path.
    assert sa.main(["--root", str(root), "--write", "--prune"]) == 0
    out = capsys.readouterr().out
    assert "PRUNED: .agents/agents/scout.md" in out
    assert "PRUNED: .claude/agents/scout.md" in out
    assert f"PRUNED: .claude/skills/{sa.INDEX_NAME}" in out
    assert not (root / ".agents" / "agents" / "scout.md").exists()
    assert not (root / ".claude" / "agents" / "scout.md").exists()
    assert not stale_index.exists()
    assert sa.main(["--root", str(root), "--check"]) == 0


@pytest.mark.parametrize(
    ("front", "problem"),
    [
        ("name: scout\ntier: standard\ncapabilities: read\nmcp: none\n", "lacks description"),
        (
            "description: Use when scouting.\ntier: standard\ncapabilities: read\nmcp: none\n",
            "lacks name",
        ),
        (
            "name: ranger\ndescription: Use when scouting.\ntier: standard\ncapabilities: read\nmcp: none\n",
            "does not match the file name `scout`",
        ),
        (
            "name: scout\ndescription: Use when scouting.\ntier: mega\ncapabilities: read\nmcp: none\n",
            "unknown tier `mega`",
        ),
        (
            "name: scout\ndescription: Use when scouting.\ntier: standard\ncapabilities: shell\nmcp: none\n",
            "invalid capabilities `shell`",
        ),
        (
            "name: scout\ndescription: Use when scouting.\ntier: standard\ncapabilities: read\nmcp: write\n",
            "unknown mcp `write`",
        ),
    ],
)
def test_bad_role_front_matter_fails(sa, tmp_path, capsys, front, problem):
    root = _tree(tmp_path)
    sa.main(["--root", str(root), "--write"])
    _role(root, "scout", front)
    capsys.readouterr()
    assert sa.main(["--root", str(root), "--check"]) == 1
    err = capsys.readouterr().err
    assert ".agents/roles/scout.md: " in err
    assert problem in err


def test_the_repo_adapters_are_current(sa):
    assert sa.main(["--check"]) == 0


def test_check_offers_both_ways_out_of_a_stale_file(sa, tmp_path, capsys):
    root = _tree(tmp_path)
    assert sa.main(["--write", "--root", str(root)]) == 0
    (root / sa.CLAUDE_SKILLS_DIR / "alpha" / "extra.md").write_text("mine\n", encoding="utf-8")
    capsys.readouterr()

    assert sa.main(["--check", "--root", str(root)]) == 1
    fail = capsys.readouterr().err.splitlines()[-1]
    assert ".agents/skills/<name>/" in fail
    assert ".agents/roles/<name>.md" in fail
    assert "--write --prune" in fail


def test_write_names_each_file_it_creates_or_rewrites(sa, tmp_path, capsys):
    root = _tree(tmp_path)
    mirror = (sa.CLAUDE_SKILLS_DIR / "alpha" / "SKILL.md").as_posix()

    assert sa.main(["--write", "--root", str(root)]) == 0
    assert f"CREATED: {mirror}" in capsys.readouterr().out.splitlines()

    assert sa.main(["--write", "--root", str(root)]) == 0
    out = capsys.readouterr().out
    assert "CREATED:" not in out and "UPDATED:" not in out

    (root / mirror).write_text("edited by hand\n", encoding="utf-8")
    assert sa.main(["--write", "--root", str(root)]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert [line for line in lines if not line.startswith("OK:")] == [f"UPDATED: {mirror}"]
