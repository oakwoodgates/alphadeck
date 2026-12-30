"""Shape + budget per view, on the synthetic real-size fixtures. No DB, no API, no MCP.

Each default reply must fit its tool's budget (a size regression fails here), and every cursor must walk its list
to the end with no repeat and no gap.
"""

from __future__ import annotations

import ast
import copy
import json
from pathlib import Path

import pytest

from agent_tools.budget import OutputTooLarge, TrimRule, fit, size
from agent_tools.views import call as call_view
from agent_tools.views import decisions as decisions_view
from agent_tools.views import flags as flags_view
from agent_tools.views import signals as signals_view
from agent_tools.views import theses as theses_view
from agent_tools.views import thesis as thesis_view
from agent_tools.views import ticker as ticker_view
from tests.agent_tools import fixtures as fx

THESIS = {"id": fx.uid("thesis", 0), "name": "Thesis 01 synthetic theme card"}


def thesis_members(reply):
    """``get_thesis`` members in reply order, each with its link label."""
    return [{"segment": s["label"], **m} for s in reply["segments"] for m in s["members"]]


def walk(make, key_path, ident):
    """Follow ``next_cursor`` from 0 to the end; return every item's identity in order and the page sizes.
    ``key_path`` names the list, or is a function of the reply returning it."""
    seen, sizes, cursor = [], [], 0
    for _ in range(500):
        reply = make(cursor)
        sizes.append(size(reply))
        if callable(key_path):
            node = key_path(reply)
        else:
            node = reply
            for k in key_path:
                node = node[k]
        seen.extend(ident(item) for item in node)
        if reply["next_cursor"] is None:
            return seen, sizes
        assert reply["next_cursor"] > cursor, "a cursor must move forward"
        cursor = reply["next_cursor"]
    raise AssertionError("cursor never finished")


# --- the size rule ----------------------------------------------------------------------------------------------


def test_fit_keeps_the_longest_prefix_and_points_at_the_first_dropped_index():
    reply = {"asof": "2026-11-05", "items": [{"n": i, "pad": "x" * 50} for i in range(100)]}
    out = fit(reply, 1_000, [TrimRule(("items",), start=40)])
    assert size(out) <= 1_000
    kept = len(out["items"])
    assert 0 < kept < 100
    assert out["next_cursor"] == 40 + kept and out["next_cursor_for"] == "items"
    one_more = copy.deepcopy(out)
    one_more["items"].append({"n": kept, "pad": "x" * 50})
    assert size(one_more) > 1_000  # the longest prefix: one more item would not fit


def test_fit_leaves_a_reply_within_budget_untouched():
    reply = {"items": [1, 2, 3]}
    assert fit(reply, 1_000, [TrimRule(("items",))]) == {
        "items": [1, 2, 3],
        "next_cursor": None,
        "next_cursor_for": None,
    }


def test_fit_raises_output_too_large_naming_the_parameter():
    reply = {"blob": "x" * 5_000, "items": [1]}
    with pytest.raises(OutputTooLarge) as raised:
        fit(reply, 1_000, [TrimRule(("items",), min_keep=1, hint="tickers")])
    assert raised.value.hint == "tickers" and raised.value.budget == 1_000


def test_views_import_nothing_from_the_client_server_httpx_or_mcp():
    root = Path(thesis_view.__file__).parent
    banned = {"httpx", "mcp", "agent_tools.client", "agent_tools.server", "agent_tools.errors"}
    for path in root.glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                rel = "agent_tools." if node.level else ""
                names = [rel + (node.module or "")]
                if node.level and node.module is None:
                    names = [f"agent_tools.{a.name}" for a in node.names]
                elif node.level == 2:
                    names = [f"agent_tools.{node.module}"]
            else:
                continue
            for name in names:
                assert not any(
                    name == b or name.startswith(b + ".") for b in banned
                ), f"{path.name} imports {name}"


# --- list_theses ----------------------------------------------------------------------------------------------


def test_list_theses_queue_is_the_list_order_filtered_to_armed_and_current():
    theses = fx.theses_list()
    reply = theses_view.view_list_theses(theses, asof=fx.ASOF, clock=fx.CLOCK)
    assert reply["queue"] == fx.queue_order()  # never sorted, never stale, never archived
    stale_armed = fx.uid("thesis", 5)
    assert stale_armed not in reply["queue"]
    assert reply["asof"] == fx.ASOF and reply["source"] == "record"
    assert reply["counts"] == {
        "cards": 68,
        "armed": 38,
        "warming": 27,
        "incubating": 1,
        "managing": 0,
        "no_record": 2,
        "stale": 2,
    }
    assert size(reply) <= theses_view.BUDGET_QUEUE


def _all_cards(theses, **kwargs):
    """Every card across the pages, keyed by id (and the first page)."""
    pages, cursor = [], 0
    while cursor is not None:
        pages.append(
            theses_view.view_list_theses(
                theses, asof=fx.ASOF, clock=fx.CLOCK, cursor=cursor, **kwargs
            )
        )
        cursor = pages[-1]["next_cursor"]
    return {c["id"]: c for p in pages for c in p["cards"]}, pages[0]


