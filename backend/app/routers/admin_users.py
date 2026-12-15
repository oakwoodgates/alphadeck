"""The Admin "Users" tab (``/admin/users``, docs/AUTH.md "The Users tab"): accounts and workspaces, and four writes.

What it shows: every account (role, workspace, whether it is disabled, when it was last seen, its live sessions,
its live personal tokens and connected apps by name and scope, whether it set a webhook, its allowance use today
and on each earlier market day the table still holds), every workspace (members, the three caps and the counts
against them, how many of its companies wait in the onboarding queue) and one line of platform totals. What it does: create a user, disable and enable one, change a role, set a workspace's caps.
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
from pydantic import BaseModel, ConfigDict, Field

from app import access_issues, allowance, auth, workspace_caps
from app.auth import CurrentUser, require_steward_session
from app.deps import get_conn
from app.oauth import store as oauth_store
from domain.scopes import DATA_TENANT_ID
from domain.text_types import EmailIn, Line
from pipeline import backup, onboarding
from pipeline import users as users_cli

router = APIRouter(prefix="/admin", tags=["admin"], dependencies=[Depends(require_steward_session)])

Role = Literal["user", "super_admin"]
# A cap's ceiling on the wire: far above any real workspace, and inside the column's integer range.
CAP_MAX = 1_000_000
Cap = Annotated[int, Field(ge=0, le=CAP_MAX)]

ACTIONS: tuple[str, ...] = get_args(allowance.Action)

_NO_USER = "no such user"
# the account changes the steward's Issues tab lists as events (``access_issues.account_event``)
_ISSUE_EVENTS = {"disable": "account_disabled", "enable": "account_enabled"}


# --- wire models -------------------------------------------------------------------------------------------------


class AdminUserTokenOut(BaseModel):
    """One live personal access token of an account: its name, never the token or its hash. ``scopes`` is None for
    a full-access token (made by the CLI), else what a read-only token may do (``read``, plus ``steward``).
    """

    name: str
    scopes: list[str] | None = None
    created_at: datetime
    last_used_at: datetime | None = None


class AdminUserAppOut(BaseModel):
    """One app connected to an account through the OAuth sign-in (a live grant), never a token or a client secret.
    ``client_known`` is false for an app that registered itself (its name is its own claim)."""

    client_name: str
    client_known: bool
    scopes: list[str]
    granted_at: datetime
    last_used_at: datetime | None = None


class AdminUsageDayOut(BaseModel):
    """One earlier market day's allowance use of an account: the count per action, only the actions it used."""

    market_day: date
    used: dict[str, int]


class AdminUserOut(BaseModel):
    """One account. ``last_seen_at`` is the newest of its browser sessions' ``last_seen_at`` and its personal
    tokens' ``last_used_at`` (None when it never signed in). ``allowance_used`` is today's count per allowance
    action; ``allowance_exempt`` accounts (a steward) are never counted. ``allowance_history`` is the same count
    for each earlier market day ``user_action_count`` still holds a row of this account for, newest first (the
    nightly prune bounds it). ``tokens`` are its live personal tokens and ``apps`` its connected apps. Never a
    hash, a token or a webhook URL: ``webhook_set`` says only whether the user set one."""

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
    allowance_history: list[AdminUsageDayOut] = Field(default_factory=list)
    tokens: list[AdminUserTokenOut] = Field(default_factory=list)
    apps: list[AdminUserAppOut] = Field(default_factory=list)


class AdminWorkspaceOut(BaseModel):
    """One workspace: its members, its three caps (None = no cap; 0 = nothing more may be added) and the counts
    against them. ``max_terms_on_a_card`` is the most search terms on any one live card. ``onboarding_waiting`` is
    how many distinct companies on its live cards are queued or loading in the onboarding queue (a count only).
    """

    id: UUID
    name: str
    members: int
    cap_live_cards: int | None = None
    cap_companies: int | None = None
    cap_terms_per_card: int | None = None
    live_cards: int
    companies: int
    max_terms_on_a_card: int
    onboarding_waiting: int = 0


class AdminTotalsOut(BaseModel):
    """The platform in six numbers and one time, each an exact ``count(*)``: accounts (and the enabled ones),
    workspaces, live cards across every workspace (a count only), rows in the security master, rows in the
    ``calls`` log, and when the newest complete backup was taken (None = no complete snapshot is on disk).
    """

    users: int
    users_enabled: int
    workspaces: int
    live_cards: int
    companies: int
    calls: int
    newest_backup_at: datetime | None = None


class AdminUsersOut(BaseModel):
    """The Users tab's one read. ``allowance_limits`` is the per-day limit per action (0 = no limit) and
    ``market_day`` the day ``allowance_used`` counts. ``totals`` is the platform's header line."""

    users: list[AdminUserOut]
    workspaces: list[AdminWorkspaceOut]
    allowance_limits: dict[str, int]
    market_day: date
    totals: AdminTotalsOut


class AdminUserCreateIn(BaseModel):
    """A new account. It always gets a new workspace of its own, named after the display name, with the default
    caps: this route cannot attach an account to an existing workspace (a private workspace stays private to its
    users; only the operator's CLI can attach one). Unknown keys are refused (422), so an old client that still
    sends ``workspace_id`` fails instead of creating an account it did not ask for."""

    model_config = ConfigDict(extra="forbid")

    email: EmailIn
    display_name: Line
    role: Role = "user"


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


