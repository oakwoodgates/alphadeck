"""The steward tools (``get_splits`` and ``get_admin_status``) through the official MCP client as a steward, against the
fake API: the default replies, every section, the shared rejections, the budget and the read-only guarantee. Synthetic
data only (``tests/agent_tools/admin_fixtures.py``); no DB.
"""

from __future__ import annotations

import asyncio
import json

import pytest

pytest.importorskip("mcp")

from mcp.client.client import Client  # noqa: E402

from agent_tools import server as server_mod  # noqa: E402
from agent_tools.budget import size  # noqa: E402
from agent_tools.client import ApiClient  # noqa: E402
from agent_tools.principal import CURRENT_PRINCIPAL, Principal  # noqa: E402
from agent_tools.views.admin import shared_facts as shared_facts_view  # noqa: E402
from tests.agent_tools import admin_fixtures as afx  # noqa: E402
from tests.agent_tools.fake_api import FakeApi  # noqa: E402
from tests.agent_tools.fixtures import uid  # noqa: E402

STEWARD = Principal(frozenset({"read", "steward"}), "s", "pat")
BUDGET = 8_000


def call(api: FakeApi, tool: str, **args):
    """One tool call as the steward: the CallToolResult."""

    async def go():
        client = ApiClient("http://127.0.0.1:8001", transport=api.transport())
        reset = CURRENT_PRINCIPAL.set(STEWARD)
        try:
            async with Client(server_mod.build_server(lambda: client)) as session:
                return await session.call_tool(tool, args)
        finally:
            CURRENT_PRINCIPAL.reset(reset)
            await client.aclose()

    return asyncio.run(go())


def ok(api: FakeApi, tool: str, **args) -> dict:
    result = call(api, tool, **args)
    assert not result.is_error, result.content[0].text
    assert len(result.content[0].text) <= BUDGET
    return result.structured_content


def failed(api: FakeApi, tool: str, **args) -> dict:
    result = call(api, tool, **args)
    assert result.is_error
    return json.loads(result.content[0].text)


# --- get_splits ----------------------------------------------------------------------------------------------


def test_the_default_splits_reply_is_the_counts_and_the_needs_review_rows_in_the_apis_order():
    api = FakeApi()
    reply = ok(api, "get_splits")
    assert reply["asof"] is None and reply["source"] == "live"
    assert reply["counts"] == {
        "needs_review": 3,
        "announced": 1,
        "confirmed": 3,
        "set_aside": 1,
        "unlisted_jumps": 1,
        "dismissed_jumps": 1,
        "total": 8,
        "needs_review_by_reason": {
            "sources_differ": 1,
            "extractor_abstained": 1,
            "one_source": 1,
        },
        # F1-4: the filings the list could not place; on_list = listed_near cites it or states its ratio (TK01)
        "unplaced": 2,
        "unplaced_dismissed": 1,
        "unplaced_on_list": 1,
        "called_off": 0,  # F10: no filing calls a listed split off on this list
    }
    assert [r["review_reason"] for r in reply["needs_review"]] == [
        "sources_differ",
        "extractor_abstained",
        "one_source",
    ]
    assert "unlisted_jumps_error" not in reply
    assert [r["ticker"] for r in reply["needs_review"]] == [
        "TK01",
        "TK02",
        "TK03",
    ]  # the API's order
    first = reply["needs_review"][0]
    assert first["name"] == "Company 01"
    assert first["confirm_options"] == ["SEC: 1-for-10", "Massive.com: 1-for-10"]
    assert first["sec"]["passage"] == afx.splits()["needs_review"][0]["sec"]["passage"][:300]
    assert first["sec"]["passage_chars"] == afx.PASSAGE_CHARS
    assert first["polygon"] == {"execution_date": "2026-11-02", "ratio_label": "1-for-10"}
    assert reply["needs_review"][1]["sec"]["abstain_reason"] == "two ratios in the passage"
    assert reply["needs_review"][2]["sec"] is None
    assert "restore_to" not in first  # only a set-aside row carries it
    assert [j["ticker"] for j in reply["jumps"]] == ["TK08"]  # the unlisted jump only
    jump = reply["jumps"][0]
    assert set(jump) == {
        "ticker",
        "prior_date",
        "step_date",
        "prior_close",
        "close",
        "step",
        "label",
        "sessions_since",
    }
    assert reply["next_cursor"] is None


def test_the_reason_counts_sum_to_the_needs_review_count_and_reason_narrows_the_section():
    api = FakeApi()
    counts = ok(api, "get_splits")["counts"]
    assert sum(counts["needs_review_by_reason"].values()) == counts["needs_review"]
    reply = ok(api, "get_splits", section="needs_review", reason="sources_differ")
    assert [r["ticker"] for r in reply["needs_review"]] == ["TK01"]
    assert reply["total"] == 1 and reply["narrowed"] == {"reason": "sources_differ"}
    both = ok(api, "get_splits", section="needs_review")
    assert both["total"] == 3 and "narrowed" not in both
    # the reason is applied by the view: the API is asked for the whole list
    assert all(path == "/admin/splits" for _, path, _ in api.requests)


def test_reason_is_refused_on_another_section_and_an_unknown_one_names_the_three():
    api = FakeApi()
    err = failed(api, "get_splits", section="announced", reason="sources_differ")
    assert err["code"] == "invalid_arguments"
    assert err["message"] == "reason narrows section=needs_review only."
    err = failed(api, "get_splits", section="needs_review", reason="nope")
    assert err["code"] == "invalid_arguments"
    assert "sources_differ, extractor_abstained, one_source" in err["message"]


def test_an_unlisted_jumps_error_is_copied():
    body = afx.splits()
    body["unlisted_jumps_error"] = "the bar read failed"
    reply = ok(FakeApi(splits=body), "get_splits")
    assert reply["unlisted_jumps_error"] == "the bar read failed"


@pytest.mark.parametrize(
    "section,tickers",
    [
        ("needs_review", ["TK01", "TK02", "TK03"]),
        ("announced", ["TK04"]),
        ("confirmed", ["TK05", "TK01", "TK06"]),
        ("set_aside", ["TK07"]),
    ],
)
def test_a_bucket_section_pages_that_bucket_in_the_apis_order(section, tickers):
    reply = ok(FakeApi(), "get_splits", section=section)
    assert reply["section"] == section and reply["total"] == len(tickers)
    assert [r["ticker"] for r in reply[section]] == tickers


def test_a_set_aside_row_carries_its_restore_target_and_a_cut_note():
    row = ok(FakeApi(), "get_splits", section="set_aside")["set_aside"][0]
    assert row["restore_to"] == "needs_review" and row["actions"] == ["restore"]
    assert len(row["note"]) == 200 and row["note_total_chars"] > 200


def test_a_split_confirmed_with_cited_values_carries_its_citation_and_the_tape_override():
    """D3: the steward's cited values ride the brief row (copied from the API); a source-confirmed row carries
    neither key."""
    body = afx.splits()
    body["confirmed"][0].update(
        value_source="steward",
        decided_by="you (cited values), 11-25",
        cited_url="https://example.test/6-k",
        tape_override=False,
    )
    rows = ok(FakeApi(splits=body), "get_splits", section="confirmed")["confirmed"]
    assert (rows[0]["cited_url"], rows[0]["tape_override"]) == ("https://example.test/6-k", False)
    assert rows[0]["decided_by"] == "you (cited values), 11-25"
    assert "cited_url" not in rows[1] and "tape_override" not in rows[1]


def test_an_open_row_carries_the_first_bar_and_the_share_count_a_confirm_rescales():
    """W2-8: a needs-review or announced row carries the API's ``first_bar`` (the first stored bar: a split on or
    before it adjusts no tape) and ``shares_rescaled`` (the count a confirm puts on the new scale), copied, never
    derived; a row without them (a settled split, a company with no bars or no count) carries neither key.
    """
    body = afx.splits()
    body["needs_review"][1].update(first_bar=None, shares_rescaled=None)
    api = FakeApi(splits=body)
    first, second, _ = ok(api, "get_splits")["needs_review"]
    assert first["first_bar"] == "2025-03-14"
    assert first["shares_rescaled"] == {"count": 13_524_682.0, "date": "2026-07-31"}
    assert "first_bar" not in second and "shares_rescaled" not in second
    (announced,) = ok(api, "get_splits", section="announced")["announced"]
    assert (
        announced["first_bar"] == "2025-03-14"
        and announced["shares_rescaled"]["date"] == "2026-07-31"
    )
    confirmed = ok(api, "get_splits", section="confirmed")["confirmed"]
    assert all("first_bar" not in r and "shares_rescaled" not in r for r in confirmed)
    entry = ok(api, "get_splits", section="one", t="TK01")["entries"][0]
    assert entry["first_bar"] == "2025-03-14" and entry["shares_rescaled"]["count"] == 13_524_682.0


SAME_BRIEF = {"effective_date", "label", "status", "same_ratio", "cites_filing", "days_from"}


def test_an_open_row_carries_the_listed_splits_of_its_ratio_near_it_when_stated():
    """F8-3: a needs-review or announced row carries the API's ``same_ratio_listed`` (the other splits on the list of
    its exact ratio within 180 days, nearest first) when stated, each entry brief (no version id or key date), copied
    in the API's order, never derived; a row the API states none for carries no key. section=one carries it whole.
    """
    body = afx.splits()
    near = afx.same_ratio_near(4, "needs_review", effective_date="2027-03-01", days_from=119)
    body["announced"][0]["same_ratio_listed"] = [near]
    api = FakeApi(splits=body)
    first, second, third = ok(api, "get_splits")["needs_review"]
    assert first["same_ratio_listed"] == [
        {
            "effective_date": "2026-06-01",
            "label": "1-for-10",
            "status": "confirmed",
            "same_ratio": True,
            "cites_filing": False,
            "days_from": -154,
        }
    ]
    assert "same_ratio_listed" not in second and "same_ratio_listed" not in third
    (announced,) = ok(api, "get_splits", section="announced")["announced"]
    assert announced["same_ratio_listed"] == [{k: near[k] for k in SAME_BRIEF}]
    for section in ("confirmed", "set_aside"):
        assert all(
            "same_ratio_listed" not in r for r in ok(api, "get_splits", section=section)[section]
        )
    entry = ok(api, "get_splits", section="one", t="TK01")["entries"][0]
    assert entry["same_ratio_listed"] == body["needs_review"][0]["same_ratio_listed"]  # whole
    assert entry["same_ratio_listed"][0]["version_id"] == body["confirmed"][1]["version_id"]


def test_a_forty_row_list_naming_two_splits_of_its_ratio_on_every_row_fits_the_budget():
    """F8-3: the default reply stays within the budget when every open row names the most the API names (two), and
    the cursor reads on from the first row it left out."""
    body = afx.splits(extra_needs_review=37, extra_same_ratio=True)
    api = FakeApi(splits=body)
    reply = ok(api, "get_splits")
    shown = len(reply["needs_review"])
    assert 1 <= shown < 40 and size(reply) <= BUDGET
    assert reply["next_cursor"] == shown and reply["next_cursor_for"] == "needs_review"
    assert all(len(r["same_ratio_listed"]) == 2 for r in reply["needs_review"][3:])
    more = ok(api, "get_splits", section="needs_review", cursor=shown)
    assert more["needs_review"][0]["ticker"] == body["needs_review"][shown]["ticker"]


# --- F10: the filings that call a listed split off (``called_off``) -------------------------------------------

CALLOFF_BRIEF = {
    "accession",
    "form",
    "filed",
    "kind",
    "ratio_label",
    "same_ratio",
    "days_from",
    "source",
    "seen_on",
    "passage",
    "passage_chars",
}
CALLOFF_ENTRY = {"ticker", "name", "key_date", "effective_date", "label", "status", "called_off"}


