"""The run-of-record writer (``workbench/draft_run_log``) — pure unit, no DB, no HTTP: the artifact lands at
the documented path, carries the run's inputs (thesis / term set as used / dials) plus the draft (round-trip
via ``model_dump(mode="json")``), and FAILS OPEN on any fault (the guardrail: a file write must never cost the
draft). The end-to-end proof that a real completed JOB writes it — and that its ``draft`` key round-trips the
actual ``ChainDraftOut`` wire shape — lives with the endpoint tests (``tests/app/test_workbench_api.py``).
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid

from pydantic import BaseModel

from domain.enums import Authorship, TermTier
from domain.settings import get_settings
from domain.thesis import TermSetEntry, Thesis
from llm import prompt_loader, provenance
from llm.prompt_loader import load_prompt
from workbench.draft_run_log import write_build_discovery_run_log, write_draft_run_log


class _Draft(BaseModel):
    """A stand-in with the pydantic dump/validate contract — the writer duck-types ``model_dump`` and never
    imports the app wire schema (the layering stays one-way)."""

    thesis_id: uuid.UUID
    placements: list[str] = []


def _thesis() -> Thesis:
    return Thesis(
        id=uuid.uuid4(),
        name="psilocybin",
        narrative="psychedelic medicine is re-rating",
        term_set=[
            TermSetEntry(
                term="psilocybin", tier=TermTier.SIGNAL, authored_by=Authorship.OPERATOR_SET
            ),
            TermSetEntry(term="mental health", tier=TermTier.BROAD, source="keyword_gen"),
        ],
    )


def test_writes_one_json_under_the_thesis_dir(tmp_path):
    t = _thesis()
    path = write_draft_run_log(t, _Draft(thesis_id=t.id), "job1", base_dir=tmp_path)
    assert path is not None and path.parent == tmp_path / str(t.id)
    # <utc-timestamp>-<job_id>.json, colon-free (the filename must be legal on Windows)
    assert re.fullmatch(r"\d{8}T\d{6}Z-job1\.json", path.name)
    assert [p.name for p in (tmp_path / str(t.id)).iterdir()] == [path.name]  # one run, one file


def test_payload_carries_the_inputs_and_round_trips_the_draft(tmp_path):
    t = _thesis()
    draft = _Draft(thesis_id=t.id, placements=["Compass Pathways"])
    path = write_draft_run_log(t, draft, "job2", base_dir=tmp_path)
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["job_id"] == "job2"
    assert payload["thesis"] == {
        "id": str(t.id),
        "name": "psilocybin",
        "narrative": "psychedelic medicine is re-rating",
    }
    # the term set AS USED — term/tier/authorship (+ source provenance), the exact entries discovery read
    assert [(e["term"], e["tier"], e["authored_by"]) for e in payload["term_set"]] == [
        ("psilocybin", "signal", "operator_set"),
        ("mental health", "broad", "system_drafted"),
    ]
    s = get_settings()  # the dials in effect — what makes one run's universe differ from another's
    dials = dict(payload["dials"])
    dials.pop("llm")  # the additive provenance block has its own tests below
    assert dials == {
        "discovery_hit_cap": s.discovery_hit_cap,  # the SIGNAL (deep) cap
        "discovery_broad_hit_cap": s.discovery_broad_hit_cap,  # the BROAD (shallow) cap
        "research_model": s.llm_research_model,
        "decompose_model": s.llm_decompose_model,
    }
    assert _Draft.model_validate(payload["draft"]) == draft  # the draft round-trips its dump


def test_fail_open_on_an_unwritable_home(tmp_path, caplog):
    """The guardrail, unit-enforced: an I/O fault (here: the base dir is a FILE, so mkdir raises) is a logged
    ``None`` — the writer NEVER raises out to the job layer."""
    blocker = tmp_path / "blocker"
    blocker.write_text("not a directory", encoding="utf-8")
    t = _thesis()
    with caplog.at_level("ERROR", logger="alphadeck.workbench"):
        assert write_draft_run_log(t, _Draft(thesis_id=t.id), "job3", base_dir=blocker) is None
    assert (
        "fail-open" in caplog.text
    )  # logged, per the guardrail — silent swallowing is not fail-open


def test_fail_open_on_an_undumpable_draft(tmp_path):
    t = _thesis()
    assert write_draft_run_log(t, object(), "job4", base_dir=tmp_path) is None  # no raise
    assert not (tmp_path / str(t.id)).exists() or not list((tmp_path / str(t.id)).iterdir())


def test_an_empty_term_set_still_records_honestly(tmp_path):
    """A done-but-empty draft (fail-open seams) is still a completed run — the record shows exactly what the
    run had (no terms), it doesn't skip. The artifact is the honesty log, not a success trophy."""
    t = Thesis(id=uuid.uuid4(), name="bare", narrative="n", term_set=[])
    path = write_draft_run_log(t, _Draft(thesis_id=t.id), "job5", base_dir=tmp_path)
    assert path is not None
    assert json.loads(path.read_text(encoding="utf-8"))["term_set"] == []


