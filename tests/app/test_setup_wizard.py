"""The setup wizard's endpoints (docs/API.md section 1, "Setting up the building in the app",
epic E13 R7): the same core as the operator commands, behind the chairman."""

from datetime import UTC, datetime
from decimal import Decimal as D
from pathlib import Path

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.app.filling import router as filling_router
from src.app.filling.compare import RegisterWarningCode
from src.app.filling.layout import ProblemCode
from src.app.filling.service import SetupReason, SetupState, setup_status
from src.app.filling.template import MAX_FILE_BYTES, FileProblem
from src.core.config import get_settings
from src.core.instance import InstanceRecord
from src.core.security import DEMO_USER_HEADER
from src.main import create_app
from src.modules.meters.models import MeterDevice
from src.modules.property.models import Apartment, Building, BuildingRegistryRecord, User
from src.modules.property.registry import dump_block
from src.modules.property.schemas import BuildingRole
from src.plugins.countries.ee.facts import EEBuilding, EEBuildingFacts, EESource, EEUnit, UnitKind
from tests.factories import create_building, create_meter, create_user

API = "/api/v1/setup"


@pytest.fixture
def app(span_exporter) -> FastAPI:
    """The app with the Estonian register on, so a stored block can be drafted from."""
    settings = get_settings().model_copy(
        update={"ENABLED_PLUGINS": "common.csv_export,countries.ee.building_registry"}
    )
    return create_app(settings)


def as_user(user: User) -> dict[str, str]:
    return {DEMO_USER_HEADER: str(user.id)}


async def real_building(session: AsyncSession, demo: bool = False) -> tuple[Building, User]:
    session.add(InstanceRecord(id=1, instance_id="assoc-1", demo=demo))
    building = await create_building(session)
    chairman = await create_user(session, building, "Kati Kask", role=BuildingRole.CHAIRMAN)
    await session.commit()
    return building, chairman


def flat(number: str, entrance: str = "1", area: str = "48,20", **meter: str) -> dict:
    return {"apartment": number, "entrance": entrance, "area_m2": area, **meter}


def body(*cells: dict) -> dict:
    return {"rows": [{"ref": ref, "cells": c} for ref, c in enumerate(cells, start=1)]}


async def count(session: AsyncSession, model) -> int:
    return await session.scalar(select(func.count()).select_from(model))


# --- Who and when ------------------------------------------------------------------------------


