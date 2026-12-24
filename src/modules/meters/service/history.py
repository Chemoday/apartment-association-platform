"""Past readings and consumption (docs/API.md section 3, epic E8) and the audit trail."""

import uuid
from decimal import Decimal

from sqlalchemy import ColumnElement, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.exceptions import not_found
from src.modules.meters.models import MeterDevice, MeterReading, MeterReadingLog, ReadingPeriod
from src.modules.meters.policies import (
    average_per_apartment,
    consumption_per_area,
    total_consumption,
)
from src.modules.meters.schemas import (
    APARTMENT_HISTORY_PERIODS,
    ApartmentConsumptionMonth,
    ApartmentConsumptionResponse,
    ApartmentConsumptionSeries,
    ApartmentMeterHistory,
    ApartmentReading,
    ApartmentReadingsResponse,
    BuildingConsumptionMonth,
    BuildingConsumptionResponse,
    BuildingConsumptionSeries,
    HistoryEntry,
    MeterUnit,
    PreviousOrigin,
    ReadingHistoryResponse,
    ReadingSource,
    ResourceType,
)
from src.modules.meters.service.common import (
    STAFF_VIEW_ROLES,
    first_period_for,
    instance_timezone,
    period_dto,
    sees_period,
)
from src.modules.property.schemas import ApartmentRefDTO, CurrentUserDTO
from src.modules.property.service import AuthorBadgeService, BuildingService


