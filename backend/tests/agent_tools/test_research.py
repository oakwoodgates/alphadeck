"""The research-stage tools (``get_triage``, ``get_onboarding``; ``get_discovery`` and ``get_extract`` follow): sizes, cursor
walks, narrowings, rejections, the wire-key guard and the purity of the views. Synthetic fixtures at the MEASURED sizes
(``research_fixtures.py``); the server through the official SDK client against the fake API.
"""

from __future__ import annotations

import ast
import asyncio
import copy
import importlib
import json
from pathlib import Path

import pytest

pytest.importorskip("mcp")

from mcp.client.client import Client  # noqa: E402

from agent_tools import server as server_mod  # noqa: E402
from agent_tools.budget import size  # noqa: E402
from agent_tools.client import ApiClient  # noqa: E402
from agent_tools.views import research as research_pkg  # noqa: E402
from agent_tools.views.research import build_studio as build_studio_view  # noqa: E402
from agent_tools.views.research import discovery as discovery_view  # noqa: E402
from agent_tools.views.research import extract as extract_view  # noqa: E402
from agent_tools.views.research import onboarding as onboarding_view  # noqa: E402
from agent_tools.views.research import playbooks as playbooks_view  # noqa: E402
from agent_tools.views.research import triage as triage_view  # noqa: E402
from agent_tools.views.research.common import ResearchRequest, ViewError  # noqa: E402
from domain.thesis import BENCH_LABEL, CONTEXT_LABEL, ETFS_LABEL  # noqa: E402
from tests.agent_tools import research_fixtures as rfx  # noqa: E402
from tests.agent_tools.fake_api import FakeApi  # noqa: E402

BUDGET = 8_000
THESIS = {"id": rfx.THESIS_ID, "name": "Thesis 01 synthetic theme card"}
SILENT = [CONTEXT_LABEL, ETFS_LABEL, BENCH_LABEL]


def run(api: FakeApi | None, body):
    async def go():
        client = ApiClient("http://127.0.0.1:8001", transport=(api or FakeApi()).transport())
        try:
            async with Client(server_mod.build_server(lambda: client)) as session:
                return await body(session)
        finally:
            await client.aclose()

    return asyncio.run(go())


def call(tool: str, **args):
    """One tool call through the server; returns the structured reply (asserted within the 8,000 budget)."""

    async def body(session):
        return await session.call_tool(tool, args)

    result = run(FakeApi(), body)
    assert not result.is_error, result.content[0].text
    assert len(result.content[0].text) <= BUDGET, (tool, args, len(result.content[0].text))
    return result.structured_content


def failure(tool: str, api: FakeApi | None = None, **args) -> dict:
    async def body(session):
        return await session.call_tool(tool, args)

    result = run(api or FakeApi(), body)
    assert result.is_error, result.content[0].text
    return json.loads(result.content[0].text)


def walk(tool: str, list_key: str, **args) -> tuple[list, int]:
    """Every row of one list across the cursor pages of one read, and the number of pages."""
    rows: list = []
    cursor, pages = 0, 0
    while cursor is not None:
        reply = call(tool, **args, **({"cursor": cursor} if cursor else {}))
        rows.extend(reply[list_key])
        pages += 1
        assert pages < 200, "cursor never ended"
        cursor = reply["next_cursor"]
        if cursor is not None:
            assert reply["next_cursor_for"] == list_key
    return rows, pages


TRIAGE = {"thesis": rfx.THESIS_ID, "asof": rfx.ASOF}
SCORED = rfx.scored()
MEMBERS = SCORED["members"]
VALUES = rfx.thesis_values()
AWAITING = rfx.AWAITING_SHARES | rfx.NOT_EXTRACTED_CASH  # cash-generative is not missing


# --- get_triage --------------------------------------------------------------------------------------------------------


def test_triage_default_carries_the_funnel_the_counts_and_the_first_rows_in_the_api_order():
    reply = call("get_triage", **TRIAGE)
    assert reply["thesis"] == THESIS and reply["asof"] == rfx.ASOF and reply["source"] == "live"
    assert [s["label"] for s in reply["segments"]] == [s["label"] for s in SCORED["segments"]]
    assert [s["silent"] for s in reply["segments"]] == [False] * 4 + [True] * 3
    sizes = {s["label"]: s["members_total"] for s in reply["segments"]}
    assert list(sizes.values()) == list(rfx.MEMBER_COUNTS)
    assert sum(s["awaiting"] for s in reply["segments"]) == len(AWAITING)
    assert sum(s["needs_purity"] for s in reply["segments"]) == len(rfx.NO_PURITY)
    assert all("confirmed" not in s and "unconfirmed" not in s for s in reply["segments"])
    assert reply["counts"] == {
        "members_total": 79,
        "silent_rows": 30,
        "awaiting_members": len(AWAITING),
        "needs_purity_members": len(rfx.NO_PURITY),
        "thin_price_history": 1,
        "price_feed_limitation": 1,
    }
    assert reply["values_asof"] == triage_view.VALUES_ASOF  # the values are today's, not the asof's
    shown = reply["members"]
    assert [m["ticker"] for m in shown] == [m["ticker"] for m in MEMBERS[: len(shown)]]
    assert reply["members_total"] == 79 and reply["next_cursor"] == len(shown)
    assert reply["sections"] == {
        "member": "t",
        "segment": "segment",
        "awaiting": None,
        "needs_purity": None,
        "silent": None,
    }
    assert all(s["descriptor"] == s["descriptor"][:80] for s in reply["segments"])


def test_triage_rows_copy_the_meters_and_the_sources():
    row = call("get_triage", **TRIAGE)["members"][0]
    api = MEMBERS[0]
    assert row["meters"] == {
        "purity": api["purity"]["pips"],
        "runway": api["runway"]["pips"],
        "catalysts": api["catalysts"]["pips"],
        "dilution": api["dilution"]["pips"],
        "market_cap": api["market_cap"]["value"],
    }
    assert "unconfirmed_estimates" not in row and row["fit"] == api["fit"]
    assert "ratified" in row["sources"] and row["sources"][0] == "ratified"
    assert len(row["sources"]) == len(set(row["sources"]))  # distinct
    assert "instrument_kind" not in row and "thin_price_history" not in row
    assert len(row["name"]) <= 30


def test_triage_default_cursor_walks_all_79_members_in_at_most_five_pages_in_the_api_order():
    rows, pages = walk("get_triage", "members", **TRIAGE)
    assert pages <= 5, pages  # each row carries its two shared values' words since W5d
    assert [r["ticker"] for r in rows] == [m["ticker"] for m in MEMBERS]
    # the funnel and the counts ride the first page only
    second = call("get_triage", **TRIAGE, cursor=20)
    assert "segments" not in second and "counts" not in second


@pytest.mark.parametrize(
    ("section", "args", "expected"),
    [
        ("awaiting", {}, [m for i, m in enumerate(MEMBERS) if i in AWAITING]),
        ("needs_purity", {}, [m for i, m in enumerate(MEMBERS) if i in rfx.NO_PURITY]),
        ("silent", {}, [m for m in MEMBERS if m["segment"] in SILENT]),
        (
            "segment",
            {"segment": "Segment 04"},
            [m for m in MEMBERS if m["segment"] == "Segment 04"],
        ),
    ],
)
def test_triage_list_sections_hold_only_their_rows_and_page_to_the_end(section, args, expected):
    rows, _ = walk("get_triage", "members", **TRIAGE, section=section, **args)
    assert [r["ticker"] for r in rows] == [m["ticker"] for m in expected]
    if section == "awaiting":
        assert all(
            "awaiting_steward" in (r["values"]["shares"]["state"], r["values"]["cash"]["state"])
            or r["values"]["cash"]["state"] == "no_value"
            for r in rows
        )
    reply = call("get_triage", **TRIAGE, section=section, **args)
    assert reply["section"] == section and reply["members_total"] == len(expected)


def test_triage_segment_narrows_the_default_too():
    reply = call("get_triage", **TRIAGE, segment="Segment 02")
    assert reply["narrowed"] == {"segment": "Segment 02"} and reply["members_total"] == 5
    assert {m["segment"] for m in reply["members"]} == {"Segment 02"}
    assert len(reply["segments"]) == 7  # the funnel stays whole


