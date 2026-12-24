"""One external notice per person in a while (task 018, security review DOS-05), per apartment
for what residents write and per thread for the board: messages fill the feed, not the
mailboxes. The e-mail world of test_dispatcher.py.
"""

import asyncio
import uuid
from datetime import timedelta

from httpx import AsyncClient
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.config import Settings
from src.core.database import build_engine
from src.modules.notifications.models import Delivery
from src.modules.notifications.policies import THREAD_EVENT_TYPES, THREAD_NOTICE_COOLDOWN
from src.modules.notifications.routing import ExternalCooldown
from src.modules.notifications.schemas import (
    Channel,
    DeliveryStatus,
    NotificationEventType,
    SubjectType,
)
from src.modules.notifications.service import NotificationsSubscriber
from src.modules.property.schemas import RecipientDTO
from tests.db_utils import MigratedDatabase
from tests.factories import create_demo_building, create_membership, create_user
from tests.notifications.conftest import NotifWorld
from tests.notifications.test_dispatcher import (  # noqa: F401 - fixtures of the e-mail world
    app,
    bearer,
    email_settings,
    mailboxes,
)

COMM = "/api/v1/communication"


async def _write(
    client: AsyncClient, author, settings: Settings, post_id: str | None, world, apartment=None
):
    if post_id is None:
        response = await client.post(
            f"{COMM}/posts",
            json={
                "post_type": "APARTMENT_THREAD",
                "title": "Debt for October",
                "body": "You owe 120 EUR.",
                "target_scope": "APARTMENT_LIST",
                "target_apartment_ids": [str((apartment or world.apt_14).id)],
            },
            headers=bearer(author, settings),
        )
    else:
        response = await client.post(
            f"{COMM}/posts/{post_id}/comments",
            json={"body": "One more thing."},
            headers=bearer(author, settings),
        )
    assert response.status_code == 201, response.text
    return response.json()["id"] if post_id is None else post_id


async def _rows(session: AsyncSession, user, channel: Channel) -> list[Delivery]:
    return list(
        await session.scalars(
            select(Delivery).where(Delivery.user_id == user.id, Delivery.channel == channel)
        )
    )


async def test_a_busy_thread_sends_one_external_notice_and_keeps_every_message_in_the_feed(
    api_client: AsyncClient,
    world: NotifWorld,
    db_session: AsyncSession,
    mailboxes: dict[str, str],  # noqa: F811
    email_settings: Settings,  # noqa: F811
) -> None:
    post_id = await _write(api_client, world.chairman, email_settings, None, world)
    for _ in range(3):
        await _write(api_client, world.chairman, email_settings, post_id, world)

    assert len(await _rows(db_session, world.owner_14, Channel.IN_APP)) == 4
    (mail,) = await _rows(db_session, world.owner_14, Channel.EMAIL)

    # Once the cooldown has passed, the next message is sent outside the app again.
    await db_session.execute(
        update(Delivery)
        .where(Delivery.id == mail.id)
        .values(created_at=Delivery.created_at - THREAD_NOTICE_COOLDOWN - timedelta(seconds=1))
    )
    await db_session.commit()
    await _write(api_client, world.chairman, email_settings, post_id, world)

    assert len(await _rows(db_session, world.owner_14, Channel.EMAIL)) == 2
    assert len(await _rows(db_session, world.owner_14, Channel.IN_APP)) == 5


async def _co_resident(session: AsyncSession, world: NotifWorld):
    user = await create_user(session, world.building, "Olga Petrova", email="olga@example.com")
    await create_membership(session, user, world.apt_14)
    await session.commit()
    return user


async def test_new_threads_of_a_resident_share_one_external_notice(
    api_client: AsyncClient,
    world: NotifWorld,
    db_session: AsyncSession,
    mailboxes: dict[str, str],  # noqa: F811
    email_settings: Settings,  # noqa: F811
) -> None:
    author = await _co_resident(db_session, world)
    for _ in range(3):
        await _write(api_client, author, email_settings, None, world)

    assert len(await _rows(db_session, world.owner_14, Channel.IN_APP)) == 3
    assert len(await _rows(db_session, world.owner_14, Channel.EMAIL)) == 1


