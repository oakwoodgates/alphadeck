"""The Admin "Users" tab (``/admin/users``, docs/AUTH.md "The Users tab"): accounts and workspaces, and four writes.

What it shows: every account (role, workspace, whether it is disabled, when it was last seen, its live sessions
and tokens, whether it set a webhook, today's allowance use) and every workspace (members, the three caps and the
counts against them). What it does: create a user, disable and enable one, change a role, set a workspace's caps.
Each is the same function ``python -m pipeline.users`` runs (``pipeline/users.py``, ``app/auth.py``), so the CLI
and the page cannot disagree; reset-password, another user's tokens and the OAuth clients stay CLI-only.

SESSION ONLY, the read included: ``require_steward_session`` sits on the router, so a bearer (a steward's full
token, a read-only token, a connected app, the system token) answers 403 on every route here. No token and no
agent reads the users' emails or changes an account.

These are the one kind of Admin write that is NOT a decision on platform data: they act on accounts and on a
workspace's ``tenant`` row by id, never on "the caller's workspace" (no workspace dependency is used here).

Every write runs in ONE transaction that makes the change and appends one ``account_audit`` row (migration 0223:
who, what, before and after; never a password or a hash). A refusal raises inside that transaction, so it writes
neither. A request that changes nothing (disabling a disabled account) writes neither and answers with the row as
it stands. Nothing here deletes a sign-in row: disable stamps ``disabled_at`` and enable clears it.

No response carries a hash, a token or a webhook URL. The one secret is a new account's generated password, in the
create reply only (``Cache-Control: no-store``), never stored in the clear and never shown again.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Annotated, Any, Literal, get_args
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Response
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

from app import allowance, auth, workspace_caps
from app.auth import CurrentUser, require_steward_session
from app.deps import get_conn
from domain.text_types import EmailIn, Line
from pipeline import users as users_cli

router = APIRouter(prefix="/admin", tags=["admin"], dependencies=[Depends(require_steward_session)])

Role = Literal["user", "super_admin"]
# A cap's ceiling on the wire: far above any real workspace, and inside the column's integer range.
CAP_MAX = 1_000_000
Cap = Annotated[int, Field(ge=0, le=CAP_MAX)]

ACTIONS: tuple[str, ...] = get_args(allowance.Action)

_NO_USER = "no such user"


# --- wire models -------------------------------------------------------------------------------------------------


class AdminUserOut(BaseModel):
    """One account. ``last_seen_at`` is the newest of its browser sessions' ``last_seen_at`` and its personal
    tokens' ``last_used_at`` (None when it never signed in). ``allowance_used`` is today's count per allowance
    action; ``allowance_exempt`` accounts (a steward) are never counted. Never a hash, a token or a webhook URL:
    ``webhook_set`` says only whether the user set one."""

    id: UUID
    email: str
    display_name: str
    role: Role
    workspace_id: UUID
    workspace_name: str
    created_at: datetime
    disabled_at: datetime | None = None
    last_seen_at: datetime | None = None
    live_sessions: int
    live_tokens: int
    webhook_set: bool
    allowance_exempt: bool
    allowance_used: dict[str, int]


class AdminWorkspaceOut(BaseModel):
    """One workspace: its members, its three caps (None = no cap; 0 = nothing more may be added) and the counts
    against them. ``max_terms_on_a_card`` is the most search terms on any one live card."""

    id: UUID
    name: str
    members: int
    cap_live_cards: int | None = None
    cap_companies: int | None = None
    cap_terms_per_card: int | None = None
    live_cards: int
    companies: int
    max_terms_on_a_card: int


class AdminUsersOut(BaseModel):
    """The Users tab's one read. ``allowance_limits`` is the per-day limit per action (0 = no limit) and
    ``market_day`` the day ``allowance_used`` counts."""

    users: list[AdminUserOut]
    workspaces: list[AdminWorkspaceOut]
    allowance_limits: dict[str, int]
    market_day: date


class AdminUserCreateIn(BaseModel):
    """A new account. ``workspace_id`` attaches it to an existing workspace; without one it gets a new workspace
    named after the display name, with the default caps."""

    email: EmailIn
    display_name: Line
    role: Role = "user"
    workspace_id: UUID | None = None


class AdminUserCreatedOut(BaseModel):
    """The created account and its generated password, which appears here only."""

    user: AdminUserOut
    password: str


class AdminUserRoleIn(BaseModel):
    role: Role


class AdminWorkspaceCapsIn(BaseModel):
    """Set the caps given (0 is a real cap), leaving the others; or ``clear`` alone to remove all three."""

    live_cards: Cap | None = None
    companies: Cap | None = None
    terms_per_card: Cap | None = None
    clear: bool = False


# --- reads -------------------------------------------------------------------------------------------------------

_USER_SQL = (
    "SELECT u.id, u.email, u.display_name, u.role, u.workspace_id, t.name AS workspace_name, u.created_at, "
    "u.disabled_at, (m.slack_webhook_url IS NOT NULL) AS webhook_set, "
    "(SELECT count(*) FROM user_session s WHERE s.user_id = u.id AND s.revoked_at IS NULL "
    " AND s.expires_at > now()) AS live_sessions, "
    "(SELECT count(*) FROM api_token k WHERE k.user_id = u.id AND k.revoked_at IS NULL) AS live_tokens, "
    "(SELECT max(s.last_seen_at) FROM user_session s WHERE s.user_id = u.id) AS session_seen, "
    "(SELECT max(k.last_used_at) FROM api_token k WHERE k.user_id = u.id) AS token_seen "
    "FROM app_user u JOIN tenant t ON t.id = u.workspace_id "
    "LEFT JOIN user_meta m ON m.user_id = u.id "
)


def _is_exempt(row: dict[str, Any]) -> bool:
    """``allowance.exempt`` for a stored account (its own role, as a browser session would hold it)."""
    return allowance.exempt(
        CurrentUser(
            id=row["id"],
            email=row["email"],
            display_name=row["display_name"],
            role=row["role"],
            workspace_id=row["workspace_id"],
            principal="session",
        )
    )


def _users(conn: psycopg.Connection, *, user_id: UUID | None = None) -> list[AdminUserOut]:
    """Every account (or the one ``user_id`` names), oldest first, with today's allowance use from ONE grouped
    read of ``user_action_count``."""
    day = allowance.market_day()
    with conn.cursor() as cur:
        if user_id is None:
            cur.execute(_USER_SQL + "ORDER BY u.created_at, u.email")
        else:
            cur.execute(_USER_SQL + "WHERE u.id = %s", (user_id,))
        rows = list(cur.fetchall())
        cur.execute(
            "SELECT user_id, action, count FROM user_action_count WHERE market_day = %s", (day,)
        )
        counted = {(r["user_id"], r["action"]): int(r["count"]) for r in cur.fetchall()}
    out = []
    for r in rows:
        seen = [s for s in (r["session_seen"], r["token_seen"]) if s is not None]
        out.append(
            AdminUserOut(
                id=r["id"],
                email=r["email"],
                display_name=r["display_name"],
                role=r["role"],
                workspace_id=r["workspace_id"],
                workspace_name=r["workspace_name"],
                created_at=r["created_at"],
                disabled_at=r["disabled_at"],
                last_seen_at=max(seen) if seen else None,
                live_sessions=r["live_sessions"],
                live_tokens=r["live_tokens"],
                webhook_set=r["webhook_set"],
                allowance_exempt=_is_exempt(r),
                allowance_used={a: counted.get((r["id"], a), 0) for a in ACTIONS},
            )
        )
    return out


def _workspaces(
    conn: psycopg.Connection, *, workspace_id: UUID | None = None
) -> list[AdminWorkspaceOut]:
    """Every workspace (or the one named), oldest name first, with its caps and the counts against them."""
    sql = (
        "SELECT t.id, t.name, (SELECT count(*) FROM app_user u WHERE u.workspace_id = t.id) AS members "
        "FROM tenant t WHERE t.kind = 'workspace' "
    )
    with conn.cursor() as cur:
        if workspace_id is None:
            cur.execute(sql + "ORDER BY t.name, t.id")
        else:
            cur.execute(sql + "AND t.id = %s", (workspace_id,))
        rows = list(cur.fetchall())
    out = []
    for r in rows:
        caps = workspace_caps.read_caps(conn, r["id"])
        used = workspace_caps.usage(conn, r["id"])
        out.append(
            AdminWorkspaceOut(
                id=r["id"],
                name=r["name"],
                members=r["members"],
                cap_live_cards=caps.live_cards,
                cap_companies=caps.companies,
                cap_terms_per_card=caps.terms_per_card,
                live_cards=used.live_cards,
                companies=used.companies,
                max_terms_on_a_card=users_cli.max_terms(conn, r["id"]),
            )
        )
    return out


def _one_user(conn: psycopg.Connection, user_id: UUID) -> AdminUserOut:
    found = _users(conn, user_id=user_id)
    if not found:
        raise HTTPException(status_code=404, detail=_NO_USER)
    return found[0]


def _lock_user(conn: psycopg.Connection, user_id: UUID) -> dict[str, Any]:
    """The account's audited fields, with its row locked for the rest of the transaction; 404 for an unknown id."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT role, disabled_at, workspace_id FROM app_user WHERE id = %s FOR UPDATE",
            (user_id,),
        )
        row = cur.fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail=_NO_USER)
    return row


