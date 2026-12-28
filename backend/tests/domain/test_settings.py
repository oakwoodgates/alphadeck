"""Settings — the typed home for operational, env-overridable config (refactor Slice 1).

A behavior-preserving move of the 6 LLM dials out of CallConfig, guarded by:
- the dial GOLDEN — defaults AND types identical to the pre-refactor CallConfig values,
- the LATE-READ rule (D5) for the 2 env-toggled vars (DATABASE_URL / ANTHROPIC_API_KEY)
  — monkeypatched AFTER import, the late edge read wins, and the ALPHADECK_ prefix does NOT capture them,
- the OVERRIDE smoke (ALPHADECK_LLM_MODEL reaches the client) + the is-None coalesce fix (F1 — an explicit 0
  is honored, never silently dropped): the path a defaults-only golden never covers.
No DB, no network, no key.
"""

from __future__ import annotations

import pytest

from db.session import database_url
from domain.config import CallConfig
from domain.settings import Settings, get_settings
from llm.client import LLMClient

_DIAL_ENV = (
    "ALPHADECK_LLM_MODEL",
    "ALPHADECK_LLM_MAX_TOKENS",
    "ALPHADECK_LLM_TIMEOUT_S",
    "ALPHADECK_LLM_DECOMPOSE_MODEL",
    "ALPHADECK_LLM_DECOMPOSE_MAX_TOKENS",
    "ALPHADECK_LLM_DECOMPOSE_TIMEOUT_S",
    "ALPHADECK_LLM_RESEARCH_MODEL",
    "ALPHADECK_LLM_RESEARCH_MAX_TOKENS",
    "ALPHADECK_LLM_RESEARCH_TIMEOUT_S",
    "ALPHADECK_LLM_RESEARCH_MAX_SEARCHES",
    "ALPHADECK_LLM_RESEARCH_CACHE_TTL_S",
    "ALPHADECK_RESEARCH_WEB_SEARCH_TOOL",
    "ALPHADECK_LLM_KEYWORD_MODEL",
    "ALPHADECK_LLM_KEYWORD_MAX_TOKENS",
    "ALPHADECK_LLM_KEYWORD_TIMEOUT_S",
    "ALPHADECK_ANTHROPIC_BASE_URL",
)


@pytest.fixture(autouse=True)
def _clear_settings_cache():
    """The get_settings() singleton is cached; clear it around every test so an ALPHADECK_* override in one
    test never leaks into another (and the first read always reflects the current env)."""
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


# --- the dial golden: defaults AND types identical to the pre-refactor CallConfig values ---


def test_llm_dial_defaults_match_the_old_callconfig_values_and_types(monkeypatch):
    for name in _DIAL_ENV:  # hermetic: an ambient ALPHADECK_* override must not mask the defaults
        monkeypatch.delenv(name, raising=False)
    s = Settings()
    assert s.llm_model == "claude-haiku-4-5-20251001"
    assert s.llm_max_tokens == 256 and isinstance(s.llm_max_tokens, int)
    assert s.llm_timeout_s == 10.0 and isinstance(s.llm_timeout_s, float)
    assert s.llm_decompose_model == "claude-sonnet-4-6"
    assert s.llm_decompose_max_tokens == 8000 and isinstance(s.llm_decompose_max_tokens, int)
    assert s.llm_decompose_timeout_s == 180.0 and isinstance(s.llm_decompose_timeout_s, float)
    assert s.anthropic_base_url is None  # D7: None => the SDK default


def test_research_dial_defaults(monkeypatch):
    """The Slice-1 research dials (NEW — never in CallConfig): the Opus default + the bounded search budget,
    and the CODE-COUPLED web_search version field (a Settings field for visibility, not a free env flip).
    Env hermetic so an ambient override can't mask the defaults."""
    for name in _DIAL_ENV:
        monkeypatch.delenv(name, raising=False)
    s = Settings()
    assert s.llm_research_model == "claude-opus-4-8"
    assert s.llm_research_max_tokens == 4000 and isinstance(s.llm_research_max_tokens, int)
    # 300s + 3 searches (raised/trimmed after the $8-and-nothing incident: at 120s the pass never completed; 3
    # searches finish inside the window). cache TTL defaults 0 (off) so the convergence gate-2 runs fresh.
    assert s.llm_research_timeout_s == 300.0 and isinstance(s.llm_research_timeout_s, float)
    assert s.llm_research_max_searches == 3 and isinstance(s.llm_research_max_searches, int)
    assert s.llm_research_cache_ttl_s == 21600.0 and isinstance(s.llm_research_cache_ttl_s, float)
    assert s.research_web_search_tool == "web_search_20250305"


def test_keyword_dial_defaults(monkeypatch):
    """The Slice-2 keyword-gen dials (cheap Haiku — a bounded structured keyword list, no web search). Env
    hermetic so an ambient override can't mask the defaults."""
    for name in _DIAL_ENV:
        monkeypatch.delenv(name, raising=False)
    s = Settings()
    assert s.llm_keyword_model == "claude-haiku-4-5-20251001"
    assert s.llm_keyword_max_tokens == 512 and isinstance(s.llm_keyword_max_tokens, int)
    assert s.llm_keyword_timeout_s == 20.0 and isinstance(s.llm_keyword_timeout_s, float)


def test_the_llm_dials_left_callconfig():
    """The move is real, not a copy: CallConfig no longer carries the llm_* fields, so an env override of a
    trust-validated threshold can never ride in on an llm dial, and there is one home for each dial.
    """
    fields = CallConfig.model_fields
    for gone in (
        "llm_model",
        "llm_max_tokens",
        "llm_timeout_s",
        "llm_decompose_model",
        "llm_decompose_max_tokens",
        "llm_decompose_timeout_s",
    ):
        assert gone not in fields
    with pytest.raises(
        Exception
    ):  # extra="forbid" — constructing with a moved field now errors loudly
        CallConfig(llm_model="x")


def test_discovery_hit_cap_defaults_are_per_tier(monkeypatch):
    """The per-tier EFTS hit caps: SIGNAL deep (5000 — a seed hit PLACES a name, so its deep pages are exactly
    what a low cap silently dropped) / BROAD shallow (1000 — collision-prone, corroboration only). Env
    hermetic so an ambient override can't mask the defaults."""
    monkeypatch.delenv("ALPHADECK_DISCOVERY_HIT_CAP", raising=False)
    monkeypatch.delenv("ALPHADECK_DISCOVERY_BROAD_HIT_CAP", raising=False)
    s = Settings()
    assert s.discovery_hit_cap == 5000 and isinstance(s.discovery_hit_cap, int)
    assert s.discovery_broad_hit_cap == 1000 and isinstance(s.discovery_broad_hit_cap, int)


def test_discovery_hit_cap_env_overrides_reach_the_cached_settings(monkeypatch):
    """Both caps are env dials (ALPHADECK_DISCOVERY_HIT_CAP / ALPHADECK_DISCOVERY_BROAD_HIT_CAP) — an operator
    tunes either without a code edit, independently."""
    monkeypatch.setenv("ALPHADECK_DISCOVERY_HIT_CAP", "7000")
    monkeypatch.setenv("ALPHADECK_DISCOVERY_BROAD_HIT_CAP", "300")
    get_settings.cache_clear()  # re-read the env (the singleton may have been built at the defaults)
    assert get_settings().discovery_hit_cap == 7000
    assert get_settings().discovery_broad_hit_cap == 300


def test_compose_hit_cap_fallbacks_agree_with_the_settings_defaults(monkeypatch):
    """docker-compose.yml ALWAYS injects both cap vars (with a ``:-`` fallback, because an empty env value can't
    parse as an int), so a compose fallback that drifted from the Settings default would SILENTLY override it
    on every containerized boot. Pin the two sources to each other."""
    import re
    from pathlib import Path

    compose = (Path(__file__).resolve().parents[3] / "docker-compose.yml").read_text(
        encoding="utf-8"
    )
    monkeypatch.delenv("ALPHADECK_DISCOVERY_HIT_CAP", raising=False)
    monkeypatch.delenv("ALPHADECK_DISCOVERY_BROAD_HIT_CAP", raising=False)
    s = Settings()
    for var, default in (
        ("ALPHADECK_DISCOVERY_HIT_CAP", s.discovery_hit_cap),
        ("ALPHADECK_DISCOVERY_BROAD_HIT_CAP", s.discovery_broad_hit_cap),
    ):
        m = re.search(rf"{var}: \$\{{{var}:-(\d+)\}}", compose)
        assert m is not None, f"{var} fallback not found in docker-compose.yml"
        assert (
            int(m.group(1)) == default
        ), f"{var}: compose fallback {m.group(1)} != Settings {default}"


def test_compose_injects_the_fetch_and_budget_dials_into_BOTH_services_at_the_settings_defaults(
    monkeypatch,
):
    """X2 / X7 / the fetch-ahead: compose passes an explicit ``environment:`` list (no ``env_file``), so a dial
    reaches a container only if it is listed there — the kill switch ``ALPHADECK_INGEST_FETCH_CONCURRENCY=1``
    would otherwise be dead on prod. Each must be injected into the backend AND the cron sidecar, and every
    fallback must equal the Settings default (compose always injects, so a drifted fallback silently wins).
    """
    import re
    from pathlib import Path

    compose = (Path(__file__).resolve().parents[3] / "docker-compose.yml").read_text(
        encoding="utf-8"
    )
    for var in (
        "ALPHADECK_INGEST_FETCH_CONCURRENCY",
        "ALPHADECK_SEC_GLOBAL_RATE_PER_SEC",
        "ALPHADECK_YAHOO_RATE_PER_SEC",
    ):
        monkeypatch.delenv(var, raising=False)
    s = Settings()
    for var, default in (
        ("ALPHADECK_INGEST_FETCH_CONCURRENCY", s.ingest_fetch_concurrency),
        ("ALPHADECK_SEC_GLOBAL_RATE_PER_SEC", s.sec_global_rate_per_sec),
        ("ALPHADECK_YAHOO_RATE_PER_SEC", s.yahoo_rate_per_sec),
    ):
        found = re.findall(rf"{var}: \$\{{{var}:-([0-9.]+)\}}", compose)
        assert len(found) == 2, f"{var} must be injected into backend AND cron, found {len(found)}"
        assert all(float(v) == default for v in found), f"{var}: {found} != Settings {default}"


