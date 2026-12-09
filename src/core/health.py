"""Liveness, readiness and the health of each part (docs/API.md section 16)."""

from __future__ import annotations

import asyncio
import hmac
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import func, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.core import heartbeat
from src.core.config import Settings
from src.core.database import DbSession
from src.core.domain_events import DomainEventRecord
from src.core.exceptions import DomainError, error_responses, not_found
from src.core.instance import compare_marker, read_marker
from src.core.migrations import image_head, image_revisions
from src.core.operating import OperatingState, current_mode, utcnow
from src.core.probes import ProbeRunner, retrieve_outcome

router = APIRouter(tags=["health"])

DETAIL_CACHE_SECONDS = 30.0
DATABASE_TIMEOUT_SECONDS = 5.0
OUTBOX_LATE_SECONDS = 600.0


class MarkerPart(BaseModel):
    status: Literal["ok", "mismatch", "missing", "unknown"]


class DatabasePart(BaseModel):
    status: Literal["ok", "failing"]
    latency_ms: int | None


class MigrationsPart(BaseModel):
    status: Literal["ok", "ahead", "behind", "unknown"]
    database: str | None
    image: str | None


class LoopPart(BaseModel):
    name: str
    status: Literal["ok", "stale"]
    interval_seconds: int
    last_success_age_seconds: int | None


class ProbePart(BaseModel):
    name: str
    status: Literal["ok", "failing", "pending"]
    interval_seconds: int
    age_seconds: int | None
    duration_ms: int | None
    error_code: str | None


class OutboxPart(BaseModel):
    status: Literal["ok", "late", "unknown"]
    pending: int | None = None
    oldest_age_seconds: int | None = None


class HealthDetail(BaseModel):
    """docs/API.md section 16; the same body with 200 (`ok`) and 503 (`failing`)."""

    status: Literal["ok", "failing"]
    checked_at: str
    database: DatabasePart
    migrations: MigrationsPart
    marker: MarkerPart
    loops: list[LoopPart]
    probes: list[ProbePart]
    outbox: OutboxPart
    operating: OperatingState  # never failing; read on every call, not cached

    @property
    def failing(self) -> bool:
        return (
            self.database.status != "ok"
            or self.migrations.status in ("behind", "unknown")
            or self.marker.status != "ok"
            or self.outbox.status != "ok"
            or any(loop.status == "stale" for loop in self.loops)
            or any(probe.status == "failing" for probe in self.probes)
        )


@router.get("/health")
async def health() -> dict[str, str]:
    """Liveness: the process is up and serving requests (no external dependencies checked)."""
    return {"status": "ok"}


@router.get("/health/ready", responses=error_responses({503: ["DATABASE_UNAVAILABLE"]}))
async def readiness(session: DbSession) -> dict[str, str]:
    """Readiness: the database is reachable."""
    try:
        await session.execute(text("SELECT 1"))
    except (SQLAlchemyError, OSError) as exc:
        raise DomainError(
            status_code=503,
            error_code="DATABASE_UNAVAILABLE",
            message="Database is not reachable.",
        ) from exc
    return {"status": "ok", "database": "ok"}


@router.get(
    "/health/detail",
    response_model=HealthDetail,
    responses={
        200: {"description": "Every part is fine (docs/API.md section 16)"},
        503: {"model": HealthDetail, "description": "A part fails; the same body says which"},
        **error_responses({404: ["NOT_FOUND"]}),
    },
)
async def health_detail(request: Request) -> JSONResponse:
    """The health of each part, behind `Authorization: Bearer <HEALTH_TOKEN>` (epic E17 H4).

    Without the setting, the header or with a wrong key: 404. Computed at most every 30 seconds;
    never runs a probe (the loop health-probe does)."""
    settings: Settings = request.app.state.settings
    if not _authorized(settings, request.headers.get("authorization", "")):
        raise not_found("NOT_FOUND", "Not Found")
    cache: DetailCache = request.app.state.health_detail
    detail = await cache.get(lambda: _compute(request))
    # The operating mode as this process applies it now, never 30 seconds late.
    detail = detail.model_copy(update={"operating": current_mode().state(utcnow())})
    return JSONResponse(
        status_code=503 if detail.failing else 200, content=detail.model_dump(mode="json")
    )


def _authorized(settings: Settings, header: str) -> bool:
    expected = settings.HEALTH_TOKEN.get_secret_value()
    if not expected:
        return False
    scheme, _, given = header.partition(" ")
    if scheme.lower() != "bearer" or not given:
        return False
    return hmac.compare_digest(given.strip().encode(), expected.encode())


