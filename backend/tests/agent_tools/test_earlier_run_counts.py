"""``get_admin_status`` and ``get_onboarding`` say when the run they show is not the newest, and only then. The views
alone, over the synthetic payloads; no DB."""

from __future__ import annotations

from agent_tools.views.admin import status
from agent_tools.views.research import onboarding
from agent_tools.views.research.common import ResearchRequest
from tests.agent_tools import admin_fixtures as afx
from tests.agent_tools import research_fixtures as rfx

_AT = "2026-11-14T03:00:00+00:00"


def test_the_status_copies_each_count_only_when_there_is_one():
    body = afx.status()
    before = status.view(body, ResearchRequest())
    assert "runs_unreadable" not in before
    assert all("newer_unreadable" not in line for line in before["lines"].values())

    body["runs_unreadable"] = 1
    body["split_defects"]["newer_unreadable"] = 2
    body["editions_nightly"] = {"line": "x", "attention": False, "unsaved_at": _AT}
    reply = status.view(body, ResearchRequest())
    assert reply["runs_unreadable"] == 1 and reply["split_defects"]["newer_unreadable"] == 2
    assert reply["lines"]["editions_nightly"] == body["editions_nightly"]


def test_onboarding_copies_each_only_when_there_is_one():
    body = {**rfx.onboarding(), "runs_unreadable": 0, "unsaved_at": None}
    assert not {"runs_unreadable", "unsaved_at"} & set(onboarding.view(body, ResearchRequest()))
    body["runs_unreadable"] = 1
    assert onboarding.view(body, ResearchRequest())["runs_unreadable"] == 1