def test_the_default_reply_counts_and_lists_every_split_a_filing_calls_off_in_any_bucket():
    """F10: the default reply counts the entries the API names a call-off for (``counts.called_off``, any bucket)
    and lists them in the API's bucket order, each with its call-offs in the API's order (its ratio first), each a
    brief: the passage cut at 300 with its full length, no URL or document. A needs-review row carries its own; a
    row without carries no key; a list with none counts 0 and lists none."""
    body = afx.splits(called_off=True)
    reply = ok(FakeApi(splits=body), "get_splits")
    assert reply["counts"]["called_off"] == 3
    assert [(e["ticker"], e["status"]) for e in reply["called_off"]] == [
        ("TK02", "needs_review"),
        ("TK05", "confirmed"),
        ("TK07", "rejected"),
    ]
    assert all(set(e) == CALLOFF_ENTRY for e in reply["called_off"])
    two, five, _ = reply["called_off"]
    listed = body["confirmed"][0]["called_off"]
    assert [c["accession"] for c in five["called_off"]] == [c["accession"] for c in listed]
    first = five["called_off"][0]
    assert set(first) == CALLOFF_BRIEF
    assert (first["kind"], first["ratio_label"], first["same_ratio"], first["days_from"]) == (
        "decision",
        "1-for-10",
        True,
        -1,
    )
    assert first["passage"] == listed[0]["passage"][:300]
    assert first["passage_chars"] == afx.CALLOFF_PASSAGE_CHARS
    assert (five["effective_date"], five["label"]) == ("2026-11-02", "1-for-10")
    (vote,) = two["called_off"]
    assert (vote["kind"], vote["ratio_label"], vote["same_ratio"], vote["source"]) == (
        "failed_vote",
        None,
        None,
        "check",
    )
    rows = {r["ticker"]: r for r in reply["needs_review"]}
    assert rows["TK02"]["called_off"] == two["called_off"]
    assert "called_off" not in rows["TK01"] and "called_off" not in rows["TK03"]
    plain = ok(FakeApi(), "get_splits")
    assert plain["counts"]["called_off"] == 0 and plain["called_off"] == []
    assert all("called_off" not in r for r in plain["needs_review"])


def test_a_row_in_any_bucket_carries_its_call_offs_brief_and_section_one_carries_them_whole():
    """F10: every bucket section's row carries the API's ``called_off`` as briefs when stated (any status, unlike
    ``same_ratio_listed``); section=one carries it whole (URL, document, the passage uncut)."""
    body = afx.splits(called_off=True)
    api = FakeApi(splits=body)
    pages = {s: ok(api, "get_splits", section=s)[s] for s in afx.SPLIT_BUCKETS}
    named = {
        s: {r["ticker"]: len(r.get("called_off") or []) for r in rows} for s, rows in pages.items()
    }
    assert named == {
        "needs_review": {"TK01": 0, "TK02": 1, "TK03": 0},
        "announced": {"TK04": 0},
        "confirmed": {"TK05": 2, "TK01": 0, "TK06": 0},
        "set_aside": {"TK07": 1},
    }
    briefs = [c for rows in pages.values() for r in rows for c in r.get("called_off", [])]
    assert len(briefs) == 4 and all(set(c) == CALLOFF_BRIEF for c in briefs)
    assert all(
        ("called_off" in r) == (r["ticker"] in ("TK02", "TK05", "TK07"))
        for rows in pages.values()
        for r in rows
    )
    assert pages["set_aside"][0]["called_off"][0]["same_ratio"] is False
    (entry,) = ok(api, "get_splits", section="one", t="TK05")["entries"]
    assert entry["called_off"] == body["confirmed"][0]["called_off"]  # whole
    assert entry["called_off"][0]["url"] and len(entry["called_off"][0]["passage"]) == 450


@pytest.mark.parametrize("extra", [0, 4, 8, 37])
def test_the_default_reply_keeps_every_call_off_while_it_cuts_needs_review_rows_and_unplaced_filings(
    extra,
):
    """F10: the call-off list rides the default reply whole: the unplaced briefs are dropped and the needs-review rows
    cut (each open row naming two splits of its ratio) before it is, so the call-off of a row the cut left out is
    still shown and counted."""
    body = afx.splits(
        extra_needs_review=extra, extra_unplaced=5, extra_same_ratio=True, called_off=True
    )
    reply = ok(FakeApi(splits=body), "get_splits")
    assert size(reply) <= BUDGET
    tickers = ["TK02", *([body["needs_review"][-1]["ticker"]] if extra else []), "TK05", "TK07"]
    assert reply["counts"]["called_off"] == len(tickers)
    assert [e["ticker"] for e in reply["called_off"]] == tickers
    if extra == 37:
        assert reply["next_cursor_for"] == "needs_review" and reply["unplaced"] == []
        assert tickers[1] not in {r["ticker"] for r in reply["needs_review"]}


def test_a_call_off_list_too_long_for_the_reply_is_cut_last_and_counted_whole():
    """F10: when a filing calls off every row of a forty-row list, the needs-review rows are cut to one first, then
    the call-off list to what room is left: the reply still fits, counts every one and its cursor is the
    needs-review list's."""
    body = afx.splits(extra_needs_review=37, extra_same_ratio=True, called_off=True)
    for k, row in enumerate(body["needs_review"][3:]):
        row["called_off"] = [afx.called_off_row(20 + k, "2026-10-31", days_from=-2)]
    body = afx.split_list(body)
    reply = ok(FakeApi(splits=body), "get_splits")
    assert size(reply) <= BUDGET and len(reply["needs_review"]) == 1
    assert reply["counts"]["called_off"] == 40 and 0 < len(reply["called_off"]) < 40
    assert (reply["next_cursor_for"], reply["next_cursor"]) == ("needs_review", 1)
    listed = [e["ticker"] for b in afx.SPLIT_BUCKETS for e in body[b] if e["called_off"]]
    assert [e["ticker"] for e in reply["called_off"]] == listed[: len(reply["called_off"])]


def test_a_bucket_section_continues_at_its_cursor():
    reply = ok(FakeApi(), "get_splits", section="confirmed", cursor=1)
    assert [r["ticker"] for r in reply["confirmed"]] == ["TK01", "TK06"]


def test_the_jumps_section_pages_unlisted_then_dismissed_together():
    reply = ok(FakeApi(), "get_splits", section="jumps")
    assert [j["ticker"] for j in reply["unlisted"]] == ["TK08"]
    dismissed = reply["dismissed"][0]
    assert dismissed["ticker"] == "TK06" and dismissed["dismissed_at"] == "2026-11-04T15:00:00Z"
    assert len(dismissed["dismissed_reason"]) == 120
    assert reply["totals"] == {"unlisted": 1, "dismissed": 1}
    second = ok(FakeApi(), "get_splits", section="jumps", cursor=1)
    assert second["unlisted"] == [] and [j["ticker"] for j in second["dismissed"]] == ["TK06"]


# --- F1-4: the split filings the list could not place (``unplaced``) -------------------------------------------

UNPLACED_BRIEF = {
    "ticker",
    "name",
    "accession",
    "form",
    "filed",
    "reason",
    "ratio_label",
    "source",
    "seen_on",
    "listed_near",
    "passage",
    "passage_chars",
}


def test_the_default_reply_carries_the_first_unplaced_filings_as_briefs_newest_filing_first():
    """F1-4: the default reply lists the undismissed unplaced filings in the API's order (newest filing first), each
    a brief: the passage cut at 300 with its full length, ``listed_near`` without its version id, no URL; the
    dismissed one is counted, not listed."""
    api = FakeApi()
    reply = ok(api, "get_splits")
    rows = reply["unplaced"]
    assert [(r["ticker"], r["filed"]) for r in rows] == [
        ("TK09", "2026-10-30"),
        ("TK01", "2026-10-25"),
    ]
    assert all(set(r) == UNPLACED_BRIEF for r in rows)
    nine, one = rows
    full = afx.splits()["unplaced"][0]["passage"]
    assert nine["passage"] == full[:300] and nine["passage_chars"] == afx.UNPLACED_PASSAGE_CHARS
    assert (nine["ratio_label"], nine["reason"], nine["listed_near"]) == (
        "1-for-20",
        "ratio but no date",
        None,
    )
    assert one["source"] == "check" and one["seen_on"] == "2026-11-01"
    assert one["listed_near"] == {
        "effective_date": "2026-11-02",
        "label": "1-for-10",
        "status": "needs_review",
        "same_ratio": True,
        "cites_filing": False,
        "days_from": 8,
    }
    assert reply["next_cursor"] is None and reply["sections"]["unplaced"] is None
    assert [p for _, p, _ in api.requests] == ["/admin/splits"]


def test_the_default_reply_shows_five_unplaced_filings_and_counts_them_all():
    reply = ok(FakeApi(splits=afx.splits(extra_unplaced=5)), "get_splits")
    assert reply["counts"]["unplaced"] == 7 and reply["counts"]["unplaced_on_list"] == 1
    assert [r["ticker"] for r in reply["unplaced"]] == ["TK09", "TK01", "TK30", "TK31", "TK32"]
    # a head of the list, not a budget cut: section=unplaced reads on
    assert reply["next_cursor"] is None


def test_an_unplaced_error_is_copied():
    body = afx.splits()
    body["unplaced_error"] = "OSError: the newest run artifact is unreadable"
    reply = ok(FakeApi(splits=body), "get_splits")
    assert reply["unplaced_error"] == "OSError: the newest run artifact is unreadable"


def test_unplaced_on_list_counts_a_filing_the_list_cites_or_lists_at_its_ratio_and_nothing_else():
    body = afx.splits()
    near = body["unplaced"][1]["listed_near"]
    # another ratio, near: not on the list
    body["unplaced"][0]["listed_near"] = {**near, "same_ratio": False, "days_from": 3}
    assert ok(FakeApi(splits=body), "get_splits")["counts"]["unplaced_on_list"] == 1
    body["unplaced"][0]["listed_near"] = {**near, "same_ratio": None, "cites_filing": True}
    assert ok(FakeApi(splits=body), "get_splits")["counts"]["unplaced_on_list"] == 2


@pytest.mark.parametrize("extra", range(0, 12))
def test_the_default_reply_drops_unplaced_filings_before_any_needs_review_row(extra):
    """F1-4: the quiet unplaced list is cut first: a reply that shows any unplaced filing shows every needs-review
    row, and when the needs-review list itself is cut no unplaced filing is shown and the cursor is the loud
    list's. A partial unplaced cut names section=unplaced's cursor."""
    body = afx.splits(extra_needs_review=extra, extra_unplaced=5)
    reply = ok(FakeApi(splits=body), "get_splits")
    shown = len(reply["unplaced"])
    whole = len(reply["needs_review"]) == len(body["needs_review"])
    assert whole or shown == 0
    if not whole:
        assert reply["next_cursor_for"] == "needs_review"
        assert reply["next_cursor"] == len(reply["needs_review"])
    elif shown < 5:
        assert (reply["next_cursor_for"], reply["next_cursor"]) == ("unplaced", shown)
        more = ok(FakeApi(splits=body), "get_splits", section="unplaced", cursor=shown)
        assert more["unplaced"][0]["accession"] == body["unplaced"][shown]["accession"]
    else:
        assert reply["next_cursor"] is None
    assert size(reply) <= BUDGET


def test_the_unplaced_trim_cuts_partway_on_some_list_and_drops_all_on_a_long_one():
    """The parametrized invariant above is not vacuous: some needs-review length cuts the unplaced briefs partway,
    and a forty-row list shows none."""
    partial = [
        k
        for k in range(0, 12)
        if 0
        < len(ok(FakeApi(splits=afx.splits(k, extra_unplaced=5)), "get_splits")["unplaced"])
        < 5
    ]
    assert partial
    reply = ok(FakeApi(splits=afx.splits(extra_needs_review=37, extra_unplaced=5)), "get_splits")
    assert reply["unplaced"] == [] and reply["counts"]["unplaced"] == 7


def test_the_unplaced_section_pages_the_listed_then_the_dismissed_filings_with_one_cursor():
    api = FakeApi()
    reply = ok(api, "get_splits", section="unplaced")
    assert reply["section"] == "unplaced"
    assert reply["totals"] == {"unplaced": 2, "unplaced_dismissed": 1}
    assert [r["ticker"] for r in reply["unplaced"]] == ["TK09", "TK01"]
    (gone,) = reply["unplaced_dismissed"]
    assert gone["ticker"] == "TK05" and gone["dismissed_at"] == "2026-11-04T16:00:00Z"
    assert len(gone["dismissed_reason"]) == 120 and gone["listed_near"]["days_from"] == 23
    assert set(gone) == UNPLACED_BRIEF | {"dismissed_at", "dismissed_reason"}
    assert all(set(r) == UNPLACED_BRIEF for r in reply["unplaced"])
    second = ok(api, "get_splits", section="unplaced", cursor=2)
    assert second["unplaced"] == []
    assert [r["ticker"] for r in second["unplaced_dismissed"]] == ["TK05"]
    assert [p for _, p, _ in api.requests] == ["/admin/splits", "/admin/splits"]


def test_a_long_unplaced_list_pages_within_the_budget_and_every_filing_reads_once():
    body = afx.splits(extra_unplaced=30)
    api = FakeApi(splits=body)
    seen: list[str] = []
    cursor, calls = 0, 0
    while True:
        reply = ok(api, "get_splits", section="unplaced", cursor=cursor)
        seen += [r["accession"] for r in reply["unplaced"] + reply["unplaced_dismissed"]]
        calls += 1
        if reply["next_cursor"] is None:
            break
        assert reply["next_cursor_for"] == "unplaced" and reply["next_cursor"] > cursor
        cursor = reply["next_cursor"]
        assert calls < 20
    assert calls > 1
    assert seen == [r["accession"] for r in body["unplaced"] + body["unplaced_dismissed"]]


