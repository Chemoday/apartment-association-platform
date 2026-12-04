"""Races and e-mail delivery of ending owner access (epic E16, the invariants of
docs/epics/E16_OWNER_CHANGE.md section 6): real concurrent transactions on a scratch database,
and the access e-mail tick against a failing or missing address."""
# ruff: noqa: F811 (fixtures imported from other test modules are redefined names to pytest)

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from src.core.config import get_settings
from src.modules.auth import mail as mail_module
from src.modules.auth.access_mails import access_mail_tick, queue_access_mail
from src.modules.auth.models import AccessMail
from src.modules.auth.owner_access import OwnerAccessService
from src.modules.auth.schemas import AccessMailKind, AccessMailOutcome
from src.modules.property.models import ApartmentMembership, User
from src.modules.property.schemas import BuildingRole, EndReason
from src.modules.property.service import MembershipService
from tests.auth.test_invitation_races import accounts, caller, engine, outcome, unit  # noqa: F401
from tests.auth.test_invitations import (  # noqa: F401
    API,
    app,
    client,
    mail_settings,
    unique,
    world,
)
from tests.factories import create_apartment, create_building, create_membership, create_user


async def _owner_and_board(engine: AsyncEngine):
    async with unit(engine) as session:
        building = await create_building(session)
        chairman = await create_user(session, building, "Chair", role=BuildingRole.CHAIRMAN)
        board = await create_user(session, building, "Board", role=BuildingRole.BOARD)
        owner = await create_user(session, building, "Owner", email=unique("owner"))
        await create_user(session, building, "Keeps", email=unique("keeps"))
        flat = await create_membership(
            session, owner, await create_apartment(session, building, "14")
        )
    return building, chairman, board, owner, flat


async def test_two_proposals_at_once_leave_one_pending_request(engine: AsyncEngine) -> None:
    _, chairman, _, _, flat = await _owner_and_board(engine)

    async def propose(session: AsyncSession) -> None:
        await OwnerAccessService(session, get_settings()).propose(
            await caller(session, chairman.id), flat.id, EndReason.SALE
        )

    results = await asyncio.gather(outcome(engine, propose), outcome(engine, propose))
    assert sorted(results) == ["END_REQUEST_PENDING", "ok"]


async def _restore_against_erasure(engine: AsyncEngine) -> None:
    building, chairman, _, owner, flat = await _owner_and_board(engine)
    async with unit(engine) as session:
        await MembershipService(session).end_membership(
            flat.id, actor=chairman.id, reason=EndReason.WRONG_PERSON
        )
        await session.execute(
            update(User)
            .where(User.id == owner.id)
            .values(close_due_at=datetime.now(UTC) - timedelta(minutes=1))
        )

    async def restore(session: AsyncSession) -> None:
        await OwnerAccessService(session, get_settings()).restore(
            await caller(session, chairman.id), flat.id
        )

    async def erase(session: AsyncSession) -> None:
        await accounts(session).erase_if_due(owner.id, building.id, datetime.now(UTC))

    results = await asyncio.gather(outcome(engine, restore), outcome(engine, erase))
    async with unit(engine) as session:
        active = await session.scalar(select(User.is_active).where(User.id == owner.id))
        ended = await session.scalar(
            select(ApartmentMembership.ended_at).where(ApartmentMembership.id == flat.id)
        )
    if results[0] == "ok":  # restored first: the erasure found nothing due
        assert active is True and ended is None
    else:
        assert results[0] == "NOT_RESTORABLE" and active is False


async def test_a_restore_against_the_erasure_wins_or_finds_the_account_gone(
    engine: AsyncEngine,
) -> None:
    for _ in range(3):
        await _restore_against_erasure(engine)


async def _queued(session: AsyncSession, world, user_id: uuid.UUID) -> uuid.UUID:
    await queue_access_mail(
        session,
        kind=AccessMailKind.OWNER_ADDED,
        building_id=world.building.id,
        user_id=user_id,
        apartment_id=world.apt_14.id,
        now=datetime.now(UTC),
    )
    await session.commit()
    found = await session.scalar(select(AccessMail.id).where(AccessMail.user_id == user_id))
    assert found is not None
    return found


async def _tick(client: AsyncClient) -> None:
    app_ = client._transport.app  # type: ignore[attr-defined]
    await access_mail_tick(
        app_.state.auth_session_factory, app_.state.plugin_registry, app_.state.settings
    )


async def _row(session: AsyncSession, mail_id: uuid.UUID) -> AccessMail:
    row = await session.scalar(
        select(AccessMail).where(AccessMail.id == mail_id).execution_options(populate_existing=True)
    )
    assert row is not None
    return row


async def test_a_refused_send_is_tried_again_on_the_invitation_schedule(
    client: AsyncClient, world, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    mail_id = await _queued(db_session, world, world.owner_14.id)

    async def refuse(*_args, **_kwargs) -> bool:
        return False

    monkeypatch.setattr(mail_module, "send_auth_email", refuse)
    before = datetime.now(UTC)
    await _tick(client)

    row = await _row(db_session, mail_id)
    assert (row.outcome, row.attempts) == (AccessMailOutcome.DUE, 1)
    assert timedelta(seconds=50) < row.due_at - before < timedelta(minutes=2)  # after 1 minute


async def test_an_account_without_an_address_is_recorded_as_such(
    client: AsyncClient, world, db_session: AsyncSession
) -> None:
    await db_session.execute(update(User).where(User.id == world.owner_14.id).values(email=None))
    mail_id = await _queued(db_session, world, world.owner_14.id)

    await _tick(client)

    assert (await _row(db_session, mail_id)).outcome == AccessMailOutcome.NO_ADDRESS
