"""Sign-in and access events for the steward's issue log (``db/ops_issue.py``, area ``access``), decided here.

Every caller passes a fixed phrase and, at most, the id of the account an attempt named; this module turns it into
one ``ops_issue.report`` call. The rules (docs/AUTH.md, "Sign-in protections"):

- **Never typed text.** No email, password, token, code, secret, client id or URL ever reaches a report. A failed
  sign-in names the account's id when the typed address matches one; otherwise its subject is the literal
  ``"unknown address"``. The client's network address is not stored either: the throttles key on the raw address
  (an IPv6 caller's /64), which is personal data.
- **Only enqueue.** ``ops_issue.report`` validates, bounds and queues in microseconds and never raises, so a report
  costs a request nothing measurable, and a known and an unknown address take the same call. A bearer refused at
  ``/mcp`` costs the request one sha256 and one bounded-queue put (``RefusalReporter``); the database lookup that
  says why runs later on the reporter's own thread, at most ``LOOKUPS_PER_HOUR`` an hour.
- **Bounded in the table.** Each report's dedupe key is the kind, a fixed phrase and at most one account id, and
  the writer keeps ONE row per key per hour (``n`` counts the repeats, in the database, across processes). So rows
  per hour are at most the kinds times their fixed phrases times (accounts + 1), whatever the request rate.
- **Once per trip.** A pause or a limit is reported when it trips (the failure that starts a pause, the request
  that fills a limit), never on every refused attempt after it. A ``/token`` error and a consent refusal are
  counted each time: their rows stay bounded as above, and the writes are one upsert at a time on the writer's
  single thread behind its bounded queue (``ops_issue.QUEUE_MAX``). A bearer refused at ``/mcp`` is coalesced per
  reason and user per hour and reported at the 1st, 10th, 100th, ... (``RefusalReporter``).

``db.ops_issue`` imports only psycopg and ``db.session``; importing this module opens nothing.
"""

from __future__ import annotations

import logging
import queue
import threading
import time
from collections.abc import Callable
from datetime import datetime, timezone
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


def mcp_token_refused(reason: str, user_id: UUID | None = None, *, seen: int = 1) -> None:
    """A bearer was refused at hosted ``/mcp``: ``reason`` is one of the fixed phrases above; ``user_id`` the
    token's owner when the token is a known one, else None; ``seen`` how many such refusals this process counted
    this hour (``RefusalReporter`` reports at 1, 10, 100, ...)."""
    message = f"refused: {reason}" if seen <= 1 else f"refused: {reason} ({seen} this hour)"
    ops_issue.report("mcp_token_refused", user_id=user_id, subject=reason, message=message)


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


# The /mcp refusal reporter's bounds (``RefusalReporter``)
REFUSAL_QUEUE_MAX = (
    1000  # refusals waiting for the worker; a full queue drops (counted in ``dropped``)
)
LOOKUPS_PER_HOUR = (
    20  # database lookups per process per UTC hour; past it a refusal is "not accepted"
)
_REPORT_AT = (
    1,
    10,
    100,
    1000,
    10000,
    100000,
)  # the in-hour counts that make a report (a log scale)


