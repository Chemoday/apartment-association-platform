import atexit
import os
import shutil
import tempfile

# Demo impersonation is off by default; the suite authenticates with X-Demo-User-Id. This must be
# set before src.core.config builds the cached settings on import.
os.environ.setdefault("DEMO_MODE_ENABLED", "true")
# Login secrets are required at startup (docs/ARCHITECTURE.md 4.7); test-only values. Tokens
# without a session (create_access_token) are allowed in the test environment only.
os.environ.setdefault("ENVIRONMENT", "test")
os.environ.setdefault("JWT_SECRET_KEY", "test-only-jwt-secret-at-least-32-bytes")
os.environ.setdefault("AUTH_HASH_SECRET", "test-only-auth-hash-secret-at-least-32-bytes")
os.environ.setdefault("NOTIFICATIONS_HASH_SECRET", "test-only-notifications-secret-32-bytes")
os.environ.setdefault("AUTH_ALLOW_SESSIONLESS_TOKENS", "true")
os.environ.setdefault("AUTH_CLEANUP_ENABLED", "false")
# The invitation queue is drained by the tests themselves (tests/auth: drain), never by detached
# work that would share the test's database session; the pacing gets its own test.
os.environ.setdefault("AUTH_INVITATION_QUEUE_ENABLED", "false")
os.environ.setdefault("AUTH_INVITATION_MAILS_PER_HOUR", "100000")
# Uploaded files go to a throwaway directory; the janitor runs only when a test calls its tick.
# Parallel workers inherit the controller's environment, so each takes a directory of its own.
if os.environ.get("PYTEST_XDIST_WORKER") or "FILES_DIR" not in os.environ:
    os.environ["FILES_DIR"] = tempfile.mkdtemp(prefix="aap-test-files-")
    atexit.register(shutil.rmtree, os.environ["FILES_DIR"], ignore_errors=True)
os.environ.setdefault("FILES_JANITOR_ENABLED", "false")
os.environ.setdefault("CHAT_PURGE_ENABLED", "false")  # tests call the chat purge tick directly
os.environ.setdefault("TRANSLATION_JANITOR_ENABLED", "false")  # tests call its tick directly
os.environ.setdefault("AI_JANITOR_ENABLED", "false")  # tests call its tick directly
os.environ.setdefault("REGISTRY_WATCH_ENABLED", "false")  # tests call the watch tick directly
os.environ.setdefault("HEALTH_PROBES_ENABLED", "false")  # tests run the probes themselves
os.environ.setdefault("FILES_IN_DEMO", "true")
os.environ.setdefault(
    "FILES_MIN_FREE_MB", "0"
)  # a nearly full disk of a dev machine is no reason to fail

# Metric readers can only be attached when the global meter provider is created, and importing
# src.main creates an app (and the provider) right away. So register the test reader first.
from opentelemetry.sdk.metrics.export import InMemoryMetricReader  # noqa: I001

from src.core.config import get_settings
from src.core.telemetry import configure_metrics

SESSION_METRIC_READER = InMemoryMetricReader()
configure_metrics(get_settings(), extra_readers=[SESSION_METRIC_READER])

import asyncio
import io
import json
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest
from alembic import command
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from sqlalchemy import make_url
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from src.core.config import get_settings
from src.core.database import build_engine, get_db_session, transaction
from src.core.event_bus import DomainEvent, EventBus
from src.core.migrations import alembic_config
from src.core.telemetry import (
    PIIScrubbingSpanExporter,
    configure_logging,
    configure_tracing,
)
from src.main import create_app
from tests.db_utils import MigratedDatabase, create_database, drop_database, scratch_database

if TYPE_CHECKING:
    from testcontainers.community.postgres import PostgresContainer

# --- Database (integration tests) --------------------------------------------------------------


