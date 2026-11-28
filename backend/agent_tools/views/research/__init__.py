"""The research-stage tools' declared contracts: ``get_triage`` (TRIAGE), ``get_discovery`` and ``get_extract`` (SURFACE),
``get_onboarding`` (the staged cold-ingest queue), ``get_build_studio`` (Build Studio) and ``get_playbooks`` (Umbrella
Playbooks). Each view module names its sections and what each one needs; this module turns them into the ``Contract``
the shared check (``tool_args.check``) and the generic contract tests read. Pure: no I/O.
"""

from __future__ import annotations

from ...tool_args import Contract, Setting
from ...tool_args import contract as _contract
from . import build_studio, discovery, extract, onboarding, playbooks, triage

__all__ = ["CONTRACTS"]


def _status_rule(value: object) -> str | None:
    """The rule text when ``status`` is not one of the four placement statuses."""
    if value in discovery.STATUSES:
        return None
    return f"status must be one of: {', '.join(discovery.STATUSES)}."


def _sub_tier_rule(value: object) -> str | None:
    """The rule text when ``sub_tier`` is not one of the seven Build Studio inbox sub-tiers."""
    return None if value in build_studio.SUB_TIERS else build_studio.SUB_TIER_RULE


def _state_rule(value: object) -> str | None:
    """The rule text when ``state`` is not one of the six Build Studio candidate states."""
    return None if value in build_studio.STATES else build_studio.STATE_RULE


# the placements narrowed to one status: applied by the view, never sent to the API
STATUS = Setting(
    "status",
    "string",
    discovery.STATUSES,
    None,
    "narrows the default reply's placements",
    _status_rule,
)
SUB_TIER = Setting(
    "sub_tier",
    "string",
    build_studio.SUB_TIERS,
    None,
    "narrows the default reply's inbox candidates to one sub-tier",
    _sub_tier_rule,
)
STATE = Setting(
    "state",
    "string",
    build_studio.STATES,
    None,
    "narrows the default reply's candidates to one state",
    _state_rule,
)
INCLUDE_ARCHIVED = Setting(
    "include_archived",
    "boolean",
    (False, True),
    False,
    "include archived playbooks in the index",
)

CONTRACTS: dict[str, Contract] = {
    c.name: c
    for c in (
        _contract(
            "get_triage",
            True,
            triage.SECTIONS,
            ("segment", "t"),
            needs_text={"t": "t (a member's ticker from the default reply)"},
        ),
        _contract(
            "get_discovery",
            False,
            discovery.SECTIONS,
            ("run", "segment", "t"),
            (STATUS,),
        ),
        _contract("get_extract", False, extract.SECTIONS, ("thesis", "fact")),
        _contract("get_onboarding", False, onboarding.SECTIONS),
        _contract(
            "get_build_studio",
            True,
            build_studio.SECTIONS,
            ("t",),
            (SUB_TIER, STATE),
            needs_text={"t": "t (a candidate's ticker or company name)"},
        ),
        _contract(
            "get_playbooks",
            True,
            playbooks.SECTIONS,
            ("playbook", "t"),
            (INCLUDE_ARCHIVED,),
            needs_text={"t": "t (a company's ticker or name in the playbook universe)"},
        ),
    )
}
