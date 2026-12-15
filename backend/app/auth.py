"""The login door (auth PR 1b, docs/AUTH.md): users, server-side sessions, API tokens, and the two gate dependencies.

Four principals reach the API:

* **session** — a browser sign-in. ``POST /auth/login`` mints a random token, stores only its sha256 in
  ``user_session`` and hands the token to the browser in the ``alphadeck_session`` cookie (HttpOnly, SameSite=Lax).
  Idle expiry ``session_idle_days`` slides forward on use (at most once per ``_TOUCH_EVERY``), for the server-side
  row and the browser's cookie alike: the response that slid the row re-issues the cookie (``app.session_cookie``).
* **token** — ``Authorization: Bearer <token>`` against ``api_token`` (sha256 only), minted on the Settings page or
  by ``python -m pipeline.users token create``: the MCP agent tools, the deploy script's probes, curl. A token with
  stored ``scopes`` (every Settings token, the CLI's default, every token older than migration 0214) is READ-ONLY:
  it follows the oauth token's two rules below. A token whose ``scopes`` are NULL (the CLI's ``--write``) carries
  its user's full role.
* **oauth** — ``Authorization: Bearer <token>`` against ``oauth_access_token`` (sha256 only): an app the user
  connected through our OAuth sign-in (docs/CONNECTORS.md). Two rules, both here in the gate and shared with a
  read-only personal token (``restricted_may``, ``capped_role``): a bearer without the ``write`` scope (none
  carries it yet) answers 403 on every request that is not GET / HEAD / OPTIONS, and the role is ``super_admin``
  only when the user is one AND the bearer carries ``steward``. It never reaches ``/account`` or
  ``/auth/change-password`` (an agent never manages the account it reads for).
* **system** — the ``ALPHADECK_SYSTEM_TOKEN`` env secret (the cron's dashboard warm-up). It can only READ:
  ``GET`` under ``/dashboards/``, ``/clock`` and ``/health``; anything else answers 403.

``require_user`` is mounted on every router (``app/main.py``), never inside a handler, so an unauthenticated
request answers 401 before FastAPI validates a single parameter. ``require_super_admin`` (the data steward: Admin,
Backtest, the shared-master writes) is ``require_user`` + the role, else 403.

Each user has one WORKSPACE (``app_user.workspace_id``, a ``kind='workspace'`` tenant): the caller's workspace is
where their theses, calls and ratified facts live (docs/TENANT_SCOPES.md). The functions below are the same ones ``pipeline.users`` (the CLI) calls; the caller owns the
transaction everywhere except the gate itself (see ``require_user``).
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
import uuid
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Literal
from uuid import UUID

import psycopg
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from fastapi import Depends, HTTPException, Request, Response

from app import access_issues
from app.db_conn import get_conn
from app.throttle import FailureLockout, Reservation
from domain.settings import get_settings

SESSION_COOKIE = "alphadeck_session"
# Where the gate leaves the cookie value on ``request.state`` when the session's idle deadline slid, for
# ``app.session_cookie.SlidingSessionCookie`` to re-issue the cookie on that response.
SESSION_SLID_STATE = "session_cookie_slid"
ROLES = ("user", "super_admin")
MIN_PASSWORD_LEN = 12
# `last_seen_at` / `last_used_at` (and the sliding idle deadline) are written at most this often per session or
# token, so a page that fires twenty reads costs one UPDATE, not twenty.
_TOUCH_EVERY = timedelta(minutes=5)

Principal = Literal["session", "token", "oauth", "system"]

# The scopes a caller holds (docs/CONNECTORS.md): a user's session and full personal tokens hold their role's
# (``read``, plus ``steward`` for a super admin); an OAuth token holds what the user granted the app; a read-only
# personal token holds its stored scopes, capped by the role; the system token holds ``read``. ``write`` is the
# scope a non-GET request would need from a restricted bearer: none carries it in this phase.
READ_SCOPE = "read"
STEWARD_SCOPE = "steward"
WRITE_SCOPE = "write"
# What a read-only personal token may hold (migration 0214's check): ``read`` always, ``steward`` for a super admin.
TOKEN_SCOPES = frozenset({READ_SCOPE, STEWARD_SCOPE})
_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def scopes_for_role(role: str) -> frozenset[str]:
    """``{"read"}``, plus ``"steward"`` for a ``super_admin`` (``agent_tools.principal.scopes_for_role``'s rule)."""
    return (
        frozenset({READ_SCOPE, STEWARD_SCOPE}) if role == "super_admin" else frozenset({READ_SCOPE})
    )


def capped_role(role: str, scopes: frozenset[str]) -> str:
    """A restricted bearer's role: ``super_admin`` only when the user is one AND the bearer carries ``steward``,
    else ``user``. The scopes are a ceiling, never a grant above the user's role."""
    return "super_admin" if role == "super_admin" and STEWARD_SCOPE in scopes else "user"


# argon2id with the library's current defaults (RFC 9106 low-memory profile). The PHC string carries its own
# parameters, so a later change of defaults still verifies old hashes. Nothing re-hashes an old one: no code calls
# the library's `check_needs_rehash`, so a hash keeps the parameters it was made with until its password changes.
_HASHER = PasswordHasher()
_DUMMY_HASH: str | None = None


@dataclass(frozen=True)
class CurrentUser:
    """The caller, as every gated route sees it."""

    id: UUID
    email: str
    display_name: str
    role: str
    workspace_id: UUID
    principal: Principal
    # empty = the role's own scopes (filled in below): only a restricted bearer states its own
    scopes: frozenset[str] = frozenset()
    # the connected app, for an ``oauth`` principal only
    client_id: str | None = None
    # the resource an ``oauth`` token was issued for (RFC 8707): the hosted ``/mcp`` endpoint refuses any other
    resource: str | None = None
    # a restricted bearer (every OAuth access token, a read-only personal token): ``restricted_may`` applies
    restricted: bool = False
    # the account's OWN role, before a restricted bearer's cap (``capped_role``); None = same as ``role``
    account_role: str | None = None

    def __post_init__(self) -> None:
        if not self.scopes:
            object.__setattr__(
                self,
                "scopes",
                (
                    frozenset({READ_SCOPE})
                    if self.principal == "system"
                    else scopes_for_role(self.role)
                ),
            )

    @property
    def is_super_admin(self) -> bool:
        return self.role == "super_admin"


# The system principal: no row in app_user, a fixed nil id, a plain user's role, and NO workspace of its own:
# ``workspace_id`` is the nil UUID, a placeholder that names no tenant and is never read (``app.deps.get_workspace``
# answers a system request from the ``X-Alphadeck-Workspace`` header instead, so the cron's warm-up names one
# workspace per request).
SYSTEM_USER = CurrentUser(
    id=UUID(int=0),
    email="system",
    display_name="system",
    role="user",
    workspace_id=UUID(int=0),
    principal="system",
)


# --- hashing + tokens -------------------------------------------------------------------------------------------


class PasswordCheckBusy(Exception):
    """Every password-check slot stayed taken for ``password_check_wait_s``: the route answers 503."""


_slot_lock = threading.Lock()
_slot_sem: threading.BoundedSemaphore | None = None
_slot_cap = 0


@contextmanager
def password_check_slot() -> Iterator[None]:
    """Hold one of the ``password_check_concurrency`` slots for an argon2 hash or verify (security PR 5, D7): each
    costs ~64 MB and real CPU, so a flood of sign-ins must not run them all at once. Waits at most
    ``password_check_wait_s``, then raises ``PasswordCheckBusy``. A cap of 0 means no cap."""
    global _slot_sem, _slot_cap
    s = get_settings()
    cap = s.password_check_concurrency
    if cap <= 0:
        yield
        return
    with _slot_lock:
        if _slot_sem is None or _slot_cap != cap:
            _slot_sem, _slot_cap = threading.BoundedSemaphore(cap), cap
        sem = _slot_sem
    if not sem.acquire(timeout=max(0.0, s.password_check_wait_s)):
        raise PasswordCheckBusy()
    try:
        yield
    finally:
        sem.release()


def hash_password(password: str) -> str:
    """An argon2id PHC string for ``password`` (in a password-check slot)."""
    with password_check_slot():
        return _HASHER.hash(password)


def _verify(password_hash: str, password: str) -> bool:
    try:
        return _HASHER.verify(password_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def verify_password(password_hash: str, password: str) -> bool:
    """True when ``password`` matches ``password_hash``; False on a mismatch or an unreadable hash (in a
    password-check slot)."""
    with password_check_slot():
        return _verify(password_hash, password)


def _dummy_verify(password: str) -> None:
    """Spend one real argon2 verify on a throwaway hash, so an unknown email costs the same time as a wrong
    password and the response time does not reveal whether an account exists (in a password-check slot).
    """
    global _DUMMY_HASH
    with password_check_slot():
        if _DUMMY_HASH is None:
            _DUMMY_HASH = _HASHER.hash(secrets.token_urlsafe(16))
        _verify(_DUMMY_HASH, password)


def new_token() -> str:
    """A fresh 256-bit random token (session cookie or API token)."""
    return secrets.token_urlsafe(32)


def token_hash(token: str) -> str:
    """What the database stores for a token: its sha256, hex."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def check_new_password(password: str) -> None:
    """The one password rule: at least ``MIN_PASSWORD_LEN`` characters. Raises ``ValueError``."""
    if len(password) < MIN_PASSWORD_LEN:
        raise ValueError(f"a password needs at least {MIN_PASSWORD_LEN} characters")


def check_email(email: str) -> str:
    """The one email rule: trimmed, non-empty, with an ``@``. Returns the trimmed email; raises ``ValueError``."""
    email = email.strip()
    if not email or "@" not in email:
        raise ValueError("an email address is required")
    return email


def check_display_name(display_name: str) -> str:
    """The one display-name rule: trimmed and non-empty. Returns the trimmed name; raises ``ValueError``."""
    display_name = display_name.strip()
    if not display_name:
        raise ValueError("a display name is required")
    return display_name


# --- users -------------------------------------------------------------------------------------------------------


def _user_from_row(row: dict[str, Any], principal: Principal) -> CurrentUser:
    return CurrentUser(
        id=row["id"],
        email=row["email"],
        display_name=row["display_name"],
        role=row["role"],
        workspace_id=row["workspace_id"],
        principal=principal,
    )


def find_user_by_email(conn: psycopg.Connection, email: str) -> dict[str, Any] | None:
    """The ``app_user`` row for ``email`` (case-insensitive), or None."""
    with conn.cursor() as cur:
        cur.execute("SELECT * FROM app_user WHERE lower(email) = lower(%s)", (email.strip(),))
        return cur.fetchone()


def find_user_by_id(
    conn: psycopg.Connection, user_id: UUID, *, for_update: bool = False
) -> dict[str, Any] | None:
    """The CURRENT ``app_user`` row for ``user_id``, or None. ``for_update`` locks the row until the caller's
    transaction ends, so a decision made on it (``PUT /account/profile``: is the email a change?) still holds when
    the same transaction writes. Never decide on the gate's ``CurrentUser``: it was read, and committed, before the
    route ran. The lock is ``FOR NO KEY UPDATE``: it conflicts with itself and with any UPDATE of the row (so two
    profile writes still queue), but not with the ``FOR KEY SHARE`` a foreign-key insert takes, so a sign-in for
    the same user is not blocked while a password check holds the row."""
    sql = "SELECT * FROM app_user WHERE id = %s" + (" FOR NO KEY UPDATE" if for_update else "")
    with conn.cursor() as cur:
        cur.execute(sql, (user_id,))
        return cur.fetchone()


def create_user(
    conn: psycopg.Connection,
    *,
    email: str,
    display_name: str,
    password: str,
    role: str = "user",
    workspace_id: UUID,
) -> UUID:
    """Insert one user. Refuses (``ValueError``) a second user with the same email, case-insensitively — it never
    overwrites. ``workspace_id`` must name a ``kind='workspace'`` tenant (migration 0078's ``app_user`` trigger
    refuses the data tenant) and is REQUIRED: no default attaches a user to anyone's workspace. The caller commits.
    """
    if role not in ROLES:
        raise ValueError(f"role must be one of {ROLES}")
    email = check_email(email)
    display_name = check_display_name(display_name)
    check_new_password(password)
    if find_user_by_email(conn, email) is not None:
        raise ValueError(f"a user with email {email!r} already exists")
    uid = uuid.uuid4()
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO app_user (id, email, display_name, password_hash, role, workspace_id) "
            "VALUES (%s, %s, %s, %s, %s, %s)",
            (uid, email, display_name, hash_password(password), role, workspace_id),
        )
    return uid


def update_profile(
    conn: psycopg.Connection, user_id: UUID, *, display_name: str, email: str
) -> dict[str, Any]:
    """Change a user's display name and email (the Settings page's Profile tab). The rules are ``create_user``'s
    (``check_display_name``, ``check_email``; ``ValueError``). Another user's email, case-insensitively, raises
    ``psycopg.errors.UniqueViolation`` from the ``lower(email)`` index (the route answers 409; no pre-check that
    could race); changing only the case of your own email is allowed. Sessions and tokens are untouched (the
    session is the cookie, not the email). Returns the updated ``app_user`` row. The caller commits.
    """
    email = check_email(email)
    display_name = check_display_name(display_name)
    with conn.cursor() as cur:
        cur.execute(
            "UPDATE app_user SET email = %s, display_name = %s WHERE id = %s RETURNING *",
            (email, display_name, user_id),
        )
        row = cur.fetchone()
    if row is None:
        raise ValueError("no such user")
    return row


def set_password(conn: psycopg.Connection, user_id: UUID, password: str) -> None:
    """Replace a user's password hash (the rule applies). The caller commits."""
    check_new_password(password)
    with conn.cursor() as cur:
        cur.execute(
            "UPDATE app_user SET password_hash = %s WHERE id = %s",
            (hash_password(password), user_id),
        )


# The refusal when a change would leave nobody able to steward the data (``set_role``, ``set_disabled``).
LAST_SUPER_ADMIN = "this would leave no enabled super admin; promote another user first"


class LastSuperAdmin(ValueError):
    """A role change or a disable that would leave no enabled ``super_admin``: refused (``LAST_SUPER_ADMIN``)."""


def _enabled_super_admins(cur: psycopg.Cursor) -> int:
    cur.execute(
        "SELECT count(*) AS n FROM app_user WHERE role = 'super_admin' AND disabled_at IS NULL"
    )
    row = cur.fetchone()
    return int(row["n"]) if row else 0


def _keeping_a_super_admin(
    conn: psycopg.Connection, change: Callable[[psycopg.Cursor], object]
) -> None:
    """Run ``change`` with every ``super_admin`` row locked (``FOR UPDATE``, so two concurrent demotions cannot each
    see the other as the one that remains), then raise ``LastSuperAdmin`` if it took the count of ENABLED super
    admins from some to none. The caller owns the transaction and rolls back on the refusal."""
    with conn.cursor() as cur:
        cur.execute("SELECT id FROM app_user WHERE role = 'super_admin' FOR UPDATE")
        before = _enabled_super_admins(cur)
        change(cur)
        if before > 0 and _enabled_super_admins(cur) == 0:
            raise LastSuperAdmin(LAST_SUPER_ADMIN)


def set_role(conn: psycopg.Connection, user_id: UUID, role: str) -> None:
    """Set a user's role (``user`` or ``super_admin``). Refuses (``LastSuperAdmin``) a change that would leave no
    enabled super admin. It takes effect on the user's next request: the gate reads the role on every request, for a
    session and a token alike. The caller commits (or rolls back on a refusal)."""
    if role not in ROLES:
        raise ValueError(f"role must be one of {ROLES}")
    _keeping_a_super_admin(
        conn,
        lambda cur: cur.execute("UPDATE app_user SET role = %s WHERE id = %s", (role, user_id)),
    )


def set_disabled(conn: psycopg.Connection, user_id: UUID, disabled: bool) -> None:
    """Disable (stamp ``disabled_at``) or re-enable (clear it) a user. A disabled user's sessions and tokens stop
    working at once — the gate checks ``disabled_at`` on every request. Refuses (``LastSuperAdmin``) to disable the
    last enabled super admin. The caller commits."""
    if disabled:
        _keeping_a_super_admin(
            conn,
            lambda cur: cur.execute(
                "UPDATE app_user SET disabled_at = now() WHERE id = %s AND disabled_at IS NULL",
                (user_id,),
            ),
        )
    else:
        with conn.cursor() as cur:
            cur.execute("UPDATE app_user SET disabled_at = NULL WHERE id = %s", (user_id,))


# --- sessions ----------------------------------------------------------------------------------------------------


def create_session(conn: psycopg.Connection, user_id: UUID) -> str:
    """Mint a session for ``user_id``; returns the token (the cookie value). Only its hash is stored."""
    token = new_token()
    idle = timedelta(days=get_settings().session_idle_days)
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO user_session (id, user_id, token_hash, expires_at) VALUES (%s, %s, %s, now() + %s)",
            (uuid.uuid4(), user_id, token_hash(token), idle),
        )
    return token


