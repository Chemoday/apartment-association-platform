"""The pause before erasure, restore and corrections (epic E16 task O4c, docs/API.md section 7,
"The pause before erasure, restore and corrections")."""
# ruff: noqa: F811 (fixtures imported from other test modules are redefined names to pytest)

from datetime import UTC, datetime, timedelta

from httpx import AsyncClient
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from src.modules.auth import owner_access
from src.modules.auth.access_mails import queue_access_mail
from src.modules.auth.cleanup import cleanup_tick, erase_due_accounts
from src.modules.auth.models import AccessMail
from src.modules.auth.schemas import AccessMailKind, AccessMailOutcome
from src.modules.property.models import ApartmentMembership, MembershipLogEntry, User
from src.modules.property.schemas import BuildingRole, DisplayMode, MembershipAction, RelationType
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
from tests.auth.test_owner_change_requests import (  # noqa: F401
    board,
    owner_membership,
    propose,
)
from tests.factories import create_membership, create_user


async def confirmed_end(client: AsyncClient, world, board, membership_id) -> str:
    request_id = (await propose(client, as_(world, world.chairman), membership_id)).json()[
        "request_id"
    ]
    await drain(client)  # the proposal e-mail goes out first (RT-04)
    done = await client.post(f"{API}/end-requests/{request_id}/confirm", headers=as_(world, board))
    assert done.status_code == 200, done.text
    return request_id


async def fresh(session: AsyncSession, model, key):
    return await session.scalar(
        select(model).where(model.id == key).execution_options(populate_existing=True)
    )


async def erase(client: AsyncClient, days: int) -> int:
    app_ = client._transport.app  # type: ignore[attr-defined]
    return await erase_due_accounts(
        app_.state.auth_session_factory,
        app_.state.event_bus,
        app_.state.settings,
        now=datetime.now(UTC) + timedelta(days=days),
    )


async def test_the_empty_account_sees_its_erasure_date_and_is_erased_after_the_pause(
    client: AsyncClient, world, board, db_session: AsyncSession
) -> None:
    membership = await owner_membership(db_session, world)
    await confirmed_end(client, world, board, membership.id)

    me = (await client.get("/api/v1/property/me", headers=as_(world, world.owner_14))).json()
    assert me["memberships"] == [] and me["account_close_due_at"] is not None

    assert await erase(client, days=13) == 0  # still within the pause
    assert (await fresh(db_session, User, world.owner_14.id)).is_active
    assert await erase(client, days=15) == 1
    gone = await fresh(db_session, User, world.owner_14.id)
    assert (gone.is_active, gone.email, gone.full_name) == (False, None, "Former resident")


async def test_a_restore_gives_the_same_period_back_and_cancels_the_erasure(
    client: AsyncClient, world, board, db_session: AsyncSession
) -> None:
    membership = await owner_membership(db_session, world)
    started, mode = membership.started_at, membership.privacy_display_mode
    await confirmed_end(client, world, board, membership.id)

    restored = await client.post(
        f"{API}/memberships/{membership.id}/restore", headers=as_(world, world.chairman)
    )

    assert restored.status_code == 200, restored.text
    back = await fresh(db_session, ApartmentMembership, membership.id)
    assert (back.ended_at, back.started_at, back.privacy_display_mode) == (None, started, mode)
    assert mode == DisplayMode.INITIALS
    assert (await fresh(db_session, User, world.owner_14.id)).close_due_at is None
    assert await erase(client, days=30) == 0
    entry = await db_session.scalar(
        select(MembershipLogEntry).where(MembershipLogEntry.action == MembershipAction.RESTORED)
    )
    assert entry is not None and entry.corrects_log_id is not None
    listed = (await client.get(f"{API}/end-requests", headers=as_(world, board))).json()
    assert listed["requests"][0]["status"] == "RESTORED"


async def test_a_restore_after_fourteen_days_is_refused(
    client: AsyncClient, world, board, db_session: AsyncSession, monkeypatch
) -> None:
    membership = await owner_membership(db_session, world)
    await confirmed_end(client, world, board, membership.id)
    later = datetime.now(UTC) + timedelta(days=15)
    monkeypatch.setattr(owner_access, "_now", lambda: later)
    late = await client.post(
        f"{API}/memberships/{membership.id}/restore", headers=as_(world, world.chairman)
    )
    assert (late.status_code, late.json()["error_code"]) == (409, "RESTORE_WINDOW_PASSED")


