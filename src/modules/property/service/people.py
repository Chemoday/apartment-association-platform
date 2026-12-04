"""Reads about people for module auth and communication (docs/ARCHITECTURE.md 4.2): active users,
memberships, owners and tenants, the people of the building."""

import uuid
from collections.abc import Iterable
from datetime import datetime
from typing import Any

from sqlalchemy import ColumnElement, and_, func, select, true
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.validation import canonical_email
from src.modules.property.models import Apartment, ApartmentMembership, User
from src.modules.property.policies import format_author_badge, most_private_display_mode
from src.modules.property.schemas import (
    BuildingRole,
    ConnectionRowDTO,
    MembershipRefDTO,
    ObjectRef,
    PersonDTO,
    PersonMembershipDTO,
    RelationType,
    ResidentDTO,
    UserRefDTO,
    object_sort_key,
)
from src.modules.property.service.common import ACTIVE_MEMBERSHIP, APARTMENT_ORDER, RELATION_ORDER

_ROLE_ORDER = (
    BuildingRole.CHAIRMAN,
    BuildingRole.BOARD,
    BuildingRole.ACCOUNTANT,
    BuildingRole.USER,
)


class PeopleService:
    """Active users, memberships, owners and tenants, and the people of the building."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def close_is_due(self, user_id: uuid.UUID, now: datetime) -> bool:
        """Epic E16: the account waits for its erasure and the pause is over; still empty."""
        due = await self.session.scalar(
            select(User.close_due_at).where(
                User.id == user_id,
                User.is_active.is_(True),
                User.building_role == BuildingRole.USER,
                User.close_due_at.is_not(None),
                User.close_due_at <= now,
            )
        )
        if due is None:
            return False
        active = await self.session.scalar(
            select(ApartmentMembership.id)
            .where(ApartmentMembership.user_id == user_id, ApartmentMembership.ended_at.is_(None))
            .limit(1)
        )
        return active is None

    async def accounts_due_for_erasure(self, now: datetime) -> list[tuple[uuid.UUID, uuid.UUID]]:
        """(user_id, building_id) of accounts whose pause is over (epic E16)."""
        rows = await self.session.execute(
            select(User.id, User.building_id).where(
                User.is_active.is_(True),
                User.close_due_at.is_not(None),
                User.close_due_at <= now,
            )
        )
        return [(uid, bid) for uid, bid in rows]

    async def membership_ref(self, membership_id: uuid.UUID) -> MembershipRefDTO | None:
        """An active membership of an active user, or None."""
        return await self._membership_ref(ApartmentMembership.id == membership_id)

    async def active_membership(
        self, user_id: uuid.UUID, apartment_id: uuid.UUID
    ) -> MembershipRefDTO | None:
        return await self._membership_ref(
            ApartmentMembership.user_id == user_id,
            ApartmentMembership.apartment_id == apartment_id,
        )

    async def is_owner_of(self, user_id: uuid.UUID, apartment_id: uuid.UUID) -> bool:
        found = await self.session.scalar(
            select(ApartmentMembership.id)
            .join(User, User.id == ApartmentMembership.user_id)
            .where(
                ApartmentMembership.user_id == user_id,
                ApartmentMembership.apartment_id == apartment_id,
                ApartmentMembership.relation_type == RelationType.OWNER,
                ACTIVE_MEMBERSHIP,
                User.is_active.is_(True),
            )
        )
        return found is not None

    async def has_active_owner(self, apartment_id: uuid.UUID) -> bool:
        return await self._count_members(apartment_id, RelationType.OWNER) > 0

    async def has_active_members(self, apartment_id: uuid.UUID) -> bool:
        """Whether anyone (an active account) is an active member of the apartment: a thread
        with the board needs a reader besides the board (E8/P2)."""
        return await self._count_members(apartment_id, None) > 0

    async def active_tenant_count(self, apartment_id: uuid.UUID) -> int:
        return await self._count_members(apartment_id, RelationType.TENANT)

    async def connection_rows(
        self, building_id: uuid.UUID, apartment_id: uuid.UUID | None = None
    ) -> list[ConnectionRowDTO]:
        """Every apartment of the building (or only `apartment_id`) in list order, with its active
        owners and tenants (active accounts only; family members are not counted) counted in one
        query (the connection overview, E13 R4b)."""

        def counted(relation: RelationType) -> Any:  # a SQL expression
            # A membership of a closed account joins no user, so it is not counted.
            return func.count(ApartmentMembership.id).filter(
                ApartmentMembership.relation_type == relation, User.id.is_not(None)
            )

        rows = await self.session.execute(
            select(
                Apartment.id,
                Apartment.kind,
                Apartment.number,
                Apartment.entrance,
                Apartment.on_paper,
                counted(RelationType.OWNER),
                counted(RelationType.TENANT),
            )
            .outerjoin(
                ApartmentMembership,
                and_(ApartmentMembership.apartment_id == Apartment.id, ACTIVE_MEMBERSHIP),
            )
            .outerjoin(User, and_(User.id == ApartmentMembership.user_id, User.is_active.is_(True)))
            .where(
                Apartment.building_id == building_id,
                Apartment.id == apartment_id if apartment_id is not None else true(),
            )
            .group_by(Apartment.id)
            .order_by(*APARTMENT_ORDER)
        )
        return [
            ConnectionRowDTO(
                apartment_id=apartment_id,
                kind=kind,
                number=number,
                entrance=entrance,
                on_paper=on_paper,
                owners=owners,
                tenants=tenants,
            )
            for apartment_id, kind, number, entrance, on_paper, owners, tenants in rows.all()
        ]

    async def active_chairman_count(self, building_id: uuid.UUID) -> int:
        count = await self.session.scalar(
            select(func.count(User.id)).where(
                User.building_id == building_id,
                User.building_role == BuildingRole.CHAIRMAN,
                User.is_active.is_(True),
            )
        )
        return int(count or 0)

    async def apartment_residents(self, apartment_id: uuid.UUID) -> list[ResidentDTO]:
        """The active members of one apartment, by relation, start and id, under the badge
        rules of that apartment."""
        rows = await self.session.execute(
            select(
                ApartmentMembership,
                Apartment.kind,
                Apartment.number,
                User.full_name,
                User.building_role,
            )
            .join(Apartment, Apartment.id == ApartmentMembership.apartment_id)
            .join(User, User.id == ApartmentMembership.user_id)
            .where(
                ApartmentMembership.apartment_id == apartment_id,
                ACTIVE_MEMBERSHIP,
                User.is_active.is_(True),
                Apartment.building_id == User.building_id,
            )
        )
        residents = [
            ResidentDTO(
                user_id=membership.user_id,
                membership_id=membership.id,
                relation_type=membership.relation_type,
                display_label=format_author_badge(
                    full_name=full_name,
                    apartment=ObjectRef(kind, number),
                    relation_type=membership.relation_type,
                    building_role=role,
                    display_mode=membership.privacy_display_mode,
                ).display_label,
                since=membership.started_at,
            )
            for membership, kind, number, full_name, role in rows.all()
        ]
        return sorted(
            residents,
            key=lambda r: (RELATION_ORDER.index(r.relation_type), r.since, str(r.user_id)),
        )

    async def building_people(self, building_id: uuid.UUID) -> list[PersonDTO]:
        """Every active person of the building with their active memberships, under the badge
        rules, in the order of docs/API.md 7 (`GET /auth/users`)."""
        users = list(
            await self.session.scalars(
                select(User).where(User.building_id == building_id, User.is_active.is_(True))
            )
        )
        rows = await self.session.execute(
            select(ApartmentMembership, Apartment)
            .join(Apartment, Apartment.id == ApartmentMembership.apartment_id)
            .where(
                ApartmentMembership.user_id.in_([u.id for u in users]),
                Apartment.building_id == building_id,
                ACTIVE_MEMBERSHIP,
            )
        )
        by_user: dict[uuid.UUID, list[tuple[ApartmentMembership, Apartment]]] = {}
        for membership, apartment in rows.all():
            by_user.setdefault(membership.user_id, []).append((membership, apartment))

        def membership_key(item: tuple[ApartmentMembership, Apartment]) -> tuple:
            membership, apartment = item
            return (
                *object_sort_key(apartment.kind, apartment.entrance, apartment.number),
                RELATION_ORDER.index(membership.relation_type),
                membership.started_at,
                str(membership.user_id),
            )

        people: list[tuple[tuple, PersonDTO]] = []
        for user in users:
            memberships = sorted(by_user.get(user.id, []), key=membership_key)
            person = PersonDTO(
                user_id=user.id,
                building_role=user.building_role,
                display_label=format_author_badge(
                    full_name=user.full_name,
                    apartment=None,
                    relation_type=None,
                    building_role=user.building_role,
                    display_mode=most_private_display_mode(
                        m.privacy_display_mode for m, _ in memberships
                    ),
                ).display_label,
                memberships=tuple(
                    PersonMembershipDTO(
                        membership_id=m.id,
                        apartment_id=a.id,
                        apartment_number=a.number,
                        apartment_kind=a.kind,
                        relation_type=m.relation_type,
                        display_label=format_author_badge(
                            full_name=user.full_name,
                            apartment=ObjectRef(a.kind, a.number),
                            relation_type=m.relation_type,
                            building_role=user.building_role,
                            display_mode=m.privacy_display_mode,
                        ).display_label,
                        since=m.started_at,
                    )
                    for m, a in memberships
                ),
            )
            # Accounts without a membership first (by role), then by the first membership.
            key = (
                (1, *membership_key(memberships[0]))
                if memberships
                else (0, _ROLE_ORDER.index(user.building_role), str(user.id))
            )
            people.append((key, person))
        return [person for _, person in sorted(people, key=lambda item: item[0])]

    async def membership_end_times(
        self, membership_ids: Iterable[uuid.UUID]
    ) -> dict[uuid.UUID, datetime | None]:
        ids = list(membership_ids)
        if not ids:
            return {}
        rows = await self.session.execute(
            select(ApartmentMembership.id, ApartmentMembership.ended_at).where(
                ApartmentMembership.id.in_(ids)
            )
        )
        return {membership_id: ended for membership_id, ended in rows.all()}

    async def building_roles(
        self, user_ids: Iterable[uuid.UUID]
    ) -> dict[uuid.UUID, BuildingRole | None]:
        """The current role of each user; None for a closed or unknown one."""
        ids = list(user_ids)
        if not ids:
            return {}
        rows = await self.session.execute(
            select(User.id, User.building_role).where(User.id.in_(ids), User.is_active.is_(True))
        )
        found = {user_id: role for user_id, role in rows.all()}
        return {user_id: found.get(user_id) for user_id in ids}

    async def _membership_ref(self, *conditions: Any) -> MembershipRefDTO | None:
        row = (
            await self.session.execute(
                select(ApartmentMembership, Apartment.building_id)
                .join(Apartment, Apartment.id == ApartmentMembership.apartment_id)
                .join(User, User.id == ApartmentMembership.user_id)
                .where(*conditions, ACTIVE_MEMBERSHIP, User.is_active.is_(True))
            )
        ).first()
        if row is None:
            return None
        membership, building_id = row
        return MembershipRefDTO(
            membership_id=membership.id,
            user_id=membership.user_id,
            apartment_id=membership.apartment_id,
            building_id=building_id,
            relation_type=membership.relation_type,
        )

    async def _count_members(self, apartment_id: uuid.UUID, relation: RelationType | None) -> int:
        """Active members of active accounts; `relation` None counts every relation."""
        statement = (
            select(func.count(ApartmentMembership.id))
            .join(User, User.id == ApartmentMembership.user_id)
            .where(
                ApartmentMembership.apartment_id == apartment_id,
                ACTIVE_MEMBERSHIP,
                User.is_active.is_(True),
            )
        )
        if relation is not None:
            statement = statement.where(ApartmentMembership.relation_type == relation)
        return int(await self.session.scalar(statement) or 0)

    async def user_ref(self, user_id: uuid.UUID) -> UserRefDTO | None:
        """An active user, or None (closed or unknown)."""
        return await self._active_user(User.id == user_id)

    async def find_active_user_by_email(self, email: str) -> UserRefDTO | None:
        """The active user with this canonical e-mail (module auth: sign-in links), or None."""
        return await self._active_user(User.email == canonical_email(email))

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

    async def _active_user(self, *conditions: ColumnElement[bool]) -> UserRefDTO | None:
        """The active user that matches, as a UserRefDTO (one query for every lookup of auth)."""
        row = (
            await self.session.execute(
                select(User.id, User.building_id, User.building_role, User.locale).where(
                    *conditions, User.is_active.is_(True)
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