def test_list_theses_queue_cards_carry_the_full_record_and_the_rest_are_brief():
    theses = fx.theses_list()
    by_id, page_one = _all_cards(theses)
    queue = page_one["queue"]
    first = by_id[queue[0]]
    source = next(t for t in theses if t["id"] == first["id"])["call"]
    assert first["verdict"] == source["verdict"]
    assert first["setup_strength"] == source["confidence"]
    assert first["grades"]["entry"] == source["entry_grade"]
    assert first["armed_ticker"] == source["armed_ticker"]
    # queue-first: page one holds EVERY queue card, in queue order, within the 28K page
    shown = [c["id"] for c in page_one["cards"]]
    assert shown[: len(queue)] == queue and len(queue) == 37
    assert size(page_one) <= theses_view.BUDGET_QUEUE == 28_000
    assert all(len(c["triggers"]) == 1 for c in page_one["cards"][: len(queue)])
    for qid in queue:
        card = by_id[qid]
        assert card["trigger_count"] == 8 and len(card["triggers"]) == 1
        assert card["triggers"] == [
            {k: t[k] for k in ("ticker", "kind", "label", "event_date")}
            for t in next(x for x in theses if x["id"] == qid)["call"]["triggers"][:1]
        ]
        for absent in ("ticker", "archived", "stale", "no_record"):  # lean: null / false omitted
            assert absent not in card
        assert card["basket_size"] == next(x for x in theses if x["id"] == qid)["basket_size"]
    assert by_id[fx.uid("thesis", 20)]["reconstructed"] is True
    stale = by_id[fx.uid("thesis", 5)]  # armed but stale: brief, never queued
    assert set(stale) == {"id", "name", "basket_size", "state", "record_asof"}
    assert "no_record" not in stale  # a card with a (stale) record never carries the marker
    no_record = by_id[
        fx.uid("thesis", 10)
    ]  # D28/D29: the absence is explicit, and A4: basket_size is kept
    assert no_record["state"] is None and no_record["no_record"] is True
    assert no_record["basket_size"] == 20 + 10 % 15
    assert list(by_id)[-2:] == [fx.uid("thesis", 66), fx.uid("thesis", 67)]  # archived last


def test_list_theses_limit_caps_the_queue_cards_in_full_and_keeps_queue_and_counts_whole():
    theses = fx.theses_list()
    whole = theses_view.view_list_theses(theses, asof=fx.ASOF, clock=fx.CLOCK)
    reply = theses_view.view_list_theses(theses, asof=fx.ASOF, clock=fx.CLOCK, limit=5)
    assert size(reply) <= theses_view.BUDGET_LIMITED == 8_000
    assert reply["queue"] == whole["queue"] == fx.queue_order()
    assert reply["counts"] == whole["counts"] and reply["limit"] == 5
    queue = reply["queue"]
    full = [c for c in reply["cards"] if "verdict" in c]
    assert [c["id"] for c in full] == queue[:5]
    shown = [c["id"] for c in reply["cards"]]
    assert (
        shown == fx.queue_first_order()[: len(shown)] and len(shown) > 5
    )  # the queue, briefly after 5
    assert reply["next_cursor_for"] == "cards"  # the cards past the 8K page continue by cursor
    # (g) the count says what it counts: every card the list holds, not the cards on this page
    assert "cards_listed" not in reply
    assert reply["cards_total"] == whole["cards_total"] == len(theses) > len(shown)
    armed = theses_view.view_list_theses(theses, asof=fx.ASOF, clock=fx.CLOCK, state="armed")
    assert armed["cards_total"] == whole["counts"]["armed"]


def test_list_theses_names_are_cut_only_past_120_characters():
    theses = fx.theses_list()
    theses[0] = {**theses[0], "name": "N" * 119}
    theses[1] = {**theses[1], "name": "M" * 130}
    by_id, _ = _all_cards(theses)
    assert by_id[theses[0]["id"]]["name"] == "N" * 119
    assert "name_total_chars" not in by_id[theses[0]["id"]]
    assert by_id[theses[1]["id"]]["name"] == "M" * 120
    assert by_id[theses[1]["id"]]["name_total_chars"] == 130


def test_list_theses_queue_mode_cursor_walks_every_card_in_list_order():
    theses = fx.theses_list()

    def make(cursor):
        return theses_view.view_list_theses(theses, asof=fx.ASOF, clock=fx.CLOCK, cursor=cursor)

    seen, sizes = walk(make, ["cards"], lambda c: c["id"])
    assert seen == fx.queue_first_order()
    assert max(sizes) <= theses_view.BUDGET_QUEUE
    # every page repeats the whole queue (ids), so the first page alone names every queued card
    assert make(0)["queue"] == make(30)["queue"] == fx.queue_order()


def test_list_theses_full_detail_fits_and_its_cursor_walks_every_card():
    theses = fx.theses_list()

    def make(cursor):
        return theses_view.view_list_theses(
            theses, asof=fx.ASOF, clock=fx.CLOCK, detail="full", cursor=cursor
        )

    seen, sizes = walk(make, ["cards"], lambda c: c["id"])
    assert seen == fx.queue_first_order()
    assert max(sizes) <= theses_view.BUDGET_FULL
    by_id, _ = _all_cards(theses, detail="full")
    stale = by_id[fx.uid("thesis", 5)]
    assert stale["stale"] is True and stale["state"] == "armed"
    assert all("basket_size" in c for c in by_id.values())  # kept with detail=full


