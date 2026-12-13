"""FastAPI application factory and ASGI entry point (``uvicorn src.main:app``)."""

import asyncio
import contextlib
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path

from fastapi import FastAPI

from src.app.demo import router as demo_router
from src.app.filling.router import router as setup_router
from src.app.pulse import router as pulse_router
from src.core.body_limit import BodyLimitMiddleware
from src.core.config import NON_PRODUCTION_ENVIRONMENTS, Settings, get_settings
from src.core.database import async_session_factory, engine
from src.core.domain_events import run_relay_loop
from src.core.event_bus import InMemoryEventBus
from src.core.exceptions import register_exception_handlers
from src.core.frontend import mount_frontend
from src.core.headers import SecurityHeadersMiddleware
from src.core.health import DetailCache
from src.core.health import router as health_router
from src.core.operating import load_at_start as load_operating_mode
from src.core.operating import run_refresh_loop as run_operating_mode_loop
from src.core.operating.web import ReadOnlyMiddleware
from src.core.operating.web import router as operating_router
from src.core.probes import ProbeRunner, database_write_probe, run_probe_loop
from src.core.telemetry import configure_logging, setup_telemetry, shutdown_tracing
from src.core.usage import EmailCounter
from src.modules.ai.janitor import run_janitor_loop as run_ai_janitor_loop
from src.modules.auth.background import BackgroundWork, RecentPerAddress
from src.modules.auth.cleanup import run_cleanup_loop
from src.modules.auth.mail import auth_catalog
from src.modules.auth.passwords import PasswordHashing
from src.modules.auth.policies import LINKS_PER_IP_PER_HOUR, validate_auth_settings
from src.modules.auth.queue import InvitationQueue
from src.modules.auth.router import router as auth_router
from src.modules.building_settings.router import router as settings_router
from src.modules.building_settings.service import get_settings_registry
from src.modules.chat.purge import run_purge_loop as run_chat_purge_loop
from src.modules.chat.router import router as chat_router
from src.modules.communication.router import router as communication_router
from src.modules.documents.router import router as documents_router
from src.modules.files.router import router as files_router
from src.modules.files.service import (
    LocalDisk,
    Reservations,
    UploadGate,
    file_limits,
    run_janitor_loop,
    validate_files_settings,
)
from src.modules.files.service import (
    write_probe as files_write_probe,
)
from src.modules.governance.router import router as governance_router
from src.modules.issues.router import router as issues_router
from src.modules.maintenance.publisher import Publisher, run_publisher_loop
from src.modules.maintenance.router import router as maintenance_router
from src.modules.meters.opener import PeriodOpener, run_opener_loop
from src.modules.meters.router import router as meters_router
from src.modules.notifications.dispatcher import (
    Dispatcher,
    run_dispatcher_loop,
    validate_channel_settings,
)
from src.modules.notifications.router import router as notifications_router
from src.modules.notifications.router import webhook_router as notifications_webhook_router
from src.modules.notifications.scheduler import Scheduler, run_scheduler_loop
from src.modules.notifications.service import NotificationsSubscriber
from src.modules.property.registry_watch import RegistryWatch, run_watch_loop
from src.modules.property.router import public_router as property_public_router
from src.modules.property.router import router as property_router
from src.modules.translation.flight import Flights
from src.modules.translation.janitor import run_janitor_loop as run_translation_janitor_loop
from src.modules.translation.router import router as translation_router
from src.plugins.registry import build_plugin_registry


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings: Settings = app.state.settings
    # Uploaded files: empty tmp/ and prove FILES_DIR writable, else the server does not start.
    await asyncio.to_thread(app.state.file_disk.prepare)
    # Read-only and the maintenance notice apply from the first request (docs/CONTRACT.md 8):
    # without them the app does not start.
    await load_operating_mode(app.state.operating_session_factory)
    loops: list[asyncio.Task[None]] = [
        asyncio.create_task(
            run_operating_mode_loop(lambda: app.state.operating_session_factory),
            name="operating-mode",
        )
    ]
    if settings.DOMAIN_EVENTS_RELAY_ENABLED:
        loops.append(
            asyncio.create_task(
                run_relay_loop(
                    async_session_factory,
                    app.state.event_bus,
                    retention_days=settings.DOMAIN_EVENTS_RETENTION_DAYS,
                ),
                name="domain-event-relay",
            )
        )
    dispatcher: Dispatcher | None = getattr(app.state, "notifications_dispatcher", None)
    if dispatcher is not None and settings.NOTIFICATIONS_DISPATCHER_ENABLED:
        loops.append(
            asyncio.create_task(run_dispatcher_loop(dispatcher), name="notifications-dispatcher")
        )
    scheduler: Scheduler | None = getattr(app.state, "notifications_scheduler", None)
    if scheduler is not None and settings.NOTIFICATIONS_SCHEDULER_ENABLED:
        loops.append(
            asyncio.create_task(run_scheduler_loop(scheduler), name="notifications-scheduler")
        )
    if settings.MAINTENANCE_PUBLISHER_ENABLED:
        loops.append(
            asyncio.create_task(
                run_publisher_loop(app.state.maintenance_publisher), name="maintenance-publisher"
            )
        )
    if settings.METERS_PERIOD_OPENER_ENABLED:
        loops.append(
            asyncio.create_task(
                run_opener_loop(app.state.meters_period_opener), name="meters-period-opener"
            )
        )
    if settings.FILES_JANITOR_ENABLED:
        loops.append(
            asyncio.create_task(
                run_janitor_loop(
                    lambda: app.state.files_session_factory,
                    lambda: app.state.file_disk,
                    lambda: file_limits(app.state.settings).quota_bytes,
                ),
                name="files-janitor",
            )
        )
    if settings.AUTH_CLEANUP_ENABLED:
        loops.append(
            asyncio.create_task(
                run_cleanup_loop(
                    lambda: app.state.auth_session_factory,
                    lambda: app.state.event_bus,
                    lambda: app.state.settings,
                ),
                name="auth-cleanup",
            )
        )
    if settings.AUTH_INVITATION_QUEUE_ENABLED:
        loops.append(
            asyncio.create_task(app.state.invitation_queue.run_loop(), name="auth-invitation-queue")
        )
    if settings.REGISTRY_WATCH_ENABLED:
        loops.append(
            asyncio.create_task(run_watch_loop(app.state.registry_watch), name="registry-watch")
        )
    if settings.CHAT_PURGE_ENABLED:
        loops.append(
            asyncio.create_task(
                run_chat_purge_loop(lambda: app.state.chat_session_factory), name="chat-purge"
            )
        )
    if settings.AI_JANITOR_ENABLED:
        loops.append(
            asyncio.create_task(
                run_ai_janitor_loop(lambda: app.state.ai_session_factory), name="ai-janitor"
            )
        )
    if settings.TRANSLATION_JANITOR_ENABLED:
        loops.append(
            asyncio.create_task(
                run_translation_janitor_loop(
                    lambda: app.state.translation_session_factory,
                    settings.AI_TRANSLATION_CACHE_DAYS,
                ),
                name="translation-janitor",
            )
        )
    if settings.HEALTH_PROBES_ENABLED:
        loops.append(
            asyncio.create_task(run_probe_loop(app.state.probe_runner), name="health-probe")
        )
    await app.state.auth_passwords.warm_up()  # the dummy hash for unknown e-mails
    yield
    await app.state.auth_background.drain(
        within_seconds=10, cancel=True
    )  # let a link being sent go out
    for loop in loops:
        loop.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await loop
    # The counts of the last e-mails (stats/1), before the database closes; never for long.
    with contextlib.suppress(TimeoutError):
        async with asyncio.timeout(5):
            await app.state.plugin_registry.counted()
    shutdown_tracing()
    await engine.dispose()


