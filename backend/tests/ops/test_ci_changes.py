"""``scripts/ci_changes.py``: CI path classification, run in-process with no git or network needed."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[3]
_SCRIPT = _REPO / "scripts" / "ci_changes.py"


@pytest.fixture(scope="module")
def cc():
    spec = importlib.util.spec_from_file_location("ci_changes", _SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["ci_changes"] = module
    spec.loader.exec_module(module)
    return module


def test_docs_only_skips_backend_frontend_and_ops(cc):
    assert cc.classify(["docs/OPERATIONS.md", "README.md", "AGENTS.md"]) == {
        "backend": False,
        "frontend": False,
        "ops": False,
    }


def test_agents_and_scripts_run_ops_only(cc):
    for path in (
        ".agents/roles/reviewer.md",
        ".agents/hooks.json",
        ".claude/agents/reviewer.md",
        "scripts/sync_agents.py",
        "backend/tests/ops/test_sync_agents.py",
    ):
        assert cc.classify([path]) == {"backend": False, "frontend": False, "ops": True}, path


def test_backend_non_app_runs_backend_only(cc):
    assert cc.classify(
        ["backend/signals/breakout_52w.py", "backend/tests/ops/test_sync_agents.py"]
    ) == {
        "backend": True,
        "frontend": False,
        "ops": False,
    }


def test_backend_app_or_openapi_runs_backend_and_frontend(cc):
    assert cc.classify(["backend/app/routers/theses.py"]) == {
        "backend": True,
        "frontend": True,
        "ops": False,
    }
    assert cc.classify(["backend/openapi.json"]) == {
        "backend": True,
        "frontend": True,
        "ops": False,
    }


def test_frontend_only_skips_backend_and_ops(cc):
    assert cc.classify(["frontend/src/App.tsx"]) == {
        "backend": False,
        "frontend": True,
        "ops": False,
    }


def test_nested_agents_md_does_not_trigger_backend_or_frontend(cc):
    assert cc.classify(
        ["backend/AGENTS.md", "backend/CLAUDE.md", "frontend/AGENTS.md", "frontend/CLAUDE.md"]
    ) == {"backend": False, "frontend": False, "ops": False}


@pytest.mark.parametrize(
    "path",
    [
        ".github/workflows/ci.yml",
        "scripts/ci_changes.py",
        "scripts/pytest_shard.py",
        "docker-compose.prod.yml",
    ],
)
def test_ci_meta_and_compose_trigger_both_full_suites(cc, path):
    assert cc.classify([path]) == {"backend": True, "frontend": True, "ops": False}


def test_nginx_config_triggers_backend_and_frontend(cc):
    assert cc.classify(["infra/nginx.conf"]) == {
        "backend": True,
        "frontend": True,
        "ops": False,
    }


def test_cli_outputs_github_output_lines(cc, capsys):
    assert cc.main(["--all"]) == 0
    assert capsys.readouterr().out == "backend=true\nfrontend=true\nops=false\n"

    assert cc.main(["--files", "scripts\\agent_hooks.py"]) == 0
    assert capsys.readouterr().out == "backend=false\nfrontend=false\nops=true\n"