def test_triage_member_section_holds_every_meters_provenance_and_cuts_long_detail():
    payload = copy.deepcopy(SCORED)
    long_note = "x" * 450
    payload["members"][0]["purity"]["provenance"][0]["detail"]["note"] = long_note
    req = ResearchRequest(thesis=THESIS, asof=rfx.ASOF, section="member", t="tk01")
    reply = triage_view.view(payload, req)
    (member,) = reply["members"]
    assert member["ticker"] == "TK01" and member["security_id"] == MEMBERS[0]["security_id"]
    for meter in triage_view.METERS:
        got = member[meter]["provenance"]
        want = MEMBERS[0][meter]["provenance"]
        assert [(p["source"], p["ref"], p["url"]) for p in got] == [
            (p["source"], p["ref"], p["url"]) for p in want
        ]
    note = member["purity"]["provenance"][0]["detail"]
    assert note["note"] == long_note[:200] and note["note_total_chars"] == 450
    assert size(reply) <= BUDGET
    served = call("get_triage", **TRIAGE, section="member", t="TK02")
    assert served["members"][0]["ticker"] == "TK02" and served["next_cursor"] is None


def test_triage_row_flags_appear_only_when_they_hold():
    payload = copy.deepcopy(SCORED)
    payload["members"][33]["instrument_kind"] = "etf"
    rows = []
    for label in ("Segment 04", BENCH_LABEL):
        req = ResearchRequest(thesis=THESIS, asof=rfx.ASOF, section="segment", segment=label)
        rows += triage_view.view(payload, req)["members"]
    by_ticker = {m["ticker"]: m for m in rows}
    assert by_ticker["TK34"]["instrument_kind"] == "etf" and by_ticker["TK34"]["thin_price_history"]
    assert by_ticker["TK62"]["price_feed_limitation"]
    healthy = by_ticker["TK28"]
    assert not {"instrument_kind", "thin_price_history", "price_feed_limitation"} & set(healthy)


def test_triage_never_sorts_the_api_order_rules():
    payload = copy.deepcopy(SCORED)
    payload["members"] = list(reversed(payload["members"]))
    reply = triage_view.view(
        payload, ResearchRequest(thesis=THESIS, asof=rfx.ASOF, section="silent")
    )
    expected = [m["ticker"] for m in payload["members"] if m["segment"] in SILENT]
    assert [m["ticker"] for m in reply["members"]][:3] == expected[:3]


def test_triage_a_member_segment_the_api_list_omits_still_gets_a_funnel_entry():
    payload = copy.deepcopy(SCORED)
    payload["members"][0]["segment"] = "Discovered"
    funnel = triage_view.view(payload, ResearchRequest(thesis=THESIS, asof=rfx.ASOF))["segments"]
    assert funnel[-1]["label"] == "Discovered" and funnel[-1]["members_total"] == 1


def test_triage_an_unknown_segment_or_ticker_is_invalid_arguments_naming_the_labels():
    err = failure("get_triage", **TRIAGE, segment="Segment 99")
    assert err["code"] == "invalid_arguments" and "Segment 01" in err["message"]
    err = failure("get_triage", **TRIAGE, section="member", t="NOPE")
    assert err["code"] == "invalid_arguments" and "NOPE" in err["message"]


@pytest.mark.parametrize(
    ("args", "expect"),
    [
        ({"section": "member"}, "section=member of `get_triage` needs t (a member's ticker"),
        ({"section": "segment"}, "section=segment of `get_triage` needs segment (a link label"),
        (
            {"section": "nope"},
            "Unknown section 'nope'; `get_triage` has: member, segment, awaiting, needs_purity, silent.",
        ),
        ({"asof": "2026-02-30"}, "asof is not a real calendar date."),
        ({"asof": "yesterday"}, "asof takes a date as YYYY-MM-DD"),
    ],
)
def test_triage_rejections_name_the_rule_before_any_request(args, expect):
    api = FakeApi()
    err = failure("get_triage", api, **{"thesis": rfx.THESIS_ID, **args})
    assert err["code"] == "invalid_arguments" and err["retryable"] is False
    assert expect in err["message"], err["message"]
    assert api.requests == [], api.requests


def test_triage_unknown_thesis_and_the_scored_read_is_dated():
    err = failure("get_triage", thesis="no such card", asof=rfx.ASOF)
    assert err["code"] == "unknown_thesis"
    api = FakeApi()
    call_args = {"thesis": rfx.THESIS_ID, "asof": rfx.ASOF}

    async def body(session):
        return await session.call_tool("get_triage", call_args)

    run(api, body)
    scored = [r for r in api.requests if r[1].endswith("/scored")]
    assert len(scored) == 1 and scored[0][2] == {"asof": rfx.ASOF}
    # the shared values are read once, current: the user read takes no asof
    values = [r for r in api.requests if r[1].startswith("/platform-values/")]
    assert [(r[1], r[2]) for r in values] == [(f"/platform-values/theses/{rfx.THESIS_ID}", {})]


def test_triage_rows_carry_each_shared_values_state_in_words_and_never_a_figure():
    rows, _ = walk("get_triage", "members", **TRIAGE)
    by_ticker = {r["ticker"]: r for r in rows}
    awaiting = by_ticker[MEMBERS[1]["ticker"]][
        "values"
    ]  # i = 1: its share count awaits the steward
    assert awaiting["shares"] == {"state": "awaiting_steward", "words": "Awaiting the steward"}
    shown = by_ticker[MEMBERS[0]["ticker"]]["values"]  # i = 0: shown, a newer filing pending
    assert shown["shares"] == {
        "state": "from_filing",
        "words": "From the filing",
        "pending": "A newer filing (dated Sep 30, 2026) is awaiting the steward",
    }
    generative = by_ticker[MEMBERS[4]["ticker"]]
    assert generative["values"]["cash"]["state"] == "no_value"
    assert MEMBERS[4]["ticker"] not in {
        r["ticker"] for r in walk("get_triage", "members", **TRIAGE, section="awaiting")[0]
    }  # "runway does not apply" is not missing
    for r in rows:  # the state and its words only: no figure, no setter, no email
        for v in r["values"].values():
            assert set(v) <= {"state", "words", "pending"}
            assert "@" not in json.dumps(v)


def test_triage_without_the_values_read_still_answers_the_meters():
    reply = triage_view.view(SCORED, ResearchRequest(thesis=THESIS, asof=rfx.ASOF))
    assert "values_asof" not in reply and all("values" not in m for m in reply["members"])
    assert reply["counts"]["awaiting_members"] == 0


def test_triage_omitted_asof_reads_the_apis_current_night():
    api = FakeApi()

    async def body(session):
        return await session.call_tool("get_triage", {"thesis": rfx.THESIS_ID})

    result = run(api, body)
    assert result.structured_content["asof"] == rfx.ASOF
    assert [r[1] for r in api.requests][0] == "/clock"


# --- get_onboarding ----------------------------------------------------------------------------------------------------

ONBOARDING = rfx.onboarding()


def test_onboarding_default_carries_counts_window_and_the_first_names_within_budget():
    reply = call("get_onboarding", thesis=rfx.THESIS_ID)
    assert reply["thesis"] == THESIS and reply["asof"] is None and reply["source"] == "live"
    for key in ("counts", "window", "stalled", "paused", "history_legs", "last_run"):
        assert reply[key] == ONBOARDING[key], key
    # M6: the reply says parked is part of queued + in_progress and a parked name is never stalled
    assert "never stalled" in reply["counts_note"] and "part of queued" in reply["counts_note"]
    assert reply["pending_total"] == 3 and len(reply["pending"]) == 3
    assert reply["recent_done_total"] == 20 and len(reply["recent_done"]) == 5
    assert [n["ticker"] for n in reply["pending"]] == [n["ticker"] for n in ONBOARDING["pending"]]
    assert [n["ticker"] for n in reply["recent_done"]] == [
        n["ticker"] for n in ONBOARDING["recent_done"][:5]
    ]
    failed = reply["pending"][2]
    assert failed["status"] == "failed" and failed["attempts"] == 3
    assert len(failed["last_error"]) == 120 and failed["last_error_total_chars"] > 120
    assert set(reply["recent_done"][0]) == {"ticker", "finished_at", "legs_done"}
    assert reply["next_cursor"] is None and reply["sections"] == {
        "pending": None,
        "recent_done": None,
    }


def test_onboarding_a_parked_name_says_parked_on_the_per_card_read_too():
    payload = copy.deepcopy(ONBOARDING)
    parked = payload["pending"][1]  # the in-progress name; its card was removed since
    parked.update(in_live_basket=False, parked=True)
    brief = onboarding_view.view(payload, ResearchRequest(thesis=THESIS))
    assert [(n["ticker"], n["parked"]) for n in brief["pending"]] == [
        (payload["pending"][0]["ticker"], False),
        (parked["ticker"], True),
        (payload["pending"][2]["ticker"], False),
    ]
    full = onboarding_view.view(payload, ResearchRequest(thesis=THESIS, section="pending"))
    assert [n["parked"] for n in full["pending"]] == [False, True, False]


