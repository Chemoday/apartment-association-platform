"""The clean-ups of several processes never run at once (task 014, audit H-8): each takes its
advisory lock with pg_try_advisory_xact_lock, and a second pass while another connection holds it
does nothing. Two real connections on a scratch database; the shared test session cannot show it."""

from collections.abc import Awaitable, Callable

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.core.database import build_engine
from src.modules.ai import janitor as ai_janitor
from src.modules.auth import cleanup
from src.modules.translation import janitor as translation_janitor
from tests.db_utils import MigratedDatabase

type Tick = Callable[[async_sessionmaker[AsyncSession]], Awaitable[int | None]]

TICKS: dict[str, tuple[str, Tick]] = {
    "auth-cleanup": (cleanup.CLEANUP_LOCK_KEY, cleanup.cleanup_tick),
    "ai-janitor": (ai_janitor.LOCK_KEY, ai_janitor.purge_tick),
    "translation-janitor": (
        translation_janitor.LOCK_KEY,
        lambda factory: translation_janitor.expire_tick(factory, 30),
    ),
}


@pytest.mark.parametrize("loop", sorted(TICKS))
async def test_a_second_pass_does_nothing_while_another_process_holds_the_lock(
    migrated_database: MigratedDatabase, loop: str
) -> None:
    key, tick = TICKS[loop]
    async with migrated_database() as url:
        engine = build_engine(url)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        try:
            async with AsyncSession(engine) as holder, holder.begin():
                await holder.execute(
                    text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"), {"key": key}
                )
                assert await tick(factory) is None  # another process runs it: skipped
            assert await tick(factory) == 0  # the lock is free again: the pass runs
        finally:
            await engine.dispose()
