"""Docstring and comment checks for ``backend/``: short, current, no history.

Three modes:

- default / ``--check``: count findings per file and fail when any file has more than the baseline allows
  (``scripts/docstring_baseline.json``). A file not in the baseline is allowed none.
- ``--write-baseline``: record today's counts. Run it after cleaning files, never to admit new findings.
- ``--same-code <git-ref>``: prove a docstring cleanup changed no code. Every ``.py`` file changed since the
  ref must parse to the same tree once docstrings are dropped (comments are never in the tree).

Rules live in ``backend/AGENTS.md``, "Docstrings and comments".
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"
BASELINE = ROOT / "scripts" / "docstring_baseline.json"
SKIP_DIRS = {".venv", "tests", "__pycache__", "migrations", "node_modules"}

MODULE_WORDS = 80
DEF_WORDS = 60

# history: a calendar date, a PR or issue number, or a measured-result marker.
# "invariant #11" is a stable id (docs/INVARIANTS.md), not an issue number.
HISTORY = re.compile(
    r"\b20\d\d-\d\d-\d\d\b|\bPR ?#?\d+\b|(?<![\w/#])(?<!invariant )(?<!invariants )#\d{2,5}\b|\bMEASURED\b"
)
# plan ids: slice, band, phase and decision labels from old plans (S1, F12, R8-B, W2, D3 (a), Band 03, Slice 1).
PLAN_ID = re.compile(r"\b[SFRWGDB]\d{1,2}(?:-[A-Z])?\b(?!-)|\bBand \d+\b|\bSlice \d+\b|\bPhase \d+\b")

DOC_NODES = (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)


def backend_files() -> list[Path]:
    return sorted(p for p in BACKEND.rglob("*.py") if not SKIP_DIRS.intersection(p.relative_to(BACKEND).parts))


def docstring_expr(node: ast.AST) -> ast.Expr | None:
    body = getattr(node, "body", None)
    if body and isinstance(body[0], ast.Expr):
        value = body[0].value
        if isinstance(value, ast.Constant) and isinstance(value.value, str):
            return body[0]
    return None


def findings(path: Path) -> list[tuple[int, str, str]]:
    """(line, rule, detail) for one file."""
    src = path.read_text(encoding="utf-8")
    try:
        tree = ast.parse(src)
    except SyntaxError as exc:
        return [(exc.lineno or 1, "parse", str(exc))]
    out: list[tuple[int, str, str]] = []
    doc_lines: set[int] = set()
    for node in ast.walk(tree):
        if not isinstance(node, DOC_NODES):
            continue
        expr = docstring_expr(node)
        if expr is None:
            continue
        doc_lines.update(range(expr.lineno, (expr.end_lineno or expr.lineno) + 1))
        text = expr.value.value  # type: ignore[attr-defined]
        words = len(text.split())
        is_module = isinstance(node, ast.Module)
        cap = MODULE_WORDS if is_module else DEF_WORDS
        name = "<module>" if is_module else node.name  # type: ignore[attr-defined]
        if words > cap:
            out.append((expr.lineno, "length", f"{name}: {words} words, cap {cap}"))
        if HISTORY.search(text):
            out.append((expr.lineno, "history", f"{name}: a date, a PR number or a measured result"))
        if PLAN_ID.search(text):
            out.append((expr.lineno, "plan-id", f"{name}: a slice, phase or decision label"))
    for number, line in enumerate(src.splitlines(), 1):
        stripped = line.strip()
        if number in doc_lines or not stripped.startswith("#"):
            continue
        if HISTORY.search(stripped):
            out.append((number, "history", "comment: a date, a PR number or a measured result"))
        if PLAN_ID.search(stripped):
            out.append((number, "plan-id", "comment: a slice, phase or decision label"))
    return out


def counts() -> dict[str, dict[str, int]]:
    result: dict[str, dict[str, int]] = {}
    for path in backend_files():
        tally = Counter(rule for _, rule, _ in findings(path))
        if tally:
            result[path.relative_to(ROOT).as_posix()] = dict(sorted(tally.items()))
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


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--check", action="store_true", help="fail when a file exceeds its baseline (default)")
    group.add_argument("--write-baseline", action="store_true", help="record current counts")
    group.add_argument("--same-code", metavar="REF", help="prove no code changed since REF")
    parser.add_argument("--list", metavar="PATH", help="print every finding under this repo-relative path")
    args = parser.parse_args()

    if args.same_code:
        return same_code(args.same_code)
    if args.list:
        for path in backend_files():
            rel = path.relative_to(ROOT).as_posix()
            if rel.startswith(args.list.replace("\\", "/")):
                for line, rule, detail in findings(path):
                    print(f"{rel}:{line}: [{rule}] {detail}")
        return 0

    now = counts()
    total = Counter()
    for tally in now.values():
        total.update(tally)
    summary = ", ".join(f"{rule} {n}" for rule, n in sorted(total.items())) or "none"
    if args.write_baseline:
        BASELINE.write_text(json.dumps(now, indent=1, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
        print(f"OK: wrote {BASELINE.relative_to(ROOT).as_posix()} ({len(now)} files with findings: {summary})")
        return 0

    base = json.loads(BASELINE.read_text(encoding="utf-8")) if BASELINE.exists() else {}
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
        print("FAIL: shorten the docstring or drop the history; see backend/AGENTS.md, Docstrings and comments")
        return 1
    print("OK: nothing over baseline")
    return 0


if __name__ == "__main__":
    sys.exit(main())
