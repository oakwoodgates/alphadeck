"""A model call that fails reaches the steward's issue log (``llm/issues.py`` -> ``db.ops_issue``), from every
fail-open handler in the feature modules, with the handler's own result unchanged.

``LLMUnavailable`` (no key, live calls off) is never an issue; ``LLMTruncated`` is ``model_call_truncated``; any
other exception is ``model_call_failed`` with its CLASS name, never its text. Fake clients only: no key, no
network. The autouse ``ops_issue_sink`` fixture records every report in memory.
"""

from __future__ import annotations

from datetime import date
from typing import Any

import pytest

from db import ops_issue
from domain.extraction import ExtractedFact, LocatedPassage, Tier
from llm import issues
from llm.blueprint import GroundingInput, draft_blueprint, ground_candidates
from llm.chain_decomposition import (
    DECOMPOSE_TRUNCATED,
    decompose_narrative,
    narrate_placements,
    research_tail_sweep,
)
from llm.flag_explanation import explain_flag
from llm.keyword_gen import generate_keywords
from llm.providers.base import LLMTruncated, LLMUnavailable
from llm.purity_estimate import propose_purity
from llm.seams import SEAMS
from llm.tier_recommendation import recommend_tiers


class _SecretBearingError(RuntimeError):
    """Like an SDK error whose text echoes the request: the report must carry only the class name."""

    def __init__(self) -> None:
        super().__init__(
            "Error code: 400 - {'echo': 'a private thesis', 'url': 'https://x.invalid/k'}"
        )


class _Raises:
    """A client whose every call raises ``exc``."""

    def __init__(self, exc: BaseException) -> None:
        self.exc = exc

    def draft_structured(self, *, system: str, user: str, tool: Any) -> Any:
        raise self.exc

    def research(self, *, system: str, user: str, max_searches: int) -> Any:
        raise self.exc


def _flag_fact() -> ExtractedFact:
    return ExtractedFact(
        fact_type="cash_burn",
        tier=Tier.FLAG,
        source="10-q-cashflow",
        source_ref="https://sec.example.invalid/q#p1",
        event_date=date(2026, 3, 31),
        cash_usd=100_000_000.0,
        quarterly_burn_usd=10_000_000.0,
        flags=["possible-one-time"],
        located_passages=[
            LocatedPassage(
                kind="cash-flow-line",
                source_ref="https://sec.example.invalid/q#p1",
                anchor="1,000",
                excerpt="A milestone payment of 1,000 is included in operating cash use.",
            )
        ],
    )


class _PurityCandidate:
    """What ``propose_purity`` reads: a revenue-mix candidate with one located passage."""

    fact_type = "revenue_mix"
    located_passages = [
        LocatedPassage(
            kind="segment-footnote",
            source_ref="https://sec.example.invalid/k#s1",
            anchor="Segment A",
            excerpt="Segment A revenue was 40 of total revenue of 100.",
        )
    ]


# Every fail-open handler: (seam, call, the handler's fallback when the call raised a plain error).
_SITES: list[tuple[str, str, Any, Any]] = [
    ("keyword", "keyword", lambda c: generate_keywords(c, "a narrative"), None),
    ("tier_rec", "tier_rec", lambda c: recommend_tiers(c, "a narrative", ["alpha widget"]), []),
    ("flag", "flag", lambda c: explain_flag(c, _flag_fact()), ("", False)),
    ("purity", "purity", lambda c: propose_purity(c, "a narrative", _PurityCandidate()), None),
    ("decompose", "decompose", lambda c: decompose_narrative(c, "a narrative"), None),
    (
        "narrate",
        "decompose",
        lambda c: narrate_placements(c, "a narrative", [{"name": "Example Co"}]),
        {},
    ),
    (
        "ground",
        "decompose",
        lambda c: ground_candidates(
            c, "a narrative", [GroundingInput(key="k1", name="Example Co")]
        ),
        {},
    ),
    (
        "blueprint_draft",
        "decompose",
        lambda c: draft_blueprint(None, c, "a narrative", web_search=False),
        None,
    ),
]


