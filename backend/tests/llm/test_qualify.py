"""``python -m llm.qualify`` with a fake provider: each kind of model answer maps to its line and exit code.

The fake is registered in ``PROVIDERS`` for the test only and named by the ``--model`` prefix, so the CLI runs its
real path (the seam's dials, the feature module's own prompt and tool, the recording wrapper). No key, no
network. The inputs below are test inputs for the wiring, not cases of record.
"""

from __future__ import annotations

import json
import logging
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from domain.settings import get_settings
from llm import qualify
from llm.prompt_loader import load_prompt
from llm.providers import PROVIDERS

_log = logging.getLogger("alphadeck.llm")


class _FakeProvider:
    """Answers every forced call with ``_FakeProvider.answer`` (a dict, None, or an exception to raise). With
    ``truncate`` set it logs the providers' own truncation warning first. A research call answers with
    ``research_answer`` (text, None, or an exception to raise)."""

    name = "fake"
    answer: Any = None
    research_answer: Any = None
    truncate = False
    sent: list[dict[str, Any]] = []

    def __init__(self, *, api_key=None, timeout_s, base_url=None, max_retries=None) -> None:
        self.api_key = "fake-key" if api_key is None else api_key
        self.base_url = base_url
        self.timeout_s = timeout_s

    def draft_structured(self, *, system, user, tool, model, max_tokens):
        type(self).sent.append(
            {
                "system": system,
                "user": user,
                "tool": tool.name,
                "model": model,
                "max_tokens": max_tokens,
            }
        )
        if type(self).truncate:
            _log.warning(
                "LLM tool call '%s' hit max_tokens=%d (output truncated — the tool JSON may be empty/partial); "
                "raise the caller's max_tokens dial if this recurs.",
                tool.name,
                max_tokens,
            )
        ans = type(self).answer
        if isinstance(ans, Exception):
            raise ans
        return ans

    def research(self, *, system, user, max_searches, model, max_tokens):
        type(self).sent.append(
            {
                "system": system,
                "user": user,
                "max_searches": max_searches,
                "model": model,
                "max_tokens": max_tokens,
            }
        )
        ans = type(self).research_answer
        if isinstance(ans, Exception):
            raise ans
        return ans


@pytest.fixture(autouse=True)
def _fake(monkeypatch):
    monkeypatch.setitem(PROVIDERS, "fake", _FakeProvider)
    monkeypatch.setattr(_FakeProvider, "answer", None)
    monkeypatch.setattr(_FakeProvider, "research_answer", None)
    monkeypatch.setattr(_FakeProvider, "truncate", False)
    monkeypatch.setattr(_FakeProvider, "sent", [])
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _input(tmp_path: Path, data: Any) -> str:
    p = tmp_path / "input.json"
    p.write_text(json.dumps(data), encoding="utf-8")
    return str(p)


def _main(
    tmp_path, capsys, data, *extra: str, seam="keyword", model="fake:m1"
) -> tuple[int, str, str]:
    code = qualify.main(
        ["--seam", seam, "--model", model, "--input", _input(tmp_path, data), *extra]
    )
    out = capsys.readouterr()
    return code, out.out, out.err


_KW = {"narrative": "A test narrative about grid storage."}


def test_valid_arguments_pass_and_the_real_prompt_and_tool_are_sent(tmp_path, capsys):
    _FakeProvider.answer = {"signal": ["flow battery"], "broad": ["storage"]}
    code, out, _ = _main(tmp_path, capsys, _KW, "--repeat", "2")
    assert code == 0
    assert out.count("tool=thesis_keywords") == 2
    assert "run 1 call 1: provider=fake model=m1" in out
    assert "tool_call=yes valid=yes truncated=no -> OK" in out
    assert "RESULT: PASS" in out
    sent = _FakeProvider.sent
    assert len(sent) == 2
    assert sent[0]["system"] == load_prompt("keyword_gen")  # the feature's own prompt
    assert sent[0]["user"] == "Narrative:\nA test narrative about grid storage."
    assert sent[0]["max_tokens"] == get_settings().llm_keyword_max_tokens  # the seam's own dial


def test_arguments_that_break_the_schema_fail(tmp_path, capsys):
    _FakeProvider.answer = {"signal": "not a list"}  # wrong type, and "broad" missing
    code, out, _ = _main(tmp_path, capsys, _KW)
    assert code == 1
    assert "tool_call=yes valid=no" in out and "-> FAIL" in out
    assert "schema:" in out
    assert "RESULT: FAIL" in out


