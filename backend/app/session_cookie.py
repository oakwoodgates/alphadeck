"""The session cookie slides with its server-side row (docs/AUTH.md, the ``session`` principal).

The gate is a dependency, and a dependency's injected ``Response`` is dropped when a route returns
its own response or raises, so this ASGI middleware re-issues the cookie
(``auth.session_cookie_header``) when the gate noted on ``request.state`` that the session's
deadline slid. It touches only ``http.response.start``, and never adds the cookie on a 401 or on a
response that already sets or clears it.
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
