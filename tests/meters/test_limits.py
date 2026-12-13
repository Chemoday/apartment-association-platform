"""Limits of readings (task 018, security review DOS-06): a resident changes a reading a bounded
number of times a day, and its history comes in pages."""

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.modules.meters.service import submission
from src.modules.property.models import Apartment
from tests.factories import LONG_AGO, create_membership, create_user
from tests.meters.conftest import MetersWorld
from tests.meters.test_api import API, as_user, submit


async def test_a_resident_changes_a_reading_a_bounded_number_of_times_a_day(
    api_client: AsyncClient,
    world: MetersWorld,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(submission, "READING_CHANGES_PER_METER_PER_DAY", 2)
    for value in ("116.000", "116.500", "117.000"):  # the first entry, then two changes
        response = await submit(api_client, world.owner_14, world.meter_14, value)
        assert response.status_code in (200, 201), response.text

    refused = await submit(api_client, world.owner_14, world.meter_14, "117.500")

    assert refused.status_code == 429
    body = refused.json()
    assert (body["error_code"], body["reason"]) == ("RATE_LIMITED", "READING_CHANGES")
    assert body["retry_after_seconds"] > 0
    assert refused.headers["Retry-After"] == str(body["retry_after_seconds"])
    # The same value again changes nothing, so it is never refused.
    same = await submit(api_client, world.owner_14, world.meter_14, "117.000")
    assert same.status_code == 200, same.text
    # Another person of the apartment has their own changes.
    family = await create_user(db_session, world.building, "Olga Petrova")
    apt_14 = await db_session.scalar(
        select(Apartment).where(Apartment.id == world.meter_14.apartment_id)
    )
    assert apt_14 is not None
    await create_membership(db_session, family, apt_14, started_at=LONG_AGO)
    theirs = await submit(api_client, family, world.meter_14, "116.900")
    assert theirs.status_code == 200, theirs.text
    # A board correction is never limited.
    board = await submit(
        api_client, world.chairman, world.meter_14, "117.200", reason="Photo checked"
    )
    assert board.status_code == 200, board.text


async def test_the_history_of_a_reading_comes_in_pages(
    api_client: AsyncClient, world: MetersWorld
) -> None:
    values = ("116.000", "116.500", "117.000", "117.500")
    for value in values:
        response = await submit(api_client, world.owner_14, world.meter_14, value)
        assert response.status_code in (200, 201), response.text
    reading_id = response.json()["reading_id"]

    first = await api_client.get(
        f"{API}/readings/{reading_id}/history", params={"limit": 3},
        headers=as_user(world.owner_14),
    )  # fmt: skip
    rest = await api_client.get(
        f"{API}/readings/{reading_id}/history", params={"limit": 3, "offset": 3},
        headers=as_user(world.owner_14),
    )  # fmt: skip

    assert first.status_code == 200, first.text
    assert (first.json()["total"], len(first.json()["entries"])) == (4, 3)
    assert [e["new_value"] for e in first.json()["entries"]] == ["116.000", "116.500", "117.000"]
    assert [e["new_value"] for e in rest.json()["entries"]] == ["117.500"]
    too_many = await api_client.get(
        f"{API}/readings/{reading_id}/history", params={"limit": 201},
        headers=as_user(world.owner_14),
    )  # fmt: skip
    assert too_many.status_code == 422
