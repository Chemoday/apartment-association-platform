"""The store the meters services share (private to module meters): periods and their locks,
targets, the batched histories, the audit row, the reading event and the clock the tests set."""

import uuid
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.event_bus import EventOutbox
from src.core.exceptions import not_found
from src.modules.meters.events import MeterReadingSubmitted
from src.modules.meters.models import MeterDevice, MeterReading, MeterReadingLog, ReadingPeriod
from src.modules.meters.policies import (
    PreviousPeriod,
    SubmissionTarget,
    period_code_of,
    previous_period_code,
    submission_target,
)
from src.modules.meters.schemas import (
    PeriodStatus,
    PreviousOrigin,
    ReadingSource,
)
from src.modules.meters.service.common import (
    HISTORY_SOURCES,
    MeterHistories,
    PastReading,
    instance_timezone,
)


def _now() -> datetime:
    """The current time; tests replace it (the month of a reading depends on it)."""
    return datetime.now(UTC)


class ReadingStore:
    """What two or more meters services share: periods and their locks, targets, histories,
    the audit row, the event and the clock."""

    def __init__(self, session: AsyncSession, outbox: EventOutbox | None = None) -> None:
        self.session = session
        self._outbox = outbox
        self.timezone = instance_timezone()

    def now(self) -> datetime:
        """The clock of the meters services (the tests set `_now` of this file)."""
        return _now()

    def log_change(
        self,
        reading: MeterReading,
        old_value: Decimal | None,
        source: ReadingSource,
        user_id: uuid.UUID,
        reason: str,
    ) -> None:
        """The audit row of a reading's change (docs/SCHEMA.md, meters_reading_logs)."""
        self.session.add(
            MeterReadingLog(
                reading_id=reading.id,
                old_value=old_value,
                new_value=reading.value,
                source=source,
                changed_by_user_id=user_id,
                reason=reason,
            )
        )

    async def period(
        self, building_id: uuid.UUID, period_code: str, lock: str | None = None
    ) -> ReadingPeriod:
        """lock="share": FOR SHARE (submissions; many may run at once).
        lock="update": FOR NO KEY UPDATE (status changes, estimates). Unlike FOR UPDATE it does not
        block the FOR KEY SHARE that foreign-key checks of new readings take on the period row.
        Every path locks the period first, then its meters (submission, estimate and status
        change live in three services), so they can never deadlock.
        """
        statement = select(ReadingPeriod).where(
            ReadingPeriod.building_id == building_id, ReadingPeriod.period_code == period_code
        )
        if lock == "share":
            statement = statement.with_for_update(read=True)
        elif lock == "update":
            statement = statement.with_for_update(key_share=True)
        if lock is not None:
            statement = statement.execution_options(populate_existing=True)
        period = await self.session.scalar(statement)
        if period is None:
            raise not_found("PERIOD_NOT_FOUND", f"Reading period {period_code} not found.")
        return period

    async def targets(
        self,
        building_id: uuid.UUID,
        meter_ids: list[uuid.UUID],
        now: datetime,
        recent: dict[str, ReadingPeriod] | None = None,
    ) -> dict[uuid.UUID, SubmissionTarget]:
        """The period each meter's next resident reading goes to (docs/API.md section 2).

        `recent` (from `ReadingDashboardService._recent_periods`) saves the query of the previous
        month's period."""
        if not meter_ids:
            return {}
        current = period_code_of(now.astimezone(self.timezone).date())
        previous_code = previous_period_code(current)
        if recent is not None:
            previous = recent.get(previous_code)
        else:
            previous = await self.session.scalar(
                select(ReadingPeriod).where(
                    ReadingPeriod.building_id == building_id,
                    ReadingPeriod.period_code == previous_code,
                )
            )
        if previous is None:
            no_previous = submission_target(now, self.timezone, None, has_previous_reading=False)
            return dict.fromkeys(meter_ids, no_previous)
        # Meters with a reading for the previous month (an estimate does not count) or later.
        counted = set(
            await self.session.scalars(
                select(MeterReading.meter_id)
                .join(ReadingPeriod, ReadingPeriod.id == MeterReading.period_id)
                .where(
                    MeterReading.meter_id.in_(meter_ids),
                    or_(
                        ReadingPeriod.period_code > previous_code,
                        and_(
                            ReadingPeriod.period_code == previous_code,
                            MeterReading.source != ReadingSource.AUTO_ESTIMATED,
                        ),
                    ),
                )
                .distinct()
            )
        )
        state = PreviousPeriod(status=PeriodStatus(previous.status), due_date=previous.due_date)
        return {
            meter_id: submission_target(now, self.timezone, state, meter_id in counted)
            for meter_id in meter_ids
        }

    async def readings_by_meter(
        self, period: ReadingPeriod, meter_ids: list[uuid.UUID] | None = None
    ) -> dict[uuid.UUID, MeterReading]:
        """The period's readings by meter; only those of `meter_ids` when given."""
        statement = select(MeterReading).where(MeterReading.period_id == period.id)
        if meter_ids is not None:
            statement = statement.where(MeterReading.meter_id.in_(meter_ids))
        readings = await self.session.scalars(statement)
        return {reading.meter_id: reading for reading in readings}

    async def meter_histories(self, meter_ids: list[uuid.UUID]) -> MeterHistories:
        """Every reading of the meters with its period, newest first (see MeterHistories).

        Unbounded on purpose: one row per meter and month, about 120 rows per meter after ten
        years, for one user's meters or the building's matrix (some 24,000 rows for 200 meters
        then). Add a lower bound if that ever matters."""
        rows: dict[uuid.UUID, list[PastReading]] = {meter_id: [] for meter_id in meter_ids}
        if not meter_ids:
            return MeterHistories(rows)
        result = await self.session.execute(
            select(
                MeterReading.meter_id,
                ReadingPeriod.period_code,
                MeterReading.value,
                MeterReading.consumption_delta,
                MeterReading.source,
                MeterReading.is_anomaly_confirmed,
                MeterReading.previous_origin,
            )
            .join(ReadingPeriod, ReadingPeriod.id == MeterReading.period_id)
            .where(MeterReading.meter_id.in_(meter_ids))
            .order_by(MeterReading.meter_id, ReadingPeriod.period_code.desc())
        )
        for meter_id, code, value, delta, source, confirmed, origin in result:
            start = origin == PreviousOrigin.START
            rows[meter_id].append(
                PastReading(
                    code,
                    value,
                    delta,
                    source in HISTORY_SOURCES and not confirmed and not start,
                    start,
                )
            )
        return MeterHistories(rows)

    async def previous(
        self, meter: MeterDevice, period: ReadingPeriod | None
    ) -> tuple[Decimal | None, PreviousOrigin | None]:
        """The meter's reading in the latest earlier period (HISTORY), else its initial value
        (INITIAL); (None, None) for a meter without a start (epic E13 R3b)."""
        statement = (
            select(MeterReading.value)
            .join(ReadingPeriod, ReadingPeriod.id == MeterReading.period_id)
            .where(MeterReading.meter_id == meter.id)
            .order_by(ReadingPeriod.period_code.desc())
            .limit(1)
        )
        if period is not None:
            statement = statement.where(ReadingPeriod.period_code < period.period_code)
        value = await self.session.scalar(statement)
        if value is not None:
            return value, PreviousOrigin.HISTORY
        if meter.initial_value is not None:
            return meter.initial_value, PreviousOrigin.INITIAL
        return None, None

    async def history_deltas(
        self, meter_id: uuid.UUID, period: ReadingPeriod, first: str | None = None
    ) -> list[Decimal]:
        """Last 3 qualifying deltas before the period, oldest first (ROADMAP section C); with
        `first`, only from that period on (what a member may see, epic E16)."""
        deltas = await self.session.scalars(
            select(MeterReading.consumption_delta)
            .join(ReadingPeriod, ReadingPeriod.id == MeterReading.period_id)
            .where(
                MeterReading.meter_id == meter_id,
                ReadingPeriod.period_code < period.period_code,
                *([ReadingPeriod.period_code >= first] if first is not None else []),
                MeterReading.source.in_(HISTORY_SOURCES),
                MeterReading.is_anomaly_confirmed.is_(False),
                MeterReading.previous_origin != PreviousOrigin.START,
            )
            .order_by(ReadingPeriod.period_code.desc())
            .limit(3)
        )
        return list(reversed(list(deltas)))

    def writer_outbox(self) -> EventOutbox:
        """The request outbox; a system-level reader (no outbox) must never write."""
        if self._outbox is None:
            raise RuntimeError("meters writes need the request outbox")
        return self._outbox

    def add_submitted_event(
        self, reading: MeterReading, meter: MeterDevice, period: ReadingPeriod
    ) -> None:
        self.writer_outbox().add(
            MeterReadingSubmitted(
                reading_id=reading.id,
                building_id=meter.building_id,
                meter_id=meter.id,
                apartment_id=meter.apartment_id,
                period_code=period.period_code,
                value=reading.value,
                consumption_delta=reading.consumption_delta,
                source=reading.source,
                is_anomaly_confirmed=reading.is_anomaly_confirmed,
                submitted_by_user_id=reading.submitted_by_user_id,
            )
        )