async def test_only_the_owner_who_ended_a_tenancy_restores_it(
    client: AsyncClient, world, db_session: AsyncSession
) -> None:
    tenant = await create_user(db_session, world.building, "Tenant Fourteen")
    lease = await create_membership(db_session, tenant, world.apt_14, relation=RelationType.TENANT)
    await db_session.commit()
    removed = await client.delete(
        f"{API}/apartments/{world.apt_14.id}/tenants/{tenant.id}",
        headers=as_(world, world.owner_14),
    )
    assert removed.status_code == 204
    assert (await fresh(db_session, User, tenant.id)).close_due_at is not None  # paused

    chairman = await client.post(
        f"{API}/memberships/{lease.id}/restore", headers=as_(world, world.chairman)
    )
    assert chairman.status_code == 403
    owner = await client.post(
        f"{API}/memberships/{lease.id}/restore", headers=as_(world, world.owner_14)
    )
    assert owner.status_code == 200, owner.text


async def test_the_chairman_cannot_close_an_account_that_holds_owner_access(
    client: AsyncClient, world, db_session: AsyncSession
) -> None:
    closed = await client.delete(
        f"{API}/users/{world.owner_14.id}", headers=as_(world, world.chairman)
    )
    assert (closed.status_code, closed.json()["error_code"]) == (409, "FOUR_EYES_REQUIRED")


async def end_row_id(session: AsyncSession, membership_id):
    return await session.scalar(
        select(MembershipLogEntry.id).where(
            MembershipLogEntry.membership_id == membership_id,
            MembershipLogEntry.action == MembershipAction.END_CONFIRMED,
        )
    )