def test_list_theses_state_filter_lists_only_that_state():
    reply = theses_view.view_list_theses(
        fx.theses_list(), asof=fx.ASOF, clock=fx.CLOCK, detail="full", state="incubating"
    )
    assert [c["state"] for c in reply["cards"]] == ["incubating"]
    assert reply["counts"]["armed"] == 38  # the counts are always over every card


# --- get_thesis -----------------------------------------------------------------------------------------------


def test_get_thesis_summary_fits_and_groups_members_in_link_order_with_silent_links_last():
    detail = fx.thesis_detail()
    reply = thesis_view.view_thesis(detail)
    assert size(reply) <= thesis_view.BUDGET_SUMMARY
    labels = [s["label"] for s in reply["segments"]]
    assert labels == fx.REAL_LINKS + ["Discovered"] + fx.SILENT
    assert [s["silent"] for s in reply["segments"]] == [False] * 6 + [True] * 3
    assert reply["next_cursor"] is None  # all 28 members fit the summary, grouped under their links
    assert sum(len(s["members"]) for s in reply["segments"]) == reply["members_total"] == 28
    assert [s["member_count"] for s in reply["segments"]] == [
        len(s["members"]) for s in reply["segments"]
    ]
    by_link = {s["label"]: [m["ticker"] for m in s["members"]] for s in reply["segments"]}
    for m in detail["basket"]:
        assert m["ticker"] in by_link[m["segment"]]
    assert reply["narrative"]["total_chars"] == 1_200 and len(reply["narrative"]["text"]) == 600
    assert reply["narrative"]["truncated"] is True
    assert reply["term_set"] == {
        "signal": [f"synthetic term {k:02d}" for k in range(6)],
        "broad_count": 4,
    }
    assert reply["asof"] is None and reply["source"] == "live"


def test_get_thesis_names_context_role_and_never_a_bare_role():
    reply = thesis_view.view_thesis(fx.thesis_detail(), mode="full")
    members = thesis_members(reply)
    for m in members:
        assert "role" not in m and "context_role" in m and "thesis_fit" in m
    assert any(m["context_role"] == "payer" for m in members)


def test_get_thesis_cursor_walks_every_member_in_both_modes():
    detail = fx.thesis_detail()
    for mode, budget in (
        ("summary", thesis_view.BUDGET_SUMMARY),
        ("full", thesis_view.BUDGET_FULL),
    ):
        seen, sizes = walk(
            lambda c, mode=mode: thesis_view.view_thesis(detail, mode=mode, cursor=c),
            thesis_members,
            lambda m: m["ticker"],
        )
        assert sorted(seen) == sorted(m["ticker"] for m in detail["basket"])
        assert len(seen) == len(set(seen)) == 28
        assert max(sizes) <= budget


# --- get_call -------------------------------------------------------------------------------------------------


def test_get_call_default_fits_and_copies_the_decision_fields():
    call = fx.call_payload()
    reply = call_view.view_call(call, asof=fx.ASOF, thesis=THESIS)
    assert size(reply) <= call_view.BUDGET
    assert reply["asof"] == fx.ASOF and reply["source"] == "live"
    assert (reply["state"], reply["verdict"]) == (call["state"], call["verdict"])
    assert reply["setup_strength"] == call["confidence"]
    assert reply["keys"]["conviction"]["label"] == call["key_conviction"]["label"]
    assert reply["armed"] == {"ticker": "TK00", "security_id": call["armed_security_id"]}
    assert reply["risk_signals"] == {
        "count": 25,
        "by_kind": {"breakdown": 12, "corporate_risk": 5, "dilution_risk": 5, "insider_sell": 3},
    }
    assert reply["counter_case"]["total_chars"] == 5_000
    assert reply["counter_case"]["truncated"] is True and len(reply["counter_case"]["text"]) == 600
    assert reply["watch_members"] == ["TK27"]
    assert reply["risk_withheld_members"] == [
        {"ticker": "TK25", "effects": ["de_armed"]},
        {"ticker": "TK26", "effects": ["blocked", "de_armed"]},
    ]
    assert len(reply["triggers_fired"]) == 8 and reply["next_cursor"] is None
    for t in reply["triggers_fired"]:
        assert t["sources"] and all("detail" not in s for s in t["sources"])


def test_get_call_brief_holds_twenty_triggers_of_a_42_trigger_card_and_continues_by_cursor():
    call = fx.call_payload_many_triggers()
    assert len(call["triggers_fired"]) == 42 and len(call["missing"]) == 6
    reply = call_view.view_call(call, asof=fx.ASOF, thesis=THESIS, detail="brief")
    assert size(reply) <= call_view.BRIEF_BUDGET
    assert len(reply["triggers_fired"]) >= 20 and reply["triggers_fired_total"] == 42
    assert all(m["total_chars"] > 100 and m["truncated"] for m in reply["missing"])
    assert reply["next_cursor_for"] == "triggers_fired"
    seen, cursor = 0, 0
    while cursor is not None:
        page = call_view.view_call(call, asof=fx.ASOF, thesis=THESIS, detail="brief", cursor=cursor)
        assert size(page) <= call_view.BRIEF_BUDGET
        seen += len(page["triggers_fired"])
        cursor = page["next_cursor"]
    assert seen == 42


