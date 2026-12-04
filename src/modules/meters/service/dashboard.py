"""The resident's meters screen (GET /readings/my-dashboard)."""

import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.modules.meters.models import MeterDevice, MeterReading, ReadingPeriod
from src.modules.meters.policies import (
    SubmissionTarget,
    period_code_of,
    previous_period_code,
    rolling_average_delta,
)
from src.modules.meters.schemas import (
    DashboardApartment,
    DashboardMeter,
    DashboardResponse,
    NextSubmission,
    PeriodStatus,
)
from src.modules.meters.service.common import (
    MeterHistories,
    first_period_for,
    period_dto,
    summary,
)
from src.modules.meters.service.store import ReadingStore
from src.modules.property.schemas import CurrentUserDTO


class ReadingDashboardService:
    """The resident's meters screen: what to submit, and the recent readings."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.store = ReadingStore(session)

    async def get_dashboard(
        self, user: CurrentUserDTO, period_code: str | None
    ) -> DashboardResponse:
        apartment_ids = [m.apartment_id for m in user.memberships]
        meters = list(
            await self.session.scalars(
                select(MeterDevice)
                .where(
                    MeterDevice.building_id == user.building_id,
                    MeterDevice.apartment_id.in_(apartment_ids),
                    MeterDevice.is_active.is_(True),
                )
                .order_by(MeterDevice.resource_type, MeterDevice.location_label)
            )
        )
        # Where each meter's next reading goes, for the apartments the user may submit for.
        now = self.store.now()
        submitters = {m.apartment_id for m in user.memberships if m.can_submit_readings}
        # A target is always the previous or the current month: both come with one query.
        recent = await self._recent_periods(user.building_id, now)
        targets = await self.store.targets(
            user.building_id, [m.id for m in meters if m.apartment_id in submitters], now, recent
        )
        target_periods = {
            code: recent[code]
            for code in {t.period_code for t in targets.values()}
            if code in recent
        }

        if period_code is not None:
            period = await self.store.period(user.building_id, period_code)
        else:
            # The previous month while something is still to be submitted for it, else the
            # current month; else the latest period residents can submit to, else the latest.
            final = next((t for t in targets.values() if t.final), None)
            current = period_code_of(now.astimezone(self.store.timezone).date())
            period = target_periods.get(final.period_code if final else current)
            if period is None:
                period = await self.session.scalar(
                    select(ReadingPeriod)
                    .where(ReadingPeriod.building_id == user.building_id)
                    .order_by(
                        (ReadingPeriod.status == PeriodStatus.OPEN_FOR_RESIDENTS).desc(),
                        ReadingPeriod.period_code.desc(),
                    )
                    .limit(1)
                )
        # Only the user's meters: the readings of the whole building are not needed here.
        meter_ids = [meter.id for meter in meters]
        readings = await self.store.readings_by_meter(period, meter_ids) if period else {}
        # The form of each meter works against its own target period, which may differ from the
        # period shown (one meter still due for last month, another already for this one).
        target_readings = {
            code: readings
            if period is not None and code == period.period_code
            else await self.store.readings_by_meter(target_period, meter_ids)
            for code, target_period in target_periods.items()
        }
        histories = await self.store.meter_histories(meter_ids)

        apartments = []
        for membership in user.memberships:
            # Epic E16, decision 9: a member sees nothing of the periods before their first one,
            # and the hints count only the periods they see.
            first = first_period_for(user, membership.apartment_id, self.store.timezone)
            hidden = period is not None and first is not None and period.period_code < first
            dashboard_meters = []
            for meter in (m for m in meters if m.apartment_id == membership.apartment_id):
                reading = None if hidden else readings.get(meter.id)
                known = histories.previous_value(meter, period)
                if hidden:
                    previous_value = None
                elif reading is not None:
                    previous_value = reading.previous_value
                else:
                    previous_value = known
                dashboard_meters.append(
                    DashboardMeter(
                        meter_id=meter.id,
                        resource_type=meter.resource_type,
                        serial_number=meter.serial_number,
                        location_label=meter.location_label,
                        unit=meter.unit,
                        previous_value=previous_value,
                        # A fact about the meter (whether it has a start), not a reading.
                        needs_start=known is None,
                        **self._consumption_hints(
                            meter, None if hidden else period, histories, first
                        ),
                        reading=summary(reading) if reading is not None else None,
                        next_submission=self._next_submission(
                            meter,
                            targets.get(meter.id),
                            target_periods,
                            target_readings,
                            histories,
                            first,
                        ),
                    )
                )
            apartments.append(
                DashboardApartment(
                    apartment_id=membership.apartment_id,
                    apartment_number=membership.apartment_number,
                    apartment_kind=membership.apartment_kind,
                    can_submit_readings=membership.can_submit_readings,
                    meters=dashboard_meters,
                )
            )
        return DashboardResponse(
            period=period_dto(period) if period else None, apartments=apartments
        )

    @staticmethod
    def _next_submission(
        meter: MeterDevice,
        target: SubmissionTarget | None,
        periods: dict[str, ReadingPeriod],
        readings: dict[str, dict[uuid.UUID, MeterReading]],
        histories: MeterHistories,
        first: str | None,
    ) -> NextSubmission | None:
        """What the meter's form needs, computed against its target period; None when nothing
        can be submitted (no right, the period does not exist yet or is not open)."""
        period = periods.get(target.period_code) if target is not None else None
        if period is None or period.status != PeriodStatus.OPEN_FOR_RESIDENTS:
            return None
        reading = readings[period.period_code].get(meter.id)
        known = histories.previous_value(meter, period)
        return NextSubmission(
            period_code=period.period_code,
            due_date=period.due_date,
            final=target.final,
            previous_value=reading.previous_value if reading is not None else known,
            needs_start=known is None,
            average_delta=rolling_average_delta(histories.history_deltas(meter.id, period, first)),
            reading=summary(reading) if reading is not None else None,
        )

    @staticmethod
    def _consumption_hints(
        meter: MeterDevice,
        period: ReadingPeriod | None,
        histories: MeterHistories,
        first: str | None,
    ) -> dict[str, Decimal | None]:
        if period is None:
            return {"average_delta": None, "previous_delta": None}
        return {
            "average_delta": rolling_average_delta(
                histories.history_deltas(meter.id, period, first)
            ),
            "previous_delta": histories.previous_delta(meter.id, period, first),
        }

    async def _recent_periods(
        self, building_id: uuid.UUID, now: datetime
    ) -> dict[str, ReadingPeriod]:
        """The periods of the previous and the current local month that exist, by code."""
        current = period_code_of(now.astimezone(self.store.timezone).date())
        periods = await self.session.scalars(
            select(ReadingPeriod).where(
                ReadingPeriod.building_id == building_id,
                ReadingPeriod.period_code.in_([previous_period_code(current), current]),
            )
        )
        return {period.period_code: period for period in periods}
