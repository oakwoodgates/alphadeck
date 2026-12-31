"""The ``alphadeck-agent`` skill (``.agents/skills/alphadeck-agent/SKILL.md``) carries the READ recipes verbatim (the seven the
plain user holds; a steward's are served by ``get_recipe`` only, so no block names one): the sync check runs in-process
(the same check ``python -m agent_tools.skill_sync --check`` runs), the size and frontmatter bars hold, and the tracked
skill names no live card, company or ticker.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

from agent_tools import skill_sync
from agent_tools.prompt_args import PROMPT_NAMES, PROMPTS

SKILL = skill_sync.SKILL_PATH
# the bars hold at what the eighth recipe (splits-review) set: that recipe left the skill for get_recipe, and the four
# steward recipes after it never enter, so the skill does not grow with the steward's reviews (17,000 / 95 before it)
MAX_CHARS = 18_500
MAX_LINES = 300
MAX_HAND_LINES = 100
MAX_DESCRIPTION = 1_000


def _text() -> str:
    return SKILL.read_text(encoding="utf-8").replace("\r\n", "\n")


def _frontmatter(text: str) -> dict[str, str]:
    match = re.match(r"^---\n(.*?)\n---\n", text, re.DOTALL)
    assert match, "the skill starts with a YAML frontmatter block"
    fields: dict[str, str] = {}
    key = None
    for line in match.group(1).splitlines():
        if re.match(r"^[a-z-]+:", line):
            key, _, value = line.partition(":")
            fields[key] = value.strip()
        elif key is not None:
            fields[key] = (fields[key] + " " + line.strip()).strip()
    return fields


def test_every_recipe_block_equals_its_prompt_file():
    problems = skill_sync.problems(_text(), skill_sync.prompt_texts())
    assert problems == [], "\n".join(problems)


def test_the_check_command_exits_zero_and_a_one_character_edit_exits_one(tmp_path, capsys):
    assert skill_sync.main(["--check"]) == 0
    edited = _text().replace(
        "exit_by is a signal-validity horizon", "exit_by is a signal-validity horizons", 1
    )
    assert edited != _text()
    broken = tmp_path / "SKILL.md"
    broken.write_text(edited, encoding="utf-8")
    assert skill_sync.main(["--check", "--skill", str(broken)]) == 1
    assert "differs from its prompt file" in capsys.readouterr().err
    assert (
        skill_sync.main(["--write", "--skill", str(broken)]) == 0
    )  # --write puts the recipes back
    assert skill_sync.main(["--check", "--skill", str(broken)]) == 0
    assert (
        broken.read_text(encoding="utf-8").replace("\r\n", "\n") == _text()
    )  # only the blocks changed


def test_the_skill_embeds_the_read_recipes_only():
    read = tuple(s.name for s in PROMPTS if s.scope == "read")
    assert skill_sync.SKILL_PROMPTS == read and len(read) == 7
    assert list(skill_sync.prompt_texts()) == list(read)
    found = [m.group("name") for m in skill_sync._BLOCK.finditer(_text())]  # noqa: SLF001
    assert sorted(found) == sorted(read)
    assert "splits-review" not in found and "splits-review" in PROMPT_NAMES


def test_a_block_naming_a_steward_recipe_is_a_problem_and_write_leaves_it_alone():
    steward = next(s.name for s in PROMPTS if s.scope != "read")
    prompts = skill_sync.prompt_texts()
    text = _text() + f"\n<!-- recipe:{steward} -->\n{steward} text\n<!-- /recipe -->\n"
    found = skill_sync.problems(text, prompts)
    assert [p for p in found if steward in p] == [
        f"the skill has a recipe block for {steward}: steward recipes are served by get_recipe only"
    ]
    assert skill_sync.rewrite(text, prompts) == text  # a block it does not own is never regenerated


def test_a_missing_or_unknown_recipe_block_is_a_problem():
    prompts = skill_sync.prompt_texts()
    text = _text()
    missing = text.replace("<!-- recipe:ticker-check -->", "<!-- recipe:ticker-checked -->", 1)
    found = skill_sync.problems(missing, prompts)
    assert any("ticker-check has no" in p for p in found)
    assert any("ticker-checked" in p and "not a registered prompt" in p for p in found)


def test_the_skill_stays_within_its_size_bars_and_the_hand_written_part_is_short():
    text = _text()
    assert len(text) <= MAX_CHARS, len(text)
    assert len(text.splitlines()) <= MAX_LINES
    inside = sum(
        m.group(0).count("\n") + 1 for m in skill_sync._BLOCK.finditer(text)  # noqa: SLF001
    )
    assert len(text.splitlines()) - inside <= MAX_HAND_LINES, (len(text.splitlines()), inside)


def test_the_frontmatter_names_the_skill_and_each_recipe_and_fits_1000_characters():
    fields = _frontmatter(_text())
    assert set(fields) == {"name", "description", "argument-hint"}
    assert fields["name"] == "alphadeck-agent"
    assert 0 < len(fields["description"]) <= MAX_DESCRIPTION
    description = fields["description"].lower()
    for needle in (
        "morning brief",
        "review the board",
        "explain this call",
        "ticker check",
        "compare the rotation map",
        "card data check",
        "discovery review",
        "admin",
    ):
        assert needle in description, needle
    assert "splits review" not in description  # the steward's reviews are not a skill trigger
    for name in skill_sync.SKILL_PROMPTS:
        assert name in fields["argument-hint"], name
    for name in set(PROMPT_NAMES) - set(skill_sync.SKILL_PROMPTS):
        assert name not in fields["argument-hint"], name
    assert "$ARGUMENTS" in _text()


def test_the_tracked_skill_names_no_live_card_or_company():
    text = _text()
    # only synthetic placeholders appear as examples
    assert "Thesis 01" in text and "TK01" in text
    assert not re.findall(r"\bThesis (?!01\b)\d+", text)


def test_skill_sync_is_pure():
    tree = ast.parse(Path(skill_sync.__file__).read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            imported.add((node.module or "").split(".")[0])
    assert not imported & {"httpx", "mcp", "mcp_types", "anthropic", "pydantic"}, imported
    for node in ast.walk(tree):  # the one relative import is the pure argument module
        if isinstance(node, ast.ImportFrom) and node.level:
            assert node.module == "prompt_args"


TOOLS = (
    "get_clock",
    "list_theses",
    "get_thesis",
    "get_call",
    "get_data_flags",
    "get_display_signals",
    "get_decisions",
    "lookup_ticker",
    "list_indicators",
    "compute_indicator",
    "list_dashboards",
    "read_dashboard",
    "get_triage",
    "get_discovery",
    "get_extract",
    "get_onboarding",
    "get_recipe",
)


def test_the_setup_select_line_names_all_seventeen_tools_and_can_be_pasted():
    line = next(x.strip() for x in _text().splitlines() if x.strip().startswith("select:"))
    assert "..." not in line and " " not in line
    names = line.removeprefix("select:").split(",")
    assert names == [f"mcp__alphadeck-prod__{t}" for t in TOOLS]  # a plain user's paste still loads


def test_the_steward_line_adds_exactly_the_six_admin_reads_to_the_select_line():
    text = " ".join(_text().split())  # the sentence wraps across lines
    match = re.search(r"A steward adds `([^`]+)` to that line", text)
    assert match, "the setup names what a steward adds"
    added = match.group(1)
    assert added.startswith(",") and " " not in added
    assert added.removeprefix(",").split(",") == [
        "mcp__alphadeck-prod__get_splits",
        "mcp__alphadeck-prod__get_admin_status",
        "mcp__alphadeck-prod__get_shared_facts",
        "mcp__alphadeck-prod__get_filing_text",
        "mcp__alphadeck-prod__get_insider_holds",
        "mcp__alphadeck-prod__get_admin_onboarding",
    ]
    assert "does not list them" in text  # a plain user's session never lists them
    # the steward's recipes come from the tool, never from the skill
    assert "reads the steward recipes" in text and "`get_recipe(name)`" in text
    # the line names every steward recipe, and the skill carries no block for any (``skill_sync.SKILL_PROMPTS``)
    steward = [s.name for s in PROMPTS if s.scope != "read"]
    assert len(steward) == 8 and all(f"`{name}`" in text for name in steward)