def test_get_call_brief_is_the_decision_alone_within_its_budget():
    call = fx.call_payload()
    reply = call_view.view_call(call, asof=fx.ASOF, thesis=THESIS, detail="brief")
    assert size(reply) <= call_view.BRIEF_BUDGET == 3_500
    assert reply["detail"] == "brief" and reply["asof"] == fx.ASOF and reply["source"] == "live"
    assert (reply["state"], reply["verdict"]) == (call["state"], call["verdict"])
    assert reply["keys"] == {"conviction": {"turned": True}, "confirmation": {"turned": True}}
    assert reply["counter_case"] == {"total_chars": 5_000}
    assert reply["catalyst_surface_total"] == 14
    assert reply["risk_signals"]["count"] == 25
    assert reply["missing"] == [
        {"text": m[:100], "total_chars": len(m), "truncated": len(m) > 100} for m in call["missing"]
    ]
    shown = reply["triggers_fired"]
    assert reply["triggers_fired_total"] == 8 and len(shown) == 8  # all 8 fit on the standard card
    for got, want in zip(shown, call["triggers_fired"]):
        cut = want["label"][:40] + ("..." if len(want["label"]) > 40 else "")
        assert got == (
            f"{want['ticker']} {want['kind']} {want['grade'] or '-'} {want['event_date']} "
            f"src={len(want['sources'])} {cut}"
        )
    if reply["next_cursor"] is not None:  # the cursor continues the brief trigger list
        rest = call_view.view_call(
            call, asof=fx.ASOF, thesis=THESIS, detail="brief", cursor=reply["next_cursor"]
        )
        assert len(shown) + len(rest["triggers_fired"]) == 8
    assert reply["risk_withheld_total"] == 2
    for absent in (
        "armed_members",
        "watch_members",
        "risk_withheld_members",
        "expression",
        "catalyst_surface",
    ):
        assert absent not in reply


def test_get_call_members_section_gives_a_withheld_members_reasons_and_no_verdict():
    call = fx.call_payload()
    reply = call_view.view_call(call, asof=fx.ASOF, thesis=THESIS, section="members")
    assert [m["group"] for m in reply["members"]] == ["armed"] * 7 + ["watch"] + [
        "risk_withheld"
    ] * 2
    last = reply["members"][-1]
    assert last["reasons"] == call["risk_withheld_members"][-1]["reasons"]
    assert "verdict" not in last


@pytest.mark.parametrize(
    "section,key,total",
    [
        ("triggers", "triggers_fired", 8),
        ("risk_signals", "risk_signals", 25),
        ("members", "members", 10),
    ],
)
def test_get_call_sections_walk_to_the_end_within_budget(section, key, total):
    call = fx.call_payload()
    seen, sizes = walk(
        lambda c: call_view.view_call(call, asof=fx.ASOF, thesis=THESIS, section=section, cursor=c),
        [key],
        lambda item: json.dumps(item, sort_keys=True),
    )
    assert len(seen) == len(set(seen)) == total
    assert max(sizes) <= call_view.SECTION_BUDGET
    if section != "members":
        assert all(
            s.get("detail") is not None for item in seen for s in json.loads(item)["sources"]
        )


def test_get_call_risk_signals_pages_ten_at_a_time():
    reply = call_view.view_call(
        fx.call_payload(), asof=fx.ASOF, thesis=THESIS, section="risk_signals"
    )
    assert len(reply["risk_signals"]) == 10 and reply["next_cursor"] == 10


@pytest.mark.parametrize(
    "section,key", [("counter_case", "counter_case"), ("expression", "expression")]
)
def test_get_call_prose_sections_return_the_whole_string(section, key):
    call = fx.call_payload()
    reply = call_view.view_call(call, asof=fx.ASOF, thesis=THESIS, section=section)
    assert reply[key] == call[key]
    assert size(reply) <= call_view.SECTION_BUDGET


# --- get_data_flags -------------------------------------------------------------------------------------------


def test_get_data_flags_per_thesis_reports_the_names_total_and_the_rows_listed():
    reply = flags_view.view_data_flags(fx.data_flags_one(), asof=fx.ASOF, thesis=THESIS)
    assert size(reply) <= flags_view.BUDGET
    assert reply["names_total"] == 28 and reply["listed"] == 3
    assert "members_clean" not in reply and "members_total" not in reply
    assert [m["ticker"] for m in reply["members"]] == ["TK03", "TK11", "TK19"]
    flag = reply["members"][0]["flags"][0]
    assert set(flag) == {
        "kind",
        "label",
        "level",
        "reason",
        "clears",
        "since",
        "until",
        "affects",
        "call_affected",
    }


def test_get_data_flags_cross_card_walks_every_member_with_its_cards():
    payload = fx.data_flags_all()
    seen, sizes = walk(
        lambda c: flags_view.view_data_flags(
            payload, asof=fx.ASOF, thesis=None, compute_s=15.6, cursor=c
        ),
        ["members"],
        lambda m: m["ticker"] + m["cards"][0]["id"],
    )
    assert len(seen) == len(set(seen)) == 200
    assert max(sizes) <= flags_view.BUDGET
    first = flags_view.view_data_flags(payload, asof=fx.ASOF, thesis=None, compute_s=15.6)
    assert first["compute_s"] == 15.6 and first["scope"] == "all_cards"
    assert len(first["members"][0]["cards"]) == 2


# --- get_display_signals ---------------------------------------------------------------------------------------


