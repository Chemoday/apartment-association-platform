"""An account's slot covers the re-encoding of its photo (task 018, security review DOS-07): one
account cannot fill the queue of photos being re-encoded, and its failed uploads count."""

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.images import EncodedPhoto
from src.modules.files.models import FileUploadFailure
from src.modules.files.service import UploadGate
from tests.issues.conftest import IssueWorld
from tests.issues.test_api import reported
from tests.issues.test_photos import upload


async def test_the_uploaders_slot_is_held_while_the_photo_is_re_encoded(
    api_client: AsyncClient, world: IssueWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    issue = await reported(api_client, world.owner_14)
    original = UploadGate.reencode
    seen: list[dict] = []

    async def watched(self: UploadGate, data: bytes) -> EncodedPhoto:
        seen.append(dict(self._bodies_of))
        return await original(self, data)

    monkeypatch.setattr(UploadGate, "reencode", watched)

    response = await upload(api_client, world.owner_14, issue["id"])

    assert response.status_code == 201, response.text
    assert seen == [{world.owner_14.id: 1}]


async def test_a_photo_that_is_no_image_counts_as_a_failed_upload(
    api_client: AsyncClient, world: IssueWorld, db_session: AsyncSession
) -> None:
    issue = await reported(api_client, world.owner_14)

    response = await upload(api_client, world.owner_14, issue["id"], b"\xff\xd8 not a jpeg")

    assert response.status_code in (415, 422), response.text
    reasons = list(
        await db_session.scalars(
            select(FileUploadFailure.reason).where(FileUploadFailure.user_id == world.owner_14.id)
        )
    )
    assert reasons == [response.json()["error_code"]]
