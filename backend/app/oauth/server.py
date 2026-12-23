"""The authorization server's routes: the MCP SDK's own over ``AlphaDeckAuthProvider``
(docs/CONNECTORS.md).

``build_oauth_routes`` keeps the SDK's handlers and wraps them: our metadata document; ``/token``
failures counted in the issue log; the presented secret read for ``/token`` and ``/revoke``; a body
cap, the caller's address and ``iss`` on error redirects for ``/authorize``; a throttle on
``/register``, mounted only when dynamic registration is on. These routes sit outside the API's gate
and authenticate their own way.
"""

from __future__ import annotations

import base64
import binascii
import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import SplitResult, parse_qs, unquote, urlencode, urlsplit, urlunsplit

from mcp.server.auth.handlers.metadata import MetadataHandler
from mcp.server.auth.routes import build_metadata, cors_middleware, create_auth_routes
from mcp.server.auth.settings import ClientRegistrationOptions, RevocationOptions
from mcp.shared.auth import OAuthMetadata
from pydantic import AnyHttpUrl
from starlette.routing import Route
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app import access_issues
from app.client_address import client_address
from app.throttle import Reservation, SlidingWindow
from domain.settings import get_settings

from . import store
from .provider import (
    CLIENT_ADDRESS,
    PRESENTED_SECRET,
    AlphaDeckAuthProvider,
    Connection,
    connection_from,
)

METADATA_PATH = "/.well-known/oauth-authorization-server"
REGISTER_PATH = "/register"
AS_PATHS = (METADATA_PATH, "/authorize", "/token", REGISTER_PATH, "/revoke")
AUTH_METHODS = ["none", "client_secret_post", "client_secret_basic"]
MAX_FORM_BYTES = 64 * 1024
REGISTRATIONS_PER_ADDRESS_HOUR = 20
REGISTRATIONS_PER_DAY = 200


def registration_options() -> ClientRegistrationOptions:
    """Self-registration (``POST /register``) only when ``oauth_dynamic_registration`` is set (off by default)."""
    return ClientRegistrationOptions(
        enabled=get_settings().oauth_dynamic_registration,
        valid_scopes=list(store.SCOPES),
        default_scopes=[store.READ],
    )


def build_oauth_metadata(public_origin: str) -> OAuthMetadata:
    """The SDK's metadata document, plus the public-client auth method and the RFC 9207 ``iss`` flag."""
    metadata = build_metadata(
        AnyHttpUrl(public_origin),
        None,
        registration_options(),
        RevocationOptions(enabled=True),
    )
    metadata.token_endpoint_auth_methods_supported = list(AUTH_METHODS)
    metadata.revocation_endpoint_auth_methods_supported = list(AUTH_METHODS)
    metadata.authorization_response_iss_parameter_supported = True
    return metadata


async def _send_json(send: Send, status: int, body: bytes) -> None:
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode()),
                (b"cache-control", b"no-store"),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


async def _read_capped(receive: Receive, send: Send) -> bytes | None:
    """The whole request body, or None after answering 413 when it passes ``MAX_FORM_BYTES``."""
    chunks: list[bytes] = []
    size = 0
    more = True
    while more:
        message = await receive()
        if message["type"] != "http.request":
            break
        chunk = message.get("body", b"")
        size += len(chunk)
        if size > MAX_FORM_BYTES:
            await _send_json(send, 413, b'{"error":"invalid_request"}')
            return None
        chunks.append(chunk)
        more = message.get("more_body", False)
    return b"".join(chunks)


def _replaying(body: bytes, receive: Receive) -> Receive:
    replayed = False

    async def replay() -> Message:
        nonlocal replayed
        if not replayed:
            replayed = True
            return {"type": "http.request", "body": body, "more_body": False}
        return await receive()

    return replay


