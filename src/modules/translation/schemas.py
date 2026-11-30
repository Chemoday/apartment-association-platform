"""Public DTOs of the translation (docs/API.md section 15)."""

import uuid
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict

Locale = Literal["en", "et", "ru"]


class EntityType(StrEnum):
    POST = "POST"
    COMMENT = "COMMENT"
    ISSUE = "ISSUE"
    POLL = "POLL"


class TranslationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    entity_type: EntityType
    entity_id: uuid.UUID
    target_locale: Locale


class OptionTranslation(BaseModel):
    option_id: uuid.UUID
    value: str


class QuestionTranslation(BaseModel):
    question_id: uuid.UUID
    text: str
    options: list[OptionTranslation]


class TranslatedFields(BaseModel):
    """The fields of the entity type; the others are null."""

    title: str | None = None
    body: str | None = None
    description: str | None = None
    questions: list[QuestionTranslation] | None = None


class TranslationView(BaseModel):
    entity_type: EntityType
    entity_id: uuid.UUID
    target_locale: Locale
    source_locale: Literal["en", "et", "ru", "other"]
    same_language: bool
    content_version: str
    fields: TranslatedFields


class TranslationState(BaseModel):
    available: bool
    max_chars: int
