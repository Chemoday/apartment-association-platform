"""An apartment's readings across periods (epic E8, task P1; fixture: tests/meters/conftest.py)."""

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from httpx import AsyncClient
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.security import DEMO_USER_HEADER
from src.modules.meters.models import MeterDevice, MeterReading, ReadingPeriod
from src.modules.meters.schemas import ReadingSource
from src.modules.meters.service import history as meters_history
from src.modules.property.models import Apartment, ApartmentMembership, User
from src.modules.property.schemas import RelationType
from tests.factories import (
    create_apartment,
    create_building,
    create_membership,
    create_meter,
    create_reading,
)
from tests.meters.conftest import MetersWorld

D = Decimal


def as_user(user: User) -> dict[str, str]:
    return {DEMO_USER_HEADER: str(user.id)}


def readings_url(meter: MeterDevice) -> str:
    return f"/api/v1/meters/apartments/{meter.apartment_id}/readings"


async def test_staff_see_an_apartments_readings_newest_first(
    api_client: AsyncClient, world: MetersWorld
) -> None:
    for viewer in (world.chairman, world.board, world.accountant):
        response = await api_client.get(readings_url(world.meter_14), headers=as_user(viewer))
        assert response.status_code == 200
        body = response.json()
        assert body["apartment_id"] == str(world.meter_14.apartment_id)
        assert body["apartment_number"] == "14"
        assert [period["period_code"] for period in body["periods"]] == [
            "2026-10",
            "2026-09",
            "2026-08",
            "2026-07",
        ]
        (meter,) = body["meters"]
        assert meter["meter_id"] == str(world.meter_14.id)
        assert meter["is_active"] is True and meter["unit"] == "m3"
        # 2026-10 has no reading yet, so it is not in the meter's list.
        assert [
            (reading["period_code"], reading["value"], reading["consumption_delta"])
            for reading in meter["readings"]
        ] == [
            ("2026-09", "115.000", "6.000"),
            ("2026-08", "109.000", "5.000"),
            ("2026-07", "104.000", "4.000"),
        ]
        assert meter["readings"][0]["source"] == "RESIDENT"


async def test_a_resident_sees_only_their_own_apartment(
    api_client: AsyncClient, db_session: AsyncSession, world: MetersWorld
) -> None:
    own = await api_client.get(readings_url(world.meter_2), headers=as_user(world.tenant_2))
    assert own.status_code == 200
    assert len(own.json()["meters"][0]["readings"]) == 3

    for user, meter in ((world.tenant_2, world.meter_14), (world.owner_5, world.meter_2)):
        response = await api_client.get(readings_url(meter), headers=as_user(user))
        assert response.status_code == 404
        assert response.json()["error_code"] == "APARTMENT_NOT_FOUND"


async def test_a_former_resident_loses_access(
    api_client: AsyncClient, db_session: AsyncSession, world: MetersWorld
) -> None:
    await db_session.execute(
        update(ApartmentMembership)
        .where(ApartmentMembership.id == world.tenant_2_membership.id)
        .values(ended_at=datetime.now(UTC) - timedelta(minutes=1))
    )

    response = await api_client.get(readings_url(world.meter_2), headers=as_user(world.tenant_2))

    assert response.status_code == 404
    assert response.json()["error_code"] == "APARTMENT_NOT_FOUND"


async def test_unknown_and_foreign_apartments_are_not_found(
    api_client: AsyncClient, db_session: AsyncSession, world: MetersWorld
) -> None:
    other = await create_building(db_session, "Other Association")
    foreign = await create_apartment(db_session, other, "1")

    for apartment_id in (foreign.id, uuid.uuid4()):
        response = await api_client.get(
            f"/api/v1/meters/apartments/{apartment_id}/readings", headers=as_user(world.chairman)
        )
        assert response.status_code == 404
        assert response.json()["error_code"] == "APARTMENT_NOT_FOUND"


