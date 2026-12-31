#!/usr/bin/env python3
"""Antigravity lifecycle hooks for Alpha Deck (``.agents/hooks.json``).

Stdlib only: no project imports, no database, no network. Reads a camelCase JSON payload on ``stdin`` and
prints a strict protojson-compatible JSON result on ``stdout``, always exiting 0 so Antigravity honors
explicit decisions instead of failing open on a process error.

- ``pre-tool-use``: blocks destructive shell commands and direct prod/dev database access on ``run_command``.
- ``stop``: when ``.agents/skills/`` or ``.agents/roles/`` has uncommitted edits, runs
  ``scripts/sync_agents.py --check`` once and asks the agent to regenerate adapters if drifted.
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

_HEREDOC_PATTERNS = (
    # PowerShell single- and double-quoted here-strings (@' ... '@, @" ... "@)
    re.compile(r"@'\r?\n.*?\r?\n'@", re.DOTALL),
    re.compile(r'@"\r?\n.*?\r?\n"@', re.DOTALL),
    # POSIX heredocs (<<'TAG' ... TAG, <<"TAG" ... TAG, <<TAG ... TAG)
    re.compile(
        r"<<-?\s*(['\"]?)(?P<tag>[A-Za-z_][A-Za-z0-9_]*)\1[^\n]*\r?\n.*?\r?\n(?P=tag)\b", re.DOTALL
    ),
)

_SEARCH_PREFIX = re.compile(
    r"^\s*(?:git\s+(?:-C\s+\S+\s+)?grep|rg|grep|Select-String)\b", re.IGNORECASE
)

_BLOCK_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            r"\bdocker(?:\s+compose|-compose)\b[^\n;|&]*\bdown\b[^\n;|&]*(?:\s-[a-zA-Z]*v\b|--volumes\b)",
            re.IGNORECASE,
        ),
        "Blocked: `docker compose down -v` deletes database volumes (AGENTS.md safety rule).",
    ),
    (
        re.compile(r"\bdrop\s+database\b(?![^\n;|&]*\balphadeck_test_)", re.IGNORECASE),
        "Blocked: `DROP DATABASE` against a non-test database is forbidden (AGENTS.md safety rule).",
    ),
    (
        re.compile(
            r"\bgit\b[^\n;|&]*\bpush\b[^\n;|&]*(?:--force(?:-with-lease)?|\s-f\b)",
            re.IGNORECASE,
        ),
        "Blocked: force-pushing is forbidden (land-pr guardrail).",
    ),
    (
        re.compile(r"\bgit\b[^\n;|&]*\breset\b[^\n;|&]*--hard\b", re.IGNORECASE),
        "Blocked: `git reset --hard` discards work without review.",
    ),
    (
        re.compile(r"\bgit\b[^\n;|&]*\bbranch\b[^\n;|&]*\s-D\b"),
        "Blocked: `git branch -D` force-deletes unmerged branches; use `-d`.",
    ),
    (
        re.compile(
            r"\bgit\b[^\n;|&]*\bworktree\s+remove\b[^\n;|&]*(?:--force|\s-f\b)",
            re.IGNORECASE,
        ),
        "Blocked: `git worktree remove --force` can discard uncommitted work.",
    ),
    (
        re.compile(r"(?:^|[;&|(]\s*|docker\s+exec\b[^\n;|&]*\s)psql\b", re.IGNORECASE),
        'Blocked: direct `psql` is forbidden; use `bash scripts/prod-sql.sh "SELECT ..."` (AGENTS.md).',
    ),
    (
        re.compile(r"\bDATABASE_URL\b[^\n;|&]*:(?:5544|5545)\b", re.IGNORECASE),
        "Blocked: pointing `DATABASE_URL` at prod (:5544) or dev (:5545) is forbidden (AGENTS.md).",
    ),
)


def _strip_heredocs(command: str) -> str:
    cleaned = command
    for pattern in _HEREDOC_PATTERNS:
        cleaned = pattern.sub("", cleaned)
    return cleaned


def check_command(command: str) -> str | None:
    """Return a denial reason when ``command`` violates a safety guard, or ``None`` to allow."""
    stripped = _strip_heredocs(command).strip()
    if not stripped:
        return None
    segments = [seg.strip() for seg in re.split(r"[;\n]|&&|\|\|", stripped) if seg.strip()]
    for segment in segments:
        if _SEARCH_PREFIX.match(segment):
            continue
        for pattern, reason in _BLOCK_RULES:
            if pattern.search(segment):
                return reason
    return None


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
        ["git", "-C", str(root), "status", "--porcelain", "--", ".agents/skills", ".agents/roles"],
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("event", choices=("pre-tool-use", "stop"))
    args = parser.parse_args(argv)
    raw = sys.stdin.read().strip()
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
