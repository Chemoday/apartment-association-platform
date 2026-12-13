"""Owner access (epic E16) and membership privacy: task 017 (security review RT-03, RT-10,
LOW 4)."""
# ruff: noqa: F811 (fixtures imported from other test modules are redefined names to pytest)

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from src.modules.property.schemas import BuildingRole
from src.modules.property.service import MembershipService
from tests.auth.test_invitations import (  # noqa: F401
    API,
    app,
    as_,
    client,
    drain,
    mail_settings,
    sign_in,
    unique,
    world,
)
from tests.auth.test_owner_change_pause import confirmed_end, end_row_id
from tests.auth.test_owner_change_requests import board, owner_membership, propose  # noqa: F401
from tests.factories import create_membership, create_user


async def test_the_person_concerned_never_corrects_the_reason_of_their_own_end(
    client: AsyncClient, world, board, db_session: AsyncSession, mail_settings
) -> None:
    """RT-03: once the chairman's own flat ended, they are no member of it, still a party."""
    flat = await create_membership(db_session, world.chairman, world.apt_2)
    second = await create_user(
        db_session, world.building, "Mart Teine", role=BuildingRole.BOARD, email=unique("mart")
    )
    world.headers[str(second.id)] = await sign_in(db_session, mail_settings, second)
    await db_session.commit()
    request_id = (await propose(client, as_(world, board), flat.id)).json()["request_id"]
    await drain(client)
    done = await client.post(f"{API}/end-requests/{request_id}/confirm", headers=as_(world, second))
    assert done.status_code == 200, done.text
    log_id = await end_row_id(db_session, flat.id)

    own = await client.post(
        f"{API}/membership-log/{log_id}/corrections",
        json={"reason_code": "DEATH"},
        headers=as_(world, world.chairman),
    )

    assert (own.status_code, own.json()["error_code"]) == (403, "ACTOR_IS_PARTY")
    by_another = await client.post(
        f"{API}/membership-log/{log_id}/corrections",
        json={"reason_code": "DEATH"},
        headers=as_(world, board),
    )
    assert by_another.status_code == 200, by_another.text  # the rest of the board still may


# Not listed: /property/contacts, which is public by design (an emergency number for anyone).
BUILDING_ROUTES = (
    "/api/v1/property/building",
    "/api/v1/meters/periods",
    "/api/v1/meters/my-dashboard",
    "/api/v1/communication/posts",
    "/api/v1/communication/emergencies/active",
    "/api/v1/notifications/feed",
    "/api/v1/notifications/unread-count",
    "/api/v1/chat",
    "/api/v1/governance/polls",
    "/api/v1/translations",
)


async def test_an_empty_account_sees_only_its_own_profile_until_restored(
    client: AsyncClient, world, board, db_session: AsyncSession
) -> None:
    """RT-10, epic E16 invariant 9: during the 14 days before its erasure, an account whose last
    membership someone else ended reads its own profile and its account, nothing of the building."""
    membership = await owner_membership(db_session, world)
    await confirmed_end(client, world, board, membership.id)
    empty = as_(world, world.owner_14)

    me = await client.get("/api/v1/property/me", headers=empty)
    assert me.status_code == 200 and me.json()["account_close_due_at"] is not None
    locale = await client.patch("/api/v1/property/me/locale", json={"locale": "et"}, headers=empty)
    assert locale.status_code == 200, locale.text
    sessions = await client.get(f"{API}/sessions", headers=empty)
    assert sessions.status_code == 200, sessions.text  # the account endpoints stay open
    refused = {}
    for path in BUILDING_ROUTES:
        response = await client.get(path, headers=empty)
        if response.status_code != 403:
            refused[path] = response.status_code
    assert refused == {}

    restored = await client.post(
        f"{API}/memberships/{membership.id}/restore", headers=as_(world, world.chairman)
    )
    assert restored.status_code == 200, restored.text
    back = await client.get("/api/v1/property/building", headers=empty)
    assert back.status_code == 200, back.text


async def test_a_former_board_member_shows_by_role_in_end_requests_as_in_the_log(
    client: AsyncClient, world, board, db_session: AsyncSession
) -> None:
    """LOW 4: one rule for the log and the end requests: only a board member is named."""
    membership = await owner_membership(db_session, world)
    request_id = await confirmed_end(client, world, board, membership.id)

    async def decider() -> str:
        listed = await client.get(f"{API}/end-requests", headers=as_(world, world.chairman))
        assert listed.status_code == 200, listed.text
        [request] = [r for r in listed.json()["requests"] if r["request_id"] == request_id]
        return request["decided_by"]

    assert await decider() == "Liis Juhatus"  # confirmed by a board member, acting as one

    await MembershipService(db_session).set_building_role(
        board.id, BuildingRole.USER, actor=world.chairman.id
    )
    await db_session.commit()

    assert await decider() == "Resident"  # left the board since: by role, as in the log