def test_one_carries_the_tickers_unplaced_filings_in_full_dismissed_ones_too():
    body = afx.splits()
    one = ok(FakeApi(splits=body), "get_splits", section="one", t="tk01")
    assert one["found"] == 2 and one["totals"]["unplaced"] == 1
    (row,) = one["unplaced"]
    listed = body["unplaced"][1]
    assert row["url"] == listed["url"] and row["document"] == listed["document"]
    assert row["passage"] == listed["passage"]
    assert row["passage_chars"] == afx.UNPLACED_PASSAGE_CHARS
    assert row["listed_near"] == listed["listed_near"]  # whole, its version id included
    gone = ok(FakeApi(splits=body), "get_splits", section="one", t="TK05")["unplaced"]
    assert [r["dismissal_id"] for r in gone] == [body["unplaced_dismissed"][0]["dismissal_id"]]
    only = ok(FakeApi(splits=body), "get_splits", section="one", t="TK09")
    assert only["found"] == 0 and only["entries"] == [] and len(only["unplaced"]) == 1


def test_the_get_splits_description_names_the_unplaced_section():
    async def go():
        client = ApiClient("http://127.0.0.1:8001", transport=FakeApi().transport())
        reset = CURRENT_PRINCIPAL.set(STEWARD)
        try:
            async with Client(server_mod.build_server(lambda: client)) as session:
                return {t.name: t for t in (await session.list_tools()).tools}["get_splits"]
        finally:
            CURRENT_PRINCIPAL.reset(reset)
            await client.aclose()

    tool = asyncio.run(go())
    assert "section=unplaced" in tool.description and "listed_near" in tool.description
    assert "same_ratio_listed" in tool.description  # F8-3
    assert "called_off" in tool.description  # F10
    assert "unplaced" in tool.input_schema["properties"]["section"]["description"]


def test_one_reads_every_entry_and_jump_of_a_ticker_in_full_across_buckets():
    api = FakeApi()
    reply = ok(api, "get_splits", section="one", t="tk01")  # lower case matches
    assert reply["t"] == "tk01" and reply["found"] == 2
    assert [e["status"] for e in reply["entries"]] == ["needs_review", "confirmed"]
    entry = reply["entries"][0]
    assert entry["version_id"] and entry["sec"]["url"] and entry["sec"]["document"]
    assert len(entry["sec"]["passage"]) == afx.PASSAGE_CHARS  # under 1,500: whole
    assert entry["sec"]["passage_chars"] == afx.PASSAGE_CHARS
    assert [o["source"] for o in entry["confirm_options"]] == ["sec", "polygon"]
    assert reply["jumps"] == []
    jumped = ok(api, "get_splits", section="one", t="TK08")
    assert jumped["found"] == 0 and len(jumped["jumps"]) == 1
    assert len(jumped["jumps"][0]["after"]) == 3 and "prior_volume" in jumped["jumps"][0]


def test_the_brief_polygon_block_carries_massives_label_only_when_stated():
    """W6-1: the API's ``polygon.adjustment_type`` (Massive.com's own label) rides the brief block when stated; a row
    with none (stored before the label, or from the v3 endpoint) keeps the two keys it always had.
    """
    body = afx.splits()
    body["needs_review"][0]["polygon"]["adjustment_type"] = "stock_dividend"
    reply = ok(FakeApi(splits=body), "get_splits")
    assert reply["needs_review"][0]["polygon"] == {
        "execution_date": "2026-11-02",
        "ratio_label": "1-for-10",
        "adjustment_type": "stock_dividend",
    }
    assert reply["needs_review"][1]["polygon"] == {
        "execution_date": "2026-11-02",
        "ratio_label": "1-for-10",
    }
    one = ok(FakeApi(splits=body), "get_splits", section="one", t="TK01")
    assert one["entries"][0]["polygon"]["adjustment_type"] == "stock_dividend"


def test_one_for_an_unlisted_ticker_is_an_empty_page_not_an_error():
    reply = ok(FakeApi(), "get_splits", section="one", t="TK99")
    assert reply["found"] == 0 and reply["entries"] == [] and reply["jumps"] == []


def test_one_matches_the_massive_row_ticker_when_the_master_ticker_is_null():
    body = afx.splits()
    body["needs_review"][2]["ticker"] = None
    body["needs_review"][2]["polygon"]["ticker"] = "TK03"
    reply = ok(FakeApi(splits=body), "get_splits", section="one", t="tk03")
    assert reply["found"] == 1


def test_the_full_entry_cuts_a_passage_over_1500_characters_and_says_so():
    body = afx.splits()
    body["needs_review"][0]["sec"]["passage"] = "x" * 2_000
    reply = ok(FakeApi(splits=body), "get_splits", section="one", t="TK01")
    sec = reply["entries"][0]["sec"]
    assert len(sec["passage"]) == 1_500 and sec["passage_chars"] == 2_000


def test_one_reads_the_tape_around_each_open_entry_and_no_other_reply_reads_it():
    """W5-1: section=one attaches each needs-review or announced entry's stored tape window (the API's ``GET
    .../tape``, copied whole: each bar as first served beside its newest close); a confirmed entry carries none. The
    default reply and a bucket section ask the API for the list only.
    """
    api = FakeApi()
    listed = afx.splits()
    open_entry, confirmed = ok(api, "get_splits", section="one", t="TK01")["entries"]
    tape = open_entry["tape"]
    assert tape == afx.split_tape(open_entry["version_id"], open_entry["key_date"])
    assert tape["around"] == open_entry["key_date"] and len(tape["bars"]) == 10
    restated = tape["bars"][0]
    assert (
        restated["restated"] is True
        and restated["close"] == 19.5
        and restated["newest_close"] == 1.95
    )
    assert "tape" not in confirmed and "tape_error" not in open_entry
    announced = ok(api, "get_splits", section="one", t="TK04")["entries"][0]
    assert (
        announced["status"] == "announced" and announced["tape"]["around"] == announced["key_date"]
    )
    ok(api, "get_splits")
    ok(api, "get_splits", section="needs_review")
    ok(api, "get_splits", section="one", t="TK05")  # confirmed only: no tape read
    v1, v4 = listed["needs_review"][0]["version_id"], listed["announced"][0]["version_id"]
    assert [p for _, p, _ in api.requests] == [
        "/admin/splits",
        f"/admin/splits/{v1}/tape",
        "/admin/splits",
        f"/admin/splits/{v4}/tape",
        "/admin/splits",
        "/admin/splits",
        "/admin/splits",
    ]


def test_a_failed_tape_read_is_named_on_its_entry_and_the_entry_still_reads():
    reply = ok(FakeApi(tape_status=500), "get_splits", section="one", t="TK01")
    entry = reply["entries"][0]
    assert "tape" not in entry and entry["tape_error"] == "The API answered HTTP 500."
    assert entry["version_id"] and reply["found"] == 2


def test_one_with_many_open_entries_reads_at_most_three_tapes_a_call_and_pages_within_the_budget():
    """Four open TK01 entries, each with a passage over the full cut: every page fits the budget, each call reads
    at most three tapes (from its cursor on), and every open entry carries its tape on the page that shows it.
    """
    body = afx.splits()
    for k in range(3):
        row = afx.needs_review_row(
            1, version_id=uid("split-version", 1, "more", k), key_date=f"2026-0{k + 6}-01"
        )
        body["needs_review"].append(row)
    for row in body["needs_review"]:
        row["sec"] = row["sec"] and {**row["sec"], "passage": "x" * 2_000}
    api = FakeApi(splits=body)
    shown: list[dict] = []
    cursor, calls = 0, 0
    while True:
        before = len(api.requests)
        reply = ok(api, "get_splits", section="one", t="TK01", cursor=cursor)
        tapes = [p for _, p, _ in api.requests[before:] if p.endswith("/tape")]
        assert len(tapes) <= 3
        shown += reply["entries"]
        calls += 1
        if reply["next_cursor"] is None:
            break
        assert reply["next_cursor"] > cursor and calls < 10
        cursor = reply["next_cursor"]
    assert calls > 1  # it paged
    open_rows = [e for e in shown if e["status"] == "needs_review"]
    assert len(open_rows) == 4 and all(e["tape"]["bars"] for e in open_rows)
    assert all("tape" not in e for e in shown if e["status"] == "confirmed")


@pytest.mark.parametrize(
    "args,needle",
    [
        ({"t": "TK01"}, "t narrows section=one only."),
        ({"section": "needs_review", "t": "TK01"}, "t narrows section=one only."),
        ({"section": "one"}, "section=one of `get_splits` needs t"),
        (
            {"section": "bogus"},
            "Unknown section 'bogus'; `get_splits` has: needs_review, announced, confirmed, set_aside, "
            "jumps, unplaced, one.",
        ),
    ],
)
def test_a_bad_get_splits_call_is_rejected_before_any_request(args, needle):
    api = FakeApi()
    result = call(api, "get_splits", **args)
    assert result.is_error
    assert needle in result.content[0].text
    assert [p for _, p, _ in api.requests if p.startswith("/admin")] == []


def test_a_forty_row_needs_review_list_fits_the_budget_with_a_more_hint():
    api = FakeApi(splits=afx.splits(extra_needs_review=37))  # 3 + 37 = 40
    reply = ok(api, "get_splits")
    assert reply["counts"]["needs_review"] == 40
    shown = len(reply["needs_review"])
    assert 1 <= shown < 40
    assert reply["next_cursor"] == shown and reply["next_cursor_for"] == "needs_review"
    more = ok(api, "get_splits", section="needs_review", cursor=reply["next_cursor"])
    assert more["needs_review"][0]["ticker"] == afx.splits(37)["needs_review"][shown]["ticker"]
    assert size(reply) <= BUDGET


# --- get_admin_status ----------------------------------------------------------------------------------------


def test_the_default_status_reply_is_the_verdict_and_the_counts():
    reply = ok(FakeApi(), "get_admin_status")
    assert reply["asof"] is None and reply["source"] == "live"
    assert reply["cron"] == {
        "status": "healthy",
        "detail": "The last pass was clean.",
        "alarms": ["Synthetic alarm: backup is old."],
    }
    record = reply["record"]
    assert record["missed"] == 2 and record["missed_asofs"] == ["2026-10-14", "2026-10-15"]
    assert record["missed_asofs_total"] == 2 and record["partial_nights"] == 1
    assert record["reconstructed_nights"] == 0 and record["late_only_nights"] == 0
    run = reply["last_run"]
    assert len(run["problems"]) == 3 and run["problems_total"] == 4
    assert run["audit"] == {"checks": 2, "failed": 1, "failed_checks": ["benchmark_tape"]}
    assert run["healthy"] is True and run["code_sha"] == "abc1234"
    assert run["fundamentals_refresh"] == {"new": 1, "known": 1, "thesis_errors": 0}
    assert [p["leg"] for p in run["passenger_failures"]] == ["fund_radar"]
    assert reply["unfinished_run"] is None
    assert reply["backend_sha"] == reply["cron_sha"] == "abc1234"
    assert reply["last_backup"]["name"].startswith("alphadeck_")
    assert reply["tape"]["stale"] == 2 and reply["tape"]["newly_stale"] == ["TK01 price"]
    assert reply["split_defects"]["defects"] == 0
    assert reply["price_repairs"] == {
        "asof": "2026-11-06",
        "renamed": 1,
        "unpriceable": 1,
        "successor": 0,
        "limitations": 1,
        "closed": 0,
        # S31 relevance: the predecessor rows by state, never one total (owed, quiet, acknowledged, linked)
        "predecessor": 0,
        "predecessor_wrong_direction": 0,
        "predecessor_linked_rows": 0,
        "predecessor_acknowledged": 0,
        "predecessor_quiet": 0,
        "deregistered": 0,  # W4-2: the unpriceable rows carrying a Form 15
    }
    assert set(reply["lines"]) == {
        "editions_nightly",
        "missing_closes",
        "editions_cut",
        "master_refresh",
    }
    assert reply["lines"]["editions_nightly"] == {
        "line": "Editions: tonight's pages appended.",
        "attention": False,
    }
    assert reply["splits_needs_review"] == 3 and reply["data_tenant_theses"] == 0
    assert reply["insider_holds_owed"] == 2
    assert reply["oauth_clients"] == {"static": 2, "dcr": 1}


def test_a_line_the_api_does_not_have_is_absent_and_a_null_panel_stays_null():
    body = afx.status()
    body["master_refresh"] = None
    body["tape"] = None
    body["last_run"] = None
    reply = ok(FakeApi(status=body), "get_admin_status")
    assert "master_refresh" not in reply["lines"]
    assert reply["tape"] is None and reply["last_run"] is None


