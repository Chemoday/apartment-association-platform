"""The start-up step before the server:  python -m src.core.startup migrate  (epic E17 H5, H6).

Run by entrypoint.sh, and by deploy.sh in a one-off container of the new image before it starts
the release (docs/DEPLOYMENT.md "Rollback"). In this order:

1. the installation marker, every rule, reading only: the database of another installation is
   never migrated (src/core/instance, check_before_migrations);
2. the migrations, each waiting at most MIGRATION_LOCK_TIMEOUT_SECONDS for a lock (alembic/env.py),
   all of them in one transaction.

Exit codes (src/core/exit_codes.py): 0 done, 10 the marker refused the start, 11 the migrations
(or the reading before them) failed, 12 the database accepted no connection within
CONNECT_WAIT_SECONDS (src/core/database.py).
Logs carry codes and type names only, never exception texts (they may hold bound values).
"""

import asyncio
import sys
from pathlib import Path

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.config import Settings, settings
from src.core.database import DatabaseUnreachable, build_engine, connect_waiting
from src.core.exit_codes import (
    EXIT_DATABASE_UNREACHABLE,
    EXIT_MARKER_REFUSED,
    EXIT_MIGRATION_FAILED,
    EXIT_OK,
)
from src.core.instance import InstanceRefused, check_before_migrations
from src.core.migrations import run_startup_migrations
from src.core.telemetry import configure_logging

logger = structlog.get_logger(__name__)

LOCK_NOT_AVAILABLE = "55P03"  # lock_not_available: lock_timeout ran out


async def _check_marker(config: Settings) -> None:
    engine = build_engine(config.DATABASE_URL)
    try:
        connection = await connect_waiting(engine)
        try:
            async with AsyncSession(bind=connection) as session:
                await check_before_migrations(session, config, Path(config.FILES_DIR))
        finally:
            await connection.close()
    finally:
        await engine.dispose()


def _sqlstate(error: BaseException) -> str | None:
    """The SQLSTATE anywhere in the chain of a database error."""
    seen: BaseException | None = error
    while seen is not None:
        for candidate in (seen, getattr(seen, "orig", None)):
            state = getattr(candidate, "sqlstate", None)
            if state:
                return state
        seen = seen.__cause__ or seen.__context__
    return None


def _failed(step: str, exc: Exception) -> int:
    reason = "LOCK_TIMEOUT" if _sqlstate(exc) == LOCK_NOT_AVAILABLE else "ERROR"
    logger.error("migrations_failed", step=step, reason=reason, error_type=type(exc).__name__)
    return EXIT_MIGRATION_FAILED


def migrate(config: Settings) -> int:
    try:
        asyncio.run(_check_marker(config))
    except InstanceRefused as refused:
        logger.error("instance_check_refused", reason=refused.reason.value, found=refused.found)
        return EXIT_MARKER_REFUSED
    except DatabaseUnreachable as unreachable:
        logger.error("database_unreachable", error_type=type(unreachable.__cause__).__name__)
        return EXIT_DATABASE_UNREACHABLE
    except Exception as exc:  # connected, but the reading failed: the migrations never started
        return _failed("marker", exc)
    try:
        run_startup_migrations(config.DATABASE_URL, config.MIGRATION_LOCK_TIMEOUT_SECONDS)
    except Exception as exc:  # any failure of a migration: the transaction is rolled back
        return _failed("migrations", exc)
    return EXIT_OK


def main(argv: list[str]) -> int:
    configure_logging(level=settings.LOG_LEVEL, json_logs=settings.LOG_JSON)
    if argv != ["migrate"]:
        print("usage: python -m src.core.startup migrate", file=sys.stderr)
        return 2
    return migrate(settings)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