async def test_only_the_chairman_may_set_up(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    building, _ = await real_building(db_session)
    board = await create_user(db_session, building, "Peeter Saar", role=BuildingRole.BOARD)
    await db_session.commit()
    for method, path in (("GET", ""), ("POST", "/check"), ("POST", "/apply")):
        response = await api_client.request(
            method, API + path, headers=as_user(board), json=body(flat("1"))
        )
        assert (response.status_code, response.json()["error_code"]) == (403, "FORBIDDEN")


async def test_the_state_tells_whether_the_wizard_is_open(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    building, chairman = await real_building(db_session)
    state = (await api_client.get(API, headers=as_user(chairman))).json()
    assert (state["state"], state["reason"]) == ("OPEN", None)
    assert state["register"] == {"enabled": True, "has_block": False}
    assert [c["name"] for c in state["columns"] if c["required"]] == [
        "apartment",
        "entrance",
        "area_m2",
        "resource",
    ]
    electricity = next(r for r in state["resources"] if r["type"] == "ELECTRICITY")
    assert electricity == {
        "type": "ELECTRICITY",
        "units": ["kWh", "MWh"],
        "default_unit": "kWh",
        "default_limit": "1000.000",
        "building_default_limit": "20000.000",
    }
    # A building meter alone fills the building.
    await create_meter(db_session, building, None)
    await db_session.commit()
    state = (await api_client.get(API, headers=as_user(chairman))).json()
    assert (state["state"], state["reason"]) == ("FILLED", None)
    refused = await api_client.post(f"{API}/check", headers=as_user(chairman), json=body(flat("1")))
    assert (refused.status_code, refused.json()["error_code"]) == (409, "SETUP_NOT_OPEN")
    assert refused.json()["state"] == "FILLED"


async def test_a_demo_installation_is_never_set_up(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    _, chairman = await real_building(db_session, demo=True)
    state = (await api_client.get(API, headers=as_user(chairman))).json()
    assert (state["state"], state["reason"]) == ("NOT_AVAILABLE", "DEMO_INSTALLATION")
    draft = await api_client.post(
        f"{API}/draft", headers=as_user(chairman), json={"source": "COUNT", "apartments": 3}
    )
    assert draft.status_code == 409


# --- The draft -----------------------------------------------------------------------------------


async def test_a_counted_draft_has_entrances_parking_garages_and_building_meters(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    _, chairman = await real_building(db_session)
    response = await api_client.post(
        f"{API}/draft",
        headers=as_user(chairman),
        json={
            "source": "COUNT",
            "apartments": 4,
            "entrances": "1-2,3-4",
            "parking": 2,
            "garages": 1,
            "meters": "COLD_WATER",
        },
    )
    assert response.status_code == 200, response.text
    rows = response.json()["rows"]
    assert [r["ref"] for r in rows] == list(range(1, 9))
    cells = [r["cells"] for r in rows]
    assert [(c["apartment"], c["entrance"]) for c in cells[:4]] == [
        ("1", "1"),
        ("2", "1"),
        ("3", "2"),
        ("4", "2"),
    ]
    assert cells[4:7] == [
        {"apartment": "1", "kind": "PARKING"},
        {"apartment": "2", "kind": "PARKING"},
        {"apartment": "1", "kind": "GARAGE"},
    ]
    assert cells[7] == {"resource": "COLD_WATER", "unit": "m3"}  # the building's own meter
    assert response.json()["left_out"] == []


@pytest.mark.parametrize(
    ("options", "reason"),
    [
        ({"source": "COUNT", "apartments": 4, "entrances": "1-3"}, "INVALID_ENTRANCES"),
        ({"source": "COUNT", "apartments": 4, "meters": "WATER"}, "INVALID_METERS"),
        ({"source": "REGISTER"}, "NO_REGISTER_BLOCK"),
    ],
)
async def test_a_wrong_draft_option_names_its_reason(
    api_client: AsyncClient, db_session: AsyncSession, options: dict, reason: str
) -> None:
    _, chairman = await real_building(db_session)
    response = await api_client.post(f"{API}/draft", headers=as_user(chairman), json=options)
    assert (response.status_code, response.json()["error_code"]) == (422, "SETUP_DRAFT_INVALID")
    assert response.json()["reason"] == reason


async def test_a_count_needs_its_source(api_client: AsyncClient, db_session: AsyncSession) -> None:
    _, chairman = await real_building(db_session)
    for options in ({"source": "COUNT"}, {"source": "REGISTER", "apartments": 3}):
        response = await api_client.post(f"{API}/draft", headers=as_user(chairman), json=options)
        assert (response.status_code, response.json()["error_code"]) == (422, "VALIDATION_ERROR")


async def test_the_register_draft_reads_the_stored_block_only(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    building, chairman = await real_building(db_session)
    block = EEBuildingFacts(
        source=EESource(building_code="100000001", fetched_at=datetime(2026, 12, 3, tzinfo=UTC)),
        building=EEBuilding(),
        units=[
            EEUnit(number="1", kind=UnitKind.NON_RESIDENTIAL, area_m2=D("20.0")),
            EEUnit(number="2", kind=UnitKind.APARTMENT, area_m2=D("48.456"), entrance_floor=1),
        ],
    )
    db_session.add(BuildingRegistryRecord(building_id=building.id, proposal=dump_block(block)))
    await db_session.commit()
    assert (await api_client.get(API, headers=as_user(chairman))).json()["register"] == {
        "enabled": True,
        "has_block": True,
    }
    response = await api_client.post(
        f"{API}/draft",
        headers=as_user(chairman),
        json={"source": "REGISTER", "meters": "COLD_WATER", "building_meters": False},
    )
    assert response.status_code == 200, response.text
    assert [r["cells"] for r in response.json()["rows"]] == [
        {
            "apartment": "2",
            "entrance": "",
            "floor": "1",
            "area_m2": "48,46",
            "resource": "COLD_WATER",
            "unit": "m3",
        }
    ]
    assert response.json()["left_out"] == [{"number": "1", "reason": "NON_RESIDENTIAL"}]


async def test_the_draft_downloads_as_the_template_file(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    _, chairman = await real_building(db_session)
    response = await api_client.post(
        f"{API}/draft/csv",
        headers=as_user(chairman),
        json={"source": "COUNT", "apartments": 2, "meters": "COLD_WATER"},
    )
    assert response.status_code == 200
    assert response.headers["content-type"] == "text/csv; charset=utf-8"
    assert "building-template.csv" in response.headers["content-disposition"]
    lines = response.content.decode("utf-8-sig").splitlines()
    assert lines[0].startswith("apartment;entrance;floor;area_m2;resource")
    assert len(lines) == 4  # the header, two apartments, the building meter


# --- The chairman's file --------------------------------------------------------------------------


async def test_an_uploaded_file_becomes_rows_by_spreadsheet_row(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    _, chairman = await real_building(db_session)
    data = "﻿Apartment;Entrance;Area m2;Resource;Notes\r\n\r\n14;1;45,36;COLD_WATER;x\r\n"
    response = await api_client.post(
        f"{API}/csv",
        headers={**as_user(chairman), "Content-Type": "text/csv"},
        content=data.encode("utf-8"),
    )
    assert response.status_code == 200, response.text
    assert response.json() == {
        "rows": [
            {
                "ref": 3,
                "cells": {
                    "apartment": "14",
                    "entrance": "1",
                    "area_m2": "45,36",
                    "resource": "COLD_WATER",
                },
            }
        ],
        "ignored_columns": ["Notes"],
    }


@pytest.mark.parametrize(
    ("data", "reason", "row"),
    [
        (b"\xff\xfeapartment", "NOT_UTF8", None),
        (b"apartment;entrance\r\n", "BAD_HEADER", 1),
        (b"apartment;entrance;area_m2;resource\r\n1;1;40\r\n", "CELL_COUNT", 2),
        (
            b"apartment;entrance;area_m2;resource;location\r\n1;1;40;COLD_WATER;"
            + b"x" * 201
            + b"\r\n",
            "CELL_TOO_LONG",
            2,
        ),
    ],
)
async def test_a_file_that_cannot_be_read_names_its_reason(
    api_client: AsyncClient, db_session: AsyncSession, data: bytes, reason: str, row: int | None
) -> None:
    _, chairman = await real_building(db_session)
    response = await api_client.post(
        f"{API}/csv", headers={**as_user(chairman), "Content-Type": "text/csv"}, content=data
    )
    assert (response.status_code, response.json()["error_code"]) == (422, "INVALID_FILE")
    assert (response.json()["reason"], response.json()["row"]) == (reason, row)


# --- Check and apply ------------------------------------------------------------------------------


async def test_the_check_names_every_problem_by_cell_and_code(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    _, chairman = await real_building(db_session)
    response = await api_client.post(
        f"{API}/check",
        headers=as_user(chairman),
        json=body(flat("1", entrance="0", resource="COLD_WATER"), flat("2", area="abc")),
    )
    assert response.status_code == 200
    report = response.json()
    assert report["ok"] is False
    assert [(p["ref"], p["column"], p["code"]) for p in report["problems"]] == [
        (1, "entrance", "OUT_OF_RANGE"),
        (2, "area_m2", "NOT_A_NUMBER"),
    ]
    assert report["problems"][0]["details"] == {"minimum": "1", "maximum": "99"}
    assert report["counts"]["apartments"] == 0
    assert await count(db_session, Apartment) == 0  # a check never writes


async def test_rows_with_unknown_columns_or_shared_refs_are_refused(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    _, chairman = await real_building(db_session)
    for payload in (
        {"rows": [{"ref": 1, "cells": {"owner_email": "x"}}]},
        {"rows": [{"ref": 1, "cells": flat("1")}, {"ref": 1, "cells": flat("2")}]},
    ):
        response = await api_client.post(f"{API}/check", headers=as_user(chairman), json=payload)
        assert (response.status_code, response.json()["error_code"]) == (422, "VALIDATION_ERROR")


async def test_the_check_warns_where_the_rows_differ_from_the_register(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    building, chairman = await real_building(db_session)
    block = EEBuildingFacts(
        source=EESource(building_code="100000001", fetched_at=datetime(2026, 12, 3, tzinfo=UTC)),
        building=EEBuilding(),
        units=[
            EEUnit(number="1", kind=UnitKind.APARTMENT, area_m2=D("45.36")),
            EEUnit(number="2", kind=UnitKind.APARTMENT, area_m2=D("50")),
        ],
    )
    db_session.add(BuildingRegistryRecord(building_id=building.id, accepted=dump_block(block)))
    await db_session.commit()
    report = (
        await api_client.post(
            f"{API}/check",
            headers=as_user(chairman),
            json=body(flat("1", area="4536", resource="COLD_WATER"), flat("K1", area="80")),
        )
    ).json()
    assert report["ok"] is True
    assert report["warnings"] == [
        {"code": "REGISTER_HAS_MORE", "numbers": ["2"], "area_m2": None, "register_area_m2": None},
        {"code": "NOT_IN_REGISTER", "numbers": ["K1"], "area_m2": None, "register_area_m2": None},
        {
            "code": "AREA_DIFFERS",
            "numbers": ["1"],
            "area_m2": "4536.00",
            "register_area_m2": "45.36",
        },
    ]


async def test_apply_lays_the_building_out_once(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    _, chairman = await real_building(db_session)
    rows = body(
        flat("1", resource="COLD_WATER"),
        flat("1", resource="HOT_WATER"),
        flat("2", area="50,555"),
        {"apartment": "1", "kind": "PARKING"},
        {"resource": "COLD_WATER"},
    )
    response = await api_client.post(f"{API}/apply", headers=as_user(chairman), json=rows)
    assert response.status_code == 200, response.text
    assert response.json()["counts"] == {
        "apartments": 2,
        "parking": 1,
        "garages": 0,
        "apartment_meters": 2,
        "building_meters": 1,
        "rounded_areas": 1,
    }
    assert (await count(db_session, Apartment), await count(db_session, MeterDevice)) == (3, 3)
    state = (await api_client.get(API, headers=as_user(chairman))).json()
    assert state["state"] == "FILLED"
    again = await api_client.post(f"{API}/apply", headers=as_user(chairman), json=rows)
    assert (again.status_code, again.json()["error_code"]) == (409, "SETUP_NOT_OPEN")
    assert await count(db_session, Apartment) == 3


async def test_apply_with_problems_writes_nothing(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    _, chairman = await real_building(db_session)
    response = await api_client.post(
        f"{API}/apply",
        headers=as_user(chairman),
        json=body(flat("1", resource="COLD_WATER"), flat("2", entrance="")),
    )
    assert (response.status_code, response.json()["error_code"]) == (422, "LAYOUT_INVALID")
    assert [(p["ref"], p["code"]) for p in response.json()["problems"]] == [(2, "REQUIRED")]
    assert await count(db_session, Apartment) == 0


async def test_a_file_larger_than_the_cap_is_refused_before_it_is_read(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    _, chairman = await real_building(db_session)
    response = await api_client.post(
        f"{API}/csv",
        headers={**as_user(chairman), "Content-Type": "text/csv"},
        content=b"x" * (MAX_FILE_BYTES + 1),
    )
    assert (response.status_code, response.json()["error_code"]) == (413, "FILE_TOO_LARGE")


async def test_a_country_without_a_register_cannot_draft_from_it(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    building, chairman = await real_building(db_session)
    building.country_code = "LV"
    await db_session.commit()
    state = (await api_client.get(API, headers=as_user(chairman))).json()
    assert state["register"] == {"enabled": False, "has_block": False}
    response = await api_client.post(
        f"{API}/draft", headers=as_user(chairman), json={"source": "REGISTER"}
    )
    assert (response.status_code, response.json()["error_code"]) == (404, "REGISTRY_NOT_ENABLED")


async def test_a_register_without_apartments_is_drafted_by_count_instead(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    building, chairman = await real_building(db_session)
    block = EEBuildingFacts(
        source=EESource(building_code="100000001", fetched_at=datetime(2026, 12, 3, tzinfo=UTC)),
        building=EEBuilding(),
        units=[EEUnit(number="1", kind=UnitKind.NON_RESIDENTIAL, area_m2=D("20.0"))],
    )
    db_session.add(BuildingRegistryRecord(building_id=building.id, proposal=dump_block(block)))
    await db_session.commit()
    response = await api_client.post(
        f"{API}/draft", headers=as_user(chairman), json={"source": "REGISTER"}
    )
    assert (response.status_code, response.json()["reason"]) == (422, "REGISTER_EMPTY")


async def test_an_installation_without_a_building_is_not_available(
    db_session: AsyncSession,
) -> None:
    db_session.add(InstanceRecord(id=1, instance_id="assoc-1", demo=False))
    await db_session.flush()
    status = await setup_status(db_session)
    assert (status.state, status.reason) == (SetupState.NOT_AVAILABLE, SetupReason.NO_BUILDING)


async def test_a_chairman_of_another_building_is_refused(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    db_session.add(InstanceRecord(id=1, instance_id="assoc-1", demo=False))
    first, second = await create_building(db_session), await create_building(db_session, "Teine")
    other = max(first, second, key=lambda b: b.id)  # the installation's building is the first id
    chairman = await create_user(db_session, other, "Kati Kask", role=BuildingRole.CHAIRMAN)
    await db_session.commit()
    response = await api_client.post(
        f"{API}/check", headers=as_user(chairman), json=body(flat("1"))
    )
    assert (response.status_code, response.json()["error_code"]) == (403, "FORBIDDEN")


async def test_no_cell_reaches_the_logs(
    api_client: AsyncClient, db_session: AsyncSession, log_capture
) -> None:
    _, chairman = await real_building(db_session)
    secret = "SN-PRIVATE-4711"
    rows = body(flat("1", resource="COLD_WATER", serial_number=secret, location="Kook-9"))
    assert (await api_client.post(f"{API}/check", headers=as_user(chairman), json=rows)).json()[
        "ok"
    ]
    applied = await api_client.post(f"{API}/apply", headers=as_user(chairman), json=rows)
    assert applied.status_code == 200
    assert "building_set_up" in log_capture.raw
    assert secret not in log_capture.raw and "Kook-9" not in log_capture.raw


def test_every_code_of_the_wizard_is_in_the_contract() -> None:
    """A new code must not skip docs/API.md section 1 ("Setting up the building in the app")."""
    contract = (Path(__file__).parents[2] / "docs" / "API.md").read_text(encoding="utf-8")
    section = contract[contract.index("### Setting up the building in the app") :]
    section = section[: section.index("### Apartment cards")]
    codes = [
        *ProblemCode,
        *FileProblem,
        *SetupReason,
        *SetupState,
        *RegisterWarningCode,
        "INVALID_ENTRANCES",
        "INVALID_METERS",
        "NO_REGISTER_BLOCK",
        "REGISTER_EMPTY",
    ]
    missing = [str(code) for code in codes if f"`{code}`" not in section]
    assert missing == []


# --- Resources (audit M-15) ----------------------------------------------------------------------


async def test_no_transaction_is_held_while_the_file_arrives(
    api_client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A slow upload of up to 3 minutes must not keep a pooled connection in a transaction."""
    _, chairman = await real_building(db_session)
    held: list[bool] = []
    real_read = filling_router.read_body

    async def read_body(*args, **kwargs):
        held.append(db_session.in_transaction())
        return await real_read(*args, **kwargs)

    monkeypatch.setattr(filling_router, "read_body", read_body)
    data = "apartment;entrance;area_m2;resource\r\n14;1;45,36;COLD_WATER\r\n"

    response = await api_client.post(
        f"{API}/csv",
        headers={**as_user(chairman), "Content-Type": "text/csv"},
        content=data.encode("utf-8"),
    )

    assert response.status_code == 200, response.text
    assert held == [False]


async def test_a_draft_longer_than_the_check_accepts_is_refused(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    """The check takes at most MAX_ROWS rows: a draft must never offer more."""
    _, chairman = await real_building(db_session)

    response = await api_client.post(
        f"{API}/draft",
        headers=as_user(chairman),
        json={"source": "COUNT", "apartments": 1000,
              "meters": "COLD_WATER:4,HOT_WATER:4,ELECTRICITY:3"},
    )  # fmt: skip

    assert response.status_code == 422, response.status_code
    assert (response.json()["error_code"], response.json()["reason"]) == (
        "SETUP_DRAFT_INVALID",
        "TOO_MANY_ROWS",
    )
