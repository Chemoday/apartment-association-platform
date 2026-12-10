"""The management pulse (backend task 010, docs/API.md section 19): the counts of the dashboard
strip, the blocks each role gets, and that each count follows the rule of the list it stands
for."""

# ruff: noqa: F811 (fixtures imported from the auth tests are redefined names to pytest)

from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.event_bus import InMemoryEventBus
from src.core.exceptions import DomainError
from src.modules.auth.models import AuthJoinRequest
from src.modules.files.schemas import StorageLevel
from src.modules.files.service import ALERT_THRESHOLDS, MB, PULSE_LEVELS, LocalDisk
from src.modules.maintenance.service import MaintenanceService
from src.modules.property.schemas import BuildingRole
from src.modules.property.service import ProfileService
from tests.auth.test_invitations import (  # noqa: F401 (fixtures used by name)
    API,
    app,
    as_,
    client,
    drain,
    mail_settings,
    sign_in,
    unique,
    world,
)
from tests.auth.test_owner_change_requests import board, owner_membership, propose  # noqa: F401
from tests.factories import create_apartment, create_building, create_user
from tests.files.test_file_usage import _alerts, _photo, disk, store_with_bus  # noqa: F401
from tests.maintenance.conftest import local_today

PULSE = "/api/v1/management/pulse"


async def caller_of(db_session: AsyncSession, user):
    """The caller as the routes see it (get_current_user)."""
    return await ProfileService(db_session).get_current_user(user.id)


async def _task(client: AsyncClient, headers: dict, due_in_days: int) -> dict:
    response = await client.post(
        "/api/v1/maintenance/tasks",
        json={
            "title": f"Task due in {due_in_days}",
            "period_unit": "MONTH",
            "period_count": 12,
            "lead_days": 14,
            "first_due_date": (local_today() + timedelta(days=due_in_days)).isoformat(),
        },
        headers=headers,
    )
    assert response.status_code == 201, response.text
    return response.json()


async def _join_request(db_session: AsyncSession, world) -> None:
    db_session.add(
        AuthJoinRequest(
            building_id=world.building.id,
            apartment_id=world.apt_2.id,
            full_name="Mari Maasikas",
            phone="+37255555555",
            email=unique("mari"),
            created_at=datetime.now(UTC),
        )
    )
    await db_session.flush()


async def test_the_chairman_gets_every_block_with_its_counts(
    client: AsyncClient, world, db_session: AsyncSession
) -> None:
    chairman = as_(world, world.chairman)
    await _join_request(db_session, world)
    await _task(client, chairman, -3)  # overdue from the start
    await _task(client, chairman, 5)  # due: within its 14 days of lead
    await _task(client, chairman, 60)  # upcoming: not counted

    response = await client.get(PULSE, headers=chairman)

    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {
        "join_requests": {"waiting": 1},
        "end_requests": {"pending": 0, "actionable": 0},
        "maintenance": {"overdue": 1, "due": 1},
        "connections": {"connected": 1, "objects": 3},  # Ivan Petrov owns apartment 14
        "storage": {"used_percent": 0, "level": "OK"},
    }


async def test_actionable_follows_the_rules_of_the_end_request_list(
    client: AsyncClient, world, board, db_session: AsyncSession
) -> None:
    membership = await owner_membership(db_session, world)
    proposed = await propose(client, as_(world, world.chairman), membership.id)
    assert proposed.status_code == 201, proposed.text
    await drain(client)

    for user in (world.chairman, board):
        headers = as_(world, user)
        pulse = (await client.get(PULSE, headers=headers)).json()["end_requests"]
        listed = (
            await client.get(f"{API}/end-requests", params={"status": "PENDING"}, headers=headers)
        ).json()
        mine = sum(1 for r in listed["requests"] if r["can_confirm"] or r["can_reject"])
        assert pulse == {"pending": listed["total"], "actionable": mine}
    # The proposer waits for a second member; the second member can act.
    assert (await client.get(PULSE, headers=as_(world, world.chairman))).json()["end_requests"][
        "actionable"
    ] == 0
    assert (await client.get(PULSE, headers=as_(world, board))).json()["end_requests"][
        "actionable"
    ] == 1


