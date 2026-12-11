"""The request body limits of the edge, repeated in the backend (docs/API.md section 0, "Request
body limits"; docs/ARCHITECTURE.md 4.8).

Behind the edge (deploy/edge/site.caddy) a larger body never arrives. Where the backend is
reached directly (local Docker, a host without the edge) this middleware stops it: a
`Content-Length` above the route's limit, or a body that grows past it while it arrives, is
answered `413 REQUEST_TOO_LARGE` before any route reads it, so nobody can make the backend hold
gigabytes in memory. The upload routes check their bodies themselves (a `Content-Length` first,
then a capped read, with their own errors such as `FILE_TOO_LARGE`), so they are left to it. The
table equals the edge's (tests/core/test_body_limit.py).

FastAPI reads and parses a JSON body before the dependencies that check the caller, so the
routes marked `signed_in` (the setup wizard, the bulk invitations) refuse a body without a
validly signed access token (or, in demo mode, the demo header) before reading it: no
anonymous client makes the process hold and parse megabytes (audit DOS-01). The session itself is
checked by the route, as always.
"""

import re
from typing import NamedTuple

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from src.core.config import Settings, get_settings
from src.core.exceptions import DomainError, error_payload, send_error
from src.core.security import DEMO_USER_HEADER, decode_access_token

DEFAULT_LIMIT = 1_000_000  # bytes, decimal like Caddy's "1MB"


class RouteLimit(NamedTuple):
    method: str
    path: re.Pattern[str]
    limit: int
    self_checked: bool  # the route checks its body itself: the middleware leaves it alone
    signed_in: bool  # a body is refused unread without a signed-in caller (audit DOS-01)


# The routes the edge allows more, in the edge's order. A new route with a raised limit decides
# `signed_in` here: True for a route whose body FastAPI would parse before checking the caller.
ROUTE_LIMITS: tuple[RouteLimit, ...] = (
    RouteLimit("POST", re.compile(r"/api/v1/issues/[^/]+/photos"), 4_000_000, True, False),
    RouteLimit("POST", re.compile(r"/api/v1/documents"), 20_000_000, True, False),
    # The spreadsheet upload checks itself too (5 MiB), but the rows of check and apply are JSON.
    RouteLimit("POST", re.compile(r"/api/v1/setup/(csv|check|apply)"), 8_000_000, False, True),
    # A list of up to 1 MiB of text inside JSON (docs/API.md section 7, bulk invitations).
    RouteLimit(
        "POST", re.compile(r"/api/v1/auth/invitations/bulk(/preview)?"), 2_000_000, False, True
    ),
)


def _route(method: str, path: str) -> RouteLimit | None:
    return next(
        (route for route in ROUTE_LIMITS if method == route.method and route.path.fullmatch(path)),
        None,
    )


def body_limit(method: str, path: str) -> int | None:
    """The limit the middleware enforces; None for an upload route that checks itself."""
    route = _route(method, path)
    if route is None:
        return DEFAULT_LIMIT
    return None if route.self_checked else route.limit


def needs_sign_in(method: str, path: str) -> bool:
    """Whether a body of the route is refused unread unless the request carries a signed-in
    caller."""
    route = _route(method, path)
    return route is not None and route.signed_in


def _not_signed_in(scope: Scope) -> DomainError | None:
    """The 401 of a request with neither a validly signed access token nor, in demo mode, the
    demo header; None when it has one."""
    app = scope.get("app")
    settings: Settings = getattr(getattr(app, "state", None), "settings", None) or get_settings()
    headers = dict(scope.get("headers", []))
    scheme, _, token = headers.get(b"authorization", b"").decode("latin-1").partition(" ")
    if scheme.lower() == "bearer" and token:
        try:
            decode_access_token(token.strip(), settings)
        except DomainError as error:
            return error
        return None
    if settings.DEMO_MODE_ENABLED and DEMO_USER_HEADER.lower().encode() in headers:
        return None
    return DomainError(
        401,
        "NOT_AUTHENTICATED",
        "Authentication is required.",
        headers={"WWW-Authenticate": "Bearer"},
    )


def _declared(scope: Scope) -> int | None:
    for name, value in scope.get("headers", []):
        if name == b"content-length":
            return int(value) if value.isdigit() else None
    return None


async def _refuse(send: Send, limit: int) -> None:
    payload = {
        "error_code": "REQUEST_TOO_LARGE",
        "message": f"The request body is larger than {limit} bytes.",
        "max_bytes": limit,
    }
    await send_error(send, 413, payload, close=True)


class BodyLimitMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        route = _route(scope["method"], scope["path"])
        # The sign-in first: a route that checks its own body may still want it.
        if route is not None and route.signed_in and (error := _not_signed_in(scope)) is not None:
            await send_error(send, 401, error_payload(error), close=True, headers=error.headers)
            return
        if route is not None and route.self_checked:
            await self.app(scope, receive, send)
            return
        limit = route.limit if route is not None else DEFAULT_LIMIT
        declared = _declared(scope)
        if declared is not None and declared > limit:
            await _refuse(send, limit)
            return

        received = 0
        started = refused = False

        async def limited_receive() -> Message:
            nonlocal received, refused
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    # A body without a Content-Length (or a lying one) that grew too large: answer
                    # now (unless the route has started its answer already), and let the route
                    # see a disconnect, so it stops reading.
                    if not started and not refused:
                        # Before sending: a streaming route may send while this runs.
                        refused = True
                        await _refuse(send, limit)
                    return {"type": "http.disconnect"}
            return message

        async def guarded_send(message: Message) -> None:
            nonlocal started
            if refused:
                return  # the 413 went out already; whatever the route answers is dropped
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, limited_receive, guarded_send)
        except Exception:
            if refused:
                return  # the route failed on the disconnect we caused; the client has its 413
            raise
