"""The operating mode of an installation: read-only and the maintenance notice (backend task 003,
docs/CONTRACT.md section 8, docs/API.md section 18).

An operator switches both with the commands of `python -m src.core.operating`; they live in the
one row of `core_operating_mode`, so they survive a restart of the backend. A backup leaves that
row out (`src.app.backup` DUMP_OPTIONS), so a restored installation always starts writable and
without a notice: an association that leaves a hosting with its export never starts read-only.

The app process reads the row before it serves (it does not start without it) and then every
REFRESH_SECONDS (the loop `operating-mode`) into one cache per process; the read-only check of
every write request and the pausing loops read only that cache, never the database. A command
that switches read-only returns once the running app confirms the change.

Every background loop is listed in PAUSED_IN_READ_ONLY or RUNNING_IN_READ_ONLY
(docs/ARCHITECTURE.md section 20); tests/core/test_operating.py fails for a loop in neither.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import structlog
from pydantic import BaseModel
from sqlalchemy import Boolean, DateTime, SmallInteger
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql.schema import CheckConstraint

from src.core.database import Base
from src.core.domain_events import SessionFactory
from src.core.heartbeat import register_loop

logger = structlog.get_logger(__name__)

REFRESH_SECONDS = 2.0
START_READ_SECONDS = 30.0  # the app waits this long for the database before it gives up
# A notice is for one planned piece of work, announced a few days ahead.
MAINTENANCE_LONGEST = timedelta(days=7)
MAINTENANCE_FURTHEST_START = timedelta(days=14)

# What each background loop does while read-only (docs/API.md section 18): those that create
# data, send messages or delete what cannot come back (accounts erased, files removed from the
# disk while a backup or a move may copy them) skip their passes; the others only delete caches
# or what has to go on time (chat after two hours), relay events whose messages wait for the
# dispatcher, or check health.
PAUSED_IN_READ_ONLY = frozenset(
    {
        "auth-cleanup",
        "auth-invitation-queue",
        "files-janitor",
        "maintenance-publisher",
        "meters-period-opener",
        "notifications-dispatcher",
        "notifications-scheduler",
        "registry-watch",
    }
)
RUNNING_IN_READ_ONLY = frozenset(
    {
        "ai-janitor",
        "chat-purge",
        "domain-event-relay",
        "health-probe",
        "operating-mode",
        "translation-janitor",
    }
)

_sleep = asyncio.sleep  # tests replace it, never the global asyncio.sleep
_monotonic = time.monotonic  # tests replace it


def utcnow() -> datetime:
    """The clock of the operating mode (tests replace it)."""
    return datetime.now(UTC)


class OperatingModeRecord(Base):
    """The one row of the operating mode (docs/SCHEMA.md section 6); no row means neither."""

    __tablename__ = "core_operating_mode"
    __table_args__ = (
        CheckConstraint("id = 1", name="ck_core_operating_mode_single_row"),
        CheckConstraint(
            "(maintenance_starts_at IS NULL) = (maintenance_ends_at IS NULL)",
            name="ck_core_operating_mode_maintenance_pair",
        ),
        CheckConstraint(
            "(read_only_since IS NULL) = NOT read_only",
            name="ck_core_operating_mode_read_only_since",
        ),
    )

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True)
    read_only: Mapped[bool] = mapped_column(Boolean, nullable=False)
    read_only_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    maintenance_starts_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    maintenance_ends_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    changed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


@dataclass(frozen=True)
class Maintenance:
    starts_at: datetime
    ends_at: datetime


@dataclass(frozen=True)
class Mode:
    read_only: bool = False
    read_only_since: datetime | None = None
    maintenance: Maintenance | None = None  # as stored; `notice` drops one that has ended

    def notice(self, now: datetime) -> Maintenance | None:
        """The maintenance notice to show at `now`: from when it was set until it ends."""
        if self.maintenance is None or self.maintenance.ends_at <= now:
            return None
        return self.maintenance

    def state(self, now: datetime) -> OperatingState:
        """The mode at `now`, as the commands and /health/detail give it."""
        notice = self.notice(now)
        return OperatingState(
            read_only=self.read_only,
            read_only_since=self.read_only_since,
            maintenance=None
            if notice is None
            else MaintenanceView(starts_at=notice.starts_at, ends_at=notice.ends_at),
        )


class MaintenanceView(BaseModel):
    starts_at: datetime
    ends_at: datetime


class OperatingModeView(BaseModel):
    """What the client app shows (docs/API.md section 18): a notice that changes are refused
    while `read_only`, and a notice of the planned work while `maintenance` is not null; the
    texts are the app's own."""

    read_only: bool
    maintenance: MaintenanceView | None


class OperatingState(OperatingModeView):
    """The result of the commands (docs/CONTRACT.md section 8) and the part `operating` of
    /health/detail."""

    read_only_since: datetime | None


