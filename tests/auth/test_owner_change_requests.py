"""Proposing and cancelling the end of owner access (epic E16 task O4a, docs/API.md section 7,
"Ending owner access"): the proposer rules, the log row, the e-mail to the subject, the board's
list with names for the board and masked subjects."""
# ruff: noqa: F811 (fixtures imported from test_invitations are redefined names to pytest)

from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.config import Settings
from src.modules.property.models import ApartmentMembership, MembershipLogEntry, User
from src.modules.property.schemas import BuildingRole, MembershipAction, RelationType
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
from tests.factories import create_membership, create_user
from tests.smtp_server import SmtpServer


@pytest.fixture
async def board(db_session: AsyncSession, world, mail_settings: Settings):
    """A board member next to the chairman."""
    member = await create_user(
        db_session, world.building, "Liis Juhatus", role=BuildingRole.BOARD, email=unique("board")
    )
    world.headers[str(member.id)] = await sign_in(db_session, mail_settings, member)
    return member


async def owner_membership(session: AsyncSession, world) -> ApartmentMembership:
    found = await session.scalar(
        select(ApartmentMembership).where(
            ApartmentMembership.user_id == world.owner_14.id,
            ApartmentMembership.apartment_id == world.apt_14.id,
        )
    )
    assert found is not None
    return found


async def propose(client: AsyncClient, headers, membership_id, reason="SALE"):
    return await client.post(
        f"{API}/memberships/{membership_id}/end-requests",
        json={"reason_code": reason},
        headers=headers,
    )


async def test_the_chairman_proposes_and_the_subject_gets_one_mail(
    client: AsyncClient, world, board, db_session: AsyncSession, smtp_server: SmtpServer
) -> None:
    membership = await owner_membership(db_session, world)

    response = await propose(client, as_(world, world.chairman), membership.id)

    assert response.status_code == 201, response.text
    view = response.json()
    assert view["status"] == "PENDING"
    assert view["proposed_by"] == "Oleg Sidorov"  # the board sees who proposed
    assert view["subject_label"] != "Ivan Petrov"  # masked by the badge rules
    assert view["apartment_label"] == "Apt. 14"
    assert (view["can_cancel"], view["can_confirm"]) == (True, False)
    assert view["self_confirmable_from"] is None  # another board member can confirm
    entry = await db_session.scalar(
        select(MembershipLogEntry).where(MembershipLogEntry.action == MembershipAction.END_PROPOSED)
    )
    assert entry is not None and entry.actor_user_id == world.chairman.id

    await drain(client)
    owner_email = await db_session.scalar(select(User.email).where(User.id == world.owner_14.id))
    sent = [m for m in smtp_server.messages if m["To"] == owner_email]
    assert len(sent) == 1
    body = sent[0].get_content()
    assert "Apt. 14" in body and "Oleg" not in body and "SALE" not in body
    listed = (await client.get(f"{API}/end-requests", headers=as_(world, board))).json()
    assert listed["total"] == 1
    assert listed["requests"][0]["mails"] == {"proposed": "SENT", "confirmed": "NOT_DUE"}
    assert listed["requests"][0]["can_confirm"] is True


async def test_one_pending_request_per_membership_and_owner_access_only(
    client: AsyncClient, world, board, db_session: AsyncSession
) -> None:
    membership = await owner_membership(db_session, world)
    assert (await propose(client, as_(world, world.chairman), membership.id)).status_code == 201
    again = await propose(client, as_(world, world.chairman), membership.id)
    assert (again.status_code, again.json()["error_code"]) == (409, "END_REQUEST_PENDING")

    tenant = await create_user(db_session, world.building, "Tenant Two")
    lease = await create_membership(db_session, tenant, world.apt_2, relation=RelationType.TENANT)
    await db_session.commit()
    direct = await propose(client, as_(world, world.chairman), lease.id)
    assert (direct.status_code, direct.json()["error_code"]) == (409, "NOT_OWNER_ACCESS")


