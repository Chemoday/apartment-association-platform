"""Service contacts (docs/API.md section 1, "Service contacts"; backend task 007): the public
list, the chairman's changes, the phone forms and the rules of a complete contact."""

import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.security import DEMO_USER_HEADER
from src.modules.property.models import ServiceContact
from src.modules.property.schemas import (
    CONTACTS_PER_BUILDING,
    BuildingRole,
    ServiceContactKind,
)
from tests.factories import DemoBuilding, create_building, create_demo_building, create_user

URL = "/api/v1/property/contacts"


def as_user(user_id: uuid.UUID) -> dict[str, str]:
    return {DEMO_USER_HEADER: str(user_id)}


@pytest.fixture
async def demo(db_session: AsyncSession) -> DemoBuilding:
    return await create_demo_building(db_session)


async def add(client: AsyncClient, demo: DemoBuilding, **body) -> dict:
    response = await client.post(URL, json=body, headers=as_user(demo.chairman.id))
    assert response.status_code == 201, response.text
    return response.json()


# --- The public list ------------------------------------------------------------------------------


async def test_the_list_needs_no_sign_in_and_starts_empty(
    api_client: AsyncClient, demo: DemoBuilding
) -> None:
    response = await api_client.get(URL)

    assert response.status_code == 200
    assert response.json() == {"contacts": []}


async def test_no_building_yet_is_not_found(api_client: AsyncClient) -> None:
    response = await api_client.get(URL)

    assert response.status_code == 404
    assert response.json()["error_code"] == "NOT_FOUND"


async def test_emergency_dispatch_first_then_by_position_then_as_added(
    api_client: AsyncClient, demo: DemoBuilding
) -> None:
    plumber = await add(api_client, demo, kind="PLUMBER", name="Plumber", phone="1343")
    lift = await add(api_client, demo, kind="ELEVATOR", name="Lift", details="Call the desk")
    await add(api_client, demo, kind="OTHER", name="Caretaker", details="Yard", position=0)
    dispatch = await add(
        api_client, demo, kind="EMERGENCY_DISPATCH", name="Dispatch", phone="112", position=500
    )

    assert (plumber["position"], lift["position"]) == (0, 1)  # each after the last one
    response = await api_client.get(URL)

    names = [contact["name"] for contact in response.json()["contacts"]]
    assert names == ["Dispatch", "Plumber", "Caretaker", "Lift"]
    assert response.json()["contacts"][0] == dispatch
    assert set(dispatch) == {"contact_id", "kind", "name", "phone", "details", "position"}


async def test_a_new_contact_after_position_999_stays_at_999(
    api_client: AsyncClient, demo: DemoBuilding
) -> None:
    await add(api_client, demo, kind="OTHER", name="Last", details="x", position=999)

    contact = await add(api_client, demo, kind="OTHER", name="After", details="y")

    assert contact["position"] == 999


# --- Phones ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("typed", "stored"),
    [
        ("+372 5000 0001", "+37250000001"),
        ("+372-5000-0001", "+37250000001"),
        ("112", "112"),
        ("1343", "1343"),
        ("123456", "123456"),
        (" 112 ", "112"),
    ],
)
async def test_phones_in_e164_or_as_a_short_service_number(
    api_client: AsyncClient, demo: DemoBuilding, typed: str, stored: str
) -> None:
    contact = await add(api_client, demo, kind="PLUMBER", name="Plumber", phone=typed)

    assert contact["phone"] == stored


@pytest.mark.parametrize("typed", ["12", "1234567", "5000 0001", "+1 23", "11 2", "+372 abc"])
async def test_other_phones_are_refused(
    api_client: AsyncClient, demo: DemoBuilding, typed: str
) -> None:
    response = await api_client.post(
        URL,
        json={"kind": "PLUMBER", "name": "Plumber", "phone": typed},
        headers=as_user(demo.chairman.id),
    )

    assert response.status_code == 422
    assert response.json()["error_code"] == "VALIDATION_ERROR"


# --- Complete contacts ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "body",
    [
        {"kind": "PLUMBER", "name": "Plumber"},
        {"kind": "PLUMBER", "name": "Plumber", "phone": " ", "details": ""},
        {"kind": "EMERGENCY_DISPATCH", "name": "Dispatch", "details": "Call someone"},
    ],
)
async def test_a_contact_needs_a_phone_or_details_and_dispatch_a_phone(
    api_client: AsyncClient, demo: DemoBuilding, body: dict
) -> None:
    response = await api_client.post(URL, json=body, headers=as_user(demo.chairman.id))

    assert response.status_code == 422
    assert response.json()["error_code"] == "CONTACT_INCOMPLETE"


