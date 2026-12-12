"""The seam table and the provider registry: which dials each seam reads, and how a model setting names its
provider. No key, no network (the SDK is never imported here)."""

from __future__ import annotations

import pytest

from app import deps
from domain.settings import get_settings
from llm import LLMClient, LLMConfigError, LLMUnavailable
from llm.providers import PROVIDERS, split_model_setting
from llm.seams import SEAMS, client_for


@pytest.fixture(autouse=True)
def _fresh_settings():
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_the_registered_providers():
    assert set(PROVIDERS) == {"anthropic", "openai", "openai-responses"}
    # split_model_setting splits at the first colon, so no registered name may hold one
    assert not [n for n in PROVIDERS if ":" in n]


@pytest.mark.parametrize(
    ("setting", "expected"),
    [
        ("claude-haiku-4-5-20251001", (None, "claude-haiku-4-5-20251001")),
        ("anthropic:claude-sonnet-4-6", ("anthropic", "claude-sonnet-4-6")),
        # only the FIRST colon splits, and only after a registered name
        ("anthropic:vendor:model", ("anthropic", "vendor:model")),
        ("openai:gpt-x", ("openai", "gpt-x")),
        # a hyphenated registered name splits the same way, and is not read as "openai" plus a suffix
        ("openai-responses:gpt-x", ("openai-responses", "gpt-x")),
        ("openai-responses:vendor:model", ("openai-responses", "vendor:model")),
        ("openai-other:gpt-x", (None, "openai-other:gpt-x")),
        # a prefix nothing registered is part of the model id (model ids can contain colons)
        ("vendor:gpt-x", (None, "vendor:gpt-x")),
        ("ft:base:org:suffix", (None, "ft:base:org:suffix")),
        ("", (None, "")),
    ],
)
def test_split_model_setting(setting, expected):
    assert split_model_setting(setting) == expected


def test_a_prefixed_model_setting_picks_the_provider_and_strips_the_prefix():
    c = LLMClient(model="anthropic:claude-test")
    assert (c.provider, c.model) == ("anthropic", "claude-test")


def test_a_bare_model_means_anthropic():
    c = LLMClient(model="claude-test")
    assert (c.provider, c.model) == ("anthropic", "claude-test")


def test_an_unregistered_explicit_provider_is_a_loud_configuration_error():
    # NOT LLMUnavailable: the seams catch that one and fail open, which would hide a deploy bug
    with pytest.raises(LLMConfigError, match="unknown LLM provider 'nope'"):
        LLMClient(provider="nope")
    with pytest.raises(LLMConfigError):
        LLMClient(provider="")
    assert not issubclass(LLMConfigError, LLMUnavailable)


def test_an_explicit_provider_that_contradicts_the_model_prefix_is_an_error(monkeypatch):
    monkeypatch.setitem(PROVIDERS, "other", PROVIDERS["anthropic"])
    with pytest.raises(LLMConfigError, match="contradicts"):
        LLMClient(provider="other", model="anthropic:claude-test")
    c = LLMClient(provider="anthropic", model="anthropic:claude-test")
    assert (c.provider, c.model) == ("anthropic", "claude-test")


def test_a_prefixed_env_model_reaches_the_seam_client(monkeypatch):
    monkeypatch.setenv("ALPHADECK_LLM_DECOMPOSE_MODEL", "anthropic:claude-test-decompose")
    get_settings.cache_clear()
    c = client_for("decompose")
    assert (c.provider, c.model) == ("anthropic", "claude-test-decompose")


def test_an_openai_prefixed_env_model_reaches_the_seam_client(monkeypatch):
    monkeypatch.setenv("ALPHADECK_LLM_KEYWORD_MODEL", "openai:some-model")
    get_settings.cache_clear()
    c = client_for("keyword")
    assert (c.provider, c.model) == ("openai", "some-model")
    # the seam's other dials are unchanged by the provider switch
    s = get_settings()
    assert (c.max_tokens, c.timeout_s) == (s.llm_keyword_max_tokens, s.llm_keyword_timeout_s)


def test_an_openai_responses_prefixed_env_model_reaches_the_seam_client(monkeypatch):
    monkeypatch.setenv("ALPHADECK_LLM_RESEARCH_MODEL", "openai-responses:some-model")
    get_settings.cache_clear()
    c = client_for("research")
    assert (c.provider, c.model) == ("openai-responses", "some-model")
    s = get_settings()
    assert (c.max_tokens, c.timeout_s, c.max_retries) == (
        s.llm_research_max_tokens,
        s.llm_research_timeout_s,
        0,
    )


def test_an_unknown_seam_is_a_configuration_error():
    with pytest.raises(LLMConfigError, match="unknown LLM seam"):
        client_for("nope")


def test_every_seam_reads_its_own_settings_fields():
    s = get_settings()
    for name, seam in SEAMS.items():
        c = client_for(name)
        assert c.allow_live is True, name
        assert c.model == getattr(s, seam.model), name
        assert c.max_tokens == getattr(s, seam.max_tokens), name
        assert c.timeout_s == getattr(s, seam.timeout_s), name
        assert c.max_retries == seam.max_retries, name
    assert SEAMS["research"].max_retries == 0  # the web-search one-shot never auto-repeats


@pytest.mark.parametrize(
    ("factory", "seam"),
    [
        (deps.get_llm_client, "flag"),
        (deps.get_decompose_client, "decompose"),
        (deps.get_research_client, "research"),
        (deps.get_keyword_client, "keyword"),
        (deps.get_tier_rec_client, "tier_rec"),
        (deps.get_purity_client, "purity"),
    ],
)
def test_each_deps_factory_is_its_seam(factory, seam):
    got, want = factory(), client_for(seam)
    dials = (
        "allow_live",
        "provider",
        "model",
        "max_tokens",
        "timeout_s",
        "max_retries",
        "base_url",
    )
    assert {d: getattr(got, d) for d in dials} == {d: getattr(want, d) for d in dials}
