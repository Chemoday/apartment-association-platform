"""Translation of user content through the API (docs/API.md section 15, epic E15).

A fake provider stands in for the AI: it marks every value with the target language, so a test
sees what was sent and what came back. No test reaches the network.
"""

from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.security import DEMO_USER_HEADER
from src.modules.ai.models import AiUsageMonth
from src.modules.communication.models import Post
from src.modules.property.models import Building, User
from src.modules.property.schemas import BuildingRole
from src.modules.translation.janitor import expire_tick
from src.modules.translation.models import TranslationCacheRow
from src.modules.translation.schemas import EntityType
from src.modules.translation.sources import SOURCES
from src.plugins.registry import AiProvider, AiUsage, TranslationResult
from tests.factories import create_user
from tests.issues.conftest import IssueWorld

API = "/api/v1/translations"
COMM = "/api/v1/communication"
SETTINGS = "/api/v1/settings"


def as_user(user: User) -> dict[str, str]:
    return {DEMO_USER_HEADER: str(user.id)}


class FakeTranslation:
    prompt_version = "test1"

    def __init__(self) -> None:
        self.calls: list[tuple[dict[str, str], str]] = []
        self.answer: Callable[[str, str], str] = lambda value, target: f"[{target}] {value}"
        self.source = "et"

    async def translate(self, fields: Mapping[str, str], target_locale: str) -> TranslationResult:
        self.calls.append((dict(fields), target_locale))
        return TranslationResult(
            fields={key: self.answer(value, target_locale) for key, value in fields.items()},
            source_locale=self.source,
            usage=AiUsage(
                units=sum(map(len, fields.values())),
                tokens_in=10,
                tokens_out=10,
                model="fake",
                prompt_version=self.prompt_version,
            ),
        )


@pytest.fixture
def fake(db_app: FastAPI) -> FakeTranslation:
    translation = FakeTranslation()
    db_app.state.plugin_registry.register_ai_provider(
        AiProvider(name="fake", translation=translation)
    )
    return translation


async def turn_on(client: AsyncClient, world: IssueWorld, on: bool = True) -> None:
    response = await client.put(
        SETTINGS,
        json={"values": {"translation.enabled": on}},
        headers=as_user(world.chairman),
    )
    assert response.status_code == 200, response.text


async def post(client: AsyncClient, author: User, **overrides: Any) -> dict:
    payload = {
        "post_type": "FORUM_TOPIC",
        "title": "Vesi on kinni",
        "body": "Esmaspäeval kell 10:00 on vesi kinni. Kirjuta juhatus@kyhistu.ee",
        **overrides,
    }
    response = await client.post(f"{COMM}/posts", json=payload, headers=as_user(author))
    assert response.status_code == 201, response.text
    return response.json()


async def translate(
    client: AsyncClient, user: User, entity_type: str, entity_id: str, target: str = "ru"
):
    return await client.post(
        API,
        json={"entity_type": entity_type, "entity_id": entity_id, "target_locale": target},
        headers=as_user(user),
    )


def test_every_entity_type_has_a_source() -> None:
    assert set(SOURCES) == set(EntityType)


# --- Availability ------------------------------------------------------------------------------


async def test_available_only_with_a_provider_and_the_chairmans_setting(
    api_client: AsyncClient, world: IssueWorld, db_app: FastAPI
) -> None:
    async def available() -> bool:
        response = await api_client.get(API, headers=as_user(world.owner_14))
        assert response.status_code == 200
        return response.json()["available"]

    assert not await available()  # no provider
    db_app.state.plugin_registry.register_ai_provider(
        AiProvider(name="fake", translation=FakeTranslation())
    )
    assert not await available()  # the building has it off
    await turn_on(api_client, world)
    assert await available()
    response = await api_client.get(API, headers=as_user(world.owner_14))
    assert response.json() == {"available": True, "max_chars": 12000}


