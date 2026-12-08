"""Buildings and their objects: the building card, apartments, apartment cards for the board,
references and locks, reading deadlines, and creating the first building."""

import uuid
from collections.abc import Iterable
from decimal import Decimal

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.exceptions import DomainError, not_found
from src.core.instance import is_real_installation
from src.modules.property.models import (
    Apartment,
    ApartmentMembership,
    Building,
    BuildingRegistryRecord,
    User,
)
from src.modules.property.registry import load_block
from src.modules.property.schemas import (
    ApartmentCard,
    ApartmentDTO,
    ApartmentListResponse,
    ApartmentRefDTO,
    ApartmentSummary,
    BuildingResponse,
    CardResident,
    CurrentUserDTO,
    NewApartment,
    NewBuilding,
    ObjectKind,
    ObjectRef,
    RelationType,
)
from src.modules.property.service.common import ACTIVE_MEMBERSHIP, APARTMENT_ORDER, RELATION_ORDER

# Serializes create_first_building, so two runs at once create one building.
FIRST_BUILDING_LOCK_KEY = 7_202_611_002


class BuildingService:
    """The building, its objects and the board's apartment cards."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_building(self, current_user: CurrentUserDTO) -> BuildingResponse:
        building = await self.session.get_one(Building, current_user.building_id)
        # The counts and the heated area are of the apartments only (epic E14).
        apartment_count, entrance_count, area = (
            await self.session.execute(
                select(
                    func.count(Apartment.id),
                    func.count(Apartment.entrance.distinct()),
                    func.coalesce(func.sum(Apartment.area_m2), 0),
                ).where(
                    Apartment.building_id == building.id, Apartment.kind == ObjectKind.APARTMENT
                )
            )
        ).one()
        per_kind = dict(
            (
                await self.session.execute(
                    select(Apartment.kind, func.count(Apartment.id))
                    .where(Apartment.building_id == building.id)
                    .group_by(Apartment.kind)
                )
            ).all()
        )
        return BuildingResponse(
            building_id=building.id,
            name=building.name,
            registry_code=building.registry_code,
            address=building.address,
            country_code=building.country_code,
            reading_deadline_day=building.reading_deadline_day,
            apartment_count=apartment_count,
            entrance_count=entrance_count,
            heated_area_m2=Decimal(area),
            object_counts={kind: per_kind.get(kind, 0) for kind in ObjectKind},
            registry_facts=load_block(
                await self.session.scalar(
                    select(BuildingRegistryRecord.accepted).where(
                        BuildingRegistryRecord.building_id == building.id
                    )
                )
            ),
        )

    async def list_apartment_cards(self, current_user: CurrentUserDTO) -> ApartmentListResponse:
        apartments = list(
            await self.session.scalars(
                select(Apartment)
                .where(Apartment.building_id == current_user.building_id)
                .order_by(*APARTMENT_ORDER)
            )
        )
        members = await self._card_residents([apartment.id for apartment in apartments])
        return ApartmentListResponse(
            apartments=[
                _apartment_summary(apartment, members.get(apartment.id, []))
                for apartment in apartments
            ]
        )

    async def get_apartment_card(
        self, current_user: CurrentUserDTO, apartment_id: uuid.UUID
    ) -> ApartmentCard:
        apartment = await self.session.scalar(
            select(Apartment).where(
                Apartment.id == apartment_id, Apartment.building_id == current_user.building_id
            )
        )
        if apartment is None:
            raise not_found("APARTMENT_NOT_FOUND", "No such apartment.")
        residents = (await self._card_residents([apartment.id])).get(apartment.id, [])
        summary = _apartment_summary(apartment, residents)
        return ApartmentCard(**summary.model_dump(), residents=residents)

    async def _card_residents(
        self, apartment_ids: list[uuid.UUID]
    ) -> dict[uuid.UUID, list[CardResident]]:
        """Active memberships of active accounts per apartment: owners, tenants, then family,
        each by start (the same people GET /property/me and the residents list count)."""
        if not apartment_ids:
            return {}
        rows = (
            await self.session.execute(
                select(
                    ApartmentMembership.apartment_id,
                    ApartmentMembership.relation_type,
                    ApartmentMembership.started_at,
                )
                .join(Apartment, Apartment.id == ApartmentMembership.apartment_id)
                .join(User, User.id == ApartmentMembership.user_id)
                .where(
                    ApartmentMembership.apartment_id.in_(apartment_ids),
                    ACTIVE_MEMBERSHIP,
                    User.is_active.is_(True),
                    Apartment.building_id == User.building_id,
                )
                .order_by(ApartmentMembership.started_at, ApartmentMembership.id)
            )
        ).all()
        result: dict[uuid.UUID, list[CardResident]] = {}
        for apartment_id, relation_type, started_at in rows:
            result.setdefault(apartment_id, []).append(
                CardResident(relation_type=relation_type, since=started_at)
            )
        for residents in result.values():
            # Stable sort: within a relation the order by start (then id) stays.
            residents.sort(key=lambda resident: RELATION_ORDER.index(resident.relation_type))
        return result

    async def list_apartments(self, building_id: uuid.UUID) -> list[ApartmentDTO]:
        """All apartments of a building, by entrance and natural apartment number."""
        apartments = await self.session.scalars(
            select(Apartment).where(Apartment.building_id == building_id).order_by(*APARTMENT_ORDER)
        )
        return [
            ApartmentDTO(id=a.id, kind=a.kind, number=a.number, entrance=a.entrance, floor=a.floor)
            for a in apartments
        ]

    async def apartment_areas(self, building_id: uuid.UUID) -> dict[uuid.UUID, Decimal]:
        """The recorded area (m2) of each object of a building that has one, for consumption per
        m2 (a parking space may have none)."""
        rows = await self.session.execute(
            select(Apartment.id, Apartment.area_m2).where(
                Apartment.building_id == building_id, Apartment.area_m2.is_not(None)
            )
        )
        return {apartment_id: area for apartment_id, area in rows}

    async def create_first_building(self, building: NewBuilding) -> uuid.UUID:
        """The building of a new installation (operator command create-building). The caller
        commits. Refuses, writing nothing, unless the installation marker says a real
        installation (src/core/instance/; never a building in a demo, where anyone can act as
        its chairman, and the seed skips a real one) and the installation has no building yet."""
        await self.session.execute(select(func.pg_advisory_xact_lock(FIRST_BUILDING_LOCK_KEY)))
        if not await is_real_installation(self.session):
            raise DomainError(409, "NOT_A_REAL_INSTALLATION", "Not a real installation.")
        if await self.session.scalar(select(Building.id).limit(1)) is not None:
            raise DomainError(409, "BUILDING_EXISTS", "The installation already has a building.")
        row = Building(
            name=building.name,
            address=building.address,
            country_code=building.country_code,
            registry_code=building.registry_code,
            reading_deadline_day=building.reading_deadline_day,
        )
        self.session.add(row)
        await self.session.flush()
        return row.id

    async def building_country(self, building_id: uuid.UUID) -> str:
        """The building's country code (system-level; the filling core picks its register)."""
        return await self.session.scalar(
            select(Building.country_code).where(Building.id == building_id)
        )

    async def has_apartments(self, building_id: uuid.UUID) -> bool:
        """Whether the building has any apartment (the filling core fills a new one once)."""
        found = await self.session.scalar(
            select(Apartment.id).where(Apartment.building_id == building_id).limit(1)
        )
        return found is not None

    async def create_apartments(
        self, building_id: uuid.UUID, apartments: Iterable[NewApartment]
    ) -> dict[ObjectRef, uuid.UUID]:
        """Apartments of a new building, checked by the filling core (src/app/filling, epic
        E13 R3); returns their ids by kind and number (a number repeats across kinds). The
        caller commits."""
        rows = [
            Apartment(
                building_id=building_id,
                kind=apartment.kind,
                number=apartment.number,
                entrance=apartment.entrance,
                floor=apartment.floor,
                area_m2=apartment.area_m2,
            )
            for apartment in apartments
        ]
        self.session.add_all(rows)
        await self.session.flush()
        return {ObjectRef(row.kind, row.number): row.id for row in rows}

    async def building_ids(self) -> list[uuid.UUID]:
        """Every building of the installation (one per installation today; the operator
        command of the first chairman needs it)."""
        return list(await self.session.scalars(select(Building.id).order_by(Building.id)))

    async def installation_building_id(self) -> uuid.UUID | None:
        """The installation's building (one per installation today, BACKLOG B-1); None before
        it is created. The one place that picks it, for the pages without sign-in and the
        filling of the building."""
        return await self.session.scalar(select(Building.id).order_by(Building.id).limit(1))

    async def building_name(self, building_id: uuid.UUID) -> str | None:
        """The association's name (the join page and sheets of E13 R4c); None for no building."""
        return await self.session.scalar(select(Building.name).where(Building.id == building_id))

    async def reading_deadlines(self) -> dict[uuid.UUID, int]:
        """Every building's `reading_deadline_day`, for the meters period opener (system-level)."""
        rows = await self.session.execute(
            select(Building.id, Building.reading_deadline_day).order_by(Building.id)
        )
        return {building_id: day for building_id, day in rows}

    async def apartment_by_ref(
        self, building_id: uuid.UUID, kind: ObjectKind, number: str
    ) -> ApartmentRefDTO | None:
        """The object of the building with this kind and number, or None (a number alone names
        no object: it repeats across kinds)."""
        apartment = await self.session.scalar(
            select(Apartment).where(
                Apartment.building_id == building_id,
                Apartment.kind == kind,
                Apartment.number == number,
            )
        )
        return self._apartment_ref(apartment)

    async def apartment_ref(self, apartment_id: uuid.UUID) -> ApartmentRefDTO | None:
        return self._apartment_ref(await self.session.get(Apartment, apartment_id))

    async def lock_apartment(self, apartment_id: uuid.UUID) -> None:
        """Hold the apartment's row for this transaction (the tenant limit under concurrency)."""
        await self.session.execute(
            select(Apartment.id).where(Apartment.id == apartment_id).with_for_update()
        )

    @staticmethod
    def _apartment_ref(apartment: Apartment | None) -> ApartmentRefDTO | None:
        if apartment is None:
            return None
        return ApartmentRefDTO(
            apartment_id=apartment.id,
            building_id=apartment.building_id,
            kind=apartment.kind,
            number=apartment.number,
        )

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


def _apartment_summary(apartment: Apartment, residents: list[CardResident]) -> ApartmentSummary:
    def count(relation: RelationType) -> int:
        return sum(1 for resident in residents if resident.relation_type == relation)

    return ApartmentSummary(
        apartment_id=apartment.id,
        apartment_number=apartment.number,
        apartment_kind=apartment.kind,
        entrance=apartment.entrance,
        floor=apartment.floor,
        area_m2=apartment.area_m2,
        owner_count=count(RelationType.OWNER),
        tenant_count=count(RelationType.TENANT),
        resident_count=count(RelationType.RESIDENT),
    )
