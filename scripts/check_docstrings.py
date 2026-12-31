"""Check the prose in code for history: plan labels, pull-request references and dates.

It reads docstrings and comments in ``backend/`` and its tests, comments in ``frontend/`` (TypeScript,
JavaScript and CSS), and the whole text of the two prompt folders. ``RULES_BY_SCOPE`` says which rules each
scope gets. Text inside backticks is a name and is skipped. Applied migrations, the generated
``types.gen.ts`` and files git ignores are not read.

Three modes:

- default / ``--check``: count every match per file and fail when any file has more than the baseline allows
  (``scripts/docstring_baseline.json``). A file not in the baseline is allowed none.
- ``--write-baseline``: record today's counts, after cleaning a file or when a file moved or was split. It
  refuses when any rule's total across the repo rises, so it admits a move and not a new finding. With no
  baseline file it writes today's counts: delete the file first only when a rule itself gets wider.
- ``--same-code <git-ref>``: prove a docstring cleanup changed no code, for Python only. Every ``.py`` file
  changed since the ref must parse to the same tree once docstrings are dropped (comments are never in the
  tree).

Known limit: a ``//`` anywhere in the on-screen text of a TSX file is read as the start of a comment.

Rules: ``backend/AGENTS.md``, "Docstrings and comments are current", and ``docs/DOCS_STANDARD.md``, "Writing".
"""

from __future__ import annotations

import argparse
import ast
import io
import json
import os
import re
import subprocess
import sys
import tokenize
from bisect import bisect_right
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BASELINE_NAME = "scripts/docstring_baseline.json"
SKIP_DIRS = {".venv", "__pycache__", "migrations", "node_modules", "dist"}
GENERATED = {"frontend/src/api/types.gen.ts"}
SCRIPT_SUFFIXES = {".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"}
PROMPT_DIRS = ("backend/llm/prompts/", "backend/agent_tools/prompts/")

# Between the words of a name: a hyphen, spaces, or a line end inside a docstring or a block comment.
_GAP = r"(?:-|[ \t]*\n[ \t*]*|[ \t]+)"
# A letter and a number (S1, W5e). Every letter that plan labels here have used is in. V is out because V2 is
# the release; J, U, Y and Z are out because no label uses them. Q1 to Q4, H1 and H2 are fiscal periods.
_LABEL = r"(?!Q[1-4]\b|H[12]\b)[ABCDEFGHIKLMNOPQRSTWX]\d{1,2}[a-z]?\b"
# What follows a hyphen belongs to the label (R8-B, W6-3b), unless it is a label of its own (S1-S4).
_SUFFIX = rf"(?:-(?!{_LABEL})\w+)*"
_SLICE_OR_BAND = rf"(?:Band{_GAP}\d+|Slice{_GAP}(?:\d+[a-z]?|[A-Z]))\b"
_PHASE = rf"Phase{_GAP}\d+[A-Za-z]?\b"
PLAN_ID = re.compile(rf"\b(?:{_LABEL}|{_SLICE_OR_BAND}|{_PHASE}){_SUFFIX}")

RULES = {
    "plan-id": PLAN_ID,
    "pr-ref": re.compile(
        rf"\bPRs?{_GAP}?#?\d+[a-z]?\b|\bPR-[A-Z]\b|\b(?i:pull{_GAP}requests?){_GAP}#?\d+\b"
        r"|(?<![\w/#&])#\d{2,5}\b"
    ),
    "date": re.compile(r"\b20\d\d-\d\d-\d\d\b"),
    "measured": re.compile(r"\bMEASURED\b"),
}
# Test text is full of fixture dates, so a date there is not history.
TEST_RULES = {rule: RULES[rule] for rule in ("plan-id", "pr-ref")}
# In a prompt "Phase 2" is a trial phase, and backticks would change what the model reads.
PROMPT_RULES = RULES | {"plan-id": re.compile(rf"\b(?:{_LABEL}|{_SLICE_OR_BAND}){_SUFFIX}")}
RULES_BY_SCOPE = {
    "backend code": RULES,
    "backend tests": TEST_RULES,
    "frontend code": RULES,
    "frontend tests": TEST_RULES,
    "prompts": PROMPT_RULES,
}

