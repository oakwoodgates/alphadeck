"""``/account`` — the signed-in user's own settings (the Settings page, docs/AUTH.md §Settings page).

Mounted with ``require_user`` on the router (``app/main.py``), so every route here answers 401 before validation
and the route-gate walk in ``tests/app/test_auth_gate.py`` covers it. Every route acts on the CALLER's own rows
only: there is no user id in any path. The system principal is refused by the gate (``auth.system_may``) and, as
a second line, by each writer here.

* ``PUT /account/profile`` edits ``app_user.display_name`` / ``email`` in place (``auth.update_profile``). A change
  of the email (the sign-in name) needs the current password, checked and counted as ``/auth/change-password``
  does; a change of the display name alone does not.
* ``/account/notifications/slack-webhook`` sets, reads (whether set, never the URL), clears and tests the user's
  own Slack webhook (``user_meta.slack_webhook_url``, migration 0079), the destination the nightly pushes the
  user's cards to (docs/FEED_LOOP.md step 3), with its last delivery (``user_meta.slack_last_*``, migration 0239).
* ``GET /account/agents`` says how an AI client reaches the caller's workspace (the hosted connector URL when
  ``ALPHADECK_PUBLIC_ORIGIN`` is set); ``/account/tokens`` lists, creates (the token shown ONCE) and revokes the
  caller's own personal access tokens (docs/AGENT_TOOLS.md §Hosted endpoint). Another user's token is 404. A token
  made here is READ-ONLY, with the caller's role scopes (decision D-I (a)); a full token comes only from the CLI.
* ``/account/connections`` lists the apps connected to the caller's account through the OAuth sign-in and
  disconnects one (docs/CONNECTORS.md). Another user's connection is 404.

A restricted bearer (an app connected through the OAuth sign-in, or a read-only personal token) never reaches this
router: the gate refuses it (``auth.restricted_may``) and ``_refuse_system`` refuses it again here.
"""

from __future__ import annotations

import logging
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Request, Response

from app import auth
from app.auth import CurrentUser, require_user
from app.db_conn import get_conn
from app.oauth import store as oauth_store
from app.routers.auth import current_password_checked
from app.schemas_api import (
    AgentsOut,
    ConnectionListOut,
    ConnectionOut,
    MeOut,
    ProfileUpdate,
    SlackTestOut,
    SlackWebhookIn,
    SlackWebhookOut,
    TokenCreatedOut,
    TokenCreateIn,
    TokenListOut,
    TokenOut,
)
from domain.settings import get_settings
from notify import deliver
from notify.escape import one_line
from repositories import user_meta_repo

router = APIRouter(prefix="/account", tags=["account"])
_log = logging.getLogger(__name__)

SLACK_WEBHOOK_PREFIX = "https://hooks.slack.com/"
TEST_TIMEOUT_S = 10.0
MAX_TOKEN_NAME = 60
MAX_LIVE_TOKENS = 20
_EMAIL_NEEDS_PASSWORD = "changing your sign-in email needs your current password"


def _refuse_system(user: CurrentUser) -> None:
    if user.principal == "system":
        raise HTTPException(status_code=403, detail="the system token has no account")
    if user.restricted:
        raise HTTPException(status_code=403, detail=auth.account_refusal(user.principal))


def _save_profile(
    conn: psycopg.Connection, user: CurrentUser, display_name: str, email: str
) -> MeOut:
    try:
        row = auth.update_profile(conn, user.id, display_name=display_name, email=email)
    except ValueError as exc:
        conn.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except psycopg.errors.UniqueViolation as exc:
        conn.rollback()
        raise HTTPException(status_code=409, detail="that email is already in use") from exc
    conn.commit()
    return MeOut(
        id=row["id"],
        email=row["email"],
        display_name=row["display_name"],
        role=row["role"],
        workspace_id=row["workspace_id"],
    )


@router.put("/profile", response_model=MeOut)
def update_profile(
    req: ProfileUpdate,
    request: Request,
    user: CurrentUser = Depends(require_user),
    conn: psycopg.Connection = Depends(get_conn),
) -> MeOut:
    """Change my display name and email. The name must not be empty and the email needs an `@` (400 otherwise);
    an email another user already has, in any case, answers 409. Changing the email, even only its letter case,
    needs `current_password`: 400 when it is missing or wrong (nothing is changed); 429 when wrong current
    passwords and checks still running for my account from this network address reach the limit, and until the
    short pause after too many wrong ones ends; 503 "Sign-in is busy" when every password-check slot stays taken.
    Changing only the display name needs no password. My sessions and tokens stay signed in."""
    _refuse_system(user)
    try:
        email = auth.check_email(req.email)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    # The decision is made on the CURRENT row, locked by id until this transaction writes and commits: the gate's
    # ``user.email`` was read and committed before this route ran, so an email change committed in between would
    # let a request carrying the old email pass as "unchanged" and write it back with no password.
    stored = auth.find_user_by_id(conn, user.id, for_update=True)
    # the email is the sign-in name: any difference from the stored one, letter case included, is a change of it
    if stored is not None and email == stored["email"]:
        return _save_profile(conn, user, req.display_name, email)
    if req.current_password is None:
        raise HTTPException(status_code=400, detail=_EMAIL_NEEDS_PASSWORD)
    with current_password_checked(request, conn, user, req.current_password):
        return _save_profile(conn, user, req.display_name, email)