@pytest.mark.parametrize("section", ["pending", "recent_done"])
def test_onboarding_sections_page_the_full_lists_to_the_end(section):
    rows, _ = walk("get_onboarding", section, thesis=rfx.THESIS_ID, section=section)
    assert [r["security_id"] for r in rows] == [n["security_id"] for n in ONBOARDING[section]]
    reply = call("get_onboarding", thesis=rfx.THESIS_ID, section=section)
    assert reply[f"{section}_total"] == len(ONBOARDING[section])


def test_onboarding_a_long_list_continues_by_cursor_without_gaps():
    payload = copy.deepcopy(ONBOARDING)
    payload["recent_done"] = payload["recent_done"] * 4  # 80 names of 431 characters
    cursor, seen, pages = 0, [], 0
    while cursor is not None:
        reply = onboarding_view.view(
            payload,
            ResearchRequest(thesis=THESIS, section="recent_done", cursor=cursor),
        )
        assert size(reply) <= BUDGET
        seen.extend(reply["recent_done"])
        cursor, pages = reply["next_cursor"], pages + 1
        assert pages < 50
    assert len(seen) == 80 and pages > 1


def test_onboarding_rejections_name_the_rule_before_any_request():
    api = FakeApi()
    err = failure("get_onboarding", api, thesis=rfx.THESIS_ID, section="nope")
    assert err["code"] == "invalid_arguments"
    assert "Unknown section 'nope'; `get_onboarding` has: pending, recent_done." in err["message"]
    assert api.requests == []
    assert failure("get_onboarding", thesis="no such card")["code"] == "unknown_thesis"


def test_onboarding_view_rejects_an_unknown_section_if_the_server_check_were_skipped():
    with pytest.raises(ViewError):
        onboarding_view.view(ONBOARDING, ResearchRequest(thesis=THESIS, section="nope"))


# --- get_discovery -----------------------------------------------------------------------------------------------------

RUN = rfx.build_run()
ROWS = RUN["candidates"]
BOUND = [c for c in ROWS if c["state"] != "unresolved"]
DISCOVERY = {"thesis": rfx.THESIS_ID}


def by_sub_tier(rows):
    return {s: sum(1 for c in rows if c["sub_tier"] == s) for s in build_studio_view.SUB_TIERS}


def test_discovery_default_carries_the_report_the_counts_and_the_first_page_of_rows():
    reply = call("get_discovery", **DISCOVERY)
    assert reply["thesis"] == THESIS and reply["asof"] is None and reply["source"] == "live"
    # the Build Studio runs only, newest first; the legacy Workbench draft is counted, never read
    assert [r["run_id"] for r in reply["runs"]] == [rfx.BUILD_RUN_ID, rfx.BUILD_RUN_SMALL_ID]
    assert reply["runs_total"] == 2 and reply["legacy_runs"] == 1
    run_ = reply["run"]
    assert run_["run_id"] == rfx.BUILD_RUN_ID and run_["scope_segment"] is None
    assert run_["signal_hit_cap"] == 400 and run_["broad_hit_cap"] == 100
    report = run_["report"]
    assert report["efts_pages_ok"] == 1_296 and report["efts_pages_attempted"] == 1_301
    assert report["capped_terms"] == rfx.CAPPED_TERMS  # the lists whole: the visibility rule
    assert report["empty_terms"] == rfx.EMPTY_TERMS
    assert report["efts_failed_terms"] == rfx.FAILED_TERMS
    assert report["failed_nets"] == RUN["report"]["failed_nets"]
    assert report["etf_unread"] == RUN["report"]["etf_unread"]
    for key in (
        "efts_unbound_count",
        "fund_unbound_count",
        "fund_no_symbol_count",
        "corpus_no_id_count",
        "tail_unbulleted_count",
        "tail_left_out_count",
        "grounding_skipped_count",
        "business_text_unread",
    ):
        assert report[key] == RUN["report"][key], key
    assert report["tail_sweep_status"] == "ran" and report["tail_unparsed_count"] == 2
    for key in ("tail_unparsed_lines", "tail_unbulleted_lines", "tail_left_out_lines"):
        assert key not in report  # section=report carries them
    counts = reply["counts"]
    assert counts["candidates_total"] == 600 and counts["unresolved"] == rfx.RUN_UNRESOLVED
    assert counts["by_sub_tier"] == rfx.RUN_SUB_TIERS
    assert counts["off_thesis"] == rfx.RUN_OFF_THESIS
    assert counts["ungrounded"] == sum(1 for c in BOUND if not c["grounded"])
    assert counts["no_cik"] == sum(1 for c in BOUND if c["cik"] is None) > 0
    assert counts["by_source"]["tail_sweep"] == sum(
        1 for c in ROWS if "tail_sweep" in c["discovery_sources"]
    )
    segments = {s["label"]: s for s in reply["segments"]}
    assert discovery_view.NO_SEGMENT in segments
    for label, s in segments.items():
        rows = [c for c in ROWS if label in (c["proposed_segments"] or [discovery_view.NO_SEGMENT])]
        assert s["candidates_total"] == len(rows)
        assert s["off_thesis"] == sum(1 for c in rows if c["off_thesis"])
    first = reply["candidates"][0]
    assert (
        first["company_name"] == ROWS[0]["company_name"][:30]
        and first["ticker"] == ROWS[0]["ticker"]
    )
    assert first["cik"] == ROWS[0]["cik"] and first["sub_tier"] == ROWS[0]["sub_tier"]
    assert reply["candidates_total"] == 600 and reply["next_cursor_for"] == "candidates"
    assert reply["sections"] == {
        "candidate": "t",
        "unresolved": None,
        "report": None,
        "terms": None,
    }


def test_discovery_rows_cut_the_terms_and_flag_only_the_exceptions():
    rows, pages = walk("get_discovery", "candidates", **DISCOVERY)
    assert len(rows) == 600 and pages < 60
    assert [r["company_name"] for r in rows] == [c["company_name"][:30] for c in ROWS]
    wide = next(i for i, c in enumerate(BOUND) if len(c["matched_broad_terms"]) > 3)
    assert len(rows[wide]["matched_broad_terms"]) == 3
    assert rows[wide]["matched_broad_terms_total"] == len(BOUND[wide]["matched_broad_terms"])
    plain = next(i for i, c in enumerate(BOUND) if not c["off_thesis"] and c["grounded"])
    assert not {"off_thesis", "grounded"} & set(rows[plain])
    assert sum(1 for r in rows if r.get("off_thesis")) == rfx.RUN_OFF_THESIS
    assert sum(1 for r in rows if r.get("grounded") is False) == sum(
        1 for c in BOUND if not c["grounded"]
    )
    later = call("get_discovery", **DISCOVERY, cursor=30)
    assert "segments" not in later and "counts" not in later and "runs" not in later
    assert later["run"] == {"run_id": rfx.BUILD_RUN_ID}  # a continuation names the run it walks


@pytest.mark.parametrize(
    "args",
    [
        {"sub_tier": "1a"},
        {"sub_tier": "3c"},
        {"segment": "Segment 03"},
        {"sub_tier": "2a", "segment": "segment 02"},
    ],
)
def test_discovery_sub_tier_and_segment_narrow_the_rows(args):
    rows, _ = walk("get_discovery", "candidates", **DISCOVERY, **args)
    label = {"segment 02": "Segment 02"}.get(args.get("segment"), args.get("segment"))
    want = [
        c
        for c in BOUND
        if c["sub_tier"] == args.get("sub_tier", c["sub_tier"])
        and (label is None or label in c["proposed_segments"])
    ]
    assert [r["company_name"] for r in rows] == [c["company_name"][:30] for c in want]
    if "sub_tier" in args and "segment" not in args:
        assert len(rows) == rfx.RUN_SUB_TIERS[args["sub_tier"]]
    reply = call("get_discovery", **DISCOVERY, **args)
    assert reply["narrowed"] == args and reply["candidates_total"] == len(want)
    # a slice's first page names the run and counts the slice; the whole report and segments stay behind
    assert reply["run"] == {"run_id": rfx.BUILD_RUN_ID, "written_at": RUN["written_at"]}
    assert reply["counts"]["candidates_total"] == len(want)
    assert sum(reply["counts"]["by_sub_tier"].values()) == len(want)
    assert "segments" not in reply and "report" not in reply["run"]
    assert "section=report" in reply["more"]


