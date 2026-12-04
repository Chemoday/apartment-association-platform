"""The privacy badge masker: how authors are shown to other modules (docs/API.md section 0)."""

import uuid
from collections.abc import Iterable

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.modules.property.models import Apartment, ApartmentMembership, User
from src.modules.property.policies import (
    format_author_badge,
    format_named_badge,
    most_private_display_mode,
)
from src.modules.property.schemas import AuthorBadgeDTO, DisplayMode, ObjectRef, RoleBadge
from src.modules.property.service.common import ACTIVE_MEMBERSHIP

# Shown when a post or comment outlives its author's account.
UNKNOWN_AUTHOR_BADGE = AuthorBadgeDTO(display_label="Unknown author", role_badge=RoleBadge.RESIDENT)

type AuthorKey = tuple[uuid.UUID, uuid.UUID | None]


class AuthorBadgeService:
    """Masked and named author badges, resolved on every read."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_masked_author_badge(
        self, user_id: uuid.UUID, apartment_id: uuid.UUID | None
    ) -> AuthorBadgeDTO:
        badges = await self.get_masked_author_badges([(user_id, apartment_id)])
        return badges[(user_id, apartment_id)]

    async def get_named_author_badges(
        self, building_id: uuid.UUID, user_ids: Iterable[uuid.UUID]
    ) -> dict[uuid.UUID, AuthorBadgeDTO]:
        """Authors of board topics by full name (epic E8, the documented exception to masking).

        Only communication's BOARD_TOPIC posts and comments, maintenance's log entries and the
        acting board members of auth's membership log (epic E16, board only) use it (AGENTS.md);
        a closed account shows
        "Former resident", which closing writes into the name. Names of other buildings are
        never returned.
        """
        ids = set(user_ids)
        if not ids:
            return {}
        rows = await self.session.execute(
            select(User.id, User.full_name, User.building_role).where(
                User.id.in_(ids), User.building_id == building_id
            )
        )
        return {
            user_id: format_named_badge(full_name, role) for user_id, full_name, role in rows.all()
        }

    async def get_masked_author_badges(
        self, authors: Iterable[AuthorKey]
    ) -> dict[AuthorKey, AuthorBadgeDTO]:
        """Resolve many (user_id, apartment_id) authors at once (no N+1 queries for feeds).

        The display mode comes from the user's membership in that apartment. Without an
        apartment context the most private of the user's modes applies, so consenting to be named
        in one apartment never reveals the name elsewhere. If the user no longer lives in the
        apartment, only the apartment is shown, because nobody consented to show the name there.
        """
        keys = set(authors)
        if not keys:
            return {}
        user_ids = {user_id for user_id, _ in keys}

        users = {
            user.id: user
            for user in await self.session.scalars(select(User).where(User.id.in_(user_ids)))
        }
        membership_rows = (
            await self.session.execute(
                select(ApartmentMembership, Apartment.kind, Apartment.number)
                .join(Apartment, Apartment.id == ApartmentMembership.apartment_id)
                .join(User, User.id == ApartmentMembership.user_id)
                .where(
                    ApartmentMembership.user_id.in_(user_ids),
                    Apartment.building_id == User.building_id,
                    ACTIVE_MEMBERSHIP,
                )
            )
        ).all()
        memberships: dict[tuple[uuid.UUID, uuid.UUID], tuple[ApartmentMembership, ObjectRef]] = {}
        modes_by_user: dict[uuid.UUID, list[DisplayMode]] = {}
        for membership, kind, number in membership_rows:
            memberships[(membership.user_id, membership.apartment_id)] = (
                membership,
                ObjectRef(kind, number),
            )
            modes_by_user.setdefault(membership.user_id, []).append(membership.privacy_display_mode)

        orphan_apartment_ids = {
            apartment_id
            for user_id, apartment_id in keys
            if apartment_id is not None and (user_id, apartment_id) not in memberships
        }
        # An object the author no longer holds keeps its kind in the badge.
        orphan_objects: dict[uuid.UUID, ObjectRef] = {}
        if orphan_apartment_ids:
            orphan_objects = {
                apartment_id: ObjectRef(kind, number)
                for apartment_id, kind, number in await self.session.execute(
                    select(Apartment.id, Apartment.kind, Apartment.number).where(
                        Apartment.id.in_(orphan_apartment_ids)
                    )
                )
            }

        result: dict[AuthorKey, AuthorBadgeDTO] = {}
        for user_id, apartment_id in keys:
            user = users.get(user_id)
            if user is None:
                result[(user_id, apartment_id)] = UNKNOWN_AUTHOR_BADGE
                continue
            if apartment_id is None:
                badge = format_author_badge(
                    full_name=user.full_name,
                    apartment=None,
                    relation_type=None,
                    building_role=user.building_role,
                    display_mode=most_private_display_mode(modes_by_user.get(user_id, ())),
                )
            elif (user_id, apartment_id) in memberships:
                membership, place = memberships[(user_id, apartment_id)]
                badge = format_author_badge(
                    full_name=user.full_name,
                    apartment=place,
                    relation_type=membership.relation_type,
                    building_role=user.building_role,
                    display_mode=membership.privacy_display_mode,
                )
            else:
                badge = format_author_badge(
                    full_name=user.full_name,
                    apartment=orphan_objects.get(apartment_id),
                    relation_type=None,
                    building_role=user.building_role,
                    display_mode=DisplayMode.APARTMENT_ONLY,
                )
            result[(user_id, apartment_id)] = badge
        return result