async def test_the_board_gets_no_join_requests_and_no_connections(
    client: AsyncClient, world, board, db_session: AsyncSession
) -> None:
    await _join_request(db_session, world)

    body = (await client.get(PULSE, headers=as_(world, board))).json()

    assert body["join_requests"] is None and body["connections"] is None
    assert body["end_requests"] == {"pending": 0, "actionable": 0}
    assert body["maintenance"] == {"overdue": 0, "due": 0}
    assert body["storage"]["level"] == "OK"


async def test_the_accountant_and_a_resident_are_forbidden(
    client: AsyncClient, world, db_session: AsyncSession, mail_settings
) -> None:
    for user in (world.accountant, world.owner_14):
        if str(user.id) not in world.headers:
            world.headers[str(user.id)] = await sign_in(db_session, mail_settings, user)
        response = await client.get(PULSE, headers=as_(world, user))
        assert (response.status_code, response.json()["error_code"]) == (403, "FORBIDDEN")
    assert (await client.get(PULSE)).status_code == 401


async def test_another_building_and_tasks_paused_or_archived_do_not_count(
    client: AsyncClient, world, db_session: AsyncSession
) -> None:
    chairman = as_(world, world.chairman)
    other = await create_building(db_session, name="KÜ Tamme 3")
    other_apartment = await create_apartment(db_session, other, "1")
    db_session.add(
        AuthJoinRequest(
            building_id=other.id,
            apartment_id=other_apartment.id,
            full_name="Teine Inimene",
            phone="+37255555556",
            email=unique("other"),
            created_at=datetime.now(UTC),
        )
    )
    await db_session.flush()
    for action in ("pause", "archive"):
        task = await _task(client, chairman, -3)  # overdue, then paused or archived
        acted = await client.post(
            f"/api/v1/maintenance/tasks/{task['id']}/{action}", headers=chairman
        )
        assert acted.status_code == 200, acted.text

    body = (await client.get(PULSE, headers=chairman)).json()

    assert body["join_requests"] == {"waiting": 0}
    assert body["maintenance"] == {"overdue": 0, "due": 0}


async def test_the_storage_level_follows_the_alerts_on_real_files(
    db_session: AsyncSession, disk: LocalDisk
) -> None:
    building = await create_building(db_session)
    chairman = await create_user(db_session, building, "Mari Tamm", role=BuildingRole.CHAIRMAN)
    bus = InMemoryEventBus()
    files = store_with_bus(db_session, disk, bus)
    caller = await caller_of(db_session, chairman)

    # A quota of 10 MB keeps 2 MB for official votes: the room for files is 8 MB.
    await _photo(files, building, chairman, 5 * MB)  # 62% of the room
    assert (await files.pulse(caller)).level == StorageLevel.OK
    await _photo(files, building, chairman, 1 * MB)  # 75%: the 70% alert
    assert (await files.pulse(caller)).level == StorageLevel.HIGH
    await _photo(files, building, chairman, 3 * MB // 2)  # 93%: the 90% alert
    pulse = await files.pulse(caller)
    assert (pulse.level, pulse.used_percent) == (StorageLevel.CRITICAL, 75)
    assert [a.threshold for a in _alerts(db_session, bus)] == [70, 90]  # the same thresholds


def test_every_alert_threshold_has_its_level() -> None:
    assert set(PULSE_LEVELS) == set(ALERT_THRESHOLDS)


async def test_the_modules_refuse_a_caller_outside_the_board(
    db_session: AsyncSession, disk: LocalDisk
) -> None:
    building = await create_building(db_session)
    accountant = await create_user(db_session, building, "Anna Kask", role=BuildingRole.ACCOUNTANT)
    caller = await caller_of(db_session, accountant)

    for count in (
        lambda: MaintenanceService(db_session).pulse(caller),
        lambda: store_with_bus(db_session, disk, InMemoryEventBus()).pulse(caller),
    ):
        with pytest.raises(DomainError) as refused:
            await count()
        assert refused.value.status_code == 403


async def test_signed_in_in_demo_mode_gets_everything_but_join_requests(
    client: AsyncClient, world, db_session: AsyncSession
) -> None:
    app = client._transport.app  # type: ignore[attr-defined]
    app.state.settings = app.state.settings.model_copy(update={"DEMO_MODE_ENABLED": True})
    await _join_request(db_session, world)

    body = (await client.get(PULSE, headers=as_(world, world.chairman))).json()

    assert body["join_requests"] is None  # demo mode has no join requests
    assert body["end_requests"] == {"pending": 0, "actionable": 0}
    assert body["connections"] == {"connected": 1, "objects": 3}
