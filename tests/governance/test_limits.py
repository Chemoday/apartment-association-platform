"""Limits of polls (task 018, security review DOS-08): a person changes a ballot a bounded number
of times a day, and the results of a closed poll are computed once."""

import pytest
from httpx import AsyncClient
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from src.modules.governance import service as governance_service
from src.modules.governance.models import Ballot, PollResult
from tests.governance.conftest import PollWorld
from tests.governance.test_api import API, answer, as_user, opened
from tests.governance.test_results import close


async def test_a_person_changes_a_ballot_a_bounded_number_of_times_a_day(
    api_client: AsyncClient, world: PollWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(governance_service, "BALLOT_CHANGES_PER_POLL_PER_DAY", 2)
    poll = await opened(api_client, world.chairman)
    for bags in ("1", "2", "3"):  # the first ballot, then two changes
        response = await answer(api_client, world.owner_14, poll, bags=bags)
        assert response.status_code == 200, response.text

    refused = await answer(api_client, world.owner_14, poll, bags="4")

    assert refused.status_code == 429
    assert (refused.json()["error_code"], refused.json()["reason"]) == (
        "RATE_LIMITED",
        "BALLOT_CHANGES",
    )
    assert refused.json()["retry_after_seconds"] > 0
    # The same answers again add no version, so they are never refused.
    same = await answer(api_client, world.owner_14, poll, bags="3")
    assert same.status_code == 200, same.text


async def test_the_results_of_a_closed_poll_are_computed_once(
    api_client: AsyncClient, world: PollWorld, db_session: AsyncSession
) -> None:
    poll = await opened(api_client, world.chairman)
    assert (await answer(api_client, world.owner_14, poll, bags="2")).status_code == 200
    await close(api_client, poll, world.chairman)

    first = await api_client.get(f"{API}/{poll['id']}/results", headers=as_user(world.chairman))
    assert first.status_code == 200, first.text
    # Proof that a later read is the stored result: the ballots are gone, the totals are not.
    await db_session.execute(delete(Ballot).where(Ballot.poll_id == poll["id"]))
    await db_session.commit()
    again = await api_client.get(f"{API}/{poll['id']}/results", headers=as_user(world.chairman))
    resident = await api_client.get(f"{API}/{poll['id']}/results", headers=as_user(world.owner_14))

    assert again.json() == first.json()
    assert resident.status_code == 200, resident.text
    assert resident.json()["participation"] == first.json()["participation"]
    stored = await db_session.scalar(select(func.count()).select_from(PollResult))
    assert stored == 1


async def test_results_stored_in_an_older_shape_are_computed_again(
    api_client: AsyncClient, world: PollWorld, db_session: AsyncSession
) -> None:
    poll = await opened(api_client, world.chairman)
    assert (await answer(api_client, world.owner_14, poll, bags="2")).status_code == 200
    await close(api_client, poll, world.chairman)
    url, chairman = f"{API}/{poll['id']}/results", as_user(world.chairman)
    first = await api_client.get(url, headers=chairman)
    await db_session.execute(update(PollResult).values(results={"board": {"old": 1}}))
    await db_session.commit()

    again = await api_client.get(url, headers=chairman)

    assert (again.status_code, again.json()) == (200, first.json())
    stored = await db_session.scalar(
        select(PollResult.results).execution_options(populate_existing=True)
    )
    assert set(stored) == {"board", "everyone"}


async def test_results_are_not_kept_while_read_only(
    api_client: AsyncClient,
    world: PollWorld,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    poll = await opened(api_client, world.chairman)
    await close(api_client, poll, world.chairman)
    monkeypatch.setattr(governance_service, "writes_paused", lambda: True)

    read = await api_client.get(f"{API}/{poll['id']}/results", headers=as_user(world.chairman))

    assert read.status_code == 200, read.text
    assert await db_session.scalar(select(func.count()).select_from(PollResult)) == 0
