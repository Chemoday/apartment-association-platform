"""The current user, /me, the privacy mode and the language."""

import uuid

from sqlalchemy import and_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.exceptions import not_found
from src.modules.property.models import Apartment, ApartmentMembership, User
from src.modules.property.policies import format_author_badge, most_private_display_mode
from src.modules.property.schemas import (
    ApartmentMembershipDTO,
    AuthorBadgeDTO,
    BuildingRole,
    CurrentUserDTO,
    DisplayMode,
    Locale,
    LocaleUpdate,
    MembershipView,
    MeResponse,
    ObjectRef,
    PrivacyUpdateResponse,
)
from src.modules.property.service.common import ACTIVE_MEMBERSHIP, APARTMENT_ORDER


class ProfileService:
    """The caller's own data; get_current_user runs on every authenticated request."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_current_user(self, user_id: uuid.UUID) -> CurrentUserDTO | None:
        """Load an active user with their memberships, or None if unknown or deactivated.

        Runs on every authenticated request, so it is one query (issue #168): the user's columns
        it needs (never the name, e-mail or phone) and, outer-joined, the active memberships in
        apartments of the user's own building only: CurrentUserDTO.building_id and the membership
        apartments must never disagree for the modules that scope by them.
        """
        rows = (
            await self.session.execute(
                select(
                    User.id,
                    User.building_id,
                    User.building_role,
                    User.is_active,
                    User.close_due_at,
                    ApartmentMembership,
                    Apartment,
                )
                .outerjoin(
                    ApartmentMembership,
                    and_(ApartmentMembership.user_id == User.id, ACTIVE_MEMBERSHIP),
                )
                .outerjoin(
                    Apartment,
                    and_(
                        Apartment.id == ApartmentMembership.apartment_id,
                        Apartment.building_id == User.building_id,
                    ),
                )
                .where(User.id == user_id)
                .order_by(*APARTMENT_ORDER)
            )
        ).all()
        if not rows or not rows[0].is_active:
            return None
        first = rows[0]
        memberships = [
            self._membership_dto(row.ApartmentMembership, row.Apartment)
            for row in rows
            if row.ApartmentMembership is not None and row.Apartment is not None
        ]
        return CurrentUserDTO(
            id=first.id,
            building_id=first.building_id,
            building_role=first.building_role,
            privacy_display_mode=most_private_display_mode(
                m.privacy_display_mode for m in memberships
            ),
            memberships=tuple(memberships),
            awaiting_erasure=first.close_due_at is not None,
        )

    async def get_me(self, current_user: CurrentUserDTO) -> MeResponse:
        full_name = await self._full_name_of(current_user.id)
        locale, close_due_at = (
            await self.session.execute(
                select(User.locale, User.close_due_at).where(User.id == current_user.id)
            )
        ).one()
        return MeResponse(
            user_id=current_user.id,
            building_id=current_user.building_id,
            building_role=current_user.building_role,
            privacy_display_mode=current_user.privacy_display_mode,
            locale=locale,
            account_close_due_at=close_due_at,
            shared_access=current_user.shared_access,
            memberships=[
                MembershipView(
                    **membership.model_dump(),
                    preview_badge=self._badge_for_membership(
                        full_name, membership, current_user.building_role
                    ),
                )
                for membership in current_user.memberships
            ],
        )

    async def update_privacy_mode(
        self, current_user: CurrentUserDTO, membership_id: uuid.UUID, mode: DisplayMode
    ) -> PrivacyUpdateResponse:
        membership = await self.session.scalar(
            select(ApartmentMembership).where(
                ApartmentMembership.id == membership_id,
                ApartmentMembership.user_id == current_user.id,
                ACTIVE_MEMBERSHIP,
            )
        )
        if membership is None:
            # Same answer for "does not exist" and "not yours", so IDs cannot be probed.
            raise not_found("MEMBERSHIP_NOT_FOUND", "Membership not found.")
        membership.privacy_display_mode = mode
        await self.session.flush()

        apartment = await self.session.get(Apartment, membership.apartment_id)
        full_name = await self._full_name_of(current_user.id)
        badge = format_author_badge(
            full_name=full_name,
            apartment=ObjectRef(apartment.kind, apartment.number) if apartment else None,
            relation_type=membership.relation_type,
            building_role=current_user.building_role,
            display_mode=mode,
        )
        return PrivacyUpdateResponse(
            membership_id=membership.id, privacy_display_mode=mode, preview_badge=badge
        )

    async def update_locale(
        self, current_user: CurrentUserDTO, locale: Locale | None
    ) -> LocaleUpdate:
        """Language of the caller's notifications sent outside the app (None = instance default)."""
        await self.session.execute(
            update(User).where(User.id == current_user.id).values(locale=locale)
        )
        return LocaleUpdate(locale=locale)

    @staticmethod
    def _membership_dto(
        membership: ApartmentMembership, apartment: Apartment
    ) -> ApartmentMembershipDTO:
        return ApartmentMembershipDTO(
            membership_id=membership.id,
            apartment_id=apartment.id,
            apartment_number=apartment.number,
            apartment_kind=apartment.kind,
            entrance=apartment.entrance,
            floor=apartment.floor,
            relation_type=membership.relation_type,
            can_submit_readings=membership.can_submit_readings,
            can_view_bills=membership.can_view_bills,
            can_vote=membership.can_vote,
            privacy_display_mode=membership.privacy_display_mode,
            since=membership.started_at,
        )

    async def _full_name_of(self, user_id: uuid.UUID) -> str:
        full_name = await self.session.scalar(select(User.full_name).where(User.id == user_id))
        return full_name or ""

    @staticmethod
    def _badge_for_membership(
        full_name: str, membership: ApartmentMembershipDTO, building_role: BuildingRole
    ) -> AuthorBadgeDTO:
        return format_author_badge(
            full_name=full_name,
            apartment=ObjectRef(membership.apartment_kind, membership.apartment_number),
            relation_type=membership.relation_type,
            building_role=building_role,
            display_mode=membership.privacy_display_mode,
        )
