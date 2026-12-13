"""The board of building B never reaches building A's meters (task 014, audit H-9).

Building A is the meters `world` (periods 2026-07..10 with readings); building B has a chairman, a
board member, one apartment with a meter and a period of its own with the same code, 2026-10, so
a period found by its code alone would mix the two. B's lists, matrix, export and estimates hold
nothing of A, every action of B on an object of A answers 403 or 404, and A stays as it was.
"""

from decimal import Decimal

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.modules.meters.models import MeterReading, ReadingPeriod
from src.modules.meters.schemas import PeriodStatus
from src.modules.property.schemas import BuildingRole
from tests.factories import (
    create_apartment,
    create_building,
    create_meter,
    create_period,
    create_user,
)
from tests.meters.conftest import MetersWorld
from tests.meters.test_monthly_periods import as_user

API = "/api/v1/meters"
DENIED = {403, 404}


@pytest.fixture
async def other(db_session: AsyncSession) -> dict:
    building = await create_building(db_session, "KÜ Teine 5")
    apartment = await create_apartment(db_session, building, "1")
    meter = await create_meter(db_session, building, apartment, initial_value=Decimal("7.000"))
    period = await create_period(db_session, building, "2026-10", PeriodStatus.REVIEW_BY_BOARD)
    chairman = await create_user(db_session, building, "Anna Teine", role=BuildingRole.CHAIRMAN)
    board = await create_user(db_session, building, "Peeter Teine", role=BuildingRole.BOARD)
    return {"chairman": chairman, "board": board, "meter": meter, "period": period}


def _foreign(world: MetersWorld) -> list[str]:
    """What only building A has: its meters, its apartments and a value of its history."""
    meters = (world.meter_14, world.meter_2, world.meter_5, world.master)
    return [str(m.id) for m in meters] + [str(world.meter_14.apartment_id), "115.000"]


async def _readings_of_a(session: AsyncSession, world: MetersWorld) -> int:
    meters = [world.meter_14.id, world.meter_2.id, world.meter_5.id, world.master.id]
    return int(
        await session.scalar(
            select(func.count()).select_from(MeterReading).where(MeterReading.meter_id.in_(meters))
        )
        or 0
    )


async def test_the_lists_matrix_and_export_of_building_b_hold_nothing_of_a(
    api_client: AsyncClient, world: MetersWorld, other: dict
) -> None:
    wrong = []
    for who in ("chairman", "board"):
        headers = as_user(other[who])
        for path in (
            "/periods",
            "/periods/2026-10/matrix",
            "/periods/2026-09/matrix",  # a code only A has
            "/periods/2026-10/export-csv",
            "/consumption",
            "/my-dashboard",
        ):
            response = await api_client.get(f"{API}{path}", headers=headers)
            if response.status_code >= 500 or response.status_code == 401:
                wrong.append(f"{who} {path}: {response.status_code}")
            leaked = [value for value in _foreign(world) if value in response.text]
            if leaked:
                wrong.append(f"{who} {path}: shows A's {leaked}")
    assert wrong == []


async def test_actions_of_building_b_on_the_meters_of_a_are_refused_and_change_nothing(
    api_client: AsyncClient, world: MetersWorld, other: dict, db_session: AsyncSession
) -> None:
    # A's 2026-10 is in review too, with meters still missing: an estimate or a status change
    # that found the period by its code alone would reach it.
    world.periods["2026-10"].status = PeriodStatus.REVIEW_BY_BOARD
    await db_session.flush()
    reading_id = await db_session.scalar(
        select(MeterReading.id).where(MeterReading.meter_id == world.meter_14.id).limit(1)
    )
    apartment_id = world.meter_14.apartment_id
    before = await _readings_of_a(db_session, world)

    wrong = []
    for who in ("chairman", "board"):
        headers = as_user(other[who])
        for path in (
            f"/apartments/{apartment_id}/readings",
            f"/apartments/{apartment_id}/consumption",
            f"/readings/{reading_id}/history",
        ):
            response = await api_client.get(f"{API}{path}", headers=headers)
            if response.status_code not in DENIED:
                wrong.append(f"{who} GET {path}: {response.status_code}")
        response = await api_client.post(
            f"{API}/readings",
            json={"meter_id": str(world.meter_14.id), "period_code": "2026-10", "value": "120.000"},
            headers=headers,
        )
        if response.status_code not in DENIED:
            wrong.append(f"{who} submits for A's meter: {response.status_code}")
    # B's chairman acts on B's own 2026-10, which succeeds; A's period of the same code must not
    # move.
    chairman = as_user(other["chairman"])
    estimated = await api_client.post(f"{API}/periods/2026-10/estimate-missing", headers=chairman)
    assert estimated.status_code == 200, estimated.text
    locked = await api_client.patch(
        f"{API}/periods/2026-10/status", json={"status": "LOCKED"}, headers=chairman
    )
    assert locked.status_code == 200, locked.text
    assert wrong == []
    assert await _readings_of_a(db_session, world) == before  # no estimate for A's meters
    a_period = await db_session.scalar(
        select(ReadingPeriod.status)
        .where(ReadingPeriod.id == world.periods["2026-10"].id)
        .execution_options(populate_existing=True)
    )
    assert a_period == PeriodStatus.REVIEW_BY_BOARD
