"""The board of building B never reaches building A's people (task 014, audit H-9).

Building A is the `world` of the auth tests, with its own objects made through its chairman;
building B has a chairman and a board member of its own. Every list of B leaves A's rows out,
and every action of B on an object of A answers 403 or 404, never a 409 or a 422 that would say
the object exists, and changes nothing.
"""
# ruff: noqa: F811 (fixtures imported from other test modules are redefined names to pytest)

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.config import Settings
from src.modules.property.models import ApartmentMembership
from src.modules.property.schemas import BuildingRole, RelationType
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
from tests.auth.test_owner_change_pause import confirmed_end, end_row_id, erase
from tests.auth.test_owner_change_requests import (  # noqa: F401
    board,
    owner_membership,
    propose,
)
from tests.factories import create_apartment, create_building, create_membership, create_user

DENIED = {403, 404}


@pytest.fixture
async def other(db_session: AsyncSession, mail_settings: Settings) -> dict:
    """Building B: an owner of its apartment 1, its chairman and a board member, signed in."""
    building = await create_building(db_session, "KÜ Teine 5")
    apartment = await create_apartment(db_session, building, "1")
    owner = await create_user(db_session, building, "Tiit Teine", email=unique("owner"))
    await create_membership(db_session, owner, apartment)
    people = {"owner": await sign_in(db_session, mail_settings, owner), "apartment": apartment}
    for key, name, role in (
        ("chairman", "Anna Teine", BuildingRole.CHAIRMAN),
        ("board", "Peeter Teine", BuildingRole.BOARD),
    ):
        user = await create_user(db_session, building, name, role=role, email=unique(key))
        people[key] = await sign_in(db_session, mail_settings, user)
    return people


def _denied(response, what: str) -> str | None:
    return None if response.status_code in DENIED else f"{what}: {response.status_code}"


async def test_end_requests_restore_and_undo_of_building_a_stay_out_of_reach(
    client: AsyncClient, world, other, db_session: AsyncSession
) -> None:
    membership = await owner_membership(db_session, world)
    proposed = await propose(client, as_(world, world.chairman), membership.id)
    assert proposed.status_code == 201, proposed.text
    request_id = proposed.json()["request_id"]

    wrong = []
    for who, headers in ((k, other[k]) for k in ("chairman", "board")):
        listed = await client.get(f"{API}/end-requests", headers=headers)
        assert listed.status_code in (200, 403), listed.text  # a list may be closed
        if request_id in listed.text or "Ivan Petrov" in listed.text:
            wrong.append(f"{who}: lists A's end request")
        for action in ("confirm", "reject", "cancel"):
            response = await client.post(
                f"{API}/end-requests/{request_id}/{action}", headers=headers
            )
            wrong.append(_denied(response, f"{who} {action}"))
        for path in ("end-requests", "restore", "undo-invitation"):
            response = await client.post(
                f"{API}/memberships/{membership.id}/{path}",
                json={"reason_code": "SALE"},
                headers=headers,
            )
            wrong.append(_denied(response, f"{who} {path}"))
        response = await client.post(
            f"{API}/me/memberships/{membership.id}/end",
            json={"reason_code": "SALE"},
            headers=headers,
        )
        wrong.append(_denied(response, f"{who} own end"))
    assert [w for w in wrong if w] == []
    still = await client.get(f"{API}/end-requests", headers=as_(world, world.chairman))
    assert request_id in still.text  # nothing of B touched it


async def test_the_membership_log_and_its_corrections_of_building_a_stay_out_of_reach(
    client: AsyncClient, world, board, other, db_session: AsyncSession
) -> None:
    membership = await owner_membership(db_session, world)
    await confirmed_end(client, world, board, membership.id)
    log_id = await end_row_id(db_session, membership.id)
    corrected = await client.post(
        f"{API}/membership-log/{log_id}/corrections",
        json={"reason_code": "DEATH"},
        headers=as_(world, world.chairman),
    )
    assert corrected.status_code == 200, corrected.text
    # A party's correction is written at once (no pending correction to confirm or reject); a
    # pending one exists only after an erasure, which the E16 tests build (test_owner_change_*).
    assert corrected.json()["correction_id"] is None

    wrong = []
    for who, headers in ((k, other[k]) for k in ("chairman", "board")):
        for path in ("membership-log", "membership-log/corrections"):
            listed = await client.get(f"{API}/{path}", headers=headers)
            assert listed.status_code in (200, 403), listed.text  # a list may be closed
            if str(log_id) in listed.text or "Ivan Petrov" in listed.text:
                wrong.append(f"{who}: {path} shows A's rows")
        response = await client.post(
            f"{API}/membership-log/{log_id}/corrections",
            json={"reason_code": "SALE"},
            headers=headers,
        )
        wrong.append(_denied(response, f"{who} correct"))
    assert [w for w in wrong if w] == []


