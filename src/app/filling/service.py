"""Laying a new building out: the checks of the installation and the one transaction.

Writes only through the services of `property` and `meters` (docs/ARCHITECTURE.md section 15);
the operator commands and the setup wizard (epic E13 R7) call the same functions.
"""

import uuid
from dataclasses import dataclass
from enum import StrEnum

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.app.filling.layout import BuildingLayout
from src.core.instance import is_real_installation
from src.modules.meters.schemas import NewMeter
from src.modules.meters.service import MeterDeviceService
from src.modules.property.schemas import NewApartment
from src.modules.property.service import BuildingService

FILLING_LOCK_KEY = 7_202_612_001


class SetupState(StrEnum):
    """Whether the building may be laid out now (docs/API.md section 1, `GET /setup`)."""

    OPEN = "OPEN"
    FILLED = "FILLED"
    NOT_AVAILABLE = "NOT_AVAILABLE"


class SetupReason(StrEnum):
    DEMO_INSTALLATION = "DEMO_INSTALLATION"
    NO_BUILDING = "NO_BUILDING"


@dataclass(frozen=True)
class FillingTarget:
    building_id: uuid.UUID
    country_code: str


@dataclass(frozen=True)
class SetupStatus:
    state: SetupState
    reason: SetupReason | None = None
    target: FillingTarget | None = None  # the installation's building, when it has one


class FillingRefused(Exception):
    """The installation cannot be filled now; `message` follows `error: `."""

    def __init__(self, message: str, status: SetupStatus) -> None:
        super().__init__(message)
        self.message = message
        self.status = status


async def setup_status(session: AsyncSession) -> SetupStatus:
    """Open only for a real installation whose building has no object and no meter yet (a
    building meter alone fills it). Takes no lock: `filling_target` decides again under it."""
    if not await is_real_installation(session):
        return SetupStatus(SetupState.NOT_AVAILABLE, SetupReason.DEMO_INSTALLATION)
    buildings = BuildingService(session)
    building_ids = await buildings.building_ids()
    if not building_ids:
        return SetupStatus(SetupState.NOT_AVAILABLE, SetupReason.NO_BUILDING)
    building_id = building_ids[0]
    target = FillingTarget(building_id, await buildings.building_country(building_id))
    meters = MeterDeviceService(session)
    if await buildings.has_apartments(building_id) or await meters.has_meters(building_id):
        return SetupStatus(SetupState.FILLED, target=target)
    return SetupStatus(SetupState.OPEN, target=target)


_REFUSALS = {
    SetupReason.DEMO_INSTALLATION: (
        "the installation is not marked as a real one (start the backend once without demo "
        "mode and without the seed)"
    ),
    SetupReason.NO_BUILDING: "the installation has no building yet: run create-building first",
}


async def filling_target(session: AsyncSession) -> FillingTarget:
    """The building to fill, under the filling lock (two runs at once fill it once).

    Refuses unless the installation is a real one, has its building, and that building has no
    apartment and no meter yet."""
    await session.execute(select(func.pg_advisory_xact_lock(FILLING_LOCK_KEY)))
    status = await setup_status(session)
    if status.reason is not None:
        raise FillingRefused(_REFUSALS[status.reason], status)
    target = status.target
    if status.state == SetupState.FILLED or target is None:
        raise FillingRefused(
            "the building already has apartments or meters: a new building is filled once", status
        )
    return target


async def lay_out(session: AsyncSession, target: FillingTarget, layout: BuildingLayout) -> None:
    """Every object and meter of the layout; the caller's transaction commits or not."""
    buildings = BuildingService(session)
    ids = await buildings.create_apartments(
        target.building_id,
        [
            NewApartment(
                kind=a.kind,
                number=a.number,
                entrance=a.entrance,
                floor=a.floor,
                area_m2=a.area_m2,
            )
            for a in layout.apartments
        ],
    )
    await MeterDeviceService(session).create_meters(
        target.building_id,
        [
            NewMeter(
                apartment_id=ids[m.apartment] if m.apartment is not None else None,
                resource_type=m.resource,
                unit=m.unit,
                serial_number=m.serial_number,
                location_label=m.location,
                initial_value=m.initial_value,
                max_monthly_delta=m.max_monthly_delta,
            )
            for m in layout.meters
        ],
    )
