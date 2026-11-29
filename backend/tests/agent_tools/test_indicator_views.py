"""``list_indicators`` and ``compute_indicator``: the pure view on honest fixtures, then both tools through the MCP SDK.

The fixtures come from the REAL kernel over a seeded synthetic walk and are validated through the route's own wire
models, so a drift between the fixture and the route fails here. No database.
"""

from __future__ import annotations

import asyncio
import json
import re

import pytest

pytest.importorskip("mcp")

from mcp.client.client import Client  # noqa: E402

from agent_tools import server as server_mod  # noqa: E402
from agent_tools.budget import OutputTooLarge, size  # noqa: E402
from agent_tools.client import ApiClient  # noqa: E402
from agent_tools.views import indicators as view  # noqa: E402
from app.routers.dashboards.ticker_lookup import (  # noqa: E402
    TickerLookupIndicatorCatalogOut,
    TickerLookupIndicatorsOut,
)
from tests.agent_tools import fixtures as fx  # noqa: E402
from tests.agent_tools.fake_api import FakeApi  # noqa: E402

RESOLVED = {"security_id": fx.uid("sec", "lookup"), "ticker": "TK01", "name": "Company 01"}
BANNED = ("buy", "sell", "exit", "overbought", "oversold", "bullish", "bearish", "target")


def read(spec="rsi(14)", **kw):
    reply = fx.indicators_reply(spec, **kw)
    TickerLookupIndicatorsOut.model_validate(reply)  # the fixture is the route's own shape
    return reply


def shaped(reply, **kw):
    return view.view_indicator(
        reply, resolved=RESOLVED, asof=reply["asof"], indicator=kw.pop("indicator", "rsi"), **kw
    )


# --- the catalog -------------------------------------------------------------------------------------------------


def test_the_catalog_view_is_compact_and_fits_its_budget():
    catalog = fx.indicator_catalog()
    TickerLookupIndicatorCatalogOut.model_validate(catalog)
    reply = view.view_indicator_catalog(catalog)
    assert size(reply) <= view.CATALOG_BUDGET
    assert reply["asof"] is None and reply["source"] == "live"
    names = [i["name"] for i in reply["indicators"]]
    assert names == [i["name"] for i in catalog["indicators"]]
    rsi = next(i for i in reply["indicators"] if i["name"] == "rsi")
    src = next(i for i in catalog["indicators"] if i["name"] == "rsi")
    assert rsi["params"] == [
        {k: p[k] for k in ("key", "default", "min", "max", "integer")} for p in src["params"]
    ]
    assert rsi["lines"] == [{k: ln[k] for k in ("key", "unit", "decimals")} for ln in src["lines"]]
    assert (
        rsi["default_spec"] == src["default_spec"]
        and rsi["default_window"] == src["default_window"]
    )
    assert reply["points_max"] == catalog["points_max"] and reply["timeframes"] == [
        "daily",
        "weekly",
    ]


# --- the read ----------------------------------------------------------------------------------------------------


def test_the_view_copies_the_apis_values_and_computes_nothing():
    payload = read("macd(12,26,9)", points=20)
    reply = shaped(payload, indicator="macd")
    assert reply["ticker"] == "TK01" and reply["security_id"] == RESOLVED["security_id"]
    assert (
        reply["asof"] == payload["asof"]
        and reply["source"] == "live"
        and reply["clock"] == "public"
    )
    assert reply["spec"] == payload["basis"]["specs"][0]
    assert reply["spec"]["params"] == {"fast": 12, "slow": 26, "signal": 9}
    assert reply["bars_used"] == payload["basis"]["bars_used"]
    assert reply["read"]["read_from"] == payload["basis"]["read_from"]
    dates = [b["d"] for b in payload["bars"]]
    assert [ln["key"] for ln in reply["lines"]] == [ln["key"] for ln in payload["lines"]]
    for got, src in zip(reply["lines"], payload["lines"]):
        assert got["values"] == [[d, v] for d, v in zip(dates, src["values"])]
        assert got["last"] == [dates[-1], src["values"][-1]]
        assert got["window"] == src["window"] and got["notes"] == src["notes"]
        assert (got["label"], got["unit"], got["decimals"]) == (
            src["label"],
            src["unit"],
            src["decimals"],
        )
    assert reply["states"] == [
        {"label": s["label"], "since": s["since"], "since_open_ended": s["since_open_ended"]}
        for s in payload["states"]
    ]
    assert reply["points_shown"] == reply["points_read"] == 20
    assert (
        reply["stale"] == payload["basis"]["stale"]
        and reply["scale_note"] == payload["basis"]["scale_note"]
    )
    assert reply["flag"] is None and "last_bar" not in reply
    assert "next_cursor" not in reply and "rows" not in reply


