"""Show every agent a Claude Code session started, as a tree, with depth and tokens.

The desktop app shows only what one agent sent to the next, so how deep delegation goes is not visible
there. This reads the session's own records (``<session>/subagents/*.meta.json`` and ``*.jsonl`` under
``~/.claude/projects``) and prints who started whom. Exit 1 when any agent is deeper than ``--max-depth``.

    python scripts/agent_tree.py                 # the most recently active session for this repo
    python scripts/agent_tree.py --session <dir> # a session folder, or its ``subagents`` folder
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path

PROJECTS = Path.home() / ".claude" / "projects"


def newest_session(match: str) -> Path | None:
    found = [p for p in PROJECTS.glob(f"*{match}*/*/subagents") if p.is_dir()]
    return max(found, key=lambda p: p.stat().st_mtime) if found else None


def tokens(transcript: Path) -> int:
    """Output tokens plus uncached input tokens the agent's own turns spent (cache reads are left out)."""
    total = 0
    if not transcript.exists():
        return 0
    with transcript.open(encoding="utf-8") as lines:
        for line in lines:
            try:
                usage = json.loads(line).get("message", {}).get("usage") or {}
            except (json.JSONDecodeError, AttributeError):
                continue
            total += int(usage.get("output_tokens") or 0) + int(usage.get("input_tokens") or 0)
            total += int(usage.get("cache_creation_input_tokens") or 0)
    return total


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--session", help="a session folder or its subagents folder")
    parser.add_argument("--match", default="alphadeck", help="project folder name to search (default: alphadeck)")
    parser.add_argument("--max-depth", type=int, default=2, help="deepest allowed level (default: 2)")
    args = parser.parse_args()

    folder = Path(args.session) if args.session else newest_session(args.match)
    if folder is None:
        print("no session with sub-agents found")
        return 0
    if folder.name != "subagents":
        folder = folder / "subagents"

    meta: dict[str, dict] = {}
    for path in folder.glob("agent-*.meta.json"):
        agent_id = path.name[len("agent-") : -len(".meta.json")]
        meta[agent_id] = json.loads(path.read_text(encoding="utf-8"))
    children: dict[str | None, list[str]] = defaultdict(list)
    for agent_id, info in meta.items():
        parent = info.get("parentAgentId")
        children[parent if parent in meta else None].append(agent_id)
    spent = {agent_id: tokens(folder / f"agent-{agent_id}.jsonl") for agent_id in meta}

    def subtree(agent_id: str) -> int:
        return spent[agent_id] + sum(subtree(child) for child in children.get(agent_id, []))

    def show(agent_id: str, level: int) -> None:
        info = meta[agent_id]
        state = "done" if info.get("finished") else "RUNNING"
        kids = children.get(agent_id, [])
        own = f"{spent[agent_id] / 1000:.0f}k"
        with_kids = f", {subtree(agent_id) / 1000:.0f}k with its {len(kids)} sub-agents" if kids else ""
        label = (info.get("description") or "")[:48]
        print(f"{'  ' * level}- [{state}] {label} ({info.get('agentType')}, {info.get('model')}): {own}{with_kids}")
        for child in sorted(kids):
            show(child, level + 1)

    print(f"session: {folder.parent}")
    for top in sorted(children[None]):
        show(top, 0)
    deepest = max((info.get("spawnDepth") or 1 for info in meta.values()), default=0)
    running = sum(1 for info in meta.values() if not info.get("finished"))
    total = sum(spent.values())
    print(f"{len(meta)} agents, {running} running, deepest level {deepest}, about {total / 1e6:.1f}M tokens")
    if deepest > args.max_depth:
        print(f"FAIL: an agent is at level {deepest}; the limit is {args.max_depth}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