def test_get_display_signals_keeps_headlines_and_drops_series_events_basis():
    payload = fx.display_signals()
    reply = signals_view.view_display_signals(payload, asof=fx.ASOF, thesis=THESIS)
    assert size(reply) <= signals_view.BUDGET
    text = json.dumps(reply)
    for dropped in ('"series"', '"events"', '"basis"', '"metrics"'):
        assert dropped not in text
    assert reply["breadth"] == {"kind": "theme_breadth", "key": "above", "label": "Above 50d"}
    member = reply["members"][0]
    assert set(member["signals"]) == set(fx.SIGNAL_KINDS)


def test_get_display_signals_cursor_walks_every_member():
    payload = fx.display_signals()
    seen, sizes = walk(
        lambda c: signals_view.view_display_signals(payload, asof=fx.ASOF, thesis=THESIS, cursor=c),
        ["members"],
        lambda m: m["ticker"],
    )
    assert seen == [fx.ticker(m) for m in range(28)]
    assert max(sizes) <= signals_view.BUDGET


def test_get_display_signals_with_tickers_adds_metrics_and_names_the_missing():
    reply = signals_view.view_display_signals(
        fx.display_signals(), asof=fx.ASOF, thesis=THESIS, tickers=["tk01", "TK02", "NOPE"]
    )
    assert [m["ticker"] for m in reply["members"]] == ["TK01", "TK02"]
    assert reply["tickers_not_found"] == ["NOPE"]
    assert all("metrics" in s for s in reply["members"][0]["signals"].values())
    assert size(reply) <= signals_view.BUDGET


def test_get_display_signals_eight_tickers_fit():
    tickers = [fx.ticker(m) for m in range(8)]
    reply = signals_view.view_display_signals(
        fx.display_signals(), asof=fx.ASOF, thesis=THESIS, tickers=tickers
    )
    assert size(reply) <= signals_view.BUDGET
    assert reply["next_cursor"] is None or reply["next_cursor_for"] == "members"


# --- get_decisions --------------------------------------------------------------------------------------------


def test_get_decisions_passes_entries_through_and_walks_them():
    payload = fx.decisions()
    first = decisions_view.view_decisions(payload, thesis=THESIS)
    assert first["decisions"][0] == payload[0]  # as the API gives them
    seen, sizes = walk(
        lambda c: decisions_view.view_decisions(payload, thesis=THESIS, cursor=c),
        ["decisions"],
        lambda d: d["id"],
    )
    assert seen == [d["id"] for d in payload]
    assert max(sizes) <= decisions_view.BUDGET


# --- lookup_ticker --------------------------------------------------------------------------------------------


def test_lookup_ticker_default_fits_and_summarizes_the_filings():
    page = fx.ticker_lookup()
    reply = ticker_view.view_ticker(page, resolved=fx.ticker_resolve(), asof=fx.ASOF)
    assert size(reply) <= ticker_view.BUDGET
    assert reply["cache"] == "computed" and reply["compute_ms"] == 2400
    assert reply["identity"]["ticker"] == "TK01"
    assert reply["cards"]["rows"][0]["segments"] == [fx.REAL_LINKS[0]]
    assert len(reply["filings"]["newest"]) == 5
    assert sum(reply["filings"]["count_by_form"].values()) == 94
    assert len(reply["card_catalysts"]) == 5 and reply["card_catalysts_upcoming"] == 12
    assert "sparkline" not in reply["tape"]
    for e in reply["triggers"]["events"]:
        assert all("detail" not in s for s in e["sources"])


def test_lookup_ticker_carries_the_insider_history_flag_and_the_triggers_it_reaches():
    page = fx.ticker_lookup()
    assert "insider_history_flag" not in ticker_view.view_ticker(
        page, resolved=fx.ticker_resolve(), asof=fx.ASOF
    )
    flag = {"cutoff": "2025-06-01", "note": "n", "reason": "r", "clears": "c"}
    page = {**page, "insider_history_flag": flag}
    page["triggers"] = {
        **page["triggers"],
        "events": [
            {**e, "insider_history_mixed": i == 0} for i, e in enumerate(page["triggers"]["events"])
        ],
    }
    reply = ticker_view.view_ticker(page, resolved=fx.ticker_resolve(), asof=fx.ASOF)
    assert size(reply) <= ticker_view.BUDGET
    assert reply["insider_history_flag"] == flag
    events = reply["triggers"]["events"]
    assert events[0]["insider_history_mixed"] is True
    assert all("insider_history_mixed" not in e for e in events[1:])
    section = ticker_view.view_ticker(
        page, resolved=fx.ticker_resolve(), asof=fx.ASOF, section="filings"
    )
    assert section["insider_history_flag"] == flag


def test_lookup_ticker_default_cursor_walks_every_trigger_event():
    page = fx.ticker_lookup()
    seen, sizes = walk(
        lambda c: ticker_view.view_ticker(
            page, resolved=fx.ticker_resolve(), asof=fx.ASOF, cursor=c
        ),
        ["triggers", "events"],
        lambda e: e["recorded_on"],
    )
    assert len(seen) == len(set(seen)) == 9
    assert max(sizes) <= ticker_view.BUDGET


