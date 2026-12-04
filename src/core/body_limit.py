"""The request body limits of the edge, repeated in the backend (docs/API.md section 0, "Request
body limits"; docs/ARCHITECTURE.md 4.8).

Behind the edge (deploy/edge/environment.caddy) a larger body never arrives. Where the backend is
reached directly (local Docker, a host without the edge) this middleware stops it: a
`Content-Length` above the route's limit, or a body that grows past it while it arrives, is
answered `413 REQUEST_TOO_LARGE` before any route reads it, so nobody can make the backend hold
gigabytes in memory. The upload routes check their bodies themselves (a `Content-Length` first,
then a capped read, with their own errors such as `FILE_TOO_LARGE`), so they are left to it. The
table equals the edge's (tests/core/test_body_limit.py).
"""

import json
import re

from starlette.types import ASGIApp, Message, Receive, Scope, Send

DEFAULT_LIMIT = 1_000_000  # bytes, decimal like Caddy's "1MB"
# (method, path, limit, the route checks its body itself): the routes the edge allows more, in
# the edge's order.
ROUTE_LIMITS: tuple[tuple[str, re.Pattern[str], int, bool], ...] = (
    ("POST", re.compile(r"/api/v1/issues/[^/]+/photos"), 4_000_000, True),
    ("POST", re.compile(r"/api/v1/documents"), 20_000_000, True),
    # The spreadsheet upload checks itself too (5 MiB), but the rows of check and apply are JSON.
    ("POST", re.compile(r"/api/v1/setup/.*"), 8_000_000, False),
    # A list of up to 1 MiB of text inside JSON (docs/API.md section 7, bulk invitations).
    ("POST", re.compile(r"/api/v1/auth/invitations/bulk(/preview)?"), 2_000_000, False),
)


def body_limit(method: str, path: str) -> int | None:
    """The limit the middleware enforces; None for an upload route that checks itself."""
    for route_method, pattern, limit, self_checked in ROUTE_LIMITS:
        if method == route_method and pattern.fullmatch(path):
            return None if self_checked else limit
    return DEFAULT_LIMIT


def _declared(scope: Scope) -> int | None:
    for name, value in scope.get("headers", []):
        if name == b"content-length":
            return int(value) if value.isdigit() else None
    return None


async def _refuse(send: Send, limit: int) -> None:
    body = json.dumps(
        {
            "error_code": "REQUEST_TOO_LARGE",
            "message": f"The request body is larger than {limit} bytes.",
            "max_bytes": limit,
        }
    ).encode()
    await send(
        {
            "type": "http.response.start",
            "status": 413,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode()),
                (b"connection", b"close"),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


class BodyLimitMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        limit = body_limit(scope["method"], scope["path"])
        if limit is None:
            await self.app(scope, receive, send)
            return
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
