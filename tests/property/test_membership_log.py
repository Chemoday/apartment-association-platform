"""The membership log of epic E16 (docs/SCHEMA.md section 2, docs/ARCHITECTURE.md 4.11): every
change of people writes one row with its actor, the log cannot be edited, replaying it gives the
current state, and a staff account's activity is kept for the absence rule."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from src.modules.property.models import (
    ApartmentMembership,
    MembershipEndRequest,
    MembershipLogEntry,
    User,
)
from src.modules.property.schemas import (
    BuildingRole,
    DisplayMode,
    EndReason,
    EndRequestStatus,
    MembershipAction,
    RelationType,
)
from src.modules.property.service import MembershipService
from tests.factories import create_apartment, create_building, create_user


async def rows(session: AsyncSession, user_id: uuid.UUID) -> list[MembershipLogEntry]:
    return list(
        await session.scalars(
            select(MembershipLogEntry)
            .where(MembershipLogEntry.subject_user_id == user_id)
            .order_by(MembershipLogEntry.created_at, MembershipLogEntry.id)
        )
    )


def replay(entries: list[MembershipLogEntry]) -> dict[uuid.UUID, tuple[RelationType, bool]]:
    """A membership's relation and whether it is active, from its log rows alone."""
    state: dict[uuid.UUID, tuple[RelationType, bool]] = {}
    for entry in entries:
        if entry.membership_id is None:
            continue
        relation = entry.relation_type
        assert relation is not None
        if entry.action in (MembershipAction.OPENED, MembershipAction.REOPENED):
            state[entry.membership_id] = (relation, True)
        elif entry.action in (MembershipAction.RAISED, MembershipAction.RESTORED):
            state[entry.membership_id] = (relation, True)
        elif entry.action in (
            MembershipAction.ENDED,
            MembershipAction.END_CONFIRMED,
            MembershipAction.ACCOUNT_CLOSED,
        ):
            state[entry.membership_id] = (relation, False)
    return state


async def current(session: AsyncSession, user_id: uuid.UUID) -> dict:
    found = await session.execute(
        select(
            ApartmentMembership.id,
            ApartmentMembership.relation_type,
            ApartmentMembership.ended_at,
        )
        .where(ApartmentMembership.user_id == user_id)
        .execution_options(populate_existing=True)
    )
    return {mid: (relation, ended is None) for mid, relation, ended in found}


async def test_every_change_writes_one_row_with_its_actor_and_replays_to_the_state(
    db_session: AsyncSession,
) -> None:
    building = await create_building(db_session)
    flat = await create_apartment(db_session, building, "14")
    garage = await create_apartment(db_session, building, "7")
    chairman = await create_user(db_session, building, "Chair", role=BuildingRole.CHAIRMAN)
    person = await create_user(db_session, building, "Person")
    service = MembershipService(db_session)

    flat_id = await service.open_membership(
        person.id, flat.id, RelationType.TENANT, DisplayMode.INITIALS, actor=chairman.id
    )
    garage_id = await service.open_membership(
        person.id, garage.id, RelationType.OWNER, DisplayMode.APARTMENT_ONLY, actor=chairman.id
    )
    assert flat_id and garage_id
    assert await service.raise_to_owner(flat_id, actor=chairman.id)
    assert await service.end_membership(flat_id, actor=chairman.id, reason=EndReason.SALE)
    again = await service.open_membership(
        person.id, flat.id, RelationType.TENANT, DisplayMode.INITIALS, actor=chairman.id
    )
    assert again == flat_id
    await service.set_building_role(person.id, BuildingRole.BOARD, actor=chairman.id)
    await service.set_building_role(person.id, BuildingRole.BOARD, actor=chairman.id)  # no change
    assert await service.close_account(person.id, actor=chairman.id)

    log = await rows(db_session, person.id)
    steps = [(e.action, e.membership_id) for e in log]
    assert steps[:6] == [
        (MembershipAction.OPENED, flat_id),
        (MembershipAction.OPENED, garage_id),
        (MembershipAction.RAISED, flat_id),
        (MembershipAction.ENDED, flat_id),
        (MembershipAction.REOPENED, flat_id),
        (MembershipAction.ROLE_CHANGED, None),
    ]
    # One row per membership the close ended (written at one moment, in any order).
    assert sorted(steps[6:], key=str) == sorted(
        [(MembershipAction.ACCOUNT_CLOSED, flat_id), (MembershipAction.ACCOUNT_CLOSED, garage_id)],
        key=str,
    )
    assert {e.actor_user_id for e in log} == {chairman.id}
    assert log[3].reason_code == EndReason.SALE
    assert log[5].building_role == BuildingRole.BOARD
    assert replay(log) == await current(db_session, person.id)