def session_cookie_header(token: str) -> str:
    """The ``Set-Cookie`` value for a session cookie holding ``token``: the ONE place its name, flags and lifetime
    are written (HttpOnly, SameSite=Lax, Path=/, no Domain, Secure per ``cookie_secure``, ``max_age`` the idle
    expiry). Sign-in sets it and a response that slid the session's deadline sets it again, identical but for the
    fresh ``max_age``."""
    s = get_settings()
    carrier = Response()
    carrier.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=s.session_idle_days * 86400,
        path="/",
        httponly=True,
        samesite="lax",
        secure=s.cookie_secure,
    )
    return carrier.headers["set-cookie"]


def revoke_session(conn: psycopg.Connection, token: str) -> None:
    """Revoke the session this cookie value names (a no-op when it names none). The caller commits."""
    with conn.cursor() as cur:
        cur.execute(
            "UPDATE user_session SET revoked_at = now() WHERE token_hash = %s AND revoked_at IS NULL",
            (token_hash(token),),
        )


def revoke_other_sessions(conn: psycopg.Connection, user_id: UUID, keep_token: str | None) -> int:
    """Revoke every live session of ``user_id`` except the one ``keep_token`` names. Returns how many."""
    keep = token_hash(keep_token) if keep_token else ""
    with conn.cursor() as cur:
        cur.execute(
            "UPDATE user_session SET revoked_at = now() "
            "WHERE user_id = %s AND revoked_at IS NULL AND token_hash <> %s",
            (user_id, keep),
        )
        return cur.rowcount


