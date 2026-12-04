"""Issuing invitations, by the chairman and by the owners (docs/API.md section 7), and the records
that module auth keeps about them for the accounts."""

import uuid
from collections.abc import Iterable
from datetime import datetime, timedelta

from sqlalchemy import and_, delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.config import Settings
from src.core.exceptions import DomainError
from src.modules.auth.errors import (
    apartment_not_found,
    conflict,
    forbidden,
    invitation_not_found,
    locale_not_offered,
    rate_limited,
)
from src.modules.auth.invitations.store import InvitationStore, offered_locales
from src.modules.auth.mail import AuthMail
from src.modules.auth.models import AuthAttempt, AuthInvitation
from src.modules.auth.policies import INVITATION_TTL, INVITATIONS_PER_INVITER_PER_HOUR, user_subject
from src.modules.auth.schemas import (
    AttemptKind,
    InvitationCreate,
    InvitationKind,
    InvitationView,
    OwnerInvitationCreate,
    StaffInvitationCreate,
    StaffRole,
    TenantInvitationCreate,
)
from src.modules.property.schemas import BuildingRole, CurrentUserDTO, Locale, RelationType
from src.modules.property.service import BuildingService, MembershipService, PeopleService

HOUR = timedelta(hours=1)


class InvitationService:
    """The invitations of the chairman and the owners: create, resend, delete, list."""

    def __init__(self, session: AsyncSession, settings: Settings) -> None:
        self.session = session
        self.settings = settings
        self.store = InvitationStore(session, settings)
        self.buildings = BuildingService(session)
        self.memberships = MembershipService(session)
        self.people = PeopleService(session)

    async def create(self, caller: CurrentUserDTO, body: InvitationCreate) -> InvitationView:
        """Invite someone (201); the e-mail is queued. The answer is the same whether the
        e-mail has an account."""
        now = self.store.now()
        apartment_id: uuid.UUID | None = None
        if isinstance(body, OwnerInvitationCreate | StaffInvitationCreate):
            if caller.building_role != BuildingRole.CHAIRMAN:
                raise forbidden()
        if isinstance(body, OwnerInvitationCreate):
            apartment = await self.buildings.apartment_by_ref(
                caller.building_id, body.apartment_kind, body.apartment_number
            )
            if apartment is None:
                raise apartment_not_found()
            apartment_id = apartment.apartment_id
        elif isinstance(body, TenantInvitationCreate):
            apartment = await self.buildings.apartment_ref(body.apartment_id)
            if apartment is None or apartment.building_id != caller.building_id:
                raise apartment_not_found()
            if not await self.people.is_owner_of(caller.id, apartment.apartment_id):
                raise forbidden()
            apartment_id = apartment.apartment_id
        if body.locale is not None and body.locale.value not in offered_locales(self.settings):
            raise locale_not_offered()  # after the checks of who may invite
        building_role = body.building_role if isinstance(body, StaffInvitationCreate) else None
        return await self._invite(
            caller,
            kind=body.kind,
            email=body.email,
            apartment_id=apartment_id,
            building_role=building_role,
            locale=body.locale,
            now=now,
        )

    async def invite_tenant(
        self, caller: CurrentUserDTO, apartment_id: uuid.UUID, email: str
    ) -> InvitationView:
        """A TENANT invitation whose caller is already known to own the apartment (replace)."""
        return await self._invite(
            caller,
            kind=InvitationKind.TENANT,
            email=email,
            apartment_id=apartment_id,
            building_role=None,
            locale=None,
            now=self.store.now(),
        )

    async def _invite(
        self,
        caller: CurrentUserDTO,
        *,
        kind: InvitationKind,
        email: str,
        apartment_id: uuid.UUID | None,
        building_role: StaffRole | None,
        locale: Locale | None,
        now: datetime,
    ) -> InvitationView:
        await self.memberships.lock_people(caller.building_id)  # the one lock order, see there
        await self._check_limit(caller.id, now)
        invitation = await self.store.open(
            caller,
            kind=kind,
            email=email,
            apartment_id=apartment_id,
            building_role=building_role,
            locale=locale,
            now=now,
        )
        self._record_send(caller.id, now)
        await self.session.flush()
        return (await self.store.views([invitation], caller.id, now))[0]

    async def resend(self, caller: CurrentUserDTO, invitation_id: uuid.UUID) -> InvitationView:
        """Queue a pending or expired invitation again: a new link when it goes out, and the 7
        days start again."""
        now = self.store.now()
        await self.memberships.lock_people(caller.building_id)
        invitation = await self._visible_for_update(caller, invitation_id)
        if invitation.accepted_at is not None:
            raise self._accepted()
        if not await self.store.applies(invitation, {}):
            raise conflict(
                "INVITATION_NO_LONGER_VALID",
                "This invitation no longer applies; delete it instead.",
            )
        await self._check_limit(caller.id, now)
        if invitation.kind == InvitationKind.TENANT and invitation.expires_at <= now:
            assert invitation.apartment_id is not None
            # An expired invitation does not count toward the limit; a resent one does again.
            await self.buildings.lock_apartment(invitation.apartment_id)
            await self.store.check_tenant_limit(invitation.apartment_id, now)
        await self.store.drop_links(invitation.id)  # the old link stops working at once
        self.store.queue(invitation, now)
        self._record_send(caller.id, now)
        await self.session.flush()
        return (await self.store.views([invitation], caller.id, now))[0]

    async def delete(self, caller: CurrentUserDTO, invitation_id: uuid.UUID) -> None:
        await self.memberships.lock_people(caller.building_id)
        invitation = await self._visible_for_update(caller, invitation_id)
        if invitation.accepted_at is not None:
            raise self._accepted()
        await self.session.delete(invitation)  # its links cascade
        await self.session.flush()

    async def list_for(self, caller: CurrentUserDTO) -> list[InvitationView]:
        """The chairman sees the building's invitations; an owner the TENANT invitations of the
        apartments they own; anyone else none. Newest first."""
        query = select(AuthInvitation).where(AuthInvitation.building_id == caller.building_id)
        if caller.building_role != BuildingRole.CHAIRMAN:
            owned = self._owned_apartments(caller)
            if not owned:
                return []
            query = query.where(
                AuthInvitation.kind == InvitationKind.TENANT,
                AuthInvitation.apartment_id.in_(owned),
            )
        rows = list(
            await self.session.scalars(
                query.order_by(AuthInvitation.created_at.desc(), AuthInvitation.id)
            )
        )
        return await self.store.views(rows, caller.id, self.store.now())

    async def open_for_apartment(
        self, caller: CurrentUserDTO, apartment_id: uuid.UUID
    ) -> list[InvitationView]:
        """Not yet accepted invitations of one apartment that the caller may see (residents)."""
        query = select(AuthInvitation).where(
            AuthInvitation.apartment_id == apartment_id,
            AuthInvitation.building_id == caller.building_id,
            AuthInvitation.accepted_at.is_(None),
        )
        if caller.building_role != BuildingRole.CHAIRMAN:
            query = query.where(AuthInvitation.kind == InvitationKind.TENANT)
        rows = list(
            await self.session.scalars(
                query.order_by(AuthInvitation.created_at.desc(), AuthInvitation.id)
            )
        )
        return await self.store.views(rows, caller.id, self.store.now())

    async def invite_first_chairman(
        self, building_id: uuid.UUID, email: str
    ) -> tuple[uuid.UUID, AuthMail]:
        """A STAFF invitation with CHAIRMAN on behalf of the system; replaces an open one."""
        now = self.store.now()
        await self.session.execute(
            delete(AuthInvitation)
            .where(
                AuthInvitation.kind == InvitationKind.STAFF,
                AuthInvitation.email == email,
                AuthInvitation.building_role == StaffRole.CHAIRMAN,
                AuthInvitation.accepted_at.is_(None),
            )
            .execution_options(synchronize_session=False)
        )
        invitation = AuthInvitation(
            building_id=building_id,
            kind=InvitationKind.STAFF,
            email=email,
            building_role=StaffRole.CHAIRMAN,
            invited_by_user_id=None,
            created_at=now,
            last_sent_at=now,
            expires_at=now + INVITATION_TTL,
        )
        self.session.add(invitation)
        await self.session.flush()
        token = await self.store.new_link(invitation, now)
        return invitation.id, await self.store.mail(invitation, None, token)

    async def invited_emails_by_membership(
        self, caller_id: uuid.UUID, membership_ids: Iterable[uuid.UUID]
    ) -> dict[uuid.UUID, str]:
        """For each membership an invitation of the caller created or reopened: its e-mail."""
        ids = list(membership_ids)
        if not ids:
            return {}
        rows = await self.session.execute(
            select(AuthInvitation.membership_id, AuthInvitation.email)
            .where(
                AuthInvitation.membership_id.in_(ids),
                AuthInvitation.invited_by_user_id == caller_id,
            )
            .order_by(AuthInvitation.accepted_at)  # the newest wins below
        )
        return {membership_id: email for membership_id, email in rows.all() if membership_id}

    async def invited_emails_by_staff(
        self, caller_id: uuid.UUID, roles: dict[uuid.UUID, BuildingRole]
    ) -> dict[uuid.UUID, str]:
        """For each person: the e-mail of the newest applied STAFF invitation the caller typed for
        the person's current role."""
        if not roles:
            return {}
        rows = await self.session.execute(
            select(
                AuthInvitation.accepted_user_id,
                AuthInvitation.building_role,
                AuthInvitation.email,
            )
            .where(
                AuthInvitation.kind == InvitationKind.STAFF,
                AuthInvitation.applied.is_(True),
                AuthInvitation.accepted_user_id.in_(list(roles)),
                AuthInvitation.invited_by_user_id == caller_id,
            )
            .order_by(AuthInvitation.accepted_at)
        )
        found: dict[uuid.UUID, str] = {}
        for user_id, role, email in rows.all():
            if user_id is not None and roles.get(user_id) == role:
                found[user_id] = email
        return found

    async def drop_for_closed_account(self, user_id: uuid.UUID, building_id: uuid.UUID) -> None:
        """Before an account is closed: delete the invitations to its e-mail (open ones, and the
        accepted ones, which still hold the address). The caller holds the people lock."""
        emails = set(
            await self.session.scalars(
                select(AuthInvitation.email).where(
                    AuthInvitation.building_id == building_id,
                    AuthInvitation.accepted_at.is_(None),
                )
            )
        )
        owners = await self.people.active_users_by_emails(emails)
        own = [email for email, owner in owners.items() if owner == user_id]
        conditions = [AuthInvitation.accepted_user_id == user_id]
        if own:
            conditions.append(
                and_(AuthInvitation.email.in_(own), AuthInvitation.accepted_at.is_(None))
            )
        for condition in conditions:
            await self.session.execute(
                delete(AuthInvitation).where(condition).execution_options(synchronize_session=False)
            )

    async def drop_owner_invitations(
        self, user_id: uuid.UUID, apartment_id: uuid.UUID, building_id: uuid.UUID
    ) -> None:
        """Epic E16: when a person's owner access to an object ends, the open OWNER invitations
        to their e-mail for that object go too, so an old link cannot reopen it. The caller holds
        the people lock."""
        open_rows = list(
            await self.session.execute(
                select(AuthInvitation.id, AuthInvitation.email).where(
                    AuthInvitation.building_id == building_id,
                    AuthInvitation.apartment_id == apartment_id,
                    AuthInvitation.kind == InvitationKind.OWNER,
                    AuthInvitation.accepted_at.is_(None),
                )
            )
        )
        if not open_rows:
            return
        owners = await self.people.active_users_by_emails({email for _, email in open_rows})
        own = [invitation_id for invitation_id, email in open_rows if owners.get(email) == user_id]
        if own:
            await self.session.execute(
                delete(AuthInvitation)
                .where(AuthInvitation.id.in_(own))
                .execution_options(synchronize_session=False)
            )

    @staticmethod
    def _accepted() -> DomainError:
        return conflict(
            "INVITATION_ACCEPTED",
            "The invitation was accepted; to take access away, end the membership.",
        )

    @staticmethod
    def _owned_apartments(caller: CurrentUserDTO) -> list[uuid.UUID]:
        return [m.apartment_id for m in caller.memberships if m.relation_type == RelationType.OWNER]

    async def _visible_for_update(
        self, caller: CurrentUserDTO, invitation_id: uuid.UUID
    ) -> AuthInvitation:
        """The chairman reaches every invitation of the building; an owner the TENANT ones of
        their apartments; otherwise it does not exist (404)."""
        invitation = await self.store.invitation_for_update(invitation_id)
        if invitation is None or invitation.building_id != caller.building_id:
            raise invitation_not_found()
        if caller.building_role == BuildingRole.CHAIRMAN:
            return invitation
        if (
            invitation.kind == InvitationKind.TENANT
            and invitation.apartment_id in self._owned_apartments(caller)
        ):
            return invitation
        raise invitation_not_found()

    async def _check_limit(self, inviter_id: uuid.UUID, now: datetime) -> None:
        """At most 10 invitations and resends per inviter per hour (429, not silent)."""
        subject = self.store.hash(user_subject(inviter_id))
        recent = list(
            await self.session.scalars(
                select(AuthAttempt.attempted_at)
                .where(
                    AuthAttempt.kind == AttemptKind.INVITATION,
                    AuthAttempt.subject_hash == subject,
                    AuthAttempt.attempted_at > now - HOUR,
                )
                .order_by(AuthAttempt.attempted_at)
            )
        )
        if len(recent) >= INVITATIONS_PER_INVITER_PER_HOUR:
            raise rate_limited(max(int((recent[0] + HOUR - now).total_seconds()), 1))

    def _record_send(self, inviter_id: uuid.UUID, now: datetime) -> None:
        self.session.add(
            AuthAttempt(
                kind=AttemptKind.INVITATION,
                subject_hash=self.store.hash(user_subject(inviter_id)),
                succeeded=True,
                attempted_at=now,
            )
        )
