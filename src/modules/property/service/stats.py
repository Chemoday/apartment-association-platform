"""The counts of module property for the statistics stats/1 (docs/API.md section 17): how many
accounts and apartments there are, never who."""

from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.modules.property.models import Apartment, ApartmentMembership, User
from src.modules.property.schemas import BuildingRole, ObjectKind

# The name of each staff role in stats/1; the rest of the accounts are residents.
STAFF_ROLE_NAMES = {
    BuildingRole.CHAIRMAN: "chairmen",
    BuildingRole.BOARD: "board",
    BuildingRole.ACCOUNTANT: "accountants",
}


async def account_counts(session: AsyncSession) -> dict[str, int]:
    """Active accounts, in all and by staff role; apartments, and those with a current member
    who has an active account."""
    by_role = dict(
        (
            await session.execute(
                select(User.building_role, func.count(User.id))
                .where(User.is_active.is_(True))
                .group_by(User.building_role)
            )
        ).all()
    )
    counts = {"users": sum(int(count) for count in by_role.values())}
    counts |= {name: int(by_role.get(role, 0)) for role, name in STAFF_ROLE_NAMES.items()}
    counts["apartments"] = int(
        await session.scalar(
            select(func.count(Apartment.id)).where(Apartment.kind == ObjectKind.APARTMENT)
        )
        or 0
    )
    counts["apartments_with_members"] = int(
        await session.scalar(
            select(func.count(func.distinct(ApartmentMembership.apartment_id)))
            .join(Apartment, Apartment.id == ApartmentMembership.apartment_id)
            .join(User, and_(User.id == ApartmentMembership.user_id, User.is_active.is_(True)))
            .where(Apartment.kind == ObjectKind.APARTMENT, ApartmentMembership.ended_at.is_(None))
        )
        or 0
    )
    return counts
