"""The backend repeats the edge's request body limits (docs/API.md section 0, "Request body
limits"), and every answer carries the security headers (docs/ARCHITECTURE.md 4.8)."""

import re
import uuid
from collections.abc import AsyncIterator
from pathlib import Path

import jwt
import pytest
from httpx import ASGITransport, AsyncClient

from src.core import body_limit as body_limit_module
from src.core.body_limit import (
    DEFAULT_LIMIT,
    ROUTE_LIMITS,
    RouteLimit,
    body_limit,
    needs_sign_in,
)
from src.core.config import Settings, get_settings
from src.core.headers import APP_CSP, DOCS_CSP
from src.core.security import create_access_token
from src.main import create_app

EDGE = Path(__file__).resolve().parents[2] / "deploy" / "edge" / "site.caddy"
_SIZES = {"MB": 1_000_000, "KB": 1_000}


def _edge_table() -> tuple[list[tuple[str, str, int]], int]:
    """(method, path regex, bytes) of every matcher with a body limit, and the default limit."""
    text = EDGE.read_text()
    routes = []
    for name, block in re.findall(r"^@(\w+) \{(.*?)\n\}", text, re.S | re.M):
        method = re.search(r"method (\w+)", block).group(1)
        regexp = re.search(r"path_regexp \^(\S+)\$", block)
        path = regexp.group(1) if regexp else re.search(r"path (\S+)", block).group(1)
        path = path if regexp else re.escape(path).replace(r"\*", ".*")
        size = re.search(rf"handle @{name} \{{.*?max_size (\d+)(\w+)", text, re.S).groups()
        routes.append((method, path, int(size[0]) * _SIZES[size[1]]))
    default = re.search(r"handle \{\s*request_body \{\s*max_size (\d+)(\w+)", text).groups()
    return routes, int(default[0]) * _SIZES[default[1]]


def test_the_backend_limits_equal_the_edge() -> None:
    routes, default = _edge_table()
    assert default == DEFAULT_LIMIT
    assert [
        (route.method, route.path.pattern.replace("\\", ""), route.limit) for route in ROUTE_LIMITS
    ] == [(m, p.replace("\\", ""), b) for m, p, b in routes]


@pytest.mark.parametrize(
    ("method", "path", "limit"),
    [
        ("POST", "/api/v1/issues/0b3a/photos", None),  # the upload checks itself
        ("POST", "/api/v1/documents", None),
        ("POST", "/api/v1/setup/check", 8_000_000),
        ("POST", "/api/v1/setup/csv", 8_000_000),
        ("POST", "/api/v1/setup/draft", DEFAULT_LIMIT),  # a draft's request is small
        ("POST", "/api/v1/auth/invitations/bulk/preview", 2_000_000),
        ("POST", "/api/v1/auth/invitations/bulk", 2_000_000),
        ("GET", "/api/v1/documents", DEFAULT_LIMIT),
        ("POST", "/api/v1/issues/0b3a/photos/1", DEFAULT_LIMIT),
        ("POST", "/api/v1/auth/magic-link", DEFAULT_LIMIT),
    ],
)
def test_each_route_gets_its_limit(method: str, path: str, limit: int | None) -> None:
    assert body_limit(method, path) == limit


async def test_a_declared_length_above_the_limit_is_refused_before_reading(
    client: AsyncClient,
) -> None:
    response = await client.post(
        "/api/v1/auth/magic-link",
        content=b"x" * (DEFAULT_LIMIT + 1),
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 413
    assert response.json() == {
        "error_code": "REQUEST_TOO_LARGE",
        "message": f"The request body is larger than {DEFAULT_LIMIT} bytes.",
        "max_bytes": DEFAULT_LIMIT,
    }
    assert response.headers["x-content-type-options"] == "nosniff"


async def test_a_body_without_a_length_is_cut_off_when_it_grows_too_large(
    client: AsyncClient,
) -> None:
    async def chunks() -> AsyncIterator[bytes]:
        for _ in range(30):
            yield b"x" * 100_000  # 3 MB in all, never announced

    response = await client.post(
        "/api/v1/auth/magic-link",
        content=chunks(),
        headers={"Content-Type": "application/json"},
    )
    assert (response.status_code, response.json()["error_code"]) == (413, "REQUEST_TOO_LARGE")


async def test_a_larger_route_is_not_refused_by_the_default(client: AsyncClient) -> None:
    response = await client.post(
        "/api/v1/setup/csv",
        content=b"x" * (2 * DEFAULT_LIMIT),
        headers={"Content-Type": "text/csv", "X-Demo-User-Id": "not-an-id"},
    )
    # Within its 8 MB: through to the route, which refuses the demo id.
    assert (response.status_code, response.json()["error_code"]) == (401, "UNKNOWN_USER")


@pytest.mark.parametrize(
    ("method", "path", "needed"),
    [
        ("POST", "/api/v1/setup/check", True),
        ("POST", "/api/v1/setup/apply", True),
        ("POST", "/api/v1/setup/csv", True),
        ("POST", "/api/v1/auth/invitations/bulk", True),
        ("POST", "/api/v1/auth/invitations/bulk/preview", True),
        ("POST", "/api/v1/setup/draft", False),
        ("POST", "/api/v1/documents", False),  # the upload reads its body after the sign-in
        ("POST", "/api/v1/auth/magic-link", False),
    ],
)
def test_the_routes_of_large_json_need_a_sign_in(method: str, path: str, needed: bool) -> None:
    assert needs_sign_in(method, path) is needed


class _CountingBody:
    """A streamed body that records how much of it the server read."""

    def __init__(self) -> None:
        self.read = 0

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for _ in range(10):
            self.read += 1
            yield b"x" * 100_000


async def _post_rows(headers: dict[str, str], *, demo: bool = True) -> tuple[int, str, int]:
    settings = Settings(**{**get_settings().model_dump(), "DEMO_MODE_ENABLED": demo})
    body = _CountingBody()
    transport = ASGITransport(app=create_app(settings))
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/api/v1/setup/check",
            content=body,
            headers={"Content-Type": "application/json", **headers},
        )
    return response.status_code, response.json()["error_code"], body.read


