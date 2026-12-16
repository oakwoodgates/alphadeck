"""Who is calling the tools: the scopes a request holds, set per request (hosted) or once at start.

Pure: no I/O, no tenant. The API's login picks the caller's workspace; this module only says which
tools a caller may list and call. ``CURRENT_PRINCIPAL`` is a ``ContextVar``, so two callers'
requests interleaved on one server never see each other's principal.
"""

from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass

READ = "read"
STEWARD = "steward"
KNOWN_SCOPES = frozenset({READ, STEWARD})


@dataclass(frozen=True)
class Principal:
    """The caller as the tool registry sees it: its scopes, and who it is (for logs; never a data filter)."""

    scopes: frozenset[str]
    subject: str | None
    client_id: str | None


def scopes_for_role(role: str | None) -> frozenset[str]:
    """``{"read"}`` for every user; plus ``"steward"`` for a ``super_admin``."""
    if role == "super_admin":
        return frozenset({READ, STEWARD})
    return frozenset({READ})


def steward_hidden(me: object) -> bool:
    """True when ``GET /auth/me`` shows a steward ACCOUNT whose own bearer lacks the steward scope: the Admin tools and
    recipes are then hidden, silently, unless the server says why. Reads ``account_role`` (the account's own role
    beside the bearer's capped ``role``); an older API without the field is never reported."""
    if not isinstance(me, dict) or me.get("account_role") != "super_admin":
        return False
    return STEWARD not in scopes_for_role(me.get("role"))


HIDDEN_WARNING = (
    "principal: this account is a steward but its token lacks the steward scope; the Admin tools and steward "
    "recipes are hidden. Use a token minted while the account is super_admin and granted steward, or sign in "
    "through the hosted connector."
)
HIDDEN_NOTE = (
    " This connection is signed in as a steward account whose token lacks the steward scope, so the Admin "
    "tools and the steward recipes are hidden: mint a new token in Settings > Agents (while signed in as the "
    "steward) or connect through the hosted /mcp sign-in."
)
# Hosted: the one connection serves many callers, so its instructions carry this fixed sentence instead.
HOSTED_NOTE = (
    " A steward's connection lists the Admin tools only when its token or sign-in carries the steward scope; a "
    "read-only token or a read-only grant lists the plain set even for a steward account."
)

DEFAULT_PRINCIPAL = Principal(frozenset({READ}), None, None)
CURRENT_PRINCIPAL: ContextVar[Principal | None] = ContextVar("alphadeck_principal", default=None)


def current() -> Principal:
    """The principal of the running request, else the plain default."""
    return CURRENT_PRINCIPAL.get() or DEFAULT_PRINCIPAL