@router.get("/notifications/slack-webhook", response_model=SlackWebhookOut)
def get_slack_webhook(
    user: CurrentUser = Depends(require_user),
    conn: psycopg.Connection = Depends(get_conn),
) -> SlackWebhookOut:
    """Whether I have a Slack webhook set, when I last saved it, and the newest delivery attempt to it (when,
    what, whether Slack accepted it, a status class) with when Slack last accepted one. The URL is never returned
    (it is a credential)."""
    _refuse_system(user)
    meta = user_meta_repo.get(conn, user.id)
    conn.commit()  # end the read transaction
    if meta is None or meta.slack_webhook_url is None:
        return SlackWebhookOut(set=False, updated_at=None)
    return SlackWebhookOut(
        set=True,
        updated_at=meta.updated_at,
        last_attempt_at=meta.slack_last_attempt_at,
        last_kind=meta.slack_last_kind,  # type: ignore[arg-type]  # the column's CHECK holds the three kinds
        last_delivered=meta.slack_last_delivered,
        last_detail=meta.slack_last_detail,
        last_success_at=meta.slack_last_success_at,
    )


@router.put("/notifications/slack-webhook", status_code=204)
def set_slack_webhook(
    req: SlackWebhookIn,
    user: CurrentUser = Depends(require_user),
    conn: psycopg.Connection = Depends(get_conn),
) -> Response:
    """Save my Slack incoming-webhook URL: armed calls and the nightly digest for my cards are pushed there. It
    must start with `https://hooks.slack.com/` (400 otherwise). Replaces any URL saved before; a different URL
    starts with no delivery record."""
    _refuse_system(user)
    url = req.url.strip()
    if not url.startswith(SLACK_WEBHOOK_PREFIX) or len(url) <= len(SLACK_WEBHOOK_PREFIX):
        raise HTTPException(
            status_code=400, detail=f"a Slack webhook URL starts with {SLACK_WEBHOOK_PREFIX}"
        )
    user_meta_repo.set_slack_webhook(conn, user.id, url)
    conn.commit()
    return Response(status_code=204)


@router.delete("/notifications/slack-webhook", status_code=204)
def clear_slack_webhook(
    user: CurrentUser = Depends(require_user),
    conn: psycopg.Connection = Depends(get_conn),
) -> Response:
    """Remove my Slack webhook (and its delivery record): my cards' pushes are logged only. A no-op when none is
    set."""
    _refuse_system(user)
    if user_meta_repo.get(conn, user.id) is not None:
        user_meta_repo.set_slack_webhook(conn, user.id, None)
    conn.commit()
    return Response(status_code=204)


@router.get("/agents", response_model=AgentsOut)
def get_agents(request: Request, user: CurrentUser = Depends(require_user)) -> AgentsOut:
    """How an AI client reaches my workspace here: whether this install has a public address and, if so, the
    connector URL to give a client (the agent tools server signs in with my own access token or my OAuth
    sign-in), and whether that OAuth sign-in is available (`oauth`)."""
    _refuse_system(user)
    origin = get_settings().public_origin
    url = None
    if origin:
        from agent_tools.hosted import (
            connector_url,  # only when hosted: the mount imported it already
        )

        url = connector_url(origin)
    return AgentsOut(
        hosted=bool(origin),
        connector_url=url,
        steward=user.is_super_admin,
        stdio_server=True,
        oauth=getattr(request.app.state, "oauth", None) is not None,
    )


def _token_out(row: dict) -> TokenOut:
    return TokenOut(
        id=row["id"],
        name=row["name"],
        scopes=row["scopes"],
        created_at=row["created_at"],
        last_used_at=row["last_used_at"],
        revoked_at=row["revoked_at"],
    )


@router.get("/tokens", response_model=TokenListOut)
def list_tokens(
    user: CurrentUser = Depends(require_user),
    conn: psycopg.Connection = Depends(get_conn),
) -> TokenListOut:
    """My access tokens (never the token itself): live ones first, then revoked ones, newest first."""
    _refuse_system(user)
    rows = auth.list_api_tokens(conn, user.id)
    conn.commit()  # end the read transaction
    return TokenListOut(tokens=[_token_out(r) for r in rows])