# A span may wrap a line but not cross a blank one, so a stray backtick cannot hide the rest of a docstring.
CODE_SPAN = re.compile(r"(?<!`)(`+)(?!`)(?:(?!\n[ \t*]*\n).)+?(?<!`)\1(?!`)", re.S)
# "invariant #11" is a stable id (docs/INVARIANTS.md), not a pull request.
INVARIANT_CITE = re.compile(
    r"\binvariants?(?:\.md)?[\s*(]+#\d{1,2}\b"
    r"(?:[\s*]*(?:,[\s*]*(?:and|or)?|/|&|and|or|to)[\s*]*#\d{1,2}\b)*",
    re.I,
)

DOC_NODES = (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)


def scope_of(rel: str) -> str | None:
    """The scope of a repo-relative path, or None when the checker does not read it."""
    parts = rel.split("/")
    suffix = Path(rel).suffix
    if SKIP_DIRS.intersection(parts) or rel in GENERATED:
        return None
    if rel.startswith(PROMPT_DIRS) and suffix == ".md":
        return "prompts"
    if parts[0] == "backend" and suffix == ".py":
        return "backend tests" if "tests" in parts else "backend code"
    if parts[0] == "frontend" and (suffix in SCRIPT_SUFFIXES or suffix == ".css"):
        is_test = ".test." in parts[-1] or "__tests__" in parts or rel.startswith("frontend/src/test/")
        return "frontend tests" if is_test else "frontend code"
    return None


def git_ignored(root: Path, rels: list[str]) -> set[str]:
    """The paths among ``rels`` that git ignores.

    A tracked file is never one, whatever pattern it matches. Empty outside a git repository or without git,
    so every file is then read.
    """
    try:
        run = subprocess.run(
            ["git", "check-ignore", "-z", "--stdin"],
            cwd=root,
            input="".join(f"{rel}\0" for rel in rels).encode("utf-8"),
            capture_output=True,
        )
    except OSError:
        return set()
    return set(run.stdout.decode("utf-8").split("\0")) - {""}


def covered_files(root: Path) -> list[tuple[str, str]]:
    """(repo-relative path, scope) for every file the checker reads."""
    found = []
    for top in ("backend", "frontend"):
        for folder, dirs, names in os.walk(root / top):
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
            for name in names:
                rel = (Path(folder) / name).relative_to(root).as_posix()
                scope = scope_of(rel)
                if scope:
                    found.append((rel, scope))
    ignored = git_ignored(root, [rel for rel, _ in found])
    return sorted(item for item in found if item[0] not in ignored)


def docstring_expr(node: ast.AST) -> ast.Expr | None:
    body = getattr(node, "body", None)
    if body and isinstance(body[0], ast.Expr):
        value = body[0].value
        if isinstance(value, ast.Constant) and isinstance(value.value, str):
            return body[0]
    return None


def python_prose(src: str) -> list[tuple[int, str, str]]:
    """(line, name, text) for each docstring and each comment, a comment at the end of a code line included."""
    out = []
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, DOC_NODES):
            expr = docstring_expr(node)
            if expr is not None:
                name = "<module>" if isinstance(node, ast.Module) else node.name
                out.append((expr.lineno, name, expr.value.value))  # type: ignore[attr-defined]
    for token in tokenize.generate_tokens(io.StringIO(src).readline):
        if token.type == tokenize.COMMENT:
            out.append((token.start[0], "comment", token.string))
    return out


