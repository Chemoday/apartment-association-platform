"""The dashboard loads a meter's history once (issue #168, the load test of one installation).

It used to ask per meter, in separate queries and some twice, for the previous value, the previous
delta and the last 3 history deltas, and it loaded the readings of the whole building. The answers
must stay exactly those of the per-meter queries, and the number of queries must not grow with
the meters of the user or the size of the building.
"""

from decimal import Decimal

import pytest
from httpx import AsyncClient
from sqlalchemy import event, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.security import DEMO_USER_HEADER
from src.modules.meters.models import MeterReading, ReadingPeriod
from src.modules.meters.schemas import PeriodStatus, PreviousOrigin, ReadingSource, ResourceType
from src.modules.meters.service.store import ReadingStore
from src.modules.property.models import Building
from src.modules.property.schemas import BuildingRole
from tests import factories

CODES = [f"2026-{month:02d}" for month in range(1, 11)]  # 2026-10 is open, the rest locked
SOURCES = [
    ReadingSource.RESIDENT,
    ReadingSource.AUTO_ESTIMATED,
    ReadingSource.RESIDENT,
    ReadingSource.ADMIN_OVERRIDE,
    ReadingSource.RESIDENT,
    ReadingSource.IOT_WEBHOOK,
    ReadingSource.RESIDENT,
    ReadingSource.AUTO_ESTIMATED,
    ReadingSource.RESIDENT,
]


async def _building(session: AsyncSession, meters: int, neighbours: int = 0):
    building = await factories.create_building(session)
    apartment = await factories.create_apartment(session, building, "1")
    owner = await factories.create_user(session, building, "Owner One")
    await factories.create_membership(session, owner, apartment)
    periods = {
        code: await factories.create_period(
            session,
            building,
            code,
            PeriodStatus.OPEN_FOR_RESIDENTS if code == CODES[-1] else PeriodStatus.LOCKED,
        )
        for code in CODES
    }
    own = []
    for index in range(meters):
        meter = await factories.create_meter(
            session, building, apartment, ResourceType.COLD_WATER, initial_value=Decimal("10.000")
        )
        value = Decimal("10.000")
        # A hole in the history (no reading for 2026-05) for every second meter.
        for code, source in zip(CODES[:-1], SOURCES, strict=True):
            if index % 2 and code == "2026-05":
                continue
            delta = Decimal(index + 2) + Decimal(len(own)) / 10
            reading = await factories.create_reading(
                session, meter, periods[code], value + delta, value, source=source
            )
            if code == "2026-07":
                reading.is_anomaly_confirmed = True  # never counts as history
            value += delta
        own.append(meter)
    for number in range(2, neighbours + 2):  # other apartments with readings this month
        neighbour = await factories.create_apartment(session, building, str(number))
        meter = await factories.create_meter(session, building, neighbour)
        await factories.create_reading(
            session, meter, periods[CODES[-1]], Decimal("5.000"), Decimal("0.000")
        )
    await session.flush()
    return owner, own, periods


async def test_the_batched_history_answers_like_the_per_meter_queries(db_session: AsyncSession):
    owner, meters, periods = await _building(db_session, meters=2)
    store = ReadingStore(db_session)
    histories = await store.meter_histories([meter.id for meter in meters])

    for meter in meters:
        for period in [None, *periods.values()]:
            assert (
                histories.previous_value(meter, period) == (await store.previous(meter, period))[0]
            )
            if period is None:
                continue
            assert histories.history_deltas(meter.id, period) == await store.history_deltas(
                meter.id, period
            )
            previous_delta = await db_session.scalar(  # the dashboard's former query
                select(MeterReading.consumption_delta)
                .join(ReadingPeriod, ReadingPeriod.id == MeterReading.period_id)
                .where(
                    MeterReading.meter_id == meter.id,
                    ReadingPeriod.period_code < period.period_code,
                )
                .order_by(ReadingPeriod.period_code.desc())
                .limit(1)
            )
            assert histories.previous_delta(meter.id, period) == previous_delta


async def _dashboard_queries(api_client: AsyncClient, db_session: AsyncSession, owner) -> int:
    statements: list[str] = []

    def count(_conn, _cursor, statement, *_args) -> None:
        statements.append(statement)

    sync_connection = (await db_session.connection()).sync_connection
    event.listen(sync_connection, "before_cursor_execute", count)
    try:
        response = await api_client.get(
            "/api/v1/meters/my-dashboard", headers={DEMO_USER_HEADER: str(owner.id)}
        )
    finally:
        event.remove(sync_connection, "before_cursor_execute", count)
    assert response.status_code == 200, response.text
    return len(statements)