async def test_details_keep_their_line_breaks(api_client: AsyncClient, demo: DemoBuilding) -> None:
    contact = await add(
        api_client, demo, kind="MANAGEMENT", name="Board", details="  Mon 17-19\ninfo@x.ee  "
    )

    assert contact["details"] == "Mon 17-19\ninfo@x.ee"
    assert contact["phone"] is None


@pytest.mark.parametrize(
    "body",
    [
        {"kind": "PLUMBER", "name": "", "phone": "112"},
        {"kind": "PLUMBER", "name": "x" * 121, "phone": "112"},
        {"kind": "PLUMBER", "name": "Plumber", "details": "x" * 501},
        {"kind": "PLUMBER", "name": "Plumber", "details": "a\x00b"},
        {"kind": "PLUMBER", "name": "Plumber", "phone": "112", "position": 1000},
        {"kind": "PLUMBER", "name": "Plumber", "phone": "112", "position": -1},
        {"kind": "CUSTOM", "name": "Plumber", "phone": "112"},
        {"kind": "PLUMBER", "name": "Plumber", "phone": "112", "hours": "24/7"},
    ],
)
async def test_invalid_input_is_a_validation_error(
    api_client: AsyncClient, demo: DemoBuilding, body: dict
) -> None:
    response = await api_client.post(URL, json=body, headers=as_user(demo.chairman.id))

    assert response.status_code == 422
    assert response.json()["error_code"] == "VALIDATION_ERROR"


# --- Changes --------------------------------------------------------------------------------------


async def test_patch_changes_only_the_fields_sent(
    api_client: AsyncClient, demo: DemoBuilding
) -> None:
    contact = await add(
        api_client, demo, kind="PLUMBER", name="Plumber", phone="1343", details="Weekdays"
    )

    response = await api_client.patch(
        f"{URL}/{contact['contact_id']}",
        json={"phone": None, "position": 7},
        headers=as_user(demo.chairman.id),
    )

    assert response.status_code == 200
    assert response.json() == {**contact, "phone": None, "position": 7}


async def test_patch_checks_the_result(api_client: AsyncClient, demo: DemoBuilding) -> None:
    dispatch = await add(
        api_client, demo, kind="EMERGENCY_DISPATCH", name="Dispatch", phone="112", details="24/7"
    )
    plumber = await add(api_client, demo, kind="PLUMBER", name="Plumber", details="Weekdays")
    chairman = as_user(demo.chairman.id)

    no_phone = await api_client.patch(
        f"{URL}/{dispatch['contact_id']}", json={"phone": None}, headers=chairman
    )
    to_dispatch = await api_client.patch(
        f"{URL}/{plumber['contact_id']}", json={"kind": "EMERGENCY_DISPATCH"}, headers=chairman
    )
    nothing_left = await api_client.patch(
        f"{URL}/{plumber['contact_id']}", json={"details": None}, headers=chairman
    )

    for response in (no_phone, to_dispatch, nothing_left):
        assert response.status_code == 422
        assert response.json()["error_code"] == "CONTACT_INCOMPLETE"
    assert (await api_client.get(URL)).json()["contacts"] == [dispatch, plumber]


@pytest.mark.parametrize("field", ["kind", "name", "position"])
async def test_patch_refuses_null_for_a_required_field(
    api_client: AsyncClient, demo: DemoBuilding, field: str
) -> None:
    contact = await add(api_client, demo, kind="PLUMBER", name="Plumber", phone="1343")

    response = await api_client.patch(
        f"{URL}/{contact['contact_id']}", json={field: None}, headers=as_user(demo.chairman.id)
    )

    assert response.status_code == 422
    assert response.json()["error_code"] == "VALIDATION_ERROR"


async def test_patch_records_who_changed_it(
    api_client: AsyncClient, demo: DemoBuilding, db_session: AsyncSession
) -> None:
    contact = await add(api_client, demo, kind="PLUMBER", name="Plumber", phone="1343")
    second = await create_user(db_session, demo.building, "Second Chairman", BuildingRole.CHAIRMAN)
    stamp = select(ServiceContact.updated_at, ServiceContact.updated_by_user_id).where(
        ServiceContact.id == uuid.UUID(contact["contact_id"])
    )
    added_at, added_by = (await db_session.execute(stamp)).one()

    response = await api_client.patch(
        f"{URL}/{contact['contact_id']}", json={"name": "Pipes"}, headers=as_user(second.id)
    )

    assert response.status_code == 200
    changed_at, changed_by = (await db_session.execute(stamp)).one()
    assert (added_by, changed_by) == (demo.chairman.id, second.id)
    assert changed_at > added_at
    assert "updated" not in response.text