COMMENT = re.compile(r"//[^\n]*|/\*.*?(?:\*/|\Z)", re.S)
BLOCK_COMMENT = re.compile(r"/\*.*?(?:\*/|\Z)", re.S)
STRING = re.compile(r""""(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'""", re.S)
TEMPLATE_PART = re.compile(r"(?:\\.|\$(?!\{)|[^`\\$])*(`|\$\{|\Z)", re.S)
REGEX = re.compile(r"/(?!>)(?:\\.|\[(?:\\.|[^\]\\\n])*\]|[^/\\\n\[])+/[a-z]*")
WORD = re.compile(r"[\w$]+")
# A slash after one of these starts a regular expression; after anything else it divides or closes a tag.
BEFORE_REGEX = {"", "(", ",", "=", "=>", ":", "[", "!", "&", "|", "?", "{", ";", "+", "-", "*", "%", "~", "^"}
BEFORE_REGEX |= {"return", "typeof", "case", "in", "of", "void", "delete", "throw", "new", "else", "do"}


def script_comments(src: str) -> list[tuple[int, str]]:
    """(offset, text) for each TypeScript or JavaScript comment.

    A scanner, not a parser: it steps over strings, templates and regular expressions so that a ``//`` inside
    one is not read as a comment. An unclosed quote is on-screen text (an apostrophe) and is stepped over alone.
    """
    out = []
    braces: list[int] = []  # one count of open braces for each template expression the scanner is inside
    prev = ""
    i = 0
    while i < len(src):
        char = src[i]
        if char.isspace():
            i += 1
            continue
        if char == "/" and (comment := COMMENT.match(src, i)):
            out.append((i, comment.group()))
            i = comment.end()
            continue
        if char in "\"'" and (string := STRING.match(src, i)):
            prev, i = "string", string.end()
            continue
        if char == "`" or (char == "}" and braces and braces[-1] == 0):
            if char == "}":
                braces.pop()
            part = TEMPLATE_PART.match(src, i + 1)
            assert part is not None  # the pattern matches the empty string at the end of the file
            if part.group(1) == "${":
                braces.append(0)
                prev = "{"
            else:
                prev = "string"
            i = part.end()
            continue
        if char == "/" and prev in BEFORE_REGEX and (regex := REGEX.match(src, i)):
            prev, i = "string", regex.end()
            continue
        if word := WORD.match(src, i):
            prev, i = word.group(), word.end()
            continue
        if braces and char in "{}":
            braces[-1] += 1 if char == "{" else -1
        prev = "=>" if char == ">" and prev == "=" else char
        i += 1
    return out


def prose(rel: str, scope: str, src: str) -> list[tuple[int, str, str]]:
    """(line, name, text) for each piece of prose in one file."""
    if scope == "prompts":
        return [(1, "prompt", src)]
    if rel.endswith(".py"):
        return python_prose(src)
    if rel.endswith(".css"):
        comments = [(m.start(), m.group()) for m in BLOCK_COMMENT.finditer(src)]
    else:
        comments = script_comments(src)
    newlines = [i for i, char in enumerate(src) if char == "\n"]
    return [(bisect_right(newlines, offset) + 1, "comment", text) for offset, text in comments]


def _blank(match: re.Match[str]) -> str:
    return re.sub(r"[^\n]", " ", match.group())


def findings(rel: str, scope: str, src: str) -> list[tuple[int, str, str]]:
    """(line, rule, detail) for every match in one file."""
    try:
        pieces = prose(rel, scope, src)
    except (SyntaxError, tokenize.TokenError) as exc:
        return [(getattr(exc, "lineno", None) or 1, "parse", str(exc))]
    out = []
    for line, name, text in pieces:
        masked = INVARIANT_CITE.sub(_blank, CODE_SPAN.sub(_blank, text))
        for rule, pattern in RULES_BY_SCOPE[scope].items():
            for match in pattern.finditer(masked):
                shown = re.sub(r"\s*\n[\s*]*", " ", match.group())
                out.append((line + masked.count("\n", 0, match.start()), rule, f"{name}: {shown}"))
    return sorted(out)


def scan(root: Path) -> dict[str, list[tuple[int, str, str]]]:
    """Findings by repo-relative path, for the files that have any."""
    result = {}
    for rel, scope in covered_files(root):
        found = findings(rel, scope, (root / rel).read_text(encoding="utf-8"))
        if found:
            result[rel] = found
    return result


