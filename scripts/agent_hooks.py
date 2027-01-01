#!/usr/bin/env python3
"""The command guard for agent harnesses: Antigravity (``.agents/hooks.json``) and Claude Code
(``.claude/settings.json``).

Stdlib only: no project imports, no database, no network. It reads a JSON payload on ``stdin`` and judges text:
a shell command line, or the text an edit tool is about to write. It cannot see SQL a program sends when it
runs, so the rules in ``AGENTS.md`` bind where it is blind.

- ``pre-tool-use`` (Antigravity): refuses a ``run_command`` that breaks a rule. Prints a protojson-compatible
  result and always exits 0, so Antigravity honors the explicit decision instead of failing open on a process
  error.
- ``claude-pre-tool-use`` (Claude Code): refuses a shell command or a file write that breaks a rule, and hands a
  command some skill runs on the operator's go to the operator's permission prompt. It prints nothing when it has
  no objection and never approves a call, so the harness's own permission flow still decides. A payload it
  cannot read exits 2, which blocks the call.
- ``stop`` (Antigravity): when ``.agents/skills/`` or ``.agents/roles/`` has uncommitted edits, runs
  ``scripts/sync_agents.py --check`` once and asks the agent to regenerate adapters if drifted.

``check_text`` and ``text_exempt`` are also what the test suite reads its own files with before it opens a
connection (``backend/tests/server_wide_guard.py``).
"""

from __future__ import annotations

import argparse
import io
import json
import re
import subprocess
import sys
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import NamedTuple


class Rule(NamedTuple):
    """One refusal. ``ask`` is set for a command some skill runs on the operator's go: Claude Code puts that
    text to the operator as a permission prompt, and Antigravity, which has no prompt, refuses with ``reason``.
    ``needs`` are words every match of ``pattern`` contains, so ``check_text`` searches a file only when it holds
    them all: in lower case for a pattern that ignores case, as written for one that does not.
    """

    pattern: re.Pattern[str]
    reason: str
    ask: str | None = None
    needs: tuple[str, ...] = ()


_HEREDOC_PATTERNS = (
    # PowerShell single- and double-quoted here-strings (@' ... '@, @" ... "@)
    re.compile(r"@'\r?\n.*?\r?\n'@", re.DOTALL),
    re.compile(r'@"\r?\n.*?\r?\n"@', re.DOTALL),
    # POSIX heredocs (<<'TAG' ... TAG, <<"TAG" ... TAG, <<TAG ... TAG)
    re.compile(
        r"<<-?\s*(['\"]?)(?P<tag>[A-Za-z_][A-Za-z0-9_]*)\1[^\n]*\r?\n.*?\r?\n(?P=tag)\b", re.DOTALL
    ),
)

# A heredoc that feeds one of these is message text: `git commit`, `git tag`, `git merge`, `git notes` or `gh`,
# named where a command starts. Every other heredoc is code or SQL on its way to an interpreter or a file.
_MESSAGE_SINK = re.compile(
    r"(?:^|[;&|(])\s*(?:[A-Za-z_]\w*=\S*\s+)*(?:git\b[^;&|]*\b(?:commit|tag|merge|notes)\b|gh\b)",
    re.IGNORECASE,
)
# A line that ends with one of these runs on into the next (POSIX shells, PowerShell).
_CONTINUED = ("\\", "`")

_SEARCH_PREFIX = re.compile(
    r"^\s*(?:git\s+(?:-C\s+\S+\s+)?grep|rg|grep|Select-String)\b", re.IGNORECASE
)

_ASK = " Approve only when a skill you are running calls for this exact command."
_SHARED = (
    "; the Postgres server is shared with prod, so ask the operator first (AGENTS.md safety rule)."
)
_ROLE_REASON = "Blocked: a role statement changes a login every database shares" + _SHARED

