"""Every caller of ``draft_structured`` and ``research`` decides what a CUT-OFF reply means (#9).

A provider raises ``LLMTruncated`` (carrying the partial) when the reply hit the token limit or was paused. Each
caller catches it before its broad fail-open ``except`` and either keeps the partial MARKED, or treats it as a
failure; none reads a partial as whole. Fake clients only: no key, no network.
"""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest

from llm.blueprint import GroundingInput, draft_blueprint, ground_candidates
from llm.chain_decomposition import (
    DECOMPOSE_TRUNCATED,
    decompose_narrative,
    narrate_placements,
    research_tail_sweep,
)
from llm.keyword_gen import generate_keywords
from llm.providers.base import LLMTruncated
from llm.purity_estimate import propose_purity
from workbench import research_runner


class _Cut:
    """A client whose every call is cut off, with the given partials."""

    def __init__(self, *, partial: Any = None, research_partial: Any = None) -> None:
        self.partial = partial
        self.research_partial = research_partial
        self.calls = 0

    def draft_structured(self, *, system: str, user: str, tool: Any) -> Any:
        self.calls += 1
        raise LLMTruncated("cut", partial=self.partial)

    def research(self, *, system: str, user: str, max_searches: int) -> Any:
        raise LLMTruncated("cut", partial=self.research_partial)


def test_keyword_gen_treats_a_cut_off_list_as_a_failure():
    """A cut-off keyword list is not the model's list: None, so a re-roll keeps the stored drafted terms."""
    assert generate_keywords(_Cut(partial={"signal": ["alpha widget"]}), "a narrative") is None


def test_decompose_keeps_the_partial_and_marks_it():
    partial = {"segments": [{"label": "Link A", "placements": []}]}
    out = decompose_narrative(_Cut(partial=partial), "a narrative")
    assert out is not None and out["segments"] == partial["segments"]
    assert out[DECOMPOSE_TRUNCATED] is True


def test_decompose_with_no_partial_is_still_marked():
    out = decompose_narrative(_Cut(partial=None), "a narrative")
    assert out == {DECOMPOSE_TRUNCATED: True}


def test_a_cut_off_narrate_batch_is_a_failed_batch():
    """Its names keep empty prose (the M-of-N fill shows it); a partial batch is never half-applied."""
    out = narrate_placements(
        _Cut(partial={"placements": [{"ref": 1, "prose": "half"}]}),
        "a narrative",
        [{"name": "Acme Bio", "ticker": "ACMB"}],
    )
    assert out == {}


def test_a_cut_off_tail_sweep_keeps_its_text_as_truncated():
    ts = research_tail_sweep(_Cut(research_partial="- Acme Bio (ACMB) — x"), "a narrative", [])
    assert ts.status == "truncated" and ts.synthesis == "- Acme Bio (ACMB) — x"


def test_a_cut_off_tail_sweep_with_no_text_is_still_truncated():
    ts = research_tail_sweep(_Cut(research_partial=None), "a narrative", [])
    assert ts.status == "truncated" and ts.synthesis is None


def test_a_cut_off_grounding_batch_leaves_its_rows_unscreened():
    items = [GroundingInput(key="k1", name="Acme Bio")]
    partial = {"candidates": [{"ref": 1, "fit_summary": "half", "off_thesis": False}]}
    assert ground_candidates(_Cut(partial=partial), "a narrative", items) == {}


class _BlueprintClient:
    def __init__(self, *, raises: LLMTruncated | None = None, returns: Any = None) -> None:
        self.raises = raises
        self.returns = returns

    def draft_structured(self, *, system: str, user: str, tool: Any) -> Any:
        if self.raises is not None:
            raise self.raises
        return self.returns

    def research(self, *, system: str, user: str, max_searches: int) -> Any:
        raise LLMTruncated("cut", partial="partial web notes")


_PARTIAL_BLUEPRINT = {
    "links": [
        {
            "label": "Link A",
            "descriptor": "d",
            "role": "direct",
            "why_capital_rotates": "w",
            "suggested_terms": [{"term": "alpha widget", "recommended_tier": "broad"}],
        }
    ],
    "umbrella_terms": [{"term": "beta gizmo", "recommended_tier": "broad"}],
}


