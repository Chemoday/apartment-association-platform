"""Per-author limits of posts and comments (task 018, security review DOS-05): each one may notify
people, so one account cannot flood them. Emergencies are never held back."""

import asyncio
from datetime import timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.database import build_engine
from src.core.event_bus import EventOutbox, InMemoryEventBus
from src.core.exceptions import DomainError
from src.modules.communication import service as communication_service
from src.modules.communication.models import Post
from src.modules.communication.schemas import PostCreateRequest, PostOrigin, PostType
from src.modules.communication.service import CommunicationService
from src.modules.property.service import ProfileService
from tests.communication.conftest import CommWorld
from tests.communication.test_api import API, as_user, emergency, publish
from tests.db_utils import MigratedDatabase
from tests.factories import create_demo_building


def _shrink(monkeypatch: pytest.MonkeyPatch, name: str, limit: int, window: timedelta) -> None:
    monkeypatch.setattr(communication_service, name, ((limit, window),))


async def test_an_author_writes_a_bounded_number_of_posts(
    api_client: AsyncClient, world: CommWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    _shrink(monkeypatch, "POST_LIMITS", 2, timedelta(hours=1))
    for _ in range(2):
        assert (await publish(api_client, world.owner_14)).status_code == 201

    refused = await publish(api_client, world.owner_14)

    assert refused.status_code == 429
    body = refused.json()
    assert (body["error_code"], body["reason"]) == ("RATE_LIMITED", "POST_LIMIT")
    assert 0 < body["retry_after_seconds"] <= 3600
    assert refused.headers["Retry-After"] == str(body["retry_after_seconds"])
    # Another author is not held back.
    assert (await publish(api_client, world.tenant_2)).status_code == 201


async def test_an_emergency_is_never_held_back(
    api_client: AsyncClient, world: CommWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    _shrink(monkeypatch, "POST_LIMITS", 1, timedelta(hours=1))
    assert (await publish(api_client, world.chairman)).status_code == 201
    assert (await publish(api_client, world.chairman)).status_code == 429

    await emergency(api_client, world.chairman)  # asserts 201


async def test_what_is_never_held_back_does_not_use_up_the_limit(
    api_client: AsyncClient,
    world: CommWorld,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _shrink(monkeypatch, "POST_LIMITS", 1, timedelta(hours=1))
    await emergency(api_client, world.chairman)
    from_calendar = await emergency(api_client, world.chairman)
    await db_session.execute(
        update(Post)
        .where(Post.id == from_calendar["id"])
        .values(post_type=PostType.OFFICIAL_NOTICE, origin=PostOrigin.MAINTENANCE)
    )
    await db_session.commit()

    assert (await publish(api_client, world.chairman)).status_code == 201


async def test_two_posts_of_one_author_at_once_are_counted_one_by_one(
    migrated_database: MigratedDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    _shrink(monkeypatch, "POST_LIMITS", 1, timedelta(hours=1))
    topic = PostCreateRequest(post_type=PostType.FORUM_TOPIC, title="Bikes", body="A rack?")
    async with migrated_database() as url:
        engine = build_engine(url)
        try:
            async with AsyncSession(engine, expire_on_commit=False) as session:
                author_id = (await create_demo_building(session)).owner_14.id
                await session.commit()
            async with AsyncSession(engine) as first, AsyncSession(engine) as second:
                services = []
                for session in (first, second):
                    author = await ProfileService(session).get_current_user(author_id)
                    outbox = EventOutbox(InMemoryEventBus())
                    services.append((CommunicationService(session, outbox), author))
                await services[0][0].create_post(services[0][1], topic)
                waiting = asyncio.create_task(services[1][0].create_post(services[1][1], topic))
                await asyncio.sleep(0.5)
                assert not waiting.done(), "the second post waits for the first one"
                await first.commit()
                with pytest.raises(DomainError) as refused:
                    await waiting
                assert refused.value.error_code == "RATE_LIMITED"
        finally:
            await engine.dispose()


async def test_an_author_writes_a_bounded_number_of_comments(
    api_client: AsyncClient, world: CommWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    post = await publish(api_client, world.owner_14)
    assert post.status_code == 201, post.text
    url = f"{API}/posts/{post.json()['id']}/comments"
    _shrink(monkeypatch, "COMMENT_LIMITS", 2, timedelta(minutes=1))
    for _ in range(2):
        response = await api_client.post(
            url, json={"body": "Yes!"}, headers=as_user(world.tenant_2)
        )
        assert response.status_code == 201, response.text

    refused = await api_client.post(url, json={"body": "Yes!"}, headers=as_user(world.tenant_2))

    assert refused.status_code == 429
    assert (refused.json()["error_code"], refused.json()["reason"]) == (
        "RATE_LIMITED",
        "COMMENT_LIMIT",
    )
    assert 0 < refused.json()["retry_after_seconds"] <= 60
    other = await api_client.post(url, json={"body": "Me too"}, headers=as_user(world.owner_14))
    assert other.status_code == 201, other.text


def test_the_limits_are_the_documented_ones() -> None:
    from src.modules.communication import policies

    assert policies.POST_LIMITS == ((60, timedelta(hours=1)), (300, timedelta(days=1)))
    assert policies.COMMENT_LIMITS == ((30, timedelta(minutes=1)), (600, timedelta(hours=1)))