async def test_a_pending_correction_of_building_a_is_never_confirmed_by_building_b(
    client: AsyncClient, world, board, other, db_session: AsyncSession
) -> None:
    """After the erasure a correction waits for a second board member of A (four eyes); one of B
    must neither see it nor count as that second person."""
    membership = await owner_membership(db_session, world)
    await confirmed_end(client, world, board, membership.id)
    assert await erase(client, days=15) == 1
    log_id = await end_row_id(db_session, membership.id)
    pending = await client.post(
        f"{API}/membership-log/{log_id}/corrections",
        json={"reason_code": "DEATH"},
        headers=as_(world, world.chairman),
    )
    assert (pending.status_code, pending.json()["status"]) == (202, "PENDING")
    correction_id = pending.json()["correction_id"]

    wrong = []
    for who in ("chairman", "board"):
        headers = other[who]
        listed = await client.get(
            f"{API}/membership-log/corrections?status=PENDING", headers=headers
        )
        if correction_id in listed.text:
            wrong.append(f"{who}: lists A's pending correction")
        for action in ("confirm", "reject"):
            response = await client.post(
                f"{API}/membership-log/corrections/{correction_id}/{action}", headers=headers
            )
            wrong.append(_denied(response, f"{who} {action}s A's correction"))
    assert [w for w in wrong if w] == []
    still = await client.get(
        f"{API}/membership-log/corrections?status=PENDING", headers=as_(world, board)
    )
    assert [c["correction_id"] for c in still.json()["corrections"]] == [correction_id]


async def test_the_users_and_invitations_of_building_a_stay_out_of_reach(
    client: AsyncClient, world, other, db_session: AsyncSession
) -> None:
    membership = await owner_membership(db_session, world)
    email = unique("guest")
    invited = await client.post(
        f"{API}/invitations",
        json={"kind": "OWNER", "email": email, "apartment_number": "21"},
        headers=as_(world, world.chairman),
    )
    assert invited.status_code == 201, invited.text
    invitation_id = invited.json()["invitation_id"]
    owner = world.owner_14
    tenant = await create_user(db_session, world.building, "Mari Tamm", email=unique("tenant"))
    await create_membership(db_session, tenant, world.apt_2, relation=RelationType.TENANT)

    wrong = []
    for who, headers in ((k, other[k]) for k in ("chairman", "board")):
        users = await client.get(f"{API}/users", headers=headers)
        assert users.status_code in (200, 403), users.text
        if str(owner.id) in users.text or "Ivan Petrov" in users.text:
            wrong.append(f"{who}: lists A's users")
        invitations = await client.get(f"{API}/invitations", headers=headers)
        assert invitations.status_code in (200, 403), invitations.text
        if invitation_id in invitations.text or email in invitations.text:
            wrong.append(f"{who}: lists A's invitations")
        attempts = (
            ("delete", f"{API}/users/{owner.id}", None),
            ("delete", f"{API}/users/{owner.id}/memberships/{membership.id}", None),
            ("put", f"{API}/users/{owner.id}/role", {"building_role": "BOARD"}),
            ("delete", f"{API}/invitations/{invitation_id}", None),
            ("post", f"{API}/invitations/{invitation_id}/resend", None),
        )
        for method, path, body in attempts:
            kwargs = {"headers": headers} | ({"json": body} if body is not None else {})
            response = await getattr(client, method)(path, **kwargs)
            wrong.append(_denied(response, f"{who} {method} {path.removeprefix(API)}"))
    # The tenant rule is the owner's: B's owner, through B's apartment, at A's tenant.
    through_b = f"{API}/apartments/{other['apartment'].id}/tenants/{tenant.id}"
    for method, path, body in (
        ("delete", through_b, None),
        ("post", f"{through_b}/replace", {"email": unique("new")}),
    ):
        kwargs = {"headers": other["owner"]} | ({"json": body} if body is not None else {})
        response = await getattr(client, method)(path, **kwargs)
        wrong.append(_denied(response, f"owner of B {method} A's tenant"))
    assert [w for w in wrong if w] == []
    stays = await db_session.scalar(
        select(ApartmentMembership)
        .where(ApartmentMembership.user_id == tenant.id)
        .execution_options(populate_existing=True)
    )
    assert stays is not None and stays.ended_at is None  # A's tenant stays
    mine = await client.get(f"{API}/invitations", headers=as_(world, world.chairman))
    assert invitation_id in mine.text  # still there
