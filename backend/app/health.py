"""The ``/health`` payload and the boot-visibility guard for the SEC User-Agent.

Pure functions (no database), called by the route and the app lifespan. Fail-open by default: a
missing ``ALPHADECK_USER_AGENT`` does not stop boot, but logs an ERROR and marks ``/health``
degraded so the gap shows at boot rather than at the first EDGAR call. ``ALPHADECK_REQUIRE_UA=true``
makes it fail-closed.
"""

from __future__ import annotations

import logging

from pydantic import BaseModel, Field

_log = logging.getLogger("alphadeck.health")


class HealthResponse(BaseModel):
    """The ``/health`` body. ``status`` is ``"ok"`` or ``"degraded"``; ``degraded`` maps each degraded
    subsystem to a short reason (empty when healthy). The compose healthcheck only needs the HTTP 200 —
    ``degraded`` is a body flag an operator or agent can SEE, never a failed check (fail-open)."""

    status: str = "ok"
    degraded: dict[str, str] = Field(default_factory=dict)


def _user_agent_missing(user_agent: str | None) -> bool:
    """True when the SEC User-Agent is unset or blank (whitespace-only counts as missing)."""
    return user_agent is None or not user_agent.strip()


def compute_health(user_agent: str | None) -> HealthResponse:
    """The ``/health`` payload for the given User-Agent. Degraded (but still HTTP 200) when UA is missing."""
    degraded: dict[str, str] = {}
    if _user_agent_missing(user_agent):
        degraded["user_agent"] = "missing"
    return HealthResponse(status="degraded" if degraded else "ok", degraded=degraded)


def enforce_boot_visibility(user_agent: str | None, *, require_ua: bool) -> None:
    """Log an ERROR at boot when the User-Agent is missing or blank; with ``require_ua`` also raise,
    so the process exits. Reads no environment: the caller passes the resolved values."""
    if not _user_agent_missing(user_agent):
        return
    _log.error(
        "ALPHADECK_USER_AGENT is missing/empty — live SEC/EDGAR pulls will be SKIPPED (fail-open). "
        "Set it in the root .env (see .env.example). Set ALPHADECK_REQUIRE_UA=true to refuse boot instead."
    )
    if require_ua:
        raise RuntimeError(
            "ALPHADECK_REQUIRE_UA=true and ALPHADECK_USER_AGENT is missing/empty — refusing to boot."
        )
