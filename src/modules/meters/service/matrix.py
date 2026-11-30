"""The chairman matrix of a period and its CSV export (docs/API.md section 3)."""

import uuid
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.modules.meters.models import MeterDevice, MeterReading
from src.modules.meters.policies import apartment_submission_status, meter_submission_status
from src.modules.meters.schemas import (
    MasterMeterRow,
    MatrixApartment,
    MatrixMeter,
    MatrixResponse,
    PreviousOrigin,
    ResourceBalance,
    canonical_meter_value,
)
from src.modules.meters.service.common import period_dto, summary
from src.modules.meters.service.store import ReadingStore
from src.modules.property.schemas import CurrentUserDTO, ObjectKind
from src.modules.property.service import BuildingService
from src.plugins.registry import ReadingExporter, ReadingExportRow


class ReadingMatrixService:
    """The board's view of one period: the chairman matrix and its export."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.store = ReadingStore(session)
        self.buildings = BuildingService(session)

    async def get_matrix(
        self, user: CurrentUserDTO, period_code: str, kind: ObjectKind | None = None
    ) -> MatrixResponse:
        """The period's matrix; `kind` lists the objects of that kind only, while the balances
        and the master meters stay those of the whole building (epic E14)."""
        period = await self.store.period(user.building_id, period_code)
        readings = await self.store.readings_by_meter(period)
        # Active meters, plus meters replaced during the period that still have a reading in it.
        meters = list(
            await self.session.scalars(
                select(MeterDevice)
                .where(
                    MeterDevice.building_id == user.building_id,
                    MeterDevice.is_active.is_(True) | MeterDevice.id.in_(list(readings)),
                )
                .order_by(MeterDevice.resource_type, MeterDevice.location_label)
            )
        )
        apartments = await self.buildings.list_apartments(user.building_id)
        # One query for every meter's history: the previous value and whether it has a start.
        histories = await self.store.meter_histories([meter.id for meter in meters])

        def cell(meter: MeterDevice) -> MatrixMeter:
            return self._matrix_cell(
                meter, readings.get(meter.id), histories.previous_value(meter, period)
            )

        rows = []
        for apartment in apartments:
            if kind is not None and apartment.kind != kind:
                continue
            cells = [cell(meter) for meter in meters if meter.apartment_id == apartment.id]
            if not cells:
                continue
            rows.append(
                MatrixApartment(
                    apartment_id=apartment.id,
                    apartment_number=apartment.number,
                    apartment_kind=apartment.kind,
                    entrance=apartment.entrance,
                    floor=apartment.floor,
                    status=apartment_submission_status(cell.status for cell in cells),
                    meters=cells,
                )
            )
        master_meters = [
            MasterMeterRow(**cell(meter).model_dump()) for meter in meters if meter.is_master_meter
        ]
        return MatrixResponse(
            period=period_dto(period),
            balances=self._balances(meters, readings),
            master_meters=master_meters,
            apartments=rows,
        )

    @staticmethod
    def _matrix_cell(
        meter: MeterDevice, reading: MeterReading | None, known: Decimal | None
    ) -> MatrixMeter:
        """`known`: the meter's previous value before the period (None: no start yet)."""
        return MatrixMeter(
            meter_id=meter.id,
            resource_type=meter.resource_type,
            location_label=meter.location_label,
            unit=meter.unit,
            previous_value=reading.previous_value if reading is not None else known,
            needs_start=known is None,
            status=meter_submission_status(
                reading.source if reading else None,
                reading.is_anomaly_confirmed if reading else False,
            ),
            reading=summary(reading) if reading else None,
        )

    @staticmethod
    def _balances(
        meters: list[MeterDevice], readings: dict[uuid.UUID, MeterReading]
    ) -> list[ResourceBalance]:
        """Master meters minus the sum of apartment meters, per resource type."""
        balances = []
        # Grouped by resource AND unit: kWh and MWh are never summed together.
        groups = sorted({(m.resource_type, m.unit) for m in meters if m.is_master_meter})
        for resource_type, unit in groups:

            def same_kind(meter: MeterDevice, rt=resource_type, u=unit) -> bool:
                return meter.resource_type == rt and meter.unit == u

            masters = [m for m in meters if m.is_master_meter and same_kind(m)]
            apartment_readings = [
                readings[m.id]
                for m in meters
                if not m.is_master_meter and same_kind(m) and m.id in readings
            ]
            apartment_deltas = [reading.consumption_delta for reading in apartment_readings]
            starting = sum(
                1 for r in apartment_readings if r.previous_origin == PreviousOrigin.START
            )
            apartments_sum = canonical_meter_value(sum(apartment_deltas, start=Decimal("0.000")))
            master_total = None
            # A building meter that started this month has no consumption yet: no total either.
            if all(
                m.id in readings and readings[m.id].previous_origin != PreviousOrigin.START
                for m in masters
            ):
                master_total = canonical_meter_value(
                    sum((readings[m.id].consumption_delta for m in masters), start=Decimal("0.000"))
                )
            balances.append(
                ResourceBalance(
                    resource_type=resource_type,
                    unit=unit,
                    master_total=master_total,
                    apartments_sum=apartments_sum,
                    unallocated_loss=(
                        canonical_meter_value(master_total - apartments_sum)
                        if master_total is not None
                        else None
                    ),
                    starting_meters=starting,
                )
            )
        return balances

    async def export_rows(self, user: CurrentUserDTO, period_code: str) -> list[ReadingExportRow]:
        """All readings of the period, apartments first (natural order), master meters last."""
        period = await self.store.period(user.building_id, period_code)
        rows = (
            await self.session.execute(
                select(MeterReading, MeterDevice)
                .join(MeterDevice, MeterDevice.id == MeterReading.meter_id)
                .where(MeterReading.period_id == period.id)
            )
        ).all()
        apartments = {a.id: a for a in await self.buildings.list_apartments(user.building_id)}
        order = {apartment_id: index for index, apartment_id in enumerate(apartments)}

        def sort_key(item):
            reading, meter = item
            position = order.get(meter.apartment_id, len(order))
            return (position, meter.resource_type, meter.location_label, str(meter.id))

        result = []
        for reading, meter in sorted(rows, key=sort_key):
            apartment = apartments.get(meter.apartment_id) if meter.apartment_id else None
            result.append(
                ReadingExportRow(
                    period_code=period.period_code,
                    entrance=apartment.entrance if apartment else None,
                    apartment_number=apartment.number if apartment else None,
                    meter_id=meter.id,
                    resource_type=meter.resource_type.value,
                    serial_number=meter.serial_number,
                    location_label=meter.location_label,
                    unit=meter.unit.value,
                    previous_value=reading.previous_value,
                    value=reading.value,
                    consumption_delta=reading.consumption_delta,
                    source=reading.source.value,
                    is_anomaly_confirmed=reading.is_anomaly_confirmed,
                    recorded_at=reading.recorded_at,
                    previous_origin=reading.previous_origin.value,
                    apartment_kind=apartment.kind.value if apartment else None,
                )
            )
        return result

    @staticmethod
    def export_filename(period_code: str, exporter: ReadingExporter) -> str:
        return f"readings-{period_code}.{exporter.file_extension}"
