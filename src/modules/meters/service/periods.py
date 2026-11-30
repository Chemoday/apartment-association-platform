"""The reading periods and their lifecycle (docs/API.md section 3, docs/ARCHITECTURE.md 9)."""

import uuid
from datetime import datetime

from sqlalchemy import exists, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.event_bus import EventOutbox
from src.core.exceptions import DomainError
from src.modules.meters.events import ReadingPeriodOpened, ReadingPeriodStatusChanged
from src.modules.meters.models import MeterDevice, MeterReading, ReadingPeriod
from src.modules.meters.policies import (
    PERIOD_TRANSITIONS,
    can_transition_period,
    period_code_of,
    period_due_date,
)
from src.modules.meters.schemas import (
    DuePeriodRefDTO,
    PeriodListResponse,
    PeriodStatus,
    PeriodStatusUpdateResponse,
)
from src.modules.meters.service.common import period_dto
from src.modules.meters.service.store import ReadingStore
from src.modules.property.schemas import CurrentUserDTO


class ReadingPeriodService:
    """The monthly periods: opening, listing and their status (docs/API.md section 3)."""

    def __init__(self, session: AsyncSession, outbox: EventOutbox | None = None) -> None:
        self.session = session
        self.store = ReadingStore(session, outbox)

    async def open_periods_due_within(
        self, until: datetime, *, now: datetime
    ) -> list[DuePeriodRefDTO]:
        """Periods open for residents whose deadline is after `now` and not after `until`."""
        rows = await self.session.scalars(
            select(ReadingPeriod)
            .where(
                ReadingPeriod.status == PeriodStatus.OPEN_FOR_RESIDENTS,
                ReadingPeriod.due_date > now,
                ReadingPeriod.due_date <= until,
            )
            .order_by(ReadingPeriod.due_date, ReadingPeriod.id)
        )
        return [
            DuePeriodRefDTO(
                period_id=period.id,
                building_id=period.building_id,
                period_code=period.period_code,
                due_date=period.due_date,
            )
            for period in rows
        ]

    async def open_current_period(
        self, building_id: uuid.UUID, deadline_day: int, now: datetime
    ) -> uuid.UUID | None:
        """Opens the period of the local month of `now` (the period opener). Returns its id when
        this call inserted it, None when it already existed (another tick or process)."""
        period_code = period_code_of(now.astimezone(self.store.timezone).date())
        due_date = period_due_date(period_code, deadline_day, self.store.timezone.key)
        period_id = await self.session.scalar(
            insert(ReadingPeriod)
            .values(
                id=uuid.uuid4(),
                building_id=building_id,
                period_code=period_code,
                status=PeriodStatus.OPEN_FOR_RESIDENTS,
                due_date=due_date,
            )
            .on_conflict_do_nothing(index_elements=["building_id", "period_code"])
            .returning(ReadingPeriod.id)
        )
        if period_id is not None:
            self.store.writer_outbox().add(
                ReadingPeriodOpened(
                    period_id=period_id,
                    building_id=building_id,
                    period_code=period_code,
                    due_date=due_date,
                )
            )
        return period_id

    async def apartments_missing_readings(self, period_id: uuid.UUID) -> list[uuid.UUID]:
        """Apartments of the period's building with an active meter that has no reading in it."""
        period = await self.session.get(ReadingPeriod, period_id)
        if period is None:
            return []
        has_reading = exists().where(
            MeterReading.meter_id == MeterDevice.id, MeterReading.period_id == period_id
        )
        rows = await self.session.scalars(
            select(MeterDevice.apartment_id)
            .where(
                MeterDevice.building_id == period.building_id,
                MeterDevice.apartment_id.is_not(None),
                MeterDevice.is_active.is_(True),
                ~has_reading,
            )
            .distinct()
            .order_by(MeterDevice.apartment_id)
        )
        return [apartment_id for apartment_id in rows if apartment_id is not None]

    async def list_periods(self, user: CurrentUserDTO) -> PeriodListResponse:
        periods = await self.session.scalars(
            select(ReadingPeriod)
            .where(ReadingPeriod.building_id == user.building_id)
            .order_by(ReadingPeriod.period_code.desc())
        )
        return PeriodListResponse(periods=[period_dto(period) for period in periods])

    async def change_period_status(
        self, user: CurrentUserDTO, period_code: str, target: PeriodStatus
    ) -> PeriodStatusUpdateResponse:
        period = await self.store.period(user.building_id, period_code, lock="update")
        current = PeriodStatus(period.status)
        if not can_transition_period(current, target):
            raise DomainError(
                status_code=409,
                error_code="INVALID_PERIOD_TRANSITION",
                message=f"A period cannot go from {current.value} to {target.value}.",
                extra={
                    "current_status": current.value,
                    "requested_status": target.value,
                    "allowed_statuses": sorted(s.value for s in PERIOD_TRANSITIONS[current]),
                },
            )
        outbox = self.store.writer_outbox()
        period.status = target
        await self.session.flush()
        outbox.add(
            ReadingPeriodStatusChanged(
                period_id=period.id,
                building_id=period.building_id,
                period_code=period.period_code,
                old_status=current,
                new_status=target,
                changed_by_user_id=user.id,
            )
        )
        return PeriodStatusUpdateResponse(
            period_code=period.period_code, previous_status=current, status=target
        )
