"""Changes to people for module auth (docs/ARCHITECTURE.md 4.2): users, memberships, building
roles and closing accounts; every change of a membership or a role takes the building's people
lock first, and writes one row of the membership log in the same transaction (epic E16,
docs/ARCHITECTURE.md 4.11). `actor` is who acted (None: the system)."""

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.exceptions import DomainError
from src.core.validation import canonical_email
from src.modules.property.models import (
    Apartment,
    ApartmentMembership,
    MembershipEndRequest,
    MembershipLogEntry,
    User,
)
from src.modules.property.schemas import (
    BuildingRole,
    DisplayMode,
    EndReason,
    EndRequestStatus,
    Locale,
    MembershipAction,
    ObjectKind,
    RelationType,
)
from src.modules.property.service.common import ACTIVE_MEMBERSHIP

# The name of a closed account (its personal data is removed, docs/API.md 7).
FORMER_RESIDENT_NAME = "Former resident"
# last_active_at is written at most once per this interval (epic E16: only absence matters).
LAST_ACTIVE_RESOLUTION = timedelta(days=1)


class LastChairmanError(DomainError):
    """The change would leave the building without an active chairman."""

    def __init__(self) -> None:
        super().__init__(
            status_code=409,
            error_code="LAST_CHAIRMAN",
            message="The building needs an active chairman; make someone else chairman first.",
        )


