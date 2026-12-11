"""Estimating the missing readings of a period in the board's review (docs/API.md section 3)."""

import uuid
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.event_bus import EventOutbox
from src.core.exceptions import DomainError
from src.modules.meters.models import MeterDevice, MeterReading, ReadingPeriod
from src.modules.meters.policies import calculate_rolling_average_delta
from src.modules.meters.schemas import (
    METER_VALUE_MAX,
    EstimatedReading,
    EstimateResponse,
    PeriodStatus,
    PreviousOrigin,
    ReadingSource,
    canonical_meter_value,
)
from src.modules.meters.service.common import NO_HISTORY_AVERAGE
from src.modules.meters.service.store import ReadingStore
from src.modules.property.schemas import CurrentUserDTO

ESTIMATE_REASON = "3-month avg estimate"


class ReadingEstimateService:
    """The board's estimates of the missing readings during the review."""

    def __init__(self, session: AsyncSession, outbox: EventOutbox | None = None) -> None:
        self.session = session
        self.store = ReadingStore(session, outbox)

    async def estimate_missing(self, user: CurrentUserDTO, period_code: str) -> EstimateResponse:
        self.store.writer_outbox()  # before any change
        period = await self.store.period(user.building_id, period_code, lock="update")
        if period.status != PeriodStatus.REVIEW_BY_BOARD:
            raise DomainError(
                status_code=409,
                error_code="PERIOD_NOT_IN_REVIEW",
                message="Missing readings can only be estimated during the board review.",
                extra={"period_status": PeriodStatus(period.status).value},
            )
        estimated = []
        skipped_without_start: list[uuid.UUID] = []
        meters = await self._meters_to_estimate(user.building_id, period)
        # Two queries for all meters, not three per meter while every meter is locked (M-14).
        previous = await self.store.previous_of_meters(meters, period)
        deltas = await self.store.history_deltas_of_meters([meter.id for meter in meters], period)
        for meter in meters:
            reading = self._estimate(meter, period, previous[meter.id], deltas[meter.id])
            if reading is None:
                # Nothing to estimate from: its first reading starts the meter (epic E13 R3b).
                skipped_without_start.append(meter.id)
                continue
            estimated.append((reading, meter))
        # The readings first, then their log rows (a foreign key to them): two flushes in this
        # order, never left to how SQLAlchemy sorts unrelated mappers.
        await self.session.flush()
        for reading, _ in estimated:
            self.store.log_change(
                reading, None, ReadingSource.AUTO_ESTIMATED, user.id, ESTIMATE_REASON
            )
        await self.session.flush()
        for reading, meter in estimated:
            self.store.add_submitted_event(reading, meter, period)

        return EstimateResponse(
            period_code=period.period_code,
            estimated_count=len(estimated),
            estimated=[
                EstimatedReading(
                    reading_id=reading.id,
                    meter_id=meter.id,
                    apartment_id=meter.apartment_id,
                    value=reading.value,
                    consumption_delta=reading.consumption_delta,
                )
                for reading, meter in estimated
            ],
            skipped_without_start=skipped_without_start,
        )

    async def _meters_to_estimate(
        self, building_id: uuid.UUID, period: ReadingPeriod
    ) -> list[MeterDevice]:
        """The active apartment meters without a reading for the period, locked in id order.

        A later reading's consumption already covers this month (its previous_value is the
        reading before this period): an estimate there would count the month twice.
        """
        meters = await self.session.scalars(
            select(MeterDevice)
            .where(
                MeterDevice.building_id == building_id,
                MeterDevice.apartment_id.is_not(None),
                MeterDevice.is_active.is_(True),
            )
            .order_by(MeterDevice.id)
            .with_for_update()
        )
        with_reading = set(
            await self.session.scalars(
                select(MeterReading.meter_id).where(MeterReading.period_id == period.id)
            )
        )
        with_later_reading = set(
            await self.session.scalars(
                select(MeterReading.meter_id)
                .join(ReadingPeriod, ReadingPeriod.id == MeterReading.period_id)
                .where(
                    MeterReading.building_id == building_id,
                    ReadingPeriod.period_code > period.period_code,
                )
            )
        )
        return [m for m in meters if m.id not in with_reading | with_later_reading]

    def _estimate(
        self,
        meter: MeterDevice,
        period: ReadingPeriod,
        previous: tuple[Decimal | None, PreviousOrigin | None],
        history: list[Decimal],
    ) -> MeterReading | None:
        """The meter's estimated reading of the period (its start plus the rolling average),
        added to the session; None for a meter without a start."""
        previous_value, origin = previous
        if previous_value is None:
            return None
        average = calculate_rolling_average_delta(history, NO_HISTORY_AVERAGE)
        if previous_value + average > METER_VALUE_MAX:
            raise DomainError(
                status_code=422,
                error_code="ESTIMATE_OUT_OF_RANGE",
                message="The estimate does not fit NUMERIC(12, 3); enter this reading by hand.",
                extra={"meter_id": str(meter.id)},
            )
        reading = MeterReading(
            building_id=meter.building_id,
            meter_id=meter.id,
            period_id=period.id,
            value=canonical_meter_value(previous_value + average),
            previous_value=previous_value,
            previous_origin=origin,
            consumption_delta=average,
            source=ReadingSource.AUTO_ESTIMATED,
            is_anomaly_confirmed=False,
            submitted_by_user_id=None,
        )
        self.session.add(reading)
        return reading