async def test_a_wrong_reason_is_corrected_by_a_new_row(
    client: AsyncClient, world, board, db_session: AsyncSession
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
    assert corrected.json()["status"] == "CONFIRMED"
    row = await db_session.scalar(
        select(MembershipLogEntry).where(MembershipLogEntry.corrects_log_id == log_id)
    )
    assert row is not None and row.action == MembershipAction.CORRECTED
    assert row.reason_code is not None and row.reason_code.value == "DEATH"


async def test_after_the_erasure_a_correction_needs_a_second_board_member(
    client: AsyncClient, world, board, db_session: AsyncSession
) -> None:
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
    same = await client.post(
        f"{API}/membership-log/corrections/{correction_id}/confirm",
        headers=as_(world, world.chairman),
    )
    assert same.status_code == 403
    listed = await client.get(
        f"{API}/membership-log/corrections?status=PENDING", headers=as_(world, board)
    )
    assert [c["correction_id"] for c in listed.json()["corrections"]] == [correction_id]
    confirmed = await client.post(
        f"{API}/membership-log/corrections/{correction_id}/confirm", headers=as_(world, board)
    )
    assert confirmed.json()["status"] == "CONFIRMED"


async def test_the_person_concerned_never_restores_their_own_owner_access(
    client: AsyncClient, world, board, db_session: AsyncSession, mail_settings
) -> None:
    """The chairman's own flat ends by four eyes; afterwards they are no member, still a party."""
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

    own = await client.post(
        f"{API}/memberships/{flat.id}/restore", headers=as_(world, world.chairman)
    )
    assert (own.status_code, own.json()["error_code"]) == (403, "ACTOR_IS_PARTY")

    # Not even once the rest of the board has stepped down and the chairman is alone.
    service = MembershipService(db_session)
    for member in (board, second):
        await service.set_building_role(member.id, BuildingRole.USER, actor=world.chairman.id)
    await db_session.commit()
    alone = await client.post(
        f"{API}/memberships/{flat.id}/restore", headers=as_(world, world.chairman)
    )
    assert (alone.status_code, alone.json()["error_code"]) == (403, "ACTOR_IS_PARTY")


async def test_restored_owner_access_tells_the_other_owners(
    client: AsyncClient, world, board, db_session: AsyncSession
) -> None:
    co_owner = await create_user(db_session, world.building, "Co Owner", email=unique("co"))
    await create_membership(db_session, co_owner, world.apt_14)
    await db_session.commit()
    membership = await owner_membership(db_session, world)
    await confirmed_end(client, world, board, membership.id)

    restored = await client.post(
        f"{API}/memberships/{membership.id}/restore", headers=as_(world, world.chairman)
    )

    assert restored.status_code == 200, restored.text
    told = await db_session.scalars(
        select(AccessMail.user_id).where(AccessMail.kind == AccessMailKind.OWNER_ADDED)
    )
    assert list(told) == [co_owner.id]


async def test_an_own_end_is_never_restored_by_the_board(
    client: AsyncClient, world, db_session: AsyncSession
) -> None:
    await create_membership(db_session, world.owner_14, world.apt_2)  # the account stays
    await db_session.commit()
    membership = await owner_membership(db_session, world)
    ended = await client.post(
        f"{API}/me/memberships/{membership.id}/end",
        json={"reason_code": "SALE"},
        headers=as_(world, world.owner_14),
    )
    assert ended.status_code == 200

    back = await client.post(
        f"{API}/memberships/{membership.id}/restore", headers=as_(world, world.chairman)
    )
    assert (back.status_code, back.json()["error_code"]) == (409, "NOT_RESTORABLE")


async def test_an_owner_who_sold_no_longer_restores_their_tenant(
    client: AsyncClient, world, db_session: AsyncSession
) -> None:
    await create_membership(db_session, world.owner_14, world.apt_2)  # the account stays
    tenant = await create_user(db_session, world.building, "Tenant Fourteen")
    lease = await create_membership(db_session, tenant, world.apt_14, relation=RelationType.TENANT)
    await db_session.commit()
    owner = as_(world, world.owner_14)
    removed = await client.delete(
        f"{API}/apartments/{world.apt_14.id}/tenants/{tenant.id}", headers=owner
    )
    assert removed.status_code == 204
    membership = await owner_membership(db_session, world)
    sold = await client.post(
        f"{API}/me/memberships/{membership.id}/end", json={"reason_code": "SALE"}, headers=owner
    )
    assert sold.status_code == 200

    late = await client.post(f"{API}/memberships/{lease.id}/restore", headers=owner)
    assert late.status_code == 403


async def test_a_staff_role_cancels_the_pending_erasure(
    client: AsyncClient, world, board, db_session: AsyncSession
) -> None:
    membership = await owner_membership(db_session, world)
    await confirmed_end(client, world, board, membership.id)
    assert (await fresh(db_session, User, world.owner_14.id)).close_due_at is not None

    await MembershipService(db_session).set_building_role(
        world.owner_14.id, BuildingRole.ACCOUNTANT, actor=world.chairman.id
    )
    await db_session.commit()

    assert (await fresh(db_session, User, world.owner_14.id)).close_due_at is None
    assert await erase(client, days=30) == 0


async def test_the_clean_up_deletes_old_access_mails_but_keeps_a_pending_requests(
    client: AsyncClient, world, board, db_session: AsyncSession
) -> None:
    membership = await owner_membership(db_session, world)
    request_id = (await propose(client, as_(world, world.chairman), membership.id)).json()[
        "request_id"
    ]
    old = datetime.now(UTC) - timedelta(days=91)
    await queue_access_mail(
        db_session,
        kind=AccessMailKind.OWNER_ADDED,
        building_id=world.building.id,
        user_id=world.owner_14.id,
        apartment_id=world.apt_14.id,
        now=old,
    )
    await db_session.execute(
        update(AccessMail).values(outcome=AccessMailOutcome.SENT, sent_at=old, created_at=old)
    )
    await db_session.commit()
    app_ = client._transport.app  # type: ignore[attr-defined]

    await cleanup_tick(app_.state.auth_session_factory)

    left = await db_session.scalars(
        select(AccessMail.end_request_id).execution_options(populate_existing=True)
    )
    assert [str(r) for r in left] == [request_id]  # the pending request's proposal stays
