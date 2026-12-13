"""Owner access (epic E16) and membership privacy: task 017 (security review RT-03, RT-10,
LOW 4)."""
# ruff: noqa: F811 (fixtures imported from other test modules are redefined names to pytest)

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from src.modules.property.schemas import BuildingRole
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
from tests.auth.test_owner_change_pause import end_row_id
from tests.auth.test_owner_change_requests import board, propose  # noqa: F401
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