# --- API tokens --------------------------------------------------------------------------------------------------


def _check_token_scopes(
    conn: psycopg.Connection, user_id: UUID, scopes: Iterable[str]
) -> list[str]:
    """A read-only token's scopes, sorted, or ``ValueError``: ``read`` is required, nothing outside
    ``TOKEN_SCOPES``, and ``steward`` only for a super admin."""
    held = frozenset(scopes)
    if READ_SCOPE not in held:
        raise ValueError("a read-only token needs the read scope")
    if not held <= TOKEN_SCOPES:
        raise ValueError(f"a token's scopes are {READ_SCOPE} and {STEWARD_SCOPE} only")
    if STEWARD_SCOPE in held:
        with conn.cursor() as cur:
            cur.execute("SELECT role FROM app_user WHERE id = %s", (user_id,))
            row = cur.fetchone()
        if row is None or row["role"] != "super_admin":
            raise ValueError("only a super admin's token can hold the steward scope")
    return sorted(held)


def create_api_token(
    conn: psycopg.Connection,
    user_id: UUID,
    name: str,
    *,
    scopes: Iterable[str] | None = None,
) -> tuple[UUID, str]:
    """Mint a named bearer token for ``user_id``; returns ``(id, token)``. ``scopes`` None mints a FULL token (the
    user's role, and it can change things: the CLI's ``--write``); a set mints a READ-ONLY token holding exactly
    those scopes (``read``, plus ``steward`` only for a super admin; ``ValueError`` otherwise). The token is shown
    once and only its hash is stored. The caller commits."""
    if not name.strip():
        raise ValueError("a token name is required")
    stored = None if scopes is None else _check_token_scopes(conn, user_id, scopes)
    token = new_token()
    tid = uuid.uuid4()
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO api_token (id, user_id, name, token_hash, scopes) VALUES (%s, %s, %s, %s, %s)",
            (tid, user_id, name.strip(), token_hash(token), stored),
        )
    return tid, token