def test_discovery_unresolved_section_lists_every_unbound_name_with_its_line():
    rows, _ = walk("get_discovery", "unresolved", **DISCOVERY, section="unresolved")
    source = [c for c in ROWS if c["state"] == "unresolved"]
    assert len(rows) == rfx.RUN_UNRESOLVED == len(source)
    assert [r["company_name"] for r in rows] == [c["company_name"] for c in source]
    for row, c in zip(rows, source, strict=True):
        assert row["tail_sweep_line"] == c["tail_sweep_line"]
        assert row["tail_sweep_role"] == c["tail_sweep_role"]
        assert row["tail_sweep_listing"] == c["tail_sweep_listing"]
        assert row["discovery_sources"] == ["tail_sweep"]


def test_discovery_candidate_section_reads_one_row_in_full_by_ticker_name_or_cik():
    target = next(
        c
        for c in BOUND
        if c["off_thesis"] and c["est_purity_pct"] is not None and c["quote"] is not None
    )
    by_ticker = call("get_discovery", **DISCOVERY, section="candidate", t=target["ticker"].lower())
    (got,) = by_ticker["candidates"]
    for key in (
        "security_id",
        "cik",
        "sub_tier",
        "matched_terms",
        "matched_signal_terms",
        "matched_broad_terms",
        "sample_filings",
        "off_thesis_reason",
        "est_purity_pct",
        "est_purity_source_url",
    ):
        assert got[key] == target[key], key
    assert got["quote"] == target["quote"] and got["fit_summary"] == target["fit_summary"]
    by_name = call(
        "get_discovery", **DISCOVERY, section="candidate", t=target["company_name"].upper()
    )
    assert by_name["candidates"][0]["ticker"] == target["ticker"]
    by_cik = call("get_discovery", **DISCOVERY, section="candidate", t=target["cik"].lstrip("0"))
    assert by_cik["candidates"][0]["ticker"] == target["ticker"]
    unresolved = next(
        c
        for c in ROWS
        if c["state"] == "unresolved" and c["ticker"] is None and c["tail_sweep_line"]
    )
    nameless = call("get_discovery", **DISCOVERY, section="candidate", t=unresolved["company_name"])
    assert nameless["candidates"][0]["tail_sweep_line"] == unresolved["tail_sweep_line"]


def test_discovery_report_section_carries_the_unread_lines_and_the_rows_behind_each_flagged_term():
    reply = call("get_discovery", **DISCOVERY, section="report")
    report = reply["report"]
    assert report["capped_terms"] == rfx.CAPPED_TERMS
    for key in ("tail_unparsed_lines", "tail_unbulleted_lines", "tail_left_out_lines"):
        assert report[key] == RUN["report"][key] and report[key], key
    hits = reply["term_hits"]
    for kind, terms in (
        ("capped", rfx.CAPPED_TERMS),
        ("empty", rfx.EMPTY_TERMS),
        ("failed", rfx.FAILED_TERMS),
    ):
        assert [h["term"] for h in hits[kind]] == terms
        for h in hits[kind]:
            assert h["candidates"] == sum(1 for c in ROWS if h["term"] in c["matched_terms"])
    assert all(h["candidates"] == 0 for h in hits["empty"] + hits["failed"])


def test_discovery_terms_section_lists_the_runs_own_term_set_and_keeps_zero_hit_terms():
    api = FakeApi()

    async def body(session):
        return await session.call_tool("get_discovery", {**DISCOVERY, "section": "terms"})

    result = run(api, body)
    assert not result.is_error and len(result.content[0].text) <= BUDGET
    reply = result.structured_content
    terms = reply["terms"]
    assert reply["terms_total"] == 31 and [t["term"] for t in terms] == [
        f"term-{k:02d}" for k in range(1, 32)
    ]
    assert terms[0]["tier"] == "signal" and terms[20]["tier"] == "broad"
    assert terms[0]["authored_by"] == "operator_set" and terms[20]["source"] == "keyword_gen"
    for entry in terms:
        assert entry["candidates"] == sum(1 for c in ROWS if entry["term"] in c["matched_terms"])
    flags = {t["term"]: {k for k in ("capped", "empty", "failed") if t.get(k)} for t in terms}
    assert flags["term-02"] == {"capped"} and flags["term-27"] == {"empty"}
    assert flags["term-31"] == {"failed"} and flags["term-01"] == set()
    zero = [t for t in terms if t["candidates"] == 0]
    assert {t["term"] for t in zero} == {"term-27", "term-28", "term-31"}  # listed, never dropped
    # the run carries its own term set: the card is never re-read
    assert f"/theses/{rfx.THESIS_ID}" not in [r[1] for r in api.requests]


def test_discovery_a_card_with_no_saved_run_answers_with_a_note_not_an_error():
    api = FakeApi()

    async def body(session):
        return await session.call_tool("get_discovery", {"thesis": rfx.SECOND_THESIS_ID})

    result = run(api, body)
    assert not result.is_error
    reply = result.structured_content
    assert reply["runs"] == [] and reply["note"] == discovery_view.NO_RUN_NOTE
    assert "run" not in reply and "candidates" not in reply and reply["next_cursor"] is None
    assert "legacy_runs" not in reply
    assert not [r for r in api.requests if "/runs/" in r[1]]
    again = call("get_discovery", thesis=rfx.SECOND_THESIS_ID, section="unresolved")
    assert again["note"] == discovery_view.NO_RUN_NOTE and again["runs"] == []


def test_discovery_a_card_with_only_legacy_runs_says_so_and_reads_none():
    legacy_only = [r for r in rfx.build_runs() if r["format"] == "v1"]
    api = FakeApi(build_runs=legacy_only)

    async def body(session):
        return await session.call_tool("get_discovery", DISCOVERY)

    result = run(api, body)
    assert not result.is_error
    reply = result.structured_content
    assert reply["runs"] == [] and reply["legacy_runs"] == 1
    assert reply["note"] == discovery_view.LEGACY_ONLY_NOTE
    assert not [r for r in api.requests if "/runs/" in r[1]]


def test_discovery_refuses_an_unknown_or_legacy_run_naming_the_build_studio_ones():
    api = FakeApi()
    err = failure("get_discovery", api, **DISCOVERY, run="2026-01-01T00-00-00_nope")
    assert err["code"] == "invalid_arguments"
    assert err["message"] == (
        "Unknown run 2026-01-01T00-00-00_nope; this card's Build Studio runs are: "
        f"{rfx.BUILD_RUN_ID}, {rfx.BUILD_RUN_SMALL_ID}."
    )
    assert not [r for r in api.requests if "/runs/" in r[1]]  # refused before any run request
    err = failure("get_discovery", **DISCOVERY, run=rfx.LEGACY_RUN_ID)
    assert err["code"] == "invalid_arguments" and "legacy Workbench draft" in err["message"]
    small = call("get_discovery", **DISCOVERY, run=rfx.BUILD_RUN_SMALL_ID)
    assert small["run"]["run_id"] == rfx.BUILD_RUN_SMALL_ID
    assert small["run"]["scope_segment"] == "Segment 01"
    assert small["counts"]["candidates_total"] == 42 and small["counts"]["unresolved"] == 0


@pytest.mark.parametrize(
    ("args", "expect"),
    [
        ({"sub_tier": "9z"}, "sub_tier must be one of: 1a, 1b, 2a, 2b, 3a, 3b, 3c."),
        ({"status": "placed"}, "`get_discovery` does not take status; it takes thesis, run,"),
        (
            {"section": "candidate"},
            "section=candidate of `get_discovery` needs t (a row's ticker, name or CIK).",
        ),
        (
            {"section": "nope"},
            "Unknown section 'nope'; `get_discovery` has: candidate, unresolved, report, terms.",
        ),
    ],
)
def test_discovery_rejections_name_the_rule_before_any_request(args, expect):
    api = FakeApi()
    err = failure("get_discovery", api, **{"thesis": rfx.THESIS_ID, **args})
    assert err["code"] == "invalid_arguments", err
    assert expect in err["message"], err["message"]
    assert api.requests == [], api.requests


def test_discovery_an_unknown_link_or_row_is_invalid_arguments_naming_the_labels():
    err = failure("get_discovery", **DISCOVERY, segment="Segment 99")
    assert err["code"] == "invalid_arguments" and "Segment 01" in err["message"]
    err = failure("get_discovery", **DISCOVERY, section="candidate", t="NOPE")
    assert err["code"] == "invalid_arguments" and "NOPE" in err["message"]
    assert failure("get_discovery", thesis="no such card")["code"] == "unknown_thesis"