def test_the_walk_once_switch_ships_on_and_compose_passes_true_to_both_services(monkeypatch):
    """Walk each company once per nightly pass (``pipeline/walk_memo.py``): ON by default, ``false`` is the kill
    switch. The cron runs the nightly and the backend runs Admin "Run daily now", so both get it from compose, at
    the Settings default."""
    import re
    from pathlib import Path

    var = "ALPHADECK_NIGHTLY_WALK_ONCE"
    monkeypatch.delenv(var, raising=False)
    assert Settings().nightly_walk_once is True
    assert Settings.model_fields["nightly_walk_once"].default is True
    compose = (Path(__file__).resolve().parents[3] / "docker-compose.yml").read_text(
        encoding="utf-8"
    )
    for service in ("backend", "cron"):
        block = _compose_service_block(compose, service)
        m = re.search(rf"^\s+{var}: \$\{{{var}:-(\w+)\}}", block, re.M)
        assert m is not None, f"{var} is not passed to the {service}"
        assert m.group(1) == "true", f"{service}: compose fallback {m.group(1)} != true"
    monkeypatch.setenv(var, "false")
    assert Settings().nightly_walk_once is False


def test_the_fundamentals_prefetch_switch_ships_on_and_compose_passes_true_to_both_services(
    monkeypatch,
):
    """The nightly's companyfacts prefetch (``pipeline/ingest_fundamentals.py``): ON by default, ``false`` is the
    kill switch. The cron runs the nightly and the backend runs Admin "Run daily now", so both get it from
    compose, at the Settings default."""
    import re
    from pathlib import Path

    var = "ALPHADECK_NIGHTLY_FUNDAMENTALS_PREFETCH"
    monkeypatch.delenv(var, raising=False)
    assert Settings().nightly_fundamentals_prefetch is True
    assert Settings.model_fields["nightly_fundamentals_prefetch"].default is True
    compose = (Path(__file__).resolve().parents[3] / "docker-compose.yml").read_text(
        encoding="utf-8"
    )
    for service in ("backend", "cron"):
        block = _compose_service_block(compose, service)
        m = re.search(rf"^\s+{var}: \$\{{{var}:-(\w+)\}}", block, re.M)
        assert m is not None, f"{var} is not passed to the {service}"
        assert m.group(1) == "true", f"{service}: compose fallback {m.group(1)} != true"
    monkeypatch.setenv(var, "false")
    assert Settings().nightly_fundamentals_prefetch is False


def test_the_fund_shares_ahead_switch_ships_on_and_compose_passes_true_to_both_services(
    monkeypatch,
):
    """Fetch the pass's fund share counts ahead (``pipeline/fund_shares_ahead.py``): ON by default, ``false`` is
    the kill switch; the cron and the backend's "Run daily now" both get it from compose."""
    import re
    from pathlib import Path

    var = "ALPHADECK_NIGHTLY_FUND_SHARES_AHEAD"
    monkeypatch.delenv(var, raising=False)
    assert Settings().nightly_fund_shares_ahead is True
    assert Settings.model_fields["nightly_fund_shares_ahead"].default is True
    compose = (Path(__file__).resolve().parents[3] / "docker-compose.yml").read_text(
        encoding="utf-8"
    )
    for service in ("backend", "cron"):
        block = _compose_service_block(compose, service)
        m = re.search(rf"^\s+{var}: \$\{{{var}:-(\w+)\}}", block, re.M)
        assert m is not None, f"{var} is not passed to the {service}"
        assert m.group(1) == "true", f"{service}: compose fallback {m.group(1)} != true"
    monkeypatch.setenv(var, "false")
    assert Settings().nightly_fund_shares_ahead is False


# The security-hardening settings the backend container must receive (PR 2's timeouts and job caps, the login
# throttle, the daily allowance), each mapped to its Settings field. Compose lists the environment explicitly (no
# ``env_file``), so a variable missing here never reaches the container and its `.env` value is silently ignored.
_BACKEND_PASSED_THROUGH = {
    "ALPHADECK_DB_CONNECT_TIMEOUT_S": "db_connect_timeout_s",
    "ALPHADECK_DB_STATEMENT_TIMEOUT_S": "db_statement_timeout_s",
    "ALPHADECK_DB_LOCK_TIMEOUT_S": "db_lock_timeout_s",
    "ALPHADECK_DB_IDLE_IN_TRANSACTION_TIMEOUT_S": "db_idle_in_transaction_timeout_s",
    "ALPHADECK_JOB_STATEMENT_TIMEOUT_S": "job_statement_timeout_s",
    "ALPHADECK_JOB_LOCK_TIMEOUT_S": "job_lock_timeout_s",
    "ALPHADECK_DRAFT_JOBS_MAX_RUNNING": "draft_jobs_max_running",
    "ALPHADECK_INGEST_JOBS_MAX_RUNNING": "ingest_jobs_max_running",
    "ALPHADECK_LOGIN_MAX_FAILURES": "login_max_failures",
    "ALPHADECK_LOGIN_WINDOW_S": "login_window_s",
    "ALPHADECK_LOGIN_LOCKOUT_S": "login_lockout_s",
    "ALPHADECK_ALLOWANCE_EXTRACT_PER_DAY": "allowance_extract_per_day",
    "ALPHADECK_ALLOWANCE_PRICE_PULL_PER_DAY": "allowance_price_pull_per_day",
    "ALPHADECK_ALLOWANCE_HOLDINGS_PER_DAY": "allowance_holdings_per_day",
    "ALPHADECK_ALLOWANCE_CHAIN_DRAFT_PER_DAY": "allowance_chain_draft_per_day",
    "ALPHADECK_ALLOWANCE_TERM_RUN_PER_DAY": "allowance_term_run_per_day",
    "ALPHADECK_ALLOWANCE_FLAG_PER_DAY": "allowance_flag_per_day",  # V2 W5b
    # V2 W7c: the caps a new workspace gets (pipeline.users create runs in the backend container)
    "ALPHADECK_WORKSPACE_CAP_LIVE_CARDS_DEFAULT": "workspace_cap_live_cards_default",
    "ALPHADECK_WORKSPACE_CAP_COMPANIES_DEFAULT": "workspace_cap_companies_default",
    "ALPHADECK_WORKSPACE_CAP_TERMS_PER_CARD_DEFAULT": "workspace_cap_terms_per_card_default",
    # security PR 5: the sign-in surface
    "ALPHADECK_OAUTH_AUTHORIZE_PER_ADDRESS_HOUR": "oauth_authorize_per_address_hour",
    "ALPHADECK_OAUTH_AUTHORIZE_PER_HOUR": "oauth_authorize_per_hour",
    "ALPHADECK_PASSWORD_CHECK_CONCURRENCY": "password_check_concurrency",
    "ALPHADECK_PASSWORD_CHECK_WAIT_S": "password_check_wait_s",
}
# The nightly prune (security PR 5, ``db.housekeeping``) runs in the CRON sidecar, so its retention days are passed
# to the cron service (the backend never reads them).
_CRON_PASSED_THROUGH = {
    "ALPHADECK_PRUNE_SESSION_DAYS": "prune_session_days",
    "ALPHADECK_PRUNE_OAUTH_DAYS": "prune_oauth_days",
    "ALPHADECK_PRUNE_DCR_CLIENT_DAYS": "prune_dcr_client_days",
    "ALPHADECK_PRUNE_ALLOWANCE_DAYS": "prune_allowance_days",
}


def test_compose_passes_the_prune_days_to_the_cron_at_the_settings_defaults(monkeypatch):
    import re
    from pathlib import Path

    compose = (Path(__file__).resolve().parents[3] / "docker-compose.yml").read_text(
        encoding="utf-8"
    )
    cron = _compose_service_block(compose, "cron")
    for var in _CRON_PASSED_THROUGH:
        monkeypatch.delenv(var, raising=False)
    s = Settings()
    for var, field in _CRON_PASSED_THROUGH.items():
        m = re.search(rf"^\s+{var}: \$\{{{var}:-([0-9.]+)\}}", cron, re.M)
        assert m is not None, f"{var} is not passed to the cron in docker-compose.yml"
        assert float(m.group(1)) == getattr(s, field), f"{var}: {m.group(1)}"


def test_the_sign_in_surface_defaults(monkeypatch):
    """Security PR 5: self-registration is OFF unless the operator turns it on; the /authorize limits, the
    password-check cap and the prune's retention days (plan D4, D5, D7)."""
    for var in (
        *_BACKEND_PASSED_THROUGH,
        *_CRON_PASSED_THROUGH,
        "ALPHADECK_OAUTH_DYNAMIC_REGISTRATION",
    ):
        monkeypatch.delenv(var, raising=False)
    s = Settings()
    assert s.oauth_dynamic_registration is False
    assert (s.oauth_authorize_per_address_hour, s.oauth_authorize_per_hour) == (30, 300)
    assert (s.password_check_concurrency, s.password_check_wait_s) == (4, 10)
    assert (
        s.prune_session_days,
        s.prune_oauth_days,
        s.prune_dcr_client_days,
        s.prune_allowance_days,
    ) == (7, 1, 7, 7)
    assert (s.login_max_failures, s.login_window_s, s.login_lockout_s) == (5, 60, 60)
    monkeypatch.setenv("ALPHADECK_OAUTH_DYNAMIC_REGISTRATION", "true")
    assert Settings().oauth_dynamic_registration is True


