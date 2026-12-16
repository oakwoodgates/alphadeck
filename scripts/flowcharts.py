#!/usr/bin/env python3
"""Generate and check the Markdown companions of the flowcharts in ``docs/flowcharts/``, and their verified stamps.

Stdlib only: no project imports, no database, no network. Each ``docs/flowcharts/<slug>.html`` holds its chart as
``window.FLOWCHART_DATA = { ... };``, a JavaScript object literal. That block is the one source: the page renders
it, and this script renders the same data as ``<slug>.md``, a short overview for agents. The ``doc`` key holds the
text only the Markdown shows (title, lead, access and settings tables, known limits, acceptance questions, related
links); the page shows only its questions. Never edit a companion by hand: edit the data, then run ``--write``.

Acceptance questions are bare: the model answers live in ``docs/flowcharts/_answers/<slug>.json``, outside the page
and the companion, so the reader who answers from the chart alone never sees them. ``--check`` fails when a sidecar's
questions are not the chart's, in order and word for word.

``--check`` also walks every scenario as the page does (``_assets/flowchart.js`` steps through ``steps`` in order and
lights the ``edges`` listed): each step after the first must be entered by a lit edge from an earlier step, or, when
no lit edge enters it (a side input), must feed the next step through one.

The map (``product-map``) is a chart in the same format with two optional keys: a node's ``chart`` names the chart
that owns its detail (``--check`` fails when no other chart has that slug), and a stage's ``trigger``, ``reads`` and
``writes`` say who starts it and which stores it touches.

The stamp: a chart's ``verified`` key records the day it was last checked against the code and a hash of each
backend file it cites (a node's ``code`` path, a ``codeRows`` module; a cited folder counts only its files that
define a symbol the row names). The hash drops docstrings, comments and whitespace, so a reformat or a comment
edit leaves it alone. ``--write`` renders the state (verified, or code changed since the check) into the ``.md``
and into ``_assets/stamps.js``, which the pages read; ``--check`` fails when either disagrees with the code.

The symbol check reads every module path and symbol a chart names (a node's ``code`` list, a ``codeRows`` entry,
a ``.py`` or ``.sql`` path in backticks anywhere) and looks for it in the tree. Known misses are listed in
``scripts/flowchart_symbol_baseline.json``; a new miss fails, and so does a baseline entry that now resolves.

``python scripts/flowcharts.py --check``           exit 1 when a companion or a stamp state is out of date, the
                                                   symbol check fails, a scenario skips a step or an answer
                                                   sidecar drifts from its chart
``python scripts/flowcharts.py --write``           regenerate every companion and ``_assets/stamps.js``
``python scripts/flowcharts.py --stamp SLUG ...``  record SLUG (or ``all``) as verified against the code today
``python scripts/flowcharts.py --symbols``         list every symbol miss, baseline or not
``python scripts/flowcharts.py --write-baseline``  rewrite the symbol baseline from the current misses
"""

from __future__ import annotations

import argparse
import ast
import datetime
import difflib
import fnmatch
import hashlib
import io
import json
import re
import sys
import tokenize
from pathlib import Path

CHART_DIR = Path("docs") / "flowcharts"
ANSWERS_DIR = CHART_DIR / "_answers"
BASELINE = Path("scripts") / "flowchart_symbol_baseline.json"
STAMPS_JS = CHART_DIR / "_assets" / "stamps.js"
STAMPS_TAG = '<script src="./_assets/stamps.js"></script>'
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


STEP_WORDS = 18  # a step's line in the companion; the page holds the rest
STAGE_WHO = (("trigger", "Starts"), ("reads", "Reads"), ("writes", "Writes"))  # a map stage's optional keys
SENTENCE_END_RE = re.compile(r"(?<=[.!?:])\s+(?=[A-Z`(])")