class ReadingHistoryService:
    """Past readings: an apartment's history and consumption, the building's, the audit."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.badges = AuthorBadgeService(session)
        self.buildings = BuildingService(session)
        self.timezone = instance_timezone()

    async def get_apartment_readings(
        self, user: CurrentUserDTO, apartment_id: uuid.UUID
    ) -> ApartmentReadingsResponse:
        """The latest periods of the building and the apartment's readings in them.

        Staff see every apartment of the building and every period; a member only their own
        object, from the month before their membership started (epic E16, decision 9).
        """
        apartment = await self._visible_apartment(user, apartment_id)
        periods = list(
            await self.session.scalars(
                select(ReadingPeriod)
                .where(
                    ReadingPeriod.building_id == user.building_id,
                    *self._from_first(user, apartment_id),
                )
                .order_by(ReadingPeriod.period_code.desc())
                .limit(APARTMENT_HISTORY_PERIODS)
            )
        )
        codes = {period.id: period.period_code for period in periods}
        rows = (
            await self.session.execute(
                select(MeterReading)
                .join(MeterDevice, MeterDevice.id == MeterReading.meter_id)
                .where(
                    MeterDevice.apartment_id == apartment_id,
                    MeterReading.building_id == user.building_id,
                    MeterReading.period_id.in_(list(codes)),
                )
            )
        ).scalars()
        readings: dict[uuid.UUID, list[MeterReading]] = {}
        for reading in rows:
            readings.setdefault(reading.meter_id, []).append(reading)

        # Active meters, plus replaced ones that still have a reading in these periods.
        meters = await self.session.scalars(
            select(MeterDevice)
            .where(
                MeterDevice.apartment_id == apartment_id,
                MeterDevice.building_id == user.building_id,
                MeterDevice.is_active.is_(True) | MeterDevice.id.in_(list(readings)),
            )
            .order_by(MeterDevice.resource_type, MeterDevice.location_label, MeterDevice.id)
        )
        return ApartmentReadingsResponse(
            apartment_id=apartment_id,
            apartment_number=apartment.number,
            apartment_kind=apartment.kind,
            periods=[period_dto(period) for period in periods],
            meters=[
                ApartmentMeterHistory(
                    meter_id=meter.id,
                    resource_type=meter.resource_type,
                    serial_number=meter.serial_number,
                    location_label=meter.location_label,
                    unit=meter.unit,
                    is_active=meter.is_active,
                    readings=[
                        ApartmentReading(
                            period_code=codes[reading.period_id],
                            reading_id=reading.id,
                            value=reading.value,
                            consumption_delta=reading.consumption_delta,
                            source=reading.source,
                            is_anomaly_confirmed=reading.is_anomaly_confirmed,
                            previous_origin=reading.previous_origin,
                        )
                        for reading in sorted(
                            readings.get(meter.id, []),
                            key=lambda reading: codes[reading.period_id],
                            reverse=True,
                        )
                    ],
                )
                for meter in meters
            ],
        )

    async def _visible_apartment(
        self, user: CurrentUserDTO, apartment_id: uuid.UUID
    ) -> ApartmentRefDTO:
        """Staff see every apartment of the building, a resident only their own; else 404."""
        apartment = await self.buildings.apartment_ref(apartment_id)
        visible = (
            apartment is not None
            and apartment.building_id == user.building_id
            and (user.building_role in STAFF_VIEW_ROLES or user.membership_for(apartment_id))
        )
        if apartment is None or not visible:
            raise not_found("APARTMENT_NOT_FOUND", "No such apartment.")
        return apartment

    def _from_first(self, user: CurrentUserDTO, apartment_id: uuid.UUID) -> list[ColumnElement]:
        first = first_period_for(user, apartment_id, self.timezone)
        return [] if first is None else [ReadingPeriod.period_code >= first]

    async def _latest_periods(
        self, building_id: uuid.UUID, months: int, conditions: list[ColumnElement] | None = None
    ) -> list[ReadingPeriod]:
        """The building's latest periods (those the conditions allow), oldest first."""
        latest = await self.session.scalars(
            select(ReadingPeriod)
            .where(ReadingPeriod.building_id == building_id, *(conditions or []))
            .order_by(ReadingPeriod.period_code.desc())
            .limit(months)
        )
        return list(reversed(list(latest)))

    async def _meter_kinds(
        self, building_id: uuid.UUID, apartment_id: uuid.UUID | None
    ) -> set[tuple[ResourceType, MeterUnit]]:
        """Resource types and units of the active apartment meters (one apartment, or all)."""
        statement = select(MeterDevice.resource_type, MeterDevice.unit).where(
            MeterDevice.building_id == building_id,
            MeterDevice.is_active.is_(True),
            MeterDevice.apartment_id.is_not(None)
            if apartment_id is None
            else MeterDevice.apartment_id == apartment_id,
        )
        return {(row[0], row[1]) for row in await self.session.execute(statement.distinct())}

    async def get_apartment_consumption(
        self, user: CurrentUserDTO, apartment_id: uuid.UUID, months: int
    ) -> ApartmentConsumptionResponse:
        """One apartment's consumption per month and resource type; rights as its readings."""
        apartment = await self._visible_apartment(user, apartment_id)
        periods = await self._latest_periods(
            user.building_id, months, self._from_first(user, apartment_id)
        )
        rows = (
            await self.session.execute(
                select(
                    MeterReading.period_id,
                    MeterDevice.resource_type,
                    MeterDevice.unit,
                    MeterReading.consumption_delta,
                    MeterReading.source,
                )
                .join(MeterDevice, MeterDevice.id == MeterReading.meter_id)
                .where(
                    MeterDevice.apartment_id == apartment_id,
                    MeterReading.building_id == user.building_id,
                    MeterReading.period_id.in_([period.id for period in periods]),
                    # A start has no consumption: the month counts as without a reading.
                    MeterReading.previous_origin != PreviousOrigin.START,
                )
            )
        ).all()
        deltas: dict[tuple[ResourceType, MeterUnit, uuid.UUID], list[Decimal]] = {}
        estimated: set[tuple[ResourceType, MeterUnit, uuid.UUID]] = set()
        for period_id, resource_type, unit, delta, source in rows:
            key = (resource_type, unit, period_id)
            deltas.setdefault(key, []).append(delta)
            if source == ReadingSource.AUTO_ESTIMATED:
                estimated.add(key)
        kinds = await self._meter_kinds(user.building_id, apartment_id)
        kinds |= {(resource_type, unit) for resource_type, unit, _ in deltas}
        return ApartmentConsumptionResponse(
            apartment_id=apartment_id,
            apartment_number=apartment.number,
            apartment_kind=apartment.kind,
            periods=[period_dto(period) for period in periods],
            resources=[
                ApartmentConsumptionSeries(
                    resource_type=resource_type,
                    unit=unit,
                    months=[
                        ApartmentConsumptionMonth(
                            period_code=period.period_code,
                            consumption=(total_consumption(deltas[key]) if key in deltas else None),
                            estimated=key in estimated,
                        )
                        for period in periods
                        for key in [(resource_type, unit, period.id)]
                    ],
                )
                for resource_type, unit in sorted(kinds)
            ],
        )

    async def get_building_consumption(
        self, user: CurrentUserDTO, months: int
    ) -> BuildingConsumptionResponse:
        """Totals and averages of the apartment meters per month (staff; masters left out)."""
        periods = await self._latest_periods(user.building_id, months)
        rows = (
            await self.session.execute(
                select(
                    MeterReading.period_id,
                    MeterDevice.apartment_id,
                    MeterDevice.resource_type,
                    MeterDevice.unit,
                    MeterReading.consumption_delta,
                    MeterReading.source,
                )
                .join(MeterDevice, MeterDevice.id == MeterReading.meter_id)
                .where(
                    MeterDevice.apartment_id.is_not(None),
                    MeterReading.building_id == user.building_id,
                    MeterReading.period_id.in_([period.id for period in periods]),
                    # A start has no consumption: that apartment is not counted for the month.
                    MeterReading.previous_origin != PreviousOrigin.START,
                )
            )
        ).all()
        areas = await self.buildings.apartment_areas(user.building_id)
        deltas: dict[tuple[ResourceType, MeterUnit, uuid.UUID], list[Decimal]] = {}
        # Only objects with an area count per m2, in the consumption and the area alike.
        area_deltas: dict[tuple[ResourceType, MeterUnit, uuid.UUID], list[Decimal]] = {}
        apartments: dict[tuple[ResourceType, MeterUnit, uuid.UUID], set[uuid.UUID]] = {}
        estimates: dict[tuple[ResourceType, MeterUnit, uuid.UUID], int] = {}
        for period_id, apartment_id, resource_type, unit, delta, source in rows:
            key = (resource_type, unit, period_id)
            deltas.setdefault(key, []).append(delta)
            if apartment_id in areas:
                area_deltas.setdefault(key, []).append(delta)
            apartments.setdefault(key, set()).add(apartment_id)
            if source == ReadingSource.AUTO_ESTIMATED:
                estimates[key] = estimates.get(key, 0) + 1
        kinds = await self._meter_kinds(user.building_id, None)
        kinds |= {(resource_type, unit) for resource_type, unit, _ in deltas}

        def month(
            key: tuple[ResourceType, MeterUnit, uuid.UUID], code: str
        ) -> BuildingConsumptionMonth:
            counted = apartments.get(key, set())
            total = total_consumption(deltas.get(key, []))
            with_area = [apartment for apartment in counted if apartment in areas]
            area = sum((areas[apartment] for apartment in with_area), Decimal(0))
            return BuildingConsumptionMonth(
                period_code=code,
                total=total if counted else None,
                apartments_counted=len(counted),
                average_per_apartment=average_per_apartment(total, len(counted)),
                average_per_m2=(
                    consumption_per_area(total_consumption(area_deltas.get(key, [])), area)
                    if with_area
                    else None
                ),
                estimated_readings=estimates.get(key, 0),
            )

        return BuildingConsumptionResponse(
            periods=[period_dto(period) for period in periods],
            resources=[
                BuildingConsumptionSeries(
                    resource_type=resource_type,
                    unit=unit,
                    months=[
                        month((resource_type, unit, period.id), period.period_code)
                        for period in periods
                    ],
                )
                for resource_type, unit in sorted(kinds)
            ],
        )

    async def get_history(
        self, user: CurrentUserDTO, reading_id: uuid.UUID, limit: int = 50, offset: int = 0
    ) -> ReadingHistoryResponse:
        """One page of the changes of a reading, oldest first, and how many there are (task 018:
        the log only grows, so it is never returned whole)."""
        row = (
            await self.session.execute(
                select(MeterReading.meter_id, MeterDevice.apartment_id, ReadingPeriod.period_code)
                .join(MeterDevice, MeterDevice.id == MeterReading.meter_id)
                .join(ReadingPeriod, ReadingPeriod.id == MeterReading.period_id)
                .where(MeterReading.id == reading_id, MeterReading.building_id == user.building_id)
            )
        ).one_or_none()
        visible = row is not None and (
            user.building_role in STAFF_VIEW_ROLES
            or (
                row.apartment_id is not None
                and user.membership_for(row.apartment_id) is not None
                and sees_period(user, row.apartment_id, row.period_code, self.timezone)
            )
        )
        if not visible:
            raise not_found("READING_NOT_FOUND", "Reading not found.")

        total = int(
            await self.session.scalar(
                select(func.count())
                .select_from(MeterReadingLog)
                .where(MeterReadingLog.reading_id == reading_id)
            )
            or 0
        )
        logs = list(
            await self.session.scalars(
                select(MeterReadingLog)
                .where(MeterReadingLog.reading_id == reading_id)
                .order_by(MeterReadingLog.changed_at, MeterReadingLog.id)
                .limit(limit)
                .offset(offset)
            )
        )

        # Residents are shown in their apartment's context; board actions and estimates without
        # one, so a chairman never appears as if living in that apartment.
        def author_key(log: MeterReadingLog) -> tuple[uuid.UUID, uuid.UUID | None]:
            context = row.apartment_id if log.source == ReadingSource.RESIDENT else None
            return (log.changed_by_user_id, context)

        badges = await self.badges.get_masked_author_badges(
            author_key(log) for log in logs if log.changed_by_user_id is not None
        )
        return ReadingHistoryResponse(
            reading_id=reading_id,
            meter_id=row.meter_id,
            period_code=row.period_code,
            entries=[
                HistoryEntry(
                    changed_at=log.changed_at,
                    old_value=log.old_value,
                    new_value=log.new_value,
                    source=log.source,
                    reason=log.reason,
                    changed_by=badges[author_key(log)] if log.changed_by_user_id else None,
                )
                for log in logs
            ],
            total=total,
        )
