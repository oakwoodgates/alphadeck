"""Skip check for ``backend/``: code that drops something and moves on must count it or say why not.

A site is a ``continue``, or an ``except`` handler some path leaves without raising. It passes when it is
counted or carries a trailing ``# quiet: <reason>``; ``counts()`` defines counted. A log line is not a count.
Not checked: comprehension filters, ``return`` outside a handler, ``contextlib.suppress``, files git ignores.

- default / ``--check``: fail when a file has more sites than ``scripts/skips_baseline.json`` allows (a file
  not in it is allowed none).
- ``--write-baseline``: lower the baseline to today's counts. It never raises one; for a renamed file, rename
  its key by hand. With no baseline file it writes today's counts.
- ``--list PATH``: print every flagged site under a repo-relative path.

The rule: ``backend/AGENTS.md``, "A skip is counted or marked quiet".
"""

from __future__ import annotations

import argparse
import ast
import io
import json
import re
import subprocess
import sys
import tokenize
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKIP_DIRS = {".venv", "tests", "__pycache__", "migrations", "node_modules"}
BASELINE_NAME = "scripts/skips_baseline.json"
SHOW_MAX = 25  # sites printed for a file over its baseline; past this the message points at --list

MARKER = re.compile(r"#\s*quiet:\s*\S")
# a list, set or dict named for what was lost is a count: its length is the number
LOSS_NAME = re.compile(
    r"(?:^|_)(?:skip|skips|skipped|fail|failed|failures?|errs?|errors?|errored|dropped|unread|unreadable|unresolved"
    r"|unparsed|unparseable|missing|refused|rejected)(?:_|$)"
)
TALLY_NAME = re.compile(r"(?:^|_)(?:tally|skips?)$")

# functions that write the failure they are handed to the issue log (backend/llm/issues.py)
REPORTERS = {"note_failure"}

Loop = (ast.For, ast.AsyncFor, ast.While)
Scope = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)
Try = (ast.Try, ast.TryStar) if hasattr(ast, "TryStar") else (ast.Try,)


def _name(node: ast.AST) -> str:
    """The last name of ``x``, ``a.x`` or ``x[k]``; empty for anything else."""
    if isinstance(node, ast.Subscript):
        return _name(node.value)
    if isinstance(node, ast.Attribute):
        return node.attr
    return node.id if isinstance(node, ast.Name) else ""


def _counter(node: ast.AST) -> str:
    """The counter read on the right of ``n = n + 1``, ``d[k] = d[k] + 1`` or ``d[k] = d.get(k, 0) + 1``."""
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "get":
        return _name(node.func.value)
    return _name(node)


def _is_one(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and type(node.value) is int and node.value > 0


def _is_size(node: ast.AST) -> bool:
    return _is_one(node) or (
        isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "len"
    )


def counts(stmt: ast.stmt) -> bool:
    """Does this one statement count a skip?

    A counter bump (``n += 1``, ``n += len(x)``, ``d[k] = d.get(k, 0) + 1``); a report to the skip tally
    (``.skip(...)``, or ``.add`` / ``.extend`` on a name ending in tally or skips); ``ops_issue.report(...)`` or ``note_failure(...)``;
    the nightly's recorders (``.fault(...)``);
    or an entry in a collection named for the loss (``errors.append(...)``, ``failed[k] = ...``).
    """
    if isinstance(stmt, ast.AugAssign):
        return isinstance(stmt.op, ast.Add) and _is_size(stmt.value)
    if isinstance(stmt, ast.Assign):
        value = stmt.value
        if isinstance(value, ast.BinOp) and isinstance(value.op, ast.Add) and _is_one(value.right):
            return any(_name(t) and _name(t) == _counter(value.left) for t in stmt.targets)
        return any(isinstance(t, ast.Subscript) and LOSS_NAME.search(_name(t)) for t in stmt.targets)
    if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call):
        func = stmt.value.func
        if not isinstance(func, ast.Attribute):
            return _name(func) in REPORTERS
        owner = _name(func.value)
        if func.attr == "skip":
            return bool(TALLY_NAME.search(owner) or owner.endswith("reporter"))
        if func.attr == "report":
            return owner == "ops_issue"
        if func.attr == "fault":
            return True
        if func.attr in ("add", "append", "extend"):
            return bool(LOSS_NAME.search(owner) or (func.attr != "append" and TALLY_NAME.search(owner)))
    return False


def _guards_optional(test: ast.expr) -> bool:
    """``if tally is not None`` or ``if tally``: the counter is optional, so its guard is not a lost path."""
    if isinstance(test, ast.Compare):
        none = test.comparators[0]
        if len(test.ops) != 1 or not isinstance(test.ops[0], ast.IsNot):
            return False
        return isinstance(none, ast.Constant) and none.value is None and bool(_name(test.left))
    return isinstance(test, (ast.Name, ast.Attribute))


