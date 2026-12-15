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
  says why runs later on the reporter's own thread, paced by a token bucket (``LOOKUP_BURST``, ``LOOKUP_REFILL_S``).
- **Bounded in the table.** Each report's dedupe key is the kind, a fixed phrase and at most one account id, and
  the writer keeps ONE row per key per hour (``n`` counts the repeats, in the database, across processes). So rows
  per hour are at most the kinds times their fixed phrases times (accounts + 1), whatever the request rate.
- **Once per trip.** A pause or a limit is reported when it trips (the failure that starts a pause, the request
  that fills a limit), never on every refused attempt after it. A ``/token`` error and a consent refusal are
  counted each time: their rows stay bounded as above, and the writes are one upsert at a time on the writer's
  single thread behind its bounded queue (``ops_issue.QUEUE_MAX``). A bearer refused at ``/mcp`` is coalesced per
  reason and user per hour, reported at the 1st, 10th, 100th, ... and with the hour's total when it ends.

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
UNKNOWN_TOKEN = "unknown token"  # looked up: not a token this server issued
NOT_VERIFIED = "not accepted"  # looked up: a known token with none of the reasons above
LOOKUP_SKIPPED = "not looked up (lookup budget spent)"
LOOKUP_FAILED = "lookup failed"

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


def mcp_token_refused(
    reason: str, user_id: UUID | None = None, *, seen: int = 1, final: bool = False
) -> None:
    """A bearer was refused at hosted ``/mcp``: ``reason`` is one of the fixed phrases above; ``user_id`` the
    token's owner when the token is a known one, else None. ``seen`` is how many such refusals this process counted
    this hour (``RefusalReporter`` reports at 1, 10, 100, ... and once more with the hour's final count).
    """
    noun = "refusal" if seen == 1 else "refusals"
    when = "in the hour" if final else "this hour so far"
    message = f"refused: {reason} ({seen} {noun} {when})"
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
LOOKUP_BURST = 5  # lookups the token bucket holds when full
LOOKUP_REFILL_S = 15.0  # then one lookup every 15 s: at most 5 + 240 an hour, one indexed read each
IDLE_WAKE_S = (
    30.0  # the worker wakes this often with no refusal, so an hour rolls (and is reported) on time
)
_REPORT_AT = frozenset({1, 10, 100, 1000, 10000, 100000})  # the in-hour counts that make a report

# the reporter ``app.main`` mounted (``mcp_refusal_hook``): the Issues tab reads its losses (``reporter_losses``)
_active: RefusalReporter | None = None