# --- get_extract -------------------------------------------------------------------------------------------------------

EXTRACT = {"t": "TK01"}


def extract_requests(api: FakeApi) -> list[tuple]:
    return [r for r in api.requests if r[1].endswith("/extract")]


def test_extract_default_has_no_thesis_so_no_llm_call_and_cuts_every_excerpt_at_300():
    api = FakeApi()

    async def body(session):
        return await session.call_tool("get_extract", EXTRACT)

    result = run(api, body)
    assert not result.is_error and len(result.content[0].text) <= BUDGET
    reply = result.structured_content
    (read,) = extract_requests(api)
    assert read[1] == f"/workbench/securities/{rfx.SECURITY_ID}/extract" and read[2] == {}
    assert reply["thesis_scoped"] is False and "thesis" not in reply
    assert reply["identity"] == {
        "security_id": rfx.SECURITY_ID,
        "ticker": "TK01",
        "name": "Company 01",
    }
    facts = {f["fact_type"]: f for f in reply["facts"]}
    assert list(facts) == ["revenue_mix", "shares_outstanding", "cash_burn"]
    assert [f["tier"] for f in facts.values()] == ["human", "flag", "auto"]
    assert "estimate_source" not in facts["revenue_mix"]
    source = rfx.extract()["facts"]
    revenue = facts["revenue_mix"]
    assert revenue["passages_total"] == 3 and len(revenue["passages"]) == 2  # at most two a fact
    first = revenue["passages"][0]
    assert len(first["excerpt"]) == 300 and first["excerpt_total_chars"] == 3_004
    assert first["excerpt"] == source[0]["located_passages"][0]["excerpt"][:300]
    assert facts["cash_burn"]["passages"][1]["excerpt_total_chars"] == 700
    # A5: a `more` hint only where passages were left out (revenue_mix has 3 of which 2 are shown)
    assert revenue["more"] == "section=passages fact=revenue_mix"
    assert "more" not in facts["cash_burn"] and "more" not in facts["shares_outstanding"]
    assert len(revenue["note"]) == 200 and revenue["note_total_chars"] > 200
    assert facts["shares_outstanding"]["value"] == 152_000_000.0
    assert facts["shares_outstanding"]["flags"] == ["dual-class"]
    assert facts["cash_burn"]["cash_usd"] == 410_000_000.0
    assert facts["cash_burn"]["quarterly_burn_usd"] == 38_000_000.0
    assert reply["empty_reason"] is None and reply["runway_empty_reason"] is None
    for f in reply["facts"]:
        for p in f["passages"]:
            assert len(p["excerpt"]) <= 300


def test_extract_carries_the_investment_part_only_when_the_extractor_set_it():
    """D1 (d): the cash figure's short-term-investment part rides the view beside the statement currency, and
    is left out (never a fake 0) when the extractor read none."""
    base = {"fact_type": "cash_burn", "tier": "flag", "cash_usd": 9.0, "quarterly_burn_usd": 1.0}
    with_part = extract_view._fact({**base, "investments_usd": 4.0, "statement_currency": "CNY"})
    assert (with_part["investments_usd"], with_part["statement_currency"]) == (4.0, "CNY")
    without = extract_view._fact({**base, "investments_usd": None})
    assert "investments_usd" not in without and "statement_currency" not in without


def test_extract_carries_the_year_to_date_pace_only_when_the_extractor_set_it():
    """0209: the burn's year-to-date pace (the figures the machine now stores) rides the view; left out when absent."""
    base = {"fact_type": "cash_burn", "tier": "auto", "cash_usd": 9.0, "quarterly_burn_usd": 1.0}
    paced = extract_view._fact({**base, "ytd_quarterly_burn_usd": 3.0, "ytd_burn_days": 272})
    assert (paced["ytd_quarterly_burn_usd"], paced["ytd_burn_days"]) == (3.0, 272)
    plain = extract_view._fact(base)
    assert "ytd_quarterly_burn_usd" not in plain and "ytd_burn_days" not in plain


def test_extract_with_a_thesis_passes_its_id_once_and_says_so():
    api = FakeApi()

    async def body(session):
        return await session.call_tool("get_extract", {**EXTRACT, "thesis": rfx.THESIS_ID})

    result = run(api, body)
    assert not result.is_error
    reply = result.structured_content
    (read,) = extract_requests(api)
    assert read[2] == {"thesis_id": rfx.THESIS_ID}
    assert reply["thesis_scoped"] is True and reply["thesis"] == THESIS
    revenue = next(f for f in reply["facts"] if f["fact_type"] == "revenue_mix")
    assert revenue["estimate_source"] == "llm_proposed"


def test_extract_description_states_the_edgar_and_llm_cost():
    async def body(session):
        return (await session.list_tools()).tools

    tool = next(t for t in run(None, body) if t.name == "get_extract")
    for needle in ("EDGAR", "LLM call", "up to 4", "Pass thesis only when the operator asks"):
        assert needle in tool.description, needle


def _share_or_cash_figures(body, path: str = "") -> list[str]:
    """Every share-count or cash figure in a reply: a candidate other than purity, or a number under a share /
    cash / burn / investments key (a None placeholder is not a figure)."""
    found: list[str] = []
    if isinstance(body, dict):
        if "fact_type" in body and body["fact_type"] != "revenue_mix":
            found.append(f"{path} is a {body['fact_type']} candidate")
        for k, v in body.items():
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                if any(w in k.lower() for w in ("share", "cash", "burn", "investments")):
                    found.append(f"{path}.{k}={v}")
            found += _share_or_cash_figures(v, f"{path}.{k}")
    elif isinstance(body, list):
        for i, v in enumerate(body):
            found += _share_or_cash_figures(v, f"{path}[{i}]")
    return found


def test_a_plain_users_extract_reads_purity_only():
    """W7a: the route answers a plain user's token with the purity candidate alone; the tool carries it and no
    share-count or cash figure anywhere in the reply."""
    api = FakeApi(steward=False)

    async def body(session):
        return await session.call_tool("get_extract", EXTRACT)

    result = run(api, body)
    assert not result.is_error, result.content[0].text
    reply = result.structured_content
    assert [f["fact_type"] for f in reply["facts"]] == ["revenue_mix"]
    assert _share_or_cash_figures(reply) == []
    assert _share_or_cash_figures(json.loads(result.content[0].text)) == []


def test_a_plain_users_shares_passages_answer_that_the_extract_holds_purity_only():
    err = failure(
        "get_extract", FakeApi(steward=False), **EXTRACT, section="passages", fact="cash_burn"
    )
    assert err["code"] == "invalid_arguments"
    assert "holds no cash_burn fact; it holds: revenue_mix" in err["message"]


def test_an_annual_filers_purity_not_covered_reason_rides_the_reply(monkeypatch):
    monkeypatch.setattr(
        rfx,
        "extract",
        lambda **kw: {
            "facts": [],
            "empty_reason": "purity-not-covered",
            "runway_empty_reason": None,
        },
    )
    reply = call("get_extract", **EXTRACT)
    assert reply["facts"] == [] and reply["empty_reason"] == "purity-not-covered"


def test_the_extract_description_says_a_user_reads_purity_only():
    async def body(session):
        return {t.name: t.description for t in (await session.list_tools()).tools}

    description = run(None, body)["get_extract"]
    for needle in (
        "A user's token reads purity ONLY",
        "purity-not-covered",
        "A steward's token also reads",
    ):
        assert needle in description, needle


def test_extract_passages_section_reads_one_facts_passages_in_full():
    reply = call("get_extract", **EXTRACT, section="passages", fact="revenue_mix")
    assert reply["fact"] == "revenue_mix" and reply["passages_total"] == 3
    source = rfx.extract()["facts"][0]["located_passages"]
    assert [p["excerpt"] for p in reply["passages"]] == [p["excerpt"] for p in source]
    assert len(reply["passages"][0]["excerpt"]) == 3_004 and reply["next_cursor"] is None
    assert reply["passages"][0]["anchor"] == source[0]["anchor"]


def test_extract_passages_page_by_passage_when_they_do_not_fit():
    payload = rfx.extract()
    payload["facts"][0]["located_passages"] = payload["facts"][0]["located_passages"][:1] * 5
    ident = {"security_id": rfx.SECURITY_ID, "ticker": "TK01", "name": "Company 01"}
    cursor, seen, pages = 0, 0, 0
    while cursor is not None:
        req = ResearchRequest(section="passages", fact="revenue_mix", cursor=cursor)
        reply = extract_view.view(payload, ident, req)
        assert size(reply) <= BUDGET
        seen += len(reply["passages"])
        cursor, pages = reply["next_cursor"], pages + 1
        assert reply["next_cursor_for"] in (None, "passages") and pages < 10
    assert seen == 5 and pages == 3  # 3,004-character excerpts: two to a page


