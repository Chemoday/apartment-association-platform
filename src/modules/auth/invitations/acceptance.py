"""Opening an invitation link, registering and accepting (docs/API.md section 7)."""

import secrets
import uuid
from datetime import datetime

from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.config import Settings
from src.core.event_bus import EventOutbox
from src.modules.auth.access_mails import tell_other_owners
from src.modules.auth.errors import conflict, invalid_link
from src.modules.auth.events import tell_board_of_role
from src.modules.auth.invitations.store import TOKEN_BYTES, InvitationStore
from src.modules.auth.mail import AuthMail
from src.modules.auth.models import AuthInvitation, AuthToken
from src.modules.auth.policies import REGISTRATION_TTL, staff_invitation_applies
from src.modules.auth.schemas import (
    AuthMethod,
    InvitationKind,
    InvitationPreview,
    IssuedSession,
    RegistrationRequest,
    SignInResponse,
    SignInStatus,
    TokenPurpose,
)
from src.modules.auth.service import AuthService
from src.modules.property.schemas import BuildingRole, CurrentUserDTO, DisplayMode, RelationType
from src.modules.property.service import (
    BuildingService,
    MembershipService,
    PeopleService,
)

_RELATION = {InvitationKind.OWNER: RelationType.OWNER, InvitationKind.TENANT: RelationType.TENANT}


