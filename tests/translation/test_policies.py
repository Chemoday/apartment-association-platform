"""Pure rules of the translation (docs/ARCHITECTURE.md 18) and its single flight."""

import asyncio
import uuid

import pytest

from src.modules.translation.flight import Flights
from src.modules.translation.policies import (
    answer_problem,
    clearly_in,
    content_version,
    nothing_to_translate,
    shape,
    translatable,
)

P = "⟦1⟧"


def test_the_version_follows_every_field_and_its_order() -> None:
    base = content_version({"title": "A", "body": "B"})
    assert base == content_version({"title": "A", "body": "B"})
    assert base != content_version({"title": "A", "body": "B."})
    assert base != content_version({"body": "B", "title": "A"})
    assert base != content_version({"title": "A", "body": "B", "description": ""})
    assert len(base) == 64


def test_only_non_empty_fields_are_sent() -> None:
    assert translatable({"title": "A", "description": "  ", "body": "B"}) == {
        "title": "A",
        "body": "B",
    }


@pytest.mark.parametrize(
    ("fields", "nothing"),
    [({"body": "ok"}, True), ({"body": "12:00 - 14:00"}, True), ({"body": "Tere!"}, False)],
)
def test_nothing_to_translate(fields: dict, nothing: bool) -> None:
    assert nothing_to_translate(fields) is nothing


def test_clearly_russian_only() -> None:
    russian = {"body": "\u0412\u043e\u0434\u0430 \u0431\u0443\u0434\u0435\u0442 \u0432 10:00"}
    assert clearly_in("ru", russian)
    assert not clearly_in("et", russian)
    assert not clearly_in("ru", {"body": "Vesi"})
    assert not clearly_in("ru", {"body": "\u0412\u043e\u0434\u0430 and some English words"})


@pytest.mark.parametrize(
    ("answer", "problem"),
    [
        ({"body": f"Vesi kell 10 {P}"}, None),
        ({"other": f"Vesi kell 10 {P}"}, "KEYS"),
        ({"body": "  "}, "EMPTY"),
        ({"body": "Vesi kell 10 https://evil.example"}, "PLACEHOLDERS"),
        ({"body": f"Vesi kell 10 {P} {P}"}, "PLACEHOLDERS"),
        ({"body": f"Vesi kell 11 {P}"}, "NUMBERS"),
        ({"body": f"Vesi kell 10 {P} https://evil.example/pay"}, "CONTACTS"),
        ({"body": f"Vesi kell 10 {P} pay@evil.example"}, "CONTACTS"),
        ({"body": f"Vesi kell 10 {P}" + " text" * 30}, "LENGTH"),
    ],
)
def test_the_checks_of_an_answer(answer: dict, problem: str | None) -> None:
    assert answer_problem({"body": f"Water at 10 {P}"}, answer) == problem


def test_a_short_field_may_change_its_length() -> None:
    sent = {"title": "OK", "body": "The meeting is at 10 in the yard of the house."}
    answer = {
        "title": "\u0425\u043e\u0440\u043e\u0448\u043e",
        "body": "Koosolek on kell 10 maja hoovis.",
    }
    assert answer_problem(sent, answer) is None


def test_the_shape_of_a_poll() -> None:
    q, o1, o2 = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    fields = shape(
        {
            "title": "T",
            "description": "",
            f"question:{q}": "Q",
            f"option:{o1}": "A",
            f"option:{o2}": "B",
        }
    )
    assert fields.title == "T" and fields.description == "" and fields.body is None
    (question,) = fields.questions
    assert question.question_id == q and question.text == "Q"
    assert [(o.option_id, o.value) for o in question.options] == [(o1, "A"), (o2, "B")]


async def test_followers_wait_for_the_leader() -> None:
    flights = Flights()
    order: list[str] = []
    leading, finish = asyncio.Event(), asyncio.Event()

    async def leader() -> None:
        assert await flights.follow("k") is None
        with flights.lead("k") as flight:
            leading.set()
            await finish.wait()
            flight.unavailable = True
            order.append("led")

    async def follower() -> None:
        await leading.wait()
        assert flights.running("k")
        waiting = asyncio.create_task(flights.follow("k"))
        await asyncio.sleep(0)
        finish.set()
        flight = await waiting
        assert flight is not None and flight.unavailable  # the leader's outcome
        order.append("followed")

    await asyncio.gather(leader(), follower())

    assert order == ["led", "followed"]
    assert await flights.follow("k") is None and not flights.running("k")


async def test_a_failed_leader_releases_the_key() -> None:
    flights = Flights()
    with pytest.raises(ValueError), flights.lead("k"):
        raise ValueError
    with flights.lead("k"):
        pass


# "Fine, all clear" in Russian (texts below MIN_CHARS letters are never sent at all).
RU_CLEAR = (
    "\u0425\u043e\u0440\u043e\u0448\u043e, "
    "\u0432\u0441\u0451 \u043f\u043e\u043d\u044f\u0442\u043d\u043e"
)


@pytest.mark.parametrize(
    ("sent", "answer"),
    [
        ({"title": "Selge"}, {"title": RU_CLEAR}),
        ({"body": "Aitäh!"}, {"body": "Thank you very much!"}),
    ],
)
def test_a_short_text_may_grow_by_a_few_characters(sent: dict, answer: dict) -> None:
    """The whole text's ratio refused short texts that grew a little (audit L-2)."""
    assert answer_problem(sent, answer) is None