def test_only_the_last_ten_events_ride_oldest_first_with_the_total():
    payload = read("rsi(2)", points=120)
    events = payload["events"]
    assert (
        len(events) > 10
    ), "the seeded walk must cross a threshold often enough to exercise the cut"
    reply = shaped(payload)
    assert reply["events_total"] == len(events)
    assert reply["events"] == [{"d": e["d"], "label": e["label"]} for e in events[-10:]]
    assert [e["d"] for e in reply["events"]] == sorted(e["d"] for e in reply["events"])


def test_a_partial_weekly_bar_carries_its_label_and_a_complete_one_does_not():
    payload = read("rsi(14)", timeframe="weekly", points=10)
    last = payload["bars"][-1]
    assert last["partial"] is True and "partial" in last["label"]
    reply = shaped(payload)
    assert reply["timeframe"] == "weekly"
    assert reply["last_bar"] == {"d": last["d"], "label": last["label"]}
    daily = shaped(read("rsi(14)", points=10))
    assert "last_bar" not in daily


def test_a_short_tape_reads_na_with_its_bar_count():
    payload = read("rsi(14)", bars=40, points=20)
    reply = shaped(payload)
    line = reply["lines"][0]
    assert line["last"][1] is None and any(n.startswith("n/a: 40/") for n in line["notes"])


def test_the_trim_drops_the_oldest_values_of_every_line_together_to_fit():
    payload = read("bollinger(20,2)", points=120)
    assert len(payload["lines"]) == 4
    full = size(
        {
            "lines": [
                [[d, v] for d, v in zip([b["d"] for b in payload["bars"]], ln["values"])]
                for ln in payload["lines"]
            ]
        }
    )
    assert full > view.BUDGET, "the fixture must overflow the budget so the trim is exercised"
    reply = shaped(payload, indicator="bollinger")
    assert size(reply) <= view.BUDGET
    shown = reply["points_shown"]
    assert 1 <= shown < reply["points_read"] == 120
    dates = [b["d"] for b in payload["bars"]]
    for got, src in zip(reply["lines"], payload["lines"]):
        assert len(got["values"]) == shown
        assert got["values"] == [[d, v] for d, v in zip(dates[-shown:], src["values"][-shown:])]
        assert got["last"] == [dates[-1], src["values"][-1]]  # the newest bar always survives


def test_a_reply_that_cannot_fit_even_at_one_value_hints_points():
    payload = read("bollinger(20,2)", points=5)
    state = {
        "spec": "bollinger(20,2)",
        "line": "upper",
        "label": "a relation " * 4,
        "since": "2026-11-02",
        "since_open_ended": False,
    }
    payload["states"] = [state] * 400
    with pytest.raises(OutputTooLarge) as caught:
        shaped(payload, indicator="bollinger")
    assert caught.value.hint == "points"


# --- the two tools through the MCP SDK ---------------------------------------------------------------------------


def call(api, name, args):
    async def go():
        client = ApiClient("http://127.0.0.1:8001", transport=api.transport())
        try:
            async with Client(server_mod.build_server(lambda: client)) as session:
                return await session.call_tool(name, args)
        finally:
            await client.aclose()

    return asyncio.run(go())


def indicator_requests(api):
    return [q for _, p, q in api.requests if p.endswith("/indicators") and "spec" in q]


def test_params_join_into_one_spec_and_the_arguments_reach_the_route():
    api = FakeApi()
    result = call(
        api,
        "compute_indicator",
        {
            "ticker": "tk01",
            "indicator": "MACD",
            "params": [12, 26, 9],
            "timeframe": "weekly",
            "points": 7,
        },
    )
    assert not result.is_error, result.content[0].text
    assert indicator_requests(api) == [
        {"spec": "macd(12,26,9)", "asof": fx.ASOF, "tf": "weekly", "points": "7"}
    ]
    reply = result.structured_content
    assert reply["timeframe"] == "weekly" and reply["spec"]["spec"] == "macd(12,26,9)"
    assert all(len(ln["values"]) == 7 for ln in reply["lines"])
    assert all(method == "GET" for method, _, _ in api.requests)