def test_the_master_refresh_line_carries_its_conflict_counts_and_first_rows():
    """S28 — the triage reads the conflicts off the default reply (no extra call): counts by reading, how many
    touch a live basket and how many are OWED (PR 2: touching one, neither acknowledged nor renamed by the
    steward), and the first rows cut to the change, its reading, the steward's actions and the holders.
    """
    line = ok(FakeApi(), "get_admin_status")["lines"]["master_refresh"]
    assert line["refreshed_on"] == "2026-11-01" and line["conflicts_from"] is None
    assert line["touching_basket"] == 2 and line["conflicts_total"] == 4
    assert (line["owed"], line["acknowledged"], line["renamed"]) == (1, 1, 1)
    assert (line["rename_offered"], line["renames_standing"]) == (1, 1)
    assert line["by_reading"] == {
        "possible_successor": 1,
        "held_by_delisted_row": 2,
        "listed_twice": 1,
    }
    assert [c["ticker"] for c in line["conflicts"]] == ["XMPL", "GXRO", "SXAT"]
    gxro = line["conflicts"][1]
    assert gxro == {
        "kind": "rename",
        "cik": "0001990001",
        "ticker": "GXRO",
        "old_ticker": "GXMNF",
        "reading": "held_by_delisted_row",
        "touches_basket": True,
        "owed": False,
        "rename_offer": True,
        "acknowledged": True,
        "renamed": False,
        "first_seen": "2026-10-25",
        "refreshes_seen": 2,
        "holders": [{"cik": "0001990002", "ticker": "GXRO", "name": None}],
    }


def test_the_master_refresh_section_pages_every_conflict_whole():
    reply = ok(FakeApi(), "get_admin_status", section="master_refresh")
    assert reply["section"] == "master_refresh" and reply["refreshed_on"] == "2026-11-01"
    assert reply["totals"] == {"conflicts": 4, "renames": 1}
    assert [c["ticker"] for c in reply["conflicts"]] == ["XMPL", "GXRO", "SXAT", "SXPN"]
    assert reply["conflicts"][3]["detail"] == "rename SXPN NOT applied"
    assert reply["conflicts"][0]["holders"][0]["security_id"]
    # PR 2 — the steward's actions ride the rows whole, and the standing renames page beside them
    assert reply["conflicts"][1]["acknowledgment"]["reason"] == "the member's own rename waits"
    assert reply["conflicts"][3]["renamed"]["new_ticker"] == "SXPN"
    assert [r["old_ticker"] for r in reply["renames"]] == ["IXPH"]


def test_the_tape_section_pages_the_stale_rows_whole():
    reply = ok(FakeApi(), "get_admin_status", section="tape")
    assert reply["section"] == "tape" and reply["newly_stale"] == ["TK01 price"]
    assert [r["ticker"] for r in reply["stale"]] == ["TK01", "TK02"]
    assert (
        reply["stale"][0]["thesis"] == "workspace 1a2b3c4d · thesis 5e6f7a8b"
    )  # the API's redaction, copied
    assert reply["totals"] == {"stale": 2}


def test_the_price_repairs_section_names_each_row_by_its_list():
    reply = ok(FakeApi(), "get_admin_status", section="price_repairs")
    assert set(reply["totals"]) == {
        "renamed",
        "unpriceable",
        "acknowledged",
        "closed",
        "applied",
        "successor",
        "cik_applied",
        "predecessor",
        "predecessor_linked",
        "limitations",
    }
    assert [r["ticker"] for r in reply["renamed"]] == ["TK03"]
    assert [r["ticker"] for r in reply["unpriceable"]] == ["TK04"]
    assert reply["limitations"][0]["reason"] == "synthetic limitation"


def test_the_tape_and_price_repairs_sections_carry_each_rows_massive_reference():
    """W6-4: a stale row's Massive.com reference evidence (the market day read, active, type, delisted date,
    tonight's trade) rides both sections that page the rows, cut to what Massive.com stated (a null field, a null
    block and a symbol that is the row's own ticker are dropped: the reply budget)."""
    body = afx.status()
    ref = {
        "symbol": "TK01",
        "read_on": "2026-11-05",
        "listed": True,
        "active": True,
        "type": "WARRANT",
        "delisted_utc": None,
        "traded_on": None,
    }
    body["tape"]["stale"][0]["massive_ref"] = ref
    body["tape"]["stale"][1]["massive_ref"] = None
    # the steward pointed this name's vendor symbol elsewhere: the symbol read is named
    body["price_repairs"]["renamed"][0]["massive_ref"] = {**ref, "symbol": "TK03N", "type": "CS"}
    api = FakeApi(status=body)
    tape = ok(api, "get_admin_status", section="tape")
    assert tape["stale"][0]["massive_ref"] == {
        "read_on": "2026-11-05",
        "listed": True,
        "active": True,
        "type": "WARRANT",
    }
    assert "massive_ref" not in tape["stale"][1]
    assert tape["stale"][0]["ticker"] == "TK01"  # the rest of the row whole
    repairs = ok(api, "get_admin_status", section="price_repairs")
    assert repairs["renamed"][0]["massive_ref"]["type"] == "CS"
    assert repairs["renamed"][0]["massive_ref"]["symbol"] == "TK03N"


def test_the_split_defects_missing_closes_and_record_sections_read_their_panel():
    api = FakeApi()
    defects = ok(api, "get_admin_status", section="split_defects")
    assert defects["defects"] == [] and defects["settled"] == [] and defects["window_days"] == 30
    closes = ok(api, "get_admin_status", section="missing_closes")
    assert closes["line"] == "All closes present." and closes["judged"] == 300
    assert closes["missing"] == [] and closes["still_missing"] == [] and closes["arrived"] == []
    record = ok(api, "get_admin_status", section="record")
    assert record["partial_nights"][0]["expected"] == 6
    assert record["daytime_only_asofs"] == ["2026-10-15"] and record["edge"] == "2026-11-06"


def _with_crosscheck() -> dict:
    """The status body with W6-3a's fields: the missing-close panel's Massive.com cross-check (one vendor gap, one
    stale line) and a stale tape row Massive.com shows traded (synthetic tickers, real shapes)."""
    body = afx.status()
    body["tape"]["stale"][0].update(massive_traded="2026-11-06", massive_close=73.61)
    body["missing_closes"]["crosscheck"] = {
        "session": "2026-11-06",
        "status": "on",
        "note": None,
        "error": None,
        "massive_status": "DELAYED",
        "tolerance": 0.02,
        "judged": 300,
        "compared": 298,
        "agree": 200,
        "by_quote": 98,
        "one_source": 1,
        "disagree": 0,
        "vendor_gap": 1,
        "no_trade": 1,
        "unmapped": 0,
        "line": "Massive.com cross-check · Nov 6: 200 agree with Yahoo's close, 98 with its last price that day "
        "(it sent no close), 0 disagree; 1 from Massive.com alone (no Yahoo price for that day)",
        "disagree_line": None,
        "stale_lines": [
            "TK01: no close stored since 2026-10-30, but Massive.com shows it traded tonight (73.61) — a "
            "vendor gap, not a rename"
        ],
        "earlier": 1,
        "earlier_line": "Massive.com cross-check · 1 still open from earlier nights: TK11 (2026-11-04)",
        "earlier_error": None,
        "rows": [
            {
                "security_id": uid("cc", 1),
                "ticker": "TK09",
                "kind": "vendor_gap",
                "massive": 0.0002,
            },
            {"security_id": uid("cc", 2), "ticker": "TK10", "kind": "no_trade", "ours": 0.101},
        ],
    }
    return body


def test_the_crosscheck_rides_the_default_lines_and_the_tape_counts_the_rows_that_traded():
    reply = ok(FakeApi(status=_with_crosscheck()), "get_admin_status")
    cc = reply["lines"]["tape_crosscheck"]
    assert cc["line"].startswith("Massive.com cross-check · Nov 6: 200 agree")
    assert cc["earlier_line"].endswith("TK11 (2026-11-04)") and cc["earlier_error"] is None
    assert cc["disagree_line"] is None and cc["stale_lines_total"] == 1
    assert cc["stale_lines"][0].startswith("TK01: no close stored since 2026-10-30")
    assert reply["tape"]["massive_traded"] == 1 and reply["tape"]["stale"] == 2
    assert size(reply) <= BUDGET


def test_the_missing_closes_section_carries_the_crosscheck_and_pages_its_rows():
    api = FakeApi(status=_with_crosscheck())
    closes = ok(api, "get_admin_status", section="missing_closes")
    cc = closes["crosscheck"]
    assert (cc["status"], cc["compared"], cc["by_quote"], cc["one_source"]) == ("on", 298, 98, 1)
    assert "rows" not in cc  # the rows page as their own list
    assert [(r["ticker"], r["kind"]) for r in closes["crosscheck_rows"]] == [
        ("TK09", "vendor_gap"),
        ("TK10", "no_trade"),
    ]
    assert closes["totals"]["crosscheck_rows"] == 2
    tape = ok(api, "get_admin_status", section="tape")
    assert (tape["stale"][0]["massive_traded"], tape["stale"][0]["massive_close"]) == (
        "2026-11-06",
        73.61,
    )
    # a panel without the block reads null
    plain = ok(FakeApi(), "get_admin_status", section="missing_closes")
    assert plain["crosscheck"] is None and plain["crosscheck_rows"] == []


def test_the_run_section_reads_the_last_run_whole():
    run = ok(FakeApi(), "get_admin_status", section="run")["last_run"]
    assert len(run["problems"]) == 4 and len(run["audit"]) == 2
    assert run["audit"][1]["ok"] is False


def test_a_panel_the_api_has_not_produced_yet_reads_as_not_present():
    body = afx.status()
    body["tape"] = None
    reply = ok(FakeApi(status=body), "get_admin_status", section="tape")
    assert reply["present"] is False


@pytest.mark.parametrize(
    "args,message",
    [
        (
            {"section": "bogus"},
            "Unknown section 'bogus'; `get_admin_status` has: tape, price_repairs, split_defects, "
            "missing_closes, master_refresh, nightly_issues, no_sec_facts, record, run.",
        ),
    ],
)
def test_a_bad_get_admin_status_call_is_rejected(args, message):
    api = FakeApi()
    body = failed(api, "get_admin_status", **args)
    assert body["code"] == "invalid_arguments" and body["message"] == message
    assert [p for _, p, _ in api.requests if p.startswith("/admin")] == []


def test_an_asof_argument_is_ignored_by_every_steward_tool_and_the_reply_is_undated():
    # no steward tool advertises asof; the server lets asof alone through undeclared (any other undeclared argument
    # is refused) and the reply stays `asof: null`, like the research tools' undated reads
    for tool in (
        "get_splits",
        "get_admin_status",
        "get_shared_facts",
        "get_insider_holds",
        "get_admin_onboarding",
    ):
        reply = ok(FakeApi(), tool, asof="2026-11-01")
        assert reply["asof"] is None and reply["source"] == "live"


def test_an_empty_split_list_renders_zero_counts_and_an_empty_page():
    empty = {
        "needs_review": [],
        "announced": [],
        "confirmed": [],
        "set_aside": [],
        "total": 0,
        "unlisted_jumps": [],
        "dismissed_jumps": [],
        "unlisted_jumps_error": None,
    }
    api = FakeApi(splits=empty)
    reply = ok(api, "get_splits")
    assert reply["counts"] == {
        "needs_review": 0,
        "announced": 0,
        "confirmed": 0,
        "set_aside": 0,
        "unlisted_jumps": 0,
        "dismissed_jumps": 0,
        "total": 0,
        "needs_review_by_reason": {"sources_differ": 0, "extractor_abstained": 0, "one_source": 0},
        "unplaced": 0,
        "unplaced_dismissed": 0,
        "unplaced_on_list": 0,
        "called_off": 0,
    }
    assert reply["needs_review"] == [] and reply["jumps"] == [] and reply["next_cursor"] is None
    assert reply["called_off"] == []
    assert reply["unplaced"] == [] and "unplaced_error" not in reply
    page = ok(api, "get_splits", section="needs_review")
    assert page["needs_review"] == [] and page["total"] == 0
    jumps = ok(api, "get_splits", section="jumps")
    assert jumps["unlisted"] == [] and jumps["dismissed"] == []


