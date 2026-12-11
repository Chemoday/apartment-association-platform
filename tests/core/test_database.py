"""Request-session lifecycle and database error hygiene."""

from collections.abc import AsyncIterator

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.database import (
    APP_CONNECTION_LIMITS,
    POOL_TIMEOUT_SECONDS,
    DbSession,
    build_engine,
    get_db_session,
)
from tests.factories import create_building, create_user


def _recording_app(app: FastAPI, events: list[str]):
    """ASGI wrapper that records the moment the response starts being sent."""

    async def wrapper(scope, receive, send):
        async def recording_send(message):
            if message["type"] == "http.response.start":
                events.append("response.start")
            await send(message)

        await app(scope, receive, recording_send)

    return wrapper


async def test_session_commits_before_the_response_is_sent(app: FastAPI) -> None:
    # Regression: with FastAPI's default dependency scope the commit ran after the client already
    # had its 2xx. httpx's ASGITransport waits for the whole app, so only the order shows it.
    events: list[str] = []

    async def tracking_session() -> AsyncIterator[str]:
        yield "session"
        events.append("commit")

    async def endpoint(session: DbSession) -> dict[str, bool]:
        return {"ok": True}

    app.dependency_overrides[get_db_session] = tracking_session
    app.add_api_route("/test/db-scope", endpoint)
    transport = ASGITransport(app=_recording_app(app, events))
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/test/db-scope")

    assert response.status_code == 200
    assert events == ["commit", "response.start"]


async def test_failed_commit_is_reported_as_an_error_not_a_success(app: FastAPI) -> None:
    async def failing_commit_session() -> AsyncIterator[str]:
        yield "session"
        raise ConnectionError("connection lost during COMMIT")

    async def endpoint(session: DbSession) -> dict[str, bool]:
        return {"ok": True}

    app.dependency_overrides[get_db_session] = failing_commit_session
    app.add_api_route("/test/db-commit-fails", endpoint)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/test/db-commit-fails")

    assert response.status_code == 500
    assert response.json()["error_code"] == "INTERNAL_SERVER_ERROR"


async def test_database_errors_do_not_carry_bound_parameters(db_session: AsyncSession) -> None:
    # Exception texts reach logs and spans; with bound parameters they would contain the name.
    building = await create_building(db_session)
    await create_user(
        db_session, building, "Secret Neighbour", email="secret.neighbour@example.com"
    )

    with pytest.raises(IntegrityError) as caught:
        await create_user(
            db_session, building, "Secret Neighbour", email="secret.neighbour@example.com"
        )

    message = str(caught.value)
    assert "core_users_email_key" in message
    assert "Secret Neighbour" not in message
    assert "secret.neighbour@example.com" not in message
    await db_session.rollback()


async def test_the_apps_connections_carry_their_time_limits(postgres_url: str) -> None:
    """A stuck query, lock wait or open transaction cannot hold a pooled connection for ever
    (audit DOS-03); the tools' engines (the backup check) stay without them."""
    limited = build_engine(postgres_url, limited=True)
    plain = build_engine(postgres_url)
    try:
        async with limited.connect() as connection:
            shown = {
                name: await connection.scalar(text(f"SHOW {name}"))
                for name in APP_CONNECTION_LIMITS
            }
        async with plain.connect() as connection:
            unlimited = await connection.scalar(text("SHOW statement_timeout"))
    finally:
        await limited.dispose()
        await plain.dispose()

    assert shown == {
        "statement_timeout": "1min",
        "lock_timeout": "30s",
        "idle_in_transaction_session_timeout": "5min",
    }
    assert unlimited == "0"
    assert limited.pool.timeout() == POOL_TIMEOUT_SECONDS


async def test_a_pool_that_stays_full_answers_503_busy(app: FastAPI) -> None:
    async def endpoint() -> None:
        raise PoolTimeoutError("QueuePool limit reached")

    app.add_api_route("/test/pool-full", endpoint)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/test/pool-full")

    assert (response.status_code, response.json()["error_code"]) == (503, "SERVICE_BUSY")
    assert response.headers["retry-after"] == "5"


async def _get_after(db_app: FastAPI, *statements: str) -> Response:
    async def endpoint(session: DbSession) -> None:
        for statement in statements:
            await session.execute(text(statement))

    db_app.add_api_route("/test/statements", endpoint)
    async with AsyncClient(transport=ASGITransport(app=db_app), base_url="http://test") as client:
        return await client.get("/test/statements")


async def test_a_statement_cut_off_by_the_time_limits_answers_503_busy(
    db_app: FastAPI, db_session: AsyncSession
) -> None:
    response = await _get_after(
        db_app, "SET LOCAL statement_timeout = '50ms'", "SELECT pg_sleep(1)"
    )

    assert (response.status_code, response.json()["error_code"]) == (503, "SERVICE_BUSY")
    assert response.json()["retry_after_seconds"] == 5
    assert response.headers["retry-after"] == "5"


async def test_any_other_database_error_stays_a_generic_500(
    db_app: FastAPI, db_session: AsyncSession
) -> None:
    response = await _get_after(db_app, "SELECT 1/0")

    assert (response.status_code, response.json()["error_code"]) == (
        500,
        "INTERNAL_SERVER_ERROR",
    )
