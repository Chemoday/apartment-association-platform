"""Probes that really run (epic E17, task H4; docs/API.md section 16).

The loop `health-probe` runs, every minute, each probe whose interval has passed, with its own
timeout, and keeps the last result. `/health/detail` only reads the results: an outside request
never makes the server write, connect or log in. The core brings the probe of the database; the
files module brings the probe of its directory, and a plugin may add its own (the SMTP login of
`common.email_smtp`). A probe still running past its timeout is not started again until it ends,
so a hung disk or server never piles up runs.

A failure is recorded as a machine code only, never as an exception text (it may hold an e-mail
address or a host name).
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal

import structlog
from sqlalchemy import DateTime, SmallInteger, text
from sqlalchemy.exc import DBAPIError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql.schema import CheckConstraint

from src.core.database import Base
from src.core.heartbeat import register_loop

logger = structlog.get_logger(__name__)

PROBE_LOOP_INTERVAL = timedelta(minutes=1)
READ_ONLY_SQLSTATE = "25006"  # read_only_sql_transaction

_sleep = asyncio.sleep  # tests replace it, never the global asyncio.sleep


class HealthProbeRecord(Base):
    """The one row the database probe writes (docs/SCHEMA.md section 6)."""

    __tablename__ = "core_health_probe"
    __table_args__ = (CheckConstraint("id = 1", name="ck_core_health_probe_single_row"),)

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True)
    checked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ProbeFailed(Exception):
    """A probe that failed for a known reason, with its machine code."""

    def __init__(self, error_code: str) -> None:
        super().__init__(error_code)
        self.error_code = error_code


@dataclass(frozen=True)
class Probe:
    name: str
    interval: timedelta
    timeout_seconds: float
    run: Callable[[], Awaitable[None]]
    # The code of an unexpected exception (a known one raises ProbeFailed).
    error_code: str


@dataclass(frozen=True)
class ProbeState:
    name: str
    interval_seconds: float
    status: Literal["ok", "failing", "pending"]
    age_seconds: float | None
    duration_ms: int | None
    error_code: str | None


@dataclass
class _Result:
    at: float
    duration_ms: int
    error_code: str | None


class ProbeRunner:
    """The probes of this process and their last results; `clock` is monotonic seconds."""

    def __init__(self, probes: list[Probe], clock: Callable[[], float] = time.monotonic) -> None:
        names = [probe.name for probe in probes]
        if len(set(names)) != len(names):
            raise ValueError(f"probe names repeat: {names}")
        self._probes = probes
        self._clock = clock
        self._results: dict[str, _Result] = {}
        # A run that outlived its timeout (a thread on a hung disk cannot be stopped).
        self._running: dict[str, asyncio.Task[None]] = {}

    async def run_due(self) -> None:
        """Run, one after another, every probe that never ran or whose interval has passed."""
        for probe in self._probes:
            still = self._running.get(probe.name)
            if still is not None:
                if not still.done():
                    continue  # keeps its TIMEOUT until the stuck run ends
                del self._running[probe.name]
            last = self._results.get(probe.name)
            if last is not None and self._clock() - last.at < probe.interval.total_seconds():
                continue
            await self.run(probe)

    async def run(self, probe: Probe) -> None:
        started = self._clock()
        task = asyncio.create_task(probe.run(), name=f"health-probe-{probe.name}")
        try:
            await asyncio.wait({task}, timeout=probe.timeout_seconds)
        finally:
            if not task.done():  # past the timeout, or the loop itself was cancelled
                # Never cancelled: a probe in a thread would go on running while its task looks
                # done, and the next pass would start another thread. The run keeps the probe
                # busy until it ends; the coroutine probes usually end on their own
                # (statement_timeout, the SMTP timeout, or the connection failing). Its late
                # result is dropped; TIMEOUT stays until the next run.
                task.add_done_callback(retrieve_outcome)
                self._running[probe.name] = task
        error_code: str | None = None
        if not task.done():
            error_code = "TIMEOUT"
        else:
            try:
                task.result()
            except ProbeFailed as failure:
                error_code = failure.error_code
            except Exception as exc:  # recorded as the probe's code; the loop goes on
                error_code = probe.error_code
                logger.warning(
                    "health_probe_error", probe=probe.name, error_type=type(exc).__name__
                )
        finished = self._clock()
        self._results[probe.name] = _Result(
            at=finished, duration_ms=round((finished - started) * 1000), error_code=error_code
        )
        if error_code is not None:
            logger.warning("health_probe_failed", probe=probe.name, error_code=error_code)

    def snapshot(self) -> list[ProbeState]:
        now = self._clock()
        states = []
        for probe in self._probes:
            result = self._results.get(probe.name)
            interval = probe.interval.total_seconds()
            if result is None:
                states.append(ProbeState(probe.name, interval, "pending", None, None, None))
                continue
            status: Literal["ok", "failing"] = "failing" if result.error_code else "ok"
            states.append(
                ProbeState(
                    probe.name,
                    interval,
                    status,
                    now - result.at,
                    result.duration_ms,
                    result.error_code,
                )
            )
        return states


def retrieve_outcome(task: asyncio.Task[object]) -> None:
    """Retrieve the outcome of a task left behind, so it is never reported as never retrieved."""
    if not task.cancelled():
        task.exception()


async def run_probe_loop(runner: ProbeRunner) -> None:
    """Run until cancelled: the due probes, then wait a minute."""
    beat = register_loop("health-probe", PROBE_LOOP_INTERVAL)
    while True:
        try:
            await runner.run_due()
            beat()
        except Exception:  # CancelledError is not an Exception, so cancelling still stops it
            logger.exception("health_probe_loop_failed")
        await _sleep(PROBE_LOOP_INTERVAL.total_seconds())


def database_write_probe(
    session_factory_provider: Callable[[], async_sessionmaker[AsyncSession]],
) -> Probe:
    """Write (insert or update) the one row of core_health_probe and commit: a read-only
    database, a full disk or a long lock fail here, while `SELECT 1` still passes. The factory is
    read on every run, so tests can swap it."""

    async def run() -> None:
        try:
            async with session_factory_provider()() as session, session.begin():
                await session.execute(text("SET LOCAL statement_timeout = '5s'"))
                # Always a real write (a missing row is put back), so a full disk shows.
                await session.execute(
                    text(
                        "INSERT INTO core_health_probe (id, checked_at) VALUES (1, now()) "
                        "ON CONFLICT (id) DO UPDATE SET checked_at = excluded.checked_at"
                    )
                )
        except DBAPIError as exc:
            if getattr(exc.orig, "sqlstate", None) == READ_ONLY_SQLSTATE:
                raise ProbeFailed("DATABASE_READ_ONLY") from exc
            raise ProbeFailed("DATABASE_ERROR") from exc
        except (SQLAlchemyError, OSError) as exc:
            raise ProbeFailed("DATABASE_ERROR") from exc

    return Probe(
        name="database_write",
        interval=timedelta(minutes=1),
        timeout_seconds=5.0,
        run=run,
        error_code="DATABASE_ERROR",
    )