# The month a resident's reading belongs to depends on today (docs/API.md section 2). Tests are
# written in October 2026, the demo's open month, so the meters clock stands still on
# 15 October 2026 unless a test moves it with `meters_now`.
METERS_TEST_NOW = datetime(2026, 10, 15, 9, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def meters_now(monkeypatch: pytest.MonkeyPatch) -> Callable[[datetime], None]:
    """Sets the meters clock (`src.modules.meters.service.store._now`) for the rest of the test."""

    def set_now(now: datetime) -> None:
        monkeypatch.setattr("src.modules.meters.service.store._now", lambda: now)

    set_now(METERS_TEST_NOW)
    return set_now


def _start_postgres() -> "PostgresContainer":
    from testcontainers.community.postgres import PostgresContainer

    return PostgresContainer("postgres:16-alpine", driver="asyncpg").start()


async def _create_template(server_url: str) -> str:
    """A database migrated with the real Alembic migrations; test databases are copies of it."""
    url = await create_database(server_url, "template")
    try:
        # Alembic's env.py calls asyncio.run(), so it runs outside the caller's event loop.
        await asyncio.to_thread(command.upgrade, alembic_config(url), "head")
    except BaseException:
        await drop_database(url)
        raise
    return url


# A parallel run (pytest-xdist): the controller prepares one PostgreSQL server and one migrated
# template before the workers start, and they inherit both through these variables. Each worker
# then copies the template into databases of its own (a copy takes a fraction of a second).
_TEMPLATE_ENV = "AAP_TEST_TEMPLATE_DATABASE"
_POSTGRES = pytest.StashKey["PostgresContainer"]()
_TEMPLATE = pytest.StashKey[str]()


@pytest.hookimpl(optionalhook=True)  # optional: `-p no:xdist -o addopts=""` still runs
def pytest_xdist_auto_num_workers(config: pytest.Config) -> int:
    """`-n auto` takes half of the cores: the database server and the desktop need the rest."""
    # The first hook result wins, so xdist's own reading of this variable must be repeated here.
    if workers := os.environ.get("PYTEST_XDIST_AUTO_NUM_WORKERS"):
        return int(workers)
    cores = len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else os.cpu_count()
    return max(1, (cores or 2) // 2)


def pytest_configure(config: pytest.Config) -> None:
    if os.environ.get("PYTEST_XDIST_WORKER") or not getattr(config.option, "numprocesses", None):
        return
    try:
        if not os.environ.get("TEST_DATABASE_URL"):
            container = _start_postgres()
            config.stash[_POSTGRES] = container
            os.environ["TEST_DATABASE_URL"] = container.get_connection_url()
        template = asyncio.run(_create_template(os.environ["TEST_DATABASE_URL"]))
    except Exception as error:
        # Even a run of unit tests only needs it in parallel mode; one process (-n 0) does not.
        raise pytest.UsageError(
            f"The test PostgreSQL could not be prepared ({type(error).__name__}: {error}). "
            "Start Docker or set TEST_DATABASE_URL; tests without a database run with -n 0."
        ) from error
    config.stash[_TEMPLATE] = template
    os.environ[_TEMPLATE_ENV] = make_url(template).database


def pytest_unconfigure(config: pytest.Config) -> None:
    if template := config.stash.get(_TEMPLATE, None):
        asyncio.run(drop_database(template))
    if container := config.stash.get(_POSTGRES, None):
        container.stop()


@pytest.fixture(scope="session")
def postgres_url() -> Iterator[str]:
    """The PostgreSQL server: TEST_DATABASE_URL if set (CI service, or the server of a parallel
    run), otherwise a throwaway container. Only Docker is required, so `pytest` stays one command.
    The user needs the right to create databases.
    """
    if url := os.environ.get("TEST_DATABASE_URL"):
        yield url
        return
    container = _start_postgres()
    try:
        yield container.get_connection_url()
    finally:
        container.stop()


@pytest.fixture(scope="session")
async def migrated_template(postgres_url: str) -> AsyncIterator[str]:
    """Name of the migrated template: the controller's in a parallel run, otherwise our own."""
    if name := os.environ.get(_TEMPLATE_ENV):
        yield name
        return
    url = await _create_template(postgres_url)
    yield make_url(url).database
    await drop_database(url)


@pytest.fixture(scope="session")
async def database_url(postgres_url: str, migrated_template: str) -> AsyncIterator[str]:
    """The test database of this process (one per parallel worker), migrated to head."""
    url = await create_database(postgres_url, "test", migrated_template)
    yield url
    await drop_database(url)


@pytest.fixture
def migrated_database(postgres_url: str, migrated_template: str) -> MigratedDatabase:
    """`async with migrated_database() as url`: a throwaway database at head, dropped afterwards,
    for tests that commit for real (races, startup, seeding)."""
    return lambda: scratch_database(postgres_url, migrated_template)


@pytest.fixture(scope="session")
async def db_engine(database_url: str) -> AsyncIterator[AsyncEngine]:
    engine = build_engine(database_url)  # same engine options as the app
    yield engine
    await engine.dispose()


@pytest.fixture
async def db_session(db_engine: AsyncEngine) -> AsyncIterator[AsyncSession]:
    """A session inside an outer transaction that is rolled back after the test.

    Commits issued by the app only release a SAVEPOINT, so tests never leak data.
    """
    async with db_engine.connect() as connection:
        transaction = await connection.begin()
        session = AsyncSession(
            bind=connection,
            expire_on_commit=False,
            autoflush=False,
            join_transaction_mode="create_savepoint",
        )
        try:
            yield session
        finally:
            await session.close()
            await transaction.rollback()


async def _count_nothing(ok: bool) -> None:
    return None


@pytest.fixture
def db_app(app: FastAPI, db_session: AsyncSession) -> Iterator[FastAPI]:
    """The app with get_db_session bound to the test transaction (same commit/rollback rules,
    and the same event outbox: events are published only after the request's commit).

    Each request behaves like a fresh per-request session:
    - the test's setup data is committed first (its SAVEPOINT released), so a failing request rolls
      back only its own changes;
    - the identity map is emptied before and after, so the request reads the database instead of
      objects the test holds in memory (test-held objects stay readable, detached).
    """

    async def override_db_session() -> AsyncIterator[AsyncSession]:
        await db_session.commit()
        db_session.expunge_all()
        try:
            async with transaction(db_session):
                yield db_session
        finally:
            db_session.expunge_all()

    @asynccontextmanager
    async def subscriber_session() -> AsyncIterator[AsyncSession]:
        # Event handlers (e.g. notifications) write inside the test transaction too. Like a real
        # session closing, a failing handler loses its uncommitted writes.
        try:
            yield db_session
        except BaseException:
            await db_session.rollback()
            raise

    app.dependency_overrides[get_db_session] = override_db_session
    app.state.notifications_session_factory = subscriber_session
    app.state.auth_session_factory = subscriber_session  # background work of module auth
    app.state.maintenance_session_factory = subscriber_session  # the publisher's ticks
    app.state.meters_session_factory = subscriber_session  # the period opener's ticks
    app.state.files_session_factory = subscriber_session  # the files janitor's ticks
    app.state.chat_session_factory = subscriber_session  # the chat purge's ticks
    app.state.property_session_factory = subscriber_session  # the registry watch's ticks
    app.state.translation_session_factory = subscriber_session  # the translation janitor
    app.state.ai_session_factory = subscriber_session  # the AI janitor
    app.state.health_session_factory = subscriber_session  # /health/detail
    app.state.operating_session_factory = subscriber_session  # the operating mode
    # The e-mail counter writes from detached work while the request commits; one shared test
    # session cannot take both at once, so API tests count no e-mails (tests/core/test_usage.py
    # checks the counting and its wiring).
    app.state.plugin_registry.count_email(_count_nothing)
    yield app
    app.dependency_overrides.pop(get_db_session, None)


@pytest.fixture
def event_bus(app: FastAPI) -> EventBus:
    """The test app's own event bus (one per app instance)."""
    return app.state.event_bus


@pytest.fixture
def published_events(event_bus: EventBus) -> Iterator[list[DomainEvent]]:
    """Every domain event published on the app's bus during the test, in order."""
    received: list[DomainEvent] = []

    async def record(event: DomainEvent) -> None:
        received.append(event)

    event_bus.subscribe(DomainEvent, record)
    yield received
    event_bus.unsubscribe(DomainEvent, record)


@pytest.fixture
async def api_client(db_app: FastAPI) -> AsyncIterator[AsyncClient]:
    async with AsyncClient(transport=ASGITransport(app=db_app), base_url="http://test") as client:
        yield client


# --- App, telemetry and logs -------------------------------------------------------------------


@pytest.fixture(scope="session")
def _session_span_exporter() -> InMemorySpanExporter:
    """Collects every finished span, already scrubbed, exactly as a real exporter would see it."""
    provider = configure_tracing(get_settings())
    exporter = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(PIIScrubbingSpanExporter(exporter)))
    return exporter


@pytest.fixture(scope="session")
def metric_reader() -> InMemoryMetricReader:
    """Collects the metrics of every app created in the session."""
    return SESSION_METRIC_READER


@pytest.fixture
def span_exporter(_session_span_exporter: InMemorySpanExporter) -> InMemorySpanExporter:
    _session_span_exporter.clear()
    return _session_span_exporter


@pytest.fixture
def app(span_exporter: InMemorySpanExporter) -> FastAPI:
    return create_app()


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[AsyncClient]:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client


class LogCapture:
    def __init__(self) -> None:
        self.stream = io.StringIO()

    @property
    def records(self) -> list[dict]:
        return [json.loads(line) for line in self.stream.getvalue().splitlines() if line.strip()]

    @property
    def raw(self) -> str:
        return self.stream.getvalue()


@pytest.fixture
def log_capture(app: FastAPI) -> Iterator[LogCapture]:
    """Redirects the real JSON logging pipeline (with PII scrubbing) into memory."""
    capture = LogCapture()
    configure_logging(level="INFO", json_logs=True, stream=capture.stream)
    yield capture
    configure_logging(level="INFO", json_logs=True)


# --- E-mail ------------------------------------------------------------------------------------


@pytest.fixture
def smtp_server():
    """An in-process SMTP server (tests/smtp_server.py) that records what it accepts."""
    from tests.smtp_server import running_smtp_server

    with running_smtp_server() as server:
        yield server
