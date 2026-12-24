"""Fixtures of the file storage tests: a prepared disk in a temporary directory, and a building
with one resident."""

from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from src.modules.files.service import LocalDisk
from src.modules.property.models import Building, User
from tests.factories import create_building, create_user


@pytest.fixture
def disk(tmp_path: Path) -> LocalDisk:
    disk = LocalDisk(tmp_path / "files")
    disk.prepare()
    return disk


@pytest.fixture
async def owner(db_session: AsyncSession) -> tuple[Building, User]:
    building = await create_building(db_session)
    user = await create_user(db_session, building, "Ivan Petrov")
    return building, user
