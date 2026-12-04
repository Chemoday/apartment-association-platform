"""The backend repeats the edge's request body limits (docs/API.md section 0, "Request body
limits"), and every answer carries the security headers (docs/ARCHITECTURE.md 4.8)."""

import re
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from httpx import AsyncClient

from src.core.body_limit import DEFAULT_LIMIT, ROUTE_LIMITS, body_limit

EDGE = Path(__file__).resolve().parents[2] / "deploy" / "edge" / "environment.caddy"
_SIZES = {"MB": 1_000_000, "KB": 1_000}


def _edge_table() -> tuple[list[tuple[str, str, int]], int]:
    """(method, path regex, bytes) of every matcher with a body limit, and the default limit."""
    text = EDGE.read_text()
    routes = []
    for name, block in re.findall(r"^\t@(\w+) \{(.*?)\n\t\}", text, re.S | re.M):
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
    assert [(m, p.pattern.replace("\\", ""), b) for m, p, b, _ in ROUTE_LIMITS] == [
        (m, p.replace("\\", ""), b) for m, p, b in routes
    ]


@pytest.mark.parametrize(
    ("method", "path", "limit"),
    [
        ("POST", "/api/v1/issues/0b3a/photos", None),  # the upload checks itself
        ("POST", "/api/v1/documents", None),
        ("POST", "/api/v1/setup/check", 8_000_000),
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
        headers={"Content-Type": "text/csv"},
    )
    # Within its 8 MB: through to the route, which wants a sign-in.
    assert response.status_code == 401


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
    assert response.headers["content-security-policy"] == "frame-ancestors 'self'"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["referrer-policy"] == "no-referrer"
