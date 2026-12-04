"""One's own end of a membership (epic E16 task O3, docs/API.md section 7, "Ending owner
access"): a fresh sign-in, the log row, the dropped owner invitations, the account closed when
nothing is left."""
# ruff: noqa: F811 (fixtures imported from test_invitations are redefined names to pytest)

from datetime import UTC, datetime, timedelta

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.security import DEMO_USER_HEADER
from src.modules.auth import accounts as accounts_module
from src.modules.auth.models import AuthInvitation
from src.modules.property.models import ApartmentMembership, MembershipLogEntry, User
from src.modules.property.schemas import EndReason, MembershipAction, RelationType
from tests.auth.test_invitations import (  # noqa: F401
    API,
    app,
    as_,
    client,
    invite,
    mail_settings,
    unique,
    world,
)
from tests.factories import create_membership


async def membership_of(session: AsyncSession, user_id, apartment_id) -> ApartmentMembership:
    found = await session.scalar(
        select(ApartmentMembership)
        .where(
            ApartmentMembership.user_id == user_id,
            ApartmentMembership.apartment_id == apartment_id,
        )
        .execution_options(populate_existing=True)
    )
    assert found is not None
    return found


async def end_own(client: AsyncClient, headers, membership_id, reason="SALE"):
    return await client.post(
        f"{API}/me/memberships/{membership_id}/end", json={"reason_code": reason}, headers=headers
    )


async def test_an_owner_ends_one_object_and_keeps_the_account(
    client: AsyncClient, world, db_session: AsyncSession
) -> None:
    ivan = world.owner_14
    await create_membership(db_session, ivan, world.apt_2)
    await db_session.commit()
    flat = await membership_of(db_session, ivan.id, world.apt_14.id)

    response = await end_own(client, as_(world, ivan), flat.id)

    assert response.status_code == 200, response.text
    assert response.json() == {"account_closed": False}
    assert (await membership_of(db_session, ivan.id, world.apt_14.id)).ended_at is not None
    entry = await db_session.scalar(
        select(MembershipLogEntry).where(
            MembershipLogEntry.membership_id == flat.id,
            MembershipLogEntry.action == MembershipAction.ENDED,
        )
    )
    assert entry is not None
    assert (entry.actor_user_id, entry.reason_code) == (ivan.id, EndReason.SALE)
    assert entry.relation_type == RelationType.OWNER


async def test_the_last_membership_closes_the_account_at_once(
    client: AsyncClient, world, db_session: AsyncSession
) -> None:
    ivan_id = world.owner_14.id
    flat = await membership_of(db_session, ivan_id, world.apt_14.id)

    response = await end_own(client, as_(world, world.owner_14), flat.id, "OTHER")

    assert response.json() == {"account_closed": True}
    active = await db_session.scalar(
        select(User.is_active).where(User.id == ivan_id).execution_options(populate_existing=True)
    )
    assert active is False


async def test_an_old_sign_in_or_the_demo_header_is_refused(
    client: AsyncClient, world, db_session: AsyncSession, monkeypatch
) -> None:
    flat = await membership_of(db_session, world.owner_14.id, world.apt_14.id)
    later = datetime.now(UTC) + timedelta(minutes=11)
    monkeypatch.setattr(accounts_module, "_now", lambda: later)

    stale = await end_own(client, as_(world, world.owner_14), flat.id)
    assert (stale.status_code, stale.json()["error_code"]) == (403, "REAUTHENTICATION_REQUIRED")

    demo = await end_own(client, {DEMO_USER_HEADER: str(world.owner_14.id)}, flat.id)
    assert demo.status_code == 401
    assert (await membership_of(db_session, world.owner_14.id, world.apt_14.id)).ended_at is None


async def test_only_one_own_active_membership_can_be_ended(
    client: AsyncClient, world, db_session: AsyncSession
) -> None:
    flat = await membership_of(db_session, world.owner_14.id, world.apt_14.id)
    other = await end_own(client, as_(world, world.chairman), flat.id)
    assert (other.status_code, other.json()["error_code"]) == (404, "MEMBERSHIP_NOT_FOUND")
    wrong_reason = await end_own(client, as_(world, world.owner_14), flat.id, "DEATH")
    assert wrong_reason.status_code == 422


async def test_an_open_owner_invitation_to_the_same_object_goes_too(
    client: AsyncClient, world, db_session: AsyncSession
) -> None:
    """An old link must not reopen the access the owner just gave up."""
    ivan = world.owner_14
    await create_membership(db_session, ivan, world.apt_2)
    await db_session.commit()
    ivan_email = await db_session.scalar(select(User.email).where(User.id == ivan.id))
    invited = await invite(
        client,
        as_(world, world.chairman),
        kind="OWNER",
        email=ivan_email,
        apartment_number="14",
    )
    assert invited.status_code in (200, 201), invited.text
    other = await invite(
        client,
        as_(world, world.chairman),
        kind="OWNER",
        email=unique("someone"),
        apartment_number="14",
    )
    assert other.status_code in (200, 201), other.text
    flat = await membership_of(db_session, ivan.id, world.apt_14.id)

    assert (await end_own(client, as_(world, ivan), flat.id)).status_code == 200

    left = set(
        await db_session.scalars(
            select(AuthInvitation.email).where(
                AuthInvitation.apartment_id == world.apt_14.id,
                AuthInvitation.accepted_at.is_(None),
            )
        )
    )
    assert ivan_email not in left and len(left) == 1
