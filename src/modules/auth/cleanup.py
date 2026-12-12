"""The hourly clean-up of the auth module (docs/SCHEMA.md 7, retention).

It deletes ended sessions (their refresh tokens cascade), used or expired links and attempts older
than a day, old invitations (A4), and old join codes and undecided join requests (E13 R4c), then
erases the accounts whose closing is due (E16). Each tick is one short transaction under
pg_try_advisory_xact_lock, so several processes never delete at the same time. While read-only
(docs/CONTRACT.md section 8) the loop skips its pass, and a pass already running stops before the
next account it would erase.
"""

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import structlog
from sqlalchemy import delete, or_, text

from src.core.config import Settings
from src.core.database import session_outbox, transaction
from src.core.domain_events import SessionFactory
from src.core.event_bus import EventBus
from src.core.heartbeat import register_loop
from src.core.operating import writes_paused
from src.modules.auth.access_mails import delete_old_access_mails
from src.modules.auth.accounts import AccountService
from src.modules.auth.invitations import delete_old_invitations
from src.modules.auth.join import delete_old_join_rows
from src.modules.auth.links import delete_old_rows
from src.modules.auth.models import AuthSession
from src.modules.auth.policies import SESSION_RETENTION
from src.modules.property.service import PeopleService

logger = structlog.get_logger(__name__)
CLEANUP_INTERVAL = timedelta(hours=1)
CLEANUP_LOCK_KEY = "auth:cleanup"
_sleep = asyncio.sleep  # tests replace it, never the global asyncio.sleep


async def cleanup_tick(session_factory: SessionFactory, now: datetime | None = None) -> int | None:
    """Delete old rows; returns the number of sessions deleted, or None when another process held
    the lock."""
    now = now or datetime.now(UTC)
    async with session_factory() as session:
        locked = await session.scalar(
            text("SELECT pg_try_advisory_xact_lock(hashtextextended(:key, 0))"),
            {"key": CLEANUP_LOCK_KEY},
        )
        if not locked:
            return None
        cutoff = now - SESSION_RETENTION
        result = await session.execute(
            delete(AuthSession)
            .where(or_(AuthSession.revoked_at < cutoff, AuthSession.expires_at < cutoff))
            .execution_options(synchronize_session=False)
        )
        # Invitations first (their links cascade): the lock order is an invitation, then its tokens.
        invitations = await delete_old_invitations(session, now)
        others = await delete_old_rows(session, now)
        others["invitations"] = invitations
        others.update(await delete_old_join_rows(session, now))  # E13 R4c
        others["access_mails"] = await delete_old_access_mails(session, now)  # epic E16
        await session.commit()
    deleted = result.rowcount or 0
    if deleted or any(others.values()):
        logger.info(
            "auth_cleanup",
            deleted_sessions=deleted,
            **{f"deleted_{table}": count for table, count in others.items()},
        )
    return deleted


async def erase_due_accounts(
    session_factory: SessionFactory,
    bus: EventBus,
    settings: Settings,
    now: datetime | None = None,
) -> int:
    """Epic E16: erase the accounts whose pause after someone else's end is over, one account
    per transaction, each checked again under the people lock (a restore in between wins).
    Closing stores UserAccountClosed, so notifications drops what it kept."""
    now = now or datetime.now(UTC)
    async with session_factory() as session:
        due = await PeopleService(session).accounts_due_for_erasure(now)
    erased = 0
    for user_id, building_id in due:
        if writes_paused():  # read-only began during the pass: the rest waits for its end
            break
        async with session_factory() as session, transaction(session):
            outbox = session_outbox(session, bus)
            if await AccountService(session, settings, outbox).erase_if_due(
                user_id, building_id, now
            ):
                erased += 1
    if erased:
        logger.info("auth_accounts_erased", count=erased)
    return erased


async def run_cleanup_loop(
    session_factory_provider: Callable[[], SessionFactory],
    bus_provider: Callable[[], EventBus],
    settings_provider: Callable[[], Settings],
) -> None:
    """Run until cancelled: one tick and the due erasures, then wait an hour."""
    beat = register_loop("auth-cleanup", CLEANUP_INTERVAL)
    while True:
        try:
            # Read-only (docs/CONTRACT.md section 8): an erasure cannot be undone, and a backup or
            # a move may be copying the account; it waits until read-only ends.
            if not writes_paused():
                await cleanup_tick(session_factory_provider())
                await erase_due_accounts(
                    session_factory_provider(), bus_provider(), settings_provider()
                )
            beat()
        except Exception:  # CancelledError is not an Exception, so cancelling still stops it
            logger.exception("auth_cleanup_failed")
        await _sleep(CLEANUP_INTERVAL.total_seconds())