class MembershipService:
    """Creating users, opening and ending memberships, roles, closing accounts, the people lock."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def create_user(
        self,
        building_id: uuid.UUID,
        *,
        email: str,
        full_name: str,
        phone: str | None,
        locale: Locale | None,
        building_role: BuildingRole,
        actor: uuid.UUID | None,
    ) -> uuid.UUID:
        """A new account (registration after an invitation); returns its id. A staff role given
        at creation is logged as a role change (an appointment shows in the log)."""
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
        if building_role != BuildingRole.USER:
            await self._log_role(user, actor)
        return user.id

    async def open_membership(
        self,
        user_id: uuid.UUID,
        apartment_id: uuid.UUID,
        relation_type: RelationType,
        privacy_display_mode: DisplayMode,
        *,
        actor: uuid.UUID | None,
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
        user = await self._lock_person(user_id)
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
            membership_id: uuid.UUID | None = existing.id
            action = MembershipAction.REOPENED
        else:
            membership_id = await self.session.scalar(
                pg_insert(ApartmentMembership)
                .values(id=uuid.uuid4(), user_id=user_id, apartment_id=apartment_id, **values)
                .on_conflict_do_nothing(index_elements=["apartment_id", "user_id"])
                .returning(ApartmentMembership.id)
            )
            action = MembershipAction.OPENED
        if membership_id is not None and user is not None:  # None: created meanwhile elsewhere
            if user.close_due_at is not None:
                user.close_due_at = None  # a new membership cancels a pending erasure
            await self.log_change(
                user.building_id,
                user_id,
                action,
                apartment_id=apartment_id,
                membership_id=membership_id,
                relation_type=relation_type,
                actor=actor,
                now=now,
            )
        return membership_id

    async def lock_people(self, building_id: uuid.UUID) -> None:
        """The building's people lock, held until the transaction ends (re-entrant). Every change
        of people takes it first, and module auth takes it before it locks invitation rows, so
        all paths lock in one order: this lock, an apartment, an invitation, then its tokens and
        other single rows."""
        await self.session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
            {"key": f"property:people:{building_id}"},
        )

    async def raise_to_owner(self, membership_id: uuid.UUID, *, actor: uuid.UUID | None) -> bool:
        """Turn an active TENANT or RESIDENT membership into OWNER (a tenant who bought the flat);
        the privacy mode stays. Returns whether anything changed."""
        user_id = await self.session.scalar(
            select(ApartmentMembership.user_id).where(ApartmentMembership.id == membership_id)
        )
        if user_id is None:
            return False
        user = await self._lock_person(user_id)
        membership = await self.session.get(
            ApartmentMembership, membership_id, with_for_update=True, populate_existing=True
        )
        if (
            user is None
            or membership is None
            or membership.ended_at is not None
            or membership.relation_type == RelationType.OWNER
        ):
            return False
        membership.relation_type = RelationType.OWNER
        membership.can_vote = True
        await self.session.flush()
        await self.log_change(
            user.building_id,
            user_id,
            MembershipAction.RAISED,
            apartment_id=membership.apartment_id,
            membership_id=membership_id,
            relation_type=RelationType.OWNER,
            actor=actor,
        )
        return True

    async def end_membership(
        self,
        membership_id: uuid.UUID,
        *,
        actor: uuid.UUID | None,
        reason: EndReason = EndReason.OTHER,
        action: MembershipAction = MembershipAction.ENDED,
        end_request_id: uuid.UUID | None = None,
        actor_is_party: bool = False,
    ) -> bool:
        """End a membership; returns whether the user still has an active membership or a
        staff role (if not, module auth closes the account). Writes `action` (ENDED, or
        END_CONFIRMED for a confirmed request) and supersedes any other pending request of the
        membership (epic E16: no request outlives the period it was made for)."""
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
            now = datetime.now(UTC)
            membership.ended_at = now
            await self.session.flush()
            await self._supersede_requests(membership_id, except_id=end_request_id, now=now)
            building_id = await self.session.scalar(
                select(User.building_id).where(User.id == membership.user_id)
            )
            assert building_id is not None
            await self.log_change(
                building_id,
                membership.user_id,
                action,
                apartment_id=membership.apartment_id,
                membership_id=membership_id,
                relation_type=membership.relation_type,
                actor=actor,
                actor_is_party=actor_is_party,
                reason=reason,
                end_request_id=end_request_id,
                now=now,
            )
        role = await self.session.scalar(
            select(User.building_role).where(User.id == membership.user_id)
        )
        others = await self.session.scalar(
            select(func.count(ApartmentMembership.id)).where(
                ApartmentMembership.user_id == membership.user_id, ACTIVE_MEMBERSHIP
            )
        )
        return bool(others) or (role is not None and role != BuildingRole.USER)

    async def set_building_role(
        self, user_id: uuid.UUID, role: BuildingRole, *, actor: uuid.UUID | None
    ) -> BuildingRole | None:
        """Change a building role; never leaves the building without an active chairman. Returns
        the role it had, or None when nothing changed."""
        user = await self._lock_person(user_id)
        if user is None or not user.is_active:
            return None
        if user.building_role == BuildingRole.CHAIRMAN and role != BuildingRole.CHAIRMAN:
            await self._ensure_another_chairman(user)
        if user.building_role == role:
            return None
        before = user.building_role
        user.building_role = role
        if role == BuildingRole.USER:
            user.last_active_at = None  # only staff activity is kept (epic E16)
        else:
            user.close_due_at = None  # a staff account is never erased for being empty
        await self.session.flush()
        await self._log_role(user, actor)
        return before

    async def close_account(self, user_id: uuid.UUID, *, actor: uuid.UUID | None) -> bool:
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
        active = list(
            await self.session.execute(
                select(
                    ApartmentMembership.id,
                    ApartmentMembership.apartment_id,
                    ApartmentMembership.relation_type,
                ).where(ApartmentMembership.user_id == user_id, ACTIVE_MEMBERSHIP)
            )
        )
        await self.session.execute(
            update(ApartmentMembership)
            .where(ApartmentMembership.user_id == user_id, ACTIVE_MEMBERSHIP)
            .values(ended_at=now)
            .execution_options(synchronize_session=False)
        )
        for membership_id, apartment_id, relation_type in active:
            await self._supersede_requests(membership_id, except_id=None, now=now)
            await self.log_change(
                user.building_id,
                user_id,
                MembershipAction.ACCOUNT_CLOSED,
                apartment_id=apartment_id,
                membership_id=membership_id,
                relation_type=relation_type,
                actor=actor,
                now=now,
            )
        user.is_active = False
        user.email = None
        user.phone = None
        user.full_name = FORMER_RESIDENT_NAME
        user.last_active_at = None
        user.close_due_at = None
        await self.session.flush()
        return True

    async def schedule_close(self, user_id: uuid.UUID, due: datetime) -> datetime | None:
        """Epic E16: someone else's end left the account without a membership; it is erased at
        `due` (the auth clean-up) unless a restore or a new membership clears it first. Returns
        the due time, or None when the account is not empty (a staff role, a membership)."""
        user = await self._lock_person(user_id)
        if user is None or not user.is_active or user.building_role != BuildingRole.USER:
            return None
        others = await self.session.scalar(
            select(func.count(ApartmentMembership.id)).where(
                ApartmentMembership.user_id == user_id, ACTIVE_MEMBERSHIP
            )
        )
        if others:
            return None
        user.close_due_at = due
        await self.session.flush()
        return due

    async def touch_last_active(self, user_id: uuid.UUID, now: datetime) -> None:
        """Record a staff account's activity (a sign-in or a token refresh), at most once a day;
        residents are never recorded (epic E16: only a chairman's absence is decided by it).
        Never waits for the user row: the callers already hold a session row, and a change of the
        person (closing the account) locks the user, then its sessions; a skipped day is caught
        up at the next sign-in or refresh."""
        due = await self.session.scalar(
            select(User.id)
            .where(
                User.id == user_id,
                User.is_active.is_(True),
                User.building_role != BuildingRole.USER,
                (User.last_active_at.is_(None))
                | (User.last_active_at < now - LAST_ACTIVE_RESOLUTION),
            )
            .with_for_update(skip_locked=True)
        )
        if due is None:
            return
        await self.session.execute(
            update(User)
            .where(User.id == due)
            .values(last_active_at=now)
            .execution_options(synchronize_session=False)
        )

    async def log_change(
        self,
        building_id: uuid.UUID,
        subject_user_id: uuid.UUID,
        action: MembershipAction,
        *,
        apartment_id: uuid.UUID | None = None,
        membership_id: uuid.UUID | None = None,
        relation_type: RelationType | None = None,
        building_role: BuildingRole | None = None,
        actor: uuid.UUID | None,
        actor_is_party: bool = False,
        reason: EndReason | None = None,
        end_request_id: uuid.UUID | None = None,
        corrects_log_id: uuid.UUID | None = None,
        now: datetime | None = None,
    ) -> uuid.UUID:
        """One row of the append-only log. `actor_is_party` is also set here for any actor who
        is the person concerned or holds an active membership in the object (docs/SCHEMA.md)."""
        if not actor_is_party and actor is not None and apartment_id is not None:
            actor_is_party = actor == subject_user_id or bool(
                await self.session.scalar(
                    select(func.count(ApartmentMembership.id)).where(
                        ApartmentMembership.user_id == actor,
                        ApartmentMembership.apartment_id == apartment_id,
                        ACTIVE_MEMBERSHIP,
                    )
                )
            )
        entry = MembershipLogEntry(
            building_id=building_id,
            apartment_id=apartment_id,
            membership_id=membership_id,
            subject_user_id=subject_user_id,
            relation_type=relation_type,
            building_role=building_role,
            action=action,
            actor_user_id=actor,
            actor_is_party=actor_is_party,
            reason_code=reason,
            end_request_id=end_request_id,
            corrects_log_id=corrects_log_id,
            created_at=now or datetime.now(UTC),
        )
        self.session.add(entry)
        await self.session.flush()
        return entry.id

    async def _log_role(self, user: User, actor: uuid.UUID | None) -> None:
        await self.log_change(
            user.building_id,
            user.id,
            MembershipAction.ROLE_CHANGED,
            building_role=user.building_role,
            actor=actor,
        )

    async def _supersede_requests(
        self, membership_id: uuid.UUID, *, except_id: uuid.UUID | None, now: datetime
    ) -> None:
        """Every end of a membership closes its other pending end requests."""
        conditions = [
            MembershipEndRequest.membership_id == membership_id,
            MembershipEndRequest.status == EndRequestStatus.PENDING,
        ]
        if except_id is not None:
            conditions.append(MembershipEndRequest.id != except_id)
        await self.session.execute(
            update(MembershipEndRequest)
            .where(*conditions)
            .values(status=EndRequestStatus.SUPERSEDED, decided_at=now)
            .execution_options(synchronize_session=False)
        )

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