def _account_state(row: dict[str, Any]) -> dict[str, Any]:
    """What an audit row records of an account: its role and its disabled stamp. Nothing secret."""
    disabled = row["disabled_at"]
    return {"role": row["role"], "disabled_at": disabled.isoformat() if disabled else None}


def _caps_state(caps: workspace_caps.Caps) -> dict[str, Any]:
    return {
        "caps": {
            "live_cards": caps.live_cards,
            "companies": caps.companies,
            "terms_per_card": caps.terms_per_card,
        }
    }


def _audit(
    conn: psycopg.Connection,
    actor: CurrentUser,
    action: str,
    *,
    target_user_id: UUID | None = None,
    target_workspace_id: UUID | None = None,
    before: dict[str, Any] | None,
    after: dict[str, Any] | None,
) -> None:
    """Append one ``account_audit`` row inside the caller's transaction."""
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO account_audit (actor_user_id, target_user_id, target_workspace_id, action, before, "
            "after) VALUES (%s, %s, %s, %s, %s, %s)",
            (
                actor.id,
                target_user_id,
                target_workspace_id,
                action,
                None if before is None else Jsonb(before),
                None if after is None else Jsonb(after),
            ),
        )


# --- routes ------------------------------------------------------------------------------------------------------


@router.get("/users", response_model=AdminUsersOut)
def list_users(conn: psycopg.Connection = Depends(get_conn)) -> AdminUsersOut:
    """Every account and every workspace, for the Admin page's Users tab: role, workspace, disabled or not, last
    seen, live sessions and tokens, whether a webhook is set, today's allowance use, and each workspace's caps
    with the counts against them. Never a hash, a token or a webhook URL. Writes nothing. A steward's browser
    session only: 403 for any token or connected app."""
    try:
        return AdminUsersOut(
            users=_users(conn),
            workspaces=_workspaces(conn),
            allowance_limits={a: allowance.limit_for(a) for a in ACTIONS},  # type: ignore[arg-type]
            market_day=allowance.market_day(),
        )
    finally:
        conn.rollback()  # end the read transaction; nothing was written


