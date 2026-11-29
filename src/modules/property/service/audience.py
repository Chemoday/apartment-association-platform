"""Who a target, a poll or a notification reaches, and how to reach them (system-level reads
for notifications, governance, communication, maintenance and auth)."""

import uuid
from collections.abc import Iterable
from typing import Any

from sqlalchemy import ColumnElement, Text, and_, false, literal, or_, select
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.validation import canonical_email
from src.modules.property.models import Apartment, ApartmentMembership, User
from src.modules.property.schemas import (
    STAFF_ROLES,
    BuildingRole,
    CurrentUserDTO,
    DeliveryContactDTO,
    ElectorDTO,
    ObjectKind,
    RecipientDTO,
    RelationType,
    TargetDTO,
    TargetScope,
    UserRefDTO,
    apartment_in_target,
    target_consistency_problem,
)
from src.modules.property.service.buildings import BuildingService
from src.modules.property.service.common import ACTIVE_MEMBERSHIP


class AudienceService:
    """Recipients, electors, people with roles, delivery contacts and targeting."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.buildings = BuildingService(session)

    async def resolve_recipients(
        self, building_id: uuid.UUID, target: TargetDTO
    ) -> list[RecipientDTO]:
        """Active users with a membership in a targeted apartment of the building, once each.

        Staff without an apartment are not reached through targeting (docs/ARCHITECTURE.md 3.4);
        the caller adds them by role (`users_with_roles`).
        """
        rows = await self.session.execute(
            select(User.id, User.locale, Apartment.id, Apartment.kind, Apartment.entrance)
            .join(ApartmentMembership, ApartmentMembership.user_id == User.id)
            .join(Apartment, Apartment.id == ApartmentMembership.apartment_id)
            .where(
                User.building_id == building_id,
                User.is_active.is_(True),
                Apartment.building_id == building_id,
                ACTIVE_MEMBERSHIP,
            )
        )
        recipients: dict[uuid.UUID, RecipientDTO] = {}
        for user_id, locale, apartment_id, kind, apartment_entrance in rows.all():
            if user_id not in recipients and apartment_in_target(
                target, apartment_id=apartment_id, kind=kind, entrance=apartment_entrance
            ):
                recipients[user_id] = RecipientDTO(user_id=user_id, locale=locale)
        return sorted(recipients.values(), key=lambda r: str(r.user_id))

    async def poll_electors(
        self, building_id: uuid.UUID, target: TargetDTO, *, owners_only: bool
    ) -> list[ElectorDTO]:
        """Active users with an active membership (an OWNER one when `owners_only`) in a
        targeted apartment of the building: one row per user and apartment (epic E3).

        The shared targeting rule decides which apartments are targeted, as for alerts.
        """
        statement = (
            select(User.id, Apartment.id, Apartment.kind, Apartment.entrance)
            .join(ApartmentMembership, ApartmentMembership.user_id == User.id)
            .join(Apartment, Apartment.id == ApartmentMembership.apartment_id)
            .where(
                User.building_id == building_id,
                User.is_active.is_(True),
                Apartment.building_id == building_id,
                ACTIVE_MEMBERSHIP,
            )
        )
        if owners_only:
            statement = statement.where(ApartmentMembership.relation_type == RelationType.OWNER)
        electors = {
            (user_id, apartment_id)
            for user_id, apartment_id, kind, apartment_entrance in (
                await self.session.execute(statement)
            )
            if apartment_in_target(
                target, apartment_id=apartment_id, kind=kind, entrance=apartment_entrance
            )
        }
        return [
            ElectorDTO(user_id=user_id, apartment_id=apartment_id)
            for user_id, apartment_id in sorted(
                electors, key=lambda pair: (str(pair[1]), str(pair[0]))
            )
        ]

    async def users_with_roles(
        self, building_id: uuid.UUID, roles: Iterable[BuildingRole]
    ) -> list[RecipientDTO]:
        """Active users of the building with one of the building roles."""
        rows = await self.session.execute(
            select(User.id, User.locale)
            .where(
                User.building_id == building_id,
                User.is_active.is_(True),
                User.building_role.in_(list(roles)),
            )
            .order_by(User.id)
        )
        return [RecipientDTO(user_id=user_id, locale=locale) for user_id, locale in rows.all()]

    async def has_delivery_email(self, user_id: uuid.UUID) -> bool:
        """Whether the user can be reached by e-mail (the address itself never leaves)."""
        email = await self.session.scalar(
            select(User.email).where(User.id == user_id, User.is_active.is_(True))
        )
        return bool(email)

    async def with_delivery_email(self, user_ids: Iterable[uuid.UUID]) -> set[uuid.UUID]:
        """Which of these users have an e-mail address (one query; the addresses stay here)."""
        ids = list(user_ids)
        if not ids:
            return set()
        rows = await self.session.scalars(
            select(User.id).where(
                User.id.in_(ids),
                User.is_active.is_(True),
                User.email.is_not(None),
                User.email != "",
            )
        )
        return set(rows)

    async def get_delivery_contact(self, user_id: uuid.UUID) -> DeliveryContactDTO | None:
        """The address to send one message to, or None (no address, or the user is inactive).

        The documented PII exception (docs/ARCHITECTURE.md 3.4): the caller keeps it in memory
        for one send and never logs or stores it.
        """
        email = await self.session.scalar(
            select(User.email).where(User.id == user_id, User.is_active.is_(True))
        )
        return DeliveryContactDTO(email=email) if email else None

    async def get_recipient(self, user_id: uuid.UUID) -> RecipientDTO | None:
        """An active user as a notification recipient (id and language), or None."""
        row = await self.session.execute(
            select(User.id, User.locale).where(User.id == user_id, User.is_active.is_(True))
        )
        found = row.first()
        return RecipientDTO(user_id=found.id, locale=found.locale) if found else None

    async def get_recipients(self, user_ids: Iterable[uuid.UUID]) -> list[RecipientDTO]:
        """The active users among these as notification recipients, in a stable order."""
        ids = list(set(user_ids))
        if not ids:
            return []
        rows = await self.session.execute(
            select(User.id, User.locale)
            .where(User.id.in_(ids), User.is_active.is_(True))
            .order_by(User.id)
        )
        return [RecipientDTO(user_id=user_id, locale=locale) for user_id, locale in rows.all()]

    async def reading_submitters(self, apartment_ids: Iterable[uuid.UUID]) -> list[RecipientDTO]:
        """Active members of these apartments who may submit readings, once each."""
        ids = list(apartment_ids)
        if not ids:
            return []
        rows = await self.session.execute(
            select(User.id, User.locale)
            .join(ApartmentMembership, ApartmentMembership.user_id == User.id)
            .where(
                ApartmentMembership.apartment_id.in_(ids),
                ApartmentMembership.can_submit_readings.is_(True),
                ACTIVE_MEMBERSHIP,
                User.is_active.is_(True),
            )
            .distinct()
            .order_by(User.id)
        )
        return [RecipientDTO(user_id=user_id, locale=locale) for user_id, locale in rows.all()]

    async def find_active_user_by_email(self, email: str) -> UserRefDTO | None:
        """The active user with this canonical e-mail (module auth: sign-in links), or None."""
        row = (
            await self.session.execute(
                select(User.id, User.building_id, User.building_role, User.locale).where(
                    User.email == canonical_email(email), User.is_active.is_(True)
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

    async def is_user_active(self, user_id: uuid.UUID) -> bool:
        active = await self.session.scalar(select(User.is_active).where(User.id == user_id))
        return bool(active)

    async def target_problem_in_building(
        self, building_id: uuid.UUID, target: TargetDTO
    ) -> tuple[str, dict[str, object]] | None:
        """Why a target cannot be used in the building, as the message and the extra fields of
        INVALID_TARGET, or None: the consistency of its fields, then whether its entrance, its
        apartments or its kinds exist. The one check of posts, polls and maintenance notices."""
        if problem := target_consistency_problem(target):
            return problem, {}
        if target.scope in (TargetScope.ALL_BUILDING, TargetScope.ALL_OBJECTS):
            return None
        apartments = await self.buildings.list_apartments(building_id)
        if target.scope == TargetScope.KINDS:
            if unknown_kinds := target.kinds - {apartment.kind for apartment in apartments}:
                return (
                    "The building has no objects of some target kinds.",
                    {"unknown_kinds": [k.value for k in ObjectKind if k in unknown_kinds]},
                )
        elif target.scope == TargetScope.ENTRANCE:
            if target.entrance not in {apartment.entrance for apartment in apartments}:
                return f"The building has no apartments in entrance {target.entrance}.", {}
        elif unknown := target.apartment_ids - {apartment.id for apartment in apartments}:
            return (
                "Some target apartments are not in this building.",
                {"unknown_apartment_ids": sorted(str(apartment_id) for apartment_id in unknown)},
            )
        return None

    @staticmethod
    def targeting_clause(
        user: CurrentUserDTO,
        *,
        scope: ColumnElement[Any],
        entrance: ColumnElement[Any],
        apartment_ids: ColumnElement[Any],
        kinds: ColumnElement[Any],
        member_only: bool,
    ) -> ColumnElement[bool]:
        """The rows whose target includes one of the caller's objects, as a SQL condition over
        the caller's own target columns (property never imports another module's models).
        `apartment_ids` and `kinds` are JSONB arrays of strings. Kept equal to
        `apartment_in_target` by tests, per object: the whole building through an apartment,
        everything through any object, a kind through an object of that kind.

        `member_only`: only the caller's memberships count (polls). Without it the staff (an
        accountant, the board) also see by their role what reaches at least the apartments: the
        whole building, everything, and kinds that include apartments (posts).
        """
        held = {m.apartment_kind for m in user.memberships}
        targeted: list[ColumnElement[bool]] = []
        # Who sees, by the role, the posts that reach at least the apartments.
        if not member_only and user.building_role in STAFF_ROLES:
            targeted += [
                scope.in_([TargetScope.ALL_BUILDING, TargetScope.ALL_OBJECTS]),
                and_(scope == TargetScope.KINDS, kinds.has_key(ObjectKind.APARTMENT.value)),
            ]
        if ObjectKind.APARTMENT in held:
            targeted.append(scope == TargetScope.ALL_BUILDING)
        if held:
            targeted.append(scope == TargetScope.ALL_OBJECTS)
            targeted.append(
                and_(
                    scope == TargetScope.KINDS,
                    kinds.has_any(literal([k.value for k in ObjectKind if k in held], ARRAY(Text))),
                )
            )
        if entrances := sorted({m.entrance for m in user.memberships if m.entrance is not None}):
            targeted.append(and_(scope == TargetScope.ENTRANCE, entrance.in_(entrances)))
        if ids := sorted(str(apartment_id) for apartment_id in user.apartment_ids):
            targeted.append(
                and_(
                    scope == TargetScope.APARTMENT_LIST,
                    # JSONB ?| : the list holds at least one of the caller's apartment ids.
                    apartment_ids.has_any(literal(ids, ARRAY(Text))),
                )
            )
        return or_(*targeted) if targeted else false()

    async def inactive_user_ids(self, user_ids: Iterable[uuid.UUID]) -> set[uuid.UUID]:
        """Which of these users are closed or unknown (the notifications backstop)."""
        ids = set(user_ids)
        if not ids:
            return set()
        active = await self.session.scalars(
            select(User.id).where(User.id.in_(ids), User.is_active.is_(True))
        )
        return ids - set(active)