async def test_replaced_meters_stay_while_they_have_readings_in_the_window(
    api_client: AsyncClient, db_session: AsyncSession, world: MetersWorld
) -> None:
    apartment_id = world.meter_14.apartment_id
    old_without_readings = await create_meter(db_session, world.building, None)
    await db_session.execute(
        update(MeterDevice)
        .where(MeterDevice.id.in_([world.meter_14.id, old_without_readings.id]))
        .values(is_active=False, apartment_id=apartment_id)
    )
    replacement = await create_meter(db_session, world.building, None, initial_value=D("0.000"))
    await db_session.execute(
        update(MeterDevice)
        .where(MeterDevice.id == replacement.id)
        .values(apartment_id=apartment_id)
    )
    await create_reading(
        db_session,
        replacement,
        world.periods["2026-10"],
        D("3.500"),
        D("0.000"),
        source=ReadingSource.AUTO_ESTIMATED,
    )

    body = (
        await api_client.get(readings_url(world.meter_14), headers=as_user(world.owner_14))
    ).json()

    meters = {meter["meter_id"]: meter for meter in body["meters"]}
    assert set(meters) == {str(world.meter_14.id), str(replacement.id)}
    assert meters[str(world.meter_14.id)]["is_active"] is False
    assert len(meters[str(world.meter_14.id)]["readings"]) == 3
    (estimate,) = meters[str(replacement.id)]["readings"]
    assert estimate["period_code"] == "2026-10" and estimate["source"] == "AUTO_ESTIMATED"