class RefusalReporter:
    """The fire-and-forget report of a bearer refused at hosted ``/mcp`` (``agent_tools.hosted`` calls it; that
    package may not import the database layer).

    ON THE REQUEST PATH (``__call__``): no I/O, no thread hop, no lock wait past a dict update. The caller hands
    in the bearer's sha256 (never the bearer), the refusal reason and the user when the verifier knew it; this
    puts the three on a bounded queue (``REFUSAL_QUEUE_MAX``) and returns. A full queue drops and counts.

    ON ONE DAEMON WORKER (started lazily): a refusal not yet explained is looked up BY HASH
    (``store.refusal_lookup``) on a short connection of its own, at most ``LOOKUPS_PER_HOUR`` per UTC hour (a hash
    seen this hour reuses its answer); past the budget it is "not accepted", unexplained. Then refusals are
    COALESCED per (reason, user) per hour in memory: a report goes to the issue log only when that pair's count
    this hour reaches 1, 10, 100, ... (``_REPORT_AT``), its message naming the count. So a flood of junk bearers
    costs at most the lookup budget and a handful of reports, and never fills the issue log's shared queue.
    Never raises."""

    def __init__(
        self,
        connect: Callable[[], psycopg.Connection],
        *,
        autostart: bool = True,
        lookups_per_hour: int = LOOKUPS_PER_HOUR,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.connect = connect
        self.autostart = autostart
        self.lookups_per_hour = lookups_per_hour
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self._q: queue.Queue[tuple[str, str, str | None] | None] = queue.Queue(
            maxsize=REFUSAL_QUEUE_MAX
        )
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._pending = 0
        self._done = threading.Condition()
        self.dropped = 0
        self.lookups = 0
        self._hour: str | None = None
        self._hour_lookups = 0
        self._answers: dict[str, tuple[str, UUID | None]] = {}
        self._counts: dict[tuple[str, UUID | None], int] = {}

    # --- the request path ---------------------------------------------------------------------------------------

    def __call__(self, token_sha256: str, reason: str, subject: str | None) -> None:
        try:
            with self._done:
                self._pending += 1
            try:
                self._q.put_nowait((token_sha256, reason, subject))
            except queue.Full:
                with self._done:
                    self._pending -= 1
                    self.dropped += 1
                    self._done.notify_all()
                return
            if self.autostart:
                self.start()
        except Exception:  # noqa: BLE001 - a report never costs the request
            pass

    # --- the worker -----------------------------------------------------------------------------------------------

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        with self._lock:
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(
                    target=self._drain, name="mcp-refusal-reporter", daemon=True
                )
                self._thread.start()

    def flush(self, timeout_s: float = 10.0) -> bool:
        """Wait for the queue to drain (tests); True when it did."""
        if self._pending:
            self.start()
        deadline = time.monotonic() + timeout_s
        with self._done:
            while self._pending:
                left = deadline - time.monotonic()
                if left <= 0:
                    return False
                self._done.wait(left)
        return True

    def _drain(self) -> None:
        while True:
            item = self._q.get()
            if item is None:
                return
            try:
                self._handle(*item)
            except Exception as exc:  # noqa: BLE001 - the worker never dies
                _log.warning("mcp refusal report failed (%s)", type(exc).__name__)
            finally:
                with self._done:
                    self._pending -= 1
                    self._done.notify_all()

    def _roll(self) -> None:
        hour = self.clock().strftime("%Y-%m-%dT%H")
        if hour != self._hour:
            self._hour, self._hour_lookups = hour, 0
            self._answers.clear()
            self._counts.clear()

    def _explain(self, token_sha256: str) -> tuple[str, UUID | None]:
        known = self._answers.get(token_sha256)
        if known is not None:
            return known
        if self._hour_lookups >= self.lookups_per_hour:
            return NOT_VERIFIED, None
        self._hour_lookups += 1
        self.lookups += 1
        try:
            from app.oauth import store  # the SQL store; no MCP SDK import

            conn = self.connect()
            try:
                row = store.refusal_lookup(conn, token_sha256)
                conn.rollback()
            finally:
                conn.close()
            answer = mcp_refusal_reason(row)
        except (
            Exception
        ) as exc:  # noqa: BLE001 - the lookup failed: still count the refusal, unexplained
            _log.warning("mcp refusal lookup failed (%s)", type(exc).__name__)
            answer = (NOT_VERIFIED, None)
        self._answers[token_sha256] = answer
        return answer

    def _handle(self, token_sha256: str, reason: str, subject: str | None) -> None:
        self._roll()
        if reason == "wrong_audience":
            phrase, uid = WRONG_AUDIENCE, _uuid_or_none(subject)
        else:
            phrase, uid = self._explain(token_sha256)
        key = (phrase, uid)
        n = self._counts.get(key, 0) + 1
        self._counts[key] = n
        if n in _REPORT_AT:
            mcp_token_refused(phrase, uid, seen=n)


def mcp_refusal_hook(connect: Callable[[], psycopg.Connection]) -> RefusalReporter:
    """The reporter ``app.main`` hands ``agent_tools.hosted`` (see ``RefusalReporter``)."""
    return RefusalReporter(connect)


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
    "RefusalReporter",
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
