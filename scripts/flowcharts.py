#!/usr/bin/env python3
"""Generate and check the Markdown companions of the flowcharts in ``docs/flowcharts/``.

Stdlib only: no project imports, no database, no network. Each ``docs/flowcharts/<slug>.html`` holds its chart as
``window.FLOWCHART_DATA = { ... };``, a JavaScript object literal. That block is the one source: the page renders
it, and this script renders the same data as ``<slug>.md`` for agents and code review. The ``doc`` key holds the
text only the Markdown shows (title, lead, access and settings tables, known limits, related links); the page
ignores it. Never edit a companion by hand: edit the data, then run ``--write``.

The symbol check reads every module path and symbol a chart names (a node's ``code`` list, a ``codeRows`` entry,
a ``.py`` or ``.sql`` path in backticks anywhere) and looks for it in the tree. Known misses are listed in
``scripts/flowchart_symbol_baseline.json``; a new miss fails, and so does a baseline entry that now resolves.

``python scripts/flowcharts.py --check``           exit 1 when a companion is out of date or the symbol check fails
``python scripts/flowcharts.py --write``           regenerate every companion
``python scripts/flowcharts.py --symbols``         list every symbol miss, baseline or not
``python scripts/flowcharts.py --write-baseline``  rewrite the symbol baseline from the current misses
"""

from __future__ import annotations

import argparse
import difflib
import fnmatch
import json
import re
import sys
from pathlib import Path

CHART_DIR = Path("docs") / "flowcharts"
BASELINE = Path("scripts") / "flowchart_symbol_baseline.json"
DATA_RE = re.compile(r"window\.FLOWCHART_DATA\s*=\s*")
SKIP_HTML = frozenset({"index.html"})