def list_api_tokens(conn: psycopg.Connection, user_id: UUID) -> list[dict[str, Any]]:
    """``user_id``'s API tokens (never a hash): live ones first, then revoked, newest first within each.
    ``scopes`` is None for a full token, else the read-only token's scopes."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT id, name, scopes, created_at, last_used_at, revoked_at FROM api_token "
            "WHERE user_id = %s "
            "ORDER BY (revoked_at IS NOT NULL), created_at DESC, id",
            (user_id,),
        )
        return list(cur.fetchall())


def count_live_api_tokens(conn: psycopg.Connection, user_id: UUID) -> int:
    """How many of ``user_id``'s API tokens are not revoked."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT count(*) AS n FROM api_token WHERE user_id = %s AND revoked_at IS NULL",
            (user_id,),
        )
        return cur.fetchone()["n"]


def get_api_token(conn: psycopg.Connection, token_id: UUID) -> dict[str, Any] | None:
    """One API token's row by id (never its hash), or None. The caller checks ``user_id`` before acting on it."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT id, user_id, name, scopes, created_at, last_used_at, revoked_at FROM api_token "
            "WHERE id = %s",
            (token_id,),
        )
        return cur.fetchone()


def revoke_api_token(conn: psycopg.Connection, token_id: UUID) -> bool:
    """Revoke one API token by id. True when a live token was revoked. The caller commits."""
    with conn.cursor() as cur:
        cur.execute(
            "UPDATE api_token SET revoked_at = now() WHERE id = %s AND revoked_at IS NULL",
            (token_id,),
        )
        return cur.rowcount == 1


# --- the password throttles (in-process, like the draft-job registry) ---------------------------------------------
# Failed sign-ins are counted per client ADDRESS (``app.client_address``), whatever email is typed (security PR 5,
# D3): changing the email cannot dodge it, and a failure from one address can never pause a real user signing in
# from another. ``login_max_failures`` inside ``login_window_s`` pauses that address for ``login_lockout_s`` (a
# short pause, not a hard lockout). A success does NOT clear the count: otherwise an attacker holding any account
# could sign in after every four guesses and never be paused; a real user who mistyped is unaffected, because the
# count simply ages out. Memory is bounded (``app.throttle``): aged-out addresses are forgotten.
#
# An attempt is RESERVED before the argon2 check (``begin_attempt``) and ended after it: a wrong pair counts it
# (``record_failure``), anything else gives it back (a success, so D3 holds; a 503 "busy"; an error). Counted
# failures plus attempts still in flight never pass ``login_max_failures``, so a parallel burst gets no more
# guesses than the limit; the cost is that a burst of honest sign-ins from one address can see a 429 while the
# others are still being checked.
#
# A wrong CURRENT password at ``/auth/change-password`` is counted the same way and with the same three settings,
# in its own counter, per user AND client address (``password_change_key``). Per user alone, whoever holds a stolen
# session could keep the owner paused for ever, and changing the password is how the owner ends that session; per
# address alone, one user's failures would pause every other user behind the same address. The cost: a thief who
# can change address gets ``login_max_failures`` guesses per window from each one.

_logins = FailureLockout()
_password_changes = FailureLockout()


def throttle_key(client_address: str) -> str:
    """The login throttle's key: the client address (an IPv6 caller's /64), from ``app.client_address``."""
    return client_address


def password_change_key(user_id: UUID, client_address: str) -> str:
    """The change-password throttle's key: the signed-in user and the client address, together."""
    return f"{user_id}|{client_address}"


