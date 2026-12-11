"""Pure rules of the translation (docs/ARCHITECTURE.md 18): what can be translated, the version
of a text, the clear case of "already in that language", the checks of an answer and the shape
of the API's fields. No I/O; the texts are resident content, so nothing here logs.
"""

import hashlib
import json
import uuid
from collections.abc import Mapping
from typing import get_args

from src.core.text_masking import has_contact, has_letter, numbers, placeholders
from src.modules.translation.schemas import (
    Locale,
    OptionTranslation,
    QuestionTranslation,
    TranslatedFields,
)

MIN_CHARS = 4
# Below this length a field may change its length a lot ("Yes" -> "Jah", "OK" -> a Russian
# word three times longer).
LENGTH_CHECK_FROM = 20
MIN_RATIO, MAX_RATIO = 0.3, 3.0
# "Already Russian" without asking the provider: at least this share of the letters Cyrillic.
CLEARLY_CYRILLIC = 0.9


SOURCE_LOCALES = frozenset(get_args(Locale))


def source_locale(found: str) -> str:
    """The language a provider reported, as the API names it: en, et, ru or other."""
    return found if found in SOURCE_LOCALES else "other"


def content_version(fields: Mapping[str, str]) -> str:
    """SHA-256 (hex) of the source fields with their keys and order: any edit changes it."""
    encoded = json.dumps(list(fields.items()), ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(encoded.encode()).hexdigest()


def translatable(fields: Mapping[str, str]) -> dict[str, str]:
    """The fields worth sending: the non-empty ones."""
    return {key: value for key, value in fields.items() if value.strip()}


def nothing_to_translate(fields: Mapping[str, str]) -> bool:
    text = "".join(fields.values())
    return len("".join(text.split())) < MIN_CHARS or not has_letter(text)


def total_length(fields: Mapping[str, str]) -> int:
    return sum(len(value) for value in fields.values())


def clearly_in(locale: str, fields: Mapping[str, str]) -> bool:
    """Whether the text is plainly in `locale` without asking a model; only for Russian, the one
    language of the three with its own script."""
    if locale != "ru":
        return False
    letters = [ch for value in fields.values() for ch in value if ch.isalpha()]
    if len(letters) < MIN_CHARS:
        return False
    cyrillic = sum("\u0400" <= ch <= "\u04ff" for ch in letters)
    return cyrillic / len(letters) >= CLEARLY_CYRILLIC


def answer_problem(sent: Mapping[str, str], answer: Mapping[str, str]) -> str | None:
    """Why an answer of the model cannot be shown, or None. `sent` is what the provider got
    (masked). A prompt in the text could make the model write something else; these checks
    catch the visible signs: a field lost or emptied, a placeholder (link, contact) changed, a
    link or contact added, a number changed, a length far from the source."""
    if set(answer) != set(sent):
        return "KEYS"
    for key, source in sent.items():
        translated = answer[key]
        if not translated.strip():
            return "EMPTY"
        if placeholders(translated) != placeholders(source):
            return "PLACEHOLDERS"
        if has_contact(translated):
            return "CONTACTS"
        if numbers(translated) != numbers(source):
            return "NUMBERS"
        if len(source) >= LENGTH_CHECK_FROM and not (
            MIN_RATIO <= len(translated) / len(source) <= MAX_RATIO
        ):
            return "LENGTH"
    source_total, answer_total = total_length(sent), total_length(answer)
    # A few characters more or less are no sign (a short text may double): only a difference of
    # LENGTH_CHECK_FROM characters or more is held to the ratio (audit L-2).
    if abs(answer_total - source_total) >= LENGTH_CHECK_FROM and not (
        MIN_RATIO <= answer_total / source_total <= MAX_RATIO
    ):
        return "LENGTH"
    return None


def shape(fields: Mapping[str, str]) -> TranslatedFields:
    """The API's fields from the flat keys of a source (each option follows its question)."""
    questions: list[QuestionTranslation] = []
    for key, value in fields.items():
        kind, _, ident = key.partition(":")
        if kind == "question":
            questions.append(
                QuestionTranslation(question_id=uuid.UUID(ident), text=value, options=[])
            )
        elif kind == "option":
            questions[-1].options.append(OptionTranslation(option_id=uuid.UUID(ident), value=value))
    return TranslatedFields(
        title=fields.get("title"),
        body=fields.get("body"),
        description=fields.get("description"),
        questions=questions or None,
    )
