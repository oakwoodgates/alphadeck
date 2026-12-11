"""Schema portability lint: every registered MCP tool is declarable in other clients' function-calling APIs.

No I/O, no DB: the server is built in-process the way ``tests/agent_tools/test_principal.py`` does it, listed as a
steward (the widest listing: 25 tools), and each tool's ``inputSchema`` is checked against the rules below. Each
rule cites the vendor sentence it rests on (read 2026-12-11). A rule without a vendor source says so.

An existing violation is recorded in ``ALLOWED`` by name, never fixed here: a tool-schema change is a contract
change with an MCP version bump (``docs/AGENT_TOOLS.md``). A NEW violation fails the test, and a stale allowlist
entry fails it too, so the list only shrinks.

Not linted: prompt names and arguments (no prompt-name rule was read in the vendor docs), ``outputSchema`` (it
describes the reply, which no function-calling API receives), description length (no limit cited).
"""

from __future__ import annotations

import asyncio
import re

import pytest

pytest.importorskip("mcp")

from mcp.client.client import Client  # noqa: E402

from agent_tools import server as server_mod  # noqa: E402
from agent_tools.client import ApiClient  # noqa: E402
from agent_tools.principal import CURRENT_PRINCIPAL, Principal  # noqa: E402
from tests.agent_tools.fake_api import FakeApi  # noqa: E402

STEWARD = Principal(frozenset({"read", "steward"}), "s", "pat")

# RULE 1, tool name. OpenAI Chat Completions reference (tools[].function.name):
# "Must be a-z, A-Z, 0-9, or contain underscores and dashes, with a maximum length of 64."
# https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create
# Narrower than Gemini FunctionDeclaration.name (a-z, A-Z, 0-9, underscores, colons, dots, dashes; 128 max,
# https://aistudio.google.com/api-reference/caching) and than MCP 2025-11-25 ("SHOULD be between 1 and 128
# characters", letters, digits, "_", "-", "." only; https://modelcontextprotocol.io/specification/2025-11-25/server/tools).
NAME = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")

# RULE 2, root. MCP: inputSchema "MUST be a valid JSON Schema object (not null)" (same MCP page); OpenAI
# structured outputs: "Root objects must not be anyOf and must be an object."
# https://developers.openai.com/api/docs/guides/structured-outputs . So: type object, with a properties map,
# and no anyOf at the root.

# RULE 3, keywords. The set Gemini's Schema object lists (https://aistudio.google.com/api-reference/caching):
# type, format, title, description, nullable, enum, items, maxItems, minItems, properties, required,
# minProperties, maxProperties, minimum, maximum, minLength, maxLength, pattern, example, anyOf,
# propertyOrdering, default. Anything outside it (patternProperties, additionalProperties, $ref, $defs, const,
# oneOf, allOf, not, if/then/else) is not on that list. OpenAI structured outputs additionally names these as
# unsupported: "allOf, not, dependentRequired, dependentSchemas, if, then, else", and "Some features of JSON
# schema are not supported" (https://developers.openai.com/api/docs/guides/function-calling). The tools use the
# portable subset below; this keeps it that way. ("nullable", "format", "example", "propertyOrdering" are
# Gemini-only or untested at OpenAI, so they are left out of the set the tools may use.)
KEYWORDS = frozenset(
    {
        "type",
        "title",
        "description",
        "enum",
        "items",
        "maxItems",
        "minItems",
        "properties",
        "required",
        "minProperties",
        "maxProperties",
        "minimum",
        "maximum",
        "minLength",
        "maxLength",
        "pattern",
        "anyOf",
        "default",
    }
)

# RULE 4, every property declares a type. Gemini: Schema "type (required)"; OpenAI strict mode types every field.
# A nullable union (anyOf of typed branches, one of them {"type": "null"}) counts: Gemini lists anyOf and a NULL
# type, OpenAI lists anyOf. Each anyOf branch must itself declare a type.

# RULE 5, every property has a description. NO VENDOR SOURCE: a project convention (a client model chooses
# arguments from the text), kept as a ratchet through ALLOWED.

# Existing violations, by (rule, tool, path). Fixing one changes a tool's schema: an MCP contract change with a
# version bump, so none is fixed here. "fix" says what it would take.
ALLOWED: dict[tuple[str, str, str], str] = {
    # RULE 3: get_recipe.arguments is a free-name string map. Fix: take the arguments as a JSON string, or as a
    # list of {name, value} pairs, in the tool signature (agent_tools/server.py get_recipe).
    (
        "keyword",
        "get_recipe",
        "arguments.anyOf[0].patternProperties",
    ): "free-name map; Gemini lists no patternProperties",
}

