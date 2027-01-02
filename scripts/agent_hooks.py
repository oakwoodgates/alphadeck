#!/usr/bin/env python3
"""The command guard for agent harnesses: Antigravity (``.agents/hooks.json``) and Claude Code
(``.claude/settings.json``).

Stdlib only: no project imports, no database, no network. It reads a JSON payload on ``stdin`` and judges text:
a shell command line, or the text an edit tool is about to write. It cannot see SQL a program sends when it
runs, a file another program writes, or a statement put together over several edits, so the rules in
``AGENTS.md`` bind where it is blind.

- ``pre-tool-use`` (Antigravity): refuses a ``run_command``, ``write_file`` or ``edit_file`` that breaks a rule.
  Prints a protojson-compatible result and always exits 0, so Antigravity honors the explicit decision instead of
  failing open on a process error.
- ``claude-pre-tool-use`` (Claude Code): refuses a shell command or a file write that breaks a rule, and hands a
  command some skill runs on the operator's go to the operator's permission prompt. It prints nothing when it has
  no objection and never approves a call, so the harness's own permission flow still decides. A call it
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
    them all: in lower case for a pattern that ignores case, as written for one that does not. ``gate`` is set on
    a rule whose match lies within one command of a pipeline: a cheap pattern every match contains, searched
    first, so a long command without it costs nothing.
    """

    pattern: re.Pattern[str]
    reason: str
    ask: str | None = None
    needs: tuple[str, ...] = ()
    gate: re.Pattern[str] | None = None


# PowerShell single- and double-quoted here-strings (@' ... '@, @" ... "@)
_HERE_STRINGS = (
    re.compile(r"@'\r?\n.*?\r?\n'@", re.DOTALL),
    re.compile(r'@"\r?\n.*?\r?\n"@', re.DOTALL),
)
# POSIX heredocs (<<'TAG' ... TAG, <<"TAG" ... TAG, <<TAG ... TAG, and <<-TAG with a tab-indented end). `rest` is
# what follows the tag on its line; `body` may be empty. The body ends at the first line that starts with the tag.
_HEREDOC = re.compile(
    r"<<(?P<dash>-)?\s*(?P<quote>['\"]?)(?P<tag>[A-Za-z_][A-Za-z0-9_]*)(?P=quote)(?P<rest>[^\n]*)\r?\n"
    r"(?P<body>(?:.*?\r?\n)??)(?(dash)\t*)(?P=tag)\b",
    re.DOTALL,
)
_HEREDOC_PATTERNS = (*_HERE_STRINGS, _HEREDOC)

# A heredoc is message text only when the command that owns it is `git commit`, `git tag`, `git merge`,
# `git notes` or `gh`, or when it is piped straight into one. Every other heredoc is code or SQL on its way to an
# interpreter or a file. The git word counts only as the subcommand, after git's own options.
_VALUE = r"(?:[^\s\"']|\"[^\"\n]*\"|'[^'\n]*')+"  # an option's value, which may hold a quoted space
_SINK = (
    r"(?:git(?:\s+-[cC]\s+" + _VALUE + r"|\s+--?[A-Za-z][\w-]*(?:=" + _VALUE + r")?)*"
    r"\s+(?:commit|tag|merge|notes)\b|gh\b)"
)
_SINK_COMMAND = re.compile(
    r"\s*(?:(?:[({!]|then\b|do\b|else\b|time\b)\s*)*(?:[A-Za-z_]\w*=\S*\s+)*" + _SINK,
    re.IGNORECASE,
)
_PIPED_TO_SINK = re.compile(r"\s*\|\s*" + _SINK, re.IGNORECASE)
# A line that runs on into the next: a backslash right before the line break (POSIX shells), or a backtick after
# a space (PowerShell). A backtick that closes a word, as in Markdown, is not one.
_CONTINUATION = re.compile(r"\\\r?\n|(?<=\s)`\r?\n")
_CONTINUED = re.compile(r"(?:\\|(?<=\s)`)\r?\n\Z")
# Where a command starts another inside itself: a command or process substitution.
_SUBSTITUTION = re.compile(r"\$\(|`|[<>]\(")

# A search command, with something to search for: `grep = ...` in a line of code is not one.
_SEARCH_PREFIX = re.compile(
    r"^\s*(?:git\s+(?:-C\s+\S+\s+)?grep|rg|grep|Select-String)\b(?=\s+[^\s=])", re.IGNORECASE
)