def test_a_short_params_list_leaves_the_rest_at_their_defaults_and_a_float_keeps_its_decimals():
    api = FakeApi()
    result = call(
        api, "compute_indicator", {"ticker": "tk01", "indicator": "bollinger", "params": [20, 2.5]}
    )
    assert not result.is_error, result.content[0].text
    assert indicator_requests(api)[0]["spec"] == "bollinger(20,2.5)"
    assert result.structured_content["spec"]["params"] == {"period": 20, "mult": 2.5}
    call(api, "compute_indicator", {"ticker": "tk01", "indicator": "rsi"})
    assert (
        indicator_requests(api)[1]["spec"] == "rsi" and indicator_requests(api)[1]["points"] == "20"
    )


def test_a_422_from_the_route_reaches_the_agent_in_the_routes_own_words():
    api = FakeApi()
    result = call(api, "compute_indicator", {"ticker": "tk01", "indicator": "rsi", "params": [500]})
    assert result.is_error
    err = json.loads(result.content[0].text)
    assert err["code"] == "api_rejected" and err["retryable"] is False
    assert "whole number from" in err["message"] and "got 500" in err["message"]
    unknown = json.loads(
        call(api, "compute_indicator", {"ticker": "tk01", "indicator": "nope"}).content[0].text
    )
    assert unknown["code"] == "api_rejected" and "unknown indicator" in unknown["message"]


def test_bad_arguments_are_rejected_before_any_request():
    api = FakeApi()
    for args in (
        {"ticker": "tk01", "indicator": "rsi", "params": [1, 2, 3, 4]},
        {"ticker": "tk01", "indicator": "rsi", "points": 121},
        {"ticker": "tk01", "indicator": "rsi", "timeframe": "monthly"},
        {"ticker": "tk01", "indicator": "rsi(14)"},
        {"ticker": "tk01", "indicator": "rsi", "params": [-1]},
    ):
        result = call(api, "compute_indicator", args)
        assert (
            result.is_error and json.loads(result.content[0].text)["code"] == "invalid_arguments"
        ), args
    assert not indicator_requests(api)


def test_an_unknown_ticker_is_the_existing_unknown_ticker_failure():
    err = json.loads(
        call(FakeApi(), "compute_indicator", {"ticker": "ZZZZ", "indicator": "rsi"}).content[0].text
    )
    assert err["code"] == "unknown_ticker"


def test_the_widest_reply_through_the_tool_fits_or_fails_with_the_points_hint():
    result = call(
        FakeApi(), "compute_indicator", {"ticker": "tk01", "indicator": "bollinger", "points": 120}
    )
    assert not result.is_error, result.content[0].text
    assert len(result.content[0].text) <= view.BUDGET


def test_list_indicators_reads_the_catalog_route_only():
    api = FakeApi()
    result = call(api, "list_indicators", {})
    assert not result.is_error and result.structured_content["asof"] is None
    assert [p for _, p, _ in api.requests] == ["/dashboards/ticker-lookup/indicators"]
    assert len(result.content[0].text) <= view.CATALOG_BUDGET


# --- invariant 5: the words an agent reads ------------------------------------------------------------------------


def _strings(node):
    if isinstance(node, str):
        yield node
    elif isinstance(node, dict):
        for k, v in node.items():
            if k in ("description", "title") or isinstance(v, (dict, list)):
                yield from _strings(v)
    elif isinstance(node, list):
        for v in node:
            yield from _strings(v)


def _listed():
    async def go():
        client = ApiClient("http://127.0.0.1:8001", transport=FakeApi().transport())
        try:
            async with Client(server_mod.build_server(lambda: client)) as session:
                return {t.name: t for t in (await session.list_tools()).tools}
        finally:
            await client.aclose()

    return asyncio.run(go())


def test_the_two_tools_words_hold_the_advisory_wording_rules():
    tools = _listed()
    texts = []
    for name in ("list_indicators", "compute_indicator"):
        tool = tools[name]
        texts.append(tool.description)
        texts.extend(_strings(tool.input_schema))
        texts.extend(_strings(tool.output_schema))
    notes = [view.CATALOG_NOTE, view.READ_NOTE]
    for text in texts + notes:
        low = text.lower()
        for word in BANNED:
            assert not re.search(rf"\b{word}\b", low), (word, text)
    for text in [t for t in texts + notes if re.search(r"\bstop\b", t.lower())]:
        assert (
            "never a stop" in text.lower()
        ), text  # the one sentence that says ATR is never a stop
    description = tools["compute_indicator"].description
    for phrase in (
        "never an input to the call and never an instruction",
        "ATR is a volatility reading, never a stop or a size",
        "never stored",
        "n/a with its bar count",
    ):
        assert phrase in description, phrase
    assert (
        "never an input to the call and never an instruction"
        in tools["list_indicators"].description
    )