def create_app(settings: Settings | None = None) -> FastAPI:
    given = settings is not None
    settings = settings or get_settings()
    configure_logging(level=settings.LOG_LEVEL, json_logs=settings.LOG_JSON)

    # The interactive docs and the live contract only where nobody depends on the installation
    # (audit LOW 1, DOS-09): the page loads Swagger from a CDN, and the contract is 370 KB built
    # on request. The frontend works against the committed docs/openapi.json.
    docs = settings.ENVIRONMENT in NON_PRODUCTION_ENVIRONMENTS
    app = FastAPI(
        title=settings.APP_NAME,
        version=settings.APP_VERSION,
        lifespan=lifespan,
        docs_url="/docs" if docs else None,
        redoc_url="/redoc" if docs else None,
        openapi_url="/openapi.json" if docs else None,
    )
    app.state.settings = settings
    if given:
        # What routes read through Depends(get_settings) follows an app built with its own
        # settings (tests, tools), not the process environment (task 014: its demo-mode check
        # followed the environment). Code that calls get_settings() itself still reads the
        # environment; on a real installation the app is built from it, so both agree.
        app.dependency_overrides[get_settings] = lambda: settings
    # One event bus per app instance: handlers subscribed here never leak into another app.
    app.state.event_bus = InMemoryEventBus()
    register_exception_handlers(app)
    app.include_router(health_router)
    app.include_router(operating_router)
    app.state.operating_session_factory = async_session_factory  # read-only; tests swap it
    app.include_router(auth_router)
    # Read on every tick, so tests can swap the factory after create_app.
    app.state.auth_session_factory = async_session_factory
    app.state.chat_session_factory = async_session_factory  # the chat purge; tests swap it
    # The energy certificate reminder (epic E12 X2b); tests swap the session factory.
    app.state.property_session_factory = async_session_factory
    app.state.registry_watch = RegistryWatch(
        lambda: app.state.property_session_factory,
        lambda: app.state.event_bus,
        lambda: app.state.plugin_registry,
        settings.INSTANCE_TIMEZONE,
    )
    app.include_router(property_router)
    app.include_router(property_public_router)
    app.include_router(meters_router)
    app.include_router(communication_router)
    app.include_router(governance_router)
    app.include_router(settings_router)
    app.include_router(files_router)
    app.include_router(issues_router)
    app.include_router(maintenance_router)
    app.include_router(documents_router)
    app.include_router(chat_router)
    app.include_router(translation_router)
    app.state.translation_flights = Flights()  # one flight per text at a time (E15)
    app.state.translation_session_factory = async_session_factory  # the janitor; tests swap it
    # Posts go out even without notifications; the factory is read on every tick (tests swap it).
    app.state.maintenance_session_factory = async_session_factory
    app.state.maintenance_publisher = Publisher(
        lambda: app.state.maintenance_session_factory, lambda: app.state.event_bus, settings
    )
    # Opens each new month's reading period; the factory is read on every tick (tests swap it).
    app.state.meters_session_factory = async_session_factory
    app.state.meters_period_opener = PeriodOpener(
        lambda: app.state.meters_session_factory, lambda: app.state.event_bus
    )
    # One registry per app instance, so enabling a plugin never leaks between apps or tests.
    # Plugins with incomplete settings raise here, so the app does not start half-configured.
    plugins = build_plugin_registry(settings)
    app.state.plugin_registry = plugins
    # Each e-mail attempt counts for stats/1; the factory is read on each count (tests swap it).
    app.state.usage_session_factory = async_session_factory
    plugins.count_email(EmailCounter(lambda: app.state.usage_session_factory))
    validate_auth_settings(settings, plugins)  # no app without the secrets of every sign-in
    get_settings_registry()  # a wrong setting declaration fails here, not on first use
    auth_catalog()  # a broken messages.csv fails now, not after a 202
    # Uploaded files (E11).
    validate_files_settings(settings)
    app.state.file_disk = LocalDisk(Path(settings.FILES_DIR))
    app.state.file_disk.ensure_layout()  # emptying tmp/ and the write probe run at startup
    app.state.upload_gate = UploadGate()
    app.state.file_reservations = Reservations()
    app.state.files_session_factory = async_session_factory  # the janitor; tests swap it
    # Health of each part (epic E17 H4): the probes of the core and of the plugins, run by the
    # loop health-probe, and the answer of /health/detail, computed at most every 30 seconds.
    app.state.health_session_factory = async_session_factory  # /health/detail; tests swap it
    app.state.probe_runner = ProbeRunner(
        [
            database_write_probe(lambda: app.state.health_session_factory),
            files_write_probe(lambda: app.state.file_disk),
            *plugins.probes(),
        ]
    )
    app.state.health_detail = DetailCache()
    app.state.auth_background = BackgroundWork()
    app.state.magic_link_requests = RecentPerAddress(
        LINKS_PER_IP_PER_HOUR, timedelta(hours=1).total_seconds()
    )
    app.state.invitation_queue = InvitationQueue(  # one drain at a time (docs/ARCHITECTURE.md 4.9)
        lambda: app.state.auth_session_factory,
        lambda: app.state.plugin_registry,
        lambda: app.state.settings,
    )
    app.state.auth_passwords = PasswordHashing()  # at most 2 Argon2id hashes at once
    # The AI provider's calls at once per installation (docs/ARCHITECTURE.md 17).
    app.state.ai_semaphore = asyncio.Semaphore(settings.AI_MAX_CONCURRENT_CALLS)
    app.state.ai_session_factory = async_session_factory  # the AI janitor; tests swap it
    if settings.NOTIFICATIONS_ENABLED:
        validate_channel_settings(settings, plugins)
        app.include_router(notifications_router)
        app.include_router(notifications_webhook_router)
        # The subscriber, the dispatcher and the scheduler read the factory on every use, so
        # tests can swap it after create_app.
        app.state.notifications_session_factory = async_session_factory
        subscriber = NotificationsSubscriber(
            lambda: app.state.notifications_session_factory,
            settings.DEFAULT_LOCALE,
            demo_mode=settings.DEMO_MODE_ENABLED,
            plugins=plugins,
        )
        subscriber.subscribe(app.state.event_bus)
        app.state.notifications_dispatcher = Dispatcher(
            lambda: app.state.notifications_session_factory, plugins, settings
        )
        app.state.notifications_scheduler = Scheduler(
            lambda: app.state.notifications_session_factory, subscriber, settings
        )
    app.include_router(setup_router)
    app.include_router(pulse_router)
    app.include_router(demo_router)
    # After every API route: the client only gets paths that nothing else answered.
    mount_frontend(app, settings.FRONTEND_DIST_DIR)

    # Inside the telemetry, so a refused body or write is logged and traced like any answer.
    app.add_middleware(ReadOnlyMiddleware)
    app.add_middleware(BodyLimitMiddleware)
    setup_telemetry(app, settings)
    # Outermost, so even the JSON 500 of the telemetry middleware carries the headers.
    app.add_middleware(SecurityHeadersMiddleware)
    return app


app = create_app()