# Statements that reach past one test database: the server's catalogs, settings, logins and other sessions.
# Refused on a command line and in the text of a code file, in both harnesses.
_SERVER_WIDE_RULES: tuple[Rule, ...] = (
    Rule(
        re.compile(
            r"\b(?:update|delete\s+from|insert\s+into|truncate(?:\s+table)?)\s+(?:only\s+)?"
            r"(?:pg_catalog\s*\.\s*)?pg_(?!dump|restore|ctl|isready|basebackup|upgrade|hba|ident)[a-z]\w*",
            re.IGNORECASE,
        ),
        "Blocked: a write to a system catalog" + _SHARED,
        needs=("pg_",),
    ),
    Rule(
        re.compile(r"\balter\s+system\b", re.IGNORECASE),
        "Blocked: `ALTER SYSTEM` changes the whole server's settings" + _SHARED,
        needs=("alter", "system"),
    ),
    Rule(
        re.compile(r"\bpg_reload_conf\s*\(", re.IGNORECASE),
        "Blocked: `pg_reload_conf()` reloads the whole server's settings" + _SHARED,
        needs=("pg_reload_conf",),
    ),
    Rule(
        re.compile(r"\balter\s+database\b", re.IGNORECASE),
        "Blocked: `ALTER DATABASE` changes a database's settings, limits or owner on the server"
        + _SHARED,
        needs=("alter", "database"),
    ),
    Rule(
        re.compile(r"\bpg_(?:terminate|cancel)_backend\s*\(", re.IGNORECASE),
        "Blocked: canceling or terminating a session reaches other databases' sessions" + _SHARED,
        needs=("_backend",),
    ),
    Rule(
        re.compile(r"\balter\s+(?:role|user|group)\b(?!\s+mapping)", re.IGNORECASE),
        _ROLE_REASON,
        needs=("alter",),
    ),
    # upper case only: "create user" and "drop role" are also plain English in comments and messages
    Rule(
        re.compile(r"\bCREATE\s+(?:ROLE|USER|GROUP)\b(?!\s+MAPPING)"),
        _ROLE_REASON,
        needs=("CREATE",),
    ),
    Rule(
        re.compile(r"\bDROP\s+(?:ROLE|USER|GROUP)\b(?!\s+MAPPING)"),
        _ROLE_REASON,
        needs=("DROP",),
    ),
)

