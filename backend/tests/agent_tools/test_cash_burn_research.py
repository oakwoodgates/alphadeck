"""The ``cash-burn-research`` prompt's call plan, run through the in-process MCP SDK client against a fake API as a
steward: the company page narrowed to the cash and burn (the candidate with its figures, currency, flags and
passages), the company's filing list (is the filing the newest, what came after it), the candidate filing's document
list, a find of a cash phrase and the window at a match, and a prior 10-Q the cache lacks (answered "not cached",
nothing fetched). The filing route runs the REAL route functions over a cache-shaped temp folder of recorded SEC
fixtures. At most 9 calls for one company, and the whole plan within the prompt's 40 calls and 240,000 characters.
A plain caller is not offered the prompt, and the steward reads it as a recipe.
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

NAME = "cash-burn-research"
MAX_CALLS = 40
MAX_CHARS = 240_000
PER_COMPANY = 9
PHRASE = "cash equivalents"  # printed once in the recorded filing's text


def _company() -> dict:
    page = afx.company()
    page["cash_burn"]["pending"][
        "filing_accession"
    ] = fc.ANNUAL  # the candidate's filing is in the cache
    return page


def _run_the_plan(cache, arguments: dict[str, str]):
    api = FakeApi(me_role="super_admin", company=_company(), filing_cache=cache)
    spent: list[tuple[str, int]] = []

    async def steps(session):
        listed = {p.name for p in (await session.list_prompts()).prompts}
        prompt = await session.get_prompt(NAME, arguments)
        read = reader(session, spent)
        if "t" not in arguments:
            queue = await read("get_shared_facts", section="cash_burn")  # 1
            ticker = queue["items"][0]["ticker"]
        else:
            ticker = arguments["t"]
        company = await read("get_shared_facts", section="company", t=ticker, fact="cash_burn")  # 2
        filings = await read("lookup_ticker", t=ticker, section="filings")  # 3
        pending = company["cash_burn"]["pending"]
        docs = await read("get_filing_text", accession=pending["filing_accession"])  # 4
        document = next(d["name"] for d in docs["documents"] if d["text"])
        found = await read(
            "get_filing_text",
            accession=pending["filing_accession"],
            document=document,
            find=PHRASE,
        )
        window = await read(
            "get_filing_text",
            accession=pending["filing_accession"],
            document=document,
            at=found["matches"][0]["at"],
        )
        prior = await read("get_filing_text", accession=fc.NOT_CACHED)  # the prior 10-Q
        return listed, prompt.messages[0].content.text, company, filings, found, window, prior

    listed, prompt, company, filings, found, window, prior = run_in_process(api, steps)
    return listed, prompt, company, filings, found, window, prior, spent, api.requests


@pytest.fixture
def cache(tmp_path):
    return fc.build(tmp_path)


def test_the_research_plan_for_one_company_costs_at_most_nine_calls(cache):
    listed, prompt, company, filings, found, window, prior, spent, requests = _run_the_plan(
        cache, {"t": "TK01"}
    )
    assert NAME in listed
    assert tools_called(spent) == ["get_shared_facts", "lookup_ticker"] + ["get_filing_text"] * 4
    check_the_spend(spent, calls=PER_COMPANY, chars=PER_COMPANY * 8_000)
    print("cash-burn-research cost:", len(spent), "calls,", sum(n for _, n in spent), "chars")
    check_the_prompt(NAME, prompt, tool="get_filing_text", calls=MAX_CALLS, chars=MAX_CHARS)
    assert prompt.startswith("Cash-and-burn research for TK01: ")
    # what the report needs is in those reads: the candidate's figures and currency, the filing list, the phrase
    # where the filing prints it and the window around it
    pending = company["cash_burn"]["pending"]
    for key in (
        "cash_usd",
        "quarterly_burn_usd",
        "statement_currency",
        "flags",
        "filing_accession",
    ):
        assert key in pending, key
    assert filings["section"] == "filings"
    assert found["matches_total"] >= 1
    assert (
        PHRASE
        in window["window"]["text"][found["matches"][0]["at"] - window["window"]["start"] :].lower()
    )
    # the prior 10-Q is not in the cache: answered, and nothing fetched (the fake has no SEC at all)
    assert prior["cached"] is False and "nothing was fetched" in prior["note"]
    assert {m for m, _, _ in requests} == {"GET"}


def test_the_whole_queue_plan_stays_within_the_prompts_budget(cache):
    *_, spent, _ = _run_the_plan(cache, {})
    assert tools_called(spent)[:2] == ["get_shared_facts"] * 2
    check_the_spend(spent, calls=MAX_CALLS, chars=MAX_CHARS)
    # 1 queue read + at most 4 companies at 9 calls each fits the 40-call cap
    assert 1 + 4 * PER_COMPANY <= MAX_CALLS


def test_the_prompt_states_the_research_standard():
    text = " ".join(prompt_file(NAME).split())
    for rule in (
        "Read-only: every click is the steward's.",
        "is one running out of cash, and does it hold more cash than its market cap",
        "never take the larger by default",
        "say whether restricted cash is in it",
        "short plus long equal the debt-securities total exactly",
        "Type unproven: leave it out and say so.",
        "minus the prior 10-Q's year to date, same line, same fiscal-year start",
        "a fiscal first quarter is the printed column",
        "No prior 10-Q or a stub period: leave flagged.",
        "Statements not in US dollars: leave flagged, naming the currency.",
        "Approve is honest when it is the filed figure",
        'An event after the period: "Decide first", never a plain Approve',
        'lookup_ticker(t=<ticker>, section="filings")',
        "fund trust or SPAC: leave flagged, citing the runway-does-not-apply list, not a gap.",
        "term deposits and CDs in short-term investments count when a note or line names them deposits and totals",
        "pledged or restricted ones never",
        "the Stale companies tab, then Dismiss",
        "A value that needs a sentence interpreted to settle it",
        "never compute a price",
        "never build a URL",
        "a larger batch is several runs",
        "a spaced match may be two table cells",
        "Leave flagged (ticker, the numbers, why)",
        "holding only rows to click as written",
        '"Decide first": every row with any doubt',
    ):
        assert rule in text, rule
    assert text.index('"Decide first": every') < text.index("holding only rows to click as written")
    # the MCP tools stand in for the shell: no database, container or SEC fetch is named
    for word in (
        "prod-sql",
        "docker",
        "psql",
        "SELECT",
        "get_extract",
        "sec.gov",
        "companyconcept",
    ):
        assert word not in text, word
    spec = next(s for s in PROMPTS if s.name == NAME)
    assert spec.scope == "steward" and [a[0] for a in spec.arguments] == ["t"]


def test_a_plain_caller_is_not_offered_it_and_the_steward_reads_it_as_a_recipe():
    rendered = check_the_gate(NAME, {"t": "TK01"})
    assert rendered.startswith("Cash-and-burn research for TK01: ")
