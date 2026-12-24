"""The model-routing resolver (``app/llm_routing.py``): every seam client is built on the steward's route in force,
else exactly on the env dials. No key, no network, no model call. DB-backed: a route is a committed row, read on the
resolver's own short connection as in production.
"""

from __future__ import annotations

import logging
from uuid import uuid4

import pytest

from app import deps, llm_routing
from domain.settings import get_settings
from llm.provenance import seam_provenance
from llm.providers import PROVIDERS
from llm.providers.base import LLMConfigError
from llm.seams import SEAMS, client_for

STEWARD = uuid4()
DIALS = (
    "allow_live",
    "provider",
    "model",
    "max_tokens",
    "timeout_s",
    "max_retries",
    "base_url",
    "api_key",
)

FACTORIES = [
    (deps.get_llm_client, "flag"),
    (deps.get_decompose_client, "decompose"),
    (deps.get_research_client, "research"),
    (deps.get_purity_client, "purity"),
]


@pytest.fixture
def routes(db):
    """A clean ``llm_seam_route`` (committed, so the resolver's own connection sees it), cleaned again after."""
    get_settings.cache_clear()
    with db.cursor() as cur:
        cur.execute("TRUNCATE llm_seam_route")
    db.commit()

    def put(seam: str, setting: str | None, max_tokens: int | None = None) -> None:
        with db.cursor() as cur:
            cur.execute(
                "INSERT INTO llm_seam_route (seam, model_setting, max_tokens, set_by) VALUES (%s, %s, %s, %s)",
                (seam, setting, max_tokens, STEWARD),
            )
        db.commit()

    yield put
    db.rollback()
    with db.cursor() as cur:
        cur.execute("TRUNCATE llm_seam_route")
    db.commit()
    get_settings.cache_clear()


def _dials(c) -> dict:
    return {d: getattr(c, d) for d in DIALS}


def _provider_state(c) -> dict:
    return dict(vars(c._provider))


@pytest.mark.parametrize(("factory", "seam"), FACTORIES)
def test_with_no_row_every_factory_is_exactly_its_seam(routes, factory, seam):
    got, want = factory(), client_for(seam)
    assert _dials(got) == _dials(want)
    assert type(got._provider) is type(want._provider)
    assert _provider_state(got) == _provider_state(want)


@pytest.mark.parametrize(("factory", "seam"), FACTORIES)
def test_every_factory_reads_the_route_in_force(routes, factory, seam):
    routes(seam, "anthropic:claude-routed", 777)
    c = factory()
    assert (c.provider, c.model, c.max_tokens) == ("anthropic", "claude-routed", 777)
    # the seam's other dials are its own, unchanged
    s = get_settings()
    assert c.timeout_s == getattr(s, SEAMS[seam].timeout_s)
    assert c.max_retries == SEAMS[seam].max_retries


def test_a_route_without_a_ceiling_keeps_the_env_ceiling(routes):
    routes("keyword", "openai:gpt-routed")
    c = llm_routing.seam_client("keyword")
    assert (c.provider, c.model) == ("openai", "gpt-routed")
    assert c.max_tokens == get_settings().llm_keyword_max_tokens


def test_the_newest_row_wins_and_a_clear_restores_the_default(routes):
    routes("purity", "openai:first")
    routes("purity", "openai:second")
    assert deps.get_purity_client().model == "second"
    routes("purity", None)
    assert _dials(deps.get_purity_client()) == _dials(client_for("purity"))


def test_a_route_on_one_seam_leaves_the_others_alone(routes):
    routes("keyword", "openai:gpt-routed")
    for seam in SEAMS:
        if seam != "keyword":
            assert _dials(llm_routing.seam_client(seam)) == _dials(client_for(seam)), seam


def _choices_not_used(sink) -> list[tuple[str, str]]:
    return [(r.subject, r.message) for r in sink.reports if r.kind == "model_choice_not_used"]


def test_a_row_naming_an_unregistered_provider_runs_the_default_and_warns(
    routes, db, caplog, ops_issue_sink
):
    routes("purity", "gone-provider:some-model")
    with caplog.at_level(logging.WARNING, logger="alphadeck.llm"):
        c = deps.get_purity_client()
    assert _dials(c) == _dials(client_for("purity"))
    assert "unregistered provider" in caplog.text
    want = [("purity", "the chosen provider is not one this build has")]
    assert _choices_not_used(ops_issue_sink) == want
    llm_routing.readout(db)  # the Admin readouts say it themselves and count nothing
    llm_routing.setting_now("purity", db)
    assert _choices_not_used(ops_issue_sink) == want


