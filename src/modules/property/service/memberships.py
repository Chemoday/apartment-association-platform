"""Changes to people for module auth (docs/ARCHITECTURE.md 4.2): users, memberships, building
roles and closing accounts, all under the building's people lock."""

import uuid
from collections.abc import Iterable
from datetime import UTC, datetime

from sqlalchemy import func, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.exceptions import DomainError
from src.core.validation import canonical_email
from src.modules.property.models import Apartment, ApartmentMembership, User
from src.modules.property.schemas import (
    BuildingRole,
    DisplayMode,
    Locale,
    ObjectKind,
    RelationType,
    UserRefDTO,
)
from src.modules.property.service.common import ACTIVE_MEMBERSHIP

# The name of a closed account (its personal data is removed, docs/API.md 7).
FORMER_RESIDENT_NAME = "Former resident"


class LastChairmanError(DomainError):
    """The change would leave the building without an active chairman."""

    def __init__(self) -> None:
        super().__init__(
            status_code=409,
            error_code="LAST_CHAIRMAN",
            message="The building needs an active chairman; make someone else chairman first.",
        )


class MembershipService:
    """Users, memberships and roles; every change takes the people lock first."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def user_ref(self, user_id: uuid.UUID) -> UserRefDTO | None:
        """An active user, or None (closed or unknown)."""
        row = (
            await self.session.execute(
                select(User.id, User.building_id, User.building_role, User.locale).where(
                    User.id == user_id, User.is_active.is_(True)
                )
            )
        ).first()
        if row is None:
            return None
        return UserRefDTO(
            user_id=row.id,
            building_id=row.building_id,
            building_role=row.building_role,
            locale=row.locale,
        )

    async def active_users_by_emails(self, emails: Iterable[str]) -> dict[str, uuid.UUID]:
        """Which of these canonical e-mails belong to active users (the addresses come from the
        caller; none leaves this module)."""
        wanted = {canonical_email(email) for email in emails}
        if not wanted:
            return {}
        rows = await self.session.execute(
            select(User.email, User.id).where(User.email.in_(wanted), User.is_active.is_(True))
        )
        return {email: user_id for email, user_id in rows.all() if email}

    async def create_user(
        self,
        building_id: uuid.UUID,
        *,
        email: str,
        full_name: str,
        phone: str | None,
        locale: Locale | None,
        building_role: BuildingRole,
    ) -> uuid.UUID:
        """A new account (registration after an invitation); returns its id."""
        user = User(
            building_id=building_id,
            email=canonical_email(email),
            full_name=full_name,
            phone=phone,
            locale=locale,
            building_role=building_role,
        )
        self.session.add(user)
        await self.session.flush()
        return user.id

    async def open_membership(
        self,
        user_id: uuid.UUID,
        apartment_id: uuid.UUID,
        relation_type: RelationType,
        privacy_display_mode: DisplayMode,
    ) -> uuid.UUID | None:
        """Create the membership, or reopen an ended one (a new start, the given relation and
        mode). Returns its id, or None without any change when an active one already exists.

        A RESIDENT (a family member) lives in an apartment: another kind refuses it (ValueError;
        nothing invites a RESIDENT today, so this only guards the rule)."""
        if relation_type == RelationType.RESIDENT:
            kind = await self.session.scalar(
                select(Apartment.kind).where(Apartment.id == apartment_id)
            )
            if kind is not None and kind != ObjectKind.APARTMENT:
                raise ValueError(f"a RESIDENT membership needs an apartment, not a {kind}")
        await self._lock_person(user_id)
        existing = await self.session.scalar(
            select(ApartmentMembership)
            .where(
                ApartmentMembership.user_id == user_id,
                ApartmentMembership.apartment_id == apartment_id,
            )
            .with_for_update()
        )
        if existing is not None and existing.ended_at is None:
            return None
        now = datetime.now(UTC)
        values = {
            "relation_type": relation_type,
            "privacy_display_mode": privacy_display_mode,
            "can_vote": relation_type == RelationType.OWNER,
            "can_submit_readings": True,
            "can_view_bills": True,
            "started_at": now,
            "ended_at": None,
        }
        if existing is not None:
            for key, value in values.items():
                setattr(existing, key, value)
            await self.session.flush()
            return existing.id
        membership_id = await self.session.scalar(
            pg_insert(ApartmentMembership)
            .values(id=uuid.uuid4(), user_id=user_id, apartment_id=apartment_id, **values)
            .on_conflict_do_nothing(index_elements=["apartment_id", "user_id"])
            .returning(ApartmentMembership.id)
        )
        return membership_id  # None: created meanwhile by a concurrent request

    async def lock_people(self, building_id: uuid.UUID) -> None:
        """The building's people lock, held until the transaction ends (re-entrant). Every change
        of people takes it first, and module auth takes it before it locks invitation rows, so
        all paths lock in one order: this lock, an apartment, an invitation, then its tokens and
        other single rows."""
        await self.session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
            {"key": f"property:people:{building_id}"},
        )

    async def raise_to_owner(self, membership_id: uuid.UUID) -> bool:
        """Turn an active TENANT or RESIDENT membership into OWNER (a tenant who bought the flat);
        the privacy mode stays. Returns whether anything changed."""
        user_id = await self.session.scalar(
            select(ApartmentMembership.user_id).where(ApartmentMembership.id == membership_id)
        )
        if user_id is None:
            return False
        await self._lock_person(user_id)
        membership = await self.session.get(
            ApartmentMembership, membership_id, with_for_update=True, populate_existing=True
        )
        if (
            membership is None
            or membership.ended_at is not None
            or membership.relation_type == RelationType.OWNER
        ):
            return False
        membership.relation_type = RelationType.OWNER
        membership.can_vote = True
        await self.session.flush()
        return True

    async def end_membership(self, membership_id: uuid.UUID) -> bool:
        """End a membership; returns whether the user still has an active membership or a
        staff role (if not, module auth closes the account)."""
        user_id = await self.session.scalar(
            select(ApartmentMembership.user_id).where(ApartmentMembership.id == membership_id)
        )
        if user_id is None:
            return False
        await self._lock_person(user_id)
        membership = await self.session.get(
            ApartmentMembership, membership_id, with_for_update=True, populate_existing=True
        )
        if membership is None:
            return False
        if membership.ended_at is None:
            membership.ended_at = datetime.now(UTC)
            await self.session.flush()
        role = await self.session.scalar(
            select(User.building_role).where(User.id == membership.user_id)
        )
        others = await self.session.scalar(
            select(func.count(ApartmentMembership.id)).where(
                ApartmentMembership.user_id == membership.user_id, ACTIVE_MEMBERSHIP
            )
        )
        return bool(others) or (role is not None and role != BuildingRole.USER)

    async def set_building_role(self, user_id: uuid.UUID, role: BuildingRole) -> None:
        """Change a building role; never leaves the building without an active chairman."""
        user = await self._lock_person(user_id)
        if user is None or not user.is_active:
            return
        if user.building_role == BuildingRole.CHAIRMAN and role != BuildingRole.CHAIRMAN:
            await self._ensure_another_chairman(user)
        user.building_role = role
        await self.session.flush()

    async def close_account(self, user_id: uuid.UUID) -> bool:
        """End all memberships, deactivate the account and remove its personal data (GDPR).

        Readings keep their apartment and forum posts keep a masked badge. Module auth deletes the
        identities (passwords) in the same transaction. Returns False when the account was already
        closed or is unknown. Refuses the last active chairman (LAST_CHAIRMAN).
        """
        user = await self._lock_person(user_id)
        if user is None or not user.is_active:
            return False
        if user.building_role == BuildingRole.CHAIRMAN:
            await self._ensure_another_chairman(user)
        now = datetime.now(UTC)
        await self.session.execute(
            update(ApartmentMembership)
            .where(ApartmentMembership.user_id == user_id, ACTIVE_MEMBERSHIP)
            .values(ended_at=now)
            .execution_options(synchronize_session=False)
        )
        user.is_active = False
        user.email = None
        user.phone = None
        user.full_name = FORMER_RESIDENT_NAME
        await self.session.flush()
        return True

    async def set_on_paper(
        self, building_id: uuid.UUID, apartment_id: uuid.UUID, on_paper: bool
    ) -> bool:
        """The chairman's paper mark; False when the apartment is not in that building."""
        result = await self.session.execute(
            update(Apartment)
            .where(Apartment.id == apartment_id, Apartment.building_id == building_id)
            .values(on_paper=on_paper)
            .execution_options(synchronize_session=False)
        )
        return bool(result.rowcount)

    async def _lock_person(self, user_id: uuid.UUID) -> User | None:
        """Serialise every change of people in one building, then lock the person's row.

        The order is always the same (the building's lock, then the user's row), so two step-downs
        of two chairmen, or ending a membership while another one opens, never deadlock, and the
        count of a person's memberships or of the chairmen cannot change underneath a decision.
        """
        building_id = await self.session.scalar(select(User.building_id).where(User.id == user_id))
        if building_id is None:
            return None
        await self.lock_people(building_id)
        return await self.session.get(User, user_id, with_for_update=True, populate_existing=True)

    async def _ensure_another_chairman(self, user: User) -> None:
        # Called under _lock_person, so the building's people do not change meanwhile; the rows
        # are locked as well for anything that changes a role without it.
        chairmen = list(
            await self.session.scalars(
                select(User.id)
                .where(
                    User.building_id == user.building_id,
                    User.building_role == BuildingRole.CHAIRMAN,
                    User.is_active.is_(True),
                )
                .order_by(User.id)
                .with_for_update()
            )
        )
        if not any(chairman != user.id for chairman in chairmen):
            raise LastChairmanError()
