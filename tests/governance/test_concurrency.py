"""Real concurrency on committed data for polls: two connections, two transactions."""

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from src.core.database import build_engine
from src.core.event_bus import EventOutbox, InMemoryEventBus
from src.core.exceptions import DomainError
from src.modules.governance import service as governance_service
from src.modules.governance.models import BallotRevision, PollResult
from src.modules.governance.schemas import (
    AnswerInput,
    BallotRequest,
    DeadlineUpdate,
    Eligibility,
    PollDraftRequest,
    PollUnit,
    QuestionDraft,
)
from src.modules.governance.service import GovernanceService
from src.modules.property.service import ProfileService
from tests.db_utils import MigratedDatabase
from tests.governance.conftest import PollWorld, build_poll_world

BLOCKED = 0.5


@pytest.fixture
async def committed(migrated_database: MigratedDatabase) -> AsyncIterator[tuple[AsyncEngine, dict]]:
    async with migrated_database() as url:
        engine = build_engine(url)
        async with AsyncSession(engine, expire_on_commit=False) as session:
            world: PollWorld = await build_poll_world(session)
            chairman = await ProfileService(session).get_current_user(world.chairman.id)
            service = GovernanceService(session, EventOutbox(InMemoryEventBus()))
            draft = PollDraftRequest(
                title="Clean-up",
                eligibility=Eligibility.RESIDENTS,
                unit=PollUnit.APARTMENT,
                closes_at=datetime.now(UTC) + timedelta(days=3),
                questions=[
                    QuestionDraft(text="Bags?", answer_mode="OWN_VALUE", value_type="NUMBER")
                ],
            )
            poll = await service.create_poll(chairman, draft)
            poll = await service.open_poll(chairman, poll.id)
            await session.commit()
        try:
            yield engine, {"world": world, "poll": poll}
        finally:
            await engine.dispose()


async def service_for(session: AsyncSession, user_id):
    profile = ProfileService(session)
    return GovernanceService(session), await profile.get_current_user(user_id)


def bags(poll, value: str) -> BallotRequest:
    return BallotRequest(answers=[AnswerInput(question_id=poll.questions[0].id, value=value)])


async def test_two_answers_of_one_apartment_get_consecutive_versions(committed) -> None:
    engine, data = committed
    world, poll = data["world"], data["poll"]
    async with AsyncSession(engine) as first, AsyncSession(engine) as second:
        owner_service, owner = await service_for(first, world.owner_14.id)
        family_service, family = await service_for(second, world.family_14.id)
        await owner_service.answer(owner, poll.id, bags(poll, "1"))
        waiting = asyncio.create_task(family_service.answer(family, poll.id, bags(poll, "2")))
        await asyncio.sleep(BLOCKED)
        assert not waiting.done(), "the second answer waits for the unit's lock"
        await first.commit()
        await waiting
        await second.commit()

    async with AsyncSession(engine) as check:
        revisions = list(
            await check.scalars(select(BallotRevision.revision).order_by(BallotRevision.revision))
        )
    assert revisions == [1, 2]


async def test_an_answer_racing_a_close_is_either_in_or_refused(committed) -> None:
    engine, data = committed
    world, poll = data["world"], data["poll"]
    async with AsyncSession(engine) as board_session, AsyncSession(engine) as resident_session:
        board_service, chairman = await service_for(board_session, world.chairman.id)
        resident_service, owner = await service_for(resident_session, world.owner_14.id)
        await board_service.close_poll(chairman, poll.id)
        waiting = asyncio.create_task(resident_service.answer(owner, poll.id, bags(poll, "1")))
        await asyncio.sleep(BLOCKED)
        assert not waiting.done(), "the answer waits for the closing transaction"
        await board_session.commit()
        with pytest.raises(DomainError) as refused:
            await waiting
        assert refused.value.error_code == "POLL_NOT_OPEN"

    async with AsyncSession(engine) as check:
        assert await check.scalar(select(func.count()).select_from(BallotRevision)) == 0


def pass_the_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    """The service's clock goes past the first deadline of the poll (3 days), not past an
    extension by 5 days."""
    monkeypatch.setattr(governance_service, "_now", lambda: datetime.now(UTC) + timedelta(days=4))


async def test_results_wait_for_an_answer_accepted_before_the_deadline(
    committed, monkeypatch
) -> None:
    # Regression (task 018): the results were kept for good without the answer still committing.
    engine, data = committed
    world, poll = data["world"], data["poll"]
    async with AsyncSession(engine) as resident_session, AsyncSession(engine) as board_session:
        resident_service, owner = await service_for(resident_session, world.owner_14.id)
        board_service, chairman = await service_for(board_session, world.chairman.id)
        await resident_service.answer(owner, poll.id, bags(poll, "1"))
        pass_the_deadline(monkeypatch)
        waiting = asyncio.create_task(board_service.get_results(chairman, poll.id))
        await asyncio.sleep(BLOCKED)
        assert not waiting.done(), "the results wait for the answer"
        await resident_session.commit()
        assert (await waiting).participation.answered == 1
        await board_session.commit()


async def test_results_read_during_an_extension_are_not_kept(committed, monkeypatch) -> None:
    # Regression (task 018): the totals of a poll that is open again were kept as the final ones.
    engine, data = committed
    world, poll = data["world"], data["poll"]
    async with AsyncSession(engine) as extending, AsyncSession(engine) as reading:
        extending_service, chairman = await service_for(extending, world.chairman.id)
        reading_service, reader = await service_for(reading, world.chairman.id)
        later = DeadlineUpdate(closes_at=datetime.now(UTC) + timedelta(days=5))
        await extending_service.extend_poll(chairman, poll.id, later)
        pass_the_deadline(monkeypatch)
        waiting = asyncio.create_task(reading_service.get_results(reader, poll.id))
        await asyncio.sleep(BLOCKED)
        assert not waiting.done(), "the results wait for the extension"
        await extending.commit()
        await waiting
        await reading.commit()
    async with AsyncSession(engine) as check:
        assert await check.scalar(select(func.count()).select_from(PollResult)) == 0