def test_compose_passes_dynamic_registration_off_by_default():
    import re
    from pathlib import Path

    compose = (Path(__file__).resolve().parents[3] / "docker-compose.yml").read_text(
        encoding="utf-8"
    )
    backend = _compose_service_block(compose, "backend")
    m = re.search(
        r"^\s+ALPHADECK_OAUTH_DYNAMIC_REGISTRATION: \$\{ALPHADECK_OAUTH_DYNAMIC_REGISTRATION:-(\w+)\}",
        backend,
        re.M,
    )
    assert m is not None, "ALPHADECK_OAUTH_DYNAMIC_REGISTRATION is not passed to the backend"
    assert m.group(1) == "false"


def test_the_one_row_held_insider_suggestion_does_not_agree_by_default_and_compose_passes_it(
    monkeypatch,
):
    """W3-1 (decision W3-b): a one-row filing's period of report is suggested for its held row without agreeing,
    unless the steward turns it on; the backend (the steward's queue) is the only reader, so compose passes it there
    with a fallback EQUAL to the Settings default."""
    import re
    from pathlib import Path

    monkeypatch.delenv("ALPHADECK_INSIDER_HOLD_ONE_ROW_POR_AGREES", raising=False)
    assert Settings().insider_hold_one_row_por_agrees is False
    monkeypatch.setenv("ALPHADECK_INSIDER_HOLD_ONE_ROW_POR_AGREES", "true")
    assert Settings().insider_hold_one_row_por_agrees is True
    compose = (Path(__file__).resolve().parents[3] / "docker-compose.yml").read_text(
        encoding="utf-8"
    )
    backend = _compose_service_block(compose, "backend")
    m = re.search(
        r"^\s+ALPHADECK_INSIDER_HOLD_ONE_ROW_POR_AGREES: "
        r"\$\{ALPHADECK_INSIDER_HOLD_ONE_ROW_POR_AGREES:-(\w+)\}",
        backend,
        re.M,
    )
    assert m is not None, "ALPHADECK_INSIDER_HOLD_ONE_ROW_POR_AGREES is not passed to the backend"
    assert m.group(1) == "false"


def test_the_one_row_held_insider_suggestion_reaches_the_cron_with_the_same_default():
    """The nightly's insider hold scan reads the hold items (``insider_hold_repo.items``), which read
    ``insider_hold_one_row_por_agrees``: compose passes it to the cron service too, with the backend's fallback.
    """
    import re
    from pathlib import Path

    compose = (Path(__file__).resolve().parents[3] / "docker-compose.yml").read_text(
        encoding="utf-8"
    )
    pattern = (
        r"^\s+ALPHADECK_INSIDER_HOLD_ONE_ROW_POR_AGREES: "
        r"\$\{ALPHADECK_INSIDER_HOLD_ONE_ROW_POR_AGREES:-(\w+)\}"
    )
    fallbacks = {}
    for service in ("backend", "cron"):
        m = re.search(pattern, _compose_service_block(compose, service), re.M)
        assert (
            m is not None
        ), f"ALPHADECK_INSIDER_HOLD_ONE_ROW_POR_AGREES is not passed to {service}"
        fallbacks[service] = m.group(1)
    assert fallbacks["cron"] == fallbacks["backend"] == "false"


def test_the_onboarding_interval_reaches_the_backend_with_the_crons_default(monkeypatch):
    """The Admin Issues tab judges the onboarding step's age on the sidecar's interval: compose passes the ONE host
    variable to the cron (as ``ONBOARD_EVERY_S``, the shell's name) and to the backend (as
    ``ALPHADECK_ONBOARD_EVERY_S``, Settings' name), each with a fallback equal to the Settings default, which equals
    the shell's own default."""
    import re
    from pathlib import Path

    from pipeline import cron_steps

    monkeypatch.delenv("ALPHADECK_ONBOARD_EVERY_S", raising=False)
    assert Settings().onboard_every_s == 1800
    monkeypatch.setenv("ALPHADECK_ONBOARD_EVERY_S", "3600")
    assert Settings().onboard_every_s == 3600
    compose = (Path(__file__).resolve().parents[3] / "docker-compose.yml").read_text(
        encoding="utf-8"
    )
    backend = re.search(
        r"^\s+ALPHADECK_ONBOARD_EVERY_S: \$\{ALPHADECK_ONBOARD_EVERY_S:-(\d+)\}",
        _compose_service_block(compose, "backend"),
        re.M,
    )
    cron = re.search(
        r"^\s+ONBOARD_EVERY_S: \$\{ALPHADECK_ONBOARD_EVERY_S:-(\d+)\}",
        _compose_service_block(compose, "cron"),
        re.M,
    )
    assert backend is not None, "ALPHADECK_ONBOARD_EVERY_S is not passed to the backend"
    assert cron is not None, "ONBOARD_EVERY_S is not passed to the cron"
    default = Settings.model_fields["onboard_every_s"].default
    assert int(backend.group(1)) == int(cron.group(1)) == default
    assert default == cron_steps.ONBOARD_EVERY_S_DEFAULT


def test_compose_passes_the_stewards_flag_webhook_to_the_backend_blank_by_default(monkeypatch):
    """V2 W5b (decision W-c): the backend raises users' flags, so it reads the steward's flag webhook; compose
    passes it with an EMPTY fallback, which the setting reads as unset (the flags then fall back to
    SLACK_WEBHOOK_URL)."""
    from pathlib import Path

    compose = (Path(__file__).resolve().parents[3] / "docker-compose.yml").read_text(
        encoding="utf-8"
    )
    backend = _compose_service_block(compose, "backend")
    assert (
        "ALPHADECK_STEWARD_SLACK_WEBHOOK_URL: ${ALPHADECK_STEWARD_SLACK_WEBHOOK_URL:-}" in backend
    )
    monkeypatch.setenv("ALPHADECK_STEWARD_SLACK_WEBHOOK_URL", "")
    assert Settings().steward_slack_webhook_url is None


def _compose_service_block(compose: str, service: str) -> str:
    """The text of one top-level service in docker-compose.yml (from ``  <service>:`` to the next service)."""
    import re

    m = re.search(rf"^  {service}:\n(.*?)(?=^  [a-z_-]+:\n|^[a-z]+:\n|\Z)", compose, re.M | re.S)
    assert m is not None, f"service {service} not found in docker-compose.yml"
    return m.group(1)


def test_compose_passes_the_hardening_settings_to_the_backend_at_the_settings_defaults(monkeypatch):
    """Security cleanup (Part B item 1): every timeout, job cap, login-throttle and allowance setting is listed in
    the backend's ``environment:`` with a numeric fallback EQUAL to its Settings default (compose always injects,
    so a drifted fallback would silently win; an empty one would fail boot)."""
    import re
    from pathlib import Path

    compose = (Path(__file__).resolve().parents[3] / "docker-compose.yml").read_text(
        encoding="utf-8"
    )
    backend = _compose_service_block(compose, "backend")
    for var in _BACKEND_PASSED_THROUGH:
        monkeypatch.delenv(var, raising=False)
    s = Settings()
    for var, field in _BACKEND_PASSED_THROUGH.items():
        m = re.search(rf"^\s+{var}: \$\{{{var}:-([0-9.]+)\}}", backend, re.M)
        assert m is not None, f"{var} is not passed to the backend in docker-compose.yml"
        default = getattr(s, field)
        assert (
            float(m.group(1)) == default
        ), f"{var}: compose fallback {m.group(1)} != Settings {default}"


def test_compose_passes_the_uvicorn_concurrency_limit_to_the_backend_at_the_image_default():
    """``ALPHADECK_UVICORN_LIMIT_CONCURRENCY`` is a Dockerfile ENV (not a Settings field): its compose fallback must
    equal the image's build-arg default, or an unset `.env` would change the bound."""
    import re
    from pathlib import Path

    repo = Path(__file__).resolve().parents[3]
    backend = _compose_service_block(
        (repo / "docker-compose.yml").read_text(encoding="utf-8"), "backend"
    )
    dockerfile = (repo / "backend" / "Dockerfile").read_text(encoding="utf-8")
    image_default = re.search(r"^ARG UVICORN_LIMIT_CONCURRENCY=(\d+)$", dockerfile, re.M)
    assert image_default is not None
    m = re.search(
        r"^\s+ALPHADECK_UVICORN_LIMIT_CONCURRENCY: \$\{ALPHADECK_UVICORN_LIMIT_CONCURRENCY:-(\d+)\}",
        backend,
        re.M,
    )
    assert m is not None, "ALPHADECK_UVICORN_LIMIT_CONCURRENCY is not passed to the backend"
    assert m.group(1) == image_default.group(1)


# W6-3a — the Massive.com tape cross-check's two dials
_TAPE_CROSSCHECK_DIALS = {
    "ALPHADECK_TAPE_CROSSCHECK": "tape_crosscheck",
    "ALPHADECK_TAPE_CROSSCHECK_TOLERANCE": "tape_crosscheck_tolerance",
}


