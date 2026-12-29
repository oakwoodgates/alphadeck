"""The ``price-feed-review`` prompt's call plan, run through the in-process MCP SDK client against a fake API as a
steward (``/auth/me`` answers ``super_admin``): ``get_admin_status`` once, then ``section="price_repairs"`` and its
next page when the first was cut. At most 3 calls and 24,000 characters in all, on a panel of 3 renamed names, 4 never
priced and 2 re-filed under a new CIK, and on one big enough to need the second page. The prompt suggests an Adopt
only for the probe-verified symbol or the recommended CIK; a symbol or a CIK is never the model's. A plain caller is
not offered the prompt, and the steward reads it as a recipe.
"""

from __future__ import annotations

import pytest

pytest.importorskip("mcp")

from tests.agent_tools import admin_fixtures as afx  # noqa: E402
from tests.agent_tools.fake_api import FakeApi  # noqa: E402
from tests.agent_tools.mcp_session import run_in_process  # noqa: E402
from tests.agent_tools.steward_prompts import (  # noqa: E402
    check_the_gate,
    check_the_prompt,
    check_the_spend,
    prompt_file,
    reader,
)

NAME = "price-feed-review"
MAX_CALLS = 3  # the status + the panel's rows + the panel's next page
MAX_CHARS = 24_000  # three replies at the 8,000-character reply budget


def _run_the_plan(**panel: int):
    api = FakeApi(me_role="super_admin", status=afx.status_with_price_repairs(**panel))
    spent: list[tuple[str, int]] = []

    async def steps(session):
        listed = {p.name for p in (await session.list_prompts()).prompts}
        prompt = await session.get_prompt(NAME)
        read = reader(session, spent)
        status = await read("get_admin_status")  # 1
        repairs = await read("get_admin_status", section="price_repairs")  # 2
        more = None
        if repairs["next_cursor"] is not None:  # the panel's rows were cut
            more = await read(  # 3
                "get_admin_status", section="price_repairs", cursor=repairs["next_cursor"]
            )
        return listed, prompt.messages[0].content.text, status, repairs, more

    return (*run_in_process(api, steps), spent)


def test_the_price_feed_review_call_plan_costs_at_most_three_calls_and_24000_characters():
    listed, prompt, status, repairs, more, spent = _run_the_plan()
    assert NAME in listed and more is None and len(spent) == 2
    check_the_spend(spent, calls=MAX_CALLS, chars=MAX_CHARS)
    check_the_prompt(NAME, prompt, tool="get_admin_status", calls=MAX_CALLS, chars=MAX_CHARS)
    assert prompt == prompt_file(NAME) and prompt.startswith("Price feed review: ")
    # the default reply counts what is owed; the section carries each name's evidence and its recommendation
    counts = status["price_repairs"]
    assert (counts["renamed"], counts["unpriceable"], counts["successor"]) == (3, 4, 2)
    assert counts["asof"] == afx.ASOF
    assert repairs["totals"]["renamed"] == 3 and repairs["totals"]["successor"] == 2
    verified, none_verified, unprobed = repairs["renamed"]
    assert verified["recommended"] == "TK01N" and verified["candidates"][0]["verified"] is True
    assert (verified["candidates"][0]["overlap"], verified["candidates"][0]["ratio"]) == (250, 1.0)
    assert none_verified["probed"] is True and none_verified["recommended"] is None
    assert not any(c["verified"] for c in none_verified["candidates"])
    assert unprobed["probed"] is False and unprobed["recommended"] is None
    assert verified["edgar_tickers"] == ["TK01N"] and verified["former_names"]
    assert repairs["unpriceable"][0]["vendor_error"].startswith("404 Not Found")
    # W4-1: a never-priced ADR member's probed candidate rides with both class marks, nothing recommended
    adr = repairs["unpriceable"][0]
    assert adr["member_class"] == "adr" and adr["probed"] is True and adr["recommended"] is None
    (cand,) = adr["candidates"]
    assert (cand["symbol"], cand["listing_class"], cand["bars"]) == ("TKTAF", "ordinary", 240)
    assert cand["last_bar"] == "2026-11-05"
    # W4-2: a deregistered never-priced name rides with its Form 15 and the 8-K event's SEC item titles; the
    # EDGAR links and item codes stay on the Admin panel (the reply budget)
    dereg = repairs["unpriceable"][1]["deregistered"]
    assert dereg == {
        "form": "15-12G",
        "filed": "2026-10-20",
        "accession": "0000000021-26-000052",
        "events": [
            {
                "form": "8-K",
                "filed": "2026-10-14",
                "accession": "0000000021-26-000051",
                "item_titles": [
                    "Completion of Acquisition or Disposition of Assets",
                    "Material Modification to Rights of Security Holders",
                    "Changes in Control of Registrant",
                ],
            }
        ],
    }
    assert counts["deregistered"] == 1
    # W6-4: Massive.com's reference evidence rides each row whole (a delisted renamed name; a 404 never-priced one)
    assert verified["massive_ref"]["active"] is False
    assert verified["massive_ref"]["delisted_utc"] == "2026-11-03"
    assert repairs["unpriceable"][2]["massive_ref"] == {"read_on": "2026-11-05", "listed": False}
    assert "massive_ref" not in none_verified  # nothing Massive.com stated: no block
    ok_row, ambiguous = repairs["successor"]
    assert ok_row["recommended"] == ok_row["candidates"][0]["cik"]
    assert ok_row["candidates"][0]["identity_read"] is True and ok_row["stored_cik"]
    assert ambiguous["recommended"] is None and len(ambiguous["candidates"]) == 2
    assert repairs["probe_evaluated"] is True and repairs["probe_error"] is None
    assert repairs["successor_error"] is None


