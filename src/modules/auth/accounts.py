"""Residents, roles, ending memberships and closing accounts (task E7/A4, docs/API.md section 7,
"Residents, roles and closing accounts").

Closing is the only way to take access away: it removes the personal data, signs the person out
everywhere, deletes their links and the invitations to their e-mail, and stores the durable event
UserAccountClosed (ids only) in the same transaction, so notifications drops what it kept.
An account closes by itself when its last membership ends and it has no staff role.
"""

import uuid
from datetime import UTC, datetime

from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.config import Settings
from src.core.event_bus import EventOutbox
from src.core.security import TokenClaims
from src.modules.auth.errors import (
    forbidden,
    four_eyes_required,
    membership_not_found,
    reauthentication_required,
    user_not_found,
)
from src.modules.auth.events import UserAccountClosed, tell_board_of_role
from src.modules.auth.invitations import InvitationService
from src.modules.auth.models import AuthToken
from src.modules.auth.passwords import delete_identities
from src.modules.auth.policies import ERASURE_PAUSE, is_recent_sign_in
from src.modules.auth.schemas import (
    InvitationView,
    OwnEndReason,
    OwnEndResponse,
    PeopleResponse,
    PersonMembershipView,
    PersonView,
    ResidentsResponse,
    ResidentView,
    RoleUpdateResponse,
)
from src.modules.auth.service import AuthService
from src.modules.property.schemas import (
    ApartmentRefDTO,
    BuildingRole,
    CurrentUserDTO,
    EndReason,
    RelationType,
    UserRefDTO,
)
from src.modules.property.service import (
    BuildingService,
    MembershipService,
    PeopleService,
    ProfileService,
)


def _now() -> datetime:
    return datetime.now(UTC)