async def test_off_in_the_building_is_403(
    api_client: AsyncClient, world: IssueWorld, fake: FakeTranslation
) -> None:
    topic = await post(api_client, world.tenant_2)

    response = await translate(api_client, world.owner_14, "POST", topic["id"])

    assert response.status_code == 403
    assert response.json()["error_code"] == "TRANSLATION_DISABLED"
    assert fake.calls == []


# --- Posts and comments ------------------------------------------------------------------------


async def test_a_post_is_translated_once_and_shared_by_every_reader(
    api_client: AsyncClient,
    world: IssueWorld,
    fake: FakeTranslation,
    db_session: AsyncSession,
) -> None:
    await turn_on(api_client, world)
    topic = await post(api_client, world.tenant_2)

    first = await translate(api_client, world.owner_14, "POST", topic["id"])
    second = await translate(api_client, world.family_14, "POST", topic["id"])

    assert first.status_code == 200, first.text
    view = first.json()
    assert view["source_locale"] == "et" and view["same_language"] is False
    assert view["fields"]["title"] == "[ru] Vesi on kinni"
    # The e-mail never reached the provider and came back unchanged.
    ((sent, target),) = fake.calls
    assert target == "ru"
    assert "juhatus@kyhistu.ee" not in sent["body"]
    assert view["fields"]["body"].endswith("juhatus@kyhistu.ee")
    assert view["fields"]["description"] is None and view["fields"]["questions"] is None
    assert second.json() == view
    month = await db_session.scalar(select(AiUsageMonth.calls))
    assert month == 1  # the second reader cost nothing


async def test_own_content_is_never_translated(
    api_client: AsyncClient, world: IssueWorld, fake: FakeTranslation
) -> None:
    await turn_on(api_client, world)
    topic = await post(api_client, world.owner_14)

    response = await translate(api_client, world.owner_14, "POST", topic["id"])

    assert response.status_code == 403
    assert response.json()["error_code"] == "OWN_CONTENT"
    assert fake.calls == []


async def test_what_the_caller_may_not_read_is_not_found(
    api_client: AsyncClient,
    world: IssueWorld,
    fake: FakeTranslation,
    db_session: AsyncSession,
) -> None:
    await turn_on(api_client, world)
    board_topic = await post(api_client, world.chairman, post_type="BOARD_TOPIC")
    thread = await post(
        api_client,
        world.tenant_2,
        post_type="APARTMENT_THREAD",
        target_scope="APARTMENT_LIST",
        target_apartment_ids=[str(world.apt_2.id)],
    )

    for entity_id in (board_topic["id"], thread["id"], "00000000-0000-0000-0000-000000000000"):
        response = await translate(api_client, world.owner_14, "POST", entity_id)
        assert response.status_code == 404, entity_id
        assert response.json()["error_code"] == "SOURCE_NOT_FOUND"
    other_building = await db_session.get(Building, world.other_resident.building_id)
    other_chairman = await create_user(
        db_session, other_building, "Kalle Kask", role=BuildingRole.CHAIRMAN
    )
    await db_session.commit()
    on_there = await api_client.put(
        SETTINGS,
        json={"values": {"translation.enabled": True}},
        headers=as_user(other_chairman),
    )
    assert on_there.status_code == 200
    topic = await post(api_client, world.tenant_2)
    for entity_id in (board_topic["id"], topic["id"]):  # another building, translation on there
        other = await translate(api_client, world.other_resident, "POST", entity_id)
        assert other.status_code == 404
        assert other.json()["error_code"] == "SOURCE_NOT_FOUND"
    assert fake.calls == []
    # The board reads its own room: another board member translates it.
    assert (
        await translate(api_client, world.board_15, "POST", board_topic["id"])
    ).status_code == 200