def test_lookup_ticker_filings_section_walks_every_row_newest_first():
    page = fx.ticker_lookup()
    seen, sizes = walk(
        lambda c: ticker_view.view_ticker(
            page, resolved=fx.ticker_resolve(), asof=fx.ASOF, section="filings", cursor=c
        ),
        ["filings"],
        lambda r: r["accession"],
    )
    expected = [r["accession"] for day in page["filings"]["days"] for r in day["rows"]]
    assert seen == expected
    assert max(sizes) <= ticker_view.BUDGET


# --- Phase 4 Step 0: lookup_ticker's cache rule and its triggers / catalysts sections --------------------------


def test_lookup_ticker_compute_ms_only_when_computed_and_cold_compute_ms_on_a_hit():
    page = fx.ticker_lookup()
    computed = ticker_view.view_ticker(page, resolved=fx.ticker_resolve(), asof=fx.ASOF)
    assert computed["cache"] == "computed" and computed["compute_ms"] == 2400
    assert "cold_compute_ms" not in computed
    hit_page = {**page, "cache": "hit", "compute_ms": 557}
    for section in (None, "filings", "triggers", "catalysts"):
        hit = ticker_view.view_ticker(
            hit_page, resolved=fx.ticker_resolve(), asof=fx.ASOF, section=section
        )
        assert hit["cache"] == "hit" and hit["cold_compute_ms"] == 557, section
        assert "compute_ms" not in hit, section


def _many(page: dict, events: int, catalysts: int) -> dict:
    """The lookup fixture with more trigger events and upcoming catalysts than one page holds."""
    out = copy.deepcopy(page)
    base_event = out["triggers"]["events"][0]
    out["triggers"]["events"] = [
        {**base_event, "recorded_on": f"2026-{1 + k // 28:02d}-{1 + k % 28:02d}"}
        for k in range(events)
    ]
    base_cat = out["card_catalysts"][-1]
    out["card_catalysts"] = [
        {**base_cat, "label": f"Catalyst {k:02d}", "passed": False} for k in range(catalysts)
    ]
    return out


@pytest.mark.parametrize("events,catalysts", [(None, None), (60, 55)])
def test_lookup_ticker_triggers_and_catalysts_sections_page_to_the_end(events, catalysts):
    page = fx.ticker_lookup()
    if events is not None:
        page = _many(page, events, catalysts)
    reply = ticker_view.view_ticker(page, resolved=fx.ticker_resolve(), asof=fx.ASOF)
    assert reply["sections"] == ["filings", "triggers", "catalysts", "cards", "decisions"]
    seen, sizes = walk(
        lambda c: ticker_view.view_ticker(
            page, resolved=fx.ticker_resolve(), asof=fx.ASOF, section="triggers", cursor=c
        ),
        ["events"],
        lambda e: e["recorded_on"],
    )
    assert seen == [e["recorded_on"] for e in page["triggers"]["events"]]
    assert max(sizes) <= ticker_view.BUDGET
    first = ticker_view.view_ticker(
        page, resolved=fx.ticker_resolve(), asof=fx.ASOF, section="triggers"
    )
    assert first["section"] == "triggers" and len(first["events"]) <= ticker_view.SECTION_PAGE
    assert first["events_total"] == len(page["triggers"]["events"])
    assert all("detail" not in s for e in first["events"] for s in e["sources"])
    upcoming = [c["label"] for c in page["card_catalysts"] if not c["passed"]]
    seen, sizes = walk(
        lambda c: ticker_view.view_ticker(
            page, resolved=fx.ticker_resolve(), asof=fx.ASOF, section="catalysts", cursor=c
        ),
        ["card_catalysts"],
        lambda c: c["label"],
    )
    assert seen == upcoming and max(sizes) <= ticker_view.BUDGET
    if events is not None:  # more than one page each (a page holds 25, fewer when 8,000 cuts it)
        assert 0 < first["next_cursor"] <= ticker_view.SECTION_PAGE
        assert first["next_cursor_for"] == "events"


def test_list_theses_a_card_with_no_record_says_so_in_every_detail():
    theses = fx.theses_list()
    for detail, limit in (("queue", None), ("full", None), ("queue", 1)):
        by_id, _ = _all_cards(theses, detail=detail, limit=limit)
        card = by_id[fx.uid("thesis", 10)]
        assert card["state"] is None and card["no_record"] is True, (detail, limit)
        assert card["record_asof"] is None and "basket_size" in card
        with_record = by_id[fx.uid("thesis", 1)]
        assert "no_record" not in with_record and "basket_size" in with_record


def test_get_thesis_a2_counts_cover_every_member_not_just_the_page():
    detail = fx.thesis_detail()
    detail["basket"] = [
        {
            **m,
            "signed_off": True,
            "authored_by": "operator_edited",
            "conviction": 3,
            "context_role": "payer",
        }
        for m in detail["basket"][:6]
    ]
    first, second, third, fourth, fifth, sixth = detail["basket"]
    first["signed_off"] = False  # one not signed off
    second["authored_by"] = "system_drafted"  # one system drafted
    third["conviction"] = None
    fourth["conviction"] = None  # two without conviction
    fifth["context_role"] = None  # one without a context role
    for m, label in zip(
        (first, second, third, fourth, fifth, sixth), fx.REAL_LINKS[:4] + fx.SILENT[:2]
    ):
        m["segment"] = label  # the last two members sit in silent links
    detail["exclusions"] = [{"ticker": "TK99"}]
    reply = thesis_view.view_thesis(detail, cursor=4)  # a page past the first four members
    assert reply["counts"] == {
        "members": 6,
        "voting": 4,
        "silent": 2,
        "not_signed_off": 1,
        "system_drafted": 1,
        "no_conviction": 2,
        "no_context_role": 1,
        "exclusions": 1,
    }
    assert reply["exclusions_count"] == 1
    assert (
        sum(len(s["members"]) for s in reply["segments"]) == 2
    )  # the page itself holds only the last two
    full = thesis_view.view_thesis(detail, mode="full")
    assert full["counts"] == reply["counts"]