def test_no_steward_tool_ever_sends_anything_but_a_get_and_only_to_the_panels_routes():
    api = FakeApi()
    ok(api, "get_splits")
    ok(api, "get_admin_status")
    ok(api, "get_shared_facts")
    ok(api, "get_shared_facts", section="company", t="TK01")
    ok(api, "get_insider_holds")
    ok(api, "get_admin_onboarding")
    assert {m for m, _, _ in api.requests} == {"GET"}
    assert [p for _, p, _ in api.requests] == [
        "/admin/splits",
        "/admin/status",
        "/admin/platform-values/queue",
        "/admin/share-audit",  # the default read's first page carries the share-count audit's header
        "/dashboards/ticker-lookup/resolve",
        f"/admin/platform-values/{afx.SHARED_SECURITY_ID}",
        "/admin/insider-holds",
        "/admin/onboarding",
    ]


# --- get_shared_facts ----------------------------------------------------------------------------------------------


def _walk(api: FakeApi, tool: str, key: str, **args) -> list[dict]:
    """Every row of ``key`` over the reply's cursor chain, from the first reply to the last (each within budget)."""
    rows: list[dict] = []
    cursor = 0
    for _ in range(60):  # a bound, so a stuck cursor fails the test instead of hanging it
        reply = ok(api, tool, cursor=cursor, **args) if cursor else ok(api, tool, **args)
        rows += reply[key]
        if reply["next_cursor"] is None:
            return rows
        assert reply["next_cursor_for"] == key
        assert reply["next_cursor"] > cursor
        cursor = reply["next_cursor"]
    raise AssertionError("the cursor chain did not end")


def test_the_default_shared_facts_reply_is_the_queue_in_the_apis_order():
    api = FakeApi()
    reply = ok(api, "get_shared_facts")
    assert reply["asof"] is None and reply["source"] == "live" and reply["pen"] == "after"
    assert "section" not in reply and "flag" not in reply
    assert reply["total"] == 6 and reply["pen_only_total"] == 2
    assert reply["section_counts"] == {
        "facts": 4,
        "user_flags": 1,
        "audit_findings": 0,
        "superseded_findings": 0,
        "audit_must_see": 0,
        "audit_must_see_listed": 0,
        "cash_burn": 2,
        "shares_outstanding": 3,
    }
    assert reply["flag_counts"] == {
        "cash_burn": [
            {"flag": "stale_share_count", "count": 2},
            {"flag": "newer-filing", "count": 1},
        ],
        "shares_outstanding": [
            {"flag": "stale_share_count", "count": 3},
            {"flag": "newer-filing", "count": 1},
        ],
    }
    assert [r["ticker"] for r in reply["items"]] == [f"TK0{k}" for k in range(1, 7)]
    assert reply["sections"] == {
        "user_flags": None,
        "audit_findings": None,
        "superseded_findings": None,
        "cash_burn": None,
        "shares_outstanding": None,
        "audit_must_see": None,
        "company": "t",
    }
    assert reply["next_cursor"] is None
    assert api.requests[0][1:] == (
        "/admin/platform-values/queue",
        {"limit": "25", "offset": "0", "pen": "after"},
    )
    first, second, third, fourth, _, pen = reply["items"]
    assert first["cards"] == 3 and first["pen_only"] is False and first["open_flags"] == 0
    assert pen["pen_only"] is True and pen["cards"] == 0
    shares = first["shares"]
    assert shares["state"] == "awaiting_steward" and shares["value"] is None
    cand = shares["candidate"]
    assert cand["shares"] == 10_000_001.0 and cand["flags"] == ["stale_share_count"]
    assert cand["filing_accession"] == "0000000001-26-000020" and cand["event_date"] == "2026-10-30"
    assert cand["passages"] == 2 and "passages_unreadable" not in cand and "reason" not in cand
    assert "ads_ratio" not in cand  # an optional figure rides only when the candidate states it
    assert len(cand["note"]) == 160 and cand["note_total_chars"] == 400
    assert (
        "located_passages" not in cand
    )  # the queue row counts its passages; the company page reads them
    cash = first["cash_burn"]["candidate"]
    assert cash["cash_usd"] == 4_000_001.0 and cash["quarterly_burn_usd"] == 750_000.0
    assert cash["investments_usd"] == 1_000_000.0 and cash["statement_currency"] == "USD"
    assert second["cash_burn"] is None and second["shares"] is not None
    shown = third["shares"]
    assert shown["state"] == "from_filing"
    assert set(shown["value"]) == {"valid_from", "ratified_by", "shares"}
    assert fourth["shares"] is None and fourth["cash_burn"] is None and fourth["open_flags"] == 2
    assert afx.USER_EMAIL not in json.dumps(reply)


@pytest.mark.parametrize(
    "pen,tickers",
    [
        ("only", ["TK05", "TK06"]),
        ("exclude", ["TK01", "TK02", "TK03", "TK04"]),
        ("after", [f"TK0{k}" for k in range(1, 7)]),
    ],
)
def test_pen_is_passed_to_the_api_and_both_totals_stay_whole(pen, tickers):
    api = FakeApi()
    reply = ok(api, "get_shared_facts", pen=pen)
    assert reply["pen"] == pen and [r["ticker"] for r in reply["items"]] == tickers
    assert (
        reply["total"] == 6 and reply["pen_only_total"] == 2
    )  # every company waiting, whatever the pen
    assert api.requests[0][2]["pen"] == pen


def test_the_cursor_is_the_apis_offset_and_next_cursor_is_set_when_the_api_page_fits_whole(
    monkeypatch,
):
    monkeypatch.setattr(shared_facts_view, "QUEUE_PAGE", 3)
    api = FakeApi()
    first = ok(api, "get_shared_facts")
    assert [r["ticker"] for r in first["items"]] == ["TK01", "TK02", "TK03"]
    assert first["next_cursor"] == 3 and first["next_cursor_for"] == "items"
    assert api.requests[0][2]["limit"] == "3" and api.requests[0][2]["offset"] == "0"
    second = ok(api, "get_shared_facts", cursor=3)
    assert api.requests[-1][2]["offset"] == "3"
    assert [r["ticker"] for r in second["items"]] == ["TK04", "TK05", "TK06"]
    assert second["next_cursor"] is None  # the last page: 3 + 3 reached the total
    only = ok(api, "get_shared_facts", pen="only")
    assert [r["ticker"] for r in only["items"]] == ["TK05", "TK06"] and only["next_cursor"] is None
    exclude = ok(api, "get_shared_facts", pen="exclude", cursor=3)
    assert [r["ticker"] for r in exclude["items"]] == ["TK04"] and exclude["next_cursor"] is None


def test_a_forty_company_queue_at_the_longest_notes_fits_and_the_cursor_walks_it_to_its_end():
    items = afx.queue_items(
        40,
        5,
        note_chars=afx.LONGEST_NOTE,
        passage_chars=afx.LONGEST_PASSAGE,
        passages=3,
    )
    api = FakeApi(queue=items)
    first = ok(api, "get_shared_facts")
    shown = len(first["items"])
    assert 1 <= shown < 25 and first["total"] == 40
    assert first["next_cursor"] == shown and first["next_cursor_for"] == "items"
    rows = _walk(api, "get_shared_facts", "items")
    assert [r["ticker"] for r in rows] == [i["ticker"] for i in items]  # the API's order, none lost
    assert all(m == "GET" for m, _, _ in api.requests)


def test_a_company_page_reads_both_values_and_cuts_every_long_text_with_its_length():
    page = afx.company(
        passage_chars=900,
        passages=1,
        note_chars=100,
        candidates=1,
        versions=1,
        decisions=0,
        attempts=1,
        open_flags=1,
        open_findings=1,
    )
    api = FakeApi(company=page)
    reply = ok(api, "get_shared_facts", section="company", t="tk01")
    assert reply["section"] == "company" and reply["t"] == "tk01"
    assert (reply["ticker"], reply["name"]) == ("TK01", "Company 01")
    assert [p for _, p, _ in api.requests] == [
        "/dashboards/ticker-lookup/resolve",
        f"/admin/platform-values/{afx.SHARED_SECURITY_ID}",
    ]
    shares, cash = reply["shares"], reply["cash_burn"]
    assert shares["state"] == "awaiting_steward" and shares["value"] is None
    wait = shares["awaiting"]
    assert shares["pending"] is None and wait["passages_total"] == 1
    passage = wait["located_passages"][0]
    assert len(passage["excerpt"]) == 600 and passage["excerpt_total_chars"] == 900
    assert wait["shares"] == 10_000_001.0 and len(wait["note"]) == 100
    assert "note_total_chars" not in wait  # under its cut: whole
    assert cash["pinned"] is True and cash["pin"]["action"] == "pin"
    assert cash["pending"] is not None and cash["awaiting"] is None
    assert cash["value"]["ratified_by"] == "auto" and cash["value"]["currency"] == "USD"
    assert cash["versions_total"] == 1 and len(cash["versions"]) == 1
    assert cash["candidates_total"] == 1 and len(cash["candidates"]) == 1
    assert cash["decisions_total"] == 0 and cash["decisions"] == []
    assert reply["attempts_total"] == 1 and len(reply["attempts"]) == 1
    assert reply["flags"]["open_total"] == 1 and reply["flags"]["closed_total"] == 3
    flag = reply["flags"]["open"][0]
    assert len(flag["note"]) == 300 and flag["note_total_chars"] > 300
    assert flag["seen_candidate"] and "user_email" not in flag
    assert afx.USER_EMAIL not in json.dumps(reply)  # a user's email never reaches the model
    # the share-count audit's open findings ride apart from the users' flags, and the steward's email never shows
    assert reply["findings"]["open_total"] == 1 and reply["findings"]["closed_total"] == 1
    finding = reply["findings"]["open"][0]
    assert finding["id"] == page["findings"]["open"][0]["id"]
    assert finding["note"].startswith("Audit:") and "user_email" not in finding
    assert finding["id"] not in {f["id"] for f in reply["flags"]["open"]}
    assert afx.STEWARD_EMAIL not in json.dumps(reply["findings"])


def test_a_company_page_with_more_rows_than_fit_shows_the_newest_and_the_totals():
    page = afx.company()  # 4 versions, 6 candidates, 7 decisions, 4 attempts
    reply = ok(FakeApi(company=page), "get_shared_facts", section="company", t="TK01")
    cash = reply["cash_burn"]
    assert (cash["versions_total"], cash["candidates_total"], cash["decisions_total"]) == (4, 6, 7)
    assert reply["attempts_total"] == 4
    shown = len(cash["versions"])
    assert 0 < shown < 4  # the API lists versions oldest first: the newest ones, in its order
    assert [v["id"] for v in cash["versions"]] == [
        v["id"] for v in page["cash_burn"]["versions"][-shown:]
    ]
    # candidates and decisions come newest first: the first ones, in the API's order
    assert [c["id"] for c in cash["candidates"]] == [
        c["id"] for c in page["cash_burn"]["candidates"][: len(cash["candidates"])]
    ]
    assert [d["id"] for d in cash["decisions"]] == [
        d["id"] for d in page["cash_burn"]["decisions"][: len(cash["decisions"])]
    ]


def test_the_largest_company_page_steps_down_to_fit_and_keeps_every_total():
    big = afx.company(
        passages=4,
        passage_chars=afx.LONGEST_PASSAGE,
        note_chars=afx.LONGEST_NOTE,
        candidates=20,
        versions=30,
        decisions=50,
        open_flags=12,
        open_findings=6,
        attempts=10,
    )
    reply = ok(FakeApi(company=big), "get_shared_facts", section="company", t="TK01")
    assert (
        reply["cash_burn"]["versions_total"] == 30 and reply["cash_burn"]["decisions_total"] == 50
    )
    assert reply["cash_burn"]["candidates_total"] == 20 and reply["attempts_total"] == 10
    assert reply["flags"]["open_total"] == 12 and reply["findings"]["open_total"] == 6
    wait = reply["shares"]["awaiting"]
    assert (
        wait["passages_total"] == 4 and wait["located_passages"]
    )  # a cut list says how many there are
    assert wait["located_passages"][0]["excerpt_total_chars"] == afx.LONGEST_PASSAGE


def test_fact_reads_one_value_with_its_passages_and_every_candidate_paged_by_the_cursor():
    api = FakeApi()
    reply = ok(api, "get_shared_facts", section="company", t="TK01", fact="shares_outstanding")
    assert reply["fact"] == "shares_outstanding" and "cash_burn" not in reply
    assert [c["id"] for c in reply["candidates"]] == [
        c["id"] for c in afx.company()["shares"]["candidates"]
    ]  # every candidate, newest first as the API lists them
    assert reply["shares"]["candidates_total"] == 6 and "candidates" not in reply["shares"]
    assert reply["flags"]["open_total"] == 1  # only this value's user flags
    assert reply["findings"] == {"open_total": 0, "open": [], "closed_total": 1}  # none open here
    big = afx.company(
        passages=4,
        passage_chars=afx.LONGEST_PASSAGE,
        note_chars=afx.LONGEST_NOTE,
        candidates=20,
    )
    api = FakeApi(company=big)
    first = ok(api, "get_shared_facts", section="company", t="TK01", fact="cash_burn")
    assert first["next_cursor_for"] == "candidates" and first["next_cursor"] == len(
        first["candidates"]
    )
    assert first["cash_burn"]["pending"]["located_passages"][0][
        "excerpt"
    ]  # the waiting candidate, read whole
    walked = _walk(
        api, "get_shared_facts", "candidates", section="company", t="TK01", fact="cash_burn"
    )
    assert [c["id"] for c in walked] == [c["id"] for c in big["cash_burn"]["candidates"]]