_ASK = " Approve only when a skill you are running calls for this exact command."
_SHARED = (
    "; the tests' Postgres server is shared by every worktree and a stack's holds real data, so ask the "
    "operator first (AGENTS.md safety rule)."
)
_ROLE_REASON = "Blocked: a role statement changes a login every database shares" + _SHARED
_PROGRAM_REASON = (
    "Blocked: `dropdb`, `createdb`, `dropuser`, `createuser`, `pg_ctl` and `pg_resetwal` act on the whole "
    "Postgres server" + _SHARED
)
_PROGRAMS = ("dropdb", "createdb", "dropuser", "createuser", "pg_ctl", "pg_resetwal")
# What a command may stand behind: shell keywords right before it, a program that runs another with that
# program's own options between, and variables set for it.
_KEYWORDS = r"(?:(?:if|while|until|then|do|else|time|exec|nohup|!)\s+)*"
_RUNNERS = r"\b(?:sudo|su|env|exec|timeout|nice|xargs|wsl|ssh|docker)\b[^\n;|&]*\s"
_ASSIGNMENTS = r"(?:[A-Za-z_]\w*=\S*\s+)*"


def _program(name: str) -> re.Pattern[str]:
    """``name`` where it is run, not where it is only mentioned: as a command (first on a line, after a separator,
    a shell keyword, or a program that runs another, such as ``sudo`` or ``docker exec``), or first inside quotes,
    which is how a command line and code hand a command to a shell. ``pg_ctl status`` only reads."""
    word = r"(?:[\w.:/\\-]*[/\\])?" + name + r"(?:\.exe)?"
    if name == "pg_ctl":
        word += r"(?!\s+status\b)"
    command = (
        r"(?:(?:^|[;&|({])\s*" + _KEYWORDS + "|" + _RUNNERS + ")" + _ASSIGNMENTS + "[\"']?" + word
    )
    quoted = "[\"']" + _ASSIGNMENTS + word
    return re.compile(
        command + r"(?=\s|$|[\"';&|)])(?!\s*=)|" + quoted + r"(?=\s|[\"'])",
        re.IGNORECASE | re.MULTILINE,
    )


# A system catalog by name, bare or quoted, with or without its schema; the programs that share the prefix are
# not catalogs.
_CATALOG = r"(?:pg_catalog\s*\.\s*)?[\\\"'`]*pg_(?!dump|restore|ctl|isready|basebackup|upgrade|hba|ident)[a-z]\w*"
# What follows the name in an `ALTER ROLE`: it tells the statement from the same words in a plain sentence.
_ROLE_OPTIONS = (
    r"(?:with|set|reset|rename|in|add|drop|password|encrypted|connection|valid"
    r"|(?:no)?(?:superuser|createdb|createrole|inherit|login|replication|bypassrls))"
)