async def test_each_apartment_has_its_own_external_notice(
    api_client: AsyncClient,
    world: NotifWorld,
    db_session: AsyncSession,
    mailboxes: dict[str, str],  # noqa: F811
    email_settings: Settings,  # noqa: F811
) -> None:
    author = await _co_resident(db_session, world)
    for user in (author, world.owner_14):
        await create_membership(db_session, user, world.apt_2)
    await db_session.commit()
    for apartment in (world.apt_14, world.apt_2, world.apt_14, world.apt_2):
        await _write(api_client, author, email_settings, None, world, apartment)

    assert len(await _rows(db_session, world.owner_14, Channel.IN_APP)) == 4
    assert len(await _rows(db_session, world.owner_14, Channel.EMAIL)) == 2


async def test_a_resident_never_holds_back_the_board(
    api_client: AsyncClient,
    world: NotifWorld,
    db_session: AsyncSession,
    mailboxes: dict[str, str],  # noqa: F811
    email_settings: Settings,  # noqa: F811
) -> None:
    author = await _co_resident(db_session, world)
    thread = await _write(api_client, author, email_settings, None, world)

    await _write(api_client, world.chairman, email_settings, thread, world)
    await _write(api_client, world.chairman, email_settings, None, world)
    assert len(await _rows(db_session, world.owner_14, Channel.EMAIL)) == 3, "each one arrives"

    # After the board's notice a resident's message waits like after any other.
    await _write(api_client, author, email_settings, None, world)
    assert len(await _rows(db_session, world.owner_14, Channel.EMAIL)) == 3


async def test_a_notice_that_never_arrived_does_not_hold_back_the_next(
    api_client: AsyncClient,
    world: NotifWorld,
    db_session: AsyncSession,
    mailboxes: dict[str, str],  # noqa: F811
    email_settings: Settings,  # noqa: F811
) -> None:
    post_id = await _write(api_client, world.chairman, email_settings, None, world)
    await db_session.execute(
        update(Delivery)
        .where(Delivery.channel == Channel.EMAIL)
        .values(status=DeliveryStatus.FAILED)
    )
    await db_session.commit()

    await _write(api_client, world.chairman, email_settings, post_id, world)

    assert len(await _rows(db_session, world.owner_14, Channel.EMAIL)) == 2


async def test_two_messages_to_an_apartment_at_once_send_one_external_notice(
    migrated_database: MigratedDatabase, monkeypatch
) -> None:
    subscriber = NotificationsSubscriber(lambda: None, "et")
    monkeypatch.setattr(subscriber, "_external_channels", lambda: [Channel.EMAIL])
    cooldown = ExternalCooldown(
        window=THREAD_NOTICE_COOLDOWN,
        event_types=THREAD_EVENT_TYPES,
        lock_key="apartment:14",
        params={"apartment_id": "14"},
    )

    async def message(session: AsyncSession, recipient: RecipientDTO) -> None:
        await subscriber.notify(
            session,
            [recipient],
            event_type=NotificationEventType.APARTMENT_MESSAGE,
            dedup_key=f"test:{uuid.uuid4()}",
            subject=(SubjectType.POST, uuid.uuid4()),
            params={"apartment_id": "14"},
            external_cooldown=cooldown,
        )

    async with migrated_database() as url:
        engine = build_engine(url)
        try:
            async with AsyncSession(engine, expire_on_commit=False) as session:
                owner = (await create_demo_building(session)).owner_14
                await session.commit()
            recipient = RecipientDTO(user_id=owner.id, locale=None)
            async with AsyncSession(engine) as first, AsyncSession(engine) as second:
                await message(first, recipient)
                waiting = asyncio.create_task(message(second, recipient))
                await asyncio.sleep(0.5)
                assert not waiting.done(), "the second message waits for the first one"
                await first.commit()
                await waiting
                await second.commit()
            async with AsyncSession(engine) as check:
                assert len(await _rows(check, owner, Channel.EMAIL)) == 1
                assert len(await _rows(check, owner, Channel.IN_APP)) == 2
        finally:
            await engine.dispose()
