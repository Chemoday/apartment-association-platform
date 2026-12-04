"""Races of task E7/A4 with real concurrent transactions (a scratch database, one connection per
transaction): the last chairman, the tenant limit, a double click, and the automatic closing."""

import asyncio
import contextvars
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from src.core.config import get_settings
from src.core.database import build_engine, session_outbox
from src.core.event_bus import InMemoryEventBus
from src.core.exceptions import DomainError
from src.modules.auth.accounts import AccountService
from src.modules.auth.invitations import (
    InvitationAcceptanceService,
    InvitationQueueService,
    InvitationService,
)
from src.modules.auth.invitations.store import InvitationStore
from src.modules.auth.links import LinkService
from src.modules.auth.models import AuthInvitation
from src.modules.auth.schemas import (
    InvitationKind,
    OwnerInvitationCreate,
    RegistrationRequest,
    StaffInvitationCreate,
    StaffRole,
    TenantInvitationCreate,
)
from src.modules.property.models import MembershipLogEntry, User
from src.modules.property.schemas import BuildingRole, Locale, MembershipAction, RelationType
from src.modules.property.service import MembershipService, ProfileService
from tests.db_utils import MigratedDatabase
from tests.factories import create_apartment, create_building, create_membership, create_user


@pytest.fixture
async def engine(migrated_database: MigratedDatabase) -> AsyncIterator[AsyncEngine]:
    async with migrated_database() as url:
        engine = build_engine(url)
        yield engine
        await engine.dispose()


@asynccontextmanager
async def unit(engine: AsyncEngine) -> AsyncIterator[AsyncSession]:
    async with AsyncSession(engine, expire_on_commit=False) as session:
        try:
            yield session
            await session.commit()
        except BaseException:
            await session.rollback()
            raise


async def outcome(engine: AsyncEngine, work: Callable[[AsyncSession], Awaitable[Any]]) -> str:
    """'ok', or the error code of a DomainError; any other error (a deadlock) fails the test."""
    try:
        async with unit(engine) as session:
            await work(session)
    except DomainError as exc:
        return exc.error_code
    return "ok"


async def caller(session: AsyncSession, user_id: uuid.UUID):
    current = await ProfileService(session).get_current_user(user_id)
    assert current is not None
    return current


async def invite_with_link(engine: AsyncEngine, inviter_id: uuid.UUID, body: object):
    """Create an invitation, then let the queue claim it: the link exists only once its e-mail
    goes out (E13 R4a). Returns the view and the mail."""
    async with unit(engine) as session:
        view = await InvitationService(session, get_settings()).create(
            await caller(session, inviter_id),
            body,  # type: ignore[arg-type]
        )
    async with unit(engine) as session:
        claimed, _ = await InvitationQueueService(session, get_settings()).claim_due(
            datetime.now(UTC), 1000
        )
    mail = next(queued.mail for queued in claimed if queued.invitation_id == view.invitation_id)
    return view, mail


def accounts(session: AsyncSession) -> AccountService:
    return AccountService(session, get_settings(), session_outbox(session, InMemoryEventBus()))


async def test_two_chairmen_stepping_down_at_once(engine: AsyncEngine) -> None:
    for _ in range(3):
        async with unit(engine) as session:
            building = await create_building(session)
            first = await create_user(session, building, "A", role=BuildingRole.CHAIRMAN)
            second = await create_user(session, building, "B", role=BuildingRole.CHAIRMAN)

        async def step_down(user_id: uuid.UUID):
            return lambda s: MembershipService(s).set_building_role(
                user_id, BuildingRole.BOARD, actor=None
            )

        results = await asyncio.gather(
            outcome(engine, await step_down(first.id)),
            outcome(engine, await step_down(second.id)),
        )
        assert sorted(results) == ["LAST_CHAIRMAN", "ok"]  # never a deadlock, never nobody