def test_an_unknown_ticker_on_the_company_page_is_unknown_ticker():
    err = failed(FakeApi(), "get_shared_facts", section="company", t="TK99")
    assert err["code"] == "unknown_ticker"


@pytest.mark.parametrize(
    "args,needle",
    [
        ({"t": "TK01"}, "t narrows section=company only."),
        ({"section": "cash_burn", "t": "TK01"}, "t narrows section=company only."),
        ({"fact": "cash_burn"}, "fact narrows section=company only."),
        ({"section": "user_flags", "fact": "cash_burn"}, "fact narrows section=company only."),
        (
            {"section": "company"},
            "section=company of `get_shared_facts` needs t (a company's ticker).",
        ),
        (
            {"section": "bogus"},
            "Unknown section 'bogus'; `get_shared_facts` has: user_flags, audit_findings, superseded_findings, "
            "cash_burn, shares_outstanding, audit_must_see, company.",
        ),
        ({"pen": "sideways"}, "pen must be one of: after, only, exclude."),
        ({"section": "company", "t": "TK01", "pen": "only"}, "pen narrows the queue"),
        ({"section": "company", "t": "TK01", "flag": "dual-class"}, "flag narrows the queue"),
        (
            {"section": "user_flags", "flag": "dual-class"},
            "flag cannot be combined with section=user_flags.",
        ),
        (
            {"section": "audit_findings", "flag": "dual-class"},
            "flag cannot be combined with section=audit_findings.",
        ),
        (
            {"flag": "Bad_Flag"},
            "flag must be a slug of lowercase letters, digits and hyphens",
        ),
        ({"flag": ""}, "flag must be a slug of lowercase letters, digits and hyphens"),
        ({"flag": "a" * 65}, "String should have at most 64 characters"),
        (
            {"section": "company", "t": "TK01", "fact": "revenue_mix"},
            "fact must be one of: shares_outstanding, cash_burn.",
        ),
    ],
)
def test_a_bad_get_shared_facts_call_is_rejected_before_any_request(args, needle):
    api = FakeApi()
    body = failed(api, "get_shared_facts", **args)
    assert body["code"] == "invalid_arguments" and needle in body["message"]
    assert api.requests == []


def _flagged_queue() -> list[dict]:
    """Synthetic queue with distinct per-section flags, newer-filing, user flags, and pen-only rows."""
    return [
        afx.queue_item(
            1,
            cards=4,
            shares=True,
            cash=True,
            flags=("dual-class", "stale-cover"),
        ),  # shares + cash both have dual-class & stale-cover
        afx.queue_item(
            2,
            cards=3,
            shares=True,
            cash=False,
            shown=True,
            flags=("ads-ratio-unread",),
        ),  # shares only, newer-filing + ads-ratio-unread
        afx.queue_item(
            3,
            cards=2,
            shares=False,
            cash=True,
            shown=True,
            flags=("negative-burn",),
        ),  # cash only, newer-filing + negative-burn
        afx.queue_item(
            4,
            cards=1,
            shares=False,
            cash=False,
            open_flags=2,
        ),  # user_flags only
        afx.queue_item(
            6,
            cards=1,
            shares=False,
            cash=False,
            open_findings=1,
        ),  # audit_findings only: the share-count audit's, never counted as a user's flag
        afx.queue_item(
            5,
            pen_only=True,
            shares=True,
            cash=True,
            flags=("dual-class",),
        ),  # pen-only: never counted in section_counts / flag_counts
    ]


@pytest.mark.parametrize(
    "section,tickers,total,pen_only",
    [
        ("user_flags", ["TK04"], 1, 0),
        ("audit_findings", ["TK06"], 1, 0),
        ("cash_burn", ["TK01", "TK03", "TK05"], 3, 1),
        ("shares_outstanding", ["TK01", "TK02", "TK05"], 3, 1),
    ],
)
def test_queue_sections_narrow_the_queue_and_keep_whole_section_and_flag_counts(
    section, tickers, total, pen_only
):
    items = _flagged_queue()
    api = FakeApi(queue=items)
    reply = ok(api, "get_shared_facts", section=section)
    assert reply["section"] == section and "flag" not in reply
    assert reply["pen"] == "after"
    assert [r["ticker"] for r in reply["items"]] == tickers
    assert reply["total"] == total and reply["pen_only_total"] == pen_only
    # section_counts and flag_counts always count non-pen-only companies across the whole queue
    assert reply["section_counts"] == {
        "facts": 4,
        "user_flags": 1,
        "audit_findings": 1,
        "superseded_findings": 0,
        "audit_must_see": 0,
        "audit_must_see_listed": 0,
        "cash_burn": 2,
        "shares_outstanding": 2,
    }
    assert reply["flag_counts"] == {
        "cash_burn": [
            {"flag": "dual-class", "count": 1},
            {"flag": "negative-burn", "count": 1},
            {"flag": "newer-filing", "count": 1},
            {"flag": "stale-cover", "count": 1},
        ],
        "shares_outstanding": [
            {"flag": "ads-ratio-unread", "count": 1},
            {"flag": "dual-class", "count": 1},
            {"flag": "newer-filing", "count": 1},
            {"flag": "stale-cover", "count": 1},
        ],
    }
    assert api.requests[0][1:] == (
        "/admin/platform-values/queue",
        {"limit": "25", "offset": "0", "pen": "after", "section": section},
    )


@pytest.mark.parametrize(
    "section,pen,tickers",
    [
        ("cash_burn", "exclude", ["TK01", "TK03"]),
        ("cash_burn", "only", ["TK05"]),
        ("shares_outstanding", "exclude", ["TK01", "TK02"]),
        ("user_flags", "only", []),
        ("audit_findings", "exclude", ["TK06"]),
    ],
)
def test_pen_works_on_all_queue_sections(section, pen, tickers):
    api = FakeApi(queue=_flagged_queue())
    reply = ok(api, "get_shared_facts", section=section, pen=pen)
    assert reply["section"] == section and reply["pen"] == pen
    assert [r["ticker"] for r in reply["items"]] == tickers
    assert api.requests[0][2]["section"] == section and api.requests[0][2]["pen"] == pen


@pytest.mark.parametrize(
    "args,tickers,total,pen_only",
    [
        ({"flag": "dual-class"}, ["TK01", "TK05"], 2, 1),
        ({"flag": "newer-filing"}, ["TK02", "TK03"], 2, 0),
        ({"section": "shares_outstanding", "flag": "newer-filing"}, ["TK02"], 1, 0),
        ({"section": "cash_burn", "flag": "newer-filing"}, ["TK03"], 1, 0),
        ({"section": "cash_burn", "flag": "ads-ratio-unread"}, [], 0, 0),
        ({"section": "shares_outstanding", "flag": "ads-ratio-unread"}, ["TK02"], 1, 0),
    ],
)
def test_flag_filtering_and_newer_filing_pass_through_and_filter(args, tickers, total, pen_only):
    api = FakeApi(queue=_flagged_queue())
    reply = ok(api, "get_shared_facts", **args)
    assert reply["flag"] == args["flag"]
    assert reply.get("section") == args.get("section")
    assert [r["ticker"] for r in reply["items"]] == tickers
    assert reply["total"] == total and reply["pen_only_total"] == pen_only
    assert reply["section_counts"] == {
        "facts": 4,
        "user_flags": 1,
        "audit_findings": 1,
        "superseded_findings": 0,
        "audit_must_see": 0,
        "audit_must_see_listed": 0,
        "cash_burn": 2,
        "shares_outstanding": 2,
    }
    sent = api.requests[0][2]
    assert sent["flag"] == args["flag"]
    if "section" in args:
        assert sent["section"] == args["section"]
    else:
        assert "section" not in sent


def test_queue_view_keeps_backward_compatibility_when_counts_are_absent():
    from agent_tools.views.admin import shared_facts as sf
    from agent_tools.views.research.common import ResearchRequest, ViewError

    minimal_payload = {"items": afx.queue_items(2, 0), "total": 2, "pen_only_total": 0}
    reply = sf.view(minimal_payload, ResearchRequest())
    assert "section_counts" not in reply and "flag_counts" not in reply
    assert "section" not in reply and "flag" not in reply
    assert reply["total"] == 2 and len(reply["items"]) == 2
    with pytest.raises(ViewError, match="flag cannot be combined with section=user_flags"):
        sf.view(minimal_payload, ResearchRequest(section="user_flags", flag="dual-class"))
    with pytest.raises(ViewError, match="flag cannot be combined with section=audit_findings"):
        sf.view(minimal_payload, ResearchRequest(section="audit_findings", flag="dual-class"))
    with pytest.raises(ViewError, match="flag narrows the queue"):
        sf.view(minimal_payload, ResearchRequest(section="company", t="TK01", flag="dual-class"))


def test_the_superseded_findings_section_and_rows_pass_through():
    """``section=superseded_findings`` (open audit findings on a share count since replaced, never owed) is a queue
    section: the view keeps the section and copies each row's ``superseded_findings`` as the API states them; a row
    without one has no such key; a flag is refused with it."""
    from agent_tools.views.admin import shared_facts as sf
    from agent_tools.views.research.common import ResearchRequest, ViewError

    items = afx.queue_items(2, 0)
    sup = {
        "opened_at": "2026-12-02T15:00:00+00:00",
        "seen_value": {
            "id": "f1",
            "valid_from": "2026-03-31",
            "shares": 10_000_000,
            "set_aside": False,
        },
        "shown_value": {"id": "f2", "valid_from": "2026-12-09", "shares": 12_000_000},
    }
    items[0] = {**items[0], "open_findings": 0, "superseded_findings": [sup]}
    items[1] = {**items[1], "superseded_findings": []}
    reply = sf.view(
        {"items": items, "total": 2, "pen_only_total": 0},
        ResearchRequest(section="superseded_findings"),
    )
    assert reply["section"] == "superseded_findings"
    assert reply["items"][0]["superseded_findings"] == [sup]
    assert "superseded_findings" not in reply["items"][1]
    with pytest.raises(ViewError, match="flag cannot be combined with section=superseded_findings"):
        sf.view({"items": items}, ResearchRequest(section="superseded_findings", flag="dual-class"))
    api = FakeApi()
    reply = ok(api, "get_shared_facts", section="superseded_findings")
    assert reply["section"] == "superseded_findings"
    assert api.requests[0][2]["section"] == "superseded_findings"


def test_a_queue_row_carries_its_aged_share_count_only_when_the_api_states_one():
    """Steward W3: a share count shown past the age limit rides the row as ``aged_shares`` (the value shown, its age
    and the limit), copied from the API; a row without one has no such key."""
    from agent_tools.views.admin import shared_facts as sf
    from agent_tools.views.research.common import ResearchRequest

    items = afx.queue_items(2, 0)
    items[0] = {
        **items[0],
        "aged_shares": {
            "value": {"valid_from": "2025-05-30", "ratified_by": "s@pv.test", "shares": 10_000_000},
            "age_days": 549,
            "limit_days": 548,
        },
    }
    reply = sf.view({"items": items, "total": 2, "pen_only_total": 0}, ResearchRequest())
    aged = reply["items"][0]["aged_shares"]
    assert (aged["age_days"], aged["limit_days"]) == (549, 548)
    assert aged["value"]["valid_from"] == "2025-05-30" and aged["value"]["shares"] == 10_000_000
    assert "aged_shares" not in reply["items"][1]


def test_vendor_check_rides_a_queue_row_and_the_share_count_only_when_the_api_states_one():
    """Massive.com's latest stored reading and its two comparisons are copied whole from the API on a queue row
    and on the company page's share count; a company never read has no such key (never an agreement), and the
    cash-and-burn value never carries one."""
    items = afx.queue_items(3, 0)
    items[0] = {**items[0], "vendor_check": afx.vendor_check()}
    items[1] = {**items[1], "vendor_check": None}
    reply = ok(FakeApi(queue=items), "get_shared_facts")
    assert reply["items"][0]["vendor_check"] == afx.vendor_check()
    assert "vendor_check" not in reply["items"][1] and "vendor_check" not in reply["items"][2]

    page = afx.company()
    page["shares"]["vendor_check"] = afx.vendor_check(candidate=False)
    page["cash_burn"]["vendor_check"] = None
    for narrowed in ({}, {"fact": "shares_outstanding"}):
        got = ok(FakeApi(company=page), "get_shared_facts", section="company", t="TK01", **narrowed)
        assert got["shares"]["vendor_check"] == afx.vendor_check(candidate=False)
        assert "vendor_check" not in got.get("cash_burn", {})
    bare = ok(FakeApi(), "get_shared_facts", section="company", t="TK01")
    assert "vendor_check" not in bare["shares"]