# RULE 5: properties with no description today (15, on 7 tools). Fix: add a description to each Field in
# agent_tools/server.py and bump the MCP version.
_UNDESCRIBED: frozenset[tuple[str, str]] = frozenset(
    {
        ("compute_indicator", "timeframe"),
        ("get_call", "detail"),
        ("get_call", "section"),
        ("get_playbooks", "include_archived"),
        ("get_thesis", "detail"),
        ("list_theses", "detail"),
        ("list_theses", "include_archived"),
        ("list_theses", "state"),
        ("lookup_ticker", "section"),
        ("read_dashboard", "dashboard"),
        ("read_dashboard", "days"),
        ("read_dashboard", "group_by"),
        ("read_dashboard", "include_silent"),
        ("read_dashboard", "role"),
        ("read_dashboard", "rows"),
    }
)


def _listing() -> list[dict]:
    """Every tool a steward sees, as the wire dict (``inputSchema`` alias)."""

    async def go():
        client = ApiClient("http://127.0.0.1:8001", transport=FakeApi().transport())
        reset = CURRENT_PRINCIPAL.set(STEWARD)
        try:
            server = server_mod.build_server(lambda: client)
            async with Client(server) as session:
                tools = (await session.list_tools()).tools
            return [
                t.model_dump(mode="json", exclude_none=True, by_alias=True) for t in tools
            ], len(server_mod.SCOPES)
        finally:
            CURRENT_PRINCIPAL.reset(reset)
            await client.aclose()

    return asyncio.run(go())


TOOLS, REGISTERED = _listing()


def _keywords(node, path: str, found: list[tuple[str, str]]) -> None:
    """Every schema keyword under ``node`` as (keyword, path); a ``properties`` map's keys are names, not keywords."""
    if not isinstance(node, dict):
        return
    for key, value in node.items():
        here = f"{path}.{key}" if path else key
        if key not in KEYWORDS:
            found.append((key, here))
            continue  # an unknown keyword's body is not walked
        if key == "properties" and isinstance(value, dict):
            for name, sub in value.items():
                _keywords(sub, f"{path}.{name}" if path else name, found)
        elif key == "items":
            _keywords(value, here, found)
        elif key == "anyOf" and isinstance(value, list):
            for i, sub in enumerate(value):
                _keywords(sub, f"{here}[{i}]", found)


def violations(tool: dict) -> set[tuple[str, str, str]]:
    name, schema = tool["name"], tool.get("inputSchema") or {}
    out: set[tuple[str, str, str]] = set()
    if not NAME.match(name):
        out.add(("name", name, ""))
    if schema.get("type") != "object" or not isinstance(schema.get("properties"), dict):
        out.add(("root", name, "type object with properties"))
    if "anyOf" in schema:
        out.add(("root", name, "anyOf at the root"))
    found: list[tuple[str, str]] = []
    _keywords(schema, "", found)
    # the root's own keywords are checked by the walk; a keyword outside the portable set is reported by path
    for _keyword, path in found:
        out.add(("keyword", name, path))
    for prop, spec in (schema.get("properties") or {}).items():
        branches = spec.get("anyOf")
        if "type" not in spec and not (
            isinstance(branches, list) and branches and all("type" in b for b in branches)
        ):
            out.add(("type", name, prop))
        if not spec.get("description"):
            out.add(("description", name, prop))
    return out


def test_the_lint_saw_every_registered_tool():
    names = [t["name"] for t in TOOLS]
    assert len(names) == len(set(names)) == REGISTERED  # none dropped, none counted twice
    assert (
        REGISTERED == 25
    )  # the steward listing; a new tool is linted once this number moves with it


def test_the_linter_catches_each_kind_of_violation():
    bad = {
        "name": "bad name!",
        "inputSchema": {
            "type": "object",
            "properties": {"a": {"$ref": "#/$defs/x"}, "b": {"oneOf": [{"type": "string"}]}},
        },
    }
    kinds = {v[0] for v in violations(bad)}
    assert kinds == {"name", "keyword", "type", "description"}
    assert {v[0] for v in violations({"name": "x", "inputSchema": {"anyOf": []}})} >= {"root"}


def test_no_new_violation_and_no_stale_allowance():
    seen: set[tuple[str, str, str]] = set()
    for tool in TOOLS:
        seen |= violations(tool)
    undescribed = {(rule, tool, prop) for rule, tool, prop in seen if rule == "description"}
    others = seen - undescribed
    assert others == set(
        ALLOWED
    ), f"new: {sorted(others - set(ALLOWED))}; stale allowance: {sorted(set(ALLOWED) - others)}"
    described = {(tool, prop) for _rule, tool, prop in undescribed}
    assert described == set(
        _UNDESCRIBED
    ), f"new: {sorted(described - _UNDESCRIBED)}; stale allowance: {sorted(_UNDESCRIBED - described)}"