class AccountService:
    def __init__(self, session: AsyncSession, settings: Settings, outbox: EventOutbox) -> None:
        self.session = session
        self.settings = settings
        self.outbox = outbox
        self.buildings = BuildingService(session)
        self.memberships = MembershipService(session)
        # Not `people` or `residents`: those are this service's own methods.
        self.people_reads = PeopleService(session)
        self.profile = ProfileService(session)
        self.invitations = InvitationService(session, settings)

    # --- An apartment's residents (owners of the apartment, the chairman) ----------------------

    async def residents(self, caller: CurrentUserDTO, apartment_id: uuid.UUID) -> ResidentsResponse:
        await self._owner_or_chairman(caller, apartment_id)
        residents = await self.people_reads.apartment_residents(apartment_id)
        emails = await self.invitations.invited_emails_by_membership(
            caller.id, [r.membership_id for r in residents]
        )
        return ResidentsResponse(
            residents=[
                ResidentView(
                    user_id=r.user_id,
                    membership_id=r.membership_id,
                    relation_type=r.relation_type,
                    display_label=r.display_label,
                    since=r.since,
                    invited_email=emails.get(r.membership_id),
                )
                for r in residents
            ],
            pending_invitations=await self.invitations.open_for_apartment(caller, apartment_id),
        )

    async def remove_tenant(
        self, caller: CurrentUserDTO, apartment_id: uuid.UUID, user_id: uuid.UUID
    ) -> None:
        """An owner ends a tenant's membership in their apartment."""
        await self._owner(caller, apartment_id)
        await self._end_tenant(apartment_id, user_id, caller.building_id, actor=caller.id)

    async def replace_tenant(
        self, caller: CurrentUserDTO, apartment_id: uuid.UUID, user_id: uuid.UUID, email: str
    ) -> InvitationView:
        """One transaction: end the old tenant's membership, then invite the new e-mail (the
        tenant limit counts without the replaced tenant). Any error undoes both."""
        apartment = await self._owner(caller, apartment_id)
        await self._end_tenant(apartment_id, user_id, caller.building_id, actor=caller.id)
        return await self.invitations.invite_tenant(caller, apartment.apartment_id, email)

    # --- The chairman's administration -------------------------------------------------------

    async def people(self, caller: CurrentUserDTO) -> PeopleResponse:
        self._chairman(caller)
        people = await self.people_reads.building_people(caller.building_id)
        by_membership = await self.invitations.invited_emails_by_membership(
            caller.id, [m.membership_id for p in people for m in p.memberships]
        )
        by_staff = await self.invitations.invited_emails_by_staff(
            caller.id,
            {p.user_id: p.building_role for p in people if p.building_role != BuildingRole.USER},
        )
        return PeopleResponse(
            people=[
                PersonView(
                    user_id=p.user_id,
                    is_me=p.user_id == caller.id,
                    display_label=p.display_label,
                    building_role=p.building_role,
                    invited_email=by_staff.get(p.user_id),
                    memberships=[
                        PersonMembershipView(
                            membership_id=m.membership_id,
                            apartment_id=m.apartment_id,
                            apartment_number=m.apartment_number,
                            apartment_kind=m.apartment_kind,
                            relation_type=m.relation_type,
                            display_label=m.display_label,
                            since=m.since,
                            invited_email=by_membership.get(m.membership_id),
                        )
                        for m in p.memberships
                    ],
                )
                for p in people
            ]
        )

    async def end_membership(
        self, caller: CurrentUserDTO, user_id: uuid.UUID, membership_id: uuid.UUID
    ) -> None:
        self._chairman(caller)
        person = await self._person(caller, user_id)
        await self.memberships.lock_people(caller.building_id)  # decide on what stays put
        membership = await self.people_reads.membership_ref(membership_id)
        if membership is None or membership.user_id != person.user_id:
            raise membership_not_found()
        if membership.relation_type == RelationType.OWNER:
            raise four_eyes_required()  # epic E16: an end request, or the owner themselves
        if not await self.memberships.end_membership(membership_id, actor=caller.id):
            await self.memberships.schedule_close(person.user_id, _now() + ERASURE_PAUSE)

    async def end_own(
        self,
        caller: CurrentUserDTO,
        claims: TokenClaims | None,
        membership_id: uuid.UUID,
        reason: OwnEndReason,
    ) -> OwnEndResponse:
        """Epic E16: a person ends their own membership ("I no longer have this object"), the
        normal path after a sale. A fresh sign-in, so a stolen session cannot drop someone's
        access; an account left empty closes at once (the person chose it)."""
        if not is_recent_sign_in(claims.auth_time if claims else None, _now()):
            raise reauthentication_required()
        await self.memberships.lock_people(caller.building_id)
        membership = await self.people_reads.membership_ref(membership_id)
        if membership is None or membership.user_id != caller.id:
            raise membership_not_found()
        await self.invitations.drop_owner_invitations(
            caller.id, membership.apartment_id, caller.building_id
        )
        still_active = await self.memberships.end_membership(
            membership_id, actor=caller.id, reason=EndReason(reason.value)
        )
        if still_active:
            return OwnEndResponse(account_closed=False)
        await self._close(caller.id, caller.building_id, actor=caller.id)
        return OwnEndResponse(account_closed=True)

    async def set_role(
        self, caller: CurrentUserDTO, user_id: uuid.UUID, role: BuildingRole
    ) -> RoleUpdateResponse:
        """Change a role; USER for a person without a membership closes the account."""
        self._chairman(caller)
        person = await self._person(caller, user_id)
        previous = await self.memberships.set_building_role(
            person.user_id, role, actor=caller.id
        )  # LAST_CHAIRMAN
        tell_board_of_role(
            self.outbox,
            building_id=caller.building_id,
            user_id=person.user_id,
            previous_role=previous,
            building_role=role,
            changed_by=caller.id,
        )
        closed = False
        if role == BuildingRole.USER:
            current = await self.profile.get_current_user(person.user_id)
            if current is not None and not current.memberships:
                await self._close(person.user_id, person.building_id, actor=caller.id)
                closed = True
        return RoleUpdateResponse(user_id=person.user_id, building_role=role, account_closed=closed)

    async def close(self, caller: CurrentUserDTO, user_id: uuid.UUID) -> None:
        """Closes at once (a taken-over account, an erasure request); an account that holds
        owner access ends that access through an end request first (epic E16)."""
        self._chairman(caller)
        person = await self._person(caller, user_id)
        # Under the lock, so an owner invitation accepted meanwhile is seen (epic E16).
        await self.memberships.lock_people(person.building_id)
        current = await self.profile.get_current_user(person.user_id)
        if current is not None and any(
            m.relation_type == RelationType.OWNER for m in current.memberships
        ):
            raise four_eyes_required()
        await self._close(person.user_id, person.building_id, actor=caller.id)

    async def erase_if_due(self, user_id: uuid.UUID, building_id: uuid.UUID, now: datetime) -> bool:
        """The clean-up's erasure of an account left empty by someone else's end (epic E16),
        once its pause is over; checked again under the people lock (a restore or a new
        membership in between wins)."""
        await self.memberships.lock_people(building_id)
        if not await self.people_reads.close_is_due(user_id, now):
            return False
        await self._close(user_id, building_id, actor=None)
        return True

    # --- Internals ------------------------------------------------------------------------------

    @staticmethod
    def _chairman(caller: CurrentUserDTO) -> None:
        if caller.building_role != BuildingRole.CHAIRMAN:
            raise forbidden()

    async def _person(self, caller: CurrentUserDTO, user_id: uuid.UUID) -> UserRefDTO:
        person = await self.people_reads.user_ref(user_id)
        if person is None or person.building_id != caller.building_id:
            raise user_not_found()
        return person

    async def _apartment(self, caller: CurrentUserDTO, apartment_id: uuid.UUID) -> ApartmentRefDTO:
        apartment = await self.buildings.apartment_ref(apartment_id)
        if apartment is None or apartment.building_id != caller.building_id:
            raise forbidden()  # an unknown apartment answers like someone else's
        return apartment

    async def _owner(self, caller: CurrentUserDTO, apartment_id: uuid.UUID) -> ApartmentRefDTO:
        apartment = await self._apartment(caller, apartment_id)
        if not await self.people_reads.is_owner_of(caller.id, apartment_id):
            raise forbidden()
        return apartment

    async def _owner_or_chairman(
        self, caller: CurrentUserDTO, apartment_id: uuid.UUID
    ) -> ApartmentRefDTO:
        apartment = await self._apartment(caller, apartment_id)
        if (
            caller.building_role != BuildingRole.CHAIRMAN
            and not await self.people_reads.is_owner_of(caller.id, apartment_id)
        ):
            raise forbidden()
        return apartment

    async def _end_tenant(
        self,
        apartment_id: uuid.UUID,
        user_id: uuid.UUID,
        building_id: uuid.UUID,
        *,
        actor: uuid.UUID,
    ) -> None:
        await self.memberships.lock_people(building_id)
        membership = await self.people_reads.active_membership(user_id, apartment_id)
        if membership is None or membership.relation_type != RelationType.TENANT:
            raise membership_not_found()
        if not await self.memberships.end_membership(membership.membership_id, actor=actor):
            await self.memberships.schedule_close(user_id, _now() + ERASURE_PAUSE)

    async def _close(
        self, user_id: uuid.UUID, building_id: uuid.UUID, *, actor: uuid.UUID | None
    ) -> None:
        # The people lock before the invitation rows (the one lock order, see lock_people).
        await self.memberships.lock_people(building_id)
        # The invitations to the e-mail are found while the account still has it.
        await self.invitations.drop_for_closed_account(user_id, building_id)
        if not await self.memberships.close_account(user_id, actor=actor):  # LAST_CHAIRMAN
            return
        await AuthService(self.session, self.settings).revoke_all(user_id, reason="account_closed")
        await delete_identities(self.session, user_id)
        await self.session.execute(
            delete(AuthToken)
            .where(AuthToken.user_id == user_id)
            .execution_options(synchronize_session=False)
        )
        self.outbox.add(UserAccountClosed(user_id=user_id, building_id=building_id))