def test_a_failed_automatic_adoption_is_counted_and_rides_the_first_page():
    body = afx.status_with_price_repairs(renamed=8, unpriceable=9, successor=4)
    failed = {
        "security_id": afx.uid("repair", "auto-adopt", 1),
        "ticker": "TK01N",
        "from_symbol": "TK01",
        "symbol": "TK01N",
        "reason": "OperationalError",
    }
    body["price_repairs"].update(
        auto_adopt_failed=[failed], auto_adopt_error="InterfaceError", auto_adopt_unreadable=1
    )
    api = FakeApi(me_role="super_admin", status=body)

    async def steps(session):
        read = reader(session, [])
        return (
            await read("get_admin_status"),
            await read("get_admin_status", section="price_repairs"),
        )

    status, repairs = run_in_process(api, steps)
    counts = status["price_repairs"]
    assert (counts["auto_adopt_failed"], counts["auto_adopt_error"]) == (1, "InterfaceError")
    assert repairs["next_cursor"] is not None and repairs["auto_adopt_failed"] == [failed]
    assert (repairs["auto_adopt_error"], repairs["auto_adopt_unreadable"]) == ("InterfaceError", 1)
    assert "auto_adopt_failed" in prompt_file(NAME)


def test_the_predecessor_rows_ride_the_count_and_the_section_with_their_evidence():
    """S31 — the successor issuers with no linked predecessor: one recommended, one unknown (the steward types
    the CIK), counted in the default reply and paged in the section like every other list."""
    listed, prompt, status, repairs, more, spent = _run_the_plan(
        renamed=1, unpriceable=1, successor=1, closed=0, predecessor=2
    )
    check_the_spend(spent, calls=MAX_CALLS, chars=MAX_CHARS)
    assert status["price_repairs"]["predecessor"] == 2 and repairs["totals"]["predecessor"] == 2
    rows = repairs["predecessor"] + (more["predecessor"] if more else [])
    linkable, unknown = rows
    assert linkable["recommended"] == linkable["candidates"][0]["cik"]
    assert linkable["candidates"][0]["qualifies"] is True
    assert linkable["candidates"][0]["deregistrations"][0]["form"] == "15-12B"
    assert linkable["succession_filings"][0]["form"] == "8-K12B"
    assert unknown["recommended"] is None and unknown["candidates"] == []
    assert "Link predecessor <recommended>" in prompt


def test_a_cut_panel_is_read_to_its_next_page_within_the_budget():
    listed, prompt, status, repairs, more, spent = _run_the_plan(
        renamed=8,
        unpriceable=9,
        successor=4,  # W6-4: two rows carry Massive.com evidence (was 10 never priced)
    )
    assert repairs["next_cursor"] is not None and more is not None and len(spent) == 3
    check_the_spend(spent, calls=MAX_CALLS, chars=MAX_CHARS)
    print("price-feed-review cost:", len(spent), "calls,", sum(n for _, n in spent), "chars", spent)
    seen = {k: len(repairs[k]) + len(more[k]) for k in ("renamed", "unpriceable", "successor")}
    assert seen == {"renamed": 8, "unpriceable": 9, "successor": 4}  # none lost between the pages
    assert more["next_cursor"] is None


def test_the_prompt_suggests_only_the_probe_verified_symbol_and_the_recommended_cik():
    text = prompt_file(NAME)
    for needle in (
        "Adopt <recommended>",
        "probe-verified",
        "Set price symbol",
        "Acknowledge",
        "remove it in the basket editor",
        "Adopt CIK",
        "identity_read",
        "member_class",
        "listing_class",
        "the classes differ",
        "Admin > Price feed repairs",
        "propose none",
        "a deregistered name: suggest removing it in the basket editor, quoting the form, date and item "
        "titles",
        "massive_ref",  # W6-4: Massive.com's reference evidence, quoted as the vendor's
    ):
        assert needle in text, needle


def test_the_price_feed_review_recipe_is_the_prompt_and_a_plain_principal_is_refused():
    assert check_the_gate(NAME, {}).startswith("Price feed review: ")


def test_the_predecessor_rows_count_apart_by_state():
    """S31 relevance — ``get_admin_status`` counts the predecessor rows by state, never one total: owed (a
    wrong-direction row is owed), quiet by the rules, and the steward's "No link needed"; each row counts once.
    """
    from agent_tools.views.admin.status import _predecessor_counts

    body = afx.status_with_price_repairs(
        predecessor=2, predecessor_states=("stale", "own", "acked", "wrong")
    )
    assert _predecessor_counts(body["price_repairs"]["predecessor"]) == {
        "predecessor": 3,  # two owed + the wrong-direction row
        "predecessor_wrong_direction": 1,
        "predecessor_linked_rows": 0,
        "predecessor_acknowledged": 1,
        "predecessor_quiet": 2,
    }