def strip_docstrings(tree: ast.AST) -> ast.AST:
    for node in ast.walk(tree):
        if isinstance(node, DOC_NODES) and docstring_expr(node) is not None:
            node.body = node.body[1:] or [ast.Pass()]  # type: ignore[attr-defined]
    return tree


def code_shape(src: str) -> str:
    return ast.dump(strip_docstrings(ast.parse(src)), include_attributes=False)


def same_code(ref: str) -> int:
    names = subprocess.run(
        ["git", "diff", "--name-only", "--diff-filter=AM", ref, "--", "*.py"],
        cwd=ROOT, capture_output=True, text=True, check=True,
    ).stdout.split()
    changed = 0
    for name in names:
        new = (ROOT / name).read_text(encoding="utf-8")
        old_run = subprocess.run(["git", "show", f"{ref}:{name}"], cwd=ROOT, capture_output=True)
        if old_run.returncode != 0:
            print(f"{name}: new file, not a docstring-only change")
            changed += 1
            continue
        if code_shape(old_run.stdout.decode("utf-8")) != code_shape(new):
            print(f"{name}: CODE CHANGED")
            changed += 1
    print(f"same-code vs {ref}: {len(names)} python files changed, {changed} with a code change")
    return 1 if changed else 0


def _totals(tallies: dict[str, dict[str, int]]) -> Counter[str]:
    total: Counter[str] = Counter()
    for tally in tallies.values():
        total.update(tally)
    return total


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--check", action="store_true", help="fail when a file exceeds its baseline (default)")
    group.add_argument("--write-baseline", action="store_true", help="record current counts; refuses a rise")
    group.add_argument("--same-code", metavar="REF", help="prove no Python code changed since REF")
    parser.add_argument("--list", metavar="PATH", help="print every finding under this repo-relative path")
    parser.add_argument("--root", type=Path, default=ROOT, help="repo root to read (tests)")
    args = parser.parse_args(argv)

    if args.same_code:
        return same_code(args.same_code)
    found = scan(args.root)
    if args.list:
        for rel, items in found.items():
            if rel.startswith(args.list.replace("\\", "/")):
                for line, rule, detail in items:
                    print(f"{rel}:{line}: [{rule}] {detail}")
        return 0

    now = {rel: dict(sorted(Counter(rule for _, rule, _ in items).items())) for rel, items in found.items()}
    total = _totals(now)
    summary = ", ".join(f"{rule} {n}" for rule, n in sorted(total.items())) or "none"
    baseline = args.root / BASELINE_NAME
    base = json.loads(baseline.read_text(encoding="utf-8")) if baseline.exists() else {}
    if args.write_baseline:
        before = _totals(base)
        risen = [rule for rule in total if total[rule] > before[rule]] if baseline.exists() else []
        if risen:
            for rule in risen:
                print(f"[{rule}] {total[rule]} findings in the repo, baseline holds {before[rule]}")
            print("FAIL: baseline not written: it admits a moved file, not a new finding. --check names the files.")
            return 1
        baseline.write_text(json.dumps(now, indent=1, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
        print(f"OK: wrote {BASELINE_NAME} ({len(now)} files with findings: {summary})")
        return 0

    worse = []
    for rel, tally in now.items():
        allowed = base.get(rel, {})
        for rule, n in tally.items():
            if n > allowed.get(rule, 0):
                worse.append(f"{rel}: [{rule}] {n} findings, baseline allows {allowed.get(rule, 0)}")
    for line in worse:
        print(line)
    print(f"check_docstrings: {len(now)} files with findings ({summary}); {len(worse)} over baseline")
    if worse:
        print(
            "FAIL: this prose carries history. --list <path> prints each finding with its line.\n"
            "  1. delete the plan label, PR number, date or MEASURED;\n"
            "  2. a real name that only looks like one goes in backticks;\n"
            "  3. an invariant is cited as: invariant #11;\n"
            "  4. a moved or split file with no new finding: run --write-baseline.\n"
            "The rule: docs/DOCS_STANDARD.md, Writing."
        )
        return 1
    print("OK: nothing over baseline")
    return 0


if __name__ == "__main__":
    sys.exit(main())