def test_no_tool_call_fails(tmp_path, capsys):
    _FakeProvider.answer = None
    code, out, _ = _main(tmp_path, capsys, _KW)
    assert code == 1
    assert "tool_call=no valid=n/a truncated=no -> FAIL" in out


def test_a_truncated_call_fails_even_with_valid_arguments(tmp_path, capsys):
    _FakeProvider.answer = {"signal": ["a"], "broad": ["b"]}
    _FakeProvider.truncate = True
    code, out, _ = _main(tmp_path, capsys, _KW)
    assert code == 1
    assert "tool_call=yes valid=yes truncated=yes -> FAIL" in out
    assert "log: LLM tool call 'thesis_keywords' hit max_tokens=" in out


def test_a_provider_error_is_reported_and_fails(tmp_path, capsys):
    _FakeProvider.answer = RuntimeError("HTTP 400 from the endpoint")
    code, out, _ = _main(tmp_path, capsys, _KW)
    assert code == 1
    assert "error: RuntimeError: HTTP 400 from the endpoint" in out


def test_one_bad_run_of_several_fails_the_whole(tmp_path, capsys, monkeypatch):
    answers = iter([{"signal": ["a"], "broad": ["b"]}, None])

    def _draft(self, **kw):
        return next(answers)

    monkeypatch.setattr(_FakeProvider, "draft_structured", _draft)
    code, out, _ = _main(tmp_path, capsys, _KW, "--repeat", "2")
    assert code == 1
    assert "run 1 call 1" in out and "run 2 call 1" in out


def test_a_batched_feature_reports_each_call(tmp_path, capsys):
    _FakeProvider.answer = {"placements": [{"ref": 1, "prose": "Fits the chain."}]}
    items = [{"name": f"Company {i}"} for i in range(16)]  # 16 names = two batches of the narrator
    data = {"call": "narrate", "narrative": "A test narrative.", "items": items}
    code, out, _ = _main(tmp_path, capsys, data, seam="decompose")
    assert code == 0, out
    assert "run 1 call 1" in out and "run 1 call 2" in out and "run 1 call 3" not in out
    assert all(s["tool"] == "narrate_placements" for s in _FakeProvider.sent)


@pytest.mark.parametrize(
    ("args", "data", "msg"),
    [
        (["--seam", "research"], {}, "narrative"),
        (["--seam", "research"], {"narrative": "x", "names": "not a list"}, "names"),
        (["--seam", "nope"], _KW, "unknown seam"),
        (["--seam", "keyword", "--repeat", "0"], _KW, "--repeat"),
        (["--seam", "keyword"], {}, "narrative"),
        (["--seam", "keyword"], ["not", "an", "object"], "one JSON object"),
        (["--seam", "decompose"], {"narrative": "x"}, "'call'"),
        (["--seam", "flag"], {"candidate": {"fact_type": "x"}}, "ExtractedFact"),
    ],
)
def test_usage_errors_exit_2_and_send_nothing(tmp_path, capsys, args, data, msg):
    code = qualify.main([*args, "--model", "fake:m1", "--input", _input(tmp_path, data)])
    err = capsys.readouterr().err
    assert code == 2 and msg in err
    assert _FakeProvider.sent == []


def test_an_input_the_feature_does_not_send_exits_2(tmp_path, capsys):
    # a flag candidate that is not on the FLAG tier: explain_flag never calls the model
    cand = {
        "fact_type": "shares_outstanding",
        "tier": "auto",
        "source": "10-q",
        "source_ref": "https://example.test/f",
        "event_date": "2026-01-02",
    }
    code, _, err = _main(tmp_path, capsys, {"candidate": cand}, seam="flag")
    assert code == 2 and "sent nothing" in err


def test_an_unregistered_provider_prefix_is_a_bare_anthropic_id_and_no_key_exits_2(
    tmp_path, capsys, monkeypatch
):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    code, _, err = _main(tmp_path, capsys, _KW, model="vendor:x")
    assert code == 2 and "no API key for provider 'anthropic'" in err