def test_a_cut_off_blueprint_keeps_the_partial_and_marks_it():
    llm = _BlueprintClient(raises=LLMTruncated("cut", partial=_PARTIAL_BLUEPRINT))
    bp = draft_blueprint(llm, llm, "a narrative")
    assert bp is not None and bp.truncated is True
    assert [link.label for link in bp.links] == ["Link A"]
    assert bp.web_research_status == "truncated"  # the research pass was cut off too


def test_a_cut_off_blueprint_with_nothing_usable_still_says_it_was_cut_off():
    """Not "web research skipped (fallback mode)": the proposal comes back empty, marked truncated."""
    for partial in (None, {}, {"links": []}):
        llm = _BlueprintClient(raises=LLMTruncated("cut", partial=partial))
        bp = draft_blueprint(llm, llm, "a narrative")
        assert bp is not None and bp.truncated is True and bp.links == []
        assert bp.web_research_status == "truncated"


def test_a_cut_off_blueprint_reaches_the_wizard_payload_marked(monkeypatch):
    from workbench import blueprint as wb_blueprint

    monkeypatch.setattr(wb_blueprint, "_load_anchor_item1_texts", lambda *a, **kw: [])
    llm = _BlueprintClient(raises=LLMTruncated("cut", partial=None))
    out = wb_blueprint.build_thesis_blueprint(None, llm, llm, None, narrative="A narrative")
    assert out.truncated is True and out.llm_available is True
    assert out.web_research_status == "truncated"


def test_a_whole_blueprint_is_not_marked():
    llm = _BlueprintClient(returns=_PARTIAL_BLUEPRINT)
    bp = draft_blueprint(None, llm, "a narrative", web_search=False)
    assert bp is not None and bp.truncated is False


def test_a_cut_off_purity_proposal_is_no_proposal():
    class _Cand:
        fact_type = "revenue_mix"
        located_passages = ["Segment revenue text."]

    assert propose_purity(_Cut(partial={"grounded": True, "pct": 50.0}), "n", _Cand()) is None


@pytest.fixture
def _clean_runner():
    research_runner.reset_state()
    yield
    research_runner.reset_state()


def test_run_research_never_caches_a_refused_result(_clean_runner):
    tid = uuid4()
    calls = []

    def run():
        calls.append(1)
        return "partial text"

    out = research_runner.run_research(tid, "n", ttl_s=600, run=run, should_cache=lambda: False)
    assert out == "partial text"
    research_runner.run_research(tid, "n", ttl_s=600, run=run, should_cache=lambda: False)
    assert len(calls) == 2  # not served from the cache


def test_run_research_caches_a_whole_result(_clean_runner):
    tid = uuid4()
    calls = []

    def run():
        calls.append(1)
        return "whole text"

    research_runner.run_research(tid, "n", ttl_s=600, run=run, should_cache=lambda: True)
    assert research_runner.run_research(tid, "n", ttl_s=600, run=run) == "whole text"
    assert len(calls) == 1


class _BodyError(RuntimeError):
    """Like an SDK status error: the message carries the response body."""

    status_code = 400

    def __init__(self) -> None:
        super().__init__("Error code: 400 - {'echo': 'a private thesis', 'key': 'sk-abc123'}")


class _Fails:
    def draft_structured(self, *, system: str, user: str, tool: Any) -> Any:
        raise _BodyError()

    def research(self, *, system: str, user: str, max_searches: int) -> Any:
        raise _BodyError()


def test_feature_logs_name_the_error_class_and_status_never_the_body(caplog):
    import logging

    with caplog.at_level(logging.WARNING, logger="alphadeck.llm"):
        decompose_narrative(_Fails(), "a narrative")
        narrate_placements(_Fails(), "a narrative", [{"name": "Acme Bio"}])
        ground_candidates(_Fails(), "a narrative", [GroundingInput(key="k1", name="Acme Bio")])
        draft_blueprint(_Fails(), _Fails(), "a narrative")
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert (
        text.count("_BodyError HTTP 400") >= 5
    )  # decompose, narrate, ground, web search, blueprint
    assert "private thesis" not in text and "sk-abc" not in text