def test_the_largest_queue_and_company_page_still_fit_with_a_vendor_check_on_every_row():
    items = [
        {**i, "vendor_check": afx.vendor_check()}
        for i in afx.queue_items(
            40, 5, note_chars=afx.LONGEST_NOTE, passage_chars=afx.LONGEST_PASSAGE, passages=3
        )
    ]
    api = FakeApi(queue=items)
    rows = _walk(api, "get_shared_facts", "items")
    assert [r["ticker"] for r in rows] == [i["ticker"] for i in items]  # none lost
    assert all(r["vendor_check"] == afx.vendor_check() for r in rows)  # and no field trimmed

    big = afx.company(
        passages=4,
        passage_chars=afx.LONGEST_PASSAGE,
        note_chars=afx.LONGEST_NOTE,
        candidates=20,
        versions=30,
        decisions=50,
        open_flags=12,
        open_findings=6,
        attempts=10,
    )
    big["shares"]["vendor_check"] = afx.vendor_check()
    for narrowed in ({}, {"fact": "shares_outstanding"}):
        got = ok(FakeApi(company=big), "get_shared_facts", section="company", t="TK01", **narrowed)
        assert got["shares"]["vendor_check"] == afx.vendor_check()


# --- get_insider_holds ---------------------------------------------------------------------------------------------


def test_the_default_holds_reply_is_counts_words_and_the_owed_rows_in_the_apis_order():
    api = FakeApi()
    reply = ok(api, "get_insider_holds")
    assert reply["asof"] is None and reply["source"] == "live" and reply["total"] == 9
    assert reply["counts"] == dict(zip(afx.HOLD_BUCKETS, (3, 2, 1, 1, 1, 1), strict=True))
    assert reply["bucket_words"] == afx.HOLD_BUCKET_WORDS
    assert [r["accession"] for r in reply["owed"]] == [h["accession"] for h in afx.holds()["owed"]]
    row = reply["owed"][0]
    assert row["row"] == afx.holds()["owed"][0]["row"]  # the filing's row, copied
    assert row["date_as_filed"] == "10/31/2027" and row["period_of_report_as_filed"] == "10/31/2026"
    assert row["suggested_date"] == "2026-10-31" and row["agrees"] is True
    assert row["market_date"] == "2026-11-02" and row["filing_url"].startswith(
        "https://www.sec.gov/"
    )
    assert len(row["owed_why"]) == 200 and row["owed_why_total_chars"] > 200
    # W3-1: where the filing writes the suggestion, its words (cut, the length beside), the filing's window, copies
    assert (row["suggestion_basis"], row["window_from"], row["window_to"], row["copies"]) == (
        "period_of_report",
        "2026-10-31",
        "2026-11-02",
        [],
    )
    assert len(row["suggestion_words"]) == 200 and row["suggestion_words_total_chars"] > 200
    assert {"decision", "why", "filing_night", "history"}.isdisjoint(row)
    assert reply["sections"] == dict([(b, None) for b in afx.HOLD_BUCKETS] + [("one", "t")])
    assert [p for _, p, _ in api.requests] == ["/admin/insider-holds"]


@pytest.mark.parametrize("bucket", afx.HOLD_BUCKETS[1:])
def test_a_bucket_section_pages_that_bucket_with_the_fields_its_state_needs(bucket):
    body = afx.holds()
    reply = ok(FakeApi(holds=body), "get_insider_holds", section=bucket)
    assert reply["section"] == bucket and reply["total"] == len(body[bucket])
    assert [r["hold_id"] for r in reply[bucket]] == [h["hold_id"] for h in body[bucket]]
    row = reply[bucket][0]
    assert ("filing_night" in row) == (bucket == "placed_by_rule")
    assert ("why" in row) == (bucket == "filer_corrected")
    assert ("decision" in row) == (bucket in ("decided", "dismissed"))
    if bucket in ("decided", "dismissed"):
        decision = row["decision"]
        assert decision["action"] == ("approve" if bucket == "decided" else "dismiss")
        assert len(decision["reason"]) == 200 and decision["reason_total_chars"] > 200
        assert decision["decided_by"]["display_name"] == "Steward 01"
    if bucket == "filer_corrected":
        assert len(row["why"]) == 200


def test_a_forty_row_owed_bucket_fits_the_budget_and_the_cursor_walks_it_to_its_end():
    api = FakeApi(holds=afx.holds(owed=40))
    reply = ok(api, "get_insider_holds")
    assert 1 <= len(reply["owed"]) < 40 and reply["counts"]["owed"] == 40
    assert reply["next_cursor"] == len(reply["owed"]) and reply["next_cursor_for"] == "owed"
    walked = _walk(api, "get_insider_holds", "owed", section="owed")
    assert [r["hold_id"] for r in walked] == [h["hold_id"] for h in afx.holds(owed=40)["owed"]]


def test_one_reads_a_tickers_rows_in_full_with_their_history_and_pages_them():
    body = afx.holds_on_one_ticker(18)
    api = FakeApi(holds=body)
    first = ok(api, "get_insider_holds", section="one", t="tk01")  # lower case matches
    assert first["found"] == 18 and first["t"] == "tk01" and first["next_cursor_for"] == "holds"
    full = first["holds"][0]
    assert {"security_id", "accepted", "bucket", "reason", "history", "history_total"} <= set(full)
    assert len(full["suggestion_words"]) == 600 and full["suggestion_words_total_chars"] > 600
    assert full["copies"] == [] and full["suggestion_basis"] == "period_of_report"
    walked = _walk(api, "get_insider_holds", "holds", section="one", t="TK01")
    assert len(walked) == 18 and len({h["hold_id"] for h in walked}) == 18
    decided = [h for h in walked if h["bucket"] == "decided"]
    assert decided and all(h["history_total"] == 2 and len(h["history"]) == 2 for h in decided)
    assert (
        decided[0]["history"][1]["action"] == "revoke"
        and decided[0]["decision"]["action"] == "approve"
    )
    assert (
        len(decided[0]["decision"]["reason"]) == 300
    )  # the full row cuts a reason at 300, its length beside it
    assert ok(FakeApi(), "get_insider_holds", section="one", t="TK99")["found"] == 0


@pytest.mark.parametrize(
    "args,needle",
    [
        ({"t": "TK01"}, "t narrows section=one only."),
        ({"section": "owed", "t": "TK01"}, "t narrows section=one only."),
        (
            {"section": "one"},
            "section=one of `get_insider_holds` needs t (a ticker with held insider rows).",
        ),
        (
            {"section": "bogus"},
            "Unknown section 'bogus'; `get_insider_holds` has: owed, placed_by_rule, filer_corrected, "
            "decided, dismissed, amendment_row, one.",
        ),
    ],
)
def test_a_bad_get_insider_holds_call_is_rejected_before_any_request(args, needle):
    api = FakeApi()
    body = failed(api, "get_insider_holds", **args)
    assert body["code"] == "invalid_arguments" and needle in body["message"]
    assert api.requests == []


# --- get_admin_onboarding ------------------------------------------------------------------------------------------


def test_the_default_admin_onboarding_reply_is_the_shared_queue_with_failed_names_first():
    api = FakeApi(admin_onboarding=afx.admin_onboarding())
    reply = ok(api, "get_admin_onboarding")
    assert reply["asof"] is None and reply["source"] == "live" and "thesis" not in reply
    assert reply["counts"]["failed"] == 3 and reply["pending_total"] == 116
    assert [n["status"] for n in reply["pending"][:5]] == [
        "failed",
        "failed",
        "failed",
        "in_progress",
        "queued",
    ]
    assert len(reply["pending"]) == 10 and reply["recent_done_total"] == 20
    assert reply["pending"][0]["last_error_total_chars"] == 210 + len("Synthetic: ")
    assert reply["window"] and reply["stalled"] is None and reply["last_run"]["status"] == "ok"
    assert reply["sections"] == {"pending": None, "recent_done": None}
    assert [p for _, p, _ in api.requests] == ["/admin/onboarding"]


def test_the_pending_section_walks_116_names_to_the_end_in_the_apis_order():
    api = FakeApi(admin_onboarding=afx.admin_onboarding(pending=116))
    names = _walk(api, "get_admin_onboarding", "pending", section="pending")
    assert [n["ticker"] for n in names] == [p["ticker"] for p in afx.admin_onboarding()["pending"]]
    assert [n["status"] for n in names[:4]] == ["failed", "failed", "failed", "in_progress"]
    recent = ok(api, "get_admin_onboarding", section="recent_done")
    assert recent["recent_done_total"] == 20 and len(recent["recent_done"]) == 20


def test_a_parked_admin_onboarding_name_says_parked_in_the_brief_and_the_full_row():
    payload = afx.admin_onboarding(pending=6, failed=1)
    ame = payload["pending"][1]  # the in-progress name: loading, then its card was removed
    assert ame["status"] == "in_progress"
    ame.update(in_live_basket=False, parked=True)
    payload["counts"]["parked"] = 1
    api = FakeApi(admin_onboarding=payload)

    brief = {n["ticker"]: n for n in ok(api, "get_admin_onboarding")["pending"]}
    assert brief[ame["ticker"]]["parked"] is True
    assert [t for t, n in brief.items() if n["parked"]] == [ame["ticker"]]

    full = {n["ticker"]: n for n in ok(api, "get_admin_onboarding", section="pending")["pending"]}
    assert full[ame["ticker"]]["parked"] is True
    assert [t for t, n in full.items() if n["parked"]] == [ame["ticker"]]


def test_an_admin_onboarding_queue_that_is_empty_reads_as_zero_counts():
    quiet = afx.admin_onboarding(pending=0, failed=0, recent=0)
    quiet["counts"] = {"queued": 0, "in_progress": 0, "failed": 0, "done": 0, "parked": 0}
    reply = ok(FakeApi(admin_onboarding=quiet), "get_admin_onboarding")
    assert reply["pending_total"] == 0 and reply["pending"] == [] and reply["recent_done"] == []


def test_a_bad_get_admin_onboarding_call_is_rejected_before_any_request():
    api = FakeApi()
    body = failed(api, "get_admin_onboarding", section="bogus")
    assert body["code"] == "invalid_arguments"
    assert body["message"] == (
        "Unknown section 'bogus'; `get_admin_onboarding` has: pending, recent_done."
    )
    assert api.requests == []


# --- every new steward tool, together ------------------------------------------------------------------------------


def test_each_new_tool_refuses_to_run_without_the_api_saying_the_caller_is_a_steward():
    api = FakeApi(steward=False)
    for tool, path in (
        ("get_shared_facts", "/admin/platform-values/queue"),
        ("get_insider_holds", "/admin/insider-holds"),
        ("get_admin_onboarding", "/admin/onboarding"),
    ):
        body = failed(api, tool)
        assert body["code"] == "forbidden" and body["message"] == "stewards only"
        assert api.requests[-1][1] == path


def test_the_new_tools_name_their_panel_and_say_they_only_read():
    async def listing():
        client = ApiClient("http://127.0.0.1:8001", transport=FakeApi().transport())
        reset = CURRENT_PRINCIPAL.set(STEWARD)
        try:
            async with Client(server_mod.build_server(lambda: client)) as session:
                return {t.name: t for t in (await session.list_tools()).tools}
        finally:
            CURRENT_PRINCIPAL.reset(reset)
            await client.aclose()

    tools = asyncio.run(listing())
    for name, panel in (
        ("get_shared_facts", "Admin > Shared facts"),
        ("get_insider_holds", "Admin > Held insider rows"),
        ("get_admin_onboarding", "Admin > Onboarding"),
    ):
        text = tools[name].description
        assert panel in text and text.endswith("Steward scope."), name
        assert "Reads only" in text, name
        assert "asof" not in tools[name].input_schema["properties"], name
    assert "positive when the company consumed cash" in tools["get_shared_facts"].description
    assert "never shown" in tools["get_shared_facts"].description  # a user's email
    assert "Retry" in tools["get_admin_onboarding"].description


