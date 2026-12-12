"""Fixtures of the module auth tests."""

from collections.abc import AsyncIterator

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from src.core.database import build_engine
from tests.db_utils import MigratedDatabase


@pytest.fixture
async def engine(migrated_database: MigratedDatabase) -> AsyncIterator[AsyncEngine]:
    """A scratch database with its own engine: one connection per request, so the race tests
    commit for real and other connections see it."""
    async with migrated_database() as url:
        engine = build_engine(url)
        yield engine
        await engine.dispose()