def test_the_tape_crosscheck_dials_have_the_planned_defaults(monkeypatch):
    for var in _TAPE_CROSSCHECK_DIALS:
        monkeypatch.delenv(var, raising=False)
    s = Settings()
    assert s.tape_crosscheck is True
    assert s.tape_crosscheck_tolerance == 0.02 and isinstance(s.tape_crosscheck_tolerance, float)
    monkeypatch.setenv("ALPHADECK_TAPE_CROSSCHECK", "false")  # the off switch
    monkeypatch.setenv("ALPHADECK_TAPE_CROSSCHECK_TOLERANCE", "0.05")
    s = Settings()
    assert (s.tape_crosscheck, s.tape_crosscheck_tolerance) == (False, 0.05)


def test_compose_injects_the_tape_crosscheck_dials_into_BOTH_services_at_the_settings_defaults(
    monkeypatch,
):
    """Compose lists the environment explicitly (no ``env_file``): the off switch ``ALPHADECK_TAPE_CROSSCHECK=false``
    reaches the nightly (cron) and the Admin "Run daily now" pass (backend) only if each dial is listed for both,
    with a fallback equal to the Settings default."""
    import re
    from pathlib import Path

    compose = (Path(__file__).resolve().parents[3] / "docker-compose.yml").read_text(
        encoding="utf-8"
    )
    for var in _TAPE_CROSSCHECK_DIALS:
        monkeypatch.delenv(var, raising=False)
    s = Settings()
    for service in ("backend", "cron"):
        block = _compose_service_block(compose, service)
        for var, field in _TAPE_CROSSCHECK_DIALS.items():
            found = re.findall(rf"{var}: \$\{{{var}:-([a-z0-9.]+)\}}", block)
            assert len(found) == 1, f"{service}: {var} must be injected once, found {len(found)}"
            default = getattr(s, field)
            got = found[0] if isinstance(default, bool) else float(found[0])
            want = str(default).lower() if isinstance(default, bool) else default
            assert got == want, f"{service}: {var} fallback {found[0]} != {default}"


# W6-3b — the price gap fill's three dials
_PRICE_GAP_FILL_DIALS = {
    "ALPHADECK_PRICE_GAP_FILL": "price_gap_fill",
    "ALPHADECK_PRICE_GAP_FILL_SPLIT_SESSIONS": "price_gap_fill_split_sessions",
    "ALPHADECK_PRICE_GAP_FILL_MAX_NAMES": "price_gap_fill_max_names",
}


def test_the_price_gap_fill_dials_have_the_planned_defaults(monkeypatch):
    import pydantic

    for var in _PRICE_GAP_FILL_DIALS:
        monkeypatch.delenv(var, raising=False)
    s = Settings()
    assert (s.price_gap_fill, s.price_gap_fill_split_sessions, s.price_gap_fill_max_names) == (
        "tonight",
        20,
        10,
    )
    monkeypatch.setenv("ALPHADECK_PRICE_GAP_FILL", "off")  # the off switch
    monkeypatch.setenv("ALPHADECK_PRICE_GAP_FILL_SPLIT_SESSIONS", "30")
    monkeypatch.setenv("ALPHADECK_PRICE_GAP_FILL_MAX_NAMES", "3")
    s = Settings()
    assert (s.price_gap_fill, s.price_gap_fill_split_sessions, s.price_gap_fill_max_names) == (
        "off",
        30,
        3,
    )
    monkeypatch.setenv(
        "ALPHADECK_PRICE_GAP_FILL", "everything"
    )  # a word outside the scopes: refused
    with pytest.raises(pydantic.ValidationError):
        Settings()


def test_compose_injects_the_price_gap_fill_dials_into_BOTH_services_at_the_settings_defaults(
    monkeypatch,
):
    """The fill's off switch (``ALPHADECK_PRICE_GAP_FILL=off``) must reach the nightly (cron) and the Admin "Run
    daily now" pass (backend): each dial listed once per service, with a fallback equal to the Settings default.
    """
    import re
    from pathlib import Path

    compose = (Path(__file__).resolve().parents[3] / "docker-compose.yml").read_text(
        encoding="utf-8"
    )
    for var in _PRICE_GAP_FILL_DIALS:
        monkeypatch.delenv(var, raising=False)
    s = Settings()
    for service in ("backend", "cron"):
        block = _compose_service_block(compose, service)
        for var, field in _PRICE_GAP_FILL_DIALS.items():
            found = re.findall(rf"{var}: \$\{{{var}:-([a-z0-9]+)\}}", block)
            assert len(found) == 1, f"{service}: {var} must be injected once, found {len(found)}"
            assert found[0] == str(getattr(s, field)), f"{service}: {var} fallback {found[0]}"


def test_the_massive_bar_protection_is_off_and_compose_injects_it_into_BOTH_services(monkeypatch):
    from pathlib import Path

    monkeypatch.delenv("ALPHADECK_PRICE_PROTECT_MASSIVE", raising=False)
    assert Settings().price_protect_massive is False
    compose = (Path(__file__).resolve().parents[3] / "docker-compose.yml").read_text(
        encoding="utf-8"
    )
    line = "ALPHADECK_PRICE_PROTECT_MASSIVE: ${ALPHADECK_PRICE_PROTECT_MASSIVE:-false}"
    for service in ("backend", "cron"):
        assert _compose_service_block(compose, service).count(line) == 1
    monkeypatch.setenv("ALPHADECK_PRICE_PROTECT_MASSIVE", "true")
    assert Settings().price_protect_massive is True


def test_yahoo_is_the_session_source_and_compose_injects_it_into_BOTH_services(monkeypatch):
    from pathlib import Path

    from pydantic import ValidationError

    monkeypatch.delenv("ALPHADECK_PRICE_SESSION_SOURCE", raising=False)
    assert Settings().price_session_source == "yahoo"
    compose = (Path(__file__).resolve().parents[3] / "docker-compose.yml").read_text(
        encoding="utf-8"
    )
    line = "ALPHADECK_PRICE_SESSION_SOURCE: ${ALPHADECK_PRICE_SESSION_SOURCE:-yahoo}"
    for service in ("backend", "cron"):
        assert _compose_service_block(compose, service).count(line) == 1
    monkeypatch.setenv("ALPHADECK_PRICE_SESSION_SOURCE", "massive")
    assert Settings().price_session_source == "massive"
    monkeypatch.setenv("ALPHADECK_PRICE_SESSION_SOURCE", "both")
    with pytest.raises(ValidationError):
        Settings()


# --- the late-read rule (D5): the 3 env-toggled vars, monkeypatched AFTER import ---


def test_database_url_is_read_late_at_the_edge(monkeypatch):
    """db.session.database_url() reads DATABASE_URL LATE (a fresh os.environ.get per call), so a monkeypatch
    AFTER import wins — never off the cached Settings. (A cached Settings frozen at import could point a test
    at the demo DB the db fixture truncates — the hazard this rule defends.)"""
    monkeypatch.setenv("DATABASE_URL", "postgresql://late:read@localhost:5544/proof")
    assert database_url() == "postgresql://late:read@localhost:5544/proof"


def test_the_deployment_tenant_setting_is_gone():
    """``ALPHADECK_TENANT_ID`` and ``db.session.current_tenant_id`` are retired (auth PR 2): a request names its
    caller's workspace, a data read names the data tenant, a CLI names its workspace explicitly."""
    import db.session as session
    from domain.settings import Settings

    assert not hasattr(session, "current_tenant_id")
    assert "tenant_id" not in Settings.model_fields


def test_anthropic_key_is_read_late_at_the_client_edge(monkeypatch):
    """LLMClient reads ANTHROPIC_API_KEY LATE at construction — a delenv after import yields the offline-gate
    input; a setenv is picked up by a freshly-constructed client. Never off the cached get_settings().
    """
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert LLMClient(allow_live=True).api_key is None
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-late-read")
    assert LLMClient(allow_live=True).api_key == "sk-late-read"


def test_alphadeck_prefix_does_not_capture_the_legacy_named_secrets(monkeypatch):
    """The non-ALPHADECK-named vars keep their EXACT names via alias — the env_prefix must NOT read
    ALPHADECK_DATABASE_URL / ALPHADECK_ANTHROPIC_API_KEY. Set only the (wrong) prefixed names and the fields
    stay at their defaults; set the correct legacy names and they ARE read."""
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("ALPHADECK_DATABASE_URL", "postgresql://wrong:var@nope/db")
    monkeypatch.setenv("ALPHADECK_ANTHROPIC_API_KEY", "sk-wrong-var")
    s = Settings()
    assert (
        s.database_url == "postgresql://alphadeck:alphadeck@localhost:5544/alphadeck"
    )  # not captured
    assert s.anthropic_api_key is None  # not captured by the prefixed name
    monkeypatch.setenv("DATABASE_URL", "postgresql://right:var@host/db")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-right-var")
    s2 = Settings()
    assert s2.database_url == "postgresql://right:var@host/db"
    assert s2.anthropic_api_key == "sk-right-var"


# --- the override smoke + the is-None coalesce fix (F1) ---


def test_env_override_of_a_dial_reaches_the_client(monkeypatch):
    """ALPHADECK_LLM_MODEL flows through Settings to a freshly-constructed LLMClient — the POINT of the move
    (a model change is an env edit, not a code edit), and the path a defaults-only golden never exercises.
    """
    monkeypatch.setenv("ALPHADECK_LLM_MODEL", "claude-test-override")
    get_settings.cache_clear()  # re-read the env (the singleton may have been built at the default)
    assert get_settings().llm_model == "claude-test-override"
    assert LLMClient(allow_live=True).model == "claude-test-override"