class _BodyCap:
    """Refuses a POST body over ``MAX_FORM_BYTES`` (413) before the SDK's handler reads it (the SDK's own cap is
    4 MB); replays the body unchanged otherwise."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] != "POST":
            await self.app(scope, receive, send)
            return
        body = await _read_capped(receive, send)
        if body is None:
            return
        await self.app(scope, _replaying(body, receive), send)


def _append_query(parts: SplitResult, **params: str) -> str:
    """The URL ``parts`` with ``params`` appended to its query, every existing parameter kept byte
    for byte. The SDK's ``construct_redirect_uri`` is not used: it drops blank values and groups
    repeated keys."""
    added = urlencode(params)
    query = f"{parts.query}&{added}" if parts.query else added
    return urlunsplit(parts._replace(query=query))


class _Authorize:
    """``/authorize``: the 64 KB body cap on a POST, the caller's address in ``CLIENT_ADDRESS`` for
    the provider's per-address limit, and ``iss`` on every error redirect.

    A 302 to anywhere but the consent page is the SDK's error redirect, built without ``iss``, so
    ``iss`` is appended unless already there."""

    def __init__(self, app: ASGIApp, *, public_origin: str) -> None:
        self.app = _BodyCap(app)
        self.issuer = store.issuer_for(public_origin)
        self.consent_prefix = f"{public_origin}/oauth/consent/"

    def _with_iss(self, location: str) -> str:
        if location.startswith(self.consent_prefix):
            return location
        parts = urlsplit(location)
        if "iss" in parse_qs(parts.query, keep_blank_values=True):
            return location
        return _append_query(parts, iss=self.issuer)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        async def with_iss(message: Message) -> None:
            if message["type"] == "http.response.start" and message["status"] == 302:
                message = {
                    **message,
                    "headers": [
                        (
                            (k, self._with_iss(v.decode("latin-1")).encode("latin-1"))
                            if k.lower() == b"location"
                            else (k, v)
                        )
                        for k, v in message.get("headers") or []
                    ],
                }
            await send(message)

        reset = CLIENT_ADDRESS.set(client_address(scope))
        try:
            await self.app(scope, receive, with_iss)
        finally:
            CLIENT_ADDRESS.reset(reset)


class _PresentedSecret:
    """Reads the client secret a POST presents (``client_secret`` in the form, or a Basic header) into
    ``PRESENTED_SECRET`` for the request, then replays the body to the SDK's handler unchanged. The body is capped
    at ``MAX_FORM_BYTES`` (``_BodyCap``'s rule)."""

    def __init__(self, app: ASGIApp, *, add_empty_secret: bool = False) -> None:
        self.app = app
        self.add_empty_secret = add_empty_secret

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] != "POST":
            await self.app(scope, receive, send)
            return
        body = await _read_capped(receive, send)
        if body is None:
            return
        secret = _secret_from(scope, body)
        if (
            self.add_empty_secret
            and _is_form(scope)
            and "client_secret"
            not in parse_qs(body.decode("utf-8", "replace"), keep_blank_values=True)
        ):
            body = body + (b"&" if body else b"") + b"client_secret="
            scope = {
                **scope,
                "headers": [
                    (k, str(len(body)).encode() if k == b"content-length" else v)
                    for k, v in scope.get("headers") or []
                ],
            }
        reset = PRESENTED_SECRET.set(secret)
        try:
            await self.app(scope, _replaying(body, receive), send)
        finally:
            PRESENTED_SECRET.reset(reset)


_ERROR_BODY_MAX = 4096


def _error_code(body: bytes) -> str | None:
    """The ``error`` field of an RFC 6749 error body, or None when the body is not one."""
    try:
        doc = json.loads(body.decode("utf-8", "replace"))
    except ValueError:  # quiet: the failure is still counted, under the code "other"
        return None
    error = doc.get("error") if isinstance(doc, dict) else None
    return error if isinstance(error, str) else None


