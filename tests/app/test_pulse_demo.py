"""The management pulse in demo mode (docs/API.md section 19): the demo header reaches no account
endpoint (section 7), so neither their counts."""

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.security import DEMO_USER_HEADER
from tests.factories import create_demo_building


async def test_the_demo_header_gets_the_board_blocks_but_no_account_counts(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    demo = await create_demo_building(db_session)

    response = await api_client.get(
        "/api/v1/management/pulse", headers={DEMO_USER_HEADER: str(demo.chairman.id)}
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["join_requests"], body["end_requests"], body["connections"]) == (None, None, None)
    assert body["maintenance"] == {"overdue": 0, "due": 0}
    assert body["storage"] == {"used_percent": 0, "level": "OK"}