def _live_tokens(conn: psycopg.Connection, user_id: UUID) -> list[AdminUserTokenOut]:
    """The account's live personal tokens, newest first, through the Settings page's own reader
    (``auth.list_api_tokens``, which never selects the hash)."""
    return [
        AdminUserTokenOut(
            name=t["name"],
            scopes=t["scopes"],
            created_at=t["created_at"],
            last_used_at=t["last_used_at"],
        )
        for t in auth.list_api_tokens(conn, user_id)
        if t["revoked_at"] is None
    ]


def _live_apps(conn: psycopg.Connection, user_id: UUID) -> list[AdminUserAppOut]:
    """The account's connected apps (live OAuth grants), newest first, through the Settings page's own reader
    (``oauth.store.list_connections``, which selects no token and no client secret)."""
    return [
        AdminUserAppOut(
            client_name=g["client_name"] or g["client_id"],
            client_known=g["registration"] == "static",
            scopes=list(g["scopes"]),
            granted_at=g["created_at"],
            last_used_at=g["last_used_at"],
        )
        for g in oauth_store.list_connections(conn, user_id)
        if g["revoked_at"] is None
    ]


def _users(conn: psycopg.Connection, *, user_id: UUID | None = None) -> list[AdminUserOut]:
    """Every account (or the one ``user_id`` names), oldest first, with its allowance use (today's, and each
    earlier day's the table still holds) from ONE grouped read of ``user_action_count``, and its live tokens and
    connected apps from the Settings page's readers, by user id."""
    day = allowance.market_day()
    with conn.cursor() as cur:
        if user_id is None:
            cur.execute(_USER_SQL + "ORDER BY u.created_at, u.email")
        else:
            cur.execute(_USER_SQL + "WHERE u.id = %s", (user_id,))
        rows = list(cur.fetchall())
        cur.execute("SELECT user_id, action, market_day, count FROM user_action_count")
        counted: dict[tuple[UUID, str], int] = {}
        earlier: dict[UUID, dict[date, dict[str, int]]] = {}
        for c in cur.fetchall():
            if c["market_day"] == day:
                counted[(c["user_id"], c["action"])] = int(c["count"])
            elif c["market_day"] < day and int(c["count"]) > 0:
                by_day = earlier.setdefault(c["user_id"], {})
                by_day.setdefault(c["market_day"], {})[c["action"]] = int(c["count"])
    out = []
    for r in rows:
        seen = [s for s in (r["session_seen"], r["token_seen"]) if s is not None]
        history = earlier.get(r["id"], {})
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
                allowance_history=[
                    AdminUsageDayOut(market_day=d, used=dict(sorted(history[d].items())))
                    for d in sorted(history, reverse=True)
                ],
                tokens=_live_tokens(conn, r["id"]),
                apps=_live_apps(conn, r["id"]),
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
    waiting = onboarding.waiting_by_workspace(conn)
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
                onboarding_waiting=waiting.get(r["id"], 0),
            )
        )
    return out


def _totals(conn: psycopg.Connection) -> AdminTotalsOut:
    """The header line: exact counts in ONE statement, and the newest complete backup's time from the backup
    directory (the listing the Backups card reads). Live cards are counted on ``thesis`` directly, every
    workspace's and never the data tenant's: a count only, so no card of another workspace is read.
    """
    with conn.cursor() as cur:
        cur.execute(
            "SELECT (SELECT count(*) FROM app_user) AS users, "
            "(SELECT count(*) FROM app_user WHERE disabled_at IS NULL) AS users_enabled, "
            "(SELECT count(*) FROM tenant WHERE kind = 'workspace') AS workspaces, "
            "(SELECT count(*) FROM thesis WHERE archived_at IS NULL AND tenant_id <> %s) AS live_cards, "
            "(SELECT count(*) FROM security_master) AS companies, "
            "(SELECT count(*) FROM calls) AS calls",
            (DATA_TENANT_ID,),
        )
        row = cur.fetchone()
    newest = backup.newest_complete_snapshot()
    return AdminTotalsOut(
        users=row["users"],
        users_enabled=row["users_enabled"],
        workspaces=row["workspaces"],
        live_cards=row["live_cards"],
        companies=row["companies"],
        calls=row["calls"],
        newest_backup_at=newest.created_at if newest is not None else None,
    )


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
    seen, live sessions, each live personal token and connected app (name, scopes, when made and last used),
    whether a webhook is set, allowance use today and on each earlier market day still on file, each workspace's
    caps with the counts against them and how many of its companies wait in the onboarding queue, and `totals`:
    accounts, workspaces, live cards, companies, rows in the calls log and the newest complete backup's time.
    Never a hash, a token or a webhook URL. Writes nothing. A steward's browser session only: 403 for any token
    or connected app."""
    try:
        return AdminUsersOut(
            users=_users(conn),
            workspaces=_workspaces(conn),
            allowance_limits={a: allowance.limit_for(a) for a in ACTIONS},  # type: ignore[arg-type]
            market_day=allowance.market_day(),
            totals=_totals(conn),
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
    """Create an account with a generated password, shown in this reply only and stored only as a hash. The user
    always gets a new workspace of their own with the default caps: this route never attaches an account to an
    existing workspace. 409 when the email already has an account (nothing is written). A steward's browser
    session only."""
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
        out = _one_user(conn, user_id)
    # committed: a disable or an enable is an event on the steward's Issues tab (a role change is not)
    event = _ISSUE_EVENTS.get(action)
    if event is not None and after != before:
        access_issues.account_event(event, user_id, access_issues.BY_STEWARD)
    return out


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
