"""AiGate: the only way a feature module reaches the AI provider (docs/ARCHITECTURE.md 16-17).

It says whether a capability is available, charges its quota before the call, limits the
calls at once per installation, applies the deadline and turns a provider failure into
`503 AI_UNAVAILABLE`. It never sees what is sent or answered: the feature module makes the call
inside `run`, and only the usage (counts) comes back here.
"""

import asyncio
import time
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Protocol, TypeVar

import structlog
from fastapi import Request
from opentelemetry import metrics
from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.config import Settings
from src.core.database import DbSession
from src.core.exceptions import DomainError
from src.core.months import UtcMonth
from src.modules.ai.models import AiUsageMonth, AiUserUsage
from src.modules.ai.policies import day_start, hour_start, month_start, wait_for
from src.modules.ai.schemas import AiLimits, QuotaReason
from src.plugins.registry import AiProviderError, AiUsage, Capability, PluginRegistry

__all__ = [
    "AiGate",
    "ai_unavailable",
    "get_ai_gate",
    "is_ai_unavailable",
    "translation_usage",
]

logger = structlog.get_logger(__name__)
_meter = metrics.get_meter(__name__)
_calls = _meter.create_counter(
    "ai.calls", description="Calls to the AI provider by capability and result code"
)
_units = _meter.create_counter("ai.units", description="Units charged by capability")

# The server's switch of each capability (docs/DEPLOYMENT.md "AI providers").
SWITCHES: dict[Capability, str] = {Capability.TRANSLATION: "AI_TRANSLATION_ENABLED"}
USER_ROWS_KEPT = timedelta(days=2)


class _Used(Protocol):
    @property
    def usage(self) -> AiUsage: ...


Result = TypeVar("Result", bound=_Used)


def _now() -> datetime:
    return datetime.now(UTC)


def ai_unavailable() -> DomainError:
    return DomainError(
        status_code=503,
        error_code="AI_UNAVAILABLE",
        message="The AI service is not available right now; try again later.",
    )


def is_ai_unavailable(error: DomainError) -> bool:
    """Whether an error is the 503 of a failed or refused call (not a quota, not a refusal of
    the feature module)."""
    return error.error_code == "AI_UNAVAILABLE"


def _rate_limited(capability: Capability, reason: QuotaReason, wait: int) -> DomainError:
    return DomainError(
        status_code=429,
        error_code="RATE_LIMITED",
        message="The quota of this feature is used up for now; try again later.",
        extra={"capability": capability.value, "reason": reason.value, "retry_after_seconds": wait},
        headers={"Retry-After": str(wait)},
    )


