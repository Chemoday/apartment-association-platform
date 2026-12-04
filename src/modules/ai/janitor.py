"""The clean-up of the per-user usage of the AI layer (docs/SCHEMA.md section 15).

Every hour it deletes the rows of ai_user_usage older than 2 days, so what a user used is not
kept longer than the limits need. One short transaction under pg_try_advisory_xact_lock.
"""

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import structlog
from sqlalchemy import delete, text

from src.core.domain_events import SessionFactory
from src.core.heartbeat import register_loop
from src.modules.ai.models import AiUserUsage
from src.modules.ai.policies import hour_start
from src.modules.ai.service import USER_ROWS_KEPT

logger = structlog.get_logger(__name__)
INTERVAL = timedelta(hours=1)
LOCK_KEY = "ai:janitor"
_sleep = asyncio.sleep  # tests replace it, never the global asyncio.sleep


async def purge_tick(session_factory: SessionFactory, now: datetime | None = None) -> int | None:
    """Delete the rows older than 2 days; the number deleted, or None when another process held
    the lock."""
    now = now or datetime.now(UTC)
    async with session_factory() as session:
        locked = await session.scalar(
            text("SELECT pg_try_advisory_xact_lock(hashtextextended(:key, 0))"),
            {"key": LOCK_KEY},
        )
        if not locked:
            return None
        result = await session.execute(
            delete(AiUserUsage)
            .where(AiUserUsage.hour < hour_start(now) - USER_ROWS_KEPT)
            .execution_options(synchronize_session=False)
        )
        await session.commit()
    deleted = result.rowcount or 0
    if deleted:
        logger.info("ai_usage_purged", deleted=deleted)
    return deleted


async def run_janitor_loop(session_factory_provider: Callable[[], SessionFactory]) -> None:
    """Run until cancelled: one tick, then wait an hour."""
    beat = register_loop("ai-janitor", INTERVAL)
    while True:
        try:
            await purge_tick(session_factory_provider())
            beat()
        except Exception:  # CancelledError is not an Exception, so cancelling still stops it
            logger.exception("ai_janitor_failed")
        await _sleep(INTERVAL.total_seconds())
