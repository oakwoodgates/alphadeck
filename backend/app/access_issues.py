"""Sign-in and access events for the steward's issue log (``db/ops_issue.py``, area ``access``), decided here.

Every caller passes a fixed phrase and, at most, the id of the account an attempt named; this module turns it into
one ``ops_issue.report`` call. The rules (docs/AUTH.md, "Sign-in protections"):

- **Never typed text.** No email, password, token, code, secret, client id or URL ever reaches a report. A failed
  sign-in names the account's id when the typed address matches one; otherwise its subject is the literal
  ``"unknown address"``. The client's network address is not stored either: the throttles key on the raw address
  (an IPv6 caller's /64), which is personal data.
- **Only enqueue.** ``ops_issue.report`` validates, bounds and queues in microseconds and never raises, so a report
  costs a request nothing measurable, and a known and an unknown address take the same call.
- **Bounded in the table.** Each report's dedupe key is the kind, a fixed phrase and at most one account id, and
  the writer keeps ONE row per key per hour (``n`` counts the repeats, in the database, across processes). So rows
  per hour are at most the kinds times their fixed phrases times (accounts + 1), whatever the request rate.
- **Once per trip.** A pause or a limit is reported when it trips (the failure that starts a pause, the request
  that fills a limit), never on every refused attempt after it. A refusal with no pause behind it (a bearer at
  ``/mcp``, a ``/token`` error, a consent) is counted each time: its rows stay bounded as above, and the writes are
  one upsert at a time on the writer's single thread behind its bounded queue (``ops_issue.QUEUE_MAX``).

``db.ops_issue`` imports only psycopg and ``db.session``; importing this module opens nothing.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any
from uuid import UUID

import psycopg

from db import ops_issue

_log = logging.getLogger("app.access_issues")

UNKNOWN_ADDRESS = "unknown address"

# app sign-in limits (``app_signin_limit``): which one filled
AUTHORIZE_PER_ADDRESS = "sign-in requests per address"
AUTHORIZE_PER_HOUR = "sign-in requests per hour"
REGISTER_PER_ADDRESS = "registrations per address"
REGISTER_PER_DAY = "registrations per day"

# why a bearer was refused at /mcp (``mcp_token_refused``)
WRONG_AUDIENCE = "issued for another resource"
REVOKED = "revoked"
EXPIRED = "expired"
ACCOUNT_DISABLED = "account disabled"
UNKNOWN_TOKEN = "unknown token"
NOT_VERIFIED = "not accepted"

# why a consent could not be answered (``app_consent_failed``)
CONSENT_UNKNOWN = "unknown request"
CONSENT_ANSWERED = "already answered"
CONSENT_GONE = "expired or app disabled"

# who changed an account (``password_reset``, ``account_disabled``, ``account_enabled``)
BY_STEWARD = "by a steward"
BY_CLI = "by the users CLI"

# the RFC 6749 token error codes, the only ones stored; anything else is "other"
TOKEN_ERRORS = frozenset(
    {
        "invalid_request",
        "invalid_client",
        "invalid_grant",
        "unauthorized_client",
        "unsupported_grant_type",
        "invalid_scope",
    }
)


def signin_paused(user_id: UUID | None) -> None:
    """A sign-in address was paused (``auth.record_failure`` on the failure that tripped it). ``user_id`` is the
    account the last attempt's address matched, else None (then the subject is ``"unknown address"``).
    """
    ops_issue.report(
        "signin_paused",
        user_id=user_id,
        subject=None if user_id is not None else UNKNOWN_ADDRESS,
        message="sign-in from one network address paused after repeated failures",
    )


def password_change_paused(user_id: UUID) -> None:
    """One account's current-password checks from one address were paused (change-password, email change)."""
    ops_issue.report(
        "password_change_paused",
        user_id=user_id,
        message="current-password checks paused after repeated wrong passwords",
    )


def app_signin_limit(which: str) -> None:
    """An OAuth limit filled: ``which`` is one of the four fixed phrases above."""
    ops_issue.report("app_signin_limit", subject=which, message=f"limit reached: {which}")