class AiGate:
    def __init__(
        self,
        session: AsyncSession,
        plugins: PluginRegistry,
        settings: Settings,
        semaphore: asyncio.Semaphore,
    ) -> None:
        self.session = session
        self.plugins = plugins
        self.settings = settings
        self.semaphore = semaphore

    def available(self, capability: Capability) -> bool:
        """A provider offers the capability and the server's switch is on."""
        return capability in self.plugins.ai_capabilities() and bool(
            getattr(self.settings, SWITCHES[capability])
        )

    async def run(
        self,
        user_id: uuid.UUID,
        capability: Capability,
        units: int,
        limits: AiLimits,
        call: Callable[[], Awaitable[Result]],
    ) -> Result:
        """Charge `units` to the user and the installation, then make `call` within the deadline.

        The charge is committed on the caller's session before the call (the caller must have
        no unsaved changes then), so a failed call still counts and no transaction stays open
        while the provider answers. Raises 429 when a quota is used up, 503 when the capability
        is not available or the call fails.
        """
        if not self.available(capability):
            raise ai_unavailable()
        await self._charge(user_id, capability, units, limits)
        started = time.monotonic()
        try:
            async with asyncio.timeout(self.settings.AI_TIMEOUT_SECONDS):
                async with self.semaphore:
                    result = await call()
        except TimeoutError:
            self._record(capability, "TIMEOUT", started)
            raise ai_unavailable() from None
        except AiProviderError as failure:
            self._record(capability, failure.code, started)
            raise ai_unavailable() from None
        self._record(capability, "OK", started, result.usage)
        return result

    def failed_check(self, capability: Capability, usage: AiUsage, problem: str) -> DomainError:
        """The feature module's checks refused an answer (`problem`: the code of the check,
        never text): count it and return the 503."""
        _calls.add(1, {"capability": capability.value, "result": "CHECK_FAILED"})
        logger.warning(
            "ai_answer_refused",
            capability=capability.value,
            problem=problem,
            model=usage.model,
            prompt_version=usage.prompt_version,
        )
        return ai_unavailable()

    async def _charge(
        self, user_id: uuid.UUID, capability: Capability, units: int, limits: AiLimits
    ) -> None:
        now = _now()
        hour = hour_start(now)
        # Only the caller's own old rows: charges of different users never lock each other.
        await self.session.execute(
            delete(AiUserUsage).where(
                AiUserUsage.user_id == user_id, AiUserUsage.hour < hour - USER_ROWS_KEPT
            )
        )
        # The row of this user and hour is locked until the commit, so two requests of one user
        # are counted one after the other.
        charged = await self.session.scalar(
            pg_insert(AiUserUsage)
            .values(user_id=user_id, capability=capability.value, hour=hour, units=units, calls=1)
            .on_conflict_do_update(
                index_elements=["user_id", "capability", "hour"],
                set_={"units": AiUserUsage.units + units, "calls": AiUserUsage.calls + 1},
                where=AiUserUsage.calls < limits.calls_per_user_hour,
            )
            .returning(AiUserUsage.calls)
        )
        if charged is None:
            await self._refuse(capability, QuotaReason.USER_HOURLY, now)
        today = await self.session.scalar(
            select(func.coalesce(func.sum(AiUserUsage.units), 0)).where(
                AiUserUsage.user_id == user_id,
                AiUserUsage.capability == capability.value,
                AiUserUsage.hour >= day_start(now),
            )
        )
        if today > limits.units_per_user_day:
            await self._refuse(capability, QuotaReason.USER_DAILY, now)
        limit = limits.units_per_month
        if limit is not None and units > limit:
            await self._refuse(capability, QuotaReason.INSTALLATION_MONTHLY, now)
        month = await self.session.scalar(  # counted always, for the statistics
            pg_insert(AiUsageMonth)
            .values(capability=capability.value, month=month_start(now), units=units, calls=1)
            .on_conflict_do_update(
                index_elements=["capability", "month"],
                set_={"units": AiUsageMonth.units + units, "calls": AiUsageMonth.calls + 1},
                where=None if limit is None else AiUsageMonth.units + units <= limit,
            )
            .returning(AiUsageMonth.units)
        )
        if month is None:
            await self._refuse(capability, QuotaReason.INSTALLATION_MONTHLY, now)
        await self.session.commit()
        _units.add(units, {"capability": capability.value})

    async def _refuse(self, capability: Capability, reason: QuotaReason, now: datetime) -> None:
        await self.session.rollback()
        logger.info("ai_quota_used", capability=capability.value, reason=reason.value)
        raise _rate_limited(capability, reason, wait_for(reason, now))

    def _record(
        self, capability: Capability, code: str, started: float, usage: AiUsage | None = None
    ) -> None:
        _calls.add(1, {"capability": capability.value, "result": code})
        logger.info(
            "ai_call",
            capability=capability.value,
            result=code,
            duration_ms=round((time.monotonic() - started) * 1000),
            units=usage.units if usage else None,
            tokens_in=usage.tokens_in if usage else None,
            tokens_out=usage.tokens_out if usage else None,
            model=usage.model if usage else None,
        )


def get_ai_gate(request: Request, session: DbSession) -> AiGate:
    """FastAPI dependency: the gate over the request's session and the app's semaphore."""
    state = request.app.state
    return AiGate(session, state.plugin_registry, state.settings, state.ai_semaphore)


async def translation_usage(session: AsyncSession, month: UtcMonth) -> dict[str, int]:
    """Characters charged to translation and calls to the provider in the month (stats/1)."""
    row = (
        await session.execute(
            select(AiUsageMonth.units, AiUsageMonth.calls).where(
                AiUsageMonth.capability == Capability.TRANSLATION.value,
                AiUsageMonth.month == month.first_day,
            )
        )
    ).first()
    return {"characters": int(row.units) if row else 0, "calls": int(row.calls) if row else 0}