class _TokenFailures:
    """``/token``: every error answer (4xx) is counted in the steward's issue log by its standard error code only
    (``access_issues.app_token_failed``): never the client id, a code, a token or a secret. The answer itself is
    passed on unchanged."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] != "POST":
            await self.app(scope, receive, send)
            return
        seen: dict[str, Any] = {"status": 0, "body": b""}

        async def watch(message: Message) -> None:
            if message["type"] == "http.response.start":
                seen["status"] = message["status"]
            elif (
                message["type"] == "http.response.body"
                and 400 <= seen["status"] < 500
                and len(seen["body"]) < _ERROR_BODY_MAX
            ):
                seen["body"] += message.get("body", b"")
            await send(message)

        await self.app(scope, receive, watch)
        if 400 <= seen["status"] < 500:
            access_issues.app_token_failed(_error_code(seen["body"]))


def _is_form(scope: Scope) -> bool:
    headers = dict(scope.get("headers") or [])
    content_type = headers.get(b"content-type", b"").decode("latin-1").lower()
    return content_type.startswith("application/x-www-form-urlencoded")


def _secret_from(scope: Scope, body: bytes) -> str | None:
    headers = dict(scope.get("headers") or [])
    raw = headers.get(b"authorization", b"").decode("latin-1")
    if raw.startswith("Basic "):
        try:
            decoded = base64.b64decode(raw[6:]).decode("utf-8")
        except (ValueError, UnicodeDecodeError, binascii.Error):
            return None  # quiet: a malformed header holds no secret for the client check
        if ":" in decoded:
            return unquote(decoded.split(":", 1)[1]) or None
        return None
    if _is_form(scope):
        values = parse_qs(body.decode("utf-8", "replace")).get("client_secret")
        return values[0] if values else None
    return None


@dataclass
class RegistrationThrottle:
    """In-process counts of successful registrations (``app.throttle.SlidingWindow``, the login throttle's)."""

    per_address_hour: int = REGISTRATIONS_PER_ADDRESS_HOUR
    per_day: int = REGISTRATIONS_PER_DAY
    clock: Callable[[], float] = time.monotonic
    _by_address: SlidingWindow = field(init=False)
    _all: SlidingWindow = field(init=False)

    def __post_init__(self) -> None:
        self._by_address = SlidingWindow(
            limit=self.per_address_hour, window_s=3600, clock=self.clock
        )
        self._all = SlidingWindow(limit=self.per_day, window_s=86400, clock=self.clock)

    def reserve(self, address: str) -> tuple[Reservation, Reservation] | None:
        """One place under each limit (the address's hour, the day's total), or None when either is reached.
        The caller commits both on a registration and releases both otherwise."""
        by_address = self._by_address.reserve(address)
        if by_address is None:
            return None
        overall = self._all.reserve("all")
        if overall is None:
            by_address.release()
            return None
        return by_address, overall

    def reset(self) -> None:
        self._by_address.reset()
        self._all.reset()


class _RegistrationThrottle:
    def __init__(self, app: ASGIApp, throttle: RegistrationThrottle) -> None:
        self.app = _BodyCap(app)
        self.throttle = throttle

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] != "POST":
            await self.app(scope, receive, send)
            return
        address = client_address(scope)
        places = self.throttle.reserve(address)  # before the handler runs, never after it
        if places is None:
            await _send_json(
                send,
                429,
                b'{"error":"invalid_client_metadata","error_description":"too many registrations; try later"}',
            )
            return
        status: dict[str, int] = {}

        async def watch(message: Message) -> None:
            if message["type"] == "http.response.start":
                status["code"] = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, watch)
            if status.get("code") == 201:
                by_address, overall = places
                # a limit is reported when this registration fills it, never on each 429 after (the issue log)
                if by_address.commit() >= self.throttle.per_address_hour > 0:
                    access_issues.app_signin_limit(access_issues.REGISTER_PER_ADDRESS)
                if overall.commit() >= self.throttle.per_day > 0:
                    access_issues.app_signin_limit(access_issues.REGISTER_PER_DAY)
        finally:
            for (
                place
            ) in places:  # anything but a 201 gives both places back (a no-op once committed)
                place.release()


@dataclass
class OAuthServer:
    routes: list[Route]
    provider: AlphaDeckAuthProvider
    metadata: OAuthMetadata
    throttle: RegistrationThrottle


def build_oauth_routes(
    public_origin: str,
    provider: AlphaDeckAuthProvider,
    *,
    throttle: RegistrationThrottle | None = None,
) -> OAuthServer:
    """The SDK's authorization-server routes over ``provider``, its metadata route replaced by ours. ``/register``
    is among them only when self-registration is on (read from the settings now, at startup)."""
    throttle = throttle or RegistrationThrottle()
    registration = registration_options()
    routes = create_auth_routes(
        provider,
        issuer_url=AnyHttpUrl(public_origin),
        client_registration_options=registration,
        revocation_options=RevocationOptions(enabled=True),
    )
    metadata = build_oauth_metadata(public_origin)
    out: list[Route] = []
    for route in routes:
        if route.path == METADATA_PATH:
            route = Route(
                METADATA_PATH,
                endpoint=cors_middleware(MetadataHandler(metadata).handle, ["GET", "OPTIONS"]),
                methods=["GET", "OPTIONS"],
            )
        elif route.path == "/token":
            route.app = _TokenFailures(_PresentedSecret(route.app))
        elif route.path == "/revoke":
            route.app = _PresentedSecret(route.app, add_empty_secret=True)
        elif route.path == "/authorize":
            route.app = _Authorize(route.app, public_origin=public_origin)
        elif route.path == REGISTER_PATH:
            route.app = _RegistrationThrottle(route.app, throttle)
        out.append(route)
    expected = [p for p in AS_PATHS if registration.enabled or p != REGISTER_PATH]
    assert sorted(r.path for r in out) == sorted(expected), [r.path for r in out]
    return OAuthServer(routes=out, provider=provider, metadata=metadata, throttle=throttle)


def mount_oauth(app: Any, settings: Any, connection: Connection | None = None) -> OAuthServer:
    """Append the authorization server's routes to the API (after the hosted endpoint's) and keep it on
    ``app.state.oauth``."""
    if connection is None:
        from db.session import connect_request

        connection = connection_from(connect_request)
    provider = AlphaDeckAuthProvider(connection, public_origin=settings.public_origin)
    server = build_oauth_routes(settings.public_origin, provider)
    app.router.routes.extend(server.routes)
    app.state.oauth = server
    return server