@router.post("/tokens", response_model=TokenCreatedOut, status_code=201)
def create_token(
    req: TokenCreateIn,
    user: CurrentUser = Depends(require_user),
    conn: psycopg.Connection = Depends(get_conn),
) -> TokenCreatedOut:
    """Create a named access token for an AI client or a script. The token is in this reply ONLY, never again.
    It can only read: it holds my role's scopes (`read`, plus `steward` for a steward) and never reaches these
    Settings routes. The name is trimmed and must be 1 to 60 characters (400 otherwise); at most 20 live tokens per
    user (409).
    """
    _refuse_system(user)
    name = req.name.strip()
    if not 1 <= len(name) <= MAX_TOKEN_NAME:
        raise HTTPException(
            status_code=400, detail=f"a token name needs 1 to {MAX_TOKEN_NAME} characters"
        )
    if auth.count_live_api_tokens(conn, user.id) >= MAX_LIVE_TOKENS:
        conn.rollback()
        raise HTTPException(status_code=409, detail="too many tokens; revoke one first")
    token_id, token = auth.create_api_token(
        conn, user.id, name, scopes=auth.scopes_for_role(user.role)
    )
    row = auth.get_api_token(conn, token_id)
    conn.commit()
    return TokenCreatedOut(
        id=token_id, name=name, scopes=row["scopes"], created_at=row["created_at"], token=token
    )


@router.delete("/tokens/{token_id}", status_code=204)
def revoke_token(
    token_id: UUID,
    user: CurrentUser = Depends(require_user),
    conn: psycopg.Connection = Depends(get_conn),
) -> Response:
    """Revoke one of my access tokens: it stops working on its next request. Revoking a revoked token is a no-op
    (204). A token that is not mine, or no token at all, answers 404 alike."""
    _refuse_system(user)
    row = auth.get_api_token(conn, token_id)
    if row is None or row["user_id"] != user.id:
        conn.rollback()
        raise HTTPException(status_code=404, detail="no such token")
    auth.revoke_api_token(conn, token_id)
    conn.commit()
    return Response(status_code=204)


def _connection_out(row: dict) -> ConnectionOut:
    return ConnectionOut(
        id=row["id"],
        client_name=row["client_name"] or row["client_id"],
        client_known=row["registration"] == "static",
        scopes=list(row["scopes"]),
        created_at=row["created_at"],
        last_used_at=row["last_used_at"],
        revoked_at=row["revoked_at"],
    )


@router.get("/connections", response_model=ConnectionListOut)
def list_connections(
    user: CurrentUser = Depends(require_user),
    conn: psycopg.Connection = Depends(get_conn),
) -> ConnectionListOut:
    """The apps I connected to my account with the OAuth sign-in: live ones first, then disconnected ones, newest
    first. `client_known` is false for an app that registered itself (its name is its own claim)."""
    _refuse_system(user)
    rows = oauth_store.list_connections(conn, user.id)
    conn.commit()  # end the read transaction
    return ConnectionListOut(connections=[_connection_out(r) for r in rows])


@router.delete("/connections/{grant_id}", status_code=204)
def disconnect(
    grant_id: UUID,
    user: CurrentUser = Depends(require_user),
    conn: psycopg.Connection = Depends(get_conn),
) -> Response:
    """Disconnect one app: every access and refresh token it holds stops working on its next request. A
    disconnected app is a no-op (204). An app that is not mine, or no app at all, answers 404 alike.
    """
    _refuse_system(user)
    row = oauth_store.get_grant(conn, grant_id)
    if row is None or row["user_id"] != user.id:
        conn.rollback()
        raise HTTPException(status_code=404, detail="no such connection")
    oauth_store.revoke_grant(conn, grant_id)
    conn.commit()
    return Response(status_code=204)


@router.post("/notifications/slack-webhook/test", response_model=SlackTestOut)
def test_slack_webhook(
    user: CurrentUser = Depends(require_user),
    conn: psycopg.Connection = Depends(get_conn),
) -> SlackTestOut:
    """Send one plain test line to my saved Slack webhook and report whether Slack accepted it (`delivered`) with
    a short `detail`. 404 when no webhook is saved. A delivery failure is an answer, never an error. The attempt
    becomes the webhook's newest delivery, labeled a test.
    """
    _refuse_system(user)
    meta = user_meta_repo.get(conn, user.id)
    conn.commit()  # end the read transaction before the outbound POST
    if meta is None or meta.slack_webhook_url is None:
        raise HTTPException(status_code=404, detail="no Slack webhook is saved")
    outcome = deliver(
        meta.slack_webhook_url,
        f"Alpha Deck test message for {one_line(user.display_name)}",
        timeout=TEST_TIMEOUT_S,
    )
    # the record, in its own short transaction after the POST returned; a failure to record is logged and never
    # changes the answer
    try:
        user_meta_repo.record_slack_delivery(
            conn,
            [user.id],
            meta.slack_webhook_url,
            kind="test",
            delivered=outcome.delivered,
            detail=outcome.code,
        )
        conn.commit()
    except Exception:  # noqa: BLE001 — the record never costs the test's answer
        conn.rollback()
        _log.warning("slack test delivery record failed (fail-open)", exc_info=True)
    return SlackTestOut(delivered=outcome.delivered, detail=outcome.detail)
