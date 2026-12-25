"""STORAGE_ALMOST_FULL: the chairman and the board hear when the files reach a threshold."""

import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.modules.files.events import StorageUsageHigh
from src.modules.notifications.messages import compose
from src.modules.notifications.models import Delivery
from src.modules.notifications.routing import CHECKS, Fresh, SendContext
from src.modules.notifications.schemas import Channel, NotificationEventType
from tests.issues.conftest import IssueWorld, build_issue_world


@pytest.fixture
async def world(db_session: AsyncSession) -> IssueWorld:
    return await build_issue_world(db_session)


async def test_the_chairman_and_the_board_get_it_once_in_the_app(
    db_app, db_session: AsyncSession, event_bus, world: IssueWorld
) -> None:
    event = StorageUsageHigh(building_id=world.building.id, threshold=80, used_percent=81)

    await event_bus.publish(event)
    await event_bus.publish(event)  # a redelivery adds nothing

    rows = list(
        await db_session.scalars(
            select(Delivery).where(
                Delivery.event_type == NotificationEventType.STORAGE_ALMOST_FULL,
                Delivery.channel == Channel.IN_APP,
            )
        )
    )
    assert {row.user_id for row in rows} == {world.chairman.id, world.board_15.id}
    assert all(row.params == {"threshold": 80, "used_percent": 81} for row in rows)
    assert all(row.subject_id == world.building.id for row in rows)


@pytest.mark.parametrize(
    "event_type",
    [
        NotificationEventType.STORAGE_ALMOST_FULL,
        NotificationEventType.ENERGY_CERTIFICATE_EXPIRING,
        NotificationEventType.BOARD_ROLE_CHANGED,
    ],
)
async def test_a_notice_for_the_board_goes_only_to_the_board_of_its_building(
    db_session: AsyncSession, world: IssueWorld, event_type: NotificationEventType
) -> None:
    async def outcome(building_id: uuid.UUID, user_id: uuid.UUID, concerned: uuid.UUID) -> object:
        params = {"user_id": str(concerned)}
        context = SendContext(db_session, user_id, event_type, building_id, params)
        return await CHECKS[event_type](context)

    here, elsewhere, someone = world.building.id, uuid.uuid4(), uuid.uuid4()
    board, resident = world.board_15.id, world.tenant_2.id
    assert isinstance(await outcome(here, board, someone), Fresh)
    assert await outcome(elsewhere, board, someone) == "SUBJECT_NOT_FOUND"
    assert await outcome(here, resident, someone) == "SUBJECT_NOT_FOUND"
    if event_type == NotificationEventType.BOARD_ROLE_CHANGED:  # the one concerned is told
        assert isinstance(await outcome(here, resident, resident), Fresh)


def test_the_message_says_how_full_the_storage_is() -> None:
    for locale in ("en", "ru", "et"):
        rendered = compose(
            NotificationEventType.STORAGE_ALMOST_FULL,
            locale,
            {"threshold": 95, "used_percent": 96},
            site_url="https://example.test",
            timezone="Europe/Tallinn",
        )
        assert "96%" in rendered.subject and "96%" in rendered.text
