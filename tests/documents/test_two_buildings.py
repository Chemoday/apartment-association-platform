"""The board of building B never reaches building A's documents and files (task 014, audit H-9).

Building A is the documents `world`; building B has a chairman and a board member of its own. A
document of A never shows in B's list, B cannot read, download, edit or delete it (403 or 404),
and B's storage usage does not count A's files.
"""

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from src.modules.property.schemas import BuildingRole
from tests.documents.test_documents import API, uploaded
from tests.factories import create_building, create_user
from tests.issues.conftest import IssueWorld
from tests.issues.test_api import as_user

DENIED = {403, 404}
USAGE = "/api/v1/files/usage"


@pytest.fixture
async def other(db_session: AsyncSession) -> dict:
    building = await create_building(db_session, "KÜ Teine 5")
    return {
        "chairman": await create_user(
            db_session, building, "Anna Teine", role=BuildingRole.CHAIRMAN
        ),
        "board": await create_user(db_session, building, "Peeter Teine", role=BuildingRole.BOARD),
    }


async def test_a_document_of_building_a_stays_out_of_reach_of_building_b(
    api_client: AsyncClient, world: IssueWorld, other: dict
) -> None:
    document = await uploaded(api_client, world.chairman, title="Minutes of A only")
    document_id = document["id"]

    wrong = []
    for who in ("chairman", "board"):
        headers = as_user(other[who])
        listed = await api_client.get(API, headers=headers)
        assert listed.status_code == 200, listed.text
        if document_id in listed.text or "Minutes of A only" in listed.text:
            wrong.append(f"{who}: lists A's document")
        attempts = (
            ("get", f"{API}/{document_id}", None),
            ("get", f"{API}/{document_id}/file", None),
            ("patch", f"{API}/{document_id}", {"title": "Taken over"}),
            ("delete", f"{API}/{document_id}", None),
        )
        for method, path, body in attempts:
            kwargs = {"headers": headers} | ({"json": body} if body is not None else {})
            response = await getattr(api_client, method)(path, **kwargs)
            if response.status_code not in DENIED:
                wrong.append(f"{who} {method} {path.removeprefix(API)}: {response.status_code}")
    assert wrong == []
    mine = await api_client.get(f"{API}/{document_id}", headers=as_user(world.chairman))
    assert mine.status_code == 200 and mine.json()["title"] == "Minutes of A only"


async def test_the_storage_usage_of_building_b_never_counts_the_files_of_a(
    api_client: AsyncClient, world: IssueWorld, other: dict
) -> None:
    headers = as_user(other["chairman"])
    before = await api_client.get(USAGE, headers=headers)
    assert before.status_code == 200, before.text
    own_before = await api_client.get(USAGE, headers=as_user(world.chairman))

    await uploaded(api_client, world.chairman, title="A large file of A")
    after = await api_client.get(USAGE, headers=headers)

    assert after.json() == before.json()
    own = await api_client.get(USAGE, headers=as_user(world.chairman))
    assert own.json() != own_before.json()  # A's own usage did grow