_COMMAND_RULES: tuple[Rule, ...] = (
    Rule(
        re.compile(
            r"\bdocker(?:\s+compose|-compose)\b[^\n;|&]*\bdown\b[^\n;|&]*(?:\s-[a-zA-Z]*v\b|--volumes\b)",
            re.IGNORECASE,
        ),
        "Blocked: `docker compose down -v` deletes database volumes (AGENTS.md safety rule).",
    ),
    Rule(
        re.compile(r"\bdrop\s+database\b(?![^\n;|&]*\balphadeck_test_)", re.IGNORECASE),
        "Blocked: `DROP DATABASE` against a non-test database is forbidden (AGENTS.md safety rule).",
        "The command guard stopped a `DROP DATABASE` of a database that is not a test database."
        + _ASK,
    ),
    Rule(
        re.compile(
            r"\bgit\b[^\n;|&]*\bpush\b[^\n;|&]*(?:--force(?:-with-lease)?|\s-f\b)",
            re.IGNORECASE,
        ),
        "Blocked: force-pushing is forbidden (land-pr guardrail).",
    ),
    Rule(
        re.compile(r"\bgit\b[^\n;|&]*\breset\b[^\n;|&]*--hard\b", re.IGNORECASE),
        "Blocked: `git reset --hard` discards work without review.",
    ),
    Rule(
        re.compile(r"\bgit\b[^\n;|&]*\bbranch\b[^\n;|&]*\s-D\b"),
        "Blocked: `git branch -D` force-deletes unmerged branches; use `-d`.",
        "The command guard stopped `git branch -D`, which deletes a branch that is not merged."
        + _ASK,
    ),
    Rule(
        re.compile(
            r"\bgit\b[^\n;|&]*\bworktree\s+remove\b[^\n;|&]*(?:--force|\s-f\b)",
            re.IGNORECASE,
        ),
        "Blocked: `git worktree remove --force` can discard uncommitted work.",
    ),
    Rule(
        re.compile(r"(?:^|[;&|(]\s*|docker\s+exec\b[^\n;|&]*\s)psql\b", re.IGNORECASE),
        'Blocked: direct `psql` is forbidden; use `bash scripts/prod-sql.sh "SELECT ..."` (AGENTS.md).',
        "The command guard stopped a direct `psql` on a stack's Postgres server." + _ASK,
    ),
    Rule(
        re.compile(r"\bDATABASE_URL\b[^\n;|&]*:(?:5544|5545)\b", re.IGNORECASE),
        "Blocked: pointing `DATABASE_URL` at prod (:5544) or dev (:5545) is forbidden (AGENTS.md).",
    ),
    Rule(
        re.compile(r"\bcreate\s+database\b", re.IGNORECASE),
        "Blocked: `CREATE DATABASE` by hand; the test suite makes its own databases (`db/testdb.py`)"
        + _SHARED,
        "The command guard stopped a `CREATE DATABASE` typed by hand." + _ASK,
    ),
    Rule(
        re.compile(r"\bdrop\s+database\b[^\n;|&]*\bwith\s*\(\s*force\b", re.IGNORECASE),
        "Blocked: `DROP DATABASE ... WITH (FORCE)` ends other sessions" + _SHARED,
        "The command guard stopped a `DROP DATABASE ... WITH (FORCE)`, which ends the sessions on that database."
        + _ASK,
    ),
    *_SERVER_WIDE_RULES,
)

# In a code file no database is made or dropped outside the files `_TEXT_EXEMPT` lists, whatever its name.
_TEXT_RULES: tuple[Rule, ...] = (
    Rule(
        re.compile(r"\b(?:create|drop)\s+database\b", re.IGNORECASE),
        "Blocked: `CREATE` or `DROP DATABASE` outside the suite's own helper (`db/testdb.py`)"
        + _SHARED,
        needs=("database",),
    ),
    *_SERVER_WIDE_RULES,
)

_CODE_SUFFIXES = (".py", ".sql", ".sh", ".bash", ".ps1", ".psm1", ".ipynb")

# The files that hold one of these statements by design: the suite's helpers, the operator's stack scripts, and
# this guard with its tests. `backend/tests/ops/test_agent_hooks.py` fails when a tracked file outside this list
# holds one.
_TEXT_EXEMPT = (
    "backend/db/testdb.py",
    "backend/db/drop_test_dbs.py",
    "backend/tests/ops/test_agent_hooks.py",
    "scripts/agent_hooks.py",
    "scripts/create-readonly-role.sh",
    "scripts/refresh-dev.sh",
    "scripts/refresh-fork.sh",
    "scripts/refresh-sig.sh",
)

# The Claude Code tools the hook entry in `.claude/settings.json` names in its matcher. A command the Monitor
# tool starts reaches the hook as a Bash call.
_CLAUDE_COMMAND_TOOLS = frozenset({"Bash", "PowerShell", "mcp__terminal__run_in_terminal"})
_CLAUDE_WRITE_TOOLS = frozenset({"Write", "Edit", "NotebookEdit"})


