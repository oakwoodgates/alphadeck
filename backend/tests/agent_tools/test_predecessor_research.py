"""The ``predecessor-research`` prompt's call plan, run through the in-process MCP SDK client against a fake API as a
steward: the price-feed repairs section (the predecessor rows with their succession reports, candidates, relevance
fields and acknowledgment), the member's filing list, the succession report the cache lacks (answered "not cached",
nothing fetched), and a cached annual report's document list, a find and the window at a match. The filing route
runs the REAL route functions over a cache-shaped temp folder of recorded SEC fixtures. At most 7 calls for one row,
and the whole plan within the prompt's 30 calls and 240,000 characters. A plain caller is not offered the prompt,
and the steward reads it as a recipe.
"""

from __future__ import annotations

import pytest

pytest.importorskip("mcp")

from agent_tools.prompt_args import PROMPTS  # noqa: E402
from tests import filing_cache_fixtures as fc  # noqa: E402
from tests.agent_tools import admin_fixtures as afx  # noqa: E402
from tests.agent_tools.fake_api import FakeApi  # noqa: E402
from tests.agent_tools.mcp_session import run_in_process  # noqa: E402
from tests.agent_tools.steward_prompts import (  # noqa: E402
    check_the_gate,
    check_the_prompt,
    check_the_spend,
    prompt_file,
    reader,
    tools_called,
)

NAME = "predecessor-research"
MAX_CALLS = 30
MAX_CHARS = 240_000
PER_ROW = 7


def _status() -> dict:
    """The panel with two owed predecessor rows (one recommended, one unknown) and one acknowledged; the first row
    takes the ticker the fake's filing list answers for."""
    body = afx.status_with_price_repairs(
        renamed=0,
        unpriceable=0,
        successor=0,
        closed=0,
        predecessor=2,
        predecessor_states=("acked",),
    )
    body["price_repairs"]["predecessor"][0]["ticker"] = "TK01"
    return body


def _run_the_plan(cache, arguments: dict[str, str]):
    api = FakeApi(me_role="super_admin", status=_status(), filing_cache=cache)
    spent: list[tuple[str, int]] = []

    async def steps(session):
        listed = {p.name for p in (await session.list_prompts()).prompts}
        prompt = await session.get_prompt(NAME, arguments)
        read = reader(session, spent)
        repairs = await read("get_admin_status", section="price_repairs")  # 1
        rows = repairs["predecessor"]
        if "t" in arguments:
            rows = [r for r in rows if r["ticker"] == arguments["t"]]
        else:
            rows = [r for r in rows if r["owed"]][:4]
        row = rows[0]
        filings = await read("lookup_ticker", t="TK01", section="filings")  # 2
        report = await read(  # 3: the succession report, not in the cache
            "get_filing_text", accession=row["succession_filings"][0]["accession"]
        )
        docs = await read("get_filing_text", accession=fc.ANNUAL)  # the annual report, cached
        document = next(d["name"] for d in docs["documents"] if d["text"])
        found = await read(
            "get_filing_text", accession=fc.ANNUAL, document=document, find=fc.COUNT_DIGITS
        )
        window = await read(
            "get_filing_text",
            accession=fc.ANNUAL,
            document=document,
            at=found["matches"][0]["at"],
        )
        return listed, prompt.messages[0].content.text, repairs, rows, filings, report, window

    listed, prompt, repairs, rows, filings, report, window = run_in_process(api, steps)
    return listed, prompt, repairs, rows, filings, report, window, spent, api.requests


@pytest.fixture
def cache(tmp_path):
    return fc.build(tmp_path)


def test_the_research_plan_for_one_row_costs_at_most_seven_calls(cache):
    listed, prompt, repairs, rows, filings, report, window, spent, requests = _run_the_plan(
        cache, {"t": "TK01"}
    )
    assert NAME in listed
    assert tools_called(spent) == ["get_admin_status", "lookup_ticker"] + ["get_filing_text"] * 4
    check_the_spend(spent, calls=PER_ROW, chars=PER_ROW * 8_000)
    print("predecessor-research cost:", len(spent), "calls,", sum(n for _, n in spent), "chars")
    check_the_prompt(NAME, prompt, tool="get_filing_text", calls=MAX_CALLS, chars=MAX_CHARS)
    assert prompt.startswith("Predecessor research for TK01: ")
    # what the classification needs rides the section row: the succession report, the candidates and the relevance
    # fields the standard names
    (row,) = rows
    for key in (
        "member_cik",
        "succession_filings",
        "candidates",
        "recommended",
        "wrong_direction",
        "exit_filing",
        "reporting_after_exit",
        "own_history",
        "acknowledgment",
        "linked",
        "owed",
    ):
        assert key in row, key
    assert row["succession_filings"][0]["form"] == "8-K12B"
    assert filings["section"] == "filings"
    # the succession report is not in the cache: answered, and nothing fetched (the fake has no SEC at all)
    assert report["cached"] is False and "nothing was fetched" in report["note"]
    assert fc.COUNT_PRINTED in window["window"]["text"]
    assert {m for m, _, _ in requests} == {"GET"}


def test_the_whole_queue_plan_reads_only_owed_rows_within_the_prompts_budget(cache):
    *_, rows, _filings, _report, _window, spent, _ = _run_the_plan(cache, {})
    assert rows and all(r["owed"] for r in rows)
    assert not any(r["acknowledgment"] for r in rows)  # the acknowledged row is quiet: not read
    check_the_spend(spent, calls=MAX_CALLS, chars=MAX_CHARS)
    # 1 section read (2 with its next page) + at most 4 rows at 7 calls each fits the 30-call cap
    assert 2 + 4 * PER_ROW <= MAX_CALLS


def test_the_prompt_states_the_scenarios_and_the_standard():
    text = " ".join(prompt_file(NAME).split())
    for rule in (
        "Read-only: every click is the steward's.",
        "a larger batch is several runs",
        "never build a URL",
        '"not cached" is an answer',
        "Revoke, then Link; never Link alone",
        "a company name never decides a number.",
        "A Commission File Number is not a CIK",
        "the panel cannot link it; decide first, naming both",
        "any inside a live window: decide first",
        "security_id must be the row's",
        "never the SIC code or Item 5.06",
        "items 4.02 or 1.03 and its Form 4s from the last 12 months",
        "name it the predecessor; else No link needed",
        "never link into the acquirer",
        "or whose deciding fact you could not read",
        "decide first, with both readings and what is missing.",
        "A filed fact decides the scenario, never a press release's wording.",
        "the workspace owner's decision",
        "holding only rows to click as written",
        '"Decide first": every row with any doubt',
    ):
        assert rule in text, rule
    for n in range(1, 14):
        assert f" {n} " in f" {text} ", n  # every stable scenario number is stated
    assert text.index('"Decide first"') < text.index("holding only rows to click as written")
    # the MCP tools stand in for the shell: no database, container or SEC fetch is named
    for word in ("prod-sql", "docker", "psql", "SELECT", "get_extract", "sec.gov"):
        assert word not in text, word
    spec = next(s for s in PROMPTS if s.name == NAME)
    assert spec.scope == "steward" and [a[0] for a in spec.arguments] == ["t"]


def test_a_plain_caller_is_not_offered_it_and_the_steward_reads_it_as_a_recipe():
    rendered = check_the_gate(NAME, {"t": "TK01"})
    assert rendered.startswith("Predecessor research for TK01: ")
