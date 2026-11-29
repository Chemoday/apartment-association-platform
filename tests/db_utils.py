"""Database helpers shared by tests that need more than the rolled-back test transaction."""

import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager

from sqlalchemy import event, make_url, text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession, create_async_engine

# The `migrated_database` fixture (tests/conftest.py): `async with migrated_database() as url`.
MigratedDatabase = Callable[[], AbstractAsyncContextManager[str]]


@asynccontextmanager
async def _admin(database_url: str) -> AsyncIterator[AsyncConnection]:
    # Through the maintenance database "postgres": a template being copied must have no sessions.
    url = make_url(database_url).set(database="postgres")
    engine = create_async_engine(url, isolation_level="AUTOCOMMIT")
    try:
        async with engine.connect() as connection:
            yield connection
    finally:
        await engine.dispose()


async def create_database(server_url: str, prefix: str, template: str | None = None) -> str:
    """Creates an empty database (or a copy of `template`) on the server and returns its URL.

    A copy of a migrated template takes a fraction of a second, a full migration seconds.
    PostgreSQL copies a template only while nobody is connected to it.
    """
    url = make_url(server_url)
    name = f"{prefix}_{uuid.uuid4().hex[:12]}"
    clause = f' TEMPLATE "{template}"' if template else ""
    async with _admin(server_url) as connection:
        await connection.execute(text(f'CREATE DATABASE "{name}"{clause}'))
    return url.set(database=name).render_as_string(hide_password=False)


async def drop_database(database_url: str) -> None:
    name = make_url(database_url).database
    async with _admin(database_url) as connection:
        await connection.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))


@asynccontextmanager
async def scratch_database(server_url: str, template: str | None = None) -> AsyncIterator[str]:
    """A throwaway database on the server of `server_url` (any database URL on it): empty, or a
    copy of `template`; dropped afterwards. For one at head use the `migrated_database` fixture."""
    url = await create_database(server_url, "scratch", template)
    try:
        yield url
    finally:
        await drop_database(url)


@asynccontextmanager
async def failing_commit(session: AsyncSession, model: type) -> AsyncIterator[None]:
    """Make the session's next COMMIT fail if it would commit a new row of `model`.

    Simulates a commit that the database rejects (e.g. a lost connection) after all the
    request's work succeeded.
    """
    inserted = False

    def track(sync_session, flush_context, instances) -> None:
        nonlocal inserted
        inserted = inserted or any(isinstance(obj, model) for obj in sync_session.new)

    def reject(sync_session) -> None:
        nonlocal inserted
        if inserted:
            inserted = False
            raise ConnectionError("connection lost during COMMIT")

    event.listen(session.sync_session, "before_flush", track)
    event.listen(session.sync_session, "before_commit", reject)
    try:
        yield
    finally:
        event.remove(session.sync_session, "before_flush", track)
        event.remove(session.sync_session, "before_commit", reject)