def is_locked_out(key: str, *, now: float | None = None) -> bool:
    return _logins.is_locked_out(key, now=now)


def _begin(throttle: FailureLockout, key: str, now: float | None) -> Reservation | None:
    s = get_settings()
    return throttle.begin(
        key, max_failures=s.login_max_failures, window_s=s.login_window_s, now=now
    )


def _fail(
    throttle: FailureLockout, key: str, attempt: Reservation | None, now: float | None
) -> bool:
    s = get_settings()
    return throttle.fail(
        key,
        attempt,
        max_failures=s.login_max_failures,
        window_s=s.login_window_s,
        lockout_s=s.login_lockout_s,
        now=now,
    )


def begin_attempt(key: str, *, now: float | None = None) -> Reservation | None:
    """Reserve one sign-in attempt for ``key`` before the password check, or None when the address is paused or
    its failures and attempts in flight already reach ``login_max_failures`` (429). End it with
    ``record_failure(key, attempt)`` on a wrong pair; leaving the ``with`` block gives it back otherwise.
    """
    return _begin(_logins, key, now)


def record_failure(
    key: str,
    attempt: Reservation | None = None,
    *,
    user_id: UUID | None = None,
    now: float | None = None,
) -> None:
    """Count one failed sign-in from ``key`` (the reserved ``attempt``, else a new event);
    ``login_max_failures`` inside ``login_window_s`` pauses the address for ``login_lockout_s``. The failure that
    starts a pause is reported to the issue log (``access_issues.signin_paused``: ``user_id`` is the account the
    typed address matched, None for an unknown one; never the typed text). Known and unknown addresses take this
    same path, and the report only enqueues."""
    if _fail(_logins, key, attempt, now):
        access_issues.signin_paused(user_id)