def mcp_token_refused(reason: str, user_id: UUID | None = None) -> None:
    """A bearer was refused at hosted ``/mcp``: ``reason`` is one of the fixed phrases above; ``user_id`` the
    token's owner when the token is a known one, else None."""
    ops_issue.report(
        "mcp_token_refused",
        user_id=user_id,
        subject=reason,
        message=f"refused: {reason}",
    )


def mcp_refusal_reason(row: dict[str, Any] | None) -> tuple[str, UUID | None]:
    """The fixed phrase and the user for a refused bearer, from ``oauth.store.refusal_lookup``'s row (None: the
    token is not one this server issued). A disabled account wins, then revoked, then expired; a known token with
    none of those (the system token, a reply the door could not give) is ``"not accepted"``."""
    if row is None:
        return UNKNOWN_TOKEN, None
    uid = row["user_id"]
    if row["disabled"]:
        return ACCOUNT_DISABLED, uid
    if row["revoked"]:
        return REVOKED, uid
    if row["expired"]:
        return EXPIRED, uid
    return NOT_VERIFIED, uid


def mcp_refusal_hook(
    connect: Callable[[], psycopg.Connection],
) -> Callable[[str, str, str | None], None]:
    """The hook ``app.main`` hands ``agent_tools.hosted`` (which may not import the database layer): for a bearer
    the login door did not accept, one read-only lookup on a short connection of its own says why; for a bearer
    issued for another resource the verifier already knows the user. Runs on a worker thread; never raises. The
    token is looked up by its sha256 and never kept."""

    def hook(token: str, reason: str, subject: str | None) -> None:
        try:
            if reason == "wrong_audience":
                mcp_token_refused(WRONG_AUDIENCE, _uuid_or_none(subject))
                return
            from app.oauth import store  # the SQL store; no MCP SDK import

            conn = connect()
            try:
                row = store.refusal_lookup(conn, token)
                conn.rollback()
            finally:
                conn.close()
            phrase, uid = mcp_refusal_reason(row)
            mcp_token_refused(phrase, uid)
        except (
            Exception
        ) as exc:  # noqa: BLE001 - the lookup failed: still count the refusal, unexplained
            _log.warning("mcp refusal lookup failed (%s)", type(exc).__name__)
            mcp_token_refused(NOT_VERIFIED, None)

    return hook


def _uuid_or_none(value: str | None) -> UUID | None:
    try:
        return UUID(str(value)) if value else None
    except ValueError:
        return None


def app_token_failed(error: str | None) -> None:
    """``/token`` answered an error: the RFC error code when it is a standard one, else ``"other"``."""
    code = error if error in TOKEN_ERRORS else "other"
    ops_issue.report("app_token_failed", subject=code, message=f"token request failed: {code}")


def app_consent_failed(reason: str, user_id: UUID) -> None:
    """The consent page could not answer a sign-in request for the signed-in ``user_id``."""
    ops_issue.report(
        "app_consent_failed", user_id=user_id, subject=reason, message=f"consent: {reason}"
    )


def account_event(kind: str, user_id: UUID, by: str, *, now: bool = False) -> None:
    """A password reset or an account disabled or enabled (``kind``) on ``user_id``, ``by`` a steward or the CLI.
    ``now`` writes synchronously (a one-shot CLI exits right after)."""
    write = ops_issue.report_now if now else ops_issue.report
    write(kind, user_id=user_id, subject=by, message=by)


__all__ = [
    "ACCOUNT_DISABLED",
    "AUTHORIZE_PER_ADDRESS",
    "AUTHORIZE_PER_HOUR",
    "BY_CLI",
    "BY_STEWARD",
    "CONSENT_ANSWERED",
    "CONSENT_GONE",
    "CONSENT_UNKNOWN",
    "EXPIRED",
    "NOT_VERIFIED",
    "REGISTER_PER_ADDRESS",
    "REGISTER_PER_DAY",
    "REVOKED",
    "TOKEN_ERRORS",
    "UNKNOWN_ADDRESS",
    "UNKNOWN_TOKEN",
    "WRONG_AUDIENCE",
    "account_event",
    "app_consent_failed",
    "app_signin_limit",
    "app_token_failed",
    "mcp_refusal_hook",
    "mcp_refusal_reason",
    "mcp_token_refused",
    "password_change_paused",
    "signin_paused",
]