# Statements that reach past one test database: the server's catalogs, settings, logins and other sessions.
# Refused on a command line and in the text of a code file, in both harnesses.
_SERVER_WIDE_RULES: tuple[Rule, ...] = (
    Rule(
        re.compile(
            r"\b(?:update|delete\s+from|insert\s+into|merge\s+into|truncate(?:\s+table)?)\s+(?:only\s+)?"
            + _CATALOG,
            re.IGNORECASE,
        ),
        "Blocked: a write to a system catalog" + _SHARED,
        needs=("pg_",),
    ),
    Rule(
        re.compile(r"\bcopy\s+" + _CATALOG + r"[\\\"'`]*(?:\s*\([^)]*\))?\s+from\b", re.IGNORECASE),
        "Blocked: a write to a system catalog" + _SHARED,
        needs=("pg_", "copy"),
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
    # In any letter case an `ALTER ROLE` counts only with an option after the name; the bare forms count in upper
    # case only. "alter user settings", "create user" and "drop role" are also plain English.
    Rule(
        re.compile(
            r"\balter\s+(?:role|user|group)\s+(?!mapping\b)(?:\\?\"[^\"\n]*\"|\S+)\s+"
            + _ROLE_OPTIONS
            + r"\b",
            re.IGNORECASE,
        ),
        _ROLE_REASON,
        needs=("alter",),
    ),
    *(
        Rule(
            re.compile(rf"\b{verb}\s+(?:ROLE|USER|GROUP)\b(?!\s+MAPPING)"),
            _ROLE_REASON,
            needs=(verb,),
        )
        for verb in ("CREATE", "ALTER", "DROP")
    ),
    # the same acts through the programs Postgres ships
    *(
        Rule(
            _program(name),
            _PROGRAM_REASON,
            needs=(name,),
            gate=re.compile(name, re.IGNORECASE),
        )
        for name in _PROGRAMS
    ),
    Rule(
        re.compile(r"\bpg_restore\b[^\n;|&]*(?:--create\b|\s-[a-zA-Z]*C\b)"),
        "Blocked: `pg_restore --create` drops and makes a whole database; a restore is the operator's "
        "(the `backup-restore` skill).",
        needs=("pg_restore",),
        gate=re.compile(r"--create\b|\s-[a-zA-Z]*C\b"),
    ),
)

# Rules that read a whole command, a search's pattern included: `git log | grep "DROP DATABASE"` is refused. A
# command that starts with a search is the one exception. Loosening one of these is the operator's decision.
_WHOLE_COMMAND_RULES: tuple[Rule, ...] = (
    Rule(
        re.compile(
            r"\bdocker(?:\s+compose|-compose)\b[^\n;|&]*\bdown\b[^\n;|&]*(?:\s-[a-zA-Z]*v\b|--volumes\b)",
            re.IGNORECASE,
        ),
        "Blocked: `docker compose down -v` deletes database volumes (AGENTS.md safety rule).",
        gate=re.compile(r"\s-[a-zA-Z]*v\b|--volumes\b", re.IGNORECASE),
    ),
    Rule(
        # a test database, named right after the statement, is the one exception
        re.compile(
            r"\bdrop\s+database\b(?!\s+(?:if\s+exists\s+)?[\\\"'`]*alphadeck_test_)", re.IGNORECASE
        ),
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
        gate=re.compile(r"--force|\s-f\b", re.IGNORECASE),
    ),
    Rule(
        re.compile(r"\bgit\b[^\n;|&]*\breset\b[^\n;|&]*--hard\b", re.IGNORECASE),
        "Blocked: `git reset --hard` discards work without review.",
        gate=re.compile(r"--hard\b", re.IGNORECASE),
    ),
    Rule(
        re.compile(r"\bgit\b[^\n;|&]*\bbranch\b[^\n;|&]*\s-D\b"),
        "Blocked: `git branch -D` force-deletes unmerged branches; use `-d`.",
        "The command guard stopped `git branch -D`, which deletes a branch that is not merged."
        + _ASK,
        gate=re.compile(r"\s-D\b"),
    ),
    Rule(
        re.compile(
            r"\bgit\b[^\n;|&]*\bworktree\s+remove\b[^\n;|&]*(?:--force|\s-f\b)",
            re.IGNORECASE,
        ),
        "Blocked: `git worktree remove --force` can discard uncommitted work.",
        gate=re.compile(r"--force|\s-f\b", re.IGNORECASE),
    ),
    Rule(
        re.compile(r"(?:^|[;&|(]\s*|docker\s+exec\b[^\n;|&]*\s)psql\b", re.IGNORECASE),
        'Blocked: direct `psql` is forbidden; use `bash scripts/prod-sql.sh "SELECT ..."` (AGENTS.md).',
        "The command guard stopped a direct `psql` on a Postgres server, a stack's or the tests' own."
        + _ASK,
        gate=re.compile(r"\bpsql\b", re.IGNORECASE),
    ),
    Rule(
        re.compile(r"\bDATABASE_URL\b[^\n;|&]*:(?:5544|5545)\b", re.IGNORECASE),
        "Blocked: pointing `DATABASE_URL` at prod (:5544) or dev (:5545) is forbidden (AGENTS.md).",
        gate=re.compile(r":(?:5544|5545)\b"),
    ),
)

# Rules that read a command without its searches: a pattern being searched for is not a statement.
_STATEMENT_RULES: tuple[Rule, ...] = (
    Rule(
        # `psql` wherever it is run: behind a password, a path, `sudo` or a quoted shell command
        _program("psql"),
        'Blocked: direct `psql` is forbidden; use `bash scripts/prod-sql.sh "SELECT ..."` (AGENTS.md).',
        "The command guard stopped a direct `psql` on a Postgres server, a stack's or the tests' own."
        + _ASK,
        gate=re.compile(r"psql", re.IGNORECASE),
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
        gate=re.compile(r"\bwith\s*\(\s*force\b", re.IGNORECASE),
    ),
    *_SERVER_WIDE_RULES,
)

_COMMAND_RULES: tuple[Rule, ...] = (*_WHOLE_COMMAND_RULES, *_STATEMENT_RULES)

# In a code or script file no database is made or dropped outside the files `_TEXT_EXEMPT` lists, whatever its
# name.
_TEXT_RULES: tuple[Rule, ...] = (
    Rule(
        re.compile(r"\b(?:create|drop)\s+database\b", re.IGNORECASE),
        "Blocked: `CREATE` or `DROP DATABASE` outside the suite's own helper (`db/testdb.py`)"
        + _SHARED,
        needs=("database",),
    ),
    *_SERVER_WIDE_RULES,
)

# The files `check_text` reads: code and scripts, by suffix or by name. Docs and data are not read.
_CODE_SUFFIXES = (
    *(".py", ".ipynb", ".sql", ".sh", ".bash", ".ps1", ".psm1", ".bat", ".cmd"),
    *(".js", ".mjs", ".cjs", ".ts", ".yml", ".yaml"),
)
_CODE_NAMES = ("makefile", "dockerfile")

# The files that hold one of these statements by design: the suite's helpers, the operator's stack scripts, and
# this guard with its tests. `backend/tests/ops/test_agent_hooks.py` fails when another code file under
# `backend/` (outside `tests/`), `scripts/` or `infra/` holds one; a test run reads the files under `tests/`.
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

# The Claude Code tools the hook entry in `.claude/settings.json` names in its matcher. Claude Code passes a
# command the Monitor tool starts to a hook whose matcher names Bash, as a Bash call.
_CLAUDE_COMMAND_TOOLS = frozenset({"Bash", "PowerShell", "mcp__terminal__run_in_terminal"})
_CLAUDE_WRITE_TOOLS = frozenset({"Write", "Edit", "NotebookEdit"})


def _split_outside_quotes(text: str, separators: str) -> tuple[list[str], bool]:
    """``text`` cut at each of ``separators`` that is outside single and double quotes, and whether every quote
    in it closed."""
    parts: list[str] = []
    start, quote, skip = 0, "", False
    for index, char in enumerate(text):
        if skip:
            skip = False
        elif char == "\\" and quote != "'":
            skip = True
        elif quote:
            quote = "" if char == quote else quote
        elif char in "'\"":
            quote = char
        elif char in separators:
            parts.append(text[start:index])
            start = index + 1
    parts.append(text[start:])
    return parts, not quote


def _reader(owner: str) -> tuple[str, bool]:
    """The command that reads a heredoc opened at the end of ``owner``, and whether that command sits inside a
    command or process substitution still open there."""
    cut = max(owner.rfind("$("), owner.rfind("<("), owner.rfind(">("))
    if cut != -1 and ")" not in owner[cut:]:
        return owner[cut + 2 :], True
    if owner.count("`") % 2:
        return owner[owner.rfind("`") + 1 :], True
    return owner, False


def _is_message(text: str, match: re.Match[str]) -> bool:
    """True when the heredoc or here-string at ``match`` is commit, tag or GitHub message text: the command that
    owns it is a message command, or it is piped straight into one. Inside a substitution only ``cat`` may read
    it (``--body "$(cat <<'EOF'``). A body the shell would run part of is never message text: an unquoted heredoc
    or a double-quoted here-string that holds a substitution."""
    groups = match.groupdict()
    body = groups.get("body")
    if body is None:
        if match.group(0).startswith('@"') and "$(" in match.group(0):
            return False
    elif not groups["quote"] and _SUBSTITUTION.search(body):
        return False
    line_start = text.rfind("\n", 0, match.start()) + 1
    while line_start > 0 and _CONTINUED.search(text[max(0, line_start - 4) : line_start]):
        line_start = text.rfind("\n", 0, line_start - 1) + 1
    before = _CONTINUATION.sub(" ", text[line_start : match.start()]).rsplit("\n", 1)[-1]
    owner = _split_outside_quotes(before, ";|&")[0][-1]
    reader, nested = _reader(owner)
    if nested:
        return reader.strip() == "cat" and bool(_SINK_COMMAND.match(owner))
    if _SINK_COMMAND.match(owner):
        return True
    if body is not None:  # a POSIX heredoc: `cat <<'EOF' | git commit -F -`
        return owner.strip() == "cat" and bool(_PIPED_TO_SINK.match(groups["rest"]))
    line_end = text.find("\n", match.end())
    after = text[match.end() : len(text) if line_end == -1 else line_end]
    return not owner.strip() and bool(_PIPED_TO_SINK.match(after))  # @'...'@ | git commit -F -


def _strip_message_heredocs(command: str) -> str:
    """``command`` without the heredoc and here-string bodies that are commit, tag or GitHub message text. A body
    that feeds anything else stays, so it is judged like the rest of the command. What follows a heredoc's tag on
    its own line stays too."""
    cleaned = command
    for pattern in _HEREDOC_PATTERNS:

        def _replace(match: re.Match[str], text: str = cleaned) -> str:
            if not _is_message(text, match):
                return match.group(0)
            return match.groupdict().get("rest") or ""

        cleaned = pattern.sub(_replace, cleaned)
    return cleaned


def _strip_heredocs(command: str) -> str:
    """``command`` without any heredoc or here-string."""
    cleaned = command
    for pattern in _HEREDOC_PATTERNS:
        cleaned = pattern.sub("", cleaned)
    return cleaned


def _run_by_search(part: str) -> str:
    """What a search command runs besides searching: the commands inside its substitutions and its unquoted
    parentheses, each as a command of its own. Empty when it runs none. Single quotes hide all of them; double
    quotes hide only a bare parenthesis."""
    runs: list[str] = []
    index, quote = 0, ""
    while index < len(part):
        char = part[index]
        if quote == "'":
            quote = "" if char == "'" else quote
        elif char == "\\":
            index += 1
        elif char == "'" and not quote:
            quote = "'"
        elif char == '"':
            quote = "" if quote else '"'
        elif char == "`":
            end = part.find("`", index + 1)
            end = len(part) if end == -1 else end
            runs.append(part[index + 1 : end])
            index = end
        elif char == "(" and (not quote or part[index - 1 : index] == "$"):
            depth, end = 1, index + 1
            while end < len(part) and depth:
                depth += {"(": 1, ")": -1}.get(part[end], 0)
                end += 1
            runs.append(part[index + 1 : end if depth else end - 1])
            index = end - 1
        index += 1
    return " ; ".join(f"( {run} )" for run in runs)


def _without_searches(segment: str) -> str:
    """``segment`` without the search commands in its pipeline (``grep``, ``rg``, ``git grep``,
    ``Select-String``): a pattern being searched for is not a command. What a search itself runs and what the
    searches are piped into stay. A segment with no search, or one whose quotes do not close, comes back whole.
    """
    parts, closed = _split_outside_quotes(segment, "|&")
    if not closed or not any(_SEARCH_PREFIX.match(part) for part in parts):
        return segment
    return " | ".join(
        _run_by_search(part) if _SEARCH_PREFIX.match(part) else part for part in parts
    )


def _scan(text: str) -> list[Rule]:
    """Every rule the shell text breaks: each command on its own, then all of them together, which is where a
    statement that runs over several lines shows. The statement rules read a command without its searches; the
    whole-command rules read all of it unless it starts with a search."""
    whole: list[str] = []
    bare: list[str] = []
    for segment in re.split(r"[;\n]|&&|\|\|", text):
        without = _without_searches(segment).strip()
        whole.append(without if _SEARCH_PREFIX.match(segment) else segment.strip())
        bare.append(without)
    found: list[Rule] = []
    for rules, segments in ((_WHOLE_COMMAND_RULES, whole), (_STATEMENT_RULES, bare)):
        segments = [segment for segment in segments if segment]
        found.extend(
            rule
            for segment in segments
            for rule in rules
            if (rule.gate is None or rule.gate.search(segment)) and rule.pattern.search(segment)
        )
        if len(segments) > 1:
            joined = "\n".join(segments)
            found.extend(
                rule for rule in rules if rule.gate is None and rule.pattern.search(joined)
            )
    return found


def _violations(command: str) -> list[Rule]:
    """Every rule ``command`` breaks, in the order found. It is judged with the heredoc bodies that are not
    message text left in, and with every heredoc taken out, which joins what stood on either side of one; each of
    those as written, and with its continued lines joined.
    """
    texts: list[str] = []
    for text in (_strip_message_heredocs(command), _strip_heredocs(command)):
        for form in (text, _CONTINUATION.sub(" ", text)):
            if form not in texts:
                texts.append(form)
    found: list[Rule] = []
    for text in texts:
        for rule in _scan(text):
            if not any(rule is seen for seen in found):
                found.append(rule)
    return found


def check_command(command: str) -> str | None:
    """Return a denial reason when ``command`` violates a safety guard, or ``None`` to allow."""
    found = _violations(command)
    return found[0].reason if found else None


def check_text(text: str) -> str | None:
    """Return a denial reason when ``text``, the content of a code or script file, spells out a statement that
    reaches past one test database, or ``None``. A statement built from pieces at run time is not seen.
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
    if not posix.endswith(_CODE_SUFFIXES) and posix.rsplit("/", 1)[-1] not in _CODE_NAMES:
        return True
    return any(posix == name or posix.endswith("/" + name) for name in _TEXT_EXEMPT)


_ANTIGRAVITY_WRITE_TOOLS = frozenset({"write_file", "edit_file"})


def _antigravity_written_text(args: dict) -> str | None:
    """The text an Antigravity ``write_file`` or ``edit_file`` call is about to write, or ``None``."""
    parts = [args.get(key) for key in ("Content", "content", "Replacement", "replacement")]
    for edits_key in ("Edits", "edits"):
        edits = args.get(edits_key)
        if isinstance(edits, list):
            for edit in edits:
                if isinstance(edit, dict):
                    parts.append(edit.get("Replacement"))
                    parts.append(edit.get("replacement"))
    texts = [part for part in parts if isinstance(part, str)]
    return "\n".join(texts) if texts else None


def handle_pre_tool_use(payload: dict) -> dict[str, str]:
    """Evaluate an Antigravity ``PreToolUse`` hook payload."""
    tool_call = payload.get("toolCall") or {}
    name = tool_call.get("name")
    args = tool_call.get("args") or {}
    if not isinstance(args, dict):
        return {"decision": "allow"}
    if name == "run_command":
        command = args.get("CommandLine") or args.get("commandLine") or ""
        if not isinstance(command, str):
            return {"decision": "allow"}
        reason = check_command(command)
        if reason is not None:
            return {"decision": "deny", "reason": reason}
        return {"decision": "allow"}
    if name in _ANTIGRAVITY_WRITE_TOOLS:
        path = args.get("Path") or args.get("path")
        if isinstance(path, str) and text_exempt(path):
            return {"decision": "allow"}
        text = _antigravity_written_text(args)
        if text:
            reason = check_text(text)
            if reason is not None:
                return {"decision": "deny", "reason": reason}
        return {"decision": "allow"}
    return {"decision": "allow"}


def _written_text(tool_input: dict) -> str | None:
    """The text an edit tool is about to put in a file, whichever of its fields carries it; ``None`` when no
    field holds text."""
    parts = [tool_input.get(key) for key in ("content", "new_string", "new_source")]
    edits = tool_input.get("edits")
    if isinstance(edits, list):
        parts.extend(edit.get("new_string") for edit in edits if isinstance(edit, dict))
    texts = [part for part in parts if isinstance(part, str)]
    return "\n".join(texts) if texts else None


def claude_decision(payload: dict) -> tuple[str, str] | None:
    """Judge a Claude Code ``PreToolUse`` payload: ``("deny", reason)``, ``("ask", prompt text)``, or ``None``
    when the guard has no objection. Raises ``ValueError`` when the payload names no tool, or a tool it guards
    sent no command or no text to read. An edit is judged on the text it adds, not on the file it leaves.
    """
    tool = payload.get("tool_name")
    tool_input = payload.get("tool_input")
    if not isinstance(tool, str):
        raise ValueError("the payload names no tool")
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
    text = _written_text(tool_input)
    if text is None:
        raise ValueError(f"the {tool} call carries no text")
    reason = check_text(text)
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