async def test_a_board_member_made_after_the_proposal_cannot_confirm_it(
    client: AsyncClient, world, db_session: AsyncSession, mail_settings
) -> None:
    """RT-04 (owner's option A): a sole chairman proposes, gives a second account of theirs the
    board role and confirms with it: refused, the role is newer than the proposal."""
    helper = await create_user(db_session, world.building, "Second Account", email=unique("alt"))
    world.headers[str(helper.id)] = await sign_in(db_session, mail_settings, helper)
    await db_session.commit()
    membership = await owner_membership(db_session, world)
    proposed = await propose(client, as_(world, world.chairman), membership.id)
    assert proposed.status_code == 201, proposed.text
    role = await client.put(
        f"{API}/users/{helper.id}/role",
        json={"building_role": "BOARD"},
        headers=as_(world, world.chairman),
    )
    assert role.status_code == 200, role.text
    await drain(client)

    confirmed = await client.post(
        f"{API}/end-requests/{proposed.json()['request_id']}/confirm", headers=as_(world, helper)
    )

    assert (confirmed.status_code, confirmed.json()["error_code"]) == (403, "BOARD_ROLE_TOO_RECENT")
    assert (await owner_membership(db_session, world)).ended_at is None


async def test_every_change_of_a_board_role_is_told_to_the_whole_board(
    client: AsyncClient, world, board, db_session: AsyncSession, mail_settings
) -> None:
    """RT-04: the chairman gives an account the board role and takes it back; each change reaches
    every board member but the one who made it, with roles only."""
    from sqlalchemy import select

    from src.modules.notifications.models import Delivery

    helper = await create_user(db_session, world.building, "Second Account", email=unique("alt"))
    # A resident, so taking the role back keeps the account (an empty one would be closed).
    await create_membership(db_session, helper, world.apt_21)
    await db_session.commit()
    for role in ("BOARD", "USER"):
        changed = await client.put(
            f"{API}/users/{helper.id}/role",
            json={"building_role": role},
            headers=as_(world, world.chairman),
        )
        assert changed.status_code == 200, changed.text

    rows = (
        await db_session.execute(
            select(Delivery.user_id, Delivery.params).where(
                Delivery.event_type == "BOARD_ROLE_CHANGED", Delivery.channel == "in_app"
            )
        )
    ).all()
    told = {(user_id, params["previous_role"], params["building_role"]) for user_id, params in rows}
    assert told == {
        (board.id, "USER", "BOARD"),
        (helper.id, "USER", "BOARD"),
        (board.id, "BOARD", "USER"),
        (helper.id, "BOARD", "USER"),  # the person concerned, also when the role is taken
    }
    # Roles and the person's id only, never a name.
    assert all(
        params == {"user_id": str(helper.id), "previous_role": params["previous_role"],
                   "building_role": params["building_role"]}
        for _, params in rows
    )  # fmt: skip


async def test_a_staff_invitation_tells_the_board_too(
    client: AsyncClient, world, board, db_session: AsyncSession, smtp_server
) -> None:
    """RT-04: the role given by registering with a staff invitation, and by accepting one with an
    existing account, reaches the board like a role change."""
    from sqlalchemy import select

    from src.modules.notifications.models import Delivery
    from tests.auth.test_invitations import invite_and_open, redeem, register, user_by_email

    email = unique("newboard")
    _, token = await invite_and_open(
        client, smtp_server, as_(world, world.chairman),
        kind="STAFF", email=email, building_role="BOARD",
    )  # fmt: skip
    form = (await redeem(client, token)).json()
    assert (await register(client, form["registration_token"])).status_code == 200
    newcomer = await user_by_email(db_session, email)
    _, chair = await invite_and_open(
        client, smtp_server, as_(world, world.chairman),
        kind="STAFF", email=world.accountant.email, building_role="CHAIRMAN",
    )  # fmt: skip
    raised = await client.post(
        f"{API}/invitations/accept", json={"token": chair}, headers=as_(world, world.accountant)
    )
    assert raised.json() == {"applied": True}

    rows = (
        await db_session.execute(
            select(Delivery.user_id, Delivery.params).where(
                Delivery.event_type == "BOARD_ROLE_CHANGED", Delivery.channel == "in_app"
            )
        )
    ).all()
    told = {(user_id, params["user_id"], params["building_role"]) for user_id, params in rows}
    assert newcomer is not None
    assert (board.id, str(newcomer.id), "BOARD") in told
    assert (board.id, str(world.accountant.id), "CHAIRMAN") in told
    assert not any(user_id == world.chairman.id for user_id, _, _ in told)  # who invited


async def test_a_board_member_appointed_before_the_proposal_confirms_it(
    client: AsyncClient, world, db_session: AsyncSession, mail_settings
) -> None:
    """The other side of RT-04: a role older than the proposal counts (board_since from the log)."""
    member = await create_user(db_session, world.building, "Early Member", email=unique("early"))
    await create_membership(db_session, member, world.apt_21)
    world.headers[str(member.id)] = await sign_in(db_session, mail_settings, member)
    await db_session.commit()
    role = await client.put(
        f"{API}/users/{member.id}/role",
        json={"building_role": "BOARD"},
        headers=as_(world, world.chairman),
    )
    assert role.status_code == 200, role.text
    membership = await owner_membership(db_session, world)
    proposed = await propose(client, as_(world, world.chairman), membership.id)
    await drain(client)

    confirmed = await client.post(
        f"{API}/end-requests/{proposed.json()['request_id']}/confirm", headers=as_(world, member)
    )

    assert confirmed.status_code == 200, confirmed.text