@router.post("/users", status_code=201, response_model=AdminUserCreatedOut)
def create_user(
    req: AdminUserCreateIn,
    response: Response,
    actor: CurrentUser = Depends(require_steward_session),
    conn: psycopg.Connection = Depends(get_conn),
) -> AdminUserCreatedOut:
    """Create an account with a generated password, shown in this reply only and stored only as a hash. Without
    `workspace_id` the user gets a new workspace with the default caps. 409 when the email already has an account
    (nothing is written); 422 when `workspace_id` is not a workspace. A steward's browser session only.
    """
    response.headers["Cache-Control"] = "no-store"
    try:
        with conn.transaction():
            if auth.find_user_by_email(conn, req.email) is not None:
                raise HTTPException(
                    status_code=409, detail=f"a user with email {req.email!r} already exists"
                )
            try:
                uid, password = users_cli.create_user(
                    conn,
                    email=req.email,
                    display_name=req.display_name,
                    super_admin=req.role == "super_admin",
                    workspace_id=req.workspace_id,
                )
            except users_cli.UserError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            row = _lock_user(conn, uid)
            _audit(
                conn,
                actor,
                "create",
                target_user_id=uid,
                target_workspace_id=row["workspace_id"],
                before=None,
                after=_account_state(row),
            )
            user = _one_user(conn, uid)
    except psycopg.errors.UniqueViolation:  # a racing create of the same email: the index decides
        raise HTTPException(
            status_code=409, detail=f"a user with email {req.email!r} already exists"
        ) from None
    except auth.PasswordCheckBusy:
        raise HTTPException(
            status_code=503,
            detail="the server is busy; try again in a moment",
            headers={"Retry-After": "2"},
        ) from None
    assert password is not None  # no password was passed in, so one was generated
    return AdminUserCreatedOut(user=user, password=password)