async def test_the_tenant_limit_holds_under_concurrency(engine: AsyncEngine) -> None:
    async with unit(engine) as session:
        building = await create_building(session)
        flat = await create_apartment(session, building, "14")
        owner = await create_user(session, building, "Owner")
        await create_membership(session, owner, flat)
        for name in ("T1", "T2"):
            tenant = await create_user(session, building, name)
            await create_membership(session, tenant, flat, relation=RelationType.TENANT)

    async def invite(session: AsyncSession) -> None:
        body = TenantInvitationCreate(
            kind=InvitationKind.TENANT,
            email=f"t.{uuid.uuid4().hex}@example.com",
            apartment_id=flat.id,
        )
        await InvitationService(session, get_settings()).create(
            await caller(session, owner.id), body
        )

    results = await asyncio.gather(outcome(engine, invite), outcome(engine, invite))
    assert sorted(results) == ["TENANT_LIMIT_REACHED", "ok"]


async def test_a_double_click_invites_once(engine: AsyncEngine) -> None:
    async with unit(engine) as session:
        building = await create_building(session)
        chairman = await create_user(session, building, "Chair", role=BuildingRole.CHAIRMAN)

    body = StaffInvitationCreate(
        kind=InvitationKind.STAFF, email="board@example.com", building_role=StaffRole.BOARD
    )

    async def invite(session: AsyncSession) -> None:
        await InvitationService(session, get_settings()).create(
            await caller(session, chairman.id), body
        )

    results = await asyncio.gather(outcome(engine, invite), outcome(engine, invite))
    assert sorted(results) == ["INVITATION_ALREADY_PENDING", "ok"]


async def test_ending_the_last_two_memberships_at_once_schedules_the_erasure(
    engine: AsyncEngine,
) -> None:
    """Tenancies, which the chairman ends directly (owner access needs four eyes, epic E16)."""
    async with unit(engine) as session:
        building = await create_building(session)
        chairman = await create_user(session, building, "Chair", role=BuildingRole.CHAIRMAN)
        person = await create_user(session, building, "Two Flats")
        first = await create_membership(
            session,
            person,
            await create_apartment(session, building, "1"),
            relation=RelationType.TENANT,
        )
        second = await create_membership(
            session,
            person,
            await create_apartment(session, building, "2"),
            relation=RelationType.TENANT,
        )

    def end(membership_id: uuid.UUID):
        async def work(session: AsyncSession) -> None:
            await accounts(session).end_membership(
                await caller(session, chairman.id), person.id, membership_id
            )

        return work

    results = await asyncio.gather(outcome(engine, end(first.id)), outcome(engine, end(second.id)))
    assert results == ["ok", "ok"]
    async with unit(engine) as session:
        active, due = (
            await session.execute(
                select(User.is_active, User.close_due_at).where(User.id == person.id)
            )
        ).one()
    # One of the two saw no membership left: the account waits out the pause (epic E16).
    assert active is True and due is not None


async def _accept_against_closing(engine: AsyncEngine, round_: int) -> None:
    async with unit(engine) as session:
        building = await create_building(session)
        chairman = await create_user(session, building, "Chair", role=BuildingRole.CHAIRMAN)
        email = f"x.{round_}.{uuid.uuid4().hex[:6]}@example.com"
        person = await create_user(session, building, "X", email=email)
        last = await create_membership(
            session,
            person,
            await create_apartment(session, building, "14"),
            relation=RelationType.TENANT,
        )
        await create_apartment(session, building, "2")
    _, mail = await invite_with_link(
        engine,
        chairman.id,
        OwnerInvitationCreate(kind=InvitationKind.OWNER, email=email, apartment_number="2"),
    )
    token = mail.link.rpartition("#")[2]

    async def accept(session: AsyncSession) -> None:
        current = await ProfileService(session).get_current_user(person.id)
        if current is not None:  # closed first: nobody is left to accept
            await InvitationAcceptanceService(session, get_settings()).accept(current, token)

    async def end(session: AsyncSession) -> None:
        await accounts(session).end_membership(
            await caller(session, chairman.id), person.id, last.id
        )

    results = await asyncio.gather(outcome(engine, accept), outcome(engine, end))
    assert set(results) <= {"ok", "INVALID_LINK"}
    async with unit(engine) as session:
        current = await ProfileService(session).get_current_user(person.id)
    # Either order: the tenancy ended (the account only waits out the pause, epic E16) and the
    # accepted invitation gives flat 2, which also cancels the pending erasure.
    assert current is not None and [m.apartment_number for m in current.memberships] == ["2"]


