"""``/auth`` — sign in, sign out, who am I, change my password (auth PR 1b, docs/AUTH.md).

Mounted OPEN in ``app/main.py``: ``POST /auth/login`` is one of the two open routes (with ``GET /health``); every
other route here carries ``require_user`` on its own decorator, so the route-gate test sees it.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Request, Response

from app import auth, errors
from app.auth import CurrentUser, require_user
from app.client_address import client_address
from app.db_conn import get_conn
from app.schemas_api import AuthMeOut, ChangePasswordRequest, LoginRequest, MeOut, MeTokenOut
from domain.settings import get_settings

router = APIRouter(prefix="/auth", tags=["auth"])

_BAD_PAIR = "wrong email or password"
# The 429 texts stay true whether failures or attempts still being checked filled the limit (an attempt takes
# its place before the password check), and say only what to do.
_TOO_MANY = "Too many sign-in attempts from your network. Try again in a minute."
_WRONG_CURRENT = "the current password is wrong"
_TOO_MANY_CURRENT = "Too many current-password attempts from your network. Try again in a minute."


def _busy() -> HTTPException:
    """Every password-check slot is taken (``auth.PasswordCheckBusy``): 503, try again shortly. Not a failed
    sign-in: it never counts toward the address's pause."""
    return HTTPException(
        status_code=503,
        detail=errors.SENTENCES["signin_busy"],
        headers={"Retry-After": str(errors.RETRY_AFTER_S)},
    )


@contextmanager
def current_password_checked(
    request: Request, conn: psycopg.Connection, user: CurrentUser, current: str
) -> Iterator[None]:
    """Check ``current`` against the caller's password, then run the block: the one check behind every account
    change that needs the current password (``POST /auth/change-password``, an email change at
    ``PUT /account/profile``). A wrong one is a password guess: it is counted per user and client address
    (``auth.password_change_key``) and answers 400; 429 while that key is paused; 503 when every password-check
    slot stays taken. The attempt is reserved before the slow check and given back when the block ends unless it
    was counted, so a success, a 503 and an error never count. The password checked is the CURRENT row's, read by
    the caller's id in the caller's transaction, never by the gate's (possibly stale) email."""
    key = auth.password_change_key(user.id, client_address(request.scope))
    attempt = auth.begin_password_change(key)  # reserved before the slow check, as a sign-in is
    if attempt is None:
        raise HTTPException(status_code=429, detail=_TOO_MANY_CURRENT)
    # leaving the block gives the attempt back unless it was counted: only a wrong CURRENT password counts
    with attempt:
        row = auth.find_user_by_id(conn, user.id)
        try:
            if row is None or not auth.verify_password(row["password_hash"], current):
                auth.record_password_change_failure(key, attempt, user_id=user.id)
                raise HTTPException(status_code=400, detail=_WRONG_CURRENT)
            yield
        except auth.PasswordCheckBusy:
            raise _busy() from None


def _me(user: CurrentUser) -> MeOut:
    return MeOut(
        id=user.id,
        email=user.email,
        display_name=user.display_name,
        role=user.role,  # type: ignore[arg-type]
        workspace_id=user.workspace_id,
    )


def _set_cookie(response: Response, token: str) -> None:
    response.headers.append("set-cookie", auth.session_cookie_header(token))


def _clear_cookie(response: Response) -> None:
    s = get_settings()
    response.delete_cookie(
        auth.SESSION_COOKIE, path="/", httponly=True, samesite="lax", secure=s.cookie_secure
    )