def _root(node: ast.AST) -> str:
    while isinstance(node, (ast.Attribute, ast.Subscript, ast.Call)):
        node = node.func if isinstance(node, ast.Call) else node.value
    return node.id if isinstance(node, ast.Name) else ""


def _counted_under_guard(stmt: ast.stmt) -> bool:
    if not isinstance(stmt, ast.If) or not _guards_optional(stmt.test):
        return False
    guarded = _root(stmt.test.left if isinstance(stmt.test, ast.Compare) else stmt.test)
    for inner in stmt.body:
        if counts(inner):
            if isinstance(inner, ast.AugAssign):
                target: ast.AST = inner.target
            elif isinstance(inner, ast.Assign):
                target = inner.targets[0]
            else:
                target = inner.value  # type: ignore[attr-defined]
            if guarded and _root(target) == guarded:
                return True
    return False


def _never_returns(stmt: ast.stmt) -> bool:
    if isinstance(stmt, ast.Raise):
        return True
    if not (isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call)):
        return False
    func = stmt.value.func
    return isinstance(func, ast.Attribute) and (_root(func), func.attr) in {
        ("sys", "exit"),
        ("os", "_exit"),
        ("parser", "error"),
    }


class _Module:
    def __init__(self, src: str) -> None:
        self.tree = ast.parse(src)
        self.marked = _marked_lines(src)
        self.found: list[tuple[int, str, str]] = []
        self._visit(self.tree, "<module>")

    def _is_marked(self, first: int, last: int) -> bool:
        return any(n in self.marked for n in range(first, last + 1))

    def _settles(self, stmt: ast.stmt) -> bool:
        """Nothing after ``stmt`` on this path is an uncounted skip."""
        if counts(stmt) or _counted_under_guard(stmt) or _never_returns(stmt):
            return True
        simple = not hasattr(stmt, "body") and not isinstance(stmt, ast.Match)
        return simple and self._is_marked(stmt.lineno, stmt.end_lineno or stmt.lineno)

    def _walk(self, body: list[ast.stmt]) -> tuple[bool, bool]:
        """(some path leaves this block uncounted, its end is reached uncounted)."""
        left = False
        for stmt in body:
            if self._settles(stmt):
                return left, False
            if isinstance(stmt, (ast.Continue, ast.Break, ast.Return)):
                return True, False
            if isinstance(stmt, ast.If):
                branches = [self._walk(stmt.body), self._walk(stmt.orelse)]
                left = left or any(out for out, _ in branches)
                if not any(end for _, end in branches):
                    return left, False
            elif isinstance(stmt, (ast.With, ast.AsyncWith)):
                out, end = self._walk(stmt.body)
                left = left or out
                if not end:
                    return left, False
            elif isinstance(stmt, Loop):
                # a loop that counts each item it drops; its own break and continue stay inside it
                if self._walk(stmt.body) == (False, False):
                    return left, False
                left = left or self._returns_uncounted(stmt)
            elif isinstance(stmt, Try):
                out, end = self._walk([*stmt.body, *stmt.orelse])
                left = left or out
                if not end or self._walk(stmt.finalbody) == (False, False):
                    return left, False  # its own handlers are sites of their own
        return left, True

    def _returns_uncounted(self, loop: ast.stmt) -> bool:
        return any(
            isinstance(n, ast.Return) and not self._is_marked(n.lineno, n.end_lineno or n.lineno)
            for n in ast.walk(loop)
        )

    def _handler(self, node: ast.ExceptHandler, where: str) -> None:
        if self._is_marked(node.lineno, max(node.lineno, node.body[0].lineno - 1)):
            return
        if any(self._walk(node.body)):
            self.found.append((node.lineno, "except", where))

    def _visit(self, node: ast.AST, where: str, in_handler: bool = False) -> None:
        """``in_handler``: a ``continue`` here leaves an enclosing handler, which is the site."""
        for _, value in ast.iter_fields(node):
            block = value if isinstance(value, list) else [value]
            settled = False
            for child in block:
                if not isinstance(child, ast.AST):
                    continue
                if isinstance(child, ast.Continue):
                    if not (in_handler or settled or self._settles(child)):
                        self.found.append((child.lineno, "continue", where))
                    continue
                if isinstance(child, ast.stmt):
                    settled = settled or counts(child) or _counted_under_guard(child)
                if isinstance(child, ast.ExceptHandler):
                    self._handler(child, where)
                    self._visit(child, where, True)
                elif isinstance(child, Scope):
                    name = getattr(child, "name", "<lambda>")
                    self._visit(child, name if where == "<module>" else f"{where}.{name}")
                else:
                    self._visit(child, where, in_handler and not isinstance(child, Loop))


