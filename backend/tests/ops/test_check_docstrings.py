"""``scripts/check_docstrings.py``: what each scope flags, what it skips, and the baseline.

Run in-process on source strings and throwaway trees. No subprocess, no database, no network.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[3]
_SCRIPT = _REPO / "scripts" / "check_docstrings.py"


@pytest.fixture(scope="module")
def cd():
    spec = importlib.util.spec_from_file_location("check_docstrings", _SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["check_docstrings"] = module
    spec.loader.exec_module(module)
    return module


def _hits(cd, src: str, rel: str = "backend/a.py") -> list[tuple[int, str]]:
    scope = cd.scope_of(rel)
    assert scope is not None
    return [(line, rule) for line, rule, _ in cd.findings(rel, scope, src)]


def _script(cd, src: str, rel: str = "frontend/src/a.tsx") -> list[str]:
    return [detail for _, _, detail in cd.findings(rel, cd.scope_of(rel), src)]


# --- the rules ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "label",
    ["S1", "F12", "R8-B", "D3 (a)", "T7", "M1", "O5", "Q14", "X5", "I2", "A1", "C3", "E1", "H3"]
    + ["K7", "L1", "N6", "P4", "W5e", "W6-4", "R2b", "Q5", "H1b"]
    + ["Band 03", "Slice 1", "Slice A", "Phase 2", "Phase 1B"],
)
def test_plan_label_is_flagged_once(cd, label):
    assert _hits(cd, f"# the {label} rule\n") == [(1, "plan-id")]


@pytest.mark.parametrize(
    "text",
    [
        "Q1 to Q4 are quarters, and Q1-2025 is one",
        "H1 and H2 are half-years, and H1-2025 is one",
        "V2 is the release",
        "S-1, 8-K, 10-K and 13D/G are forms",
        "Slice the list by Phase",
        "``W5e`` and `T7` are names here",
        "invariant #11, INVARIANT #10, Invariants #3, #10 and #12, INVARIANTS.md #13",
        "&#123; and /path/#123",
    ],
)
def test_ordinary_text_passes(cd, text):
    assert _hits(cd, f"# {text}\n") == []


@pytest.mark.parametrize("text", ["PR 3", "PR #767", "(#442)", "#10 on its own"])
def test_pull_request_reference_is_flagged(cd, text):
    assert _hits(cd, f"# see {text}\n") == [(1, "pr-ref")]


def test_invariant_cite_wraps_a_line(cd):
    assert _hits(cd, '"""Exact names only (invariant\n#11).\n"""\n') == []


def test_backtick_span_wraps_a_line_but_not_a_blank_one(cd):
    assert _hits(cd, '"""A `name\nT7 here` ends.\n"""\n') == []
    assert _hits(cd, '"""A stray ` mark.\n\nThe T7 rule.\n\nAnother ` mark.\n"""\n') == [
        (3, "plan-id")
    ]


# --- what each scope reads ---------------------------------------------------------------------

EVERY_RULE = "T7, PR 3, 2026-01-02, MEASURED"
ALL_RULES = ["date", "measured", "plan-id", "pr-ref"]


@pytest.mark.parametrize(
    ("rel", "rules"),
    [
        ("backend/calls/a.py", ALL_RULES),
        ("backend/tests/calls/test_a.py", ["plan-id", "pr-ref"]),
        ("frontend/src/a.ts", ALL_RULES),
        ("frontend/src/index.css", ALL_RULES),
        ("frontend/src/__tests__/fixtures.ts", ["plan-id", "pr-ref"]),
        ("frontend/src/a.test.tsx", ["plan-id", "pr-ref"]),
        ("frontend/src/test/setup.ts", ["plan-id", "pr-ref"]),
        ("backend/llm/prompts/a.md", ALL_RULES),
        ("backend/agent_tools/prompts/a.md", ALL_RULES),
    ],
)
def test_scope_decides_the_rules(cd, rel, rules):
    src = f"# {EVERY_RULE}\n" if rel.endswith((".py", ".md")) else f"/* {EVERY_RULE} */\n"
    assert sorted(rule for _, rule in _hits(cd, src, rel)) == rules


@pytest.mark.parametrize(
    "rel",
    [
        "backend/db/migrations/0001_a.py",
        "backend/.venv/a.py",
        "backend/llm/README.md",
        "frontend/node_modules/a.js",
        "frontend/src/api/types.gen.ts",
        "scripts/a.py",
    ],
)
def test_paths_the_checker_does_not_read(cd, rel):
    assert cd.scope_of(rel) is None


# --- Python ------------------------------------------------------------------------------------


def test_python_reads_docstrings_and_comments_only(cd):
    src = (
        '"""Module T1."""\n'
        "x = 1  # at the end of a line, T2\n"
        'y = "a string, T3  # not a comment, T4"\n'
        'z = """\n# T5 inside a string\n"""\n'
        "def f():\n"
        '    """First line.\n\n    T6 and T7 on the third.\n    """\n'
    )
    assert _hits(cd, src) == [
        (1, "plan-id"),
        (2, "plan-id"),
        (10, "plan-id"),
        (10, "plan-id"),
    ]


def test_file_that_does_not_parse_is_reported(cd):
    assert _hits(cd, "def f(:\n") == [(1, "parse")]


# --- TypeScript and CSS ------------------------------------------------------------------------


@pytest.mark.parametrize(
    "src",
    [
        'const u = "https://example.com/T7"; // plain\n',
        "const u = '// T7';\n",
        'const u = "a \\" // T7";\n',
        "const u = `https://example.com/T7`;\n",
        "const u = `a ${b ? `// T7` : { c: 1 }.c} // T7`;\n",
        "const r = /\\/\\/ T7/;\n",
        "const r = s.replace(/[/]/ /* plain */, '// T7');\n",
        "const u = `/* T7 */`;\n",
        '<a href="https://example.com/T7">{x}</a>;\n',
    ],
)
def test_slashes_inside_a_string_template_or_regex_are_not_a_comment(cd, src):
    assert _script(cd, src) == []


@pytest.mark.parametrize(
    "src",
    [
        "// T7\n",
        "const u = 'https://example.com'; // T7\n",
        "const u = `${a}` // T7\n",
        "const u = `${{ a: 1 }.a}`; // T7\n",
        "const q = a / b; // T7 / c\n",
        "render(<View a={2} />); // T7\n",
        "<p>don't {/* T7 */}</p>;\n",
        "<p>\n  it's\n</p>; // T7\n",
        "const r = /['\"`]/; // T7\n",
        "/**\n * T7\n */\n",
    ],
)
def test_script_comment_is_read(cd, src):
    assert _script(cd, src) == ["comment: T7"]


def test_script_and_css_lines(cd):
    assert _hits(cd, "const a = `\n\n`;\n/*\n * T7\n */\n", "frontend/src/a.ts") == [(5, "plan-id")]
    css = "a { background: url(//x/T7); }\n/* one\n   T7 */\n"
    assert _hits(cd, css, "frontend/src/a.css") == [(3, "plan-id")]


# --- the baseline ------------------------------------------------------------------------------


def _write(root: Path, rel: str, src: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(src, encoding="utf-8")


def _run(cd, root: Path, *args: str) -> int:
    (root / "scripts").mkdir(exist_ok=True)
    return cd.main(["--root", str(root), *args])


def test_known_finding_is_tolerated_and_a_new_one_fails(cd, tmp_path, capsys):
    _write(tmp_path, "backend/old.py", '"""The T7 rule."""\n')
    assert _run(cd, tmp_path, "--write-baseline") == 0
    assert _run(cd, tmp_path, "--check") == 0
    _write(tmp_path, "backend/old.py", '"""The T7 rule, then T8."""\n')
    _write(tmp_path, "frontend/src/new.ts", "// 2026-01-02\n")
    capsys.readouterr()
    assert _run(cd, tmp_path, "--check") == 1
    out = capsys.readouterr().out
    assert "backend/old.py: [plan-id] 2 findings, baseline allows 1" in out
    assert "frontend/src/new.ts: [date] 1 findings, baseline allows 0" in out
    assert "delete the label" in out and "backticks" in out


def test_cleaned_file_leaves_the_baseline(cd, tmp_path):
    _write(tmp_path, "backend/a.py", "# T7\n")
    _run(cd, tmp_path, "--write-baseline")
    _write(tmp_path, "backend/a.py", "# the rule\n")
    assert _run(cd, tmp_path) == 0
    assert _run(cd, tmp_path, "--write-baseline") == 0
    assert json.loads((tmp_path / cd.BASELINE_NAME).read_text(encoding="utf-8")) == {}
    _write(tmp_path, "backend/a.py", "# T7\n")
    assert _run(cd, tmp_path) == 1


def test_list_names_the_line_and_the_match(cd, tmp_path, capsys):
    _write(tmp_path, "backend/a.py", "x = 1\n# W6-4\n")
    assert _run(cd, tmp_path, "--list", "backend/") == 0
    assert capsys.readouterr().out == "backend/a.py:2: [plan-id] comment: W6-4\n"
