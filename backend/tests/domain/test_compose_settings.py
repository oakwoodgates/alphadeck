"""Every Setting reaches a container, or is named here as one that does not.

Compose passes an explicit ``environment:`` list, so a Setting no service lists silently keeps its
default whatever ``.env`` says. Three checks: each ``Settings`` field is passed by
``docker-compose.yml`` or listed in ``NOT_PASSED``; with an empty ``.env`` each service's settings
equal the code defaults; and each variable an ``.env`` template offers reaches a compose file or is
listed in ``HOST_ONLY``. Not covered: which of the two services reads a field, and a variable the
code reads outside ``Settings``.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from domain.settings import Settings

_REPO = Path(__file__).resolve().parents[3]
_SERVICES = ("backend", "cron")

# Fields no service passes: the code default holds in every container. Passing one means moving it
# out of this list, into docker-compose.yml and its doc's Settings table.
NOT_PASSED: frozenset[str] = frozenset(
    {
        # tied to code, or set by the image build
        "image_sha",
        "prompt_reload",
        "research_web_search_tool",
        # hashed into the editions fingerprint
        "price_settle_time",
        # in-process job and lock timings
        "backup_job_finished_ttl_s",
        "backup_job_running_ttl_s",
        "daily_job_finished_ttl_s",
        "daily_job_running_ttl_s",
        "draft_job_running_ttl_s",
        "ingest_job_finished_ttl_s",
        "ingest_job_running_ttl_s",
        "ingest_lock_request_wait_s",
        "ingest_lock_wait_s",
        "repair_lock_wait_s",
        # backups
        "backup_keep",
        "backup_labeled_keep",
        "backup_labeled_max_age_days",
        "backup_stale_hours",
        "backup_timeout_s",
        # monitor thresholds and feed policies
        "benchmark_restate_window",
        "freeze_completed_floor",
        "fund_shares_stale_days",
        "insider_amendment_review_horizon_days",
        "price_feed_cross_class_adopt",
        "tape_closed_after_days",
        "tape_closed_before_days",
        "tape_stale_days",
        # the onboarding job's dials
        "onboard_batch_budget_s",
        "onboard_batch_max_names",
        "onboard_daily_max_names",
        "onboard_fast_lane_max",
        "onboard_max_attempts",
        "onboard_nightly_max_names",
        "onboard_nightly_window_days",
        "onboard_stalled_after_h",
        "onboard_window_after_min",
        "onboard_window_before_min",
        # discovery
        "discovery_degraded_ratio",
        "discovery_max_workers",
        # source hosts, per-client rates and HTTP timeouts
        "edgar_rate_per_sec",
        "globalx_funds_base",
        "http_timeout_s",
        "openfigi_url",
        "polygon_base",
        "sec_archives_base",
        "sec_browse_edgar_url",
        "sec_company_tickers_mf_url",
        "sec_company_tickers_url",
        "sec_daily_index_base",
        "sec_data_base",
        "stockanalysis_base",
        "stooq_base",
        "usaspending_api_base",
        "usaspending_award_url_base",
        "usaspending_rate_per_sec",
        "usaspending_timeout_s",
        "yahoo_chart_base",
    }
)

# Offered in an .env template for something other than a container; the template says so.
HOST_ONLY: frozenset[str] = frozenset(
    {
        "ALPHADECK_OPS_TOKEN",  # scripts/deploy.sh
        "DATABASE_URL",  # a host process; the containers' own is fixed
        "FORK_SLOT",  # scripts/fork.sh
        "ALPHADECK_SEC_DATA_BASE",
        "ALPHADECK_SEC_ARCHIVES_BASE",
        "ALPHADECK_SEC_COMPANY_TICKERS_URL",
        "ALPHADECK_STOOQ_BASE",
        "ALPHADECK_YAHOO_CHART_BASE",
        "ALPHADECK_OPENFIGI_URL",
        "ALPHADECK_USASPENDING_API_BASE",
        "ALPHADECK_USASPENDING_AWARD_URL_BASE",
        "ALPHADECK_EDGAR_RATE_PER_SEC",
        "ALPHADECK_USASPENDING_RATE_PER_SEC",
        "ALPHADECK_HTTP_TIMEOUT_S",
        "ALPHADECK_USASPENDING_TIMEOUT_S",
    }
)


def _env_names(field: str) -> list[str]:
    alias = Settings.model_fields[field].validation_alias
    if alias is None:
        return [f"ALPHADECK_{field.upper()}"]
    return [alias] if isinstance(alias, str) else [str(c) for c in alias.choices]


def _service_env(service: str) -> dict[str, str]:
    """One service's ``environment:`` in docker-compose.yml, each value as written."""
    text = (_REPO / "docker-compose.yml").read_text(encoding="utf-8")
    block = re.search(rf"^  {service}:\n(.*?)(?=^  [a-z]+:\n|^[a-z]+:\n|\Z)", text, re.M | re.S)
    assert block is not None, f"no service {service} in docker-compose.yml"
    env = re.search(r"^    environment:\n((?:^ {6}.*\n|^\s*\n)+)", block.group(1), re.M)
    assert env is not None, f"no environment: list on {service}"
    pairs = re.findall(r"^ {6}([A-Z][A-Z0-9_]*): (.*?)(?:\s+#.*)?$", env.group(1), re.M)
    return dict(pairs)