@router.post("/login", response_model=MeOut)
def login(
    req: LoginRequest,
    request: Request,
    response: Response,
    conn: psycopg.Connection = Depends(get_conn),
) -> MeOut:
    """Sign in with email + password: sets the HttpOnly session cookie and returns the user. 401 on a wrong pair
    (the same answer for an unknown email, a wrong password and a disabled account); 429 when failed sign-ins
    and sign-ins still being checked from this network address reach the limit, whatever email was typed, and
    until the short pause after too many failures ends; 503 "Sign-in is busy" when every password-check slot
    stays taken (try again in a moment)."""
    key = auth.throttle_key(client_address(request.scope))
    # the attempt is reserved BEFORE the slow check, so a parallel burst gets no more guesses than the limit
    attempt = auth.begin_attempt(key)
    if attempt is None:
        raise HTTPException(status_code=429, detail=_TOO_MANY)
    # leaving the block gives the attempt back unless it was counted: a 503 and an error never count, and a
    # success leaves the address's failure count alone (D3): it ages out on its own
    with attempt:
        row = auth.find_user_by_email(conn, req.email)
        try:
            if row is None:
                auth._dummy_verify(req.password)
                ok = False
            else:
                ok = auth.verify_password(row["password_hash"], req.password)
        except auth.PasswordCheckBusy:
            raise _busy() from None
        if row is None or not ok or row["disabled_at"] is not None:
            # one call for a known and an unknown address alike: a pause it starts is reported by the account's
            # id, or as "unknown address" (never the typed text); the report only enqueues
            auth.record_failure(key, attempt, user_id=row["id"] if row is not None else None)
            raise HTTPException(status_code=401, detail=_BAD_PAIR)
        token = auth.create_session(conn, row["id"])
        conn.commit()
        _set_cookie(response, token)
        return _me(auth._user_from_row(row, "session"))


@router.post("/logout", status_code=204, dependencies=[Depends(require_user)])
def logout(request: Request, conn: psycopg.Connection = Depends(get_conn)) -> Response:
    """Sign out: revokes this browser's session and clears the cookie."""
    cookie = request.cookies.get(auth.SESSION_COOKIE)
    if cookie:
        auth.revoke_session(conn, cookie)
        conn.commit()
    response = Response(status_code=204)
    _clear_cookie(response)
    return response


@router.get("/me", response_model=AuthMeOut, response_model_exclude_none=True)
def me(user: CurrentUser = Depends(require_user)) -> AuthMeOut:
    """The signed-in caller: id, email, display name, role, workspace. A bearer also gets `token`: which kind it is
    and its scopes (an app connected through the OAuth sign-in names its `client_id` and the `resource` its
    token was issued for). `account_role` is the
    account's own role beside the capped `role`. The hosted agent tools
    endpoint reads this to know what the caller may do."""
    token = None
    if user.principal in ("token", "oauth"):
        token = MeTokenOut(
            principal=user.principal,  # type: ignore[arg-type]
            client_id=user.client_id,
            resource=user.resource,
            scopes=sorted(user.scopes),
        )
    return AuthMeOut(
        **_me(user).model_dump(),
        token=token,
        account_role=user.account_role or user.role,  # type: ignore[arg-type]
    )


@router.post("/change-password", status_code=204)
def change_password(
    req: ChangePasswordRequest,
    request: Request,
    user: CurrentUser = Depends(require_user),
    conn: psycopg.Connection = Depends(get_conn),
) -> Response:
    """Change my password: the current one must match and the new one needs at least 12 characters. Every OTHER
    session of mine is signed out; this one stays signed in. 400 on a wrong current password; 429 when wrong
    current passwords and checks still running for my account from this network address reach the limit, and
    until the short pause after too many wrong ones ends; 503 "Sign-in is busy" when every password-check slot
    stays taken."""
    if user.principal == "system":
        raise HTTPException(status_code=403, detail="the system token has no password")
    if user.restricted:  # the gate refuses it first (auth.restricted_may); this is the second line
        raise HTTPException(status_code=403, detail=auth.account_refusal(user.principal))
    with current_password_checked(request, conn, user, req.current):
        try:
            auth.set_password(conn, user.id, req.new)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        auth.revoke_other_sessions(conn, user.id, request.cookies.get(auth.SESSION_COOKIE))
        conn.commit()
        return Response(status_code=204)