def _strip_message_heredocs(command: str) -> str:
    """``command`` without the heredoc and here-string bodies that are commit, tag or GitHub message text. A body
    that feeds anything else stays, so it is judged like the rest of the command."""
    cleaned = command
    for pattern in _HEREDOC_PATTERNS:

        def _replace(match: re.Match[str], text: str = cleaned) -> str:
            line_start = text.rfind("\n", 0, match.start()) + 1
            while line_start > 0 and text[: line_start - 1].rstrip(" \t\r").endswith(_CONTINUED):
                line_start = text.rfind("\n", 0, line_start - 1) + 1
            line_end = text.find("\n", match.end())
            line_end = len(text) if line_end == -1 else line_end
            opener = match.group(0).split("\n", 1)[0]
            owner = text[line_start : match.start()] + opener + text[match.end() : line_end]
            return "" if _MESSAGE_SINK.search(owner) else match.group(0)

        cleaned = pattern.sub(_replace, cleaned)
    return cleaned


def _violations(command: str) -> list[Rule]:
    """Every rule ``command`` breaks, in the order found."""
    stripped = _strip_message_heredocs(command).strip()
    if not stripped:
        return []
    segments = [seg.strip() for seg in re.split(r"[;\n]|&&|\|\|", stripped) if seg.strip()]
    found: list[Rule] = []
    for segment in segments:
        if _SEARCH_PREFIX.match(segment):
            continue
        found.extend(rule for rule in _COMMAND_RULES if rule.pattern.search(segment))
    return found


def check_command(command: str) -> str | None:
    """Return a denial reason when ``command`` violates a safety guard, or ``None`` to allow."""
    found = _violations(command)
    return found[0].reason if found else None


def check_text(text: str) -> str | None:
    """Return a denial reason when ``text``, the content of a code file, spells out a statement that reaches past
    one test database, or ``None``. A statement built from pieces at run time is not seen.
    """
    low = text.lower()
    for rule in _TEXT_RULES:
        within = low if rule.pattern.flags & re.IGNORECASE else text
        if all(word in within for word in rule.needs) and rule.pattern.search(text):
            return rule.reason
    return None


def text_exempt(path: str | Path) -> bool:
    """True for a file ``check_text`` does not apply to: one that is not code, or one of ``_TEXT_EXEMPT``."""
    posix = str(path).replace("\\", "/").lower()
    if not posix.endswith(_CODE_SUFFIXES):
        return True
    return any(posix == name or posix.endswith("/" + name) for name in _TEXT_EXEMPT)


def handle_pre_tool_use(payload: dict) -> dict[str, str]:
    """Evaluate a ``PreToolUse`` hook payload."""
    tool_call = payload.get("toolCall") or {}
    if tool_call.get("name") != "run_command":
        return {"decision": "allow"}
    args = tool_call.get("args") or {}
    command = args.get("CommandLine") or args.get("commandLine") or ""
    if not isinstance(command, str):
        return {"decision": "allow"}
    reason = check_command(command)
    if reason is not None:
        return {"decision": "deny", "reason": reason}
    return {"decision": "allow"}


def _written_text(tool_input: dict) -> str:
    """The text an edit tool is about to put in a file, whichever of its fields carries it."""
    parts = [tool_input.get(key) for key in ("content", "new_string", "new_source")]
    edits = tool_input.get("edits")
    if isinstance(edits, list):
        parts.extend(edit.get("new_string") for edit in edits if isinstance(edit, dict))
    return "\n".join(part for part in parts if isinstance(part, str))


def claude_decision(payload: dict) -> tuple[str, str] | None:
    """Judge a Claude Code ``PreToolUse`` payload: ``("deny", reason)``, ``("ask", prompt text)``, or ``None``
    when the guard has no objection. Raises ``ValueError`` when a tool it guards sent nothing it can read.
    """
    tool = payload.get("tool_name")
    tool_input = payload.get("tool_input")
    if tool not in _CLAUDE_COMMAND_TOOLS and tool not in _CLAUDE_WRITE_TOOLS:
        return None
    if not isinstance(tool_input, dict):
        raise ValueError(f"the {tool} call carries no input")
    if tool in _CLAUDE_COMMAND_TOOLS:
        command = tool_input.get("command")
        if not isinstance(command, str):
            raise ValueError(f"the {tool} call carries no command")
        found = _violations(command)
        refused = [rule for rule in found if rule.ask is None]
        if refused:
            return "deny", refused[0].reason
        return ("ask", found[0].ask or found[0].reason) if found else None
    path = tool_input.get("file_path") or tool_input.get("notebook_path")
    if isinstance(path, str) and text_exempt(path):
        return None
    reason = check_text(_written_text(tool_input))
    return ("deny", reason) if reason else None