async def test_accepting_while_the_last_membership_ends(engine: AsyncEngine) -> None:
    """Accept locks like the closing does (the people lock first): no deadlock, and the end
    state is consistent either way."""
    for round_ in range(3):
        await _accept_against_closing(engine, round_)


async def test_re_inviting_while_a_co_owner_resends(engine: AsyncEngine) -> None:
    async with unit(engine) as session:
        building = await create_building(session)
        flat = await create_apartment(session, building, "14")
        first = await create_user(session, building, "Owner A")
        second = await create_user(session, building, "Owner B")
        await create_membership(session, first, flat)
        await create_membership(session, second, flat)
    body = TenantInvitationCreate(
        kind=InvitationKind.TENANT, email="tenant@example.com", apartment_id=flat.id
    )
    view, _ = await invite_with_link(engine, first.id, body)
    async with unit(engine) as session:
        await session.execute(
            update(AuthInvitation).values(expires_at=datetime.now(UTC) - timedelta(days=1))
        )

    async def re_invite(session: AsyncSession) -> None:
        await InvitationService(session, get_settings()).create(
            await caller(session, first.id), body
        )

    async def resend(session: AsyncSession) -> None:
        await InvitationService(session, get_settings()).resend(
            await caller(session, second.id), view.invitation_id
        )

    results = await asyncio.gather(outcome(engine, re_invite), outcome(engine, resend))
    # Whichever runs second sees the first one's result; never a deadlock.
    assert sorted(results) in (["INVITATION_ALREADY_PENDING", "ok"], ["INVITATION_NOT_FOUND", "ok"])


# A transaction marked slow waits just before it asks for the people lock, so the other one runs
# ahead and takes its own locks first: the interleaving that deadlocked when a path locked rows
# before the people lock.
_slow = contextvars.ContextVar("slow_people_lock", default=False)


@pytest.fixture
def slow_people_lock(monkeypatch: pytest.MonkeyPatch) -> None:
    original = MembershipService.lock_people

    async def lock_people(self: MembershipService, building_id: uuid.UUID) -> None:
        if _slow.get():
            await asyncio.sleep(0.5)
        await original(self, building_id)

    monkeypatch.setattr(MembershipService, "lock_people", lock_people)


async def test_closing_while_the_person_accepts(engine: AsyncEngine, slow_people_lock) -> None:
    async with unit(engine) as session:
        building = await create_building(session)
        chairman = await create_user(session, building, "Chair", role=BuildingRole.CHAIRMAN)
        person = await create_user(session, building, "X", email="x.close@example.com")
        await create_membership(
            session,
            person,
            await create_apartment(session, building, "14"),
            relation=RelationType.TENANT,  # owner access is never closed directly (epic E16)
        )
        await create_apartment(session, building, "2")
    _, mail = await invite_with_link(
        engine,
        chairman.id,
        OwnerInvitationCreate(
            kind=InvitationKind.OWNER, email="x.close@example.com", apartment_number="2"
        ),
    )
    token = mail.link.rpartition("#")[2]

    async def close(session: AsyncSession) -> None:
        _slow.set(True)
        await accounts(session).close(await caller(session, chairman.id), person.id)

    async def accept(session: AsyncSession) -> None:
        await asyncio.sleep(0.15)  # after the closing started
        current = await ProfileService(session).get_current_user(person.id)
        if current is not None:
            await InvitationAcceptanceService(session, get_settings()).accept(current, token)

    results = await asyncio.gather(outcome(engine, close), outcome(engine, accept))
    # Closed first: nobody is left to accept. Accepted first: the person holds owner access to
    # flat 2, which the chairman cannot close directly (epic E16).
    assert set(results) <= {"ok", "INVALID_LINK", "FOUR_EYES_REQUIRED"}
    async with unit(engine) as session:
        current = await ProfileService(session).get_current_user(person.id)
    if "FOUR_EYES_REQUIRED" in results:
        assert current is not None and "2" in [m.apartment_number for m in current.memberships]
    else:
        assert current is None
    # The closing decides under the people lock: owner access accepted meanwhile is never
    # ended by it.
    async with unit(engine) as session:
        closed_owner = await session.scalar(
            select(func.count(MembershipLogEntry.id)).where(
                MembershipLogEntry.subject_user_id == person.id,
                MembershipLogEntry.action == MembershipAction.ACCOUNT_CLOSED,
                MembershipLogEntry.relation_type == RelationType.OWNER,
            )
        )
    assert closed_owner == 0