def test_research_model_override_reaches_a_research_client(monkeypatch):
    """ALPHADECK_LLM_RESEARCH_MODEL flows through Settings to a research-configured LLMClient — research is the
    one seam where the model choice is a live decision (the Opus default is overridable per environment).
    """
    monkeypatch.setenv("ALPHADECK_LLM_RESEARCH_MODEL", "claude-test-research")
    get_settings.cache_clear()  # re-read the env (the singleton may have been built at the default)
    assert get_settings().llm_research_model == "claude-test-research"
    assert (
        LLMClient(allow_live=True, model=get_settings().llm_research_model).model
        == "claude-test-research"
    )


def test_explicit_zero_override_is_honored_not_coalesced():
    """F1: dials use `is None`, NOT `or` — an explicit 0 / 0.0 / "" must survive (a falsy `or` would silently
    swap in the default, the #72-class latent freeze)."""
    assert LLMClient(max_tokens=0).max_tokens == 0
    assert LLMClient(timeout_s=0.0).timeout_s == 0.0
    assert LLMClient(model="").model == ""
    # max_retries: None -> the SDK default (2); an explicit 0 (the research one-shot) is honored, not coalesced.
    assert LLMClient().max_retries is None
    assert LLMClient(max_retries=0).max_retries == 0


def test_research_client_disables_sdk_retries():
    """get_research_client builds the Opus research client with max_retries=0 — an expensive web-search
    one-shot must NEVER auto-repeat at the SDK layer (a retry re-runs the whole search loop and re-spends; the
    $8-and-nothing amplification)."""
    from app.deps import get_research_client

    assert get_research_client().max_retries == 0


def test_anthropic_base_url_is_none_by_default_and_stored_when_given():
    """D7: base_url defaults None (=> the SDK default; LLMClient passes it to the SDK only when truthy); an
    explicit value is stored for the call path."""
    assert LLMClient().base_url is None
    assert (
        LLMClient(base_url="").base_url == ""
    )  # is-None honored; still falsy => SDK default at call time
    assert LLMClient(base_url="https://proxy.example/v1").base_url == "https://proxy.example/v1"


# --- image_sha: the build-time code stamp (F1, migration 0044) -----------------------------------------


def test_image_sha_defaults_to_None_when_the_env_is_absent():
    """No build arg, no stamp. The `calls.code_sha` column's rule is "NULL when unknown, never
    fabricated", and that starts here."""
    assert Settings(_env_file=None).image_sha is None


def test_a_BLANK_image_sha_is_UNKNOWN_not_an_empty_string(monkeypatch):
    """LOAD-BEARING, not tidiness. The Dockerfile's `ENV ALPHADECK_IMAGE_SHA=$GIT_SHA` ALWAYS sets the
    variable — to "" when the rebuild forgot `--build-arg GIT_SHA=...`. Without the normalizer that empty
    string would be stamped on every call row as though it were a sha, which is a fabricated value by
    omission: the record would claim to know the code and be wrong, which is worse than NULL.
    """
    for blank in ("", "   ", "\t"):
        monkeypatch.setenv("ALPHADECK_IMAGE_SHA", blank)
        get_settings.cache_clear()
        assert Settings().image_sha is None, f"{blank!r} must read as unknown"
    get_settings.cache_clear()


def test_a_real_sha_passes_through_verbatim(monkeypatch):
    """No truncation, no normalization: the FULL sha is what lands on the row, so provenance can always
    show its work (#6). Shortening for display happens once, in `domain.config.short_hash`."""
    sha = "abc0b8c1d2e3f405162738495a6b7c8d9e0f1a2b"
    monkeypatch.setenv("ALPHADECK_IMAGE_SHA", sha)
    get_settings.cache_clear()
    try:
        assert Settings().image_sha == sha
        assert get_settings().image_sha == sha  # and it reaches the cached singleton
    finally:
        get_settings.cache_clear()


# --- public_origin: the hosted agent tools endpoint's switch (docs/AGENT_TOOLS.md §Hosted endpoint) -------------


def test_public_origin_is_unset_by_default_and_blank_is_unset(monkeypatch):
    monkeypatch.delenv("ALPHADECK_PUBLIC_ORIGIN", raising=False)
    assert Settings(_env_file=None).public_origin is None
    for blank in ("", "   "):
        monkeypatch.setenv("ALPHADECK_PUBLIC_ORIGIN", blank)
        assert Settings(_env_file=None).public_origin is None


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("https://deck.example.com", "https://deck.example.com"),
        ("https://deck.example.com/", "https://deck.example.com"),  # one trailing slash stripped
        ("  https://deck.example.com:8443  ", "https://deck.example.com:8443"),
        ("http://localhost:8081", "http://localhost:8081"),
        ("http://127.0.0.1:8001/", "http://127.0.0.1:8001"),
        ("http://localhost", "http://localhost"),  # a port is optional here
    ],
)
def test_public_origin_accepts_https_and_loopback_http(monkeypatch, raw, expected):
    monkeypatch.setenv("ALPHADECK_PUBLIC_ORIGIN", raw)
    assert Settings(_env_file=None).public_origin == expected


@pytest.mark.parametrize(
    "raw",
    [
        "http://deck.example.com",  # http on a public host
        "https://deck.example.com/mcp",  # a path
        "https://deck.example.com//",  # only ONE trailing slash is forgiven
        "https://deck.example.com?x=1",
        "https://deck.example.com#top",
        "https://user:pw@deck.example.com",
        "deck.example.com",  # no scheme
        "ftp://deck.example.com",
        "https://deck.example.com:99999",
    ],
)
def test_public_origin_refuses_anything_but_a_bare_origin(monkeypatch, raw):
    from pydantic import ValidationError

    monkeypatch.setenv("ALPHADECK_PUBLIC_ORIGIN", raw)
    with pytest.raises(ValidationError, match="ALPHADECK_PUBLIC_ORIGIN"):
        Settings(_env_file=None)


# --- V2 W3a: the background extraction's dials -------------------------------------------------------------------

_EXTRACTION_DIALS = {
    "ALPHADECK_PLATFORM_EXTRACTION_MAX_NAMES": "platform_extraction_max_names",
    "ALPHADECK_PLATFORM_EXTRACTION_BUDGET_S": "platform_extraction_budget_s",
    "ALPHADECK_PLATFORM_EXTRACTION_ONBOARD_MAX_NAMES": "platform_extraction_onboard_max_names",
    "ALPHADECK_PLATFORM_EXTRACTION_HOLD_H": "platform_extraction_hold_h",
    "ALPHADECK_PLATFORM_EXTRACTION_RETRY_MAX": "platform_extraction_retry_max",
}


def test_the_extraction_dials_have_the_planned_defaults(monkeypatch):
    for var in _EXTRACTION_DIALS:
        monkeypatch.delenv(var, raising=False)
    s = Settings()
    assert {f: getattr(s, f) for f in _EXTRACTION_DIALS.values()} == {
        "platform_extraction_max_names": 300,
        "platform_extraction_budget_s": 900.0,
        "platform_extraction_onboard_max_names": 25,
        "platform_extraction_hold_h": 24.0,
        "platform_extraction_retry_max": 3,
    }
    monkeypatch.setenv("ALPHADECK_PLATFORM_EXTRACTION_MAX_NAMES", "0")  # the kill switch
    assert Settings().platform_extraction_max_names == 0


def test_compose_injects_the_extraction_dials_into_BOTH_services_at_the_settings_defaults(
    monkeypatch,
):
    """Compose lists the environment explicitly (no ``env_file``): the kill switch
    ``ALPHADECK_PLATFORM_EXTRACTION_MAX_NAMES=0`` reaches the nightly (cron) and the onboarding job (backend) only
    if each dial is listed for both, with a fallback equal to the Settings default."""
    import re
    from pathlib import Path

    compose = (Path(__file__).resolve().parents[3] / "docker-compose.yml").read_text(
        encoding="utf-8"
    )
    for var in _EXTRACTION_DIALS:
        monkeypatch.delenv(var, raising=False)
    s = Settings()
    for var, field in _EXTRACTION_DIALS.items():
        found = re.findall(rf"{var}: \$\{{{var}:-([0-9.]+)\}}", compose)
        assert len(found) == 2, f"{var} must be injected into backend AND cron, found {len(found)}"
        assert all(float(v) == getattr(s, field) for v in found), f"{var}: {found}"


# D2 (platform fixes W2-3) — the split list's distribution dials
_SPLIT_DISTRIBUTION_DIALS = {
    "ALPHADECK_SPLIT_DISTRIBUTION_AUTO_SET_ASIDE": "split_distribution_auto_set_aside",
    "ALPHADECK_SPLIT_DISTRIBUTION_MAX_FACTOR": "split_distribution_max_factor",
    # W6-2 (decision W6-a): Massive.com's stock-dividend label settles what an abstaining filing could not
    "ALPHADECK_SPLIT_DISTRIBUTION_LABEL_OVERRIDES_ABSTAIN": "split_distribution_label_overrides_abstain",
}


def test_the_split_distribution_dials_have_the_decided_defaults(monkeypatch):
    for var in _SPLIT_DISTRIBUTION_DIALS:
        monkeypatch.delenv(var, raising=False)
    s = Settings()
    assert s.split_distribution_auto_set_aside is True
    assert s.split_distribution_max_factor == 1.5 and isinstance(
        s.split_distribution_max_factor, float
    )
    monkeypatch.setenv("ALPHADECK_SPLIT_DISTRIBUTION_AUTO_SET_ASIDE", "false")  # the off switch
    monkeypatch.setenv("ALPHADECK_SPLIT_DISTRIBUTION_MAX_FACTOR", "1.25")
    s = Settings()
    assert (s.split_distribution_auto_set_aside, s.split_distribution_max_factor) == (False, 1.25)