class RefusalReporter:
    """The fire-and-forget report of a bearer refused at hosted ``/mcp`` (``agent_tools.hosted`` calls it; that
    package may not import the database layer).

    ON THE REQUEST PATH (``__call__``): no I/O, no thread hop. The caller hands in the bearer's sha256 (never the
    bearer), the reason and the user when the verifier knew it; this puts the three on a bounded queue
    (``REFUSAL_QUEUE_MAX``) and returns. A full queue drops and counts (``dropped``).

    ON ONE DAEMON WORKER (started lazily): a refusal not yet explained is looked up BY HASH
    (``store.refusal_lookup``) on a short connection of its own, paced by a token bucket (``LOOKUP_BURST``, then
    one per ``LOOKUP_REFILL_S``), so a junk flood costs a few lookups and a real token arriving later is still
    explained. Each case has its own phrase: a known reason, ``unknown token``, ``not accepted`` (known, no
    reason), ``lookup failed`` (counted in ``lookup_failures``) and ``not looked up (lookup budget spent)``. Only a
    looked-up answer is cached by hash, and the cache is emptied every UTC hour: it holds at most one entry per
    lookup, so at most ``LOOKUP_BURST + 3600 / LOOKUP_REFILL_S`` entries.

    Refusals are COALESCED per (reason, user) per hour: a report goes to the issue log when that pair's count
    reaches 1, 10, 100, ...; when the hour rolls (the worker wakes every ``IDLE_WAKE_S`` even with no refusal),
    each pair whose last report is not its final count is reported once more with the hour's total. Never raises.
    """

    def __init__(
        self,
        connect: Callable[[], psycopg.Connection],
        *,
        autostart: bool = True,
        clock: Callable[[], datetime] | None = None,
        monotonic: Callable[[], float] = time.monotonic,
        burst: int = LOOKUP_BURST,
        refill_s: float = LOOKUP_REFILL_S,
        idle_s: float = IDLE_WAKE_S,
    ) -> None:
        self.connect = connect
        self.autostart = autostart
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.monotonic = monotonic
        self.burst = burst
        self.refill_s = refill_s
        self.idle_s = idle_s
        self._q: queue.Queue[tuple[str, str, str | None] | None] = queue.Queue(
            maxsize=REFUSAL_QUEUE_MAX
        )
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._pending = 0
        self._done = threading.Condition()
        self.dropped = 0
        self.lookups = 0
        self.lookup_failures = 0
        self._tokens = float(burst)
        self._filled_at = monotonic()
        self._hour: str | None = None
        self._answers: dict[str, tuple[str, UUID | None]] = {}
        self._counts: dict[tuple[str, UUID | None], int] = {}
        self._reported: dict[tuple[str, UUID | None], int] = {}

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

    def stop(self, timeout_s: float = 5.0) -> None:
        """Drain, then end the worker thread (tests). Never raises."""
        try:
            self.flush(timeout_s)
            t = self._thread
            if t is not None and t.is_alive():
                self._q.put(None, timeout=timeout_s)
                t.join(timeout_s)
        except Exception:  # noqa: BLE001
            pass

    def _drain(self) -> None:
        while True:
            try:
                item = self._q.get(timeout=self.idle_s)
            except queue.Empty:
                try:
                    self._roll()  # no refusal for a while: an ended hour is still reported on time
                except Exception as exc:  # noqa: BLE001
                    _log.warning("mcp refusal roll failed (%s)", type(exc).__name__)
                continue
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
        if hour == self._hour:
            return
        for (phrase, uid), n in self._counts.items():
            if self._reported.get((phrase, uid)) != n:  # the hour's real total, once
                mcp_token_refused(phrase, uid, seen=n, final=True)
        self._hour = hour
        self._answers.clear()
        self._counts.clear()
        self._reported.clear()

    def _take_lookup(self) -> bool:
        now = self.monotonic()
        self._tokens = min(
            float(self.burst), self._tokens + (now - self._filled_at) / self.refill_s
        )
        self._filled_at = now
        if self._tokens >= 1.0:
            self._tokens -= 1.0
            return True
        return False

    def _explain(self, token_sha256: str) -> tuple[str, UUID | None]:
        known = self._answers.get(token_sha256)
        if known is not None:
            return known
        if not self._take_lookup():
            return LOOKUP_SKIPPED, None
        self.lookups += 1
        try:
            from app.oauth import store  # the SQL store; no MCP SDK import

            conn = self.connect()
            try:
                row = store.refusal_lookup(conn, token_sha256)
                conn.rollback()
            finally:
                conn.close()
        except Exception as exc:  # noqa: BLE001 - counted, and said as its own phrase; never cached
            self.lookup_failures += 1
            _log.warning("mcp refusal lookup failed (%s)", type(exc).__name__)
            return LOOKUP_FAILED, None
        answer = mcp_refusal_reason(row)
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
            self._reported[key] = n
            mcp_token_refused(phrase, uid, seen=n)


def mcp_refusal_hook(connect: Callable[[], psycopg.Connection]) -> RefusalReporter:
    """The reporter ``app.main`` hands ``agent_tools.hosted`` (see ``RefusalReporter``); it is the one whose
    losses the Issues tab shows (``reporter_losses``)."""
    global _active
    _active = RefusalReporter(connect)
    return _active


def reporter_losses() -> tuple[int, int]:
    """``(dropped refusals, failed lookups)`` of the mounted ``/mcp`` refusal reporter since this process
    started; ``(0, 0)`` when none is mounted."""
    r = _active
    return (0, 0) if r is None else (int(r.dropped), int(r.lookup_failures))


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
    "LOOKUP_FAILED",
    "LOOKUP_SKIPPED",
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
    "reporter_losses",
    "signin_paused",
]