async def test_registering_while_the_inviter_resends(engine: AsyncEngine, slow_people_lock) -> None:
    async with unit(engine) as session:
        building = await create_building(session)
        chairman = await create_user(session, building, "Chair", role=BuildingRole.CHAIRMAN)
        await create_apartment(session, building, "2")
    view, mail = await invite_with_link(
        engine,
        chairman.id,
        OwnerInvitationCreate(
            kind=InvitationKind.OWNER, email="new.owner@example.com", apartment_number="2"
        ),
    )
    async with unit(engine) as session:
        opened, _ = await LinkService(session, get_settings()).redeem(
            mail.link.rpartition("#")[2], "198.51.100.9", None
        )
    assert opened.registration_token is not None
    form = RegistrationRequest(
        registration_token=opened.registration_token, full_name="New Owner", locale=Locale.EN
    )

    async def register(session: AsyncSession) -> None:
        _slow.set(True)
        await InvitationAcceptanceService(session, get_settings()).register(form, None)

    async def resend(session: AsyncSession) -> None:
        await asyncio.sleep(0.15)  # after the registration started
        await InvitationService(session, get_settings()).resend(
            await caller(session, chairman.id), view.invitation_id
        )

    results = await asyncio.gather(outcome(engine, register), outcome(engine, resend))
    # Registered first: the resend finds it accepted. Resent first: the open form is cancelled.
    assert sorted(results) in (["INVITATION_ACCEPTED", "ok"], ["INVALID_LINK", "ok"])


@pytest.fixture
def slow_link_cleanup(monkeypatch: pytest.MonkeyPatch) -> None:
    """A transaction marked slow waits just before it deletes an invitation's links."""
    original = InvitationStore.drop_links

    async def drop_links(self: InvitationStore, invitation_id: uuid.UUID) -> None:
        if _slow.get():
            await asyncio.sleep(0.5)
        await original(self, invitation_id)

    monkeypatch.setattr(InvitationStore, "drop_links", drop_links)


async def test_registering_while_the_link_opens_again(
    engine: AsyncEngine, slow_link_cleanup
) -> None:
    """One tab submits the form while another opens the invitation link again: the invitation is
    locked before its tokens on both paths, so no deadlock."""
    async with unit(engine) as session:
        building = await create_building(session)
        chairman = await create_user(session, building, "Chair", role=BuildingRole.CHAIRMAN)
        await create_apartment(session, building, "2")
    _, mail = await invite_with_link(
        engine,
        chairman.id,
        OwnerInvitationCreate(
            kind=InvitationKind.OWNER, email="two.tabs@example.com", apartment_number="2"
        ),
    )
    link = mail.link.rpartition("#")[2]
    async with unit(engine) as session:
        opened, _ = await LinkService(session, get_settings()).redeem(link, "198.51.100.10", None)
    assert opened.registration_token is not None
    form = RegistrationRequest(
        registration_token=opened.registration_token, full_name="Two Tabs", locale=Locale.EN
    )

    async def register(session: AsyncSession) -> None:
        _slow.set(True)
        await InvitationAcceptanceService(session, get_settings()).register(form, None)

    async def reopen(session: AsyncSession) -> None:
        await asyncio.sleep(0.15)  # while the registration holds the invitation
        await LinkService(session, get_settings()).redeem(link, "198.51.100.10", None)

    results = await asyncio.gather(outcome(engine, register), outcome(engine, reopen))
    assert sorted(results) == ["INVALID_LINK", "ok"]  # registered; the used link is refused


