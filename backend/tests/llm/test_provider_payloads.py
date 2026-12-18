"""Pin the exact requests the app sends to the Anthropic SDK, one per tool and per web-search budget.

A fake ``anthropic`` module stands in for the SDK (no key, no network): it records the keyword arguments given to
``anthropic.Anthropic(...)`` and to ``client.messages.stream(...)``. Each case builds its client through the app's
real factory in ``app.deps`` (so the dials are the seam's own Settings defaults) and sends one call: a forced
``draft_structured`` per tool constant in ``backend/llm``, and a ``research`` pass through each of the two real
call sites that build the web-search tool (the tail-sweep and the blueprint's research step).

The expectations live in ``tests/fixtures/llm/provider_payloads.json``, generated from the code before the
provider layer existed. The comparison is on the serialized text, so a reordered key fails too. A change to that
file is a change to what the app sends to the model API: make it on purpose, never to get this test to pass.
"""

from __future__ import annotations

import json
import sys
import types
from pathlib import Path
from typing import Any

import pytest

from app import deps
from app.llm_routing import seam_client
from domain.settings import get_settings
from llm.blueprint import BLUEPRINT_TOOL, FILING_GROUND_TOOL, draft_blueprint
from llm.chain_decomposition import DECOMPOSE_TOOL, NARRATE_TOOL, research_tail_sweep
from llm.flag_explanation import EXPLAIN_TOOL
from llm.keyword_gen import KEYWORD_TOOL
from llm.prompt_loader import load_prompt
from llm.purity_estimate import PURITY_TOOL

GOLDEN = Path(__file__).resolve().parents[1] / "fixtures" / "llm" / "provider_payloads.json"

_FAKE_KEY = "test-key-not-real"
_NARRATIVE = "Grid-scale storage needs long-duration chemistries."

# Every env name that could move a dial these requests carry; removed so the golden holds the code defaults.
_DIAL_PREFIXES = ("ALPHADECK_LLM_", "ALPHADECK_RESEARCH_", "ALPHADECK_ANTHROPIC_")


class _Block:
    def __init__(self, **kw: Any) -> None:
        self.__dict__.update(kw)


class _Resp:
    def __init__(self, content: list[_Block], stop_reason: str) -> None:
        self.content = content
        self.stop_reason = stop_reason


class _Stream:
    def __init__(self, resp: _Resp) -> None:
        self._resp = resp

    def __enter__(self) -> _Stream:
        return self

    def __exit__(self, *_a: Any) -> bool:
        return False

    def get_final_message(self) -> _Resp:
        return self._resp


def _fake_anthropic_module(log: list[dict[str, Any]]) -> types.ModuleType:
    """A stand-in ``anthropic`` module whose client records each constructor and stream call into ``log``."""

    class _Messages:
        def stream(self, **kw: Any) -> _Stream:
            log[-1]["stream"] = json.loads(json.dumps(kw))
            choice = kw.get("tool_choice") or {}
            if choice.get("type") == "tool":
                content = [
                    _Block(type="tool_use", name=choice["name"], input={"echo": choice["name"]})
                ]
                return _Stream(_Resp(content, "tool_use"))
            content = [
                _Block(type="server_tool_use", name="web_search"),
                _Block(type="text", text="first note"),
                _Block(type="text", text=""),
                _Block(type="text", text="second note"),
            ]
            return _Stream(_Resp(content, "end_turn"))

    class Anthropic:
        def __init__(self, **kw: Any) -> None:
            log.append({"client": json.loads(json.dumps(kw))})
            self.messages = _Messages()

    mod = types.ModuleType("anthropic")
    mod.Anthropic = Anthropic  # type: ignore[attr-defined]
    return mod


def _set_env(monkeypatch: pytest.MonkeyPatch, overrides: dict[str, str]) -> None:
    import os

    for name in [n for n in os.environ if n.upper().startswith(_DIAL_PREFIXES)]:
        monkeypatch.delenv(name, raising=False)
    for name, value in overrides.items():
        monkeypatch.setenv(name, value)
    get_settings.cache_clear()


def _structured(factory: Any, tool: Any) -> Any:
    return factory().draft_structured(system="SYSTEM TEXT", user="USER TEXT", tool=tool)


# (case name, env overrides, the call). Every tool constant in backend/llm, each on the seam that sends it.


def _keyword_client() -> Any:
    """The keyword seam's client (no route serves it; ``llm.qualify`` reaches it)."""
    return seam_client("keyword")


