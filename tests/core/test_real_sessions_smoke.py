"""The main GET routes outside demo mode, with real sign-in sessions (task 014, audit M-18).

The rest of the suite runs in demo mode (X-Demo-User-Id) with session-less tokens allowed. Here the
app has neither: a demo header is refused, and every GET route without a path parameter answers
a resident and the chairman, signed in through AuthService, without a server error and without
another person's e-mail or phone.
"""

import re
from collections.abc import AsyncIterator

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.config import Settings, get_settings
from src.main import create_app
from src.modules.auth.schemas import AuthMethod
from src.modules.auth.service import AuthService
from src.modules.property.models import User
from tests.factories import DemoBuilding, create_demo_building

# A file download is not about who asks the list; the rest of /api/ is.
SKIPPED = re.compile(r"/export")
# A route that needs a query to answer at all gets one.
QUERY = {"/api/v1/maintenance/report": {"year": "2026"}}
# These must answer 200 to both roles: a real session that broke into 403 everywhere would fail.
MUST_ANSWER = (
    "/api/v1/property/me",
    "/api/v1/property/building",
    "/api/v1/communication/posts",
    "/api/v1/notifications/feed",
    "/api/v1/meters/my-dashboard",
    "/api/v1/auth/sessions",
    "/api/v1/issues",
)


@pytest.fixture
def app(span_exporter: InMemorySpanExporter) -> FastAPI:
    """The app as on a real installation: no demo header, no token without a session."""
    settings = Settings(
        **{
            **get_settings().model_dump(),
            "DEMO_MODE_ENABLED": False,
            "AUTH_ALLOW_SESSIONLESS_TOKENS": False,
        }
    )
    return create_app(settings)


@pytest.fixture
async def https_client(db_app: FastAPI) -> AsyncIterator[AsyncClient]:
    async with AsyncClient(transport=ASGITransport(app=db_app), base_url="https://test") as client:
        yield client


@pytest.fixture
async def demo(db_session: AsyncSession) -> DemoBuilding:
    return await create_demo_building(db_session)


async def _bearer(db_session: AsyncSession, user: User, app: FastAPI) -> dict[str, str]:
    issued = await AuthService(db_session, app.state.settings).start_session(
        user.id, AuthMethod.MAGIC_LINK, "Mozilla/5.0"
    )
    await db_session.flush()
    return {"Authorization": f"Bearer {issued.response.access_token}"}


def _get_routes(app: FastAPI) -> list[str]:
    return sorted(
        path
        for path, operations in app.openapi()["paths"].items()
        if "get" in operations
        and "{" not in path
        and path.startswith("/api/")
        and not SKIPPED.search(path)
    )


def _contacts(user: User) -> set[str]:
    found = {value for value in (user.email, user.phone) if value}
    if user.phone:
        found.add(re.sub(r"[^\d+]", "", user.phone))
    return found


async def test_the_demo_header_is_refused_outside_demo_mode(
    https_client: AsyncClient, demo: DemoBuilding
) -> None:
    response = await https_client.get(
        "/api/v1/property/me", headers={"X-Demo-User-Id": str(demo.chairman.id)}
    )
    assert response.status_code == 401


@pytest.mark.parametrize("who", ["owner_14", "chairman"])
async def test_every_get_route_answers_a_real_session_without_another_persons_contacts(
    https_client: AsyncClient,
    db_session: AsyncSession,
    db_app: FastAPI,
    demo: DemoBuilding,
    who: str,
) -> None:
    me: User = getattr(demo, who)
    others = [demo.owner_14, demo.tenant_2, demo.chairman]
    foreign = set().union(*(_contacts(user) for user in others if user.id != me.id))
    headers = await _bearer(db_session, me, db_app)
    # Authored content, so the posts and their comments are no empty list: a resident's topic
    # with a comment of the tenant, each through a real session.
    owner = await _bearer(db_session, demo.owner_14, db_app)
    tenant = await _bearer(db_session, demo.tenant_2, db_app)
    topic = await https_client.post(
        "/api/v1/communication/posts",
        json={"post_type": "FORUM_TOPIC", "title": "Bike rack", "body": "What do you think?"},
        headers=owner,
    )
    assert topic.status_code == 201, topic.text
    comment = await https_client.post(
        f"/api/v1/communication/posts/{topic.json()['id']}/comments",
        json={"body": "Good idea."},
        headers=tenant,
    )
    assert comment.status_code == 201, comment.text
    routes = _get_routes(db_app) + [f"/api/v1/communication/posts/{topic.json()['id']}"]
    assert len(routes) > 20  # the filter must leave the main routes

    failures = []
    for path in routes:
        response = await https_client.get(path, params=QUERY.get(path), headers=headers)
        if response.status_code >= 500 or response.status_code == 401:
            failures.append(f"{path}: {response.status_code}")
        if path in MUST_ANSWER and response.status_code != 200:
            failures.append(f"{path}: {response.status_code}, not 200")
        leaked = [value for value in foreign if value in response.text]
        if leaked:
            failures.append(f"{path}: shows another person's contact")
    assert failures == []