def test_a_candidate_with_no_value_offered_says_so_in_the_admin_pages_words():
    """Steward W1: a multi-class share count whose class economics the filing does not state waits with no value; the
    approve route refuses it. The view carries the Admin page's sentence on the waiting candidate and the queue row,
    and only there (a candidate with its value, or a cash one with both figures, carries nothing new).
    """
    from agent_tools.views.admin import shared_facts as sf

    bare = {
        "id": "c1",
        "outcome": "flag",
        "flags": ["dual-class", "class-economics-unread"],
        "shares": None,
        "note": "No value offered: the economics of Common Class B are not established.",
        "located_passages": [],
    }
    assert sf._waiting(bare, "shares", sf.PAGE_LEVELS[0])["no_value_offered"] == sf.NO_VALUE_OFFERED
    assert sf._queue_candidate(bare, "shares")["no_value_offered"] == sf.NO_VALUE_OFFERED
    assert sf.NO_VALUE_OFFERED == "No value offered: enter one with Fix…"
    valued = {**bare, "shares": 39_261_216.0, "flags": ["dual-class"]}
    assert "no_value_offered" not in sf._waiting(valued, "shares", sf.PAGE_LEVELS[0])
    cash = {**bare, "cash_usd": 9.0, "quarterly_burn_usd": None}
    assert sf._queue_candidate(cash, "cash_burn")["no_value_offered"] == sf.NO_VALUE_OFFERED
    assert "no_value_offered" not in sf._queue_candidate(
        {**cash, "quarterly_burn_usd": 1.0}, "cash_burn"
    )


def test_a_share_count_held_for_its_basis_says_so_in_the_admin_pages_words():
    """Round 3: the approve route refuses a share count held for its basis (422 ``no_basis``), whatever its filing
    acceptance. The view says so in the Admin page's words, on the waiting candidate and the queue row, and only on a
    share count carrying a hold flag."""
    from agent_tools.views.admin import shared_facts as sf

    held = {
        "id": "c1",
        "outcome": "flag",
        "flags": ["annual-cover", "count-basis-unread"],
        "shares": 30_000_000.0,
        "note": "Annual cover count.",
        "located_passages": [],
    }
    assert (
        sf._waiting(held, "shares", sf.PAGE_LEVELS[0])["basis_not_settled"] == sf.BASIS_NOT_SETTLED
    )
    assert sf._queue_candidate(held, "shares")["basis_not_settled"] == sf.BASIS_NOT_SETTLED
    assert sf.BASIS_NOT_SETTLED == "Share basis not settled: set the count basis with Fix…"
    opened = {**held, "flags": ["count-basis-open"]}
    assert sf._queue_candidate(opened, "shares")["basis_not_settled"] == sf.BASIS_NOT_SETTLED
    plain = {**held, "flags": ["annual-cover"]}
    assert "basis_not_settled" not in sf._waiting(plain, "shares", sf.PAGE_LEVELS[0])
    from platform_values.basis import BASIS_HOLDS

    assert sf.BASIS_HOLDS == BASIS_HOLDS


def test_a_share_figure_carries_the_0229_basis_and_read_day_only_when_stated():
    """0229: the count's share basis and the day its ADS ratio was read ride beside the count when the row states
    them (they decide whether the cap is withheld), and are left out when unset."""
    from agent_tools.views.admin import shared_facts as sf

    row = {
        "shares": 1_795_943.0,
        "ads_ratio_status": None,
        "count_basis_date": "2026-02-17",
        "ads_ratio_read_on": None,
    }
    assert sf._figures(row, "shares") == {"shares": 1_795_943.0, "count_basis_date": "2026-02-17"}
    known = {
        "shares": 5.0,
        "ads_ratio": 20,
        "ads_ratio_status": "known",
        "ads_ratio_read_on": "2026-04-30",
    }
    assert sf._figures(known, "shares")["ads_ratio_read_on"] == "2026-04-30"


def test_a_steward_decided_split_carries_needs_attention_as_the_api_states_it():
    """2026-12-08: a confirmed split newer evidence goes against carries the API's ``needs_attention`` sentences; a
    row without carries no key."""
    body = afx.splits()
    said = (
        "Needs your attention: after you decided it (2026-11-18), Massive.com stopped listing it."
    )
    body["confirmed"][0]["needs_attention"] = [said]
    rows = ok(FakeApi(splits=body), "get_splits", section="confirmed")["confirmed"]
    assert rows[0]["needs_attention"] == [said]
    assert all("needs_attention" not in r for r in rows[1:])


def test_the_run_keys_are_fields_of_the_admin_run_row():
    """Drift guard: every key the status view copies off a run row is a field of the API's run row."""
    from agent_tools.views.admin import status as admin_status
    from app.schemas_api import AdminRunOut

    assert set(admin_status.RUN_KEYS) <= set(AdminRunOut.model_fields)


def test_the_nightly_issues_block_rides_the_default_reply_with_its_first_companies():
    issues = ok(FakeApi(), "get_admin_status")["nightly_issues"]
    assert issues["asof"] == "2026-11-06"
    (leg,) = issues["passenger_failures"]
    assert (leg["leg"], leg["raised"], leg["passes"]) == ("fund_radar", True, 2)
    assert issues["thesis_fundamentals_errors"] == 1
    assert len(issues["refresh_failed"]) == 5 and issues["refresh_failed_total"] == 6
    assert [c["ticker"] for c in issues["newly_missing"]] == ["TK09"]
    assert [c["ticker"] for c in issues["refresh_skipped"]] == ["TK08"]
    assert issues["cron_at_fallback"] is False and issues["non_session"]["shape"] == "catch-up"
    assert issues["skipped_filings_new"] == [
        {"kind": "form4_unparseable", "label": "Form 4s that could not be read", "new": 2}
    ]
    # a count of theses only: no thesis id or name rides the block
    assert "thesis" not in json.dumps(issues["passenger_failures"]).lower()


def test_the_nightly_issues_section_pages_every_company_and_a_null_block_reads_absent():
    reply = ok(FakeApi(), "get_admin_status", section="nightly_issues")
    assert reply["totals"] == {"refresh_failed": 6, "refresh_skipped": 1, "newly_missing": 1}
    assert reply["thesis_fundamentals_errors"] == 1
    body = afx.status()
    body["nightly_issues"] = None
    assert ok(FakeApi(status=body), "get_admin_status")["nightly_issues"] is None
    quiet = ok(FakeApi(status=body), "get_admin_status", section="nightly_issues")
    assert quiet["present"] is False


def test_the_no_sec_facts_count_rides_the_default_reply_and_pages_in_its_section():
    reply = ok(FakeApi(), "get_admin_status")
    facts = reply["fundamentals_no_sec_facts"]
    assert facts["count"] == 7 and facts["companies_total"] == 7 and len(facts["companies"]) == 5
    assert (
        "fundamentals_no_sec_facts" not in reply["nightly_issues"]
    )  # a fact, outside the issues block
    section = ok(FakeApi(), "get_admin_status", section="no_sec_facts")
    assert section["count"] == 7 and section["totals"] == {"companies": 7}
    body = afx.status()
    body["fundamentals_no_sec_facts"] = None
    assert ok(FakeApi(status=body), "get_admin_status")["fundamentals_no_sec_facts"] is None
    assert ok(FakeApi(status=body), "get_admin_status", section="no_sec_facts")["present"] is False


def _worst_night() -> dict:
    """The bad night: every leg failing with long samples, long company lists with long texts, a 5,000-character
    env value and a read error (texts past the API's own bounds, as an older backend might send)."""
    body = afx.status()
    long = "x" * 5_000
    body["nightly_issues"] = {
        **body["nightly_issues"],
        "passenger_failures": [
            {"leg": f"leg{n}-" + long, "raised": True, "errors": 99, "passes": 20, "sample": long}
            for n in range(30)
        ],
        "refresh_failed": [
            {"security_id": uid("worst-fail", n), "ticker": f"TK{n}", "cik": long, "error": long}
            for n in range(400)
        ],
        "refresh_skipped": [
            {"security_id": uid("worst-skip", n), "ticker": f"TK{n}", "cik": long, "error": long}
            for n in range(400)
        ],
        "newly_missing": [
            {"security_id": uid("worst-miss", n), "ticker": long, "since": "2026-11-01"}
            for n in range(400)
        ],
        "cron_at_fallback": True,
        "cron_at_configured": long + "\nsecond line",
        "non_session": {"asof": "2026-11-07", "at": "2026-11-08T03:30:00Z", "shape": long},
        "late_steps_unfinished_asof": "2026-11-06",
        "missing_closes": long,
        "read_error": True,
    }
    body["fundamentals_no_sec_facts"] = {
        "count": 900,
        "companies": [
            {"security_id": uid("worst-none", n), "ticker": long, "cik": long} for n in range(900)
        ],
    }
    return body


def test_the_worst_night_default_reply_fits_with_honest_totals():
    reply = ok(FakeApi(status=_worst_night()), "get_admin_status")
    issues = reply["nightly_issues"]
    assert issues["refresh_failed_total"] == 400 and issues["newly_missing_total"] == 400
    assert issues["refresh_skipped_total"] == 400
    assert issues["passenger_failures_total"] == 30 and len(issues["passenger_failures"]) <= 8
    assert len(issues["missing_closes"]) == 200
    assert len(issues["cron_at_configured"]) <= 40 and "\n" not in issues["cron_at_configured"]
    assert all(len(p["sample"]) <= 120 for p in issues["passenger_failures"])
    assert issues["read_error"] == "part of this block could not be read"
    assert reply["fundamentals_no_sec_facts"]["companies_total"] == 900


@pytest.mark.parametrize("section", ["nightly_issues", "no_sec_facts"])
def test_the_worst_night_sections_page_within_the_budget(section):
    api = FakeApi(status=_worst_night())
    first = ok(api, "get_admin_status", section=section)
    assert first["next_cursor"] is not None
    second = ok(api, "get_admin_status", section=section, cursor=first["next_cursor"])
    assert second["totals"] == first["totals"]


# --- the share-count audit (2.33.0) ---------------------------------------------------------------------------------


def test_the_default_queue_carries_the_share_audits_header_only():
    """The default read asks the queue, then the stored audit run, and carries its header (never its rows)."""
    api = FakeApi()
    reply = ok(api, "get_shared_facts")
    assert [r[1] for r in api.requests] == ["/admin/platform-values/queue", "/admin/share-audit"]
    head = reply["share_audit"]
    assert head["summary"].startswith(
        "The share-count audit last ran 2026-11-05 23:05 EST: 40 share counts"
    )
    assert set(head) == {"summary", "stale", "must_see_total"}  # the brief form: no counts, no rows
    assert (head["stale"], head["must_see_total"]) == (False, 2)
    # a section read, and a later page, ask the queue alone
    api = FakeApi()
    ok(api, "get_shared_facts", section="user_flags")
    ok(api, "get_shared_facts", cursor=3)
    assert [r[1] for r in api.requests] == ["/admin/platform-values/queue"] * 2


def test_the_audit_must_see_section_pages_its_rows_within_the_budget():
    api = FakeApi(share_audit=afx.share_audit(must_see=60))
    reply = ok(api, "get_shared_facts", section="audit_must_see")
    assert [r[1] for r in api.requests] == ["/admin/share-audit"]
    assert reply["section"] == "audit_must_see" and reply["must_see_listed"] == 60
    assert reply["share_audit"]["must_see_total"] == 60
    assert (
        reply["share_audit"]["counts"]["needs_reader"] == 1
        and reply["share_audit"]["code_sha"] == "abc1234"
    )
    first = reply["must_see"][0]
    assert first["ticker"] == "TK01" and first["reason"].startswith("the stored ADS ratio of 1")
    assert len(first["evidence"]) == shared_facts_view.AUDIT_EVIDENCE
    assert first["evidence_total_chars"] > shared_facts_view.AUDIT_EVIDENCE  # a cut is never silent
    assert (first["owed"], first["changed"], first["kept"], first["user_flag"]) == (
        True,
        False,
        False,
        False,
    )
    assert first["card"] == "on_card"
    assert (reply["share_audit"]["can_raise"], reply["share_audit"]["unaudited_total"]) == (True, 3)
    shown = len(reply["must_see"])
    assert 1 <= shown < 60 and reply["next_cursor"] == shown
    nxt = ok(api, "get_shared_facts", section="audit_must_see", cursor=shown)
    assert nxt["must_see"][0]["ticker"] == f"TK{shown + 1:02d}"


@pytest.mark.parametrize(
    "args,needle",
    [
        (
            {"section": "audit_must_see", "flag": "dual-class"},
            "flag cannot be combined with section=audit_must_see.",
        ),
        (
            {"section": "audit_must_see", "pen": "only"},
            "pen narrows the queue, not section=audit_must_see.",
        ),
        ({"section": "audit_must_see", "t": "TK01"}, "t narrows section=company only."),
    ],
)
def test_the_audit_must_see_section_refuses_the_queues_narrowings(args, needle):
    body = failed(FakeApi(), "get_shared_facts", **args)
    assert body["code"] == "invalid_arguments" and needle in body["message"]
