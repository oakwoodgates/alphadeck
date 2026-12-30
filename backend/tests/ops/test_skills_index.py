"""``scripts/skills_index.py``: the generated skills and roles index, run in-process against a throwaway tree.

No subprocess, no database, no network. The script is loaded from the repo root with importlib, as CI runs it.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[3]
_SCRIPT = _REPO / "scripts" / "skills_index.py"


@pytest.fixture(scope="module")
def si():
    spec = importlib.util.spec_from_file_location("skills_index", _SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["skills_index"] = module
    spec.loader.exec_module(module)
    return module


def _skill(root: Path, name: str, front: str) -> None:
    folder = root / ".claude" / "skills" / name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "SKILL.md").write_text(f"---\n{front}---\n\n# {name}\n", encoding="utf-8")


def _role(root: Path, file: str, front: str) -> None:
    folder = root / ".claude" / "agents"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{file}.md").write_text(f"---\n{front}---\n\nYou are {file}.\n", encoding="utf-8")


def _index(si, root: Path) -> str:
    return (root / ".claude" / "skills" / si.INDEX_NAME).read_text(encoding="utf-8")


def _tree(root: Path) -> Path:
    _skill(root, "beta", "name: beta\ndescription: >-\n  Use when beta\n  runs in two lines.\n")
    _skill(root, "alpha", "name: alpha\ndescription: Use when alpha runs.\n")
    return root


def test_write_then_check_passes(si, tmp_path, capsys):
    root = _tree(tmp_path)
    assert si.main(["--root", str(root), "--write"]) == 0
    assert si.main(["--root", str(root), "--check"]) == 0
    text = (root / ".claude" / "skills" / si.INDEX_NAME).read_text(encoding="utf-8")
    assert text.index("## alpha") < text.index("## beta")  # sorted by name
    assert "Use when beta runs in two lines." in text  # a folded block is one line
    assert ".claude/skills/beta/SKILL.md" in text


def test_missing_index_fails(si, tmp_path):
    assert si.main(["--root", str(_tree(tmp_path)), "--check"]) == 1


def test_crlf_index_passes(si, tmp_path):
    root = _tree(tmp_path)
    si.main(["--root", str(root), "--write"])
    index = root / ".claude" / "skills" / si.INDEX_NAME
    index.write_bytes(index.read_bytes().replace(b"\n", b"\r\n"))  # a Windows checkout
    assert si.main(["--root", str(root), "--check"]) == 0


def test_changed_description_fails_with_a_diff(si, tmp_path, capsys):
    root = _tree(tmp_path)
    si.main(["--root", str(root), "--write"])
    _skill(root, "alpha", "name: alpha\ndescription: Use when alpha changed.\n")
    capsys.readouterr()
    assert si.main(["--root", str(root), "--check"]) == 1
    out = capsys.readouterr().out
    assert "-Use when alpha runs." in out
    assert "+Use when alpha changed." in out


@pytest.mark.parametrize(
    ("front", "missing"),
    [("name: alpha\n", "description"), ("description: Use when alpha runs.\n", "name")],
)
def test_missing_front_matter_key_fails(si, tmp_path, capsys, front, missing):
    root = _tree(tmp_path)
    si.main(["--root", str(root), "--write"])
    _skill(root, "alpha", front)
    capsys.readouterr()
    assert si.main(["--root", str(root), "--check"]) == 1
    assert f"lacks {missing}" in capsys.readouterr().err


def test_folder_without_skill_file_fails(si, tmp_path, capsys):
    root = _tree(tmp_path)
    (root / ".claude" / "skills" / "empty").mkdir()
    assert si.main(["--root", str(root), "--check"]) == 1
    assert "empty has no SKILL.md" in capsys.readouterr().err


def test_roles_follow_the_skills_sorted_by_name(si, tmp_path):
    root = _tree(tmp_path)
    _role(root, "scout", "name: scout\ndescription: Use when scouting.\n")
    _role(root, "clerk", "name: clerk\ndescription: >-\n  Use when filing\n  in two lines.\n")
    assert si.main(["--root", str(root), "--write"]) == 0
    assert si.main(["--root", str(root), "--check"]) == 0
    text = _index(si, root)
    assert text.index("## beta") < text.index("# Roles\n") < text.index("## clerk")
    assert text.index("## clerk") < text.index("## scout")
    assert "## clerk\n\nUse when filing in two lines.\n\n`.claude/agents/clerk.md`\n" in text


@pytest.mark.parametrize("empty_folder", [False, True])
def test_no_role_files_gets_no_roles_part(si, tmp_path, empty_folder):
    root = _tree(tmp_path)
    if empty_folder:
        (root / ".claude" / "agents").mkdir()
    assert si.main(["--root", str(root), "--write"]) == 0
    assert si.main(["--root", str(root), "--check"]) == 0
    assert "# Roles" not in _index(si, root)


def test_new_role_makes_the_index_stale(si, tmp_path, capsys):
    root = _tree(tmp_path)
    si.main(["--root", str(root), "--write"])
    _role(root, "scout", "name: scout\ndescription: Use when scouting.\n")
    capsys.readouterr()
    assert si.main(["--root", str(root), "--check"]) == 1
    assert "+## scout" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("front", "problem"),
    [
        ("name: scout\n", "lacks description"),
        ("description: Use when scouting.\n", "lacks name"),
        ("name: ranger\ndescription: Use when scouting.\n", "does not match the file name `scout`"),
    ],
)
def test_bad_role_front_matter_fails(si, tmp_path, capsys, front, problem):
    root = _tree(tmp_path)
    si.main(["--root", str(root), "--write"])
    _role(root, "scout", front)
    capsys.readouterr()
    assert si.main(["--root", str(root), "--check"]) == 1
    err = capsys.readouterr().err
    assert ".claude/agents/scout.md: " in err
    assert problem in err


def test_the_repo_index_is_current(si):
    assert si.main(["--check"]) == 0