async def test_a_board_member_proposes_only_in_place_of_the_chairman(
    client: AsyncClient, world, board, db_session: AsyncSession
) -> None:
    membership = await owner_membership(db_session, world)
    refused = await propose(client, as_(world, board), membership.id)
    assert (refused.status_code, refused.json()["error_code"]) == (403, "PROPOSER_NOT_ALLOWED")

    away = datetime.now(UTC) - timedelta(days=31)
    await db_session.execute(
        update(User).where(User.id == world.chairman.id).values(last_active_at=away)
    )
    await db_session.commit()
    allowed = await propose(client, as_(world, board), membership.id)
    assert allowed.status_code == 201, allowed.text


async def test_a_party_may_not_propose_while_another_board_member_exists(
    client: AsyncClient, world, board, db_session: AsyncSession
) -> None:
    await create_membership(db_session, world.chairman, world.apt_14)  # the chairman co-owns
    await db_session.commit()
    membership = await owner_membership(db_session, world)
    refused = await propose(client, as_(world, world.chairman), membership.id)
    assert (refused.status_code, refused.json()["error_code"]) == (403, "ACTOR_IS_PARTY")


async def test_a_sole_chairman_who_is_a_party_proposes_and_is_marked(
    client: AsyncClient, world, db_session: AsyncSession
) -> None:
    await create_membership(db_session, world.chairman, world.apt_14)
    await db_session.commit()
    membership = await owner_membership(db_session, world)
    response = await propose(client, as_(world, world.chairman), membership.id)
    assert response.status_code == 201, response.text
    assert response.json()["proposed_by_is_party"] is True
    assert response.json()["self_confirmable_from"] is not None  # a board of one


async def test_the_proposer_cancels_and_nobody_else(
    client: AsyncClient, world, board, db_session: AsyncSession
) -> None:
    membership = await owner_membership(db_session, world)
    request_id = (await propose(client, as_(world, world.chairman), membership.id)).json()[
        "request_id"
    ]
    other = await client.post(f"{API}/end-requests/{request_id}/cancel", headers=as_(world, board))
    assert other.status_code == 403
    cancelled = await client.post(
        f"{API}/end-requests/{request_id}/cancel", headers=as_(world, world.chairman)
    )
    assert cancelled.json()["status"] == "CANCELLED"
    twice = await client.post(
        f"{API}/end-requests/{request_id}/cancel", headers=as_(world, world.chairman)
    )
    assert (twice.status_code, twice.json()["error_code"]) == (409, "END_REQUEST_STALE")


async def test_the_proposer_sees_the_object_members_masked(
    client: AsyncClient, world, board, db_session: AsyncSession
) -> None:
    response = await client.get(
        f"{API}/apartments/{world.apt_14.id}/memberships", headers=as_(world, world.chairman)
    )
    assert response.status_code == 200
    [only] = response.json()["memberships"]
    assert only["relation_type"] == "OWNER" and "Ivan Petrov" not in only["display_label"]
    residents_only = await client.get(
        f"{API}/apartments/{world.apt_14.id}/memberships", headers=as_(world, world.owner_14)
    )
    assert residents_only.status_code == 403


# --- Confirming and rejecting (task O4b) ---------------------------------------------------------