def test_no_openai_key_exits_2_before_any_call(tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("ALPHADECK_LLM_OPENAI_API_KEY", raising=False)
    code, _, err = _main(tmp_path, capsys, _KW, model="openai:some-model")
    assert code == 2 and "no API key for provider 'openai'" in err


_RESEARCH = {"narrative": "A test narrative about grid storage.", "names": ["Acme", "Beta Corp"]}


def test_research_with_text_passes_and_runs_the_real_tail_sweep(tmp_path, capsys):
    text = "New name: Gamma Inc (GMMA), a supplier."
    _FakeProvider.research_answer = f"  {text}  "
    code, out, _ = _main(tmp_path, capsys, _RESEARCH, "--repeat", "2", seam="research")
    assert code == 0, out
    assert "run 1: provider=fake model=m1" in out and "run 2: provider=fake" in out
    assert f"text=yes length={len(text)} sweep=ran -> OK" in out
    assert "RESULT: PASS" in out
    sent = _FakeProvider.sent
    assert len(sent) == 2
    s = get_settings()
    assert sent[0]["system"] == load_prompt("tail_sweep")  # the feature's own prompt
    assert "Acme, Beta Corp" in sent[0]["user"]
    assert sent[0]["max_searches"] == s.llm_research_max_searches
    assert sent[0]["max_tokens"] == s.llm_research_max_tokens  # the seam's own dial


@pytest.mark.parametrize("answer", [None, "   "], ids=["none", "blank"])
def test_research_with_no_text_fails(tmp_path, capsys, answer):
    _FakeProvider.research_answer = answer
    code, out, _ = _main(tmp_path, capsys, _RESEARCH, seam="research")
    assert code == 1
    assert "text=no length=0 sweep=ran -> FAIL" in out and "RESULT: FAIL" in out


def test_a_research_error_is_reported_and_fails(tmp_path, capsys):
    _FakeProvider.research_answer = RuntimeError("HTTP 400 from the endpoint")
    code, out, _ = _main(tmp_path, capsys, _RESEARCH, seam="research")
    assert code == 1
    assert "sweep=failed -> FAIL" in out
    assert "error: RuntimeError: HTTP 400 from the endpoint" in out


def test_research_names_are_optional(tmp_path, capsys):
    _FakeProvider.research_answer = "text"
    code, out, _ = _main(tmp_path, capsys, {"narrative": "A narrative."}, seam="research")
    assert code == 0, out
    assert "(none yet)" in _FakeProvider.sent[0]["user"]


def test_no_openai_responses_key_exits_2_and_names_the_variable(tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("ALPHADECK_LLM_OPENAI_API_KEY", raising=False)
    code, _, err = _main(
        tmp_path, capsys, _RESEARCH, seam="research", model="openai-responses:some-model"
    )
    assert code == 2
    assert "no API key for provider 'openai-responses' (ALPHADECK_LLM_OPENAI_API_KEY)" in err


def test_the_minimal_validator_checks_required_keys_and_top_level_types():
    schema = {
        "type": "object",
        "properties": {"a": {"type": "array"}, "b": {"type": "integer"}, "c": {"type": "boolean"}},
        "required": ["a", "b"],
    }
    assert qualify._minimal_errors(schema, {"a": [], "b": 1}) == []
    errs = qualify._minimal_errors(schema, {"a": "x", "c": 1})
    assert "<root>: missing required 'b'" in errs and "a: not of type 'array'" in errs
    assert "c: not of type 'boolean'" in errs
    assert qualify._minimal_errors(schema, {"a": [], "b": True}) == ["b: not of type 'integer'"]


def test_help_names_every_seam_shape_and_the_cost():
    out = subprocess.run(
        [sys.executable, "-m", "llm.qualify", "--help"],
        capture_output=True,
        text=True,
        cwd=Path(__file__).resolve().parents[2],
        check=True,
    ).stdout
    for seam in qualify.QUALIFIABLE:
        assert seam in out
    assert '"names"' in out and "paid" in out


def test_importing_the_cli_opens_no_database_module():
    # the CLI and every feature module it can call (they are imported lazily, per seam)
    code = (
        "import sys, llm.qualify, llm.keyword_gen, llm.tier_recommendation, llm.flag_explanation, "
        "llm.purity_estimate, llm.chain_decomposition, llm.blueprint, domain.extraction; "
        "print(sorted(m for m in sys.modules if m.split('.')[0] in ('db', 'sqlalchemy', 'psycopg')))"
    )
    out = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        cwd=Path(__file__).resolve().parents[2],
        check=True,
    ).stdout.strip()
    assert out == "[]"