def _change_account(
    conn: psycopg.Connection,
    actor: CurrentUser,
    user_id: UUID,
    action: str,
    change: Any,
) -> AdminUserOut:
    """Run ``change(conn)`` on one account and append its audit row, in one transaction. 404 for an unknown id;
    409 when it would leave no enabled super admin (nothing written). A change that alters nothing appends
    nothing."""
    with conn.transaction():
        before = _account_state(_lock_user(conn, user_id))
        try:
            change(conn)
        except auth.LastSuperAdmin as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        after = _account_state(_lock_user(conn, user_id))
        if after != before:
            _audit(conn, actor, action, target_user_id=user_id, before=before, after=after)
        return _one_user(conn, user_id)


@router.post("/users/{user_id}/disable", response_model=AdminUserOut)
def disable_user(
    user_id: UUID,
    actor: CurrentUser = Depends(require_steward_session),
    conn: psycopg.Connection = Depends(get_conn),
) -> AdminUserOut:
    """Disable an account: sign-in is refused and its live sessions and tokens stop on their next request. No row
    is deleted; Enable is the inverse. 404 for an unknown id; 409 when it is the last enabled super admin. A
    steward's browser session only."""
    return _change_account(
        conn, actor, user_id, "disable", lambda c: auth.set_disabled(c, user_id, True)
    )


@router.post("/users/{user_id}/enable", response_model=AdminUserOut)
def enable_user(
    user_id: UUID,
    actor: CurrentUser = Depends(require_steward_session),
    conn: psycopg.Connection = Depends(get_conn),
) -> AdminUserOut:
    """Enable a disabled account again (the inverse of Disable): its sessions and tokens that have not expired or
    been revoked work again. 404 for an unknown id. A steward's browser session only."""
    return _change_account(
        conn, actor, user_id, "enable", lambda c: auth.set_disabled(c, user_id, False)
    )


@router.post("/users/{user_id}/role", response_model=AdminUserOut)
def set_user_role(
    user_id: UUID,
    req: AdminUserRoleIn,
    actor: CurrentUser = Depends(require_steward_session),
    conn: psycopg.Connection = Depends(get_conn),
) -> AdminUserOut:
    """Set an account's role, `user` or `super_admin` (the steward), effective on its next request; setting the
    other role is the inverse. 404 for an unknown id; 409 when it would leave no enabled super admin (promote
    another user first). A steward's browser session only."""
    return _change_account(
        conn, actor, user_id, "set_role", lambda c: auth.set_role(c, user_id, req.role)
    )


@router.post("/workspaces/{workspace_id}/caps", response_model=AdminWorkspaceOut)
def set_workspace_caps(
    workspace_id: UUID,
    req: AdminWorkspaceCapsIn,
    actor: CurrentUser = Depends(require_steward_session),
    conn: psycopg.Connection = Depends(get_conn),
) -> AdminWorkspaceOut:
    """Set one workspace's caps: live cards, distinct companies on them, search terms per card. A given value
    replaces that cap (0 = nothing more may be added); `clear` alone removes all three. A cap below the current
    count refuses only further adds. 422 when the id is not a workspace or `clear` comes with a value. A steward's
    browser session only."""
    with conn.transaction():
        try:
            before, after = users_cli.set_caps(
                conn,
                workspace_id,
                live_cards=req.live_cards,
                companies=req.companies,
                terms=req.terms_per_card,
                clear=req.clear,
            )
        except users_cli.UserError as exc:
            raise HTTPException(
                status_code=422, detail=str(exc).replace("--clear", "clear")
            ) from exc
        if after != before:
            _audit(
                conn,
                actor,
                "set_caps",
                target_workspace_id=workspace_id,
                before=_caps_state(before),
                after=_caps_state(after),
            )
        return _workspaces(conn, workspace_id=workspace_id)[0]