class DetailCache:
    """One answer per 30 seconds for all callers; `clock` is monotonic seconds."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = asyncio.Lock()
        self._at: float | None = None
        self._value: HealthDetail | None = None

    async def get(self, compute: Callable[[], Awaitable[HealthDetail]]) -> HealthDetail:
        async with self._lock:
            fresh = self._at is not None and self._clock() - self._at < DETAIL_CACHE_SECONDS
            if not fresh or self._value is None:
                self._value = await compute()
                self._at = self._clock()
            return self._value


async def _compute(request: Request) -> HealthDetail:
    settings: Settings = request.app.state.settings
    runner: ProbeRunner = request.app.state.probe_runner
    parts = await database_parts(request.app.state.health_session_factory, settings)
    detail = HealthDetail(
        status="ok",  # replaced below once every part is known
        checked_at=datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        database=parts.database,
        migrations=parts.migrations,
        marker=parts.marker,
        loops=[
            LoopPart(
                name=state.name,
                status="stale" if state.stale else "ok",
                interval_seconds=round(state.interval_seconds),
                last_success_age_seconds=_seconds(state.last_success_age_seconds),
            )
            for state in heartbeat.snapshot()
        ],
        probes=[
            ProbePart(
                name=state.name,
                status=state.status,
                interval_seconds=round(state.interval_seconds),
                age_seconds=_seconds(state.age_seconds),
                duration_ms=state.duration_ms,
                error_code=state.error_code,
            )
            for state in runner.snapshot()
        ],
        outbox=parts.outbox,
        operating=current_mode().state(utcnow()),
    )
    return detail.model_copy(update={"status": "failing" if detail.failing else "ok"})


@dataclass(frozen=True)
class DatabaseParts:
    database: DatabasePart
    migrations: MigrationsPart
    marker: MarkerPart
    outbox: OutboxPart


# Runs left behind by the deadline (a database that does not answer); kept until they end.
_LEFT_BEHIND: set[asyncio.Task[DatabaseParts]] = set()


async def database_parts(
    session_factory: async_sessionmaker[AsyncSession], settings: Settings
) -> DatabaseParts:
    """The parts read from the database, within DATABASE_TIMEOUT_SECONDS. A database that does
    not answer in time leaves its run behind (closing a stuck session takes longer than the
    deadline) and counts as failing at once."""
    task = asyncio.create_task(_read_database(session_factory, settings))
    try:
        await asyncio.wait({task}, timeout=DATABASE_TIMEOUT_SECONDS)
    finally:
        if not task.done():  # past the deadline, or the caller itself was cancelled
            task.cancel()
            _LEFT_BEHIND.add(task)
            task.add_done_callback(_LEFT_BEHIND.discard)
            task.add_done_callback(retrieve_outcome)
    if not task.done():
        return _database_unreachable()
    try:
        return task.result()
    except (SQLAlchemyError, OSError):
        return _database_unreachable()


def _database_unreachable() -> DatabaseParts:
    return DatabaseParts(
        database=DatabasePart(status="failing", latency_ms=None),
        migrations=MigrationsPart(status="unknown", database=None, image=image_head()),
        marker=MarkerPart(status="unknown"),
        outbox=OutboxPart(status="unknown"),
    )


async def _read_database(
    session_factory: async_sessionmaker[AsyncSession], settings: Settings
) -> DatabaseParts:
    """Four short queries: SELECT 1, the migration revision, the marker, the outbox."""
    started = time.monotonic()
    async with session_factory() as session:
        await session.execute(text("SELECT 1"))
        latency_ms = round((time.monotonic() - started) * 1000)
        revision = await session.scalar(text("SELECT version_num FROM alembic_version"))
        record = await read_marker(session)
        pending, oldest = (
            await session.execute(
                select(func.count(), func.min(DomainEventRecord.occurred_at)).where(
                    DomainEventRecord.published_at.is_(None),
                    DomainEventRecord.failed_at.is_(None),
                )
            )
        ).one()
    oldest_age = (datetime.now(UTC) - oldest).total_seconds() if oldest is not None else 0.0
    return DatabaseParts(
        database=DatabasePart(status="ok", latency_ms=latency_ms),
        migrations=MigrationsPart(
            status=migration_status(revision), database=revision, image=image_head()
        ),
        marker=MarkerPart(status=compare_marker(record, settings.INSTANCE_ID)),
        outbox=OutboxPart(
            status="late" if oldest_age > OUTBOX_LATE_SECONDS else "ok",
            pending=pending,
            oldest_age_seconds=round(max(oldest_age, 0.0)),
        ),
    )


def migration_status(revision: str | None) -> Literal["ok", "ahead", "behind", "unknown"]:
    """The database's revision against this image: newer after a rollback, older when the
    migration did not run."""
    if revision is None:
        return "unknown"
    if revision == image_head():
        return "ok"
    return "behind" if revision in image_revisions() else "ahead"


def _seconds(value: float | None) -> int | None:
    return None if value is None else round(value)
