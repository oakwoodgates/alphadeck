"""The suite never runs with the host's vendor keys or model settings.

``tests/conftest.py`` removes them (``tests/host_env.py``) from the test process before any test runs. With a live
Massive.com key set on the host, a test that runs the daily pass (the split detector, the tape cross-check, the
reference reads) would otherwise send live requests on the one free-plan key prod's jobs share; with a model key
or base URL set, a test that builds a model client would reach, or answer from, whatever the host points at. A
test that needs one sets a fake itself (``monkeypatch.setenv``).
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from domain.settings import Settings
from tests.host_env import host_only, strip_host_env
from tests.source_tree import REPO


def test_no_test_process_sees_a_vendor_key_or_a_model_setting():
    assert host_only(os.environ) == []
    fresh = Settings()  # what any reader building its settings now would get
    assert fresh.polygon_api_key is None
    assert fresh.polygon_base == "https://api.polygon.io"
    assert fresh.anthropic_api_key is None and fresh.llm_openai_api_key is None
    assert fresh.anthropic_base_url is None


def test_a_planted_host_environment_is_stripped_and_the_rest_kept():
    kept = {
        "PATH": "/bin",
        "DATABASE_URL": "postgresql://h/alphadeck_test_x",
        "ALPHADECK_CRON_AT": "22:30",
        "ALPHADECK_TEST_MARKET_NOW": "2026-07-03T10:00:00-04:00",
    }
    planted = {
        "MASSIVE_API_KEY": "k",
        "Massive_Api_Key": "k",
        "ALPHADECK_POLYGON_BASE": "https://h",
        "ANTHROPIC_API_KEY": "k",
        "ANTHROPIC_AUTH_TOKEN": "t",
        "ANTHROPIC_BASE_URL": "https://h",
        "anthropic_custom_headers": "a: b",
        "OPENAI_API_KEY": "k",
        "ALPHADECK_ANTHROPIC_BASE_URL": "https://h",
        "ALPHADECK_OPENAI_BASE_URL": "https://h",
        "ALPHADECK_LLM_OPENAI_API_KEY": "k",
        "ALPHADECK_EMBEDDING_PROVIDER": "openai",
    }
    environ = {**kept, **planted}
    assert sorted(host_only(environ)) == sorted(planted)
    strip_host_env(environ)
    assert environ == kept


def test_compiled_tests_are_kept_and_never_in_the_checkout_when_the_host_forbids_bytecode():
    assert sys.dont_write_bytecode is False  # else every worker compiles every test module again
    if os.environ.get("PYTHONDONTWRITEBYTECODE"):
        assert sys.pycache_prefix is not None  # else they land beside the tests
    assert sys.pycache_prefix is None or not Path(sys.pycache_prefix).is_relative_to(REPO)
