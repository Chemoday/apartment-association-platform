"""AiGate (docs/ARCHITECTURE.md 17): availability, quotas charged before the call, failures."""

import asyncio
import dataclasses
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.config import Settings
from src.core.exceptions import DomainError
from src.modules.ai import service as gate_module
from src.modules.ai.janitor import purge_tick
from src.modules.ai.models import CAPABILITY_CHECK, AiUsageMonth, AiUserUsage
from src.modules.ai.policies import wait_for
from src.modules.ai.schemas import UNITS, AiLimits, QuotaReason
from src.modules.ai.service import SWITCHES, AiGate
from src.plugins.registry import (
    AiProvider,
    AiProviderError,
    AiUsage,
    Capability,
    PluginRegistry,
    TranslationResult,
)
from tests.factories import create_building, create_user

LIMITS = AiLimits(calls_per_user_hour=3, units_per_user_day=100, units_per_month=250)
NOW = datetime(2026, 12, 3, 10, 30, tzinfo=UTC)


class FakeTranslation:
    prompt_version = "test"

    async def translate(self, fields: Mapping[str, str], target_locale: str) -> TranslationResult:
        return TranslationResult(
            fields=dict(fields),
            source_locale="et",
            usage=AiUsage(units=1, tokens_in=1, tokens_out=1, model="m", prompt_version="test"),
        )


def registry(settings: Settings | None = None, provider: bool = True) -> PluginRegistry:
    plugins = PluginRegistry(settings or Settings())
    if provider:
        plugins.register_ai_provider(AiProvider(name="fake", translation=FakeTranslation()))
    return plugins


def ok() -> TranslationResult:
    return TranslationResult(fields={}, source_locale="et", usage=AiUsage(1, 1, 1, "m", "test"))


@pytest.fixture(autouse=True)
def frozen_now(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gate_module, "_now", lambda: NOW)


@pytest.fixture
async def user_id(db_session: AsyncSession):
    building = await create_building(db_session)
    user = await create_user(db_session, building, "Ivan Petrov")
    await db_session.commit()  # the gate commits and rolls back on its own
    return user.id


def gate(session: AsyncSession, settings: Settings | None = None, **kw) -> AiGate:
    settings = settings or Settings()
    return AiGate(session, registry(settings, **kw), settings, asyncio.Semaphore(2))


async def call_ok() -> TranslationResult:
    return ok()


def test_every_capability_has_a_switch_and_a_unit() -> None:
    assert set(SWITCHES) == set(Capability) == set(UNITS)


def test_every_capability_is_in_the_table_checks_and_on_the_provider() -> None:
    # A new capability needs these places too (docs/ARCHITECTURE.md 16, rule 7).
    assert CAPABILITY_CHECK == "capability IN ({})".format(
        ", ".join(f"'{capability.value}'" for capability in Capability)
    )
    offered = {f.name: object() for f in dataclasses.fields(AiProvider) if f.name != "name"}
    assert AiProvider(name="all", **offered).capabilities == set(Capability)


async def test_a_capability_that_is_not_available_is_refused_before_any_charge(
    db_session: AsyncSession, user_id
) -> None:
    with pytest.raises(DomainError) as refused:
        await gate(db_session, provider=False).run(
            user_id, Capability.TRANSLATION, 1, LIMITS, call_ok
        )

    assert refused.value.error_code == "AI_UNAVAILABLE"
    assert await db_session.scalar(select(func.count()).select_from(AiUsageMonth)) == 0


def test_available_needs_a_provider_and_the_switch(db_session: AsyncSession) -> None:
    assert gate(db_session).available(Capability.TRANSLATION)
    assert not gate(db_session, provider=False).available(Capability.TRANSLATION)
    off = Settings(AI_TRANSLATION_ENABLED=False)
    assert not gate(db_session, off).available(Capability.TRANSLATION)


def test_one_ai_provider_per_installation() -> None:
    plugins = registry()
    with pytest.raises(ValueError, match="one AI plugin"):
        plugins.register_ai_provider(AiProvider(name="other", translation=FakeTranslation()))


async def test_a_call_is_charged_to_the_user_and_the_installation(
    db_session: AsyncSession, user_id
) -> None:
    result = await gate(db_session).run(user_id, Capability.TRANSLATION, 40, LIMITS, call_ok)

    assert result.source_locale == "et"
    month = await db_session.get(AiUsageMonth, ("TRANSLATION", NOW.date().replace(day=1)))
    assert (month.units, month.calls) == (40, 1)
    hour = await db_session.get(AiUserUsage, (user_id, "TRANSLATION", NOW.replace(minute=0)))
    assert (hour.units, hour.calls) == (40, 1)


async def test_the_hourly_calls_of_a_user(db_session: AsyncSession, user_id) -> None:
    for _ in range(3):
        await gate(db_session).run(user_id, Capability.TRANSLATION, 1, LIMITS, call_ok)

    with pytest.raises(DomainError) as refused:
        await gate(db_session).run(user_id, Capability.TRANSLATION, 1, LIMITS, call_ok)

    assert refused.value.status_code == 429
    assert refused.value.extra == {
        "capability": "TRANSLATION",
        "reason": "USER_HOURLY",
        "retry_after_seconds": 30 * 60,
    }
    assert refused.value.headers == {"Retry-After": "1800"}


