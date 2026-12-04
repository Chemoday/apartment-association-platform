"""The migrations of the start-up step ``python -m src.core.startup migrate`` (src/core/startup.py).

Upgrades the database to the newest revision this image knows. During a rollback the database
can already be at a revision from a newer release that this image does not contain; plain
``alembic upgrade head`` would crash the container in that case. Because migrations are kept
backward compatible (expand/contract), the older image can run on the newer schema, so the
step logs a warning and skips instead.
"""

import asyncio
from enum import StrEnum
from functools import lru_cache
from pathlib import Path

import structlog
from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy.ext.asyncio import create_async_engine

from src.core.config import settings

ALEMBIC_INI = Path(__file__).resolve().parents[2] / "alembic.ini"

logger = structlog.get_logger(__name__)


class MigrationAction(StrEnum):
    UPGRADE = "upgrade"
    SKIP_SCHEMA_AHEAD = "skip_schema_ahead"


def plan_migration(current_revisions: set[str], known_revisions: set[str]) -> MigrationAction:
    """Decide what to do given the database's current heads and the revisions in this image."""
    if current_revisions - known_revisions:
        return MigrationAction.SKIP_SCHEMA_AHEAD
    return MigrationAction.UPGRADE


def _read_heads(sync_connection) -> tuple[str, ...]:
    return MigrationContext.configure(sync_connection).get_current_heads()


async def _current_revisions(database_url: str) -> set[str]:
    engine = create_async_engine(database_url)
    try:
        async with engine.connect() as connection:
            heads = await connection.run_sync(_read_heads)
    finally:
        await engine.dispose()
    return set(heads)


def alembic_config(database_url: str, lock_timeout_seconds: int | None = None) -> Config:
    config = Config(str(ALEMBIC_INI))
    # ConfigParser interpolation: a literal "%" (e.g. in a password) must be doubled.
    config.set_main_option("sqlalchemy.url", database_url.replace("%", "%%"))
    if lock_timeout_seconds is not None:  # read by alembic/env.py (epic E17 H6)
        config.set_main_option("lock_timeout", f"{lock_timeout_seconds}s")
    return config


@lru_cache(maxsize=1)
def _script() -> ScriptDirectory:
    """The migrations of this image; they never change while it runs."""
    return ScriptDirectory.from_config(Config(str(ALEMBIC_INI)))


def image_head() -> str | None:
    """The newest migration revision of this image (/health/detail, docs/API.md section 16)."""
    return _script().get_current_head()


@lru_cache(maxsize=1)
def image_revisions() -> frozenset[str]:
    """Every migration revision this image knows."""
    return frozenset(revision.revision for revision in _script().walk_revisions())


def run_startup_migrations(
    database_url: str | None = None, lock_timeout_seconds: int | None = None
) -> MigrationAction:
    database_url = database_url or settings.DATABASE_URL
    config = alembic_config(database_url, lock_timeout_seconds)
    known = set(image_revisions())
    current = asyncio.run(_current_revisions(database_url))

    action = plan_migration(current, known)
    if action is MigrationAction.SKIP_SCHEMA_AHEAD:
        logger.warning(
            "migrations_skipped_schema_ahead",
            database_revisions=sorted(current),
            image_revisions=sorted(known),
        )
        return action

    logger.info("migrations_upgrading", database_revisions=sorted(current))
    command.upgrade(config, "head")
    return action