def test_scope_rides_the_dials_only_for_the_non_default_lane(tmp_path):
    """``scope="seeds_only"`` lands in the dials block (the run's mode readable at a glance); the default
    (full) keeps the artifact's historical dials shape byte-for-byte — absent == full, exactly like every
    artifact written before scope existed (the exact-equality dials asserts above stay the pin)."""
    t = _thesis()
    seeded = write_draft_run_log(
        t, _Draft(thesis_id=t.id), "job6", base_dir=tmp_path, scope="seeds_only"
    )
    assert json.loads(seeded.read_text(encoding="utf-8"))["dials"]["scope"] == "seeds_only"
    full = write_draft_run_log(t, _Draft(thesis_id=t.id), "job7", base_dir=tmp_path)
    assert "scope" not in json.loads(full.read_text(encoding="utf-8"))["dials"]


class _Client:
    """A client double carrying the attributes ``LLMClient`` exposes."""

    def __init__(self, provider, model):
        self.provider = provider
        self.model = model


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _llm(path):
    return json.loads(path.read_text(encoding="utf-8"))["dials"]["llm"]


def test_llm_provenance_records_the_clients_provider_model_and_prompt_hashes(tmp_path):
    t = _thesis()
    path = write_draft_run_log(
        t,
        _Draft(thesis_id=t.id),
        "p1",
        base_dir=tmp_path,
        research_llm=_Client("openai", "gpt-research"),
        decompose_llm=_Client("anthropic", "claude-decompose"),
    )
    llm = _llm(path)
    assert llm == {
        "decompose": {
            "provider": "anthropic",
            "model": "claude-decompose",
            "prompts": {
                "chain_decompose": _sha(load_prompt("chain_decompose")),
                "chain_narrate": _sha(load_prompt("chain_narrate")),
            },
        },
        "research": {
            "provider": "openai",
            "model": "gpt-research",
            "prompts": {"tail_sweep": _sha(load_prompt("tail_sweep"))},
        },
    }
    # the raw setting keys are untouched
    s = get_settings()
    dials = json.loads(path.read_text(encoding="utf-8"))["dials"]
    assert dials["research_model"] == s.llm_research_model
    assert dials["decompose_model"] == s.llm_decompose_model


def test_llm_provenance_is_none_where_a_fake_lacks_the_attributes(tmp_path):
    t = _thesis()
    path = write_draft_run_log(
        t,
        _Draft(thesis_id=t.id),
        "p2",
        base_dir=tmp_path,
        research_llm=object(),
        decompose_llm=object(),
    )
    llm = _llm(path)
    for seam in ("research", "decompose"):
        assert llm[seam]["provider"] is None and llm[seam]["model"] is None


def test_llm_provenance_without_clients_resolves_from_the_setting(tmp_path, monkeypatch):
    monkeypatch.setenv("ALPHADECK_LLM_RESEARCH_MODEL", "openai:gpt-test")
    get_settings.cache_clear()
    try:
        t = _thesis()
        path = write_draft_run_log(t, _Draft(thesis_id=t.id), "p3", base_dir=tmp_path)
        llm = _llm(path)
        assert (llm["research"]["provider"], llm["research"]["model"]) == ("openai", "gpt-test")
        assert llm["decompose"]["provider"] == "anthropic"
        assert llm["decompose"]["model"] == get_settings().llm_decompose_model
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()


def test_seeds_only_run_records_no_research_seam(tmp_path):
    t = _thesis()
    path = write_draft_run_log(
        t, _Draft(thesis_id=t.id), "p4", base_dir=tmp_path, scope="seeds_only"
    )
    assert set(_llm(path)) == {"decompose"}


def test_prompt_hash_follows_the_prompt_text(tmp_path, monkeypatch):
    t = _thesis()
    before = _llm(write_draft_run_log(t, _Draft(thesis_id=t.id), "p5", base_dir=tmp_path))
    monkeypatch.setitem(prompt_loader._cache, "tail_sweep", "a different prompt")
    after = _llm(write_draft_run_log(t, _Draft(thesis_id=t.id), "p6", base_dir=tmp_path))
    assert after["research"]["prompts"]["tail_sweep"] == _sha("a different prompt")
    assert after["research"]["prompts"]["tail_sweep"] != before["research"]["prompts"]["tail_sweep"]
    assert after["decompose"] == before["decompose"]  # only the changed prompt moved


def test_a_provenance_failure_warns_and_never_fails_the_run(tmp_path, monkeypatch, caplog):
    def _boom(name):
        raise RuntimeError("no prompt")

    monkeypatch.setattr(provenance, "load_prompt", _boom)
    t = _thesis()
    with caplog.at_level("WARNING", logger="alphadeck.llm"):
        path = write_draft_run_log(t, _Draft(thesis_id=t.id), "p7", base_dir=tmp_path)
    assert path is not None  # the run log still lands
    dials = json.loads(path.read_text(encoding="utf-8"))["dials"]
    assert "llm" not in dials and "research_model" in dials
    assert "provenance" in caplog.text


def test_build_discovery_run_log_records_provenance(tmp_path):
    t = _thesis()
    kwargs = dict(
        job_id="d1",
        terms=t.term_set,
        candidates=[],
        report={},
        base_dir=tmp_path,
        research_llm=_Client("openai", "gpt-research"),
        decompose_llm=_Client("anthropic", "claude-decompose"),
    )
    llm = _llm(write_build_discovery_run_log(t, **kwargs))
    assert llm["decompose"]["prompts"] == {"filing_ground": _sha(load_prompt("filing_ground"))}
    assert llm["research"]["prompts"] == {"tail_sweep": _sha(load_prompt("tail_sweep"))}
    no_sweep = _llm(write_build_discovery_run_log(t, **{**kwargs, "include_tail_sweep": False}))
    assert set(no_sweep) == {"decompose"}