def test_compose_injects_the_split_distribution_dials_into_BOTH_services_at_the_settings_defaults(
    monkeypatch,
):
    """Compose lists the environment explicitly (no ``env_file``): the off switch
    ``ALPHADECK_SPLIT_DISTRIBUTION_AUTO_SET_ASIDE=false`` reaches the nightly detector (cron) and the onboarding split
    history (backend) only if each dial is listed for both, with a fallback equal to the Settings default.
    """
    import re
    from pathlib import Path

    compose = (Path(__file__).resolve().parents[3] / "docker-compose.yml").read_text(
        encoding="utf-8"
    )
    for var in _SPLIT_DISTRIBUTION_DIALS:
        monkeypatch.delenv(var, raising=False)
    s = Settings()
    for var, field in _SPLIT_DISTRIBUTION_DIALS.items():
        found = re.findall(rf"{var}: \$\{{{var}:-([a-z0-9.]+)\}}", compose)
        assert len(found) == 2, f"{var} must be injected into backend AND cron, found {len(found)}"
        default = getattr(s, field)
        want = str(default).lower() if isinstance(default, bool) else default
        assert all(
            (v if isinstance(default, bool) else float(v)) == want for v in found
        ), f"{var}: {found}"


def test_the_sec_restate_days_ship_off_and_compose_passes_0_to_both_services(monkeypatch):
    """F8-2 (decision D-F8b): a later SEC filing restating a split's ratio within this many days joins its candidate
    (``domain.splits.cluster_sec``), and the latest filing's date supersedes. It ships DARK: 0 = off, S4's clustering
    exactly; turning it on (30) is the operator's. The nightly detector (cron) and a check or pass run by hand
    (backend: ``python -m pipeline.detect_splits``) each get it from compose, at the Settings default (compose always
    injects, so a drifted fallback would win). A negative value fails at load, never a silent default.
    """
    import re
    from pathlib import Path

    from pydantic import ValidationError

    var = "ALPHADECK_SPLIT_SEC_RESTATE_DAYS"
    monkeypatch.delenv(var, raising=False)
    assert Settings().split_sec_restate_days == 0
    assert Settings.model_fields["split_sec_restate_days"].default == 0
    compose = (Path(__file__).resolve().parents[3] / "docker-compose.yml").read_text(
        encoding="utf-8"
    )
    for service in ("backend", "cron"):
        block = _compose_service_block(compose, service)
        m = re.search(rf"^\s+{var}: \$\{{{var}:-(\d+)\}}", block, re.M)
        assert m is not None, f"{var} is not passed to the {service}"
        assert int(m.group(1)) == 0, f"{service}: compose fallback {m.group(1)} != 0"
    monkeypatch.setenv(var, "30")
    assert Settings().split_sec_restate_days == 30
    monkeypatch.setenv(var, "-1")
    with pytest.raises(ValidationError):
        Settings()


def test_the_legal_date_next_session_setting_ships_off_and_compose_passes_false_to_both_services(
    monkeypatch,
):
    """F3b (framework completion): an SEC-only split whose chosen filing states only a LEGAL date that is no session
    (a weekend, an NYSE closure) is planned on the next session (``domain.splits.decide_sec_only``). It ships DARK:
    False = the date as stated; turning it on is the operator's. The nightly detector (cron) and a check or pass run
    by hand (backend: ``python -m pipeline.detect_splits``) each get it from compose, at the Settings default.
    """
    import re
    from pathlib import Path

    var = "ALPHADECK_SPLIT_LEGAL_DATE_NEXT_SESSION"
    monkeypatch.delenv(var, raising=False)
    assert Settings().split_legal_date_next_session is False
    assert Settings.model_fields["split_legal_date_next_session"].default is False
    compose = (Path(__file__).resolve().parents[3] / "docker-compose.yml").read_text(
        encoding="utf-8"
    )
    for service in ("backend", "cron"):
        block = _compose_service_block(compose, service)
        m = re.search(rf"^\s+{var}: \$\{{{var}:-(\w+)\}}", block, re.M)
        assert m is not None, f"{var} is not passed to the {service}"
        assert m.group(1) == "false", f"{service}: compose fallback {m.group(1)} != false"
    monkeypatch.setenv(var, "true")
    assert Settings().split_legal_date_next_session is True


# F10 (framework completion): the call-off warning's four settings -> (field, Settings default, compose fallback)
_SPLIT_CALLOFF_DIALS = {
    "ALPHADECK_SPLIT_CALLOFF_WARN": ("split_calloff_warn", True, "true"),
    "ALPHADECK_SPLIT_CALLOFF_FORMS": (
        "split_calloff_forms",
        "8-K,8-K/A,6-K,6-K/A",
        "8-K,8-K/A,6-K,6-K/A",
    ),
    "ALPHADECK_SPLIT_CALLOFF_AFTER_DAYS": ("split_calloff_after_days", 30, "30"),
    "ALPHADECK_SPLIT_CALLOFF_RATIO": ("split_calloff_ratio", "any", "any"),
}


def test_the_calloff_warning_settings_ship_on_and_compose_passes_their_defaults_to_both_services(
    monkeypatch,
):
    """F10: a filing that calls off a listed split is named beside it (``GET /admin/splits``'s ``called_off``). It
    ships ON at R1 as measured: an 8-K or 6-K (or its amendment) filed from the split's announcement to 30 days past
    its first session, any ratio (10 of the 12 real call-offs state none). ``split_calloff_warn=false`` turns it
    off; ``split_calloff_ratio=same`` (R2) keeps only a call-off stating the listed ratio. The backend (the API) and
    the cron (the nightly) each get them from compose at the Settings defaults (compose always injects, so a
    drifted fallback would win). A bad value fails at load, never a silent default.
    """
    import re
    from pathlib import Path
    from typing import get_args

    from pydantic import ValidationError

    from domain.split_calloffs import RATIO_RULES

    for var in _SPLIT_CALLOFF_DIALS:
        monkeypatch.delenv(var, raising=False)
    s = Settings()
    compose = (Path(__file__).resolve().parents[3] / "docker-compose.yml").read_text(
        encoding="utf-8"
    )
    for var, (field, default, fallback) in _SPLIT_CALLOFF_DIALS.items():
        assert getattr(s, field) == default and Settings.model_fields[field].default == default
        for service in ("backend", "cron"):
            block = _compose_service_block(compose, service)
            m = re.search(rf"^\s+{var}: \$\{{{var}:-([^}}]*)\}}", block, re.M)
            assert m is not None, f"{var} is not passed to the {service}"
            assert m.group(1) == fallback, f"{service}: compose fallback {m.group(1)} != {fallback}"
    # the ratio rules are the one matcher's own
    assert get_args(Settings.model_fields["split_calloff_ratio"].annotation) == RATIO_RULES
    # the operator's values; the forms are trimmed, upper-cased, blanks dropped
    monkeypatch.setenv("ALPHADECK_SPLIT_CALLOFF_WARN", "false")
    monkeypatch.setenv("ALPHADECK_SPLIT_CALLOFF_FORMS", " 8-k , 6-K,,")
    monkeypatch.setenv("ALPHADECK_SPLIT_CALLOFF_AFTER_DAYS", "0")
    monkeypatch.setenv("ALPHADECK_SPLIT_CALLOFF_RATIO", "same")
    s = Settings()
    assert (
        s.split_calloff_warn,
        s.split_calloff_forms,
        s.split_calloff_after_days,
        s.split_calloff_ratio,
    ) == (False, "8-K,6-K", 0, "same")
    for var, bad in (
        ("ALPHADECK_SPLIT_CALLOFF_AFTER_DAYS", "-1"),
        ("ALPHADECK_SPLIT_CALLOFF_RATIO", "either"),
        ("ALPHADECK_SPLIT_CALLOFF_FORMS", " , "),
    ):
        monkeypatch.setenv(var, bad)
        with pytest.raises(ValidationError):
            Settings()
        monkeypatch.delenv(var)


def test_the_calloff_demote_switch_ships_on_and_compose_passes_true_to_both_services(monkeypatch):
    """F10 P9: with ``split_calloff_demote`` on, an announced or confirmed split a filing calls off (the same stated
    ratio, filed on or before its first session: ``domain.split_calloffs.demote_rule``, on the forms
    ``split_calloff_forms`` names) goes to review, and one needs-review version is appended over a live split the
    system wrote. It ships ON since 2026-12-08 (the operator's ruling); false turns it off. The nightly detector and the newcomer fill
    (cron) and the backfill or a check run by hand (backend) each get it from compose, at the Settings default.
    """
    import re
    from pathlib import Path

    var = "ALPHADECK_SPLIT_CALLOFF_DEMOTE"
    monkeypatch.delenv(var, raising=False)
    assert Settings().split_calloff_demote is True
    assert Settings.model_fields["split_calloff_demote"].default is True
    compose = (Path(__file__).resolve().parents[3] / "docker-compose.yml").read_text(
        encoding="utf-8"
    )
    for service in ("backend", "cron"):
        block = _compose_service_block(compose, service)
        m = re.search(rf"^\s+{var}: \$\{{{var}:-(\w+)\}}", block, re.M)
        assert m is not None, f"{var} is not passed to the {service}"
        assert m.group(1) == "true", f"{service}: compose fallback {m.group(1)} != true"
        # beside the warning's four (the forms it reads are theirs)
        assert block.index("ALPHADECK_SPLIT_CALLOFF_RATIO") < block.index(var), service
    monkeypatch.setenv(var, "false")
    assert Settings().split_calloff_demote is False


_CROSS_CLASS_ENV = "ALPHADECK_PRICE_FEED_CROSS_CLASS_ADOPT"