async def test_only_the_latest_periods_are_returned(
    api_client: AsyncClient,
    db_session: AsyncSession,
    world: MetersWorld,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(meters_history, "APARTMENT_HISTORY_PERIODS", 2)

    # A replaced meter whose only reading is older than the window is left out.
    old = await create_meter(db_session, world.building, None)
    await db_session.execute(
        update(MeterDevice)
        .where(MeterDevice.id == old.id)
        .values(is_active=False, apartment_id=world.meter_14.apartment_id)
    )
    await create_reading(db_session, old, world.periods["2026-07"], D("1.000"), D("0.000"))

    body = (
        await api_client.get(readings_url(world.meter_14), headers=as_user(world.chairman))
    ).json()

    assert [period["period_code"] for period in body["periods"]] == ["2026-10", "2026-09"]
    assert [meter["meter_id"] for meter in body["meters"]] == [str(world.meter_14.id)]
    assert [reading["period_code"] for reading in body["meters"][0]["readings"]] == ["2026-09"]


async def test_the_payload_has_no_people(api_client: AsyncClient, world: MetersWorld) -> None:
    raw = (await api_client.get(readings_url(world.meter_14), headers=as_user(world.chairman))).text

    for secret in ("Ivan", "Petrov", "+372 5555 1234", str(world.owner_14.id)):
        assert secret not in raw
    assert '"submitted_by' not in raw


async def test_a_member_sees_readings_from_the_month_before_moving_in(
    api_client: AsyncClient, db_session: AsyncSession, world: MetersWorld
) -> None:
    """Epic E16, decision 9: the handover reading and later; the staff see every period."""
    await db_session.execute(
        update(ApartmentMembership)
        .where(ApartmentMembership.id == world.tenant_2_membership.id)
        .values(started_at=datetime(2026, 9, 15, 12, tzinfo=UTC))
    )
    tenant = as_user(world.tenant_2)

    own = (await api_client.get(readings_url(world.meter_2), headers=tenant)).json()
    assert [p["period_code"] for p in own["periods"]] == ["2026-10", "2026-09", "2026-08"]
    assert [r["period_code"] for r in own["meters"][0]["readings"]] == ["2026-09", "2026-08"]
    chart = await api_client.get(
        f"/api/v1/meters/apartments/{world.meter_2.apartment_id}/consumption?months=12",
        headers=tenant,
    )
    assert [p["period_code"] for p in chart.json()["periods"]] == ["2026-08", "2026-09", "2026-10"]
    staff = (await api_client.get(readings_url(world.meter_2), headers=as_user(world.board))).json()
    assert len(staff["meters"][0]["readings"]) == 3

    old = await reading_id(db_session, world.meter_2, "2026-07")
    hidden = await api_client.get(f"/api/v1/meters/readings/{old}/history", headers=tenant)
    assert hidden.json()["error_code"] == "READING_NOT_FOUND"
    seen = await api_client.get(
        f"/api/v1/meters/readings/{old}/history", headers=as_user(world.chairman)
    )
    assert seen.status_code == 200

    dashboard = await api_client.get(
        "/api/v1/meters/my-dashboard?period_code=2026-07", headers=tenant
    )
    (meter,) = dashboard.json()["apartments"][0]["meters"]
    assert (
        meter["reading"],
        meter["previous_value"],
        meter["average_delta"],
        meter["previous_delta"],
    ) == (None, None, None, None)


async def test_a_start_early_in_november_shows_only_october(
    api_client: AsyncClient, db_session: AsyncSession, world: MetersWorld
) -> None:
    """Also what a returning member sees: reopening sets the start to now (memberships.py)."""
    await db_session.execute(
        update(ApartmentMembership)
        .where(ApartmentMembership.id == world.tenant_2_membership.id)
        .values(started_at=datetime(2026, 11, 2, tzinfo=UTC))
    )
    own = (
        await api_client.get(readings_url(world.meter_2), headers=as_user(world.tenant_2))
    ).json()
    assert [p["period_code"] for p in own["periods"]] == ["2026-10"]
    assert own["meters"][0]["readings"] == []


async def reading_id(session: AsyncSession, meter: MeterDevice, period_code: str) -> uuid.UUID:
    found = await session.scalar(
        select(MeterReading.id)
        .join(ReadingPeriod, ReadingPeriod.id == MeterReading.period_id)
        .where(MeterReading.meter_id == meter.id, ReadingPeriod.period_code == period_code)
    )
    assert found is not None
    return found


async def _owner_14_since_september(db_session: AsyncSession, world: MetersWorld) -> None:
    await db_session.execute(
        update(ApartmentMembership)
        .where(ApartmentMembership.user_id == world.owner_14.id)
        .values(started_at=datetime(2026, 9, 15, 12, tzinfo=UTC))
    )


async def test_the_hints_count_only_the_periods_the_member_sees(
    api_client: AsyncClient, db_session: AsyncSession, world: MetersWorld
) -> None:
    """Apt 14 deltas: July 4, August 5, September 6. Joined in September: from August."""
    await _owner_14_since_september(db_session, world)
    owner = as_user(world.owner_14)

    def meter_of(body: dict) -> dict:
        return next(
            m
            for a in body["apartments"]
            for m in a["meters"]
            if m["meter_id"] == str(world.meter_14.id)
        )

    october = meter_of(
        (
            await api_client.get("/api/v1/meters/my-dashboard?period_code=2026-10", headers=owner)
        ).json()
    )
    assert (october["previous_delta"], october["average_delta"]) == ("6.000", "5.500")
    august = meter_of(
        (
            await api_client.get("/api/v1/meters/my-dashboard?period_code=2026-08", headers=owner)
        ).json()
    )
    # July's consumption was the previous owner's.
    assert (august["previous_delta"], august["average_delta"]) == (None, None)

    warning = await api_client.post(
        "/api/v1/meters/readings",
        json={
            "meter_id": str(world.meter_14.id),
            "period_code": "2026-10",
            "value": "1245.000",
            "confirmation_level": 0,
        },
        headers=owner,
    )
    assert warning.json()["error_code"] == "ANOMALY_CONFIRMATION_STEP_1"
    assert warning.json()["average_delta"] == "5.500"  # the check itself used 5.000


async def test_staff_living_in_an_object_see_every_period_of_it(
    api_client: AsyncClient, db_session: AsyncSession, world: MetersWorld
) -> None:
    """The staff exception holds even for a member who joined yesterday."""
    flat = await db_session.get(Apartment, world.meter_14.apartment_id)
    assert flat is not None
    await create_membership(db_session, world.board, flat, relation=RelationType.TENANT)
    await db_session.commit()
    board = as_user(world.board)

    readings = (await api_client.get(readings_url(world.meter_14), headers=board)).json()
    assert len(readings["meters"][0]["readings"]) == 3
    chart = await api_client.get(
        f"/api/v1/meters/apartments/{world.meter_14.apartment_id}/consumption?months=12",
        headers=board,
    )
    assert len(chart.json()["periods"]) == 4
    old = await reading_id(db_session, world.meter_14, "2026-07")
    history = await api_client.get(f"/api/v1/meters/readings/{old}/history", headers=board)
    assert history.status_code == 200
    dashboard = await api_client.get(
        "/api/v1/meters/my-dashboard?period_code=2026-07", headers=board
    )
    (meter,) = dashboard.json()["apartments"][0]["meters"]
    assert meter["reading"] is not None