async def test_two_queue_runs_never_claim_the_same_e_mail(engine: AsyncEngine) -> None:
    """The queue claims with SKIP LOCKED (E13 R4a): two runs at once split the due e-mails."""
    async with unit(engine) as session:
        building = await create_building(session)
        chairman = await create_user(session, building, "Chair", role=BuildingRole.CHAIRMAN)
        for number in ("1", "2", "3", "4"):
            await create_apartment(session, building, number)
    ids = set()
    for number in ("1", "2", "3", "4"):
        async with unit(engine) as session:
            view = await InvitationService(session, get_settings()).create(
                await caller(session, chairman.id),
                OwnerInvitationCreate(
                    kind=InvitationKind.OWNER,
                    email=f"q{number}.{uuid.uuid4().hex[:6]}@example.com",
                    apartment_number=number,
                ),
            )
            ids.add(view.invitation_id)
    entered = asyncio.Event()
    claims: list[set[uuid.UUID]] = []

    async def claim(session: AsyncSession, first: bool) -> None:
        if not first:
            await entered.wait()  # the other transaction holds its rows now
        claimed, _ = await InvitationQueueService(session, get_settings()).claim_due(
            datetime.now(UTC), 2
        )
        claims.append({q.invitation_id for q in claimed} & ids)
        if first:
            entered.set()
            await asyncio.sleep(0.3)  # keep the row locks while the other one claims

    await asyncio.gather(
        outcome(engine, lambda s: claim(s, True)), outcome(engine, lambda s: claim(s, False))
    )
    assert len(claims) == 2 and not (claims[0] & claims[1])
    assert claims[0] | claims[1] == ids


async def test_two_submits_of_one_join_code_store_one_request(engine: AsyncEngine) -> None:
    """A join code works once (E13 R4c): two people submitting the same sheet at the same time."""
    from src.modules.auth.join import JoinService
    from src.modules.auth.models import AuthJoinRequest
    from src.modules.auth.schemas import JoinSubmit

    settings = get_settings().model_copy(update={"DEMO_MODE_ENABLED": False})
    async with unit(engine) as session:
        building = await create_building(session)
        chairman = await create_user(session, building, "Chair", role=BuildingRole.CHAIRMAN)
        flat = await create_apartment(session, building, "7")
    async with unit(engine) as session:
        issued = await JoinService(session, settings).issue(
            await caller(session, chairman.id), [flat.id]
        )
    code = issued.codes[0].join_code

    async def submit(session: AsyncSession, n: int) -> None:
        body = JoinSubmit(
            join_code=code,
            full_name=f"Person {n}",
            phone="+372 5555 0000",
            email=f"p{n}.{uuid.uuid4().hex[:6]}@example.com",
        )
        await JoinService(session, settings).submit(body, f"198.51.100.{n}")

    results = await asyncio.gather(
        outcome(engine, lambda s: submit(s, 1)), outcome(engine, lambda s: submit(s, 2))
    )
    assert sorted(results) == ["INVALID_JOIN_CODE", "ok"]
    async with unit(engine) as session:
        stored = await session.scalar(
            select(func.count(AuthJoinRequest.id)).where(AuthJoinRequest.apartment_id == flat.id)
        )
    assert stored == 1
