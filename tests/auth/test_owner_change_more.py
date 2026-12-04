"""The notice to existing owners (O4d), the undo of a mistaken invitation (O4e) and the board's
log (O5) of epic E16 (docs/API.md section 7, "Ending owner access")."""
# ruff: noqa: F811 (fixtures imported from other test modules are redefined names to pytest)

from datetime import UTC, datetime, timedelta

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.modules.auth import owner_access
from src.modules.auth.models import AccessMail
from src.modules.auth.schemas import AccessMailKind
from src.modules.property.models import ApartmentMembership, MembershipLogEntry, User
from src.modules.property.schemas import (
    DisplayMode,
    EndReason,
    MembershipAction,
    RelationType,
)
from src.modules.property.service import MembershipService
from tests.auth.test_invitations import (  # noqa: F401
    API,
    app,
    as_,
    client,
    drain,
    invite_and_open,
    mail_settings,
    redeem,
    register,
    sign_in,
    unique,
    world,
)
from tests.auth.test_owner_change_requests import board, owner_membership, propose  # noqa: F401
from tests.factories import create_membership, create_user
from tests.smtp_server import SmtpServer


async def test_the_existing_owner_hears_of_a_new_owner_without_names(
    client: AsyncClient, world, db_session: AsyncSession, smtp_server: SmtpServer
) -> None:
    email = unique("buyer")
    _, token = await invite_and_open(
        client, smtp_server, as_(world, world.chairman),
        kind="OWNER", email=email, apartment_number="14",
    )  # fmt: skip
    form = (await redeem(client, token)).json()
    assert (await register(client, form["registration_token"])).status_code == 200

    await drain(client)
    seller = await db_session.scalar(select(User.email).where(User.id == world.owner_14.id))
    told = [m for m in smtp_server.messages if m["To"] == seller]
    assert len(told) == 1
    body = told[0].get_content()
    assert "Apt. 14" in body and "Nina" not in body and email not in body


async def opened_by(session: AsyncSession, world, actor) -> ApartmentMembership:
    """A membership opened by the chairman's invitation (the OPENED row names the inviter)."""
    person = await create_user(session, world.building, "Wrong Flat", email=unique("wrong"))
    membership_id = await MembershipService(session).open_membership(
        person.id, world.apt_2.id, RelationType.OWNER, DisplayMode.APARTMENT_ONLY, actor=actor
    )
    await session.commit()
    found = await session.get(ApartmentMembership, membership_id)
    assert found is not None
    return found


async def test_the_chairman_undoes_their_own_mistaken_invitation_within_72_hours(
    client: AsyncClient, world, board, db_session: AsyncSession, monkeypatch
) -> None:
    membership = await opened_by(db_session, world, world.chairman.id)
    other = await client.post(
        f"{API}/memberships/{membership.id}/undo-invitation", headers=as_(world, board)
    )
    assert other.status_code == 403

    later = datetime.now(UTC) + timedelta(hours=73)
    monkeypatch.setattr(owner_access, "_now", lambda: later)
    late = await client.post(
        f"{API}/memberships/{membership.id}/undo-invitation", headers=as_(world, world.chairman)
    )
    assert (late.status_code, late.json()["error_code"]) == (409, "UNDO_WINDOW_PASSED")

    monkeypatch.setattr(owner_access, "_now", lambda: datetime.now(UTC))
    undone = await client.post(
        f"{API}/memberships/{membership.id}/undo-invitation", headers=as_(world, world.chairman)
    )
    assert undone.status_code == 200, undone.text
    assert undone.json()["account_close_due_at"] is not None  # the pause
    entry = await db_session.scalar(
        select(MembershipLogEntry).where(
            MembershipLogEntry.membership_id == membership.id,
            MembershipLogEntry.action == MembershipAction.ENDED,
        )
    )
    assert entry is not None and entry.reason_code == EndReason.WRONG_PERSON


async def test_a_tenant_raised_to_owner_is_never_undone(
    client: AsyncClient, world, db_session: AsyncSession
) -> None:
    tenant = await create_user(db_session, world.building, "Raised Tenant")
    lease = await create_membership(db_session, tenant, world.apt_2, relation=RelationType.TENANT)
    await db_session.commit()
    assert await MembershipService(db_session).raise_to_owner(lease.id, actor=world.chairman.id)
    await db_session.commit()
    refused = await client.post(
        f"{API}/memberships/{lease.id}/undo-invitation", headers=as_(world, world.chairman)
    )
    assert (refused.status_code, refused.json()["error_code"]) == (409, "NOT_UNDOABLE")


async def test_the_board_reads_the_log_with_names_of_board_members_only(
    client: AsyncClient, world, board, db_session: AsyncSession
) -> None:
    membership = await owner_membership(db_session, world)
    await propose(client, as_(world, world.chairman), membership.id)

    log = await client.get(
        f"{API}/membership-log?apartment_id={world.apt_14.id}", headers=as_(world, board)
    )

    assert log.status_code == 200, log.text
    [entry] = log.json()["entries"]
    assert (entry["action"], entry["actor"], entry["reason_code"]) == (
        "END_PROPOSED",
        "Oleg Sidorov",
        "SALE",
    )
    assert entry["apartment_label"] == "Apt. 14"
    assert "Ivan Petrov" not in entry["subject_label"]  # the person concerned stays masked
    residents = await client.get(f"{API}/membership-log", headers=as_(world, world.owner_14))
    assert residents.status_code == 403
    accountant = await client.get(f"{API}/membership-log", headers=as_(world, world.accountant))
    assert accountant.status_code == 403


async def test_a_second_click_on_undo_is_refused(
    client: AsyncClient, world, db_session: AsyncSession
) -> None:
    membership = await opened_by(db_session, world, world.chairman.id)
    path = f"{API}/memberships/{membership.id}/undo-invitation"
    assert (await client.post(path, headers=as_(world, world.chairman))).status_code == 200
    again = await client.post(path, headers=as_(world, world.chairman))
    # Decided under the people lock: the membership is no longer active.
    assert (again.status_code, again.json()["error_code"]) == (404, "MEMBERSHIP_NOT_FOUND")
    ended = await db_session.scalars(
        select(AccessMail.id).where(AccessMail.kind == AccessMailKind.ENDED)
    )
    assert len(list(ended)) == 1  # one e-mail, one pause


async def test_a_board_member_acting_on_their_own_object_shows_by_role(
    client: AsyncClient, world, board, db_session: AsyncSession
) -> None:
    """Naming them would tell which object a board member holds."""
    await create_membership(db_session, board, world.apt_2)
    tenant = await create_user(db_session, world.building, "Their Tenant")
    await create_membership(db_session, tenant, world.apt_2, relation=RelationType.TENANT)
    await db_session.commit()
    removed = await client.delete(
        f"{API}/apartments/{world.apt_2.id}/tenants/{tenant.id}", headers=as_(world, board)
    )
    assert removed.status_code == 204

    log = await client.get(
        f"{API}/membership-log?apartment_id={world.apt_2.id}", headers=as_(world, world.chairman)
    )

    ended = next(e for e in log.json()["entries"] if e["action"] == "ENDED")
    assert ended["actor_is_party"] is True
    assert ended["actor"] == "Board"  # the role badge, never "Liis Juhatus"


async def test_the_proposal_mail_shows_as_sending_until_tried(
    client: AsyncClient, world, board, db_session: AsyncSession
) -> None:
    membership = await owner_membership(db_session, world)
    view = (await propose(client, as_(world, world.chairman), membership.id)).json()
    assert view["mails"] == {"proposed": "SENDING", "confirmed": "NOT_DUE"}