def _marked_lines(src: str) -> set[int]:
    """Lines whose trailing comment is a marker with a reason (a comment on its own line is not one)."""
    if "quiet:" not in src:
        return set()
    return {
        tok.start[0]
        for tok in tokenize.generate_tokens(io.StringIO(src).readline)
        if tok.type == tokenize.COMMENT
        and MARKER.search(tok.string)
        and tok.line[: tok.start[1]].strip()
    }


def findings(src: str) -> list[tuple[int, str, str]]:
    """(line, rule, enclosing function) for one file's source, in line order."""
    return sorted(_Module(src).found)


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


def scan(root: Path) -> dict[str, list[tuple[int, str, str]]]:
    backend = root / "backend"
    paths = {
        path.relative_to(root).as_posix(): path
        for path in sorted(backend.rglob("*.py"))
        if not SKIP_DIRS.intersection(path.relative_to(backend).parts)
    }
    ignored = git_ignored(root, list(paths))
    out = {}
    for rel, path in paths.items():
        if rel in ignored:
            continue  # quiet: a file git ignores is not the repo's source
        sites = findings(path.read_text(encoding="utf-8"))
        if sites:
            out[rel] = sites
    return out


def _tallies(sites: dict[str, list[tuple[int, str, str]]]) -> dict[str, dict[str, int]]:
    return {rel: dict(sorted(Counter(r for _, r, _ in rows).items())) for rel, rows in sites.items()}


def _lowered(now: dict[str, dict[str, int]], base: dict[str, dict[str, int]]) -> dict[str, dict[str, int]]:
    """The baseline cut to today's counts, never above what it already allows."""
    out = {}
    for rel, allowed in base.items():
        kept = {rule: min(n, now.get(rel, {}).get(rule, 0)) for rule, n in allowed.items()}
        kept = {rule: n for rule, n in kept.items() if n}
        if kept:
            out[rel] = kept
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--check", action="store_true", help="fail when a file exceeds its baseline (default)")
    group.add_argument("--write-baseline", action="store_true", help="lower the baseline to current counts")
    group.add_argument("--list", metavar="PATH", help="print every site under this repo-relative path")
    parser.add_argument("--root", type=Path, default=ROOT, help="repo root to read (tests)")
    args = parser.parse_args(argv)

    sites = scan(args.root)
    if args.list:
        for rel, rows in sites.items():
            if rel.startswith(args.list.replace("\\", "/")):
                for line, rule, where in rows:
                    print(f"{rel}:{line}: [{rule}] in {where}")
        return 0

    baseline = args.root / BASELINE_NAME
    now = _tallies(sites)
    exists = baseline.exists()
    base = json.loads(baseline.read_text(encoding="utf-8")) if exists else {}
    if args.write_baseline:
        base = _lowered(now, base) if exists else now
        baseline.write_text(json.dumps(base, indent=1, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
        print(f"wrote {BASELINE_NAME}: {len(base)} files, {sum(sum(t.values()) for t in base.values())} sites")

    over = 0
    for rel, tally in now.items():
        for rule, n in tally.items():
            allowed = base.get(rel, {}).get(rule, 0)
            if n <= allowed:
                continue
            over += 1
            print(f"{rel}: [{rule}] {n} uncounted, baseline allows {allowed}")
            rows = [(line, where) for line, r, where in sites[rel] if r == rule]
            for line, where in rows[:SHOW_MAX]:
                print(f"  {rel}:{line} in {where}")
            if len(rows) > SHOW_MAX:
                print(f"  and {len(rows) - SHOW_MAX} more: python scripts/check_skips.py --list {rel}")
    total = Counter()
    for tally in now.values():
        total.update(tally)
    summary = ", ".join(f"{rule} {n}" for rule, n in sorted(total.items())) or "none"
    print(f"check_skips: {len(now)} files with uncounted skips ({summary}); {over} over baseline")
    if over:
        print(
            "FAIL: this code drops something and tells nobody. Fix a new site one of two ways:\n"
            "  1. count it: report it to the skip tally (backend/skips/) or bump a counter just before it;\n"
            "  2. nothing is lost: end the line with  # quiet: <why nobody needs to know>\n"
            "The baseline only shrinks. The rule: backend/AGENTS.md, A skip is counted or marked quiet."
        )
        return 1
    if _lowered(now, base) != base:
        print("OK, and some counts dropped: python scripts/check_skips.py --write-baseline locks them in")
    else:
        print("OK: nothing over baseline")
    return 0


if __name__ == "__main__":
    sys.exit(main())