async def test_the_last_emergency_dispatch_can_be_deleted(
    api_client: AsyncClient, demo: DemoBuilding
) -> None:
    dispatch = await add(api_client, demo, kind="EMERGENCY_DISPATCH", name="Dispatch", phone="112")

    response = await api_client.delete(
        f"{URL}/{dispatch['contact_id']}", headers=as_user(demo.chairman.id)
    )
    again = await api_client.delete(
        f"{URL}/{dispatch['contact_id']}", headers=as_user(demo.chairman.id)
    )

    assert response.status_code == 204
    assert again.status_code == 404
    assert again.json()["error_code"] == "CONTACT_NOT_FOUND"
    assert (await api_client.get(URL)).json() == {"contacts": []}


async def test_at_most_50_contacts_per_building(
    api_client: AsyncClient, demo: DemoBuilding, db_session: AsyncSession
) -> None:
    db_session.add_all(
        ServiceContact(
            building_id=demo.building.id,
            kind=ServiceContactKind.OTHER,
            name=f"Service {number}",
            details="x",
            position=number,
        )
        for number in range(CONTACTS_PER_BUILDING)
    )
    await db_session.flush()

    response = await api_client.post(
        URL,
        json={"kind": "OTHER", "name": "One more", "details": "x"},
        headers=as_user(demo.chairman.id),
    )

    assert response.status_code == 409
    assert response.json()["error_code"] == "CONTACT_LIMIT_REACHED"


# --- Who may change them --------------------------------------------------------------------------


@pytest.mark.parametrize("role", [BuildingRole.BOARD, BuildingRole.ACCOUNTANT, BuildingRole.USER])
async def test_only_the_chairman_changes_contacts(
    api_client: AsyncClient, demo: DemoBuilding, db_session: AsyncSession, role: BuildingRole
) -> None:
    contact = await add(api_client, demo, kind="PLUMBER", name="Plumber", phone="1343")
    other = await create_user(db_session, demo.building, "Someone Else", role=role)
    path = f"{URL}/{contact['contact_id']}"

    responses = [
        await api_client.post(
            URL, json={"kind": "OTHER", "name": "X", "details": "y"}, headers=as_user(other.id)
        ),
        await api_client.patch(path, json={"name": "X"}, headers=as_user(other.id)),
        await api_client.delete(path, headers=as_user(other.id)),
    ]

    assert [response.status_code for response in responses] == [403, 403, 403]
    assert (await api_client.get(URL)).json()["contacts"] == [contact]


async def test_changes_need_a_sign_in(api_client: AsyncClient, demo: DemoBuilding) -> None:
    contact = await add(api_client, demo, kind="PLUMBER", name="Plumber", phone="1343")
    path = f"{URL}/{contact['contact_id']}"

    responses = [
        await api_client.post(URL, json={"kind": "OTHER", "name": "X", "details": "y"}),
        await api_client.patch(path, json={"name": "X"}),
        await api_client.delete(path),
    ]

    assert [response.status_code for response in responses] == [401, 401, 401]


async def test_a_contact_of_another_building_is_not_found(
    api_client: AsyncClient, demo: DemoBuilding, db_session: AsyncSession
) -> None:
    contact = await add(api_client, demo, kind="PLUMBER", name="Plumber", phone="1343")
    elsewhere = await create_building(db_session, name="KÜ Other 1")
    chairman = await create_user(db_session, elsewhere, "Other Chairman", BuildingRole.CHAIRMAN)
    path = f"{URL}/{contact['contact_id']}"

    patched = await api_client.patch(path, json={"name": "X"}, headers=as_user(chairman.id))
    deleted = await api_client.delete(path, headers=as_user(chairman.id))

    for response in (patched, deleted):
        assert response.status_code == 404
        assert response.json()["error_code"] == "CONTACT_NOT_FOUND"
    row = await db_session.scalar(select(ServiceContact.name))
    assert row == "Plumber"


async def test_logs_carry_no_name_phone_or_details(
    api_client: AsyncClient, demo: DemoBuilding, log_capture
) -> None:
    contact = await add(
        api_client, demo, kind="PLUMBER", name="Juhan Plumber", phone="+372 5000 0001", details="Q7"
    )
    await api_client.patch(
        f"{URL}/{contact['contact_id']}", json={"name": "Mari"}, headers=as_user(demo.chairman.id)
    )
    await api_client.delete(f"{URL}/{contact['contact_id']}", headers=as_user(demo.chairman.id))

    for secret in ("Juhan", "Mari", "50000001", "Q7"):
        assert secret not in log_capture.raw
    events = [record["event"] for record in log_capture.records]
    assert {"service_contact_added", "service_contact_changed", "service_contact_deleted"} <= set(
        events
    )