@pytest.mark.parametrize(
    ("args", "expect"),
    [
        ({"section": "passages"}, "section=passages of `get_extract` needs fact (revenue_mix"),
        (
            {"section": "passages", "fact": "purity"},
            "fact must be one of: revenue_mix, shares_outstanding, cash_burn.",
        ),
        (
            {"fact": "cash_burn", "section": "nope"},
            "Unknown section 'nope'; `get_extract` has: passages.",
        ),
    ],
)
def test_extract_rejections_name_the_rule_before_any_request(args, expect):
    api = FakeApi()
    err = failure("get_extract", api, **{**EXTRACT, **args})
    assert err["code"] == "invalid_arguments", err
    assert expect in err["message"], err["message"]
    assert api.requests == [], api.requests


def test_extract_an_unknown_ticker_is_unknown_ticker_and_spends_nothing():
    api = FakeApi()
    err = failure("get_extract", api, t="NOPE")
    assert err["code"] == "unknown_ticker" and not extract_requests(api)
    assert failure("get_extract", t="TK01", thesis="no such card")["code"] == "unknown_thesis"


def test_extract_a_fact_the_extract_does_not_hold_is_invalid_arguments():
    ident = {"security_id": rfx.SECURITY_ID, "ticker": "TK01", "name": "Company 01"}
    payload = {"facts": [], "empty_reason": "no-annual-filing", "runway_empty_reason": None}
    reply = extract_view.view(payload, ident, ResearchRequest())
    assert reply["facts"] == [] and reply["empty_reason"] == "no-annual-filing"
    with pytest.raises(ViewError, match="holds no cash_burn fact"):
        extract_view.view(payload, ident, ResearchRequest(section="passages", fact="cash_burn"))


# --- the contracts -----------------------------------------------------------------------------------------------------


def test_the_research_contracts_are_declared_and_registered():
    from agent_tools.tool_args import CONTRACTS

    declared = research_pkg.CONTRACTS
    assert set(declared) == {
        "get_triage",
        "get_discovery",
        "get_extract",
        "get_onboarding",
        "get_build_studio",
        "get_playbooks",
    }
    for contract in declared.values():
        assert contract in CONTRACTS
    assert declared["get_triage"].dated and not declared["get_onboarding"].dated
    assert declared["get_build_studio"].dated and declared["get_playbooks"].dated
    assert dict(declared["get_triage"].needs) == {"member": "t", "segment": "segment"}
    assert dict(declared["get_build_studio"].needs) == {"candidate": "t"}
    assert dict(declared["get_playbooks"].needs) == {"company": "t"}


# --- the views read only fields the API's wire models declare (a drift guard) -----------------------------------------


def _fields(module: str, model: str) -> set[str]:
    return set(getattr(importlib.import_module(module), model).model_fields)


def _key_checks():
    from agent_tools.views.research import build_studio as bs
    from agent_tools.views.research import discovery as ds
    from agent_tools.views.research import extract as ex
    from agent_tools.views.research import onboarding as ob
    from agent_tools.views.research import playbooks as pb
    from agent_tools.views.research import triage as tr

    schemas = "app.schemas_api"
    bs_router = "app.routers.build_studio"
    pb_router = "app.routers.playbooks"
    return [
        (tr.IDENTITY_KEYS, schemas, "ScoredMemberOut"),
        (tr.ROW_KEYS, schemas, "ScoredMemberOut"),
        (tr.METERS, schemas, "ScoredMemberOut"),
        (tr.FIGURE_KEYS, schemas, "ScoredFigureOut"),
        (tr.PROVENANCE_KEYS, schemas, "ProvenanceOut"),
        (tr.SEGMENT_KEYS, "domain.thesis", "Segment"),
        (tr.BODY_KEYS, schemas, "WorkbenchScored"),
        (tr.VALUES_BODY_KEYS, "app.routers.platform_values", "UserThesisValuesOut"),
        (tr.VALUES_MEMBER_KEYS, "app.routers.platform_values", "UserCompanyValuesOut"),
        (tr.VALUE_KEYS, "app.routers.platform_values", "UserValueOut"),
        (ds.RUN_KEYS, bs_router, "BuildSavedRunOut"),
        (ds.DETAIL_KEYS, bs_router, "BuildSavedRunDetailOut"),
        (ds.CANDIDATE_KEYS, bs_router, "BuildRunCandidateOut"),
        (ds.UNRESOLVED_KEYS, bs_router, "BuildRunCandidateOut"),
        (ds.FULL_REPORT_KEYS, "workbench.discovery_v2", "MultiNetRunReport"),
        (ds.TERM_KEYS, bs_router, "BuildRunTermOut"),
        (ex.FACT_KEYS, "domain.extraction", "ExtractedFact"),
        (ex.PASSAGE_KEYS, "domain.extraction", "LocatedPassage"),
        (ex.BODY_KEYS, "domain.extraction", "ExtractionResult"),
        (ob.NAME_KEYS, schemas, "OnboardingNameOut"),
        (ob.BODY_KEYS, schemas, "OnboardingReadoutOut"),
        (ob.RUN_KEYS, schemas, "OnboardingRunOut"),
        (bs.BODY_KEYS, bs_router, "BuildStudioOut"),
        (bs.READINESS_KEYS, bs_router, "CardReadinessOut"),
        (bs.COUNTS_KEYS, bs_router, "CandidateCountsOut"),
        (bs.PLAYBOOK_SUMMARY_KEYS, bs_router, "PlaybookSummaryOut"),
        (bs.JOB_KEYS, bs_router, "DraftJobOut"),
        (bs.CANDIDATE_ROW_KEYS, bs_router, "CandidateOut"),
        (bs.CANDIDATE_FULL_KEYS, bs_router, "CandidateOut"),
        (bs.SAMPLE_FILING_KEYS, bs_router, "SampleFilingOut"),
        (bs.ETF_WEIGHT_KEYS, bs_router, "EtfWeightOut"),
        (bs.LIFECYCLE_ALERT_KEYS, bs_router, "LifecycleAlertOut"),
        (bs.OTHER_CARD_KEYS, bs_router, "OtherCardRefOut"),
        (bs.TERM_KEYS, bs_router, "ThesisTermOut"),
        (bs.RUN_KEYS, bs_router, "BuildSavedRunOut"),
        (pb.LIST_ITEM_KEYS, pb_router, "PlaybookListItemOut"),
        (pb.DETAIL_KEYS, pb_router, "PlaybookDetailOut"),
        (pb.CARD_KEYS, pb_router, "PlaybookCardSummaryOut"),
        (pb.BADGE_KEYS, pb_router, "PlaybookCompanyCardBadgeOut"),
        (pb.UNIVERSE_KEYS, pb_router, "PlaybookUniverseCompanyOut"),
        (pb.ETF_KEYS, pb_router, "PlaybookEtfSleeveOut"),
        (pb.CATALYST_KEYS, pb_router, "PlaybookCatalystOut"),
    ]


def test_every_field_a_research_view_copies_is_declared_by_the_api_wire_model():
    for keys, module, model in _key_checks():
        missing = set(keys) - _fields(module, model)
        assert not missing, f"{model}: {sorted(missing)}"


# --- purity ------------------------------------------------------------------------------------------------------------


def test_the_research_views_import_nothing_from_the_client_server_httpx_mcp_or_errors():
    root = Path(research_pkg.__file__).parent
    banned = {"httpx", "mcp", "agent_tools.client", "agent_tools.server", "agent_tools.errors"}
    files = list(root.glob("*.py"))
    assert len(files) >= 4
    for path in files:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                module = node.module or ""
                if node.level == 0:
                    names = [module]
                else:  # resolve a relative import against agent_tools.views.research
                    base = "agent_tools.views.research".split(".")
                    base = base[: len(base) - (node.level - 1)]
                    names = [".".join([*base, *([module] if module else [])])]
                    if not module:
                        names = [".".join([*base, a.name]) for a in node.names]
            else:
                continue
            for name in names:
                assert not any(
                    name == b or name.startswith(b + ".") for b in banned
                ), f"{path.name} imports {name}"


# --- the MCP tuning items (A1, A2-adjacent, A5, A6, A8) ---------------------------------------------------------------