async def test_the_daily_units_of_a_user_count_every_hour_of_the_day(
    db_session: AsyncSession, user_id
) -> None:
    db_session.add(
        AiUserUsage(
            user_id=user_id,
            capability="TRANSLATION",
            hour=NOW.replace(hour=7, minute=0),
            units=70,
            calls=1,
        )
    )
    await db_session.commit()

    with pytest.raises(DomainError) as refused:
        await gate(db_session).run(user_id, Capability.TRANSLATION, 31, LIMITS, call_ok)

    assert refused.value.extra["reason"] == "USER_DAILY"
    # Refused: nothing of this request was counted.
    assert await db_session.scalar(select(func.sum(AiUserUsage.units))) == 70
    assert await db_session.scalar(select(func.count()).select_from(AiUsageMonth)) == 0


async def test_the_monthly_units_of_the_installation(db_session: AsyncSession, user_id) -> None:
    db_session.add(
        AiUsageMonth(capability="TRANSLATION", month=NOW.date().replace(day=1), units=200, calls=9)
    )
    await db_session.commit()

    with pytest.raises(DomainError) as refused:
        await gate(db_session).run(user_id, Capability.TRANSLATION, 51, LIMITS, call_ok)

    assert refused.value.extra["reason"] == "INSTALLATION_MONTHLY"
    assert refused.value.extra["retry_after_seconds"] == wait_for(
        QuotaReason.INSTALLATION_MONTHLY, NOW
    )
    await gate(db_session).run(user_id, Capability.TRANSLATION, 50, LIMITS, call_ok)


async def test_more_units_than_a_month_allows_are_refused_at_once(
    db_session: AsyncSession, user_id
) -> None:
    roomy = AiLimits(calls_per_user_hour=3, units_per_user_day=1000, units_per_month=250)

    with pytest.raises(DomainError) as refused:
        await gate(db_session).run(user_id, Capability.TRANSLATION, 251, roomy, call_ok)

    assert refused.value.extra["reason"] == "INSTALLATION_MONTHLY"


async def test_a_failed_call_still_counts_and_is_a_503(db_session: AsyncSession, user_id) -> None:
    async def fails() -> TranslationResult:
        raise AiProviderError("BAD_STATUS")

    with pytest.raises(DomainError) as failed:
        await gate(db_session).run(user_id, Capability.TRANSLATION, 10, LIMITS, fails)

    assert (failed.value.status_code, failed.value.error_code) == (503, "AI_UNAVAILABLE")
    month = await db_session.get(AiUsageMonth, ("TRANSLATION", NOW.date().replace(day=1)))
    assert month.units == 10


async def test_a_slow_provider_hits_the_deadline(db_session: AsyncSession, user_id) -> None:
    async def slow() -> TranslationResult:
        await asyncio.sleep(1)
        return ok()

    settings = Settings(AI_TIMEOUT_SECONDS=0.05)
    with pytest.raises(DomainError) as failed:
        await gate(db_session, settings).run(user_id, Capability.TRANSLATION, 1, LIMITS, slow)

    assert failed.value.error_code == "AI_UNAVAILABLE"


async def test_old_rows_of_users_are_deleted_on_the_way(db_session: AsyncSession, user_id) -> None:
    db_session.add(
        AiUserUsage(
            user_id=user_id,
            capability="TRANSLATION",
            hour=NOW.replace(minute=0) - timedelta(days=3),
            units=5,
            calls=1,
        )
    )
    await db_session.commit()

    await gate(db_session).run(user_id, Capability.TRANSLATION, 1, LIMITS, call_ok)

    assert await db_session.scalar(select(func.count()).select_from(AiUserUsage)) == 1


def test_waits_until_the_quota_starts_again() -> None:
    now = datetime(2026, 12, 31, 23, 59, 30, tzinfo=UTC)
    assert wait_for(QuotaReason.USER_HOURLY, now) == 30
    assert wait_for(QuotaReason.USER_DAILY, now) == 30
    assert wait_for(QuotaReason.INSTALLATION_MONTHLY, now) == 30
    assert (
        wait_for(QuotaReason.INSTALLATION_MONTHLY, datetime(2026, 2, 10, tzinfo=UTC)) == 19 * 86400
    )


async def test_the_janitor_deletes_rows_older_than_two_days(
    db_session: AsyncSession, user_id, db_app
) -> None:
    for days, units in ((3, 5), (1, 7)):
        db_session.add(
            AiUserUsage(
                user_id=user_id,
                capability="TRANSLATION",
                hour=NOW.replace(minute=0) - timedelta(days=days),
                units=units,
                calls=1,
            )
        )
    await db_session.commit()

    assert await purge_tick(db_app.state.ai_session_factory, now=NOW) == 1
    assert await db_session.scalar(select(func.sum(AiUserUsage.units))) == 7


async def test_without_a_monthly_limit_the_month_is_still_counted(
    db_session: AsyncSession, user_id
) -> None:
    unlimited = AiLimits(calls_per_user_hour=3, units_per_user_day=10**9, units_per_month=None)
    db_session.add(
        AiUsageMonth(
            capability="TRANSLATION", month=NOW.date().replace(day=1), units=10**8, calls=9
        )
    )
    await db_session.commit()

    await gate(db_session).run(user_id, Capability.TRANSLATION, 10**6, unlimited, call_ok)

    month = await db_session.get(AiUsageMonth, ("TRANSLATION", NOW.date().replace(day=1)))
    assert (month.units, month.calls) == (10**8 + 10**6, 10)
