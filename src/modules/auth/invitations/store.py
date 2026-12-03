"""Shared internals of the invitation services (private to module auth), the clock the
tests set, and the retention of old invitations."""

import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import delete, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.config import Settings
from src.modules.auth.errors import conflict
from src.modules.auth.mail import AuthMail, invitation_target
from src.modules.auth.models import AuthInvitation, AuthToken
from src.modules.auth.policies import (
    INVITATION_MAX_FAILED_SENDS,
    INVITATION_RETENTION,
    INVITATION_TTL,
    invitation_languages,
    invitation_status,
    keyed_hash,
    mask_email,
    sign_in_link,
)
from src.modules.auth.schemas import (
    InvitationDelivery,
    InvitationKind,
    InvitationStatus,
    InvitationView,
    StaffRole,
    TokenPurpose,
)
from src.modules.property.schemas import CurrentUserDTO, Locale, ObjectRef
from src.modules.property.service import BuildingService, PeopleService

TOKEN_BYTES = 32


def _now() -> datetime:
    return datetime.now(UTC)


def delivery_of(send_due_at: datetime | None, send_failures: int) -> InvitationDelivery:
    """QUEUED while due, FAILED when the queue gave up, else SENT."""
    if send_due_at is not None:
        return InvitationDelivery.QUEUED
    if send_failures >= INVITATION_MAX_FAILED_SENDS:
        return InvitationDelivery.FAILED
    return InvitationDelivery.SENT


@dataclass(frozen=True)
class _Applies:
    """Answers "does this invitation still apply?" with one query per apartment or building."""

    people: PeopleService
    buildings: BuildingService

    async def __call__(self, invitation: AuthInvitation, cache: dict[object, bool]) -> bool:
        if invitation.invited_by_user_id is None:
            return True  # sent by the system (the first chairman): no chairman needed
        if invitation.kind == InvitationKind.TENANT:
            assert invitation.apartment_id is not None
            key: object = ("owner", invitation.apartment_id)
            if key not in cache:
                cache[key] = await self.people.has_active_owner(invitation.apartment_id)
            return cache[key]
        if invitation.apartment_id is not None:
            apartment_key = ("apartment", invitation.apartment_id)
            if apartment_key not in cache:
                ref = await self.buildings.apartment_ref(invitation.apartment_id)
                cache[apartment_key] = ref is not None
            if not cache[apartment_key]:
                return False
        key = ("chairman", invitation.building_id)
        if key not in cache:
            cache[key] = await self.people.active_chairman_count(invitation.building_id) > 0
        return cache[key]