async def test_a_hidden_comment_has_no_text_except_for_the_board(
    api_client: AsyncClient, world: IssueWorld, fake: FakeTranslation
) -> None:
    await turn_on(api_client, world)
    topic = await post(api_client, world.tenant_2)
    response = await api_client.post(
        f"{COMM}/posts/{topic['id']}/comments",
        json={"body": "Kas ka kuumvesi on kinni?"},
        headers=as_user(world.tenant_2),
    )
    comment = response.json()
    hidden = await api_client.post(
        f"{COMM}/posts/{topic['id']}/comments/{comment['id']}/hide",
        json={"reason": "Off topic"},
        headers=as_user(world.chairman),
    )
    assert hidden.status_code == 200, hidden.text

    resident = await translate(api_client, world.owner_14, "COMMENT", comment["id"])
    board = await translate(api_client, world.board_15, "COMMENT", comment["id"])

    assert resident.status_code == 422
    assert resident.json()["error_code"] == "NOTHING_TO_TRANSLATE"
    assert board.status_code == 200
    assert board.json()["fields"]["body"] == "[ru] Kas ka kuumvesi on kinni?"


async def test_an_edit_makes_a_new_version_and_drops_the_old_one(
    api_client: AsyncClient,
    world: IssueWorld,
    fake: FakeTranslation,
    db_session: AsyncSession,
) -> None:
    await turn_on(api_client, world)
    topic = await post(api_client, world.tenant_2)
    before = (await translate(api_client, world.owner_14, "POST", topic["id"])).json()
    edited = await api_client.patch(
        f"{COMM}/posts/{topic['id']}",
        json={"body": "Teisipäeval on vesi kinni."},
        headers=as_user(world.tenant_2),
    )
    assert edited.status_code == 200, edited.text

    after = (await translate(api_client, world.owner_14, "POST", topic["id"])).json()

    assert after["content_version"] != before["content_version"]
    assert after["fields"]["body"] == "[ru] Teisipäeval on vesi kinni."
    assert len(fake.calls) == 2
    rows = await db_session.scalar(select(func.count()).select_from(TranslationCacheRow))
    assert rows == 1


async def test_a_clearly_russian_text_needs_no_call(
    api_client: AsyncClient, world: IssueWorld, fake: FakeTranslation
) -> None:
    await turn_on(api_client, world)
    topic = await post(
        api_client,
        world.tenant_2,
        title="\u0412\u043e\u0434\u0430",
        body=(
            "\u0412 \u043f\u043e\u043d\u0435\u0434\u0435\u043b\u044c\u043d\u0438"
            "\u043a \u0432\u043e\u0434\u044b \u043d\u0435 \u0431\u0443\u0434\u0435\u0442."
        ),
    )

    response = await translate(api_client, world.owner_14, "POST", topic["id"], "ru")

    assert response.json()["same_language"] is True
    assert response.json()["fields"]["title"] == "\u0412\u043e\u0434\u0430"
    assert fake.calls == []


async def test_the_model_finding_the_target_language_returns_the_original(
    api_client: AsyncClient, world: IssueWorld, fake: FakeTranslation
) -> None:
    await turn_on(api_client, world)
    fake.source = "et"
    topic = await post(api_client, world.tenant_2)

    response = await translate(api_client, world.owner_14, "POST", topic["id"], "et")

    assert response.json()["same_language"] is True
    assert response.json()["fields"]["title"] == "Vesi on kinni"


# --- The checks of an answer -------------------------------------------------------------------


@pytest.mark.parametrize(
    "answer",
    [
        lambda value, target: value.replace("10", "11"),  # a number changed
        lambda value, target: value.replace("⟦1⟧", "https://evil.example"),  # link
        lambda value, target: f"{value} https://evil.example/pay",  # a link added
        lambda value, target: f"{value} pay@evil.example",  # an e-mail added
        lambda value, target: "",  # emptied
        lambda value, target: value * 5,  # far too long
    ],
)
async def test_an_answer_that_fails_the_checks_is_a_503_and_not_cached(
    api_client: AsyncClient,
    world: IssueWorld,
    fake: FakeTranslation,
    db_session: AsyncSession,
    answer,
) -> None:
    await turn_on(api_client, world)
    fake.answer = answer
    topic = await post(api_client, world.tenant_2)

    response = await translate(api_client, world.owner_14, "POST", topic["id"])

    assert response.status_code == 503
    assert response.json()["error_code"] == "AI_UNAVAILABLE"
    assert await db_session.scalar(select(func.count()).select_from(TranslationCacheRow)) == 0
    assert await db_session.scalar(select(AiUsageMonth.calls)) == 1  # it still counted