def begin_password_change(key: str, *, now: float | None = None) -> Reservation | None:
    """``begin_attempt`` for the change-password throttle (``password_change_key``)."""
    return _begin(_password_changes, key, now)


def record_password_change_failure(
    key: str,
    attempt: Reservation | None = None,
    *,
    user_id: UUID | None = None,
    now: float | None = None,
) -> None:
    """Count one wrong current password for ``key``; the same limits and pause as a failed sign-in. The failure
    that starts a pause is reported for ``user_id`` (``access_issues.password_change_paused``)."""
    if _fail(_password_changes, key, attempt, now) and user_id is not None:
        access_issues.password_change_paused(user_id)


def throttle_size() -> int:
    """How many keys the two password throttles remember (their memory bound, tests)."""
    return len(_logins) + len(_password_changes)


def reset_throttle() -> None:
    """Forget every failure, attempt and pause, sign-in and change-password alike (tests)."""
    _logins.reset()
    _password_changes.reset()


# --- the gate ----------------------------------------------------------------------------------------------------

_UNAUTHORIZED = HTTPException(
    status_code=401, detail="sign in required", headers={"WWW-Authenticate": "Bearer"}
)


def _session_user(conn: psycopg.Connection, token: str) -> tuple[CurrentUser, bool] | None:
    """The live session ``token`` names, as ``(user, slid)``, or None. ``slid`` is True when this call moved the
    row's idle deadline forward (at most once per ``_TOUCH_EVERY``): the browser's cookie then slides with it.
    """
    slid = False
    with conn.cursor() as cur:
        cur.execute(
            "SELECT u.*, s.id AS session_id, s.last_seen_at AS session_last_seen "
            "FROM user_session s JOIN app_user u ON u.id = s.user_id "
            "WHERE s.token_hash = %s AND s.revoked_at IS NULL AND s.expires_at > now() "
            "AND u.disabled_at IS NULL",
            (token_hash(token),),
        )
        row = cur.fetchone()
        if row is None:
            return None
        if row["session_last_seen"] < datetime.now(timezone.utc) - _TOUCH_EVERY:
            cur.execute(
                "UPDATE user_session SET last_seen_at = now(), expires_at = now() + %s "
                "WHERE id = %s AND revoked_at IS NULL",
                (timedelta(days=get_settings().session_idle_days), row["session_id"]),
            )
            slid = cur.rowcount == 1
    return _user_from_row(row, "session"), slid