class InvitationStore:
    """What every invitation path shares: opening, links, mails, views, locks."""

    def __init__(self, session: AsyncSession, settings: Settings) -> None:
        self.session = session
        self.settings = settings
        self.buildings = BuildingService(session)
        self.people = PeopleService(session)
        self.applies = _Applies(self.people, self.buildings)

    def now(self) -> datetime:
        """The clock of the invitation services (tests set `_now` of this file)."""
        return _now()

    def hash(self, value: str) -> str:
        return keyed_hash(self.settings.AUTH_HASH_SECRET.get_secret_value(), value)

    async def open(
        self,
        caller: CurrentUserDTO,
        *,
        kind: InvitationKind,
        email: str,
        apartment_id: uuid.UUID | None,
        building_role: StaffRole | None,
        locale: Locale | None,
        now: datetime,
    ) -> AuthInvitation:
        """A new invitation with its e-mail queued, under the people lock the caller holds; an
        expired or no longer valid one of the same target is replaced."""
        if apartment_id is not None:
            await self.buildings.lock_apartment(apartment_id)
        # One request per target at a time (a double click, two chairmen), so the second one
        # finds the first instead of failing on the unique index.
        target = f"{kind}|{email}|{apartment_id}|{building_role}"
        await self.session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
            {"key": f"auth:invite:{self.hash(target)}"},
        )
        # The unique index is installation-wide (one building per installation today, BACKLOG
        # B-1); the lookup stays in the caller's building.
        existing = await self.session.scalar(
            select(AuthInvitation)
            .where(
                AuthInvitation.building_id == caller.building_id,
                AuthInvitation.kind == kind,
                AuthInvitation.email == email,
                AuthInvitation.apartment_id.is_(None)
                if apartment_id is None
                else AuthInvitation.apartment_id == apartment_id,
                AuthInvitation.building_role.is_(None)
                if building_role is None
                else AuthInvitation.building_role == building_role,
                AuthInvitation.accepted_at.is_(None),
            )
            .with_for_update()
        )
        if existing is not None:
            if await self.status(existing, now, {}) == InvitationStatus.PENDING:
                raise conflict(
                    "INVITATION_ALREADY_PENDING",
                    "This person is already invited; resend the invitation instead.",
                )
            await self.session.delete(existing)  # expired or no longer valid: replaced
            await self.session.flush()
        if kind == InvitationKind.TENANT:
            assert apartment_id is not None
            await self.check_tenant_limit(apartment_id, now)
        invitation = AuthInvitation(
            building_id=caller.building_id,
            kind=kind,
            email=email,
            apartment_id=apartment_id,
            building_role=building_role,
            invited_by_user_id=caller.id,
            created_at=now,
            last_sent_at=now,
            expires_at=now + INVITATION_TTL,
            locale=locale,
            send_due_at=now,
            send_attempts=0,
        )
        self.session.add(invitation)
        await self.session.flush()
        return invitation

    @staticmethod
    def queue(invitation: AuthInvitation, now: datetime) -> None:
        """Put the invitation's e-mail into the queue, due now; it is pending for 7 days from
        now, and again from the moment the e-mail goes out."""
        invitation.expires_at = now + INVITATION_TTL
        invitation.send_due_at = now
        invitation.send_attempts = 0
        invitation.send_failures = 0

    async def invitation_for_update(self, invitation_id: uuid.UUID | None) -> AuthInvitation | None:
        # A path that later changes people must hold MembershipService.lock_people already, or
        # it can deadlock with one that took the people lock first.
        if invitation_id is None:
            return None
        return await self.session.scalar(
            select(AuthInvitation).where(AuthInvitation.id == invitation_id).with_for_update()
        )

    async def check_tenant_limit(self, apartment_id: uuid.UUID, now: datetime) -> None:
        """Active tenants plus pending tenant invitations, under the apartment's lock."""
        pending = await self.session.scalar(
            select(func.count(AuthInvitation.id)).where(
                AuthInvitation.kind == InvitationKind.TENANT,
                AuthInvitation.apartment_id == apartment_id,
                AuthInvitation.accepted_at.is_(None),
                AuthInvitation.expires_at > now,
            )
        )
        tenants = await self.people.active_tenant_count(apartment_id)
        if tenants + int(pending or 0) >= self.settings.MAX_TENANTS_PER_APARTMENT:
            raise conflict(
                "TENANT_LIMIT_REACHED",
                "The apartment has the most tenants allowed, pending invitations included.",
            )

    async def new_link(
        self, invitation: AuthInvitation, now: datetime, expires_at: datetime | None = None
    ) -> str:
        """A new invitation link that lives as long as the invitation (or until `expires_at`, the
        expiry the queue sets once the e-mail went out); every older link of the invitation (and a
        registration form in progress) stops working."""
        await self.drop_links(invitation.id)
        token = secrets.token_urlsafe(TOKEN_BYTES)
        self.session.add(
            AuthToken(
                purpose=TokenPurpose.INVITATION,
                token_hash=self.hash(token),
                invitation_id=invitation.id,
                created_at=now,
                expires_at=expires_at or invitation.expires_at,
            )
        )
        await self.session.flush()
        return token

    async def drop_links(self, invitation_id: uuid.UUID) -> None:
        await self.session.execute(
            delete(AuthToken)
            .where(AuthToken.invitation_id == invitation_id)
            .execution_options(synchronize_session=False)
        )

    async def status(
        self, invitation: AuthInvitation, now: datetime, cache: dict[object, bool]
    ) -> InvitationStatus:
        return invitation_status(
            accepted=invitation.accepted_at is not None,
            applies=invitation.accepted_at is not None or await self.applies(invitation, cache),
            expires_at=invitation.expires_at,
            now=now,
        )

    async def apartment_of(self, invitation: AuthInvitation) -> ObjectRef | None:
        if invitation.apartment_id is None:
            return None
        ref = await self.buildings.apartment_ref(invitation.apartment_id)
        return ObjectRef(ref.kind, ref.number) if ref else None

    async def views(
        self, rows: list[AuthInvitation], caller_id: uuid.UUID, now: datetime
    ) -> list[InvitationView]:
        cache: dict[object, bool] = {}
        places: dict[uuid.UUID, ObjectRef | None] = {}
        views = []
        for invitation in rows:
            if invitation.apartment_id is not None and invitation.apartment_id not in places:
                places[invitation.apartment_id] = await self.apartment_of(invitation)
            place = places.get(invitation.apartment_id) if invitation.apartment_id else None
            mine = invitation.invited_by_user_id == caller_id
            views.append(
                InvitationView(
                    invitation_id=invitation.id,
                    kind=invitation.kind,
                    email=invitation.email if mine else mask_email(invitation.email),
                    apartment_id=invitation.apartment_id,
                    apartment_number=place.number if place else None,
                    apartment_kind=place.kind if place else None,
                    building_role=invitation.building_role,
                    status=await self.status(invitation, now, cache),
                    mine=mine,
                    locale=invitation.locale,
                    delivery=delivery_of(invitation.send_due_at, invitation.send_failures),
                    created_at=invitation.created_at,
                    expires_at=invitation.expires_at,
                )
            )
        return views

    async def mail(
        self, invitation: AuthInvitation, place: ObjectRef | None, token: str
    ) -> AuthMail:
        """The invitation e-mail, first in the language of the account if the e-mail has one (only
        the mailbox owner sees which), else the invitation's language, else the instance default;
        then again in the platform's other languages (docs/API.md section 7)."""
        account = await self.people.find_active_user_by_email(invitation.email)
        locale = (
            (account.locale if account else None)
            or invitation.locale
            or self.settings.DEFAULT_LOCALE
        )
        texts = {
            language: {
                "target": invitation_target(
                    language, invitation.kind, place, invitation.building_role
                )
            }
            for language in invitation_languages(locale)
        }
        return AuthMail(
            email=invitation.email,
            kind="invitation",
            link=sign_in_link(self.settings.PUBLIC_BASE_URL, token),
            texts=texts,
        )