@pytest.mark.parametrize(
    ("headers", "demo", "error_code"),
    [
        ({}, True, "NOT_AUTHENTICATED"),
        ({"Authorization": "Bearer forged.token.value"}, True, "INVALID_TOKEN"),
        ({"X-Demo-User-Id": str(uuid.uuid4())}, False, "NOT_AUTHENTICATED"),  # demo mode off
    ],
)
async def test_a_large_json_body_without_a_sign_in_is_refused_unread(
    headers: dict[str, str], demo: bool, error_code: str
) -> None:
    """FastAPI parses a body before the route checks the caller (audit DOS-01)."""
    status, code, read = await _post_rows(headers, demo=demo)

    assert (status, code) == (401, error_code)
    assert read <= 1, "the body was not read"


@pytest.mark.parametrize("scheme", ["Bearer", "bearer"])
async def test_a_signed_token_lets_the_body_through_to_the_route(scheme: str) -> None:
    token = create_access_token(uuid.uuid4(), get_settings())

    _, code, read = await _post_rows({"Authorization": f"{scheme} {token}"}, demo=False)

    assert code != "NOT_AUTHENTICATED"
    assert read == 10, "the route read the body"


async def test_a_signed_token_that_is_not_an_access_token_is_refused_unread() -> None:
    settings = get_settings()
    claims = {"sub": str(uuid.uuid4()), "exp": 2_000_000_000, "typ": "refresh"}
    token = jwt.encode(
        claims, settings.JWT_SECRET_KEY.get_secret_value(), algorithm=settings.JWT_ALGORITHM
    )

    status, code, read = await _post_rows({"Authorization": f"Bearer {token}"}, demo=False)

    assert (status, code) == (401, "INVALID_TOKEN")
    assert read <= 1


async def test_an_upload_over_a_megabyte_reaches_its_own_check(client: AsyncClient) -> None:
    response = await client.post(
        "/api/v1/issues/00000000-0000-0000-0000-000000000001/photos",
        content=b"x" * 1_500_000,
        headers={"Content-Type": "image/jpeg"},
    )
    assert response.status_code == 401  # not REQUEST_TOO_LARGE: the photo route decides


async def test_every_answer_forbids_framing_by_other_sites_and_sniffing(
    client: AsyncClient,
) -> None:
    response = await client.get("/health")
    assert response.headers["x-frame-options"] == "SAMEORIGIN"
    assert response.headers["content-security-policy"] == APP_CSP
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["referrer-policy"] == "no-referrer"


async def test_the_client_may_load_only_from_its_own_origin(client: AsyncClient) -> None:
    """Task 012 (audit H-4): a full policy, not only framing, on every answer (the client page
    itself: tests/core/test_frontend.py)."""
    for path in ("/", "/login", "/api/v1/health"):
        policy = (await client.get(path)).headers["content-security-policy"]
        directives = dict(part.strip().split(" ", 1) for part in policy.split(";"))
        assert directives["default-src"] == "'self'"
        assert directives["script-src"] == "'self'"  # no inline script, no eval, no CDN
        assert directives["style-src"] == "'self'"
        assert directives["object-src"] == "'none'"
        assert directives["base-uri"] == "'self'"
        assert directives["form-action"] == "'self'"
        assert directives["frame-ancestors"] == "'self'"
        assert "unsafe" not in policy and "http" not in policy


async def test_the_api_documentation_keeps_only_the_framing_rule(client: AsyncClient) -> None:
    """Swagger UI and ReDoc load their scripts from a CDN; they exist on local, dev and test."""
    for path in ("/docs", "/redoc"):
        assert (await client.get(path)).headers["content-security-policy"] == DOCS_CSP
    assert (await client.get("/docsx")).headers["content-security-policy"] == APP_CSP


async def test_a_route_that_checks_its_own_body_can_still_need_a_sign_in(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The sign-in is checked before a self-checked route is left alone (a future upload)."""
    upload = RouteLimit("POST", re.compile(r"/api/v1/future-upload"), 4_000_000, True, True)
    monkeypatch.setattr(body_limit_module, "ROUTE_LIMITS", (*ROUTE_LIMITS, upload))

    response = await client.post("/api/v1/future-upload", content=b"x")

    assert (response.status_code, response.json()["error_code"]) == (401, "NOT_AUTHENTICATED")