def _busiest_lookup() -> dict:
    """The worst-case Ticker Lookup page for the default reply: every tape figure the grid can emit (one per
    ``dashboards.ticker_lookup._SPECS`` row, each with a long value, a note and a tone), two headline notes,
    the coiling detail, both leaders and every member gap; a company on 30 cards (two links each, a long name),
    archived on 3 and excluded from 3; 60 trigger events; 40 upcoming catalysts; 40 decisions with long reasons;
    94 filings with long headlines across 16 forms; three former tickers and every identity note. Validated
    through the route's wire model, so it cannot drift from the API shape."""
    from dashboards.ticker_lookup import _SPECS

    page = copy.deepcopy(fx.ticker_lookup())
    identity = page["identity"]
    identity["former_tickers"] = ["TK01A", "TK01B", "TK01C"]
    identity["cap"]["note"] = fx.text(120, 1)
    identity["adv_note"] = fx.text(120, 2)
    identity["flag"] = fx.text(120, 3)
    base_card = page["cards"]["rows"][0]
    page["cards"]["rows"] = [
        {
            **base_card,
            "thesis_id": fx.uid("thesis", 100 + c),
            "thesis_name": f"Thesis {c:02d} " + fx.text(60, c),
            "links": [{**base_card["links"][0], "link": link} for link in fx.REAL_LINKS[:2]],
            "context_role": "payer",
        }
        for c in range(30)
    ]
    page["cards"]["archived"] = [
        {"thesis_id": fx.uid("archived", k), "thesis_name": fx.text(60, k)} for k in range(3)
    ]
    page["cards"]["excluded"] = [
        {
            "thesis_id": fx.uid("excluded", k),
            "thesis_name": fx.text(60, k),
            "reason": fx.text(120, k),
        }
        for k in range(3)
    ]
    page = _many(page, 60, 40)
    tape = page["tape"]
    tape["figures"] = [
        {
            "member": member,
            "key": key,
            "group": group,
            "label": label or fx.text(24, i),
            "value": -123456.78901234567,
            "unit": "usd",
            "note": fx.text(60, i),  # the members' notes run 10 to about 40 characters
            "tone": "neg",
            "level": None,
            "on": None,
        }
        for i, (member, key, group, label, _signed) in enumerate(_SPECS)
    ]
    tape["leading"] = ["SPY", "IWM"]
    tape["coiling"] = True
    tape["coiling_detail"] = fx.text(160, 4)
    tape["headline_notes"] = [fx.text(140, 5), fx.text(140, 6)]
    tape["gaps"] = [
        {"member": f"m{k}", "label": "Member", "note": fx.text(60, k)} for k in range(4)
    ]
    page["decisions"] = [
        {
            "id": fx.uid("decision", k),
            "thesis_id": fx.uid("thesis", 100 + k % 30),
            "thesis_name": f"Thesis {k % 30:02d} " + fx.text(60, k),
            "action": ("take", "pass", "close")[k % 3],
            "decision_date": fx.ASOF,
            "shares": 12345.0,
            "price": 123.4567,
            "reason": fx.text(240, k),
            "voided": k % 7 == 0,
            "voids": None,
        }
        for k in range(40)
    ]
    forms = [f"FORM-{k:02d}" for k in range(16)]
    rows = [row for day in page["filings"]["days"] for row in day["rows"]]
    for n, row in enumerate(rows):
        row["headline"] = fx.text(240, n)
        row["form"] = forms[n % len(forms)]
    return fx._dump(fx.TickerLookupOut, page)


def test_lookup_ticker_default_floor_fits_on_the_busiest_page():
    """The default reply's floor (every list the size rule may shorten at none) fits the budget on the worst-case
    page, so a figure, card or note added to the page trips this test and not the read. The figure count comes from
    the grid's own table."""
    from dashboards.ticker_lookup import _SPECS

    page = _busiest_lookup()
    assert len(page["tape"]["figures"]) == len(_SPECS)
    reply = ticker_view.view_ticker(page, resolved=fx.ticker_resolve(), asof=fx.ASOF)
    assert size(reply) <= ticker_view.BUDGET
    assert len(reply["tape"]["figures"]) == len(_SPECS)  # the tape is never cut
    floor = copy.deepcopy(reply)
    for path, _section in ticker_view.TRIM_ORDER:
        node = floor
        for key in path[:-1]:
            node = node[key]
        node[path[-1]] = []
    floor["trimmed"] = {"/".join(p): s for p, s in ticker_view.TRIM_ORDER}
    parts = {k: size(v) for k, v in floor.items()}
    print("lookup_ticker floor:", size(floor), "chars", parts)
    assert size(floor) <= ticker_view.BUDGET, parts


