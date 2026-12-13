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

    assert await decider() not in ("", "Liis Juhatus")  # left the board since: by role