def first_sentence(text: str, cap: int = STEP_WORDS) -> str:
    """The first sentence of ``text``, cut at ``cap`` words; a stop or a space inside a code span does not count."""
    masked = CODE_SPAN_RE.sub(lambda m: "x" * len(m.group(0)), text)
    match = SENTENCE_END_RE.search(masked)
    end = match.start() if match else len(text)
    words = list(re.finditer(r"\S+", masked[:end]))
    if len(words) > cap:
        return text[: words[cap - 1].end()].rstrip(",;:") + " ..."
    return text[:end]


def stamp_lines(slug: str, state: dict) -> list[str]:
    """The stamp, stated in the first lines of the companion."""
    if state["state"] == "verified":
        return [
            f"> **Verified against code, {state['date']}.** The {state['count']} backend files this chart cites are "
            "unchanged since that check (docstrings, comments and whitespace aside)."
        ]
    if state["state"] == "unstamped":
        return ["> **Not verified.** This chart has no stamp: check it against the code before trusting it."]
    changed = ", ".join(code(f) for f in state["changed"])
    return [
        f"> **Code changed since last check** (verified {state['date']}). Changed since then: {changed}. Re-check "
        f"this chart against the code before trusting it (`docs/flowcharts/README.md`, \"Re-verify a chart\")."
    ]


