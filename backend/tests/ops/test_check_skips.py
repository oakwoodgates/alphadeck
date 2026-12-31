"""``scripts/check_skips.py``: what it flags, what it accepts, and a baseline that only shrinks.

Run in-process on source strings, throwaway trees and this checkout. No database, no network. Scanning a tree
starts git, whether or not the tree is a repository.
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from textwrap import dedent, indent

import pytest

_REPO = Path(__file__).resolve().parents[3]
_SCRIPT = _REPO / "scripts" / "check_skips.py"


@pytest.fixture(scope="module")
def cs():
    spec = importlib.util.spec_from_file_location("check_skips", _SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["check_skips"] = module
    spec.loader.exec_module(module)
    return module


def _loop(before_continue: str) -> str:
    body = indent(dedent(before_continue).strip(), " " * 12)
    return f"def f(rows):\n    for r in rows:\n        if r.bad:\n{body}\n"


def _handler(body: str) -> str:
    block = indent(dedent(body).strip(), " " * 12)
    return (
        f"def f(rows):\n    for r in rows:\n        try:\n            g(r)\n"
        f"        except ValueError as e:\n{block}\n"
    )


def _rules(cs, src: str) -> list[str]:
    return [rule for _, rule, _ in cs.findings(src)]


@pytest.mark.parametrize(
    "body",
    [
        "continue",
        "log.warning('dropped')\ncontinue",  # a log line is not a count
        "print('dropped')\ncontinue",
        "text += 'x'\ncontinue",  # += that is not a count
        "start = end + 1\ncontinue",
        "seen.append(r)\ncontinue",
        "if r.odd:\n    n += 1\ncontinue",  # counted on one branch only
        "continue  # quiet:",  # a marker needs a reason
        "# quiet: a comment on its own line\ncontinue",
        "g('# quiet: in a string')\ncontinue",
    ],
)
def test_uncounted_continue_is_flagged(cs, body):
    assert cs.findings(_loop(body))[0][1:] == ("continue", "f")


@pytest.mark.parametrize(
    "body",
    [
        "n += 1\ncontinue",
        "res.dropped += len(r.items)\ncontinue",
        "n = n + 1\ncontinue",
        "by_kind[k] = by_kind.get(k, 0) + 1\ncontinue",
        "skips.skip(KIND, acc, 'why')\ncontinue",
        "tally.add(skip)\ncontinue",
        "if skips is not None:\n    skips.skip(KIND, acc, 'why')\ncontinue",
        "if report is not None:\n    report.unbound += 1\ncontinue",
        "failed_nets.append(r)\ncontinue",
        "errors[r.id] = 'why'\ncontinue",
        "continue  # quiet: already stored",
        "continue  # noqa: X100  # quiet: already stored",
    ],
)
def test_counted_or_marked_continue_passes(cs, body):
    assert cs.findings(_loop(body)) == []


@pytest.mark.parametrize(
    "body",
    [
        "pass",
        "continue",  # one site, not two
        "return None",
        "log.warning('failed: %s', e)",
        "x = None",
        "if r.fatal:\n    raise\nreturn None",  # raises on one path only
        "if r.odd:\n    continue\nn += 1",  # leaves before the count
        "for x in r:\n    return None\nn += 1",
        "def later():\n    raise ValueError",
    ],
)
def test_swallowing_handler_is_flagged(cs, body):
    assert _rules(cs, _handler(body)) == ["except"]


@pytest.mark.parametrize(
    "body",
    [
        "raise",
        "conn.rollback()\nraise RuntimeError('x') from e",
        "if r.fatal:\n    raise\nelse:\n    n += 1",
        "if r.fatal:\n    raise\nerrors.append(str(e))\ncontinue",
        "for x in r:\n    skips.skip(KIND, x, e)",
        "with lock:\n    n += 1",
        "ops_issue.report('kind', message='x')",
        "note_failure('seam', e)\nreturn {}",
        "self.fault('absorb', e)",
        "sys.exit(1)",
        "pass  # quiet: a cache miss is refetched",
        "x = None  # quiet: absent is None",
        "return g(\n    r,\n)  # quiet: the fallback holds the same rows",
    ],
)
def test_raising_counted_or_marked_handler_passes(cs, body):
    assert _rules(cs, _handler(body)) == []


def test_marker_on_the_except_line_covers_the_handler(cs):
    src = _handler("x = None\nreturn x").replace("as e:", "as e:  # quiet: absent is None")
    assert cs.findings(src) == []


def test_loop_inside_a_handler_owns_its_continue(cs):
    src = _handler("n += 1\nfor x in r:\n    if x:\n        continue\n    g(x)")
    assert _rules(cs, src) == ["continue"]


def _tree(root: Path, name: str, src: str) -> None:
    path = root / "backend" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(src, encoding="utf-8")


def _run(cs, root: Path, *args: str) -> int:
    (root / "scripts").mkdir(exist_ok=True)
    return cs.main(["--root", str(root), *args])


def _baseline(cs, root: Path) -> dict:
    return json.loads((root / cs.BASELINE_NAME).read_text(encoding="utf-8"))


SKIP = _loop("continue")
COUNTED = _loop("n += 1\ncontinue")


def test_new_skip_fails_and_names_both_fixes(cs, tmp_path, capsys):
    _tree(tmp_path, "pkg/old.py", SKIP)
    assert _run(cs, tmp_path, "--write-baseline") == 0
    assert _run(cs, tmp_path) == 0
    _tree(tmp_path, "pkg/new.py", SKIP)
    _tree(tmp_path, "pkg/old.py", SKIP + SKIP.replace("def f", "def g"))
    capsys.readouterr()
    assert _run(cs, tmp_path, "--check") == 1
    out = capsys.readouterr().out
    assert "backend/pkg/new.py: [continue] 1 uncounted, baseline allows 0" in out
    assert "backend/pkg/old.py: [continue] 2 uncounted, baseline allows 1" in out
    assert "backend/pkg/new.py:4 in f" in out
    assert "count it" in out and "# quiet: <" in out


def test_baseline_shrinks(cs, tmp_path, capsys):
    _tree(tmp_path, "a.py", SKIP + SKIP)
    _tree(tmp_path, "b.py", SKIP)
    _run(cs, tmp_path, "--write-baseline")
    _tree(tmp_path, "a.py", SKIP + COUNTED)
    _tree(tmp_path, "b.py", COUNTED)
    capsys.readouterr()
    assert _run(cs, tmp_path) == 0
    assert "--write-baseline" in capsys.readouterr().out
    assert _run(cs, tmp_path, "--write-baseline") == 0
    assert _baseline(cs, tmp_path) == {"backend/a.py": {"continue": 1}}
    _tree(tmp_path, "b.py", SKIP)  # back again: no longer allowed
    assert _run(cs, tmp_path) == 1


def test_baseline_refuses_to_grow(cs, tmp_path):
    _tree(tmp_path, "a.py", SKIP)
    _tree(tmp_path, "b.py", SKIP + SKIP)
    _run(cs, tmp_path, "--write-baseline")
    _tree(tmp_path, "a.py", SKIP + SKIP + _handler("pass"))
    _tree(tmp_path, "b.py", SKIP)
    _tree(tmp_path, "c.py", SKIP)
    assert _run(cs, tmp_path, "--write-baseline") == 1
    # b's drop is kept; a's and c's growth is refused
    assert _baseline(cs, tmp_path) == {
        "backend/a.py": {"continue": 1},
        "backend/b.py": {"continue": 1},
    }


def test_tests_and_migrations_are_out_of_scope(cs, tmp_path):
    _tree(tmp_path, "tests/test_a.py", SKIP)
    _tree(tmp_path, "db/migrations/m.py", SKIP)
    assert cs.scan(tmp_path) == {}


def test_the_repo_is_within_its_baseline(cs):
    assert cs.main(["--check"]) == 0


def test_a_file_git_ignores_is_not_read(tmp_path, cs):
    bad = "for a in b:\n    continue\n"
    for rel in ("backend/build/copy.py", "backend/build/tracked.py", "backend/new.py"):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(bad, encoding="utf-8")
    (tmp_path / ".gitignore").write_text("build/\n", encoding="utf-8")
    assert sorted(cs.scan(tmp_path)) == [
        "backend/build/copy.py",
        "backend/build/tracked.py",
        "backend/new.py",
    ]

    for args in (["init", "-q"], ["add", "-f", "backend/build/tracked.py"]):
        subprocess.run(["git", *args], cwd=tmp_path, check=True)
    assert sorted(cs.scan(tmp_path)) == ["backend/build/tracked.py", "backend/new.py"]