async def test_a_second_board_member_confirms_and_the_empty_account_waits(
    client: AsyncClient, world, board, db_session: AsyncSession, smtp_server: SmtpServer
) -> None:
    membership = await owner_membership(db_session, world)
    request_id = (await propose(client, as_(world, world.chairman), membership.id)).json()[
        "request_id"
    ]
    own = await client.post(
        f"{API}/end-requests/{request_id}/confirm", headers=as_(world, world.chairman)
    )
    assert (own.status_code, own.json()["error_code"]) == (409, "NOT_CONFIRMABLE_YET")
    early = await client.post(f"{API}/end-requests/{request_id}/confirm", headers=as_(world, board))
    # RT-04: nobody confirms before the person was told by e-mail.
    assert (early.status_code, early.json()["error_code"]) == (409, "NOT_CONFIRMABLE_YET")
    await drain(client)

    confirmed = await client.post(
        f"{API}/end-requests/{request_id}/confirm", headers=as_(world, board)
    )

    assert confirmed.status_code == 200, confirmed.text
    assert (confirmed.json()["status"], confirmed.json()["decided_by"]) == (
        "CONFIRMED",
        "Liis Juhatus",
    )
    owner = await db_session.scalar(
        select(User).where(User.id == world.owner_14.id).execution_options(populate_existing=True)
    )
    assert owner is not None and owner.is_active and owner.close_due_at is not None
    entry = await db_session.scalar(
        select(MembershipLogEntry).where(
            MembershipLogEntry.action == MembershipAction.END_CONFIRMED
        )
    )
    assert entry is not None and entry.actor_user_id == board.id
    await drain(client)
    sent = [m for m in smtp_server.messages if m["To"] == owner.email]
    assert len(sent) == 2  # proposed, then ended
    assert "suletakse" in sent[1].get_content()  # "will be closed", in the default et


async def test_a_request_never_ends_a_later_period(
    client: AsyncClient, world, board, db_session: AsyncSession
) -> None:
    membership = await owner_membership(db_session, world)
    request_id = (await propose(client, as_(world, world.chairman), membership.id)).json()[
        "request_id"
    ]
    await db_session.execute(
        update(ApartmentMembership)
        .where(ApartmentMembership.id == membership.id)
        .values(started_at=datetime.now(UTC))  # as a reopened membership would have
    )
    await db_session.commit()
    await drain(client)
    stale = await client.post(f"{API}/end-requests/{request_id}/confirm", headers=as_(world, board))
    assert (stale.status_code, stale.json()["error_code"]) == (409, "END_REQUEST_STALE")
    assert (await owner_membership(db_session, world)).ended_at is None


async def test_a_board_member_rejects_and_the_proposer_cannot(
    client: AsyncClient, world, board, db_session: AsyncSession
) -> None:
    membership = await owner_membership(db_session, world)
    request_id = (await propose(client, as_(world, world.chairman), membership.id)).json()[
        "request_id"
    ]
    own = await client.post(
        f"{API}/end-requests/{request_id}/reject", headers=as_(world, world.chairman)
    )
    assert own.status_code == 403
    rejected = await client.post(
        f"{API}/end-requests/{request_id}/reject", headers=as_(world, board)
    )
    assert rejected.json()["status"] == "REJECTED"
    assert (await owner_membership(db_session, world)).ended_at is None


async def test_a_board_of_one_confirms_itself_after_the_wait_and_the_mail(
    client: AsyncClient, world, db_session: AsyncSession, monkeypatch
) -> None:
    from src.modules.auth import owner_access

    membership = await owner_membership(db_session, world)
    request_id = (await propose(client, as_(world, world.chairman), membership.id)).json()[
        "request_id"
    ]
    early = await client.post(
        f"{API}/end-requests/{request_id}/confirm", headers=as_(world, world.chairman)
    )
    assert (early.status_code, early.json()["error_code"]) == (409, "NOT_CONFIRMABLE_YET")

    await drain(client)  # e-mail 1 goes out
    later = datetime.now(UTC) + timedelta(days=14, minutes=1)
    monkeypatch.setattr(owner_access, "_now", lambda: later)
    confirmed = await client.post(
        f"{API}/end-requests/{request_id}/confirm", headers=as_(world, world.chairman)
    )
    assert confirmed.status_code == 200, confirmed.text
    assert (await owner_membership(db_session, world)).ended_at is not None


@pytest.mark.parametrize("path", ["end-requests", "membership-log"])
async def test_an_offset_past_its_cap_is_invalid_input_not_a_crash(
    client: AsyncClient, world, path: str
) -> None:
    """An offset beyond a 64-bit integer reached PostgreSQL and answered 500 (audit L-5)."""
    response = await client.get(
        f"{API}/{path}", params={"offset": 2**63}, headers=as_(world, world.chairman)
    )

    assert (response.status_code, response.json()["error_code"]) == (422, "VALIDATION_ERROR")