def _with_empty_dotenv(value: str) -> str:
    """The value compose injects when ``.env`` sets nothing: each ``${NAME:-fallback}`` its fallback."""
    return re.sub(r"\$\{[A-Z0-9_]+:-([^}]*)\}", r"\1", value)


def test_every_setting_reaches_a_container_or_is_listed_as_not_passed():
    passed = {name for s in _SERVICES for name in _service_env(s)}
    unreached = {f for f in Settings.model_fields if not passed & set(_env_names(f))}
    assert unreached - NOT_PASSED == set(), (
        "no compose service passes these, so .env cannot set them: add each to its service's "
        "environment: list in docker-compose.yml, or to NOT_PASSED"
    )
    assert NOT_PASSED - unreached == set(), "listed in NOT_PASSED but passed, or no such Setting"


@pytest.mark.parametrize("service", _SERVICES)
def test_an_empty_dotenv_leaves_every_setting_at_its_code_default(service, monkeypatch):
    for field in Settings.model_fields:
        for name in _env_names(field):
            monkeypatch.delenv(name, raising=False)
    defaults = Settings()
    env = _service_env(service)
    read = [f for f in Settings.model_fields if set(_env_names(f)) & set(env)]
    assert len(read) > 20  # the parse found the list
    for name, value in env.items():
        monkeypatch.setenv(name, _with_empty_dotenv(value))
    injected = Settings()
    drifted = {
        f: (getattr(injected, f), getattr(defaults, f))
        for f in read
        # the in-network address, never the host default; "" and None both read as no value
        if f != "database_url" and (getattr(injected, f) or None) != (getattr(defaults, f) or None)
    }
    assert drifted == {}, f"{service}: (compose fallback, code default) differ"


def test_every_variable_an_env_template_offers_reaches_a_compose_file():
    compose = "\n".join(p.read_text(encoding="utf-8") for p in _REPO.glob("docker-compose*.yml"))
    used = set(re.findall(r"\$\{([A-Z][A-Z0-9_]*)", compose))
    offered = {
        name
        for template in (".env.example", ".env.sig.example", ".env.fork.example")
        for name in re.findall(
            r"^(?:# )?([A-Z][A-Z0-9_]*)=",
            (_REPO / template).read_text(encoding="utf-8"),
            re.M,
        )
    }
    assert offered - used - HOST_ONLY == set(), "offered in an .env template, read by no container"
    assert HOST_ONLY & used == set(), "listed in HOST_ONLY but a compose file reads it"


def test_a_blank_default_edition_means_the_newest_and_zero_pins_the_record(monkeypatch):
    var = "ALPHADECK_SCOREBOARD_DEFAULT_EDITION"
    for blank in ("", "  "):
        monkeypatch.setenv(var, blank)
        assert Settings().scoreboard_default_edition is None
    monkeypatch.setenv(var, "0")
    assert Settings().scoreboard_default_edition == 0


def test_the_settings_an_operator_sets_reach_the_service_that_reads_them():
    backend, cron = (_service_env(s) for s in _SERVICES)
    for name in (
        "ALPHADECK_CRON_STATEMENT_TIMEOUT_S",
        "ALPHADECK_SCOREBOARD_EXCLUDE_LATE",
    ):
        assert name in backend and name in cron, name
    for name in (
        "ALPHADECK_REQUIRE_UA",
        "ALPHADECK_SCOREBOARD_DEFAULT_EDITION",
        "ALPHADECK_SESSION_IDLE_DAYS",
        "OPENFIGI_API_KEY",
    ):
        assert name in backend, name