_STRUCTURED_CASES = [
    ("flag/explain", deps.get_llm_client, EXPLAIN_TOOL),
    ("decompose/organize", deps.get_decompose_client, DECOMPOSE_TOOL),
    ("decompose/narrate", deps.get_decompose_client, NARRATE_TOOL),
    ("decompose/blueprint", deps.get_decompose_client, BLUEPRINT_TOOL),
    ("decompose/filing_ground", deps.get_decompose_client, FILING_GROUND_TOOL),
    ("keyword/keywords", _keyword_client, KEYWORD_TOOL),
    ("purity/estimate", deps.get_purity_client, PURITY_TOOL),
]


def _tail_sweep() -> Any:
    out = research_tail_sweep(deps.get_research_client(), _NARRATIVE, ["Acme Storage", ""])
    return {"synthesis": out.synthesis, "status": out.status}


def _blueprint_research() -> Any:
    # decompose_llm=None: the blueprint stops after its research step, which is the request pinned here.
    return draft_blueprint(
        deps.get_research_client(),
        None,
        _NARRATIVE,
        anchor_tickers=["abc"],
        anchor_etfs=["xyz"],
        seed_terms=["flow battery"],
    )


def _collect(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Run every case against the fake SDK and return the recorded requests, in case order."""
    log: list[dict[str, Any]] = []
    monkeypatch.setitem(sys.modules, "anthropic", _fake_anthropic_module(log))
    monkeypatch.setenv("ANTHROPIC_API_KEY", _FAKE_KEY)

    cases: list[tuple[str, dict[str, str], Any]] = [
        (name, {}, lambda f=factory, t=tool: _structured(f, t))
        for name, factory, tool in _STRUCTURED_CASES
    ]
    cases += [
        (
            "flag/explain with a base_url",
            {"ALPHADECK_ANTHROPIC_BASE_URL": "http://llm-proxy.test"},
            lambda: _structured(deps.get_llm_client, EXPLAIN_TOOL),
        ),
        ("research/tail_sweep", {}, _tail_sweep),
        ("research/blueprint", {}, _blueprint_research),
        # The two web-search builders clamp the budget differently: the blueprint caps it at 3 and floors it at 1.
        (
            "research/tail_sweep, 7 searches",
            {"ALPHADECK_LLM_RESEARCH_MAX_SEARCHES": "7"},
            _tail_sweep,
        ),
        (
            "research/blueprint, 7 searches",
            {"ALPHADECK_LLM_RESEARCH_MAX_SEARCHES": "7"},
            _blueprint_research,
        ),
        (
            "research/tail_sweep, 0 searches",
            {"ALPHADECK_LLM_RESEARCH_MAX_SEARCHES": "0"},
            _tail_sweep,
        ),
        (
            "research/blueprint, 0 searches",
            {"ALPHADECK_LLM_RESEARCH_MAX_SEARCHES": "0"},
            _blueprint_research,
        ),
    ]

    tail_prompt = load_prompt("tail_sweep")
    recorded: list[dict[str, Any]] = []
    for name, env, call in cases:
        _set_env(monkeypatch, env)
        before = len(log)
        result = call()
        assert len(log) == before + 1, f"{name}: expected exactly one SDK client and one request"
        entry = log[-1]
        stream = entry["stream"]
        # The tail-sweep's system prompt is a file the prompt PRs edit; pin that it passes through verbatim, and
        # keep its text out of the golden so a prompt edit does not move this test.
        if stream.get("system") == tail_prompt:
            stream["system"] = "<the tail_sweep prompt file, verbatim>"
        if hasattr(result, "model_dump"):
            result = result.model_dump(mode="json")
        recorded.append(
            {"case": name, "client": entry["client"], "stream": stream, "returned": result}
        )
    get_settings.cache_clear()
    return recorded


def _serialize(recorded: list[dict[str, Any]]) -> str:
    return json.dumps(recorded, indent=2, ensure_ascii=False) + "\n"


def test_requests_to_the_anthropic_sdk_match_the_golden(monkeypatch):
    recorded = _collect(monkeypatch)
    assert _serialize(recorded) == GOLDEN.read_text(encoding="utf-8")


def test_the_golden_covers_every_tool_constant():
    """A new tool constant in backend/llm needs its own pinned request here."""
    import llm

    pinned = {
        tool["name"] if isinstance(tool, dict) else tool.name for *_x, tool in _STRUCTURED_CASES
    }
    found: set[str] = set()
    for mod_path in Path(llm.__file__).parent.glob("*.py"):
        mod = __import__(f"llm.{mod_path.stem}", fromlist=["_"])
        for attr, value in vars(mod).items():
            if attr.endswith("_TOOL") and attr.isupper():
                found.add(value["name"] if isinstance(value, dict) else value.name)
    assert found == pinned
