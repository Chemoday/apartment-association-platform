"""Constants and plain helpers that two or more meters services share (private to module
meters). The shared store class with the clock lives in store.py."""

import uuid
from dataclasses import dataclass
from decimal import Decimal
from zoneinfo import ZoneInfo

from src.core.config import get_settings
from src.modules.meters.models import MeterDevice, MeterReading, ReadingPeriod
from src.modules.meters.policies import first_visible_period
from src.modules.meters.schemas import (
    PeriodDTO,
    ReadingSource,
    ReadingSummary,
)
from src.modules.property.schemas import STAFF_ROLES, CurrentUserDTO

STAFF_VIEW_ROLES = STAFF_ROLES


def instance_timezone() -> ZoneInfo:
    return ZoneInfo(get_settings().INSTANCE_TIMEZONE)


def first_period_for(
    user: CurrentUserDTO, apartment_id: uuid.UUID, timezone: ZoneInfo
) -> str | None:
    """The first period the user sees for this object (epic E16, decision 9): the month before
    their membership started; None (every period) for the staff. Callers check first that the
    user may see the object at all: a member of it, or staff."""
    if user.building_role in STAFF_VIEW_ROLES:
        return None
    membership = user.membership_for(apartment_id)
    if membership is None:  # a caller that forgot the visibility check: fail closed
        raise LookupError("first_period_for needs staff or a member of the object")
    return first_visible_period(membership.since, timezone)


def sees_period(
    user: CurrentUserDTO, apartment_id: uuid.UUID, period_code: str, timezone: ZoneInfo
) -> bool:
    """Whether the user (staff, or a member of the object) sees this period of the object."""
    first = first_period_for(user, apartment_id, timezone)
    return first is None or period_code >= first


# Readings that count as consumption history (docs/ROADMAP_MVP.md, section C).
HISTORY_SOURCES = (ReadingSource.RESIDENT, ReadingSource.ADMIN_OVERRIDE, ReadingSource.IOT_WEBHOOK)

NO_HISTORY_AVERAGE = Decimal("0.000")


@dataclass(frozen=True, slots=True)
class PastReading:
    period_code: str
    value: Decimal
    delta: Decimal
    # Counts as consumption history: HISTORY_SOURCES, not a confirmed anomaly, not a start.
    history: bool
    start: bool  # the reading started the meter (no consumption, epic E13 R3b)


class MeterHistories:
    """The readings of a few meters, newest period first, from one query (issue #168).

    The dashboard used to ask per meter, in separate queries and some twice, for the previous
    value, the previous delta and the last 3 history deltas. The answers are those of
    `ReadingStore.previous` and `ReadingStore.history_deltas` for the same meter and period.
    """

    def __init__(self, rows: dict[uuid.UUID, list[PastReading]]) -> None:
        self._rows = rows

    def _before(self, meter_id: uuid.UUID, period: ReadingPeriod | None) -> list[PastReading]:
        rows = self._rows.get(meter_id, [])
        if period is None:
            return rows
        return [row for row in rows if row.period_code < period.period_code]

    def previous_value(self, meter: MeterDevice, period: ReadingPeriod | None) -> Decimal | None:
        """As ReadingStore.previous: None for a meter without a start before the period."""
        before = self._before(meter.id, period)
        return before[0].value if before else meter.initial_value

    def _shown(
        self, meter_id: uuid.UUID, period: ReadingPeriod, first: str | None
    ) -> list[PastReading]:
        """The rows before the period that the viewer may see (from `first`, epic E16)."""
        rows = self._before(meter_id, period)
        return rows if first is None else [row for row in rows if row.period_code >= first]

    def previous_delta(
        self, meter_id: uuid.UUID, period: ReadingPeriod, first: str | None = None
    ) -> Decimal | None:
        before = self._before(meter_id, period)
        # A start has no consumption: it is no "last month's consumption" either.
        if not before or before[0].start or (first is not None and before[0].period_code < first):
            return None
        return before[0].delta

    def history_deltas(
        self, meter_id: uuid.UUID, period: ReadingPeriod, first: str | None = None
    ) -> list[Decimal]:
        deltas = [row.delta for row in self._shown(meter_id, period, first) if row.history][:3]
        return list(reversed(deltas))


def summary(reading: MeterReading) -> ReadingSummary:
    return ReadingSummary(
        reading_id=reading.id,
        value=reading.value,
        previous_value=reading.previous_value,
        consumption_delta=reading.consumption_delta,
        source=reading.source,
        is_anomaly_confirmed=reading.is_anomaly_confirmed,
        previous_origin=reading.previous_origin,
    )


def period_dto(period: ReadingPeriod) -> PeriodDTO:
    return PeriodDTO(period_code=period.period_code, status=period.status, due_date=period.due_date)