def test_a_failed_lookup_runs_the_default_and_warns(routes, monkeypatch, caplog, ops_issue_sink):
    routes("flag", "openai:gpt-routed")

    def boom():
        raise RuntimeError("database down")

    monkeypatch.setattr(llm_routing, "connect_request", boom)
    with caplog.at_level(logging.WARNING, logger="alphadeck.llm"):
        c = deps.get_llm_client()
    assert _dials(c) == _dials(client_for("flag"))
    assert "lookup for seam flag failed" in caplog.text
    assert _choices_not_used(ops_issue_sink) == [
        ("flag", "the choice could not be read (RuntimeError)")
    ]


def test_a_route_that_cannot_be_built_runs_the_default_and_is_counted(
    routes, monkeypatch, ops_issue_sink
):
    routes("flag", "openai:gpt-routed")

    def refuses(seam, **dials):
        if dials:
            raise LLMConfigError("names the setting")
        return client_for(seam)

    monkeypatch.setattr(llm_routing, "client_for", refuses)
    assert _dials(llm_routing.seam_client("flag")) == _dials(client_for("flag"))
    assert _choices_not_used(ops_issue_sink) == [
        ("flag", "the chosen model could not be set up (LLMConfigError)")
    ]


def test_a_choice_that_runs_and_no_choice_at_all_count_nothing(routes, ops_issue_sink):
    routes("flag", "openai:gpt-routed")
    routes("purity", None)
    for seam in SEAMS:
        llm_routing.seam_client(seam)
    assert _choices_not_used(ops_issue_sink) == []


def test_the_run_log_records_the_routed_provider_and_model(routes):
    routes("decompose", "openai:gpt-routed")
    block = seam_provenance("decompose", deps.get_decompose_client(), [])
    assert (block["provider"], block["model"]) == ("openai", "gpt-routed")


@pytest.mark.parametrize(
    ("seam", "setting", "max_tokens", "want"),
    [
        ("keyword", "claude-bare", None, "anthropic:claude-bare"),
        ("keyword", " openai:gpt-x ", 100, "openai:gpt-x"),
        ("research", "anthropic:claude-opus", None, "anthropic:claude-opus"),
        ("research", "openai-responses:gpt-x", None, "openai-responses:gpt-x"),
        # a prefix nothing registers is part of a bare id, as the env dial reads it
        ("flag", "vendor:model", None, "anthropic:vendor:model"),
    ],
)
def test_normalize_names_the_provider(seam, setting, max_tokens, want):
    assert llm_routing.normalize(seam, setting, max_tokens) == want


@pytest.mark.parametrize(
    ("seam", "setting", "max_tokens", "words"),
    [
        ("research", "openai:gpt-x", None, "no web search"),
        ("keyword", "openai:", None, "Name a model id"),
        ("keyword", "   ", None, "Name a model id"),
        ("keyword", "openai:gpt x", None, "no spaces"),
        ("keyword", "openai:gpt-x", 0, "Max tokens"),
        ("keyword", "openai:gpt-x", 64001, "Max tokens"),
    ],
)
def test_normalize_refuses_a_route_that_cannot_run(seam, setting, max_tokens, words):
    with pytest.raises(llm_routing.RouteInvalid, match=words):
        llm_routing.normalize(seam, setting, max_tokens)


def test_normalize_refuses_an_unknown_seam():
    with pytest.raises(LookupError):
        llm_routing.normalize("nope", "claude-x", None)


def test_research_capability_reads_a_declared_attribute_first(monkeypatch):
    class Searching:
        supports_research = True

    class Plain:
        pass

    monkeypatch.setitem(PROVIDERS, "searching", Searching)
    monkeypatch.setitem(PROVIDERS, "plain", Plain)
    assert llm_routing.supports_research("anthropic") is True
    assert llm_routing.supports_research("openai") is False
    assert llm_routing.supports_research("openai-responses") is True
    assert llm_routing.supports_research("searching") is True
    assert llm_routing.supports_research("plain") is False
    assert llm_routing.supports_research("unregistered") is False
    assert llm_routing.supports_seam("keyword", "plain") is True
    assert llm_routing.supports_seam("research", "plain") is False
