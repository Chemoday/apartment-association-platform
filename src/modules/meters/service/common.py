"""Constants and plain helpers that two or more meters services share (private to module
meters). The shared store class with the clock lives in store.py."""

import uuid
from dataclasses import dataclass
from decimal import Decimal

from src.modules.meters.models import MeterDevice, MeterReading, ReadingPeriod
from src.modules.meters.schemas import (
    PeriodDTO,
    ReadingSource,
    ReadingSummary,
)
from src.modules.property.schemas import STAFF_ROLES

STAFF_VIEW_ROLES = STAFF_ROLES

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

    def previous_delta(self, meter_id: uuid.UUID, period: ReadingPeriod) -> Decimal | None:
        before = self._before(meter_id, period)
        # A start has no consumption: it is no "last month's consumption" either.
        return before[0].delta if before and not before[0].start else None

    def history_deltas(self, meter_id: uuid.UUID, period: ReadingPeriod) -> list[Decimal]:
        deltas = [row.delta for row in self._before(meter_id, period) if row.history][:3]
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
