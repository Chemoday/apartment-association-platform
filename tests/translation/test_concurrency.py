"""The single flight of the translation on a real database (docs/ARCHITECTURE.md 18).

Two residents press "Translate" on the same new notice at the same moment, each with a session
of their own: one call reaches the provider, the waiting request holds no transaction, and when
the provider fails the first one, the second answers the same without a call.
"""

import asyncio
import uuid
from collections.abc import AsyncIterator, Mapping
from datetime import UTC, datetime

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from src.core.config import Settings
from src.core.database import build_engine, session_outbox
from src.core.event_bus import InMemoryEventBus
from src.core.exceptions import DomainError
from src.modules.ai.service import AiGate
from src.modules.building_settings.models import BuildingSettingRecord
from src.modules.communication.schemas import PostCreateRequest
from src.modules.communication.service import CommunicationService
from src.modules.property.service import ProfileService
from src.modules.translation.flight import Flights
from src.modules.translation.schemas import EntityType, TranslationRequest
from src.modules.translation.service import TranslationService
from src.plugins.registry import (
    AiProvider,
    AiProviderError,
    AiUsage,
    PluginRegistry,
    TranslationResult,
)
from tests.db_utils import MigratedDatabase
from tests.issues.conftest import build_issue_world


class BlockingTranslation:
    prompt_version = "test1"

    def __init__(self, fail: bool = False) -> None:
        self.calls = 0
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.fail = fail

    async def translate(self, fields: Mapping[str, str], target_locale: str) -> TranslationResult:
        self.calls += 1
        self.started.set()
        await self.release.wait()
        if self.fail:
            raise AiProviderError("BAD_STATUS")
        return TranslationResult(
            fields={key: f"[{target_locale}] {value}" for key, value in fields.items()},
            source_locale="et",
            usage=AiUsage(1, 1, 1, "fake", self.prompt_version),
        )


class WatchedFlights(Flights):
    """Tells the test when a follower starts to wait."""

    def __init__(self) -> None:
        super().__init__()
        self.waiting = asyncio.Event()

    async def follow(self, key):
        if self.running(key):
            self.waiting.set()
        return await super().follow(key)


@pytest.fixture
async def engine(migrated_database: MigratedDatabase) -> AsyncIterator[AsyncEngine]:
    async with migrated_database() as url:
        engine = build_engine(url)
        yield engine
        await engine.dispose()


async def a_notice(engine: AsyncEngine):
    """The issue tracker's building with the translation on and a topic by Mari Tamm."""
    async with AsyncSession(engine, expire_on_commit=False) as session:
        world = await build_issue_world(session)
        session.add(
            BuildingSettingRecord(
                building_id=world.building.id,
                key="translation.enabled",
                value=True,
                updated_at=datetime.now(UTC),
            )
        )
        author = await ProfileService(session).get_current_user(world.tenant_2.id)
        outbox = session_outbox(session, InMemoryEventBus())
        post = await CommunicationService(session, outbox).create_post(
            author,
            PostCreateRequest(post_type="FORUM_TOPIC", title="Vesi on kinni", body="Homme."),
        )
        await session.commit()
        return world, post.id


async def translate_as(
    engine: AsyncEngine,
    user_id: uuid.UUID,
    post_id: uuid.UUID,
    plugins: PluginRegistry,
    flights: Flights,
    semaphore: asyncio.Semaphore,
    sessions: list[AsyncSession],
):
    settings = plugins.settings
    async with AsyncSession(engine, expire_on_commit=False) as session:
        sessions.append(session)
        user = await ProfileService(session).get_current_user(user_id)
        service = TranslationService(
            session, AiGate(session, plugins, settings, semaphore), plugins, settings, flights
        )
        try:
            return await service.translate(
                user,
                TranslationRequest(
                    entity_type=EntityType.POST, entity_id=post_id, target_locale="ru"
                ),
            )
        finally:
            await session.commit()


async def race(engine: AsyncEngine, translation: BlockingTranslation):
    world, post_id = await a_notice(engine)
    plugins = PluginRegistry(Settings())
    plugins.register_ai_provider(AiProvider(name="fake", translation=translation))
    flights, semaphore, sessions = WatchedFlights(), asyncio.Semaphore(4), []
    first = asyncio.create_task(
        translate_as(engine, world.owner_14.id, post_id, plugins, flights, semaphore, sessions)
    )
    await asyncio.wait_for(translation.started.wait(), 5)  # the first leads, in the provider
    second = asyncio.create_task(
        translate_as(engine, world.family_14.id, post_id, plugins, flights, semaphore, sessions)
    )
    await asyncio.wait_for(flights.waiting.wait(), 5)
    assert not sessions[1].in_transaction()  # the follower holds no connection while it waits
    assert not second.done()
    translation.release.set()
    return await asyncio.gather(first, second, return_exceptions=True)


async def test_one_call_for_two_readers_and_no_transaction_while_waiting(
    engine: AsyncEngine,
) -> None:
    translation = BlockingTranslation()

    first, second = await race(engine, translation)

    assert translation.calls == 1
    assert first.fields.title == second.fields.title == "[ru] Vesi on kinni"


async def test_a_failed_leader_fails_its_followers_without_a_call(engine: AsyncEngine) -> None:
    translation = BlockingTranslation(fail=True)

    first, second = await race(engine, translation)

    assert translation.calls == 1
    for outcome in (first, second):
        assert isinstance(outcome, DomainError) and outcome.error_code == "AI_UNAVAILABLE"