async def test_the_log_cannot_be_changed_deleted_or_truncated(db_session: AsyncSession) -> None:
    building = await create_building(db_session)
    flat = await create_apartment(db_session, building, "14")
    person = await create_user(db_session, building, "Person")
    await MembershipService(db_session).open_membership(
        person.id, flat.id, RelationType.OWNER, DisplayMode.APARTMENT_ONLY, actor=None
    )
    await db_session.commit()  # keep the row when the rejected statements roll back
    person_id = person.id  # the rollbacks below expire ORM objects
    for statement in (
        "UPDATE property_membership_log SET reason_code = 'DEATH'",
        "DELETE FROM property_membership_log",
        "TRUNCATE property_membership_log",
    ):
        # TRUNCATE is refused before the trigger too: other tables reference the log.
        with pytest.raises(DBAPIError, match="append-only|cannot truncate"):
            await db_session.execute(text(statement))
        await db_session.rollback()
    assert len(await rows(db_session, person_id)) == 1


async def test_an_end_supersedes_the_pending_request_of_the_membership(
    db_session: AsyncSession,
) -> None:
    building = await create_building(db_session)
    flat = await create_apartment(db_session, building, "14")
    chairman = await create_user(db_session, building, "Chair", role=BuildingRole.CHAIRMAN)
    person = await create_user(db_session, building, "Person")
    service = MembershipService(db_session)
    membership_id = await service.open_membership(
        person.id, flat.id, RelationType.OWNER, DisplayMode.APARTMENT_ONLY, actor=chairman.id
    )
    assert membership_id
    request = MembershipEndRequest(
        building_id=building.id,
        membership_id=membership_id,
        membership_started_at=datetime.now(UTC),
        relation_type_at_proposal=RelationType.OWNER,
        reason_code=EndReason.SALE,
        proposed_by=chairman.id,
        proposed_at=datetime.now(UTC),
        status=EndRequestStatus.PENDING,
    )
    db_session.add(request)
    await db_session.flush()
    await service.end_membership(membership_id, actor=person.id, reason=EndReason.SALE)
    await db_session.refresh(request)
    assert request.status == EndRequestStatus.SUPERSEDED


async def test_only_staff_activity_is_kept_once_a_day_and_cleared_on_close(
    db_session: AsyncSession,
) -> None:
    building = await create_building(db_session)
    chairman = await create_user(db_session, building, "Chair", role=BuildingRole.CHAIRMAN)
    other = await create_user(db_session, building, "Other", role=BuildingRole.CHAIRMAN)
    resident = await create_user(db_session, building, "Resident")
    service = MembershipService(db_session)
    now = datetime.now(UTC)

    async def last_active(user_id: uuid.UUID) -> datetime | None:
        return await db_session.scalar(
            select(User.last_active_at)
            .where(User.id == user_id)
            .execution_options(populate_existing=True)
        )

    await service.touch_last_active(chairman.id, now)
    await service.touch_last_active(resident.id, now)
    assert await last_active(chairman.id) == now
    assert await last_active(resident.id) is None
    await service.touch_last_active(chairman.id, now + timedelta(hours=5))
    assert await last_active(chairman.id) == now  # at most once a day
    await service.touch_last_active(chairman.id, now + timedelta(days=2))
    assert await last_active(chairman.id) == now + timedelta(days=2)
    assert other.id  # keeps the building's chairman for the close below
    assert await service.close_account(chairman.id, actor=other.id)
    assert await last_active(chairman.id) is None
