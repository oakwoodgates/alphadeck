"""The ``share-count-research`` prompt's call plan, run through the in-process MCP SDK client against a fake API as a
steward: the company page narrowed to the share count (the candidate, Massive.com's reading with its filing search,
the open findings and the split list), the candidate filing's document list, a find of the candidate's own count and
the window at a match, and a filing-search hit the cache lacks (answered "not cached", nothing fetched). The filing
route runs the REAL route functions over a cache-shaped temp folder of recorded SEC fixtures. At most 8 calls for one
company, and the whole plan within the prompt's 40 calls and 240,000 characters. A plain caller is not offered the
prompt, and the steward reads it as a recipe. Also: ``get_shared_facts`` carries the company's split list.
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

NAME = "share-count-research"
MAX_CALLS = 40
MAX_CHARS = 240_000
PER_COMPANY = 8
SPLITS = [
    {
        "key_date": "2024-02-01",
        "effective_date": "2024-02-01",
        "ratio_from": 1.0,
        "ratio_to": 2.0,
        "label": "2-for-1 forward split",
        "status": "confirmed",
        "sec_accession": "0000000001-24-000003",
        "sec_document": "split-8k.htm",
    }
]


def _company() -> dict:
    page = afx.company(open_findings=1)
    page["shares"]["awaiting"][
        "filing_accession"
    ] = fc.ANNUAL  # the candidate's filing is in the cache
    page["shares"]["awaiting"]["shares"] = float(fc.COUNT_DIGITS)
    page["shares"]["vendor_check"] = afx.vendor_check()
    page["splits"] = SPLITS
    return page


def _run_the_plan(cache, arguments: dict[str, str]):
    api = FakeApi(me_role="super_admin", company=_company(), filing_cache=cache)
    spent: list[tuple[str, int]] = []

    async def steps(session):
        listed = {p.name for p in (await session.list_prompts()).prompts}
        prompt = await session.get_prompt(NAME, arguments)
        read = reader(session, spent)
        if "t" not in arguments:
            queue = await read("get_shared_facts", section="shares_outstanding")  # 1
            await read("get_shared_facts", section="audit_findings")
            ticker = queue["items"][0]["ticker"]
        else:
            ticker = arguments["t"]
        company = await read(  # 2
            "get_shared_facts", section="company", t=ticker, fact="shares_outstanding"
        )
        waiting = company["shares"]["awaiting"]
        docs = await read("get_filing_text", accession=waiting["filing_accession"])  # 3
        document = next(d["name"] for d in docs["documents"] if d["text"])
        found = await read(
            "get_filing_text",
            accession=waiting["filing_accession"],
            document=document,
            find=str(int(waiting["shares"])),
        )
        window = await read(
            "get_filing_text",
            accession=waiting["filing_accession"],
            document=document,
            at=found["matches"][0]["at"],
        )
        hit = company["shares"]["vendor_check"]["filing_search"]["hits"][0]
        elsewhere = await read("get_filing_text", accession=hit["accession"])
        return listed, prompt.messages[0].content.text, company, found, window, elsewhere

    listed, prompt, company, found, window, elsewhere = run_in_process(api, steps)
    return listed, prompt, company, found, window, elsewhere, spent, api.requests


@pytest.fixture
def cache(tmp_path):
    return fc.build(tmp_path)


def test_the_research_plan_for_one_company_costs_at_most_eight_calls(cache):
    listed, prompt, company, found, window, elsewhere, spent, requests = _run_the_plan(
        cache, {"t": "TK01"}
    )
    assert NAME in listed
    assert tools_called(spent) == ["get_shared_facts"] + ["get_filing_text"] * 4
    check_the_spend(spent, calls=PER_COMPANY, chars=PER_COMPANY * 8_000)
    print("share-count-research cost:", len(spent), "calls,", sum(n for _, n in spent), "chars")
    check_the_prompt(NAME, prompt, tool="get_filing_text", calls=MAX_CALLS, chars=MAX_CHARS)
    assert prompt.startswith("Share-count research for TK01: ")
    # what the report needs is in those reads: the evidence on the company page, the count where the filing prints
    # it, and the window around it
    shares = company["shares"]
    assert shares["vendor_check"]["filing_search"]["hits"]
    assert company["findings"]["open_total"] == 1
    assert company["splits"] == [{k: SPLITS[0][k] for k in company["splits"][0]}]
    assert company["splits_total"] == 1
    assert found["matches_total"] == fc.COUNT_TIMES
    assert window["window"]["text"][
        found["matches"][0]["at"] - window["window"]["start"] :
    ].startswith(fc.COUNT_PRINTED)
    # the hit's filing is not in the cache: answered, and nothing fetched (the fake has no SEC at all)
    assert elsewhere["cached"] is False and "nothing was fetched" in elsewhere["note"]
    assert {m for m, _, _ in requests} == {"GET"}


def test_the_whole_queue_plan_stays_within_the_prompts_budget(cache):
    *_, spent, _ = _run_the_plan(cache, {})
    assert tools_called(spent)[:3] == ["get_shared_facts"] * 3
    check_the_spend(spent, calls=MAX_CALLS, chars=MAX_CHARS)
    # 2 queue reads + at most 4 companies at 8 calls each fits the 40-call cap
    assert 2 + 4 * PER_COMPANY <= MAX_CALLS


def test_the_prompt_states_the_research_standard_and_the_operators_rulings():
    text = " ".join(prompt_file(NAME).split())
    for rule in (
        "Read-only: every click is the steward's.",
        'say "one source"',
        "the filing's quoted words decide",
        "exchangeable into the listed shares are left out",
        'put it under "Decide first" with "rounded" in the doubt column; otherwise leave flagged',
        "Two company filings that agree settle a Massive.com gap just over that.",
        "an absolute gap_pct at or under threshold_pct",
        'a normal Fix of issued minus treasury, labeled "derived", both parts quoted',
        "stored_in_vendor_units = stored_shares / shares_per_ads / split_factor",
        "Use gap_pct as given and never convert again",
        "the comparisons have already divided by shares_per_ads",
        "Close as kept, the note naming the Form 15, 15F or 25 with its date and accession",
        'lookup_ticker(t=<ticker>, section="filings") shows that form',
        "say a deregistration could not be shown",
        "never build a URL",
        "a larger batch is several runs",
        "a spaced match may be two table cells",
        "A finding on a count since replaced by a standing Approve or Fix: Close as fixed.",
        "Leave flagged, with the numbers",
        "holding only rows to click as written",
        '"Decide first": every row with any doubt',
    ):
        assert rule in text, rule
    assert text.index('"Decide first"') < text.index("holding only rows to click as written")
    # the MCP tools stand in for the shell: no database, container or SEC fetch is named
    for word in ("prod-sql", "docker", "psql", "SELECT", "get_extract", "sec.gov", "1%"):
        assert word not in text, word
    spec = next(s for s in PROMPTS if s.name == NAME)
    assert spec.scope == "steward" and [a[0] for a in spec.arguments] == ["t"]


def test_a_plain_caller_is_not_offered_it_and_the_steward_reads_it_as_a_recipe():
    rendered = check_the_gate(NAME, {"t": "TK01"})
    assert rendered.startswith("Share-count research for TK01: ")