async def test_the_dashboard_loads_only_the_readings_of_the_user_meters(db_session: AsyncSession):
    """The dashboard used to load the readings of the whole building for the period."""
    _, own, periods = await _building(db_session, meters=1, neighbours=5)
    store = ReadingStore(db_session)
    current = periods[CODES[-1]]

    assert len(await store.readings_by_meter(current)) == 5  # the neighbours' readings
    assert await store.readings_by_meter(current, [own[0].id]) == {}
    previous = await store.readings_by_meter(periods[CODES[-2]], [own[0].id])
    assert list(previous) == [own[0].id]


@pytest.mark.parametrize(("meters", "neighbours"), [(4, 0), (1, 30)])
async def test_the_dashboard_queries_do_not_grow_with_meters_or_the_building(
    api_client: AsyncClient, db_session: AsyncSession, meters: int, neighbours: int
):
    owner, _, _ = await _building(db_session, meters=1)
    one_meter = await _dashboard_queries(api_client, db_session, owner)

    other, _, _ = await _building(db_session, meters=meters, neighbours=neighbours)
    assert await _dashboard_queries(api_client, db_session, other) == one_meter


# --- The board's matrix and the estimate of missing readings (audit M-14) -----------------------


async def test_the_batched_previous_and_deltas_answer_like_the_per_meter_queries(
    db_session: AsyncSession,
):
    _, meters, periods = await _building(db_session, meters=3)
    store = ReadingStore(db_session)
    building = await db_session.get(Building, meters[0].building_id)
    # A start in the middle of a history (a replaced meter's first value): never a delta.
    await db_session.execute(
        update(MeterReading)
        .where(
            MeterReading.meter_id == meters[1].id,
            MeterReading.period_id == periods["2026-04"].id,
        )
        .values(
            previous_origin=PreviousOrigin.START,
            previous_value=MeterReading.value,
            consumption_delta=0,
        )
    )
    no_start = await factories.create_meter(db_session, building, None, ResourceType.COLD_WATER)
    everyone = [*meters, no_start]

    histories = await store.meter_histories([m.id for m in everyone])
    for period in periods.values():
        previous = await store.previous_of_meters(everyone, period)
        deltas = await store.history_deltas_of_meters([m.id for m in everyone], period)
        for meter in everyone:
            assert previous[meter.id] == await store.previous(meter, period)
            assert deltas[meter.id] == await store.history_deltas(meter.id, period)
            assert deltas[meter.id] == histories.history_deltas(meter.id, period)


async def _queries(api_client: AsyncClient, db_session: AsyncSession, request) -> int:
    statements: list[str] = []

    def count(_conn, _cursor, statement, *_args) -> None:
        statements.append(statement)

    sync_connection = (await db_session.connection()).sync_connection
    event.listen(sync_connection, "before_cursor_execute", count)
    try:
        response = await request(api_client)
    finally:
        event.remove(sync_connection, "before_cursor_execute", count)
    assert response.status_code == 200, response.text
    return len(statements)


async def _board_building(session: AsyncSession, meters: int):
    """A building in review for 2026-10, its meters with a history and no reading this month."""
    building = await factories.create_building(session)
    chairman = await factories.create_user(
        session, building, "Chair Person", role=BuildingRole.CHAIRMAN
    )
    periods = {
        code: await factories.create_period(
            session,
            building,
            code,
            PeriodStatus.REVIEW_BY_BOARD if code == CODES[-1] else PeriodStatus.LOCKED,
        )
        for code in CODES
    }
    for index in range(meters):
        apartment = await factories.create_apartment(session, building, str(index + 1))
        meter = await factories.create_meter(
            session, building, apartment, ResourceType.COLD_WATER, initial_value=Decimal("1.000")
        )
        value = Decimal("1.000")
        for code in CODES[:-1]:
            await factories.create_reading(session, meter, periods[code], value + 2, value)
            value += 2
    await session.flush()
    return chairman


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/api/v1/meters/periods/2026-10/matrix"),
        ("POST", "/api/v1/meters/periods/2026-10/estimate-missing"),
    ],
)
async def test_the_matrix_and_the_estimate_do_not_query_per_meter(
    api_client: AsyncClient, db_session: AsyncSession, method: str, path: str
):
    def call(chairman):
        return lambda client: client.request(
            method, path, headers={DEMO_USER_HEADER: str(chairman.id)}
        )

    one = await _queries(api_client, db_session, call(await _board_building(db_session, 1)))
    many = await _queries(api_client, db_session, call(await _board_building(db_session, 6)))

    assert many == one
