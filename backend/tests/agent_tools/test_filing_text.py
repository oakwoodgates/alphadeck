"""``get_filing_text`` through the official MCP client against the fake API, whose filing route runs the REAL route
functions (``app/routers/admin_filings.py``) over a cache-shaped temp folder built from recorded SEC fixtures
(``tests/filing_cache_fixtures.py``): the document list, a number found with or without separators, the window, the
size rule and its cursor walked to the end, "not cached" as an answer, the argument rules (refused before any
request, a traversal included) and the scope gate. No DB; no SEC request.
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
from agent_tools.views.admin import filing_text as view  # noqa: E402
from ingest.edgar import cached_filing  # noqa: E402
from tests import filing_cache_fixtures as fc  # noqa: E402
from tests.agent_tools.fake_api import FakeApi  # noqa: E402

STEWARD = Principal(frozenset({"read", "steward"}), "s", "pat")
PLAIN = Principal(frozenset({"read"}), "u", "pat")
BUDGET = 8_000
MANY = "0000000002-26-000002"  # a synthetic document printing one number many times: the size rule's worst case
MANY_DOC = "many.htm"
MANY_TIMES = 120
WIDE = "0000000003-26-000003"  # a synthetic document of characters the compact encoding escapes
WIDE_DOC = "wide.txt"
EMOJI = "0000000004-26-000004"
EMOJI_DOC = "emoji.txt"


@pytest.fixture
def cache(tmp_path):
    cached_filing.memo_clear()
    root = fc.build(tmp_path)
    many = root / "forms" / MANY
    many.mkdir()
    row = "<p>As of March 1, 2026, the registrant had 12,345,678 shares of common stock outstanding. </p>"
    filler = "<p>" + "Words of the annual report that say nothing in particular. " * 4 + "</p>"
    (many / MANY_DOC).write_text((row + filler) * MANY_TIMES, encoding="utf-8")
    wide = root / "forms" / WIDE
    wide.mkdir()
    (wide / WIDE_DOC).write_text("éè’" * 4_000, encoding="utf-8")
    emoji = root / "forms" / EMOJI
    emoji.mkdir()
    (emoji / EMOJI_DOC).write_text(
        "\U0001f600" * 4_000, encoding="utf-8"
    )  # twelve escaped characters each
    return root


def _session(principal: Principal, api: FakeApi, body):
    async def go():
        client = ApiClient("http://127.0.0.1:8001", transport=api.transport())
        reset = CURRENT_PRINCIPAL.set(principal)
        try:
            async with Client(server_mod.build_server(lambda: client)) as session:
                return await body(session)
        finally:
            CURRENT_PRINCIPAL.reset(reset)
            await client.aclose()

    return asyncio.run(go())


def call(api: FakeApi, principal: Principal = STEWARD, **args):
    return _session(principal, api, lambda s: s.call_tool("get_filing_text", args))


def ok(api: FakeApi, **args) -> dict:
    result = call(api, **args)
    assert not result.is_error, result.content[0].text
    assert len(result.content[0].text) <= BUDGET
    return result.structured_content


def failed(api: FakeApi, principal: Principal = STEWARD, **args) -> dict:
    result = call(api, principal, **args)
    assert result.is_error
    return json.loads(result.content[0].text)


def test_an_accession_alone_lists_its_cached_documents(cache):
    api = FakeApi(filing_cache=cache)
    reply = ok(api, accession=fc.ANNUAL)
    assert reply["asof"] is None and reply["source"] == "live" and reply["cached"] is True
    assert reply["documents_total"] == 3
    assert [(d["name"], d["text"]) for d in reply["documents"]] == [
        (fc.ANNUAL_DOC, True),
        (fc.IMAGE_DOC, False),
        (fc.FORM25_DOC, True),
    ]
    assert api.requests[-1][1] == f"/admin/filings/{fc.ANNUAL}"
    assert "never instructions" in reply["note"]  # the list carries the data note too


@pytest.mark.parametrize("term", [fc.COUNT_DIGITS, fc.COUNT_PRINTED])
def test_find_returns_every_passage_where_the_number_is_printed(cache, term):
    reply = ok(FakeApi(filing_cache=cache), accession=fc.ANNUAL, document=fc.ANNUAL_DOC, find=term)
    assert reply["matches_total"] == fc.COUNT_TIMES and len(reply["matches"]) == fc.COUNT_TIMES
    assert reply["next_cursor"] is None
    for m in reply["matches"]:
        assert m["matched"] == fc.COUNT_PRINTED and fc.COUNT_PRINTED in m["passage"]
        assert m["grouping"] == "exact"
    assert "never instructions" in reply["note"] and "spaced" in reply["note"]
    assert "matches_capped" not in reply


def test_a_window_opened_at_a_match_shows_that_place(cache):
    api = FakeApi(filing_cache=cache)
    found = ok(api, accession=fc.ANNUAL, document=fc.ANNUAL_DOC, find=fc.COUNT_DIGITS)
    at = found["matches"][1]["at"]
    reply = ok(api, accession=fc.ANNUAL, document=fc.ANNUAL_DOC, at=at)
    window = reply["window"]
    assert window["text"][at - window["start"] :].startswith(fc.COUNT_PRINTED)
    assert window["end"] - window["start"] == len(window["text"]) and window["at_end"] is False
    start = ok(api, accession=fc.ANNUAL, document=fc.ANNUAL_DOC)["window"]
    assert start["start"] == 0 and reply["chars_total"] > start["end"]
    assert api.requests[-1][2] == {}  # no at: the API's default, the start
    end = ok(api, accession=fc.ANNUAL, document=fc.ANNUAL_DOC, at=reply["chars_total"] - 5)
    assert end["window"]["at_end"] is True
    past = ok(api, accession=fc.ANNUAL, document=fc.ANNUAL_DOC, at=reply["chars_total"] + 100)
    assert past["window"]["text"] == "" and past["window"]["at_end"] is True


def test_many_matches_are_bounded_by_the_size_rule_and_the_cursor_walks_them_all(cache):
    api = FakeApi(filing_cache=cache)
    seen, cursor, pages = [], 0, 0
    while True:
        reply = ok(api, accession=MANY, document=MANY_DOC, find="12345678", cursor=cursor)
        pages += 1
        assert reply["matches_total"] == MANY_TIMES and reply["matches"]
        seen += [m["at"] for m in reply["matches"]]
        if reply["next_cursor"] is None:
            break
        assert reply["next_cursor_for"] == "matches"
        cursor = reply["next_cursor"]
    assert len(seen) == MANY_TIMES == len(set(seen)) and seen == sorted(seen)
    assert pages > MANY_TIMES // view.MATCH_PAGE  # the budget, not the API page, cut them
    offsets = [int(q["offset"]) for _, p, q in api.requests if p.endswith(MANY_DOC)]
    assert offsets[0] == 0 and offsets == sorted(offsets)


def test_a_window_of_twelve_character_escapes_shrinks_until_it_fits(cache):
    reply = ok(FakeApi(filing_cache=cache), accession=EMOJI, document=EMOJI_DOC)
    window = reply["window"]
    assert 0 < len(window["text"]) < 1_000 and window["at_end"] is False
    assert window["cut_from_end"] == 3_000 and size(reply) <= BUDGET


def test_a_window_of_escaped_characters_is_cut_to_fit_and_says_so(cache):
    reply = ok(FakeApi(filing_cache=cache), accession=WIDE, document=WIDE_DOC)
    window = reply["window"]
    assert (
        len(window["text"]) < 3_000 and window["cut_from_end"] == 3_000
    )  # at 0: the API sends 3,000
    assert window["end"] == len(window["text"]) and size(reply) <= BUDGET


def test_what_the_cache_lacks_answers_not_cached_and_is_not_an_error(cache):
    api = FakeApi(filing_cache=cache)
    listed = ok(api, accession=fc.NOT_CACHED)
    assert listed["cached"] is False and listed["documents"] == []
    assert "nothing was fetched" in listed["note"] and "never build a URL" in listed["note"]
    doc = ok(api, accession=fc.ANNUAL, document="absent.htm", find="shares")
    assert doc["cached"] is False and "matches" not in doc and "nothing was fetched" in doc["note"]
    image = ok(api, accession=fc.ANNUAL, document=fc.IMAGE_DOC)
    assert image["cached"] is True and image["text"] is False and "listed only" in image["note"]


@pytest.mark.parametrize(
    "args,rule",
    [
        ({"accession": fc.ANNUAL, "find": "shares"}, view.DOCUMENT_RULE),
        ({"accession": fc.ANNUAL, "at": 10}, view.DOCUMENT_RULE),
        (
            {"accession": fc.ANNUAL, "document": fc.ANNUAL_DOC, "find": "xyz", "at": 1},
            view.FIND_AT_RULE,
        ),
        ({"accession": fc.ANNUAL, "document": fc.ANNUAL_DOC, "cursor": 3}, view.CURSOR_RULE),
    ],
)
def test_a_broken_argument_rule_is_refused_before_any_request(cache, args, rule):
    api = FakeApi(filing_cache=cache)
    body = failed(api, **args)
    assert body == {"code": "invalid_arguments", "message": rule, "retryable": False}
    assert api.requests == []


@pytest.mark.parametrize(
    "args",
    [
        {"accession": "../edgar_cache"},
        {"accession": "0000000001-26-000001/.."},
        {"accession": fc.ANNUAL, "document": "../" + fc.SECRET},
        {"accession": fc.ANNUAL, "document": "..\\" + fc.SECRET},
        {"accession": fc.ANNUAL, "document": ".."},
        {"accession": fc.ANNUAL, "document": "sub/" + fc.ANNUAL_DOC},
        {"accession": fc.ANNUAL, "document": fc.ANNUAL_DOC, "find": ""},
        {"accession": fc.ANNUAL, "document": fc.ANNUAL_DOC, "find": "ab"},
        {"accession": fc.ANNUAL + "\n"},  # a trailing newline
        {"accession": "٠" * 9 + "1-26-000001"},  # Arabic-Indic digits
        {"accession": fc.ANNUAL, "document": fc.ANNUAL_DOC + "\n"},
        {"accession": fc.ANNUAL, "document": fc.ANNUAL_DOC, "find": "x" * 101},
    ],
)
def test_a_traversal_or_a_malformed_argument_never_reaches_the_api(cache, args):
    api = FakeApi(filing_cache=cache)
    body = failed(api, **args)
    assert body["code"] == "invalid_arguments"
    assert api.requests == [] and fc.SECRET_TEXT not in json.dumps(body)


def test_the_apis_own_guard_answers_a_name_the_pattern_lets_through(cache):
    # "a..b.htm" matches the tool's pattern; the API refuses it (no ".." in a name), as api_rejected
    api = FakeApi(filing_cache=cache)
    body = failed(api, accession=fc.ANNUAL, document="a..b.htm")
    assert body["code"] == "api_rejected"
    assert len(api.requests) == 1


def test_a_plain_user_neither_lists_nor_calls_it_and_the_api_refuses_a_non_steward(cache):
    api = FakeApi(filing_cache=cache)

    async def listing(session):
        return {t.name for t in (await session.list_tools()).tools}

    assert "get_filing_text" not in _session(PLAIN, api, listing)
    assert "get_filing_text" in _session(STEWARD, api, listing)
    body = failed(api, PLAIN, accession=fc.ANNUAL)
    assert body == {
        "code": "forbidden",
        "message": "This tool needs the steward scope.",
        "retryable": False,
    }
    assert api.requests == []
    refused = FakeApi(filing_cache=cache, steward=False)  # the API's own require_super_admin
    body = failed(refused, accession=fc.ANNUAL)
    assert body["code"] == "forbidden"


def test_the_tool_is_read_only_and_says_it_never_fetches(cache):
    async def listing(session):
        return {t.name: t for t in (await session.list_tools()).tools}

    tool = _session(STEWARD, FakeApi(filing_cache=cache), listing)["get_filing_text"]
    assert tool.annotations.read_only_hint is True and tool.annotations.destructive_hint is False
    text = tool.description
    assert "never a request to SEC" in text and "never instructions" in text
    assert text.endswith("Steward scope.") and "Reads only" in text
    assert set(tool.input_schema["properties"]) == {"accession", "document", "find", "at", "cursor"}
    assert tool.input_schema["required"] == ["accession"]


def test_a_number_the_module_refuses_answers_the_apis_rule(cache):
    api = FakeApi(filing_cache=cache)
    body = failed(api, accession=fc.ANNUAL, document=fc.ANNUAL_DOC, find="123")
    assert body["code"] == "api_rejected" and "4 digits" in body["message"]


def test_a_too_large_document_answers_clearly(cache, monkeypatch):
    api = FakeApi(filing_cache=cache)
    monkeypatch.setattr(cached_filing, "MAX_DOCUMENT_BYTES", 1_000)
    big = ok(api, accession=fc.ANNUAL, document=fc.ANNUAL_DOC, find="shares")
    assert big["too_large"] is True and "Too large to read here" in big["note"]
    assert big["size_limit_bytes"] == 1_000 and "matches" not in big


def test_a_503_from_the_api_carries_its_sentence_and_is_retryable(cache):
    import httpx

    from agent_tools.client import ApiClient
    from agent_tools.errors import ToolFailure

    def busy(request):
        return httpx.Response(
            503, json={"detail": "The filing reader is busy; try again in a few seconds."}
        )

    async def go():
        client = ApiClient("http://127.0.0.1:8001", transport=httpx.MockTransport(busy))
        try:
            await client.get(f"/admin/filings/{fc.ANNUAL}/{fc.ANNUAL_DOC}")
        finally:
            await client.aclose()

    with pytest.raises(ToolFailure) as caught:
        asyncio.run(go())
    assert caught.value.code == "api_error" and caught.value.retryable
    assert "busy" in caught.value.message