def test_triage_a1_an_empty_link_answers_an_empty_page_and_the_rejection_lists_the_apis_labels():
    # the fixture's ETFs link has no members (MEMBER_COUNTS) yet is in the API's segment list
    reply = call("get_triage", **TRIAGE, segment=ETFS_LABEL)
    assert reply["members"] == [] and reply["members_total"] == 0
    assert reply["narrowed"] == {"segment": ETFS_LABEL}
    folded = call("get_triage", **TRIAGE, section="segment", segment=ETFS_LABEL.lower())
    assert folded["members"] == [] and folded["members_total"] == 0
    err = failure("get_triage", **TRIAGE, segment="Segment 99")
    api_labels = [s["label"] for s in SCORED["segments"]]
    assert err["message"] == (
        "No segment 'Segment 99' on this card; the labels are: " + ", ".join(api_labels) + "."
    )
    assert ETFS_LABEL in err["message"]  # the empty link is named, in the API's order


def test_triage_a1_a_member_only_label_is_still_found_and_listed_after_the_apis_labels():
    payload = copy.deepcopy(SCORED)
    payload["members"][0]["segment"] = "Discovered"
    req = ResearchRequest(thesis=THESIS, asof=rfx.ASOF, segment="discovered")
    reply = triage_view.view(payload, req)
    assert reply["members_total"] == 1 and reply["members"][0]["segment"] == "Discovered"
    with pytest.raises(ViewError) as caught:
        triage_view.view(payload, ResearchRequest(thesis=THESIS, asof=rfx.ASOF, segment="nope"))
    assert str(caught.value).endswith(", Discovered.")


def test_triage_a8_the_t_need_wording_is_the_tools_own():
    err = failure("get_triage", thesis=rfx.THESIS_ID, section="member")
    assert err["message"] == (
        "section=member of `get_triage` needs t (a member's ticker from the default reply)."
    )
    err = failure("get_discovery", thesis=rfx.THESIS_ID, section="candidate")
    assert "t (a row's ticker, name or CIK)" in err["message"]


def test_a5_the_extract_description_copies_the_domain_burn_sign_sentence():
    from domain.extraction import QUARTERLY_BURN_SIGN

    async def body(session):
        return {t.name: t.description for t in (await session.list_tools()).tools}

    descriptions = run(FakeApi(), body)
    assert QUARTERLY_BURN_SIGN in descriptions["get_extract"]
    assert "positive when the company consumed cash" in QUARTERLY_BURN_SIGN


# --- "runway does not apply" (V2 C1) -------------------------------------------------------------------------------


def test_a_triage_row_says_when_runway_does_not_apply_and_only_then():
    """The scored read's not-applicable runway (no pips) is said on the row, so an agent never reads it as missing
    data; a row whose runway applies carries no such key (honest loudness)."""
    note = "Runway does not apply to this kind of company."
    na = {
        "pips": None,
        "value": None,
        "provenance": [
            {"source": "10-q", "ref": "Q", "detail": {"cash_usd": 1.0}},
            {"source": "computed", "ref": "runway:not-applicable", "detail": {"note": note}},
        ],
    }
    row = triage_view._row({"ticker": "BANK", "runway": na})
    assert row["meters"]["runway"] is None and row["runway_not_applicable"] == note
    plain = triage_view._row(
        {"ticker": "BIO", "runway": {"pips": 2, "value": 9.0, "provenance": []}}
    )
    assert "runway_not_applicable" not in plain


# --- get_build_studio --------------------------------------------------------------------------------------------------

STUDIO = rfx.build_studio()
STUDIO_CANDS = STUDIO["candidates"]
STUDIO_RUNS = rfx.build_runs()
BS_ARGS = {"thesis": rfx.THESIS_ID, "asof": rfx.ASOF}


def test_build_studio_default_carries_readiness_counts_8_tier_breakdown_and_pages_inbox():
    reply = call("get_build_studio", **BS_ARGS)
    assert reply["thesis_id"] == rfx.THESIS_ID and reply["thesis_name"] == THESIS["name"]
    assert reply["asof"] == rfx.ASOF and reply["source"] == "live"
    assert reply["readiness"] == STUDIO["readiness"]
    assert reply["counts"] == STUDIO["counts"]
    assert reply["inbox_by_sub_tier"] == {
        "alerts": 4,
        "1a": 5,
        "1b": 5,
        "2a": 5,
        "2b": 5,
        "3a": 5,
        "3b": 5,
        "3c": 5,
    }
    assert len(reply["playbooks"]) == 2
    assert len(reply["playbooks"][0]["narrative"]) == 120
    assert reply["playbooks"][0]["narrative_total_chars"] > 120
    assert reply["active_job"]["job_id"] == "build-job-01"
    assert reply["saved_runs_count"] == 3
    assert reply["candidates_total"] == 35
    assert reply["sections"] == {
        "candidate": "t",
        "alerts": None,
        "terms": None,
        "runs": None,
    }
    rows, pages = walk("get_build_studio", "candidates", **BS_ARGS)
    assert pages >= 2
    inbox_source = [c for c in STUDIO_CANDS if c["state"] == "inbox"]
    assert [r["ticker"] for r in rows] == [c["ticker"] for c in inbox_source]
    # term capping and string cuts hold on compact rows
    assert len(rows[0]["matched_signal_terms"]) == 4 and rows[0]["matched_signal_terms_total"] == 6
    assert len(rows[0]["matched_broad_terms"]) == 4 and rows[0]["matched_broad_terms_total"] == 5
    assert len(rows[0]["company_name"]) == 40 and rows[0]["company_name_total_chars"] > 40
    assert len(rows[0]["fit_summary"]) == 120 and rows[0]["fit_summary_total_chars"] > 120


def test_build_studio_filters_by_sub_tier_and_state_keeping_api_order():
    sub = call("get_build_studio", **BS_ARGS, sub_tier="2b")
    assert sub["narrowed"] == {"state": "inbox", "sub_tier": "2b"}
    assert sub["candidates_total"] == 5
    assert all(r["state"] == "inbox" and r["sub_tier"] == "2b" for r in sub["candidates"])

    voting = call("get_build_studio", **BS_ARGS, state="voting")
    assert voting["narrowed"] == {"state": "voting"}
    assert voting["candidates_total"] == 6
    expected_voting = [c["ticker"] for c in STUDIO_CANDS if c["state"] == "voting"]
    assert [r["ticker"] for r in voting["candidates"]] == expected_voting

    retired = call("get_build_studio", **BS_ARGS, state="retired")
    assert retired["candidates_total"] == 2
    assert all(r["state"] == "retired" for r in retired["candidates"])


def test_build_studio_candidate_section_matches_ticker_or_company_name_and_returns_full_fields():
    by_ticker = call("get_build_studio", **BS_ARGS, section="candidate", t="bs01")
    (full,) = by_ticker["candidates"]
    assert full["ticker"] == "BS01"
    for key in (
        "est_purity_pct",
        "est_purity_basis",
        "est_purity_segment",
        "sample_filings",
        "etf_weights",
        "other_cards",
        "runway_pips",
        "dilution_pips",
        "cash_generative",
        "off_thesis_reason",
    ):
        assert key in full, key
    assert len(full["sample_filings"]) == 1 and len(full["etf_weights"]) == 1

    by_name = call(
        "get_build_studio", **BS_ARGS, section="candidate", t="private target synthetic llc"
    )
    assert by_name["candidates"][0]["ticker"] is None
    assert by_name["candidates"][0]["company_name"] == "Private Target Synthetic LLC"

    miss = failure("get_build_studio", **BS_ARGS, section="candidate", t="NOPE99")
    assert miss["code"] == "unknown_ticker"


def test_build_studio_alerts_terms_and_runs_sections_page_completely():
    alerts, _ = walk("get_build_studio", "alerts", **BS_ARGS, section="alerts")
    assert len(alerts) == 4
    assert {a["state"] for a in alerts} == {"voting", "silent"}
    assert all(a["lifecycle_alert"] is not None or a["mention_drop"] is not None for a in alerts)
    assert len(alerts[0]["lifecycle_alert"]["detail"]) == 200
    assert alerts[0]["lifecycle_alert"]["detail_total_chars"] > 200

    terms, term_pages = walk("get_build_studio", "terms", **BS_ARGS, section="terms")
    assert len(terms) == 40 and term_pages >= 2
    assert [t["term"] for t in terms] == [t["term"] for t in STUDIO["terms"]]
    assert len(terms[0]["last_probe_sample_tickers"]) == 8
    assert terms[0]["last_probe_sample_tickers_total"] == 12

    runs, _ = walk("get_build_studio", "runs", **BS_ARGS, section="runs")
    assert len(runs) == 3
    assert [r["format"] for r in runs] == ["v2", "v2", "v1"]
    assert runs[1]["scope_segment"] == "Segment 01"