def _mode_of(record: OperatingModeRecord | None) -> Mode:
    if record is None:
        return Mode()
    maintenance = None
    if record.maintenance_starts_at is not None and record.maintenance_ends_at is not None:
        maintenance = Maintenance(record.maintenance_starts_at, record.maintenance_ends_at)
    return Mode(record.read_only, record.read_only_since, maintenance)


async def read_mode(session: AsyncSession) -> Mode:
    return _mode_of(await session.get(OperatingModeRecord, 1, populate_existing=True))


class InvalidMaintenance(ValueError):
    """The times of a maintenance notice break a rule; the message says which."""


def check_maintenance(starts_at: datetime, ends_at: datetime, now: datetime) -> Maintenance:
    """The rules of a notice (docs/CONTRACT.md section 8); times must carry their zone."""
    if starts_at.tzinfo is None or ends_at.tzinfo is None:
        raise InvalidMaintenance("the times must name their zone, e.g. 2027-01-05T00:00:00Z")
    starts_at, ends_at = starts_at.astimezone(UTC), ends_at.astimezone(UTC)
    if ends_at <= starts_at:
        raise InvalidMaintenance("the end must come after the start")
    if ends_at <= now:
        raise InvalidMaintenance("the end has passed")
    if ends_at - starts_at > MAINTENANCE_LONGEST:
        raise InvalidMaintenance("the work may last at most 7 days")
    if starts_at - now > MAINTENANCE_FURTHEST_START:
        raise InvalidMaintenance("the start may be at most 14 days ahead")
    return Maintenance(starts_at, ends_at)


async def _write(session: AsyncSession, now: datetime, **values: object) -> Mode:
    """Change the given columns of the row, created as neither when it is missing."""
    defaults = {"read_only": False, "read_only_since": None}
    await session.execute(
        insert(OperatingModeRecord)
        .values(id=1, changed_at=now, **{**defaults, **values})
        .on_conflict_do_update(index_elements=["id"], set_={"changed_at": now, **values})
    )
    await session.commit()
    return await read_mode(session)


async def set_read_only(session: AsyncSession, on: bool, now: datetime) -> Mode:
    """Switch read-only on or off; switching it on again keeps the time it began."""
    current = await read_mode(session)
    if current.read_only == on:
        return current
    return await _write(session, now, read_only=on, read_only_since=now if on else None)


async def set_maintenance(session: AsyncSession, notice: Maintenance, now: datetime) -> Mode:
    """Set the notice, in place of any earlier one."""
    return await _write(
        session, now, maintenance_starts_at=notice.starts_at, maintenance_ends_at=notice.ends_at
    )


async def clear_maintenance(session: AsyncSession, now: datetime) -> Mode:
    current = await read_mode(session)
    if current.maintenance is None:
        return current
    return await _write(session, now, maintenance_starts_at=None, maintenance_ends_at=None)


class ModeCache:
    """The mode this process applies."""

    def __init__(self) -> None:
        self.mode = Mode()

    async def refresh(self, session_factory: SessionFactory) -> Mode:
        async with session_factory() as session:
            mode = await read_mode(session)
        if mode.read_only != self.mode.read_only:
            logger.info("operating_read_only", read_only=mode.read_only)
        self.mode = mode
        return mode


CACHE = ModeCache()


def current_mode() -> Mode:
    """The mode of this process, read through the shared cache (tests may replace it)."""
    return CACHE.mode


def writes_paused() -> bool:
    """True while read-only: the loops of PAUSED_IN_READ_ONLY skip their pass."""
    return CACHE.mode.read_only


async def refresh_mode(session_factory: SessionFactory) -> Mode:
    """Read the mode into the shared cache."""
    return await CACHE.refresh(session_factory)


async def load_at_start(session_factory: SessionFactory) -> Mode:
    """Read the mode before the app serves, retrying for START_READ_SECONDS: an app that
    cannot read it does not start, so it never accepts a write that read-only refuses."""
    deadline = _monotonic() + START_READ_SECONDS
    while True:
        try:
            return await refresh_mode(session_factory)
        except Exception:
            if _monotonic() >= deadline:
                raise
            logger.warning("operating_mode_read_retry", exc_info=True)
        await _sleep(1.0)


async def run_refresh_loop(session_factory_provider: Callable[[], SessionFactory]) -> None:
    """Run until cancelled: wait REFRESH_SECONDS, then read the mode (load_at_start read it
    first). A failed read keeps the last mode."""
    beat = register_loop("operating-mode", REFRESH_SECONDS)
    while True:
        await _sleep(REFRESH_SECONDS)
        try:
            await refresh_mode(session_factory_provider())
            beat()
        except Exception:  # CancelledError is not an Exception, so cancelling still stops it
            logger.exception("operating_mode_refresh_failed")