def test_lookup_ticker_default_names_every_list_it_shortens_and_its_section():
    page = _busiest_lookup()
    reply = ticker_view.view_ticker(page, resolved=fx.ticker_resolve(), asof=fx.ASOF)
    full = {
        ("triggers", "events"): len(page["triggers"]["events"]),
        ("filings", "newest"): ticker_view.NEWEST_FILINGS,
        ("card_catalysts",): ticker_view.NEXT_CATALYSTS,
        ("cards", "archived"): len(page["cards"]["archived"]),
        ("cards", "excluded"): len(page["cards"]["excluded"]),
        ("decisions",): len(page["decisions"]),
        ("cards", "rows"): len(page["cards"]["rows"]),
    }
    cut = {}
    for path, section in ticker_view.TRIM_ORDER:
        node = reply
        for key in path:
            node = node[key]
        if len(node) < full[path]:
            cut["/".join(path)] = section
    assert cut, "the busiest page must need the size rule"
    assert reply["trimmed"] == cut
    # the rule shortens in order: a later list is cut only when every earlier one is empty
    order = ["/".join(p) for p, _ in ticker_view.TRIM_ORDER]
    last = max(order.index(k) for k in cut)
    for k in order[:last]:
        assert k in cut
    for k in order[:last]:
        node = reply
        for key in k.split("/"):
            node = node[key]
        assert node == [], k
    # every list keeps its total beside it
    assert reply["triggers"]["events_total"] == 60
    assert reply["filings"]["listed"] == 94
    assert reply["card_catalysts_upcoming"] == 40
    assert reply["cards"]["archived_total"] == 3 and reply["cards"]["excluded_total"] == 3
    assert reply["decisions_total"] == 40
    assert reply["cards"]["rows_total"] == 30
    # the first list cut is the cursor's
    assert reply["next_cursor_for"] == "triggers/events" and reply["next_cursor"] == 0
    # the everyday page cuts only its events; a reply under the budget names nothing
    everyday = fx.ticker_lookup()
    plain = ticker_view.view_ticker(everyday, resolved=fx.ticker_resolve(), asof=fx.ASOF)
    assert plain["trimmed"] == {"triggers/events": "triggers"}
    assert plain["decisions_total"] == 0 and plain["cards"]["rows_total"] == 2
    everyday["triggers"]["events"] = everyday["triggers"]["events"][:2]
    small = ticker_view.view_ticker(everyday, resolved=fx.ticker_resolve(), asof=fx.ASOF)
    assert "trimmed" not in small and small["next_cursor"] is None


@pytest.mark.parametrize(
    "section,key,count", [("cards", "cards", 30), ("decisions", "decisions", 40)]
)
def test_lookup_ticker_cards_and_decisions_sections_page_to_the_end(section, key, count):
    page = _busiest_lookup()
    seen, sizes = walk(
        lambda c: ticker_view.view_ticker(
            page, resolved=fx.ticker_resolve(), asof=fx.ASOF, section=section, cursor=c
        ),
        [key],
        lambda item: item["thesis_id"] if key == "cards" else item["id"],
    )
    source = page["cards"]["rows"] if key == "cards" else page["decisions"]
    assert seen == [item["thesis_id"] if key == "cards" else item["id"] for item in source]
    assert len(seen) == count and max(sizes) <= ticker_view.BUDGET
    first = ticker_view.view_ticker(
        page, resolved=fx.ticker_resolve(), asof=fx.ASOF, section=section
    )
    assert first["section"] == section and first[f"{key}_total"] == count
    assert len(first[key]) <= ticker_view.SECTION_PAGE
    if key == "cards":  # the same row shape as the default reply's cards.rows
        default = ticker_view.view_ticker(
            fx.ticker_lookup(), resolved=fx.ticker_resolve(), asof=fx.ASOF
        )
        assert set(first["cards"][0]) == set(default["cards"]["rows"][0])
        assert first["counted"] == page["cards"]["counted"]
        assert first["archived"] == page["cards"]["archived"]
        assert first["excluded"] == page["cards"]["excluded"]
    else:
        assert first["decisions_voided"] == page["decisions_voided"]


def test_lookup_ticker_copies_not_yet_created_so_a_zero_row_reply_is_explained():
    page = fx.ticker_lookup()
    page["cards"]["not_yet_created"] = 2
    reply = ticker_view.view_ticker(page, resolved=fx.ticker_resolve(), asof=fx.ASOF)
    assert reply["cards"]["not_yet_created"] == 2


def test_get_data_flags_says_what_could_not_be_read():
    """An unread check is told apart from no flag, on the name and on the whole card."""
    payload = fx.data_flags_one()
    clean = flags_view.view_data_flags(payload, asof=fx.ASOF, thesis=THESIS)
    assert (clean["members_unread"], clean["unread"]) == (0, [])
    said = {"kind": "k", "label": "Fundamentals checks", "reason": "The file is missing."}
    payload["members"][0]["unread"] = [said]
    payload["unread"] = [{**said, "label": "Nightly run records"}]
    reply = flags_view.view_data_flags(payload, asof=fx.ASOF, thesis=THESIS)
    assert reply["members_unread"] == 1
    assert reply["members"][0]["unread"] == [
        {"label": "Fundamentals checks", "reason": "The file is missing."}
    ]
    assert reply["unread"][0]["label"] == "Nightly run records"