async def delete_old_invitations(session: AsyncSession, now: datetime) -> int:
    """For the clean-up loop (docs/SCHEMA.md 7, retention). Kept while they explain something:
    - an open invitation: until 30 days after it expired;
    - an accepted one that created or reopened a membership: until 30 days after that ended;
    - an applied STAFF invitation: while its person is active and holds that role;
    - any other accepted one: 30 days after acceptance.
    """
    cutoff = now - INVITATION_RETENTION
    people = PeopleService(session)
    doomed: list[uuid.UUID] = list(
        await session.scalars(
            select(AuthInvitation.id).where(
                AuthInvitation.accepted_at.is_(None), AuthInvitation.expires_at < cutoff
            )
        )
    )
    accepted = (
        await session.execute(
            select(
                AuthInvitation.id,
                AuthInvitation.kind,
                AuthInvitation.applied,
                AuthInvitation.membership_id,
                AuthInvitation.accepted_user_id,
                AuthInvitation.building_role,
                AuthInvitation.accepted_at,
            ).where(AuthInvitation.accepted_at.is_not(None))
        )
    ).all()
    ended = await people.membership_end_times(
        row.membership_id for row in accepted if row.membership_id is not None
    )
    staff = [
        row
        for row in accepted
        if row.membership_id is None and row.kind == InvitationKind.STAFF and row.applied
    ]
    staff_ids = {row.id for row in staff}
    roles = await people.building_roles(
        row.accepted_user_id for row in staff if row.accepted_user_id is not None
    )
    for row in accepted:
        if row.membership_id is not None:
            end = ended.get(row.membership_id)
            if end is not None and end < cutoff:
                doomed.append(row.id)
        elif row.id in staff_ids:
            if row.accepted_user_id is None or roles.get(row.accepted_user_id) != row.building_role:
                doomed.append(row.id)
        elif row.accepted_at is not None and row.accepted_at < cutoff:
            doomed.append(row.id)
    if not doomed:
        return 0
    result = await session.execute(
        delete(AuthInvitation)
        .where(AuthInvitation.id.in_(doomed))
        .execution_options(synchronize_session=False)
    )
    return result.rowcount or 0


def offered_locales(settings: Settings) -> frozenset[str]:
    """The languages a first invitation may be written in: the default and en."""
    return frozenset({settings.DEFAULT_LOCALE, Locale.EN.value})