def render(slug: str, data: dict, state: dict) -> str:
    """The Markdown companion of one chart: a short, complete overview. Every node's full text, the extracted
    fields and the edges stay in the page."""
    doc = data.get("doc") or {}
    meta, overview = data["meta"], data.get("overview", {})
    nodes = {n["id"]: n for n in data["nodes"]}
    missing = sorted(({e["from"] for e in data["edges"]} | {e["to"] for e in data["edges"]}) - set(nodes))
    if missing:
        raise JsLiteralError(f"{slug}: edges name unknown nodes {missing}")
    out = [f"# {doc.get('title') or meta['title']}", ""] + stamp_lines(slug, state) + [""]
    for para in doc.get("lead", []):
        out += [md(para), ""]
    out += [
        md(doc["intro"])
        if doc.get("intro")
        else (
            f"This is the overview. Each step's full detail, the fields extracted and every branch are in the "
            f"interactive chart, [{slug}.html](./{slug}.html) (its inspector, Data Extracted and Decisions tabs). "
            "Generated from that page's data block by `python scripts/flowcharts.py --write`: edit the data, never "
            "this file."
        ),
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
    out += ["", "## Path", ""]
    for stage in data["stages"]:
        sub = f" ({md(stage['sub'])})" if stage.get("sub") else ""
        out.append(f"- **{md(stage['label'])}**{sub}")
        who = [f"{word}: {md(stage[key])}." for key, word in STAGE_WHO if stage.get(key)]
        if who:
            out.append("  - " + " ".join(who))
        for node in (n for n in data["nodes"] if n["stage"] == stage["id"]):
            title = md(node.get("title", ""))
            line = f"  - {code(node['id'])} {title}"
            if node.get("summary"):
                line += f": {md(first_sentence(str(node['summary'])))}"
            if node.get("chart"):
                line += f" Chart: [{node['chart']}](./{node['chart']}.md)."
            out.append(line)
    if data.get("decisionRows"):
        out += ["", "## Decisions and guards", ""]
        out += table(
            ["Decision or guard", "Condition", "Outcome", "Node"],
            [[cell(r["name"]), cell(r["cond"]), cell(r["out"]), code(r.get("node"))] for r in data["decisionRows"]],
        )
    if data.get("scenarios"):
        out += ["", "## Scenarios", ""]
        for i, sc in enumerate(data["scenarios"], start=1):
            out.append(f"{i}. {md(sc['name'])}: {scenario_path(data, sc)}")
    if data.get("codeRows"):
        out += ["", "## Code", ""]
        out += table(
            ["Piece", "Modules", "Symbols", "Node"],
            [
                [cell(r["resp"]), cell(code(r["mod"])), cell(code(r.get("sym"))), code(r.get("node"))]
                for r in data["codeRows"]
            ],
        )
    for section, key in (("Who can do what", "access"), ("Settings", "settings")):
        block = doc.get(key)
        if block:
            out += ["", f"## {section}", ""]
            out += table(block["head"], [[cell(c) for c in row] for row in block["rows"]])
    if doc.get("limits"):
        out += ["", "## Known limits", ""] + [f"- {md(x)}" for x in doc["limits"]]
    if doc.get("questions"):
        out += ["", "## Acceptance questions", ""] + [f"{i}. {md(q)}" for i, q in enumerate(doc["questions"], 1)]
    out += ["", "## Related", ""]
    out += doc.get("related") or [f"- Interactive flowchart: [{slug}.html](./{slug}.html)"]
    return "\n".join(out).rstrip() + "\n"


# --- scenarios and acceptance answers ------------------------------------------------------------------


def scenario_gaps(data: dict) -> list[str]:
    """Each scenario step the page's walk reaches by no lit edge. The page steps through ``steps`` in order and
    lights only the scenario's ``edges``: a step must be entered by one of them from an earlier step, or, when none
    enters it (a side input such as a second trigger or a store read), must feed the next step through one."""
    nodes = {n["id"] for n in data["nodes"]}
    edges = {e["id"]: e for e in data["edges"]}
    out = []
    for sc in data.get("scenarios", []):
        steps = sc["steps"]
        out += [f"scenario {sc['id']}: step {s} is not a node" for s in steps if s not in nodes]
        out += [f"scenario {sc['id']}: edge {x} is not an edge" for x in sc.get("edges", []) if x not in edges]
        lit = [edges[x] for x in sc.get("edges", []) if x in edges]
        for i, step in enumerate(steps[1:], start=1):
            if any(e["to"] == step and e["from"] in steps[:i] for e in lit):
                continue
            nxt = steps[i + 1] if i + 1 < len(steps) else None
            if not any(e["to"] == step for e in lit) and any(e["from"] == step and e["to"] == nxt for e in lit):
                continue
            out.append(
                f"scenario {sc['id']}: step {i + 1} ({step}) is entered by none of its edges from an earlier step"
                + (f" and feeds no next step ({nxt})" if nxt else "")
            )
    return out


def answer_problems(root: Path, loaded: dict[str, dict]) -> list[str]:
    """Each ``_answers/<slug>.json`` that names no chart, or whose questions are not that chart's ``doc.questions``
    in order, or that leaves an answer empty. A chart with no sidecar is valid."""
    out = []
    for slug, data in loaded.items():
        questions = (data.get("doc") or {}).get("questions") or []
        bad = [i for i, q in enumerate(questions, 1) if not isinstance(q, str)]
        out += [f"{slug}: acceptance question {i} is not a string" for i in bad]
    for path in sorted((root / ANSWERS_DIR).glob("*.json")):
        rel = path.relative_to(root).as_posix()
        if path.stem not in loaded:
            out.append(f"{rel}: no chart named {path.stem}")
            continue
        try:
            rows = json.loads(path.read_text(encoding="utf-8"))["questions"]
            if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
                raise TypeError("each question is an object")
        except (ValueError, KeyError, TypeError) as exc:
            out.append(f"{rel}: not a {{'questions': [...]}} file ({exc})")
            continue
        want = (loaded[path.stem].get("doc") or {}).get("questions") or []
        if [r.get("question") for r in rows] != want:
            out.append(f"{rel}: its questions are not the chart's doc.questions, in order and word for word")
        empty = [i for i, r in enumerate(rows, 1) if not str(r.get("answer") or "").strip()]
        out += [f"{rel}: question {i} has no answer" for i in empty]
    return out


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
        found, folder, _ = self.resolve_ref(item, base)
        return found, folder

    def resolve_ref(self, item: str, base: str | None) -> tuple[list[str], str, bool]:
        """``resolve``, and whether ``item`` named a whole folder."""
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
                is_folder = rel in self.dirs and rel not in self.file_set
                folder = rel if rel in self.dirs else rel.rpartition("/")[0]
                return found, folder, is_folder
        return [], "", False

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


# --- the verified stamp --------------------------------------------------------------------------------

VERIFIED_RE = re.compile(r"(?m)^  verified:\s*")


def _python_code(src: str) -> str:
    """``src`` without its docstrings and comments. Positions come from ``ast`` and ``tokenize`` and the text is
    cut from the source, so the result does not depend on the Python version (``ast.dump`` does)."""
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return src
    lines = src.splitlines(keepends=True)
    cuts: list[tuple[int, int, int, int]] = []  # (start line, start col, end line, end col), chars, 1-based lines

    def char_col(line_no: int, byte_col: int) -> int:
        return len(lines[line_no - 1].encode("utf-8")[:byte_col].decode("utf-8", errors="replace"))

    for node in ast.walk(tree):
        if not isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        body = node.body
        if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
            expr = body[0]
            if isinstance(expr.value.value, str) and expr.end_lineno is not None and expr.end_col_offset is not None:
                cuts.append(
                    (
                        expr.lineno,
                        char_col(expr.lineno, expr.col_offset),
                        expr.end_lineno,
                        char_col(expr.end_lineno, expr.end_col_offset),
                    )
                )
    try:
        for tok in tokenize.generate_tokens(io.StringIO(src).readline):
            if tok.type == tokenize.COMMENT:
                cuts.append((tok.start[0], tok.start[1], tok.end[0], tok.end[1]))
    except (tokenize.TokenError, SyntaxError):
        pass
    out = list(lines)
    for start_line, start_col, end_line, end_col in sorted(cuts, reverse=True):
        if start_line == end_line:
            line = out[start_line - 1]
            out[start_line - 1] = line[:start_col] + line[end_col:]
        else:
            out[start_line - 1] = out[start_line - 1][:start_col]
            for i in range(start_line, end_line - 1):
                out[i] = ""
            out[end_line - 1] = out[end_line - 1][end_col:]
    return "".join(out)


def code_hash(rel: str, text: str) -> str:
    """A short hash of one file's code: docstrings, comments and all whitespace dropped."""
    text = _norm(text)
    if rel.endswith(".py"):
        text = _python_code(text)
    elif rel.endswith(".sql"):
        text = re.sub(r"(?s)/\*.*?\*/|--[^\n]*", "", text)
    elif rel.endswith(".sh"):
        text = re.sub(r"(?m)^\s*#[^\n]*", "", text)
    return hashlib.sha256(re.sub(r"\s+", "", text).encode("utf-8")).hexdigest()[:12]


def fingerprint(files: dict[str, str]) -> str:
    """One hash over the cited files and their code hashes."""
    blob = "".join(f"{rel}:{files[rel]}\n" for rel in sorted(files))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def _narrowed(tree: Tree, item: str, base: str | None, symbols: list[str]) -> tuple[list[str], str]:
    """The files ``item`` names; a cited folder counts only its files that define or quote one of ``symbols``."""
    found, folder, is_folder = tree.resolve_ref(item, base)
    if is_folder:
        found = [f for f in found if any(tree.defines([f], s) or tree.quoted([f], s) for s in symbols)]
    return found, folder


def cited_files(tree: Tree, data: dict) -> list[str]:
    """The backend files a chart describes: each node's ``code`` path and each ``codeRows`` module."""
    out: set[str] = set()
    for node in data["nodes"]:
        for ref in node.get("code", []):
            path, _, sym = ref.partition("::")
            found, _ = _narrowed(tree, path, None, [sym] if sym else [])
            out.update(found)
    for row in data.get("codeRows", []):
        symbols = [s for s in _split_items(row.get("sym", "")) if IDENT_RE.fullmatch(s)]
        base = None
        folders = []
        for item in _split_items(row["mod"]):
            found, folder = _narrowed(tree, item, base, symbols)
            out.update(found)
            if folder:
                folders.append(folder)
                base = folder
        for item in _split_items(row.get("sym", "")):
            if PATH_IN_TEXT_RE.fullmatch(item):
                for folder in folders:
                    found, _ = tree.resolve(item, folder)
                    if found:
                        out.update(found)
                        break
    return sorted(f for f in out if f.startswith("backend/"))


def code_files(tree: Tree, data: dict) -> dict[str, str]:
    """Each cited file's code hash."""
    return {rel: code_hash(rel, (tree.root / rel).read_text(encoding="utf-8")) for rel in cited_files(tree, data)}


def stamp_state(data: dict, current: dict[str, str]) -> dict:
    """``verified`` when every cited file hashes as it did at the stamp, ``stale`` (with what changed) when not,
    ``unstamped`` when the chart has no stamp. A stamp whose fingerprint does not match its own file hashes
    counts as stale: it was edited by hand."""
    stamp = data.get("verified")
    if not isinstance(stamp, dict) or not stamp.get("date"):
        return {"state": "unstamped", "date": None, "count": len(current), "changed": []}
    recorded = stamp.get("files") or {}
    changed = sorted(
        {rel for rel in current if recorded.get(rel) != current[rel]} | {rel for rel in recorded if rel not in current}
    )
    if not changed and stamp.get("fingerprint") != fingerprint(recorded):
        changed = ["(the stamp's fingerprint does not match its file hashes)"]
    return {"state": "stale" if changed else "verified", "date": stamp["date"], "count": len(current), "changed": changed}


def stamp_block(date: str, files: dict[str, str]) -> str:
    """The ``verified`` key as it is written into a chart's data block."""
    rows = "".join(f'      "{rel}": "{files[rel]}",\n' for rel in sorted(files))
    return (
        "  verified: {\n"
        f'    date: "{date}",\n'
        f'    fingerprint: "{fingerprint(files)}",\n'
        "    files: {\n"
        f"{rows}"
        "    }\n"
        "  },\n"
    )


def write_stamp(page: Path, date: str, files: dict[str, str]) -> None:
    """Replace (or add, first in the data block) the chart's ``verified`` key."""
    html = _norm(page.read_text(encoding="utf-8"))
    block = stamp_block(date, files)
    match = VERIFIED_RE.search(html)
    if match:
        parser = _JsParser(html, match.end())
        parser.value()
        parser.skip()
        end = parser.pos + 1 if html[parser.pos : parser.pos + 1] == "," else parser.pos
        end = end + 1 if html[end : end + 1] == "\n" else end
        html = html[: match.start()] + block + html[end:]
    else:
        start = DATA_RE.search(html)
        if not start:
            raise JsLiteralError("no window.FLOWCHART_DATA block")
        brace = html.index("{", start.end()) + 1
        newline = html.index("\n", brace) + 1
        html = html[:newline] + block + html[newline:]
    page.write_text(html, encoding="utf-8", newline="\n")


def stamps_js(states: dict[str, dict]) -> str:
    """``_assets/stamps.js``: each chart's state, for the chart pages and the index."""
    payload = {
        slug: {k: state[k] for k in ("state", "date", "count", "changed")} for slug, state in sorted(states.items())
    }
    return (
        "// Generated by `python scripts/flowcharts.py --write` from each chart's `verified` stamp and the code it\n"
        "// cites. Never edit by hand. CI runs `--check`.\n"
        f"window.FLOWCHART_STAMPS = {json.dumps(payload, indent=2)};\n"
    )


# --- the command ---------------------------------------------------------------------------------------


def charts(root: Path) -> list[Path]:
    return sorted(p for p in (root / CHART_DIR).glob("*.html") if p.name not in SKIP_HTML)


def _sync(target: Path, want: str, write: bool, root: Path) -> bool:
    """Write ``target`` (``write``) or compare it; True when it was out of date under ``--check``."""
    have = _norm(target.read_text(encoding="utf-8")) if target.exists() else ""
    if have == want:
        return False
    rel = target.relative_to(root).as_posix()
    if write:
        target.write_text(want, encoding="utf-8", newline="\n")
        print(f"wrote {rel}")
        return False
    print(f"FAIL: {rel} does not match its data and the code; run --write")
    diff = difflib.unified_diff(have.splitlines(), want.splitlines(), "committed", "generated", lineterm="")
    print("\n".join(list(diff)[:40]))
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true", help="fail on a stale companion or stamp state, or a symbol miss")
    mode.add_argument("--write", action="store_true", help="regenerate every companion and the stamp states")
    mode.add_argument("--stamp", nargs="+", metavar="SLUG", help="stamp these charts (or 'all') as verified today")
    mode.add_argument("--symbols", action="store_true", help="list every symbol miss")
    mode.add_argument("--write-baseline", action="store_true", help="rewrite the symbol baseline")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parent.parent)
    args = parser.parse_args(argv)
    root: Path = args.root
    tree = Tree(root)
    pages = {page.stem: page for page in charts(root)}

    if args.stamp:
        slugs = sorted(pages) if args.stamp == ["all"] else args.stamp
        unknown = sorted(set(slugs) - set(pages))
        if unknown:
            print(f"FAIL: no chart named {', '.join(unknown)}")
            return 1
        today = datetime.date.today().isoformat()
        for slug in slugs:
            files = code_files(tree, load_chart(_norm(pages[slug].read_text(encoding="utf-8"))))
            write_stamp(pages[slug], today, files)
            print(f"stamped {slug}: verified {today}, {len(files)} files")
        args.write = True

    failed = False
    loaded: dict[str, dict] = {}
    states: dict[str, dict] = {}
    for slug, page in pages.items():
        try:
            loaded[slug] = load_chart(_norm(page.read_text(encoding="utf-8")))
            states[slug] = stamp_state(loaded[slug], code_files(tree, loaded[slug]))
            want = render(slug, loaded[slug], states[slug])
        except JsLiteralError as exc:
            print(f"FAIL: {page.relative_to(root).as_posix()}: {exc}")
            failed = True
            continue
        if args.write or args.check:
            failed |= _sync(page.with_suffix(".md"), want, args.write, root)
        if args.check and STAMPS_TAG not in page.read_text(encoding="utf-8"):
            failed = True
            print(f"FAIL: {page.relative_to(root).as_posix()} does not load _assets/stamps.js")
    if args.check:
        for slug, data in loaded.items():
            for node in data["nodes"]:
                target = node.get("chart")
                if target is not None and (target not in pages or target == slug):
                    failed = True
                    print(f"FAIL: {slug}: node {node['id']} links to chart {target!r}, which is not another chart here")
        for slug, data in loaded.items():
            for gap in scenario_gaps(data):
                failed = True
                print(f"FAIL: {slug}: {gap}")
        for problem in answer_problems(root, loaded):
            failed = True
            print(f"FAIL: {problem}")
        index = (root / CHART_DIR / "index.html").read_text(encoding="utf-8")
        for slug in pages:
            if f'slug: "{slug}"' not in index or STAMPS_TAG not in index:
                failed = True
                print(f"FAIL: docs/flowcharts/index.html does not list {slug} with its stamp")
    if args.write or args.check:
        failed |= _sync(root / STAMPS_JS, stamps_js(states), args.write, root)
    if args.write:
        for slug, state in states.items():
            if state["state"] != "verified":
                print(f"note: {slug} is {state['state']}: {', '.join(state['changed']) or 'no stamp'}")
        return 1 if failed else 0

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
        print(
            "A scenario gap or an answer sidecar is fixed in the chart's data (docs/flowcharts/README.md). "
            "A code change under a chart: re-check the chart against the code and run --stamp <slug>, or run --write "
            "to show it as 'Code changed since last check' (docs/flowcharts/README.md)."
        )
        return 1
    counts = {name: sum(1 for st in states.values() if st["state"] == name) for name in ("verified", "stale", "unstamped")}
    print(
        f"OK: {len(loaded)} flowchart companions match their data and the code "
        f"({counts['verified']} verified, {counts['stale']} code changed since the check, "
        f"{counts['unstamped']} unstamped); symbol misses within the baseline"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