def _token_user(conn: psycopg.Connection, token: str) -> CurrentUser | None:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT u.*, t.id AS token_id, t.last_used_at AS token_last_used, t.scopes AS token_scopes "
            "FROM api_token t JOIN app_user u ON u.id = t.user_id "
            "WHERE t.token_hash = %s AND t.revoked_at IS NULL AND u.disabled_at IS NULL",
            (token_hash(token),),
        )
        row = cur.fetchone()
        if row is None:
            return None
        last = row["token_last_used"]
        if last is None or last < datetime.now(timezone.utc) - _TOUCH_EVERY:
            cur.execute(
                "UPDATE api_token SET last_used_at = now() WHERE id = %s", (row["token_id"],)
            )
    # a full token (scopes NULL): its user's role, exactly as before migration 0214
    if row["token_scopes"] is None:
        return _user_from_row(row, "token")
    # a read-only token: its stored scopes, never above its user's role (a demoted steward's token reads as a user)
    held = frozenset(row["token_scopes"]) & scopes_for_role(row["role"])
    return CurrentUser(
        id=row["id"],
        email=row["email"],
        display_name=row["display_name"],
        role=capped_role(row["role"], held),
        account_role=row["role"],
        workspace_id=row["workspace_id"],
        principal="token",
        scopes=held,
        restricted=True,
    )


def _oauth_user(conn: psycopg.Connection, token: str) -> CurrentUser | None:
    """The bearer as a live OAuth access token (``app.oauth.store.gate_lookup``), with its two rules' inputs: the
    token's scopes (capped by the grant's current scopes and the user's current role), and the role capped by
    them."""
    from app.oauth import store as oauth_store  # no MCP SDK import: the store is plain SQL

    row = oauth_store.gate_lookup(conn, token)
    if row is None:
        return None
    scopes = (
        frozenset(row["oauth_scopes"])
        & frozenset(row["oauth_grant_scopes"])
        & scopes_for_role(row["role"])
    )
    return CurrentUser(
        id=row["id"],
        email=row["email"],
        display_name=row["display_name"],
        role=capped_role(row["role"], scopes),
        account_role=row["role"],
        workspace_id=row["workspace_id"],
        principal="oauth",
        scopes=scopes,
        client_id=row["oauth_client_id"],
        resource=row["oauth_resource"],
        restricted=True,
    )