def test_the_cross_class_adopt_setting_defaults_to_CONFIRM_and_REFUSE_turns_it_off(monkeypatch):
    """W4-1 (decision W4-a): adopting a never-priced member's listing of ANOTHER class (the foreign ordinary
    line for an ADR member) is allowed only with the request's explicit confirm while the setting reads
    "confirm" (the default); "refuse" turns it off. Any other value fails at load, never a silent default.
    """
    from pydantic import ValidationError

    monkeypatch.delenv(_CROSS_CLASS_ENV, raising=False)
    assert Settings().price_feed_cross_class_adopt == "confirm"
    assert Settings.model_fields["price_feed_cross_class_adopt"].default == "confirm"
    monkeypatch.setenv(_CROSS_CLASS_ENV, "refuse")
    assert Settings().price_feed_cross_class_adopt == "refuse"
    assert get_settings().price_feed_cross_class_adopt == "refuse"
    monkeypatch.setenv(_CROSS_CLASS_ENV, "allow")
    with pytest.raises(ValidationError):
        Settings()


def test_compose_passes_the_cross_class_adopt_setting_only_at_its_settings_default():
    """The settings-versus-compose guard for W4-1's setting: it is read via the env prefix and deliberately
    NOT injected by docker-compose (the default holds in every container). Should a service ever pass it,
    its fallback must equal the Settings default (compose always injects, so a drifted fallback would win).
    """
    import re
    from pathlib import Path

    compose = (Path(__file__).resolve().parents[3] / "docker-compose.yml").read_text(
        encoding="utf-8"
    )
    default = Settings.model_fields["price_feed_cross_class_adopt"].default
    for service in ("backend", "cron"):
        block = _compose_service_block(compose, service)
        if _CROSS_CLASS_ENV not in block:
            continue
        m = re.search(rf"{_CROSS_CLASS_ENV}: \$\{{{_CROSS_CLASS_ENV}:-([a-z]*)\}}", block)
        assert m is not None, f"{service}: {_CROSS_CLASS_ENV} passed without a fallback"
        assert m.group(1) == default, f"{service}: compose fallback {m.group(1)} != {default}"


def test_the_split_reader_path_defaults_to_v1_and_compose_passes_it_to_both_services(monkeypatch):
    """W6-1: Massive.com's split reference is read from ``/stocks/v1/splits``; ``ALPHADECK_POLYGON_SPLITS_PATH=
    /v3/reference/splits`` falls back to the deprecated endpoint while it lives. Compose lists the environment
    explicitly (no ``env_file``), so the fallback reaches the nightly detector (cron) and the onboarding split history
    (backend) only if both list it, each at the Settings default."""
    import re
    from pathlib import Path

    monkeypatch.delenv("ALPHADECK_POLYGON_SPLITS_PATH", raising=False)
    s = Settings()
    assert s.polygon_splits_path == "/stocks/v1/splits"
    compose = (Path(__file__).resolve().parents[3] / "docker-compose.yml").read_text(
        encoding="utf-8"
    )
    for service in ("backend", "cron"):
        block = _compose_service_block(compose, service)
        m = re.search(
            r"^\s+ALPHADECK_POLYGON_SPLITS_PATH: \$\{ALPHADECK_POLYGON_SPLITS_PATH:-([^}]*)\}",
            block,
            re.M,
        )
        assert m is not None, f"ALPHADECK_POLYGON_SPLITS_PATH is not passed to the {service}"
        assert m.group(1) == s.polygon_splits_path, f"{service}: {m.group(1)}"
    monkeypatch.setenv("ALPHADECK_POLYGON_SPLITS_PATH", "/v3/reference/splits")
    assert Settings().polygon_splits_path == "/v3/reference/splits"


def test_the_split_label_override_defaults_on_and_false_turns_it_off(monkeypatch):
    """W6-2 (decision W6-a): a Massive.com row labelled a stock dividend, under the distribution bound, is set aside
    even when a filing in its window mentions a split without a ratio. On by default; ``false`` restores W2-3's
    rule exactly. (Compose passes it to both services at this default: the dials test above.)"""
    var = "ALPHADECK_SPLIT_DISTRIBUTION_LABEL_OVERRIDES_ABSTAIN"
    monkeypatch.delenv(var, raising=False)
    assert Settings().split_distribution_label_overrides_abstain is True
    assert Settings.model_fields["split_distribution_label_overrides_abstain"].default is True
    monkeypatch.setenv(var, "false")
    assert Settings().split_distribution_label_overrides_abstain is False


def test_the_massive_reference_cap_defaults_to_five_and_compose_passes_it_to_both_services(
    monkeypatch,
):
    """W6-4: at most ``massive_reference_max_names`` Massive.com ticker-overview reads a night for the stale price
    rows (0 = none). Compose lists the environment explicitly (no ``env_file``), so the nightly (cron) and the Admin
    "Run daily now" pass (backend) read the dial only if both list it, each at the Settings default.
    """
    import re
    from pathlib import Path

    var = "ALPHADECK_MASSIVE_REFERENCE_MAX_NAMES"
    monkeypatch.delenv(var, raising=False)
    s = Settings()
    assert s.massive_reference_max_names == 5
    compose = (Path(__file__).resolve().parents[3] / "docker-compose.yml").read_text(
        encoding="utf-8"
    )
    for service in ("backend", "cron"):
        block = _compose_service_block(compose, service)
        found = re.findall(rf"^\s+{var}: \$\{{{var}:-([0-9]+)\}}", block, re.M)
        assert found == [str(s.massive_reference_max_names)], f"{service}: {found}"
    monkeypatch.setenv(var, "0")
    assert Settings().massive_reference_max_names == 0


def test_the_vendor_share_check_threshold_defaults_to_one_percent_and_compose_passes_it_to_both_services(
    monkeypatch,
):
    """The vendor share check: the percent gap past which the share count shown and Massive.com's count differ
    (``platform_values/vendor_check.py``). Compose lists the environment explicitly (no ``env_file``), so a
    container reads the dial only if its service lists it, each at the Settings default.
    """
    import re
    from pathlib import Path

    var = "ALPHADECK_VENDOR_SHARE_CHECK_THRESHOLD_PCT"
    monkeypatch.delenv(var, raising=False)
    s = Settings()
    assert s.vendor_share_check_threshold_pct == 1.0
    compose = (Path(__file__).resolve().parents[3] / "docker-compose.yml").read_text(
        encoding="utf-8"
    )
    for service in ("backend", "cron"):
        block = _compose_service_block(compose, service)
        found = re.findall(rf"^\s+{var}: \$\{{{var}:-([0-9.]+)\}}", block, re.M)
        assert [float(v) for v in found] == [
            s.vendor_share_check_threshold_pct
        ], f"{service}: {found}"
    monkeypatch.setenv(var, "0.5")
    assert Settings().vendor_share_check_threshold_pct == 0.5


def test_the_vendor_share_evidence_dials_default_to_20_and_7_and_compose_passes_them_to_both_services(
    monkeypatch,
):
    """The nightly Massive.com share read for the steward's queue (``pipeline/vendor_share_evidence.py``): at most
    ``vendor_share_evidence_max_names`` reads a night (0 = none), for companies with no reading in the last
    ``vendor_share_evidence_fresh_days`` days. Compose lists the environment explicitly (no ``env_file``), so the
    nightly (cron) and the Admin "Run daily now" pass (backend) read each dial only if both list it, each at the
    Settings default.
    """
    import re
    from pathlib import Path

    dials = {
        "ALPHADECK_VENDOR_SHARE_EVIDENCE_MAX_NAMES": ("vendor_share_evidence_max_names", 20),
        "ALPHADECK_VENDOR_SHARE_EVIDENCE_FRESH_DAYS": ("vendor_share_evidence_fresh_days", 7),
    }
    for var in dials:
        monkeypatch.delenv(var, raising=False)
    s = Settings()
    compose = (Path(__file__).resolve().parents[3] / "docker-compose.yml").read_text(
        encoding="utf-8"
    )
    for var, (field, default) in dials.items():
        assert getattr(s, field) == default
        for service in ("backend", "cron"):
            block = _compose_service_block(compose, service)
            found = re.findall(rf"^\s+{var}: \$\{{{var}:-([0-9]+)\}}", block, re.M)
            assert found == [str(default)], f"{service} {var}: {found}"
    monkeypatch.setenv("ALPHADECK_VENDOR_SHARE_EVIDENCE_MAX_NAMES", "0")
    monkeypatch.setenv("ALPHADECK_VENDOR_SHARE_EVIDENCE_FRESH_DAYS", "3")
    off = Settings()
    assert (off.vendor_share_evidence_max_names, off.vendor_share_evidence_fresh_days) == (0, 3)


def test_the_vendor_filing_search_cap_defaults_to_150_and_compose_passes_it_to_both_services(
    monkeypatch,
):
    """The vendor filing search (``pipeline/vendor_share_filing_search.py``): at most
    ``vendor_share_filing_search_max_names`` EDGAR full-text searches a run (0 = none). The weekly sweep runs on
    the cron and the Admin "Run daily now" pass on the backend, so both services list the dial, each at the
    Settings default.
    """
    import re
    from pathlib import Path

    var = "ALPHADECK_VENDOR_SHARE_FILING_SEARCH_MAX_NAMES"
    monkeypatch.delenv(var, raising=False)
    s = Settings()
    assert s.vendor_share_filing_search_max_names == 150
    compose = (Path(__file__).resolve().parents[3] / "docker-compose.yml").read_text(
        encoding="utf-8"
    )
    for service in ("backend", "cron"):
        block = _compose_service_block(compose, service)
        found = re.findall(rf"^\s+{var}: \$\{{{var}:-([0-9]+)\}}", block, re.M)
        assert [int(v) for v in found] == [150], f"{service}: {found}"
    monkeypatch.setenv(var, "0")
    assert Settings().vendor_share_filing_search_max_names == 0


