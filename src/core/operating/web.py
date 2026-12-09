"""The operating mode on the web: writes refused while read-only, and what the client app shows
(docs/API.md section 18).

Read-only refuses every request that is not GET, HEAD or OPTIONS with `503 READ_ONLY`, before
any route reads it, except ALLOWED_IN_READ_ONLY: signing in and out (a session that ends must be
renewable, or read-only would sign everyone out within 15 minutes) and the translation of what
people read. What they write lives only as long as the installation's database: after a move or
a restore from a backup taken in read-only mode, people sign in again.
"""

import re

from fastapi import APIRouter
from starlette.types import ASGIApp, Receive, Scope, Send

from src.core import operating
from src.core.exceptions import error_responses, send_error
from src.core.operating import OperatingModeView, current_mode

READ_ONLY = "READ_ONLY"
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
# Each pattern matches a route of the app (tests/core/test_operating.py).
ALLOWED_IN_READ_ONLY: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("POST", re.compile(r"/api/v1/auth/magic-link(/redeem)?")),
    ("POST", re.compile(r"/api/v1/auth/password/login")),
    ("POST", re.compile(r"/api/v1/auth/refresh")),
    ("POST", re.compile(r"/api/v1/auth/logout")),
    ("DELETE", re.compile(r"/api/v1/auth/sessions(/[^/]+)?")),
    ("POST", re.compile(r"/api/v1/translations")),
)
_REFUSAL = {
    "error_code": READ_ONLY,
    "message": "The site is read-only for maintenance; changes are not possible for now.",
}


def refused_in_read_only(method: str, path: str) -> bool:
    if method in SAFE_METHODS:
        return False
    return not any(
        method == route_method and pattern.fullmatch(path)
        for route_method, pattern in ALLOWED_IN_READ_ONLY
    )


class ReadOnlyMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] == "http"
            and current_mode().read_only
            and refused_in_read_only(scope["method"], scope["path"])
        ):
            await send_error(send, 503, _REFUSAL)
            return
        await self.app(scope, receive, send)


# Without sign-in, so that the sign-in page can show it too.
router = APIRouter(
    prefix="/api/v1",
    tags=["core"],
    responses=error_responses({500: ["INTERNAL_SERVER_ERROR"]}),
)


@router.get("/operating-mode", response_model=OperatingModeView)
async def operating_mode() -> OperatingModeView:
    """No sign-in: read-only and the maintenance notice, as this process applies them."""
    state = current_mode().state(operating.utcnow())
    return OperatingModeView(read_only=state.read_only, maintenance=state.maintenance)