def _claude_main(raw: str) -> int:
    """Print the decision for one Claude Code call. Exit 2, which blocks the call, when it cannot be judged."""
    try:
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            raise ValueError("the payload is not a JSON object")
        decision = claude_decision(payload)
    except Exception as exc:  # quiet: reported on stderr, and exit 2 blocks the call
        print(
            f"agent_hooks: this call could not be checked, so it is blocked ({exc}).",
            file=sys.stderr,
        )
        return 2
    if decision is not None:
        verdict, reason = decision
        result = {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": verdict,
                "permissionDecisionReason": reason,
            }
        }
        print(json.dumps(result))
    return 0


def _repo_root_from_payload(payload: dict) -> Path | None:
    candidates: list[str] = []
    cwd = payload.get("cwd")
    if isinstance(cwd, str) and cwd:
        candidates.append(cwd)
    for item in payload.get("workspacePaths") or []:
        if isinstance(item, str) and item:
            candidates.append(item)
    for raw in candidates:
        path = Path(raw)
        if (path / "scripts" / "sync_agents.py").is_file():
            return path
    fallback = Path(__file__).resolve().parents[1]
    return fallback if (fallback / "scripts" / "sync_agents.py").is_file() else None


def _agents_sources_dirty(root: Path) -> bool:
    proc = subprocess.run(
        [
            "git",
            "-C",
            str(root),
            "status",
            "--porcelain",
            "--",
            ".agents/skills",
            ".agents/roles",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    return proc.returncode == 0 and bool(proc.stdout.strip())


def handle_stop(payload: dict) -> dict[str, str]:
    """Evaluate a ``Stop`` hook payload: block once if canonical ``.agents/`` sources drifted from adapters."""
    if payload.get("continuationActive"):
        return {"decision": "allow"}
    reason = payload.get("terminationReason")
    if reason and reason != "NO_TOOL_CALL":
        return {"decision": "allow"}
    root = _repo_root_from_payload(payload)
    if root is None or not _agents_sources_dirty(root):
        return {"decision": "allow"}
    sys.path.insert(0, str(root / "scripts"))
    try:
        import sync_agents  # type: ignore[import-not-found]

        buf = io.StringIO()
        with redirect_stdout(buf), redirect_stderr(buf):
            code = sync_agents.main(["--root", str(root), "--check"])
    except Exception:  # quiet: workspace Stop hook must never break turn completion
        return {"decision": "allow"}
    if code != 0:
        return {
            "decision": "continue",
            "reason": (
                "Canonical files under `.agents/skills/` or `.agents/roles/` changed and generated "
                "adapters are out of date. Run `python scripts/sync_agents.py --write` before finishing."
            ),
        }
    return {"decision": "allow"}


def _read_stdin() -> str:
    """The payload as text. Read as UTF-8 bytes where the stream has them: a Windows console code page cannot
    decode every command a harness sends."""
    buffer = getattr(sys.stdin, "buffer", None)
    if buffer is None:
        return sys.stdin.read()
    return buffer.read().decode("utf-8", errors="replace")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("event", choices=("pre-tool-use", "stop", "claude-pre-tool-use"))
    args = parser.parse_args(argv)
    raw = _read_stdin().strip()
    if args.event == "claude-pre-tool-use":
        return _claude_main(raw)
    try:
        payload = json.loads(raw) if raw else {}
    except json.JSONDecodeError:
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    result = handle_pre_tool_use(payload) if args.event == "pre-tool-use" else handle_stop(payload)
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