def test_embedding_provider_and_voyage_key_defaults_and_compose_parity(monkeypatch):
    """Build Studio corpus embedder settings: blank provider auto-detects voyage -> openai -> none,
    VOYAGE_API_KEY is unprefixed (not captured by ALPHADECK_VOYAGE_API_KEY), and compose forwards
    both into backend and cron at their exact defaults."""
    import re
    from pathlib import Path

    monkeypatch.delenv("ALPHADECK_EMBEDDING_PROVIDER", raising=False)
    monkeypatch.delenv("VOYAGE_API_KEY", raising=False)
    monkeypatch.setenv("ALPHADECK_VOYAGE_API_KEY", "wrong-prefixed-key")
    s = Settings()
    assert s.embedding_provider == ""
    assert s.voyage_api_key == ""

    monkeypatch.setenv("ALPHADECK_EMBEDDING_PROVIDER", "voyage")
    monkeypatch.setenv("VOYAGE_API_KEY", "pa-test-key")
    s2 = Settings()
    assert s2.embedding_provider == "voyage"
    assert s2.voyage_api_key == "pa-test-key"

    compose = (Path(__file__).resolve().parents[3] / "docker-compose.yml").read_text(
        encoding="utf-8"
    )
    for service in ("backend", "cron"):
        block = _compose_service_block(compose, service)
        assert re.search(
            r"^\s+ALPHADECK_EMBEDDING_PROVIDER: \$\{ALPHADECK_EMBEDDING_PROVIDER:-\}",
            block,
            re.M,
        ), f"{service}: ALPHADECK_EMBEDDING_PROVIDER not forwarded at default ''"
        assert re.search(
            r"^\s+VOYAGE_API_KEY: \$\{VOYAGE_API_KEY:-\}",
            block,
            re.M,
        ), f"{service}: VOYAGE_API_KEY not forwarded at default ''"


def test_the_openai_provider_settings_defaults_and_compose_parity(monkeypatch):
    """The OpenAI-compatible LLM provider's settings: the base URL and ceiling field default to OpenAI's own,
    the key has its own prefixed name (never the embedder's OPENAI_API_KEY), and compose passes all three to the
    backend (where ANTHROPIC_API_KEY goes) at the Settings defaults."""
    import re
    from pathlib import Path

    for name in (
        "ALPHADECK_OPENAI_BASE_URL",
        "ALPHADECK_OPENAI_MAX_TOKENS_FIELD",
        "ALPHADECK_LLM_OPENAI_API_KEY",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "the-embedders-key")
    s = Settings()
    assert s.openai_base_url == "https://api.openai.com/v1"
    assert s.openai_max_tokens_field == "max_completion_tokens"
    assert s.llm_openai_api_key is None  # the embedder's variable is not this provider's key
    monkeypatch.setenv("ALPHADECK_LLM_OPENAI_API_KEY", "sk-right-var")
    monkeypatch.setenv("ALPHADECK_OPENAI_MAX_TOKENS_FIELD", "max_tokens")
    s2 = Settings()
    assert s2.llm_openai_api_key == "sk-right-var"
    assert s2.openai_max_tokens_field == "max_tokens"
    monkeypatch.setenv("ALPHADECK_OPENAI_MAX_TOKENS_FIELD", "max_output_tokens")
    with pytest.raises(ValueError):
        Settings()

    compose = (Path(__file__).resolve().parents[3] / "docker-compose.yml").read_text(
        encoding="utf-8"
    )
    block = _compose_service_block(compose, "backend")
    for line in (
        r"ALPHADECK_LLM_OPENAI_API_KEY: \$\{ALPHADECK_LLM_OPENAI_API_KEY:-\}",
        r"ALPHADECK_OPENAI_BASE_URL: \$\{ALPHADECK_OPENAI_BASE_URL:-https://api\.openai\.com/v1\}",
        r"ALPHADECK_OPENAI_MAX_TOKENS_FIELD: \$\{ALPHADECK_OPENAI_MAX_TOKENS_FIELD:-max_completion_tokens\}",
        r"ALPHADECK_OPENAI_REASONING_EFFORT: \$\{ALPHADECK_OPENAI_REASONING_EFFORT:-\}",
    ):
        assert re.search(r"^\s+" + line, block, re.M), f"backend: {line} not forwarded"


@pytest.mark.parametrize("value", [None, "", "  "])
def test_an_unset_or_empty_reasoning_effort_is_not_sent(monkeypatch, value):
    """Unset, or the "" compose passes when .env leaves it out, reads as None: the provider sends no field."""
    if value is None:
        monkeypatch.delenv("ALPHADECK_OPENAI_REASONING_EFFORT", raising=False)
    else:
        monkeypatch.setenv("ALPHADECK_OPENAI_REASONING_EFFORT", value)
    assert Settings().openai_reasoning_effort is None


@pytest.mark.parametrize("value", ["none", "minimal", "low", "xhigh", "max", "vendor_level-2"])
def test_a_reasoning_effort_token_is_accepted_as_given(monkeypatch, value):
    """Not a closed list: OpenAI's documented values pass, and so does a compatible server's own short token."""
    monkeypatch.setenv("ALPHADECK_OPENAI_REASONING_EFFORT", value)
    assert Settings().openai_reasoning_effort == value


@pytest.mark.parametrize("value", ["low effort", "none;", '"none"', "x" * 33])
def test_a_reasoning_effort_that_is_not_a_short_token_fails_at_load(monkeypatch, value):
    monkeypatch.setenv("ALPHADECK_OPENAI_REASONING_EFFORT", value)
    with pytest.raises(ValueError, match="ALPHADECK_OPENAI_REASONING_EFFORT"):
        Settings()


# Dials the LLM features read for a model call that are not a seam's model/max-tokens/timeout. Forwarded to the
# backend like the seam dials. research_web_search_tool is deliberately absent: it is code-coupled (its Settings
# comment), so it must never become an env flip.
_LLM_EXTRA_DIALS = (
    "llm_research_max_searches",  # llm/chain_decomposition.py, llm/blueprint.py
    "llm_research_cache_ttl_s",  # workbench/discovery_v2.py, app/routers/workbench.py
    "anthropic_base_url",  # llm/providers/anthropic.py
)


def _llm_dial_fields() -> list[str]:
    """Every Settings field an LLM seam reads, DERIVED from ``llm.seams.SEAMS`` (so a new seam cannot be added
    without forwarding its dials), plus the extra dials above."""
    from llm.seams import SEAMS

    fields = [f for seam in SEAMS.values() for f in (seam.model, seam.max_tokens, seam.timeout_s)]
    return fields + list(_LLM_EXTRA_DIALS)


def test_compose_forwards_every_llm_seam_dial_to_the_backend_at_the_settings_default(monkeypatch):
    """A Setting reaches a container only through its service's ``environment:`` list. Each seam's model, ceiling
    and timeout is listed in the backend's block with a fallback EQUAL to the Settings default (compose always
    injects, so a drifted fallback would silently change a seam), and none of them is on the cron (no LLM there).
    """
    import re
    from pathlib import Path

    compose = (Path(__file__).resolve().parents[3] / "docker-compose.yml").read_text(
        encoding="utf-8"
    )
    backend = _compose_service_block(compose, "backend")
    cron = _compose_service_block(compose, "cron")
    fields = _llm_dial_fields()
    assert len(fields) >= 3 * 5 + len(_LLM_EXTRA_DIALS)  # five seams today; a new one only adds
    for field in fields:
        monkeypatch.delenv(f"ALPHADECK_{field.upper()}", raising=False)
    s = Settings()
    for field in fields:
        var = f"ALPHADECK_{field.upper()}"
        m = re.search(rf"^\s+{var}: \$\{{{var}:-([^}}]*)\}}$", backend, re.M)
        assert m is not None, f"{var} is not passed to the backend in docker-compose.yml"
        default = getattr(s, field)
        got = m.group(1)
        if default is None:
            assert (
                got == ""
            ), f"{var}: compose fallback {got!r} for an unset (None) Settings default"
        elif isinstance(default, str):
            assert got == default, f"{var}: compose fallback {got!r} != Settings {default!r}"
        else:
            assert float(got) == default, f"{var}: compose fallback {got} != Settings {default}"
        assert var not in cron, f"{var} reached the cron, which makes no model call"
    assert "ALPHADECK_RESEARCH_WEB_SEARCH_TOOL" not in compose


def test_the_predecessor_link_relevance_window_defaults_to_four_years_and_compose_passes_it_to_both(
    monkeypatch,
):
    """S31 relevance rule 1: the window the nightly successor scan reads. The pass runs in the cron and in the
    backend's Run now, so compose passes it to BOTH with a fallback EQUAL to the Settings default.
    """
    import re
    from pathlib import Path

    monkeypatch.delenv("ALPHADECK_PREDECESSOR_LINK_RELEVANCE_DAYS", raising=False)
    assert Settings().predecessor_link_relevance_days == 1461
    compose = (Path(__file__).resolve().parents[3] / "docker-compose.yml").read_text(
        encoding="utf-8"
    )
    for service in ("backend", "cron"):
        block = _compose_service_block(compose, service)
        m = re.search(
            r"^\s+ALPHADECK_PREDECESSOR_LINK_RELEVANCE_DAYS: "
            r"\$\{ALPHADECK_PREDECESSOR_LINK_RELEVANCE_DAYS:-(\d+)\}",
            block,
            re.M,
        )
        assert (
            m is not None
        ), f"ALPHADECK_PREDECESSOR_LINK_RELEVANCE_DAYS is not passed to the {service}"
        assert int(m.group(1)) == 1461
