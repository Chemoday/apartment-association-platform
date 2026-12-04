"""The expiry of cached translations (docs/SCHEMA.md section 16).

Every hour it deletes the rows older than AI_TRANSLATION_CACHE_DAYS, so text edited away or of a
source that is gone does not stay in the cache longer than that. One short transaction under
pg_try_advisory_xact_lock.
"""

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import structlog
from sqlalchemy import delete, text

from src.core.domain_events import SessionFactory
from src.core.heartbeat import register_loop
from src.modules.translation.models import TranslationCacheRow

logger = structlog.get_logger(__name__)
INTERVAL = timedelta(hours=1)
LOCK_KEY = "translation:janitor"
_sleep = asyncio.sleep  # tests replace it, never the global asyncio.sleep


async def expire_tick(
    session_factory: SessionFactory, keep_days: int, now: datetime | None = None
) -> int | None:
    """Delete rows older than `keep_days`; the number deleted, or None when another process held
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
            delete(TranslationCacheRow)
            .where(TranslationCacheRow.created_at < now - timedelta(days=keep_days))
            .execution_options(synchronize_session=False)
        )
        await session.commit()
    deleted = result.rowcount or 0
    if deleted:
        logger.info("translation_cache_expired", deleted=deleted)
    return deleted


async def run_janitor_loop(
    session_factory_provider: Callable[[], SessionFactory], keep_days: int
) -> None:
    """Run until cancelled: one tick, then wait an hour."""
    beat = register_loop("translation-janitor", INTERVAL)
    while True:
        try:
            await expire_tick(session_factory_provider(), keep_days)
            beat()
        except Exception:  # CancelledError is not an Exception, so cancelling still stops it
            logger.exception("translation_janitor_failed")
        await _sleep(INTERVAL.total_seconds())