@pytest.mark.parametrize("site, seam, call, fallback", _SITES, ids=[s[0] for s in _SITES])
def test_a_failed_call_is_one_model_call_failed_report_and_the_fallback_is_unchanged(
    ops_issue_sink, site, seam, call, fallback
):
    assert call(_Raises(_SecretBearingError())) == fallback
    (rep,) = ops_issue_sink.reports
    assert (rep.kind, rep.subject, rep.message) == (
        "model_call_failed",
        seam,
        "_SecretBearingError",
    )
    assert rep.user_id is None and rep.security_id is None
    assert seam in SEAMS


@pytest.mark.parametrize("site, seam, call, fallback", _SITES, ids=[s[0] for s in _SITES])
def test_no_key_is_never_an_issue(ops_issue_sink, site, seam, call, fallback):
    call(_Raises(LLMUnavailable("no key")))
    assert ops_issue_sink.reports == []


@pytest.mark.parametrize("site, seam, call, fallback", _SITES, ids=[s[0] for s in _SITES])
def test_a_cut_off_reply_is_one_model_call_truncated_report(
    ops_issue_sink, site, seam, call, fallback
):
    call(_Raises(LLMTruncated("cut", partial=None)))
    (rep,) = ops_issue_sink.reports
    assert (rep.kind, rep.subject, rep.message) == ("model_call_truncated", seam, "LLMTruncated")


@pytest.mark.parametrize("site, seam, call, fallback", _SITES, ids=[s[0] for s in _SITES])
def test_a_sink_that_raises_never_changes_the_handlers_result(site, seam, call, fallback):
    class _Boom:
        def submit(self, rep):
            raise RuntimeError("sink down")

        def submit_now(self, rep):
            raise RuntimeError("sink down")

        def flush(self, timeout_s):
            return False

    previous = ops_issue.set_sink(_Boom())
    try:
        assert call(_Raises(_SecretBearingError())) == fallback
    finally:
        ops_issue.set_sink(previous)


def test_the_research_handlers_report_on_the_research_seam(ops_issue_sink):
    """The tail-sweep and the blueprint's web-search pass call the research seam."""
    ts = research_tail_sweep(_Raises(_SecretBearingError()), "a narrative", [])
    assert ts.status == "failed" and ts.synthesis is None
    ts = research_tail_sweep(_Raises(LLMTruncated("cut", partial="- Example Co (EXCO)")), "n", [])
    assert ts.status == "truncated"
    ts = research_tail_sweep(_Raises(LLMUnavailable("off")), "a narrative", [])
    assert ts.status == "skipped"
    assert [(r.kind, r.subject, r.message) for r in ops_issue_sink.reports] == [
        ("model_call_failed", "research", "_SecretBearingError"),
        ("model_call_truncated", "research", "LLMTruncated"),
    ]


def test_the_blueprint_reports_its_research_pass_and_its_draft_separately(ops_issue_sink):
    bp = draft_blueprint(_Raises(_SecretBearingError()), _Raises(_SecretBearingError()), "n")
    assert bp is None
    assert [(r.kind, r.subject) for r in ops_issue_sink.reports] == [
        ("model_call_failed", "research"),
        ("model_call_failed", "decompose"),
    ]


def test_a_cut_off_decompose_still_keeps_its_partial_marked(ops_issue_sink):
    out = decompose_narrative(_Raises(LLMTruncated("cut", partial={"segments": []})), "n")
    assert out == {"segments": [], DECOMPOSE_TRUNCATED: True}
    assert [r.kind for r in ops_issue_sink.reports] == ["model_call_truncated"]


def test_issue_kind_is_the_one_rule():
    assert issues.issue_kind(LLMUnavailable("off")) is None
    assert issues.issue_kind(LLMTruncated("cut")) == "model_call_truncated"
    assert issues.issue_kind(TimeoutError()) == "model_call_failed"


def test_suppressed_reports_nothing_and_restores(ops_issue_sink):
    with issues.suppressed():
        generate_keywords(_Raises(_SecretBearingError()), "a narrative")
    assert ops_issue_sink.reports == []
    generate_keywords(_Raises(_SecretBearingError()), "a narrative")
    assert len(ops_issue_sink.reports) == 1


def test_every_seam_name_the_handlers_use_is_one_the_issue_log_accepts():
    used = {seam for _site, seam, _call, _fb in _SITES} | {"research"}
    assert used <= set(SEAMS) == set(ops_issue.MODEL_SEAMS)