class InvitationAcceptanceService:
    """The invitee's side: the link, registration and accepting."""

    def __init__(
        self, session: AsyncSession, settings: Settings, outbox: EventOutbox | None = None
    ) -> None:
        self.session = session
        self.settings = settings
        self.outbox = outbox  # BoardRoleChanged of a staff invitation (task 017)
        self.store = InvitationStore(session, settings)
        self.buildings = BuildingService(session)
        self.memberships = MembershipService(session)
        self.people = PeopleService(session)

    async def open_link(self, token_row: AuthToken, now: datetime) -> SignInResponse | None:
        """Redeeming an invitation link: a registration form for a new person, or "sign in to
        accept" for an existing account. None when the link cannot be used."""
        invitation = await self._usable_invitation(token_row, now)
        if invitation is None:
            return None
        preview = await self._preview(invitation)
        account = await self.people.find_active_user_by_email(invitation.email)
        if account is not None:
            if account.building_id != invitation.building_id:
                return None
            # Nothing is applied and the link is not used up: the person signs in and accepts.
            return SignInResponse(status=SignInStatus.SIGN_IN_TO_ACCEPT, invitation=preview)
        await self.session.execute(
            delete(AuthToken)
            .where(
                AuthToken.invitation_id == invitation.id,
                AuthToken.purpose == TokenPurpose.REGISTRATION,
            )
            .execution_options(synchronize_session=False)
        )
        registration = secrets.token_urlsafe(TOKEN_BYTES)
        self.session.add(
            AuthToken(
                purpose=TokenPurpose.REGISTRATION,
                token_hash=self.store.hash(registration),
                invitation_id=invitation.id,
                created_at=now,
                expires_at=now + REGISTRATION_TTL,
            )
        )
        await self.session.flush()
        return SignInResponse(
            status=SignInStatus.REGISTRATION_REQUIRED,
            registration_token=registration,
            expires_in=int(REGISTRATION_TTL.total_seconds()),
            invitation=preview,
        )

    async def register(self, body: RegistrationRequest, user_agent: str | None) -> IssuedSession:
        """Create the invited person's account with its membership or role, and sign them in."""
        now = self.store.now()
        token_hash = self.store.hash(body.registration_token)
        # The people lock before any row lock (the one order of MembershipService.lock_people):
        # find the building without a lock, then lock in order.
        building_id = await self.session.scalar(
            select(AuthInvitation.building_id)
            .join(AuthToken, AuthToken.invitation_id == AuthInvitation.id)
            .where(
                AuthToken.token_hash == token_hash, AuthToken.purpose == TokenPurpose.REGISTRATION
            )
        )
        if building_id is None:
            raise invalid_link()
        await self.memberships.lock_people(building_id)
        await self.lock_invitation_of(token_hash)  # the invitation before its token rows
        token_row = await self.session.scalar(
            select(AuthToken)
            .where(
                AuthToken.token_hash == token_hash, AuthToken.purpose == TokenPurpose.REGISTRATION
            )
            .with_for_update()
        )
        if token_row is None or token_row.used_at is not None or token_row.expires_at <= now:
            raise invalid_link()
        invitation = await self.store.invitation_for_update(token_row.invitation_id)
        if (
            invitation is None
            or invitation.accepted_at is not None
            or invitation.expires_at <= now  # an expired one no longer holds a tenant's place
            or not await self.store.applies(invitation, {})
        ):
            raise invalid_link()
        # One registration per e-mail at a time, so two tabs cannot both create the account.
        await self.session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
            {"key": f"auth:register:{self.store.hash('email:' + invitation.email)}"},
        )
        if await self.people.find_active_user_by_email(invitation.email) is not None:
            raise conflict(
                "EMAIL_ALREADY_REGISTERED",
                "An account with this e-mail exists; sign in and accept the invitation.",
            )
        role = (
            BuildingRole(invitation.building_role)
            if invitation.kind == InvitationKind.STAFF and invitation.building_role
            else BuildingRole.USER
        )
        user_id = await self.memberships.create_user(
            invitation.building_id,
            email=invitation.email,
            full_name=body.full_name,
            phone=body.phone,
            locale=body.locale,
            building_role=role,
            actor=invitation.invited_by_user_id,
        )
        tell_board_of_role(
            self.outbox,
            building_id=invitation.building_id,
            user_id=user_id,
            previous_role=BuildingRole.USER,
            building_role=role,
            changed_by=invitation.invited_by_user_id,
        )
        membership_id = None
        if invitation.kind in _RELATION:
            assert invitation.apartment_id is not None
            membership_id = await self.memberships.open_membership(
                user_id,
                invitation.apartment_id,
                _RELATION[invitation.kind],
                body.privacy_display_mode,
                actor=invitation.invited_by_user_id,
            )
        self._mark_accepted(invitation, user_id, membership_id, applied=True, now=now)
        if membership_id is not None and invitation.kind == InvitationKind.OWNER:
            assert invitation.apartment_id is not None
            await tell_other_owners(
                self.session,
                building_id=invitation.building_id,
                apartment_id=invitation.apartment_id,
                new_owner=user_id,
                now=now,
            )
        await self.store.drop_links(invitation.id)
        return await AuthService(self.session, self.settings).start_session(
            user_id, AuthMethod.REGISTRATION, user_agent
        )

    async def accept(self, caller: CurrentUserDTO, token: str) -> bool:
        """An existing account accepts after signing in; True when anything changed. It never
        lowers anything: an existing membership stays, a staff role is not replaced."""
        now = self.store.now()
        # Before any invitation row: closing an account takes this lock, then deletes rows.
        await self.memberships.lock_people(caller.building_id)
        await self.lock_invitation_of(self.store.hash(token))
        token_row = await self.session.scalar(
            select(AuthToken)
            .where(
                AuthToken.token_hash == self.store.hash(token),
                AuthToken.purpose == TokenPurpose.INVITATION,
            )
            .with_for_update()
        )
        if token_row is None:
            raise invalid_link()
        invitation = await self._usable_invitation(token_row, now)
        if invitation is None or invitation.building_id != caller.building_id:
            raise invalid_link()
        account = await self.people.find_active_user_by_email(invitation.email)
        if account is None or account.user_id != caller.id:
            raise invalid_link()  # another person's invitation: no hint why
        membership_id = None
        if invitation.kind in _RELATION:
            assert invitation.apartment_id is not None
            membership_id = await self.memberships.open_membership(
                caller.id,
                invitation.apartment_id,
                _RELATION[invitation.kind],
                DisplayMode.APARTMENT_ONLY,
                actor=invitation.invited_by_user_id,
            )
            applied = membership_id is not None
            if not applied and invitation.kind == InvitationKind.OWNER:
                # Raising is not lowering: a tenant (or family member) who bought the flat.
                current = await self.people.active_membership(caller.id, invitation.apartment_id)
                if current is not None and await self.memberships.raise_to_owner(
                    current.membership_id, actor=invitation.invited_by_user_id
                ):
                    applied, membership_id = True, current.membership_id
        else:
            assert invitation.building_role is not None
            applied = staff_invitation_applies(account.building_role, invitation.building_role)
            if applied:
                previous = await self.memberships.set_building_role(
                    caller.id,
                    BuildingRole(invitation.building_role),
                    actor=invitation.invited_by_user_id,
                )
                tell_board_of_role(
                    self.outbox,
                    building_id=caller.building_id,
                    user_id=caller.id,
                    previous_role=previous,
                    building_role=BuildingRole(invitation.building_role),
                    changed_by=invitation.invited_by_user_id,
                )
        self._mark_accepted(invitation, caller.id, membership_id, applied=applied, now=now)
        if applied and membership_id is not None and invitation.kind == InvitationKind.OWNER:
            assert invitation.apartment_id is not None
            await tell_other_owners(
                self.session,
                building_id=invitation.building_id,
                apartment_id=invitation.apartment_id,
                new_owner=caller.id,
                now=now,
            )
        await self.store.drop_links(invitation.id)
        await self.session.flush()
        return applied

    async def resend_for_sign_in(self, email: str, now: datetime) -> list[AuthMail]:
        """`POST /auth/magic-link` for an e-mail without an account: each of its pending
        invitations gets a new link with the same expiry (the old links stop working). One whose
        e-mail is still queued is left to the queue, so the person never gets two links."""
        rows = list(
            await self.session.scalars(
                select(AuthInvitation)
                .where(
                    AuthInvitation.email == email,
                    AuthInvitation.accepted_at.is_(None),
                    AuthInvitation.expires_at > now,
                    AuthInvitation.send_due_at.is_(None),
                )
                .order_by(AuthInvitation.created_at)
                .with_for_update()
            )
        )
        mails = []
        cache: dict[object, bool] = {}
        for invitation in rows:
            if not await self.store.applies(invitation, cache):
                continue
            token = await self.store.new_link(invitation, now)
            place = await self.store.apartment_of(invitation)
            mails.append(await self.store.mail(invitation, place, token))
        return mails

    async def lock_invitation_of(self, token_hash: str) -> None:
        """Lock the invitation of a link before the link's own row: the order is the people lock,
        an apartment, the invitation, then its tokens (registering in one tab while the link opens
        in another must not deadlock). A token without an invitation locks nothing."""
        invitation_id = await self.session.scalar(
            select(AuthToken.invitation_id).where(AuthToken.token_hash == token_hash)
        )
        await self.store.invitation_for_update(invitation_id)

    async def _usable_invitation(
        self, token_row: AuthToken, now: datetime
    ) -> AuthInvitation | None:
        if token_row.used_at is not None or token_row.expires_at <= now:
            return None
        invitation = await self.store.invitation_for_update(token_row.invitation_id)
        if (
            invitation is None
            or invitation.accepted_at is not None
            or invitation.expires_at <= now
            or not await self.store.applies(invitation, {})
        ):
            return None
        return invitation

    @staticmethod
    def _mark_accepted(
        invitation: AuthInvitation,
        user_id: uuid.UUID,
        membership_id: uuid.UUID | None,
        *,
        applied: bool,
        now: datetime,
    ) -> None:
        invitation.accepted_at = now
        invitation.accepted_user_id = user_id
        invitation.membership_id = membership_id
        invitation.applied = applied
        invitation.send_due_at = None  # nothing more to send

    async def _preview(self, invitation: AuthInvitation) -> InvitationPreview:
        place = await self.store.apartment_of(invitation)
        return InvitationPreview(
            kind=invitation.kind,
            apartment_number=place.number if place else None,
            apartment_kind=place.kind if place else None,
            building_role=invitation.building_role,
            country_code=await self.buildings.building_country(invitation.building_id),
        )