# --- Limits ------------------------------------------------------------------------------------


async def test_the_hourly_limit_of_a_user(
    api_client: AsyncClient,
    world: IssueWorld,
    fake: FakeTranslation,
    db_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(db_app.state.settings, "AI_TRANSLATION_USER_CALLS_PER_HOUR", 1)
    await turn_on(api_client, world)
    first, second = await post(api_client, world.tenant_2), await post(api_client, world.tenant_2)

    assert (await translate(api_client, world.owner_14, "POST", first["id"])).status_code == 200
    refused = await translate(api_client, world.owner_14, "POST", second["id"])

    assert refused.status_code == 429
    assert refused.json()["capability"] == "TRANSLATION"
    assert refused.json()["reason"] == "USER_HOURLY"
    assert "Retry-After" in refused.headers
    # The cache still answers: a translated text costs nothing.
    assert (await translate(api_client, world.owner_14, "POST", first["id"])).status_code == 200


async def test_short_and_long_texts(
    api_client: AsyncClient,
    world: IssueWorld,
    fake: FakeTranslation,
    db_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await turn_on(api_client, world)
    numbers_only = await post(api_client, world.tenant_2, title="12", body="10:00 - 12:00 !!")
    monkeypatch.setattr(db_app.state.settings, "AI_TRANSLATION_MAX_CHARS", 100)
    long = await post(api_client, world.tenant_2, body="Pikk tekst. " * 20)

    short = await translate(api_client, world.owner_14, "POST", numbers_only["id"])
    too_long = await translate(api_client, world.owner_14, "POST", long["id"])

    assert short.json()["error_code"] == "NOTHING_TO_TRANSLATE"
    assert too_long.status_code == 422 and too_long.json()["error_code"] == "TEXT_TOO_LONG"
    assert fake.calls == []


async def test_an_unknown_target_or_entity_type_is_a_validation_error(
    api_client: AsyncClient, world: IssueWorld, fake: FakeTranslation
) -> None:
    topic = await post(api_client, world.tenant_2)
    for body in (
        {"entity_type": "POST", "entity_id": topic["id"], "target_locale": "fi"},
        {"entity_type": "CHAT", "entity_id": topic["id"], "target_locale": "ru"},
        {"entity_type": "POST", "entity_id": topic["id"], "target_locale": "ru", "text": "x"},
    ):
        response = await api_client.post(API, json=body, headers=as_user(world.owner_14))
        assert response.status_code == 422, body


# --- Issues and polls --------------------------------------------------------------------------


async def test_an_issue_report(
    api_client: AsyncClient, world: IssueWorld, fake: FakeTranslation
) -> None:
    await turn_on(api_client, world)
    reported = await api_client.post(
        "/api/v1/issues",
        json={
            "category": "LIGHTING",
            "entrance": 2,
            "place": "3rd floor landing",
            "title": "Trepil pole valgust",
            "description": "Kustus eile õhtul.",
        },
        headers=as_user(world.owner_14),
    )
    issue = reported.json()

    response = await translate(api_client, world.tenant_2, "ISSUE", issue["id"], "en")
    own = await translate(api_client, world.owner_14, "ISSUE", issue["id"], "en")
    outsider = await translate(api_client, world.other_resident, "ISSUE", issue["id"], "en")

    assert response.status_code == 200, response.text
    assert response.json()["fields"]["title"] == "[en] Trepil pole valgust"
    assert response.json()["fields"]["description"] == "[en] Kustus eile õhtul."
    assert own.json()["error_code"] == "OWN_CONTENT"
    assert outsider.status_code in (403, 404)


async def test_a_poll_with_its_questions_and_options(
    api_client: AsyncClient, world: IssueWorld, fake: FakeTranslation
) -> None:
    await turn_on(api_client, world)
    created = await api_client.post(
        "/api/v1/governance/polls",
        json={
            "title": "Kevadine koristus",
            "description": "",
            "eligibility": "RESIDENTS",
            "unit": "APARTMENT",
            "closes_at": (datetime.now(UTC) + timedelta(days=7)).isoformat(),
            "questions": [
                {
                    "text": "Milline laupäev sobib?",
                    "answer_mode": "SINGLE_CHOICE",
                    "value_type": "TEXT",
                    "options": ["Esimene", "Teine"],
                }
            ],
        },
        headers=as_user(world.chairman),
    )
    assert created.status_code == 201, created.text
    poll = created.json()

    draft = await translate(api_client, world.owner_14, "POLL", poll["id"])
    opened = await api_client.post(
        f"/api/v1/governance/polls/{poll['id']}/open", headers=as_user(world.chairman)
    )
    assert opened.status_code == 200, opened.text
    response = await translate(api_client, world.owner_14, "POLL", poll["id"])

    assert draft.status_code == 404  # a draft is the board's
    assert response.status_code == 200, response.text
    fields = response.json()["fields"]
    assert fields["title"] == "[ru] Kevadine koristus"
    assert fields["description"] == ""  # empty: not sent
    (question,) = fields["questions"]
    assert question["question_id"] == poll["questions"][0]["id"]
    assert question["text"] == "[ru] Milline laupäev sobib?"
    assert [o["value"] for o in question["options"]] == ["[ru] Esimene", "[ru] Teine"]
    assert [o["option_id"] for o in question["options"]] == [
        o["id"] for o in poll["questions"][0]["options"]
    ]
    ((sent, _),) = fake.calls
    assert "description" not in sent


# --- Privacy and the janitor -------------------------------------------------------------------


async def test_no_text_in_the_logs(
    api_client: AsyncClient, world: IssueWorld, fake: FakeTranslation, log_capture
) -> None:
    await turn_on(api_client, world)
    topic = await post(api_client, world.tenant_2)

    await translate(api_client, world.owner_14, "POST", topic["id"])

    assert any(record.get("event") == "ai_call" for record in log_capture.records)
    for secret in ("Vesi on kinni", "juhatus@kyhistu.ee", "Esmasp"):
        assert secret not in log_capture.raw


async def test_the_janitor_expires_old_rows(
    api_client: AsyncClient,
    world: IssueWorld,
    fake: FakeTranslation,
    db_app: FastAPI,
    db_session: AsyncSession,
) -> None:
    await turn_on(api_client, world)
    topic = await post(api_client, world.tenant_2)
    await translate(api_client, world.owner_14, "POST", topic["id"])
    await db_session.execute(
        update(TranslationCacheRow).values(created_at=datetime.now(UTC) - timedelta(days=31))
    )

    deleted = await expire_tick(db_app.state.translation_session_factory, keep_days=30)

    assert deleted == 1
    assert await db_session.scalar(select(func.count()).select_from(TranslationCacheRow)) == 0


async def test_a_soft_deleted_topic_is_no_longer_translated(
    api_client: AsyncClient,
    world: IssueWorld,
    fake: FakeTranslation,
    db_session: AsyncSession,
) -> None:
    await turn_on(api_client, world)
    topic = await post(api_client, world.tenant_2)
    await translate(api_client, world.owner_14, "POST", topic["id"])
    await db_session.execute(
        update(Post)
        .where(Post.id == topic["id"])
        .values(deleted_at=datetime.now(UTC), deleted_by_user_id=world.chairman.id)
    )

    response = await translate(api_client, world.owner_14, "POST", topic["id"])

    assert response.status_code == 404  # the cache never answers without the source
