"""Async SQLAlchemy engine, session factory, declarative Base and the request-scoped session."""

import asyncio
import uuid
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import asynccontextmanager
from enum import StrEnum
from typing import Annotated

from fastapi import Depends
from sqlalchemy import Enum as SAEnum
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.ext.asyncio import (
    AsyncConnection,
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from src.core.config import settings
from src.core.event_bus import EventBus, EventOutbox, get_event_bus

# Limits of the app's own connections (audit DOS-03): a slow query, a lock wait or a transaction
# left open can hold one of the few pooled connections only this long, and a request waits only
# POOL_TIMEOUT_SECONDS for a free one, so one stuck path cannot keep the pool for everyone. Generous
# on purpose: the largest legitimate work (the setup wizard's 10 000 rows, a slow upload of a
# document while its transaction is open) stays well inside them. Tools with long statements (the
# backup check) build their engine without them.
APP_CONNECTION_LIMITS = {
    "statement_timeout": "60s",
    "lock_timeout": "30s",
    "idle_in_transaction_session_timeout": "5min",
}
POOL_TIMEOUT_SECONDS = 10


def build_engine(database_url: str, *, limited: bool = False) -> AsyncEngine:
    """An engine; `limited` sets APP_CONNECTION_LIMITS on each connection (the app's engine)."""
    # hide_parameters: DB error texts would otherwise embed bound values (names, emails, phones)
    # and reach logs and spans through the exception message.
    options: dict[str, object] = {}
    if limited:
        options = {
            "connect_args": {"server_settings": dict(APP_CONNECTION_LIMITS)},
            "pool_timeout": POOL_TIMEOUT_SECONDS,
        }
    return create_async_engine(
        database_url, echo=False, future=True, pool_pre_ping=True, hide_parameters=True, **options
    )


# How long a start-up step waits for the database to accept a connection (epic E17 H6).
CONNECT_WAIT_SECONDS = 30.0


class DatabaseUnreachable(Exception):
    """The database did not accept a connection within the wait (the start-up steps)."""


async def connect_waiting(
    engine: AsyncEngine, wait_seconds: float | None = None, *, interval_seconds: float = 1.0
) -> AsyncConnection:
    """A connection, tried every second until CONNECT_WAIT_SECONDS have passed: on a first
    install the database may report healthy (its socket check) before it accepts network
    connections. Each attempt is cut off at the deadline too (a host dropping packets)."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + (CONNECT_WAIT_SECONDS if wait_seconds is None else wait_seconds)
    while True:
        try:
            return await asyncio.wait_for(
                engine.connect(), timeout=max(deadline - loop.time(), interval_seconds)
            )
        except Exception as exc:  # refused, unknown host, wrong password, starting up, timeout
            if loop.time() >= deadline:
                raise DatabaseUnreachable from exc
            await asyncio.sleep(interval_seconds)


engine = build_engine(settings.DATABASE_URL, limited=True)

async_session_factory = async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,  # CRITICAL: Never set to True!
    autoflush=False,
)


class Base(DeclarativeBase):
    pass


# --- Column helpers shared by all modules -------------------------------------------------------


def uuid_pk() -> Mapped[uuid.UUID]:
    return mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)


def varchar_enum(enum_cls: type[StrEnum], check_name: str, length: int = 32) -> SAEnum:
    """Store a StrEnum as VARCHAR (no native PostgreSQL enum type), as docs/SCHEMA.md specifies,
    with a named CHECK constraint so a stray value cannot be written and later crash every read.
    """
    return SAEnum(
        enum_cls,
        native_enum=False,
        create_constraint=True,
        name=check_name,
        length=length,
        values_callable=lambda members: [member.value for member in members],
        validate_strings=True,
    )


_OUTBOX_KEY = "event_outbox"


def session_outbox(session: AsyncSession, bus: EventBus) -> EventOutbox:
    """The event outbox of this session's unit of work (created on first use).

    Its events are also stored in core_domain_events within the same transaction, so they are
    published even after a crash or a failing handler (src/core/domain_events.py).
    """
    outbox = session.info.get(_OUTBOX_KEY)
    if outbox is None:
        from src.core.domain_events import DomainEventStore  # imports this module's Base

        outbox = session.info[_OUTBOX_KEY] = EventOutbox(bus, DomainEventStore(session))
    return outbox


@asynccontextmanager
async def transaction(session: AsyncSession) -> AsyncIterator[AsyncSession]:
    """One unit of work: commit on success, roll back on any exception.

    Domain events collected in the session's outbox are published only after the COMMIT
    succeeded, and dropped otherwise (their stored rows roll back with the change). After
    publishing, the outbox marks the rows in a short follow-up transaction.
    """
    committed = False
    try:
        yield session
        await session.commit()
        committed = True
    except Exception:
        await session.rollback()
        raise
    finally:
        outbox: EventOutbox | None = session.info.pop(_OUTBOX_KEY, None)
        if committed and outbox is not None:
            await outbox.publish_pending()


async def get_db_session() -> AsyncGenerator[AsyncSession, None]:
    """Yield one session per request: commit on success, roll back on any exception, then
    publish the request's domain events (see `transaction`)."""
    async with async_session_factory() as session, transaction(session):
        yield session


# Always depend on the session through this alias. scope="function" ends the dependency (commit or
# rollback) BEFORE the response is sent. FastAPI's default "request" scope would commit after the
# client already got a 2xx, so a failed commit would still look successful.
DbSession = Annotated[AsyncSession, Depends(get_db_session, scope="function")]


def get_event_outbox(session: DbSession, bus: EventBus = Depends(get_event_bus)) -> EventOutbox:
    """FastAPI dependency: the request's outbox. Services add events here instead of publishing
    them directly; they go out after the request's transaction commits."""
    return session_outbox(session, bus)