def _norm(text: str) -> str:
    """LF line ends, so a Windows checkout and CI agree."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


# --- the JavaScript object literal ---------------------------------------------------------------------


class JsLiteralError(ValueError):
    pass


class _JsParser:
    """A parser for the JSON-like subset the charts use: comments, bare keys, both quote styles, trailing commas."""

    ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "b": "\b", "f": "\f", "v": "\v", "0": "\0"}

    def __init__(self, text: str, pos: int) -> None:
        self.text = text
        self.pos = pos

    def error(self, message: str) -> JsLiteralError:
        line = self.text.count("\n", 0, self.pos) + 1
        return JsLiteralError(f"line {line}: {message}")

    def skip(self) -> None:
        text = self.text
        while self.pos < len(text):
            ch = text[self.pos]
            if ch.isspace():
                self.pos += 1
            elif text.startswith("//", self.pos):
                end = text.find("\n", self.pos)
                self.pos = len(text) if end < 0 else end + 1
            elif text.startswith("/*", self.pos):
                end = text.find("*/", self.pos + 2)
                if end < 0:
                    raise self.error("unterminated comment")
                self.pos = end + 2
            else:
                return

    def value(self) -> object:
        self.skip()
        if self.pos >= len(self.text):
            raise self.error("unexpected end of data")
        ch = self.text[self.pos]
        if ch == "{":
            return self.obj()
        if ch == "[":
            return self.arr()
        if ch in "\"'":
            return self.string()
        match = re.compile(r"-?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?").match(self.text, self.pos)
        if match:
            self.pos = match.end()
            token = match.group(0)
            return float(token) if any(c in token for c in ".eE") else int(token)
        for word, val in (("true", True), ("false", False), ("null", None)):
            if self.text.startswith(word, self.pos):
                self.pos += len(word)
                return val
        raise self.error(f"unexpected {ch!r}")

    def string(self) -> str:
        quote = self.text[self.pos]
        self.pos += 1
        out = []
        while True:
            if self.pos >= len(self.text):
                raise self.error("unterminated string")
            ch = self.text[self.pos]
            self.pos += 1
            if ch == quote:
                return "".join(out)
            if ch == "\n":
                raise self.error("newline in string")
            if ch != "\\":
                out.append(ch)
                continue
            esc = self.text[self.pos]
            self.pos += 1
            if esc == "u":
                out.append(chr(int(self.text[self.pos : self.pos + 4], 16)))
                self.pos += 4
            elif esc == "\n":
                continue
            else:
                out.append(self.ESCAPES.get(esc, esc))

    def key(self) -> str:
        self.skip()
        if self.text[self.pos] in "\"'":
            return self.string()
        match = re.compile(r"[A-Za-z_$][\w$]*").match(self.text, self.pos)
        if not match:
            raise self.error("expected a key")
        self.pos = match.end()
        return match.group(0)

    def obj(self) -> dict[str, object]:
        self.pos += 1
        out: dict[str, object] = {}
        while True:
            self.skip()
            if self.text[self.pos] == "}":
                self.pos += 1
                return out
            key = self.key()
            self.skip()
            if self.text[self.pos] != ":":
                raise self.error(f"expected ':' after {key!r}")
            self.pos += 1
            if key in out:
                raise self.error(f"duplicate key {key!r}")
            out[key] = self.value()
            self.skip()
            if self.text[self.pos] == ",":
                self.pos += 1
            elif self.text[self.pos] != "}":
                raise self.error("expected ',' or '}'")

    def arr(self) -> list[object]:
        self.pos += 1
        out: list[object] = []
        while True:
            self.skip()
            if self.text[self.pos] == "]":
                self.pos += 1
                return out
            out.append(self.value())
            self.skip()
            if self.text[self.pos] == ",":
                self.pos += 1
            elif self.text[self.pos] != "]":
                raise self.error("expected ',' or ']'")


def load_chart(html: str) -> dict:
    """The ``window.FLOWCHART_DATA`` object of one page."""
    match = DATA_RE.search(html)
    if not match:
        raise JsLiteralError("no window.FLOWCHART_DATA block")
    parser = _JsParser(html, match.end())
    data = parser.value()
    parser.skip()
    if not isinstance(data, dict) or html[parser.pos : parser.pos + 1] != ";":
        raise parser.error("expected an object followed by ';'")
    return data


# --- Markdown rendering --------------------------------------------------------------------------------

CODE_SPAN_RE = re.compile(r"(`+)(.+?)\1")


def _prose(text: str) -> str:
    """A tag-like ``<word`` is escaped so it is shown, not eaten; a bare ``(#9)`` names its invariant, so the
    docs checker does not read it as a PR number."""
    text = re.sub(r"<(?=[A-Za-z/!])", "&lt;", text)
    return re.sub(r"\(#(\d+)\)", r"(invariant #\1)", text)


def md(text: object) -> str:
    """Data text as Markdown; code spans pass through unchanged."""
    text = str(text)
    parts = []
    last = 0
    for match in CODE_SPAN_RE.finditer(text):
        parts.append(_prose(text[last : match.start()]))
        parts.append(match.group(0))
        last = match.end()
    parts.append(_prose(text[last:]))
    return "".join(parts)


def cell(text: object) -> str:
    return md(text).replace("|", "\\|") if text not in (None, "") else ""


def code(text: object) -> str:
    """One value in a code span; an empty value stays empty."""
    text = str(text or "")
    if not text:
        return ""
    fence = "``" if "`" in text else "`"
    pad = " " if fence == "``" else ""
    return f"{fence}{pad}{text}{pad}{fence}"


def table(head: list[str], rows: list[list[str]]) -> list[str]:
    out = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    out += ["| " + " | ".join(row) + " |" for row in rows]
    return out


def mermaid_label(text: object) -> str:
    text = str(text or "").replace("`", "")
    for ch, entity in (('"', "#quot;"), ("<", "#lt;"), (">", "#gt;"), ("|", "#124;")):
        text = text.replace(ch, entity)
    return text


SHAPES = {
    "decision": ('{"', '"}'),
    "store": ('[("', '")]'),
    "external": ('[["', '"]]'),
    "trigger": ('(["', '"])'),
    "event": ('(["', '"])'),
    "ui": ('[/"', '"/]'),
    "skip": ('("', '")'),
}


def node_label(node: dict) -> str:
    title, sub = node.get("title", ""), node.get("sub", "")
    return mermaid_label(f"{title}: {sub}" if sub else title)


def mermaid(data: dict) -> list[str]:
    out = ["```mermaid", "flowchart TD"]
    by_stage: dict[str, list[dict]] = {}
    for node in data["nodes"]:
        by_stage.setdefault(node["stage"], []).append(node)
    for stage in data["stages"]:
        out.append(f'    subgraph {stage["id"]}["{mermaid_label(stage["label"])}"]')
        for node in by_stage.get(stage["id"], []):
            left, right = SHAPES.get(node.get("kind", ""), ('["', '"]'))
            out.append(f"        {node['id']}{left}{node_label(node)}{right}")
        out.append("    end")
    out.append("")
    for edge in data["edges"]:
        arrow = "-.->" if edge.get("dashed") else "-->"
        label = f'|"{mermaid_label(edge["label"])}"|' if edge.get("label") else ""
        out.append(f"    {edge['from']} {arrow}{label} {edge['to']}")
    out.append("```")
    return out


def scenario_path(data: dict, scenario: dict) -> str:
    """The scenario's steps, each branching step followed by the label of the branch the scenario takes."""
    edges = {e["id"]: e for e in data["edges"]}
    taken: dict[str, str] = {}
    for edge_id in scenario.get("edges", []):
        edge = edges.get(edge_id)
        if edge and edge.get("label") and edge["to"] in scenario["steps"]:
            taken.setdefault(edge["from"], edge["label"])
    steps = [f"{s} [{taken[s]}]" if s in taken else s for s in scenario["steps"]]
    return code(" -> ".join(steps))


def render(slug: str, data: dict) -> str:
    """The Markdown companion of one chart."""
    doc = data.get("doc") or {}
    meta, overview = data["meta"], data.get("overview", {})
    nodes = {n["id"]: n for n in data["nodes"]}
    out = [f"# {doc.get('title') or meta['title']}", ""]
    for para in doc.get("lead", []):
        out += [md(para), ""]
    out += [
        f"Generated from the data block of [{slug}.html](./{slug}.html) by `python scripts/flowcharts.py "
        "--write`: edit the data, never this file. CI runs `--check`.",
        "",
        "## Overview",
        "",
        md(overview.get("description", "")),
        "",
    ]
    out += [f"- {md(o)}" for o in overview.get("outputs", [])]
    out += [f"- {md(s['label'])}: {md(s['value'])}" for s in data.get("stats", [])]
    if overview.get("invariants"):
        out.append("- Invariants: " + ", ".join(md(i) for i in overview["invariants"]))
    out += ["", "## Code", ""]
    out += table(
        ["Piece", "Modules", "Symbols", "Node"],
        [
            [cell(r["resp"]), cell(code(r["mod"])), cell(code(r.get("sym"))), code(r.get("node"))]
            for r in data.get("codeRows", [])
        ],
    )
    out += ["", "## Flowchart", ""] + mermaid(data)
    out += ["", "## Steps", ""]
    for stage in data["stages"]:
        out += [f"### {md(stage['label'])}", ""]
        if stage.get("sub"):
            out += [f"Stage {code(stage['id'])}: {md(stage['sub'])}", ""]
        for node in (n for n in data["nodes"] if n["stage"] == stage["id"]):
            sub = f" ({md(node['sub'])})" if node.get("sub") else ""
            out.append(f"- {code(node['id'])} {md(node.get('title', ''))}{sub}, {node.get('kind', '')}.")
            if node.get("summary"):
                out.append(f"  {md(node['summary'])}")
            out += [f"  - {md(d)}" for d in node.get("details", [])]
            if node.get("code"):
                out.append("  - Code: " + ", ".join(code(c) for c in node["code"]))
            if node.get("invariants"):
                out.append("  - Invariants: " + ", ".join(md(i) for i in node["invariants"]))
        out.append("")
    out += ["## Data extracted", ""]
    out += table(
        ["Source", "Raw field", doc.get("dataColumn", "Stored column or target"), "Rules and notes", "Node"],
        [
            [
                cell(r["src"]),
                cell(r["raw"]),
                cell(r["col"]),
                cell(("Ignored. " if r.get("ignored") else "") + str(r["note"])),
                code(r.get("node")),
            ]
            for r in data.get("dataRows", [])
        ],
    )
    out += ["", "## Decisions and guards", ""]
    out += table(
        ["Stage", "Decision or guard", "Condition", "Outcome", "Config knob", "Node"],
        [
            [cell(r["stage"]), cell(r["name"]), cell(r["cond"]), cell(r["out"]), cell(r["dial"]), code(r.get("node"))]
            for r in data.get("decisionRows", [])
        ],
    )
    out += ["", "## Trace scenarios", ""]
    for i, sc in enumerate(data.get("scenarios", []), start=1):
        out.append(f"{i}. {md(sc['name'])} ({sc.get('tone', '')}): {md(sc.get('summary', ''))}")
        out.append(f"   Path: {scenario_path(data, sc)}")
    for section, key in (("Who can do what", "access"), ("Settings", "settings")):
        block = doc.get(key)
        if block:
            out += ["", f"## {section}", ""]
            out += table(block["head"], [[cell(c) for c in row] for row in block["rows"]])
    if doc.get("limits"):
        out += ["", "## Known limits", ""] + [f"- {md(x)}" for x in doc["limits"]]
    out += ["", "## Related", ""]
    out += doc.get("related") or [f"- Interactive flowchart: [{slug}.html](./{slug}.html)"]
    missing = sorted(({e["from"] for e in data["edges"]} | {e["to"] for e in data["edges"]}) - set(nodes))
    if missing:
        raise JsLiteralError(f"{slug}: edges name unknown nodes {missing}")
    return "\n".join(out).rstrip() + "\n"


# --- the symbol check ----------------------------------------------------------------------------------

IDENT_RE = re.compile(r"[A-Za-z_][\w]*(?:\.[A-Za-z_][\w]*)*")
PATH_IN_TEXT_RE = re.compile(r"(?<![\w/.-])((?:backend/|frontend/)?(?:[\w.-]+/)*[\w*.-]+\.(?:py|sql|sh|tsx?))\b")


class Tree:
    """The repo's backend and frontend files, read once."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self._text: dict[str, str] = {}
        self.files = sorted(
            p.relative_to(root).as_posix()
            for top in ("backend", "frontend/src")
            for p in (root / top).rglob("*")
            if p.is_file()
            and p.suffix in (".py", ".sql", ".sh", ".ts", ".tsx")
            and not any(part in (".venv", "node_modules", "__pycache__") for part in p.parts)
        )
        self.file_set = set(self.files)
        self.dirs = {str(Path(f).parent.as_posix()) for f in self.files}

    def text(self, rel: str) -> str:
        if rel not in self._text:
            text = (self.root / rel).read_text(encoding="utf-8", errors="replace")
            # a parenthesized import on several lines becomes one line, so the import pattern sees every name
            self._text[rel] = re.sub(r"import\s*\(([^)]*)\)", lambda m: "import " + " ".join(m.group(1).split()), text)
        return self._text[rel]

    def match(self, rel: str) -> list[str]:
        """Files (or a folder) at ``rel``; a ``*`` globs, and a bare migration number matches its file."""
        rel = rel.rstrip("/")
        if rel in self.file_set:
            return [rel]
        if rel in self.dirs:
            return [f for f in self.files if f.startswith(rel + "/")]
        pattern = rel if "*" in rel else (rel + "_*" if re.search(r"/\d{4}$", rel) else None)
        if pattern:
            return [f for f in self.files if fnmatch.fnmatchcase(f, pattern)]
        return []

    def resolve(self, item: str, base: str | None) -> tuple[list[str], str]:
        """``item`` as written in a chart (repo-relative, backend-relative, or relative to the folder of the
        path before it): the files it names, and the folder the next relative item is read against."""
        item = item.strip().rstrip("/")
        if item.startswith(("backend/", "frontend/")):
            candidates = [item]
        else:
            candidates = []
            while base:
                candidates.append(f"{base}/{item}")
                base = base.rpartition("/")[0]
            candidates += [f"backend/{item}", f"backend/db/{item}"]
        for rel in candidates:
            found = self.match(rel)
            if found:
                folder = rel if rel in self.dirs else rel.rpartition("/")[0]
                return found, folder
        return [], ""

    def defines(self, files: list[str], symbol: str) -> bool:
        """Some file defines every dotted part of ``symbol`` (a def, a class, an assignment or an import)."""
        parts = symbol.split(".")
        return all(any(self._defines(f, part) for f in files) for part in parts)

    def _defines(self, rel: str, name: str) -> bool:
        text = self.text(rel)
        if rel.endswith((".sql", ".sh")):
            return re.search(rf"\b{re.escape(name)}\b", text) is not None
        if Path(rel).stem == name:
            return True
        n = re.escape(name)
        pattern = (
            rf"(?m)^\s*(?:async\s+)?def\s+{n}\b|^\s*class\s+{n}\b|^\s*{n}\s*(?::|=)"
            rf"|^\s*(?:export\s+)?(?:default\s+)?(?:function|const|let|class|type|interface)\s+{n}\b"
            rf"|^\s*from\s+\S+\s+import\s+[^\n]*\b{n}\b|^\s*import\s+[^\n]*\b{n}\b"
        )
        return re.search(pattern, text) is not None

    def defined_anywhere(self, symbol: str) -> bool:
        """A Python definition anywhere in the tree, or a table or view a migration creates."""
        if any(self.defines([f], symbol) for f in self.files if f.endswith(".py")):
            return True
        create = re.compile(rf"(?i)\bcreate\s+(?:table|view)\s+(?:if\s+not\s+exists\s+)?{re.escape(symbol)}\b")
        return any(create.search(self.text(f)) for f in self.files if f.endswith(".sql"))

    def quoted(self, files: list[str], name: str) -> bool:
        """``name`` as a string literal in one of ``files``: an enum or kind value."""
        pattern = re.compile(rf"[\"']{re.escape(name)}[\"']")
        return any(pattern.search(self.text(f)) for f in files)


def _split_items(text: str) -> list[str]:
    """Comma or semicolon separated items, with any parenthesized note dropped."""
    depth = 0
    plain = []
    for ch in text:
        depth += ch == "("
        if depth == 0:
            plain.append(ch)
        depth -= ch == ")" and depth > 0
    return [p.strip() for p in re.split(r"[,;]", "".join(plain)) if p.strip()]


def _strings(value: object):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for v in value.values():
            yield from _strings(v)
    elif isinstance(value, list):
        for v in value:
            yield from _strings(v)


def symbol_misses(tree: Tree, data: dict) -> set[str]:
    """Every module path and symbol the chart names that the tree does not hold."""
    misses: set[str] = set()

    for node in data["nodes"]:
        for ref in node.get("code", []):
            path, _, sym = ref.partition("::")
            files, _ = tree.resolve(path, None)
            if not files:
                misses.add(f"module {path}")
            elif sym and not tree.defines(files, sym):
                misses.add(f"symbol {path}::{sym}")
    for row in data.get("codeRows", []):
        files: list[str] = []
        folders: list[str] = []
        base = None
        for item in _split_items(row["mod"]):
            found, folder = tree.resolve(item, base)
            if not found:
                misses.add(f"module {item} (row {row['resp']!r})")
                continue
            files += found
            folders.append(folder)
            base = folder
        if not files:
            continue
        for item in _split_items(row.get("sym", "")):
            if PATH_IN_TEXT_RE.fullmatch(item):
                if not any(tree.resolve(item, folder)[0] for folder in folders):
                    misses.add(f"module {item} (row {row['resp']!r})")
            elif IDENT_RE.fullmatch(item):
                if not (tree.defines(files, item) or tree.quoted(files, item) or tree.defined_anywhere(item)):
                    misses.add(f"symbol {item} (row {row['resp']!r})")
    for text in _strings(data):
        for span in CODE_SPAN_RE.finditer(text):
            for match in PATH_IN_TEXT_RE.finditer(span.group(2)):
                rel = match.group(1)
                if tree.resolve(rel, None)[0]:
                    continue
                suffix = "/" + rel.lstrip("./")
                if not any(f.endswith(suffix) or fnmatch.fnmatchcase(f, "*" + suffix) for f in tree.files):
                    misses.add(f"path {rel}")
    return misses


# --- the command ---------------------------------------------------------------------------------------


def charts(root: Path) -> list[Path]:
    return sorted(p for p in (root / CHART_DIR).glob("*.html") if p.name not in SKIP_HTML)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true", help="fail on a stale companion or a symbol miss")
    mode.add_argument("--write", action="store_true", help="regenerate every companion")
    mode.add_argument("--symbols", action="store_true", help="list every symbol miss")
    mode.add_argument("--write-baseline", action="store_true", help="rewrite the symbol baseline")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parent.parent)
    args = parser.parse_args(argv)
    root: Path = args.root

    failed = False
    loaded: dict[str, dict] = {}
    for page in charts(root):
        slug = page.stem
        try:
            loaded[slug] = load_chart(_norm(page.read_text(encoding="utf-8")))
            want = render(slug, loaded[slug])
        except JsLiteralError as exc:
            print(f"FAIL: {page.relative_to(root).as_posix()}: {exc}")
            failed = True
            continue
        target = page.with_suffix(".md")
        have = _norm(target.read_text(encoding="utf-8")) if target.exists() else ""
        if args.write and have != want:
            target.write_text(want, encoding="utf-8", newline="\n")
            print(f"wrote {target.relative_to(root).as_posix()}")
        elif args.check and have != want:
            failed = True
            print(f"FAIL: {target.relative_to(root).as_posix()} does not match its data; run --write")
            diff = difflib.unified_diff(have.splitlines(), want.splitlines(), "committed", "generated", lineterm="")
            print("\n".join(list(diff)[:40]))
    if args.write:
        return 1 if failed else 0

    tree = Tree(root)
    found = {slug: sorted(symbol_misses(tree, data)) for slug, data in loaded.items()}
    if args.symbols:
        for slug, misses in found.items():
            for miss in misses:
                print(f"{slug}: {miss}")
        print(f"{sum(len(m) for m in found.values())} misses in {len(found)} charts")
        return 1 if failed else 0
    if args.write_baseline:
        payload = {slug: misses for slug, misses in found.items() if misses}
        (root / BASELINE).write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8", newline="\n")
        print(f"wrote {BASELINE.as_posix()}: {sum(len(m) for m in payload.values())} misses")
        return 1 if failed else 0

    path = root / BASELINE
    baseline = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    for slug, misses in found.items():
        known = set(baseline.get(slug, []))
        for miss in sorted(set(misses) - known):
            failed = True
            print(f"FAIL: {slug}: {miss} does not exist in the code")
        for miss in sorted(known - set(misses)):
            failed = True
            print(f"FAIL: {slug}: baseline entry {miss!r} now resolves; run --write-baseline")
    if failed:
        return 1
    print(f"OK: {len(loaded)} flowchart companions match their data; symbol misses within the baseline")
    return 0


if __name__ == "__main__":
    sys.exit(main())
