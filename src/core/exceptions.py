"""Unified error payloads: {"error_code", "message", ...extra} for every error the API returns."""

import json
from collections.abc import Mapping, Sequence
from typing import Any

import structlog
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict
from sqlalchemy.exc import DBAPIError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import Send

logger = structlog.get_logger(__name__)

_HTTP_ERROR_CODES = {
    404: "NOT_FOUND",
    405: "METHOD_NOT_ALLOWED",
}


class DomainError(Exception):
    """Business-rule violation that maps to a predictable JSON error payload."""

    def __init__(
        self,
        status_code: int,
        error_code: str,
        message: str,
        extra: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ):
        super().__init__(message)
        self.status_code = status_code
        self.error_code = error_code
        self.message = message
        self.extra = extra or {}
        self.headers = headers


def rate_limited(wait_seconds: int, message: str, **extra: Any) -> DomainError:
    """429 RATE_LIMITED (docs/API.md section 0 and its Limits table): `retry_after_seconds` in the
    body and the Retry-After header; `extra` adds what the client may show (a `reason`)."""
    wait = max(int(wait_seconds), 1)
    return DomainError(
        status_code=429,
        error_code="RATE_LIMITED",
        message=message,
        extra={"retry_after_seconds": wait, **extra},
        headers={"Retry-After": str(wait)},
    )


def not_found(error_code: str, message: str) -> DomainError:
    """A 404 (docs/BACKEND_CONVENTIONS.md 3). Give "does not exist" and "not yours" the same
    answer, so ids cannot be probed."""
    return DomainError(status_code=404, error_code=error_code, message=message)


def error_payload(exc: DomainError) -> dict[str, Any]:
    return {"error_code": exc.error_code, "message": exc.message, **exc.extra}


async def domain_error_handler(request: Request, exc: DomainError) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status_code, content=error_payload(exc), headers=exc.headers
    )


# A 422 lists at most this many errors, the first ones: a body of thousands of invalid items must
# not make an answer of megabytes (audit DOS-10).
MAX_VALIDATION_ERRORS = 50


async def validation_error_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    # The submitted values ("input") are deliberately not echoed back.
    errors = [
        {"loc": list(error["loc"]), "message": error["msg"], "type": error["type"]}
        for error in exc.errors()[:MAX_VALIDATION_ERRORS]
    ]
    return JSONResponse(
        status_code=422,
        content={
            "error_code": "VALIDATION_ERROR",
            "message": "The request is invalid.",
            "errors": errors,
        },
    )


async def http_error_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "error_code": _HTTP_ERROR_CODES.get(exc.status_code, f"HTTP_{exc.status_code}"),
            "message": str(exc.detail),
        },
        headers=exc.headers,
    )


async def send_error(
    send: Send,
    status: int,
    payload: dict[str, Any],
    *,
    close: bool = False,
    headers: dict[str, str] | None = None,
) -> None:
    """An error in the format above, sent by a plain ASGI middleware before any route runs;
    `close` ends the connection (a body that is not read)."""
    body = json.dumps(payload).encode()
    raw_headers = [
        (b"content-type", b"application/json"),
        (b"content-length", str(len(body)).encode()),
        *((name.lower().encode(), value.encode()) for name, value in (headers or {}).items()),
    ]
    if close:
        raw_headers.append((b"connection", b"close"))
    await send({"type": "http.response.start", "status": status, "headers": raw_headers})
    await send({"type": "http.response.body", "body": body})


LOCK_NOT_AVAILABLE = "55P03"  # lock_not_available: lock_timeout ran out
QUERY_CANCELED = "57014"  # query_canceled: statement_timeout ran out
# The database refused to wait any longer (src/core/database.py, APP_CONNECTION_LIMITS).
_BUSY_SQLSTATES = frozenset({QUERY_CANCELED, LOCK_NOT_AVAILABLE})
BUSY_RETRY_SECONDS = 5


def sqlstate(error: BaseException) -> str | None:
    """The SQLSTATE anywhere in the chain of a database error."""
    seen: BaseException | None = error
    while seen is not None:
        for candidate in (seen, getattr(seen, "orig", None)):
            state = getattr(candidate, "sqlstate", None)
            if state:
                return str(state)
        seen = seen.__cause__ or seen.__context__
    return None


def _busy() -> JSONResponse:
    return JSONResponse(
        status_code=503,
        content={
            "error_code": "SERVICE_BUSY",
            "message": "The server is busy. Please try again in a moment.",
            "retry_after_seconds": BUSY_RETRY_SECONDS,
        },
        headers={"Retry-After": str(BUSY_RETRY_SECONDS)},
    )


async def pool_timeout_handler(request: Request, exc: PoolTimeoutError) -> JSONResponse:
    """No pooled connection came free within POOL_TIMEOUT_SECONDS: busy, not broken."""
    logger.warning("database_busy", reason="pool_timeout")
    return _busy()


async def database_error_handler(request: Request, exc: DBAPIError) -> JSONResponse:
    """A statement or lock wait cut off by the app's connection limits is busy (503); any other
    database error stays an unexpected one (500)."""
    state = sqlstate(exc)
    if state not in _BUSY_SQLSTATES:
        raise exc
    logger.warning("database_busy", reason="time_limit", sqlstate=state)
    return _busy()


def register_exception_handlers(app: FastAPI) -> None:
    app.add_exception_handler(DomainError, domain_error_handler)
    app.add_exception_handler(RequestValidationError, validation_error_handler)
    app.add_exception_handler(StarletteHTTPException, http_error_handler)
    app.add_exception_handler(PoolTimeoutError, pool_timeout_handler)
    app.add_exception_handler(DBAPIError, database_error_handler)


# --- OpenAPI contract (docs/openapi.json) ---------------------------------------------------------


class ValidationErrorItem(BaseModel):
    loc: list[str | int]
    message: str
    type: str


class ErrorResponse(BaseModel):
    """Body of every error response. The frontend picks its text by error_code.

    Some errors add fields of their own (e.g. `required_confirmation_level`,
    `allowed_statuses`, `unknown_apartment_ids`); docs/API.md lists them per endpoint.
    """

    model_config = ConfigDict(extra="allow")

    error_code: str
    message: str
    errors: list[ValidationErrorItem] | None = None  # only for VALIDATION_ERROR
    trace_id: str | None = None  # only for INTERNAL_SERVER_ERROR


AUTH_ERRORS = ("NOT_AUTHENTICATED", "INVALID_TOKEN", "UNKNOWN_USER")

_STATUS_TITLES = {
    400: "Bad request",
    401: "Not authenticated",
    403: "Forbidden",
    404: "Not found (or not visible to the caller)",
    408: "Request timeout",
    409: "Conflict with the current state",
    411: "Length required",
    413: "Payload too large",
    415: "Unsupported media type",
    422: "Invalid input",
    429: "Too many requests (see retry_after_seconds and the Retry-After header)",
    500: "Internal server error",
    503: "Service unavailable",
    507: "Insufficient storage",
}


def error_responses(codes: Mapping[int, Sequence[str]]) -> dict[int | str, dict[str, Any]]:
    """OpenAPI `responses` for the given status codes, each listing its possible error_codes.

    Every endpoint that takes parameters must list 422 (with VALIDATION_ERROR), otherwise FastAPI
    documents its own HTTPValidationError shape, which this API never returns.
    """
    return {
        status: {
            "model": ErrorResponse,
            "description": f"{_STATUS_TITLES[status]}. error_code: "
            + ", ".join(f"`{code}`" for code in error_codes),
        }
        for status, error_codes in sorted(codes.items())
    }