def _nouns(principal: str) -> tuple[str, str]:
    """How a restricted bearer's refusals name it: an OAuth access token is a connected app."""
    if principal == "oauth":
        return "a connected app", "this connected app"
    return "a read-only token", "this token"


def account_refusal(principal: str) -> str:
    """The 403 detail when a restricted bearer reaches ``/account`` or ``/auth/change-password``."""
    return f"{_nouns(principal)[0]} cannot manage your account"


def restricted_may(method: str, path: str, scopes: frozenset[str], principal: str) -> str | None:
    """Why a RESTRICTED bearer (an OAuth access token or a read-only personal token, ``principal`` naming which)
    may NOT make this request (the 403 detail), or None when it may. One rule for both kinds: without ``write`` it
    reads only (none carries ``write`` yet); it never manages the account."""
    if path == "/account" or path.startswith("/account/") or path == "/auth/change-password":
        return account_refusal(principal)
    if method.upper() not in _SAFE_METHODS and WRITE_SCOPE not in scopes:
        return f"{_nouns(principal)[1]} can only read"
    return None


def _bearer(request: Request) -> str | None:
    raw = request.headers.get("authorization")
    if not raw:
        return None
    scheme, _, value = raw.partition(" ")
    if scheme.lower() != "bearer" or not value.strip():
        return None
    return value.strip()


def system_may(method: str, path: str) -> bool:
    """What the system token may reach: GET under /dashboards/, /clock and /health. Nothing else."""
    if method.upper() != "GET":
        return False
    return path.startswith("/dashboards/") or path in ("/clock", "/health")


def require_user(request: Request, conn: psycopg.Connection = Depends(get_conn)) -> CurrentUser:
    """The gate on every router: the session cookie, else a bearer API token, else a bearer OAuth access token,
    else the system token; else 401. A restricted bearer (every OAuth token, a read-only personal token) answers
    403 on any request ``restricted_may`` refuses.

    The gate ENDS the transaction it opened (``commit``): its own reads and the occasional ``last_seen_at`` /
    ``last_used_at`` touch are committed before the route runs, so the route starts on an idle connection exactly
    as it did before the gate existed (a route's ``with conn.transaction()`` stays a top-level transaction, never a
    savepoint inside the gate's read).

    When a session's idle deadline slid, the gate notes the cookie value on ``request.state`` and
    ``app.session_cookie`` re-issues the cookie on the response. Only a session does: no bearer sets it.
    """
    try:
        cookie = request.cookies.get(SESSION_COOKIE)
        if cookie:
            found = _session_user(conn, cookie)
            if found is not None:
                user, slid = found
                if slid:
                    setattr(request.state, SESSION_SLID_STATE, cookie)
                return user
        bearer = _bearer(request)
        if bearer:
            user = _token_user(conn, bearer)
            if user is None:
                user = _oauth_user(conn, bearer)
            if user is not None:
                if user.restricted:
                    refused = restricted_may(
                        request.method, request.url.path, user.scopes, user.principal
                    )
                    if refused is not None:
                        raise HTTPException(status_code=403, detail=refused)
                return user
            system = get_settings().system_token
            if system and hmac.compare_digest(bearer.encode("utf-8"), system.encode("utf-8")):
                if not system_may(request.method, request.url.path):
                    raise HTTPException(
                        status_code=403, detail="the system token can only read dashboards"
                    )
                return SYSTEM_USER
        raise _UNAUTHORIZED
    finally:
        conn.commit()


def require_super_admin(user: CurrentUser = Depends(require_user)) -> CurrentUser:
    """``require_user`` + the steward role, else 403 (Admin, Backtest, the shared-master writes: the business-type
    re-tag and Surface an ETF)."""
    if not user.is_super_admin:
        raise HTTPException(status_code=403, detail="stewards only")
    return user


def require_session(user: CurrentUser, detail: str) -> None:
    """403 with ``detail`` unless the caller is a browser SESSION: no bearer of any kind (a personal token, a
    connected app, the system token) passes, whatever its role or scopes."""
    if user.principal != "session":
        raise HTTPException(status_code=403, detail=detail)


STEWARD_SESSION_ONLY = "only a steward signed in through the browser can manage accounts"


def require_steward_session(user: CurrentUser = Depends(require_super_admin)) -> CurrentUser:
    """``require_super_admin`` + a browser session, else 403 (the Admin page's Users tab, ``/admin/users``): no
    token and no connected app reads the user list or changes an account, even a steward's full token.
    """
    require_session(user, STEWARD_SESSION_ONLY)
    return user
