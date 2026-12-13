"""The session cookie slides with its server-side row (docs/AUTH.md, the ``session`` principal).

The gate (``auth.require_user``) is a dependency: it can move ``user_session.expires_at`` forward, but a
dependency's injected ``Response`` is dropped whenever a route returns its own response (a 204, a stream) or
raises, so it cannot be trusted to carry a header. This middleware is the other half: when the gate notes on
``request.state`` that the row's deadline slid, the response gets the session cookie again with a fresh
``max_age``, built by the one function sign-in uses (``auth.session_cookie_header``).

It is plain ASGI: it touches only the ``http.response.start`` message and passes every body chunk straight
through, so a streamed or large response is unaffected. It never adds the cookie

* unless the gate slid a SESSION's row on this request: at most once per ``auth._TOUCH_EVERY`` per session, never
  for a bearer, the system token, an unauthenticated request or a mounted app that does not run the gate (the
  hosted ``/mcp`` endpoint, the OAuth server);
* on a response that already sets or clears the session cookie (sign-out clears it);
* on a 401.
"""

from __future__ import annotations

from typing import Any

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app import auth

_OWN_COOKIE = f"{auth.SESSION_COOKIE}=".encode("latin-1")


class SlidingSessionCookie:
    """Re-issue the session cookie on the response of a request whose gate slid the session's idle deadline."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        # the dict ``request.state`` reads and writes; held here so the gate's note is seen when the response starts
        state: dict[str, Any] = scope.setdefault("state", {})

        async def send_with_cookie(message: Message) -> None:
            if message["type"] == "http.response.start":
                token = state.get(auth.SESSION_SLID_STATE)
                headers = list(message.get("headers") or [])
                if (
                    token
                    and message["status"] != 401
                    and not any(
                        name.lower() == b"set-cookie" and value.startswith(_OWN_COOKIE)
                        for name, value in headers
                    )
                ):
                    headers.append(
                        (b"set-cookie", auth.session_cookie_header(token).encode("latin-1"))
                    )
                    message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_with_cookie)