def test_build_studio_runs_404_fails_soft_and_omitted_asof_uses_clock():
    api = FakeApi(build_runs_404=True)

    async def body(session):
        default = await session.call_tool("get_build_studio", {"thesis": rfx.THESIS_ID})
        runs_sec = await session.call_tool(
            "get_build_studio", {"thesis": rfx.THESIS_ID, "section": "runs"}
        )
        return default, runs_sec

    default, runs_sec = run(api, body)
    assert not default.is_error and default.structured_content["saved_runs_count"] == 0
    assert default.structured_content["asof"] == rfx.ASOF
    assert not runs_sec.is_error and runs_sec.structured_content["runs"] == []
    assert [r[1] for r in api.requests][0] == "/clock"


@pytest.mark.parametrize(
    ("args", "expect"),
    [
        ({"section": "candidate"}, "section=candidate of `get_build_studio` needs t"),
        ({"section": "nope"}, "Unknown section 'nope'; `get_build_studio` has:"),
        ({"sub_tier": "9z"}, "sub_tier must be one of: 1a, 1b, 2a, 2b, 3a, 3b, 3c."),
        (
            {"state": "draft"},
            "state must be one of: inbox, voting, silent, excluded, retired, unresolved.",
        ),
        ({"sub_tier": "1a", "state": "voting"}, "sub_tier applies to inbox candidates only"),
        ({"t": "BS01"}, "t goes with section=candidate only."),
        ({"asof": "2026-02-30"}, "asof is not a real calendar date."),
    ],
)
def test_build_studio_rejections_happen_before_any_api_request(args, expect):
    api = FakeApi()
    err = failure("get_build_studio", api, thesis=rfx.THESIS_ID, **args)
    assert err["code"] == "invalid_arguments" and expect in err["message"]
    assert api.requests == [], api.requests


def test_build_studio_output_too_large_when_budget_is_tiny(monkeypatch):
    monkeypatch.setattr(build_studio_view, "BUDGET", 300)
    err = failure("get_build_studio", **BS_ARGS)
    assert err["code"] == "output_too_large" and "cursor" in err["message"]


# --- get_playbooks -----------------------------------------------------------------------------------------------------

PB_DETAIL = rfx.playbook_detail()


def test_playbooks_index_lists_active_and_include_archived_and_passes_asof():
    api = FakeApi()

    async def body(session):
        active = await session.call_tool("get_playbooks", {"asof": rfx.ASOF})
        with_arch = await session.call_tool(
            "get_playbooks", {"asof": rfx.ASOF, "include_archived": True}
        )
        return active, with_arch

    active, with_arch = run(api, body)
    assert not active.is_error and active.structured_content["playbooks_total"] == 2
    assert active.structured_content["asof"] == rfx.ASOF
    assert active.structured_content["source"] == "live"
    assert not with_arch.is_error and with_arch.structured_content["playbooks_total"] == 3
    pb_calls = [q for _, p, q in api.requests if p == "/playbooks"]
    assert pb_calls == [
        {"include_archived": "false", "asof": rfx.ASOF},
        {"include_archived": "true", "asof": rfx.ASOF},
    ]


def test_playbooks_detail_by_uuid_or_name_carries_rotation_strip_counts_and_pages_universe():
    by_name = call("get_playbooks", playbook="playbook 01 synthetic chain", asof=rfx.ASOF)
    assert by_name["id"] == rfx.PLAYBOOK_ID
    assert by_name["name"] == "Playbook 01 Synthetic Chain"
    assert by_name["archived"] is False
    assert [c["position"] for c in by_name["cards"]] == [0, 1, 2]
    assert by_name["universe_count"] == 35
    assert by_name["etf_sleeves_count"] == 12
    assert by_name["catalysts_count"] == 20
    assert by_name["sections"] == {"company": "t", "etfs": None, "catalysts": None}

    rows, pages = walk("get_playbooks", "universe", playbook=rfx.PLAYBOOK_ID, asof=rfx.ASOF)
    assert len(rows) == 35 and pages >= 2
    assert [r["ticker"] for r in rows] == [u["ticker"] for u in PB_DETAIL["universe"]]
    assert rows[2]["instrument_kind"] == "etf" and "instrument_kind" not in rows[0]


def test_playbooks_sections_company_etfs_and_catalysts():
    comp = call(
        "get_playbooks",
        playbook=rfx.PLAYBOOK_ID,
        asof=rfx.ASOF,
        section="company",
        t="pb01",
    )
    (got,) = comp["companies"]
    assert got["ticker"] == "PB01" and got["security_id"] == PB_DETAIL["universe"][0]["security_id"]
    assert len(got["cards"]) == 2

    by_name = call(
        "get_playbooks",
        playbook=rfx.PLAYBOOK_ID,
        asof=rfx.ASOF,
        section="company",
        t=PB_DETAIL["universe"][1]["name"].lower(),
    )
    assert by_name["companies"][0]["ticker"] == "PB02"

    miss = failure(
        "get_playbooks",
        playbook=rfx.PLAYBOOK_ID,
        asof=rfx.ASOF,
        section="company",
        t="ZZZZ",
    )
    assert miss["code"] == "unknown_ticker"

    etfs, _ = walk(
        "get_playbooks", "etf_sleeves", playbook=rfx.PLAYBOOK_ID, asof=rfx.ASOF, section="etfs"
    )
    assert len(etfs) == 12 and [e["ticker"] for e in etfs] == [
        e["ticker"] for e in PB_DETAIL["etf_sleeves"]
    ]

    cats, _ = walk(
        "get_playbooks", "catalysts", playbook=rfx.PLAYBOOK_ID, asof=rfx.ASOF, section="catalysts"
    )
    assert len(cats) == 20
    assert len(cats[0]["label"]) == 120 and cats[0]["label_total_chars"] > 120


def test_playbooks_unknown_name_lists_available_and_bad_args_reject_before_api():
    err = failure("get_playbooks", playbook="No Such Playbook", asof=rfx.ASOF)
    assert err["code"] == "invalid_arguments"
    assert "Playbook 01 Synthetic Chain" in err["message"]

    for args, expect in (
        ({"section": "etfs"}, "section requires playbook"),
        ({"t": "PB01"}, "t goes with playbook and section=company only."),
        (
            {"playbook": rfx.PLAYBOOK_ID, "section": "company"},
            "section=company of `get_playbooks` needs t",
        ),
        (
            {"playbook": rfx.PLAYBOOK_ID, "section": "nope"},
            "Unknown section 'nope'; `get_playbooks` has:",
        ),
        (
            {"playbook": rfx.PLAYBOOK_ID, "t": "PB01"},
            "t goes with playbook and section=company only.",
        ),
    ):
        api = FakeApi()
        bad = failure("get_playbooks", api, **args)
        assert bad["code"] == "invalid_arguments" and expect in bad["message"]
        assert api.requests == [], api.requests


def test_playbooks_output_too_large_when_budget_is_tiny(monkeypatch):
    monkeypatch.setattr(playbooks_view, "BUDGET", 250)
    err = failure("get_playbooks", playbook=rfx.PLAYBOOK_ID, asof=rfx.ASOF)
    assert err["code"] == "output_too_large" and "cursor" in err["message"]


def test_playbooks_say_what_they_leave_out_only_when_there_is_something():
    clean = call("get_playbooks", playbook=rfx.PLAYBOOK_ID, asof=rfx.ASOF)
    assert "left_out" not in clean and "unmatched_count" not in clean["cards"][0]

    payload = rfx.playbook_detail()
    card = payload["cards"][0]
    card.update(unmatched_count=1, unpriced_1w_count=0, unpriced_1m_count=2)
    member = {"thesis_id": card["thesis_id"], "thesis_name": card["name"], "ticker": "NOID"}
    payload["left_out"] = [member]
    api = FakeApi(playbook_details={rfx.PLAYBOOK_ID: payload})

    async def body(session):
        args = {"playbook": rfx.PLAYBOOK_ID, "asof": rfx.ASOF}
        return await session.call_tool("get_playbooks", args)

    reply = run(api, body).structured_content
    assert reply["left_out"] == [member] and reply["left_out_count"] == 1
    assert "matched to no company" in reply["left_out_why"]
    row = reply["cards"][0]
    assert (row["unmatched_count"], row["unpriced_1m_count"]) == (1, 2)
    assert "unpriced_1w_count" not in row
