"""The ``discovery-review`` prompt's call plan on the 600-row Build Studio run, through the in-process MCP SDK client
against a fake API: ``get_discovery`` (the report and the counts), ``section="terms"``, ``section="unresolved"``
because ``counts.unresolved`` is above zero, and one slice (``sub_tier="2a"``). At most 4 calls and 32,000
characters in all, on the synthetic run.
"""

from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("mcp")

from tests.agent_tools import research_fixtures as rfx  # noqa: E402
from tests.agent_tools.fake_api import FakeApi  # noqa: E402
from tests.agent_tools.mcp_session import run_in_process  # noqa: E402

MAX_CALLS = 4
MAX_CHARS = 32_000
PROMPT_FILE = (
    Path(__file__).resolve().parents[2] / "agent_tools" / "prompts" / "discovery-review.md"
)


def test_the_discovery_review_call_plan_costs_at_most_four_calls_and_32000_characters():
    spent: list[tuple[str, int]] = []
    api = FakeApi()

    async def steps(session):
        prompt = await session.get_prompt("discovery-review", {"thesis": rfx.THESIS_ID})

        async def read(**args):
            result = await session.call_tool("get_discovery", {"thesis": rfx.THESIS_ID, **args})
            assert not result.is_error, result.content[0].text
            spent.append(
                (
                    args.get("section") or args.get("sub_tier") or "default",
                    len(result.content[0].text),
                )
            )
            return result.structured_content

        first = await read()  # 1
        terms = await read(section="terms")  # 2
        unresolved_count = first["counts"]["unresolved"]
        unresolved = await read(section="unresolved") if unresolved_count else None  # 3
        sliced = await read(sub_tier="2a")  # 4: one slice
        return prompt.messages[0].content.text, first, terms, unresolved, sliced

    prompt, first, terms, unresolved, sliced = run_in_process(api, steps)
    assert rfx.THESIS_ID in prompt and "{{" not in prompt and len(prompt) <= 2_000
    assert len(spent) <= MAX_CALLS, spent
    assert sum(chars for _, chars in spent) <= MAX_CHARS, spent
    print(
        "discovery-review cost:",
        len(spent),
        "calls,",
        sum(chars for _, chars in spent),
        "chars",
        spent,
    )
    assert all(chars <= 8_000 for _, chars in spent)
    # what the report needs is in those reads
    report = first["run"]["report"]
    assert report["capped_terms"] and report["empty_terms"] and report["efts_failed_terms"]
    assert report["failed_nets"] and report["efts_unbound_count"]
    assert first["counts"]["unresolved"] == rfx.RUN_UNRESOLVED
    assert terms["terms_total"] == 31 and any(t.get("capped") for t in terms["terms"])
    assert unresolved["unresolved_total"] == rfx.RUN_UNRESOLVED
    assert sliced["narrowed"] == {"sub_tier": "2a"}
    assert sliced["candidates_total"] == rfx.RUN_SUB_TIERS["2a"]
    # reads only: no write, no spending route
    assert not [r for r in api.requests if r[1].endswith("/extract")]


def test_the_prompt_says_a_missing_run_is_a_finding_and_a_low_tier_is_not_a_rejection():
    raw = PROMPT_FILE.read_text("utf-8")
    assert "No saved Build Studio run" in raw and "not an error" in raw
    assert "a sub-tier is a triage suggestion, not a verdict" in raw
    assert "the hits past the cap were not read" in raw
    assert "recall is sacred" in raw and len(raw) <= 2_000
