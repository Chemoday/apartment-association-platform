"""Thin HTTP layer of the translation (docs/API.md section 15)."""

from typing import Annotated

from fastapi import APIRouter, Depends

from src.core.exceptions import AUTH_ERRORS, error_responses
from src.core.security import get_current_user
from src.modules.property.schemas import CurrentUserDTO
from src.modules.translation.schemas import TranslationRequest, TranslationState, TranslationView
from src.modules.translation.service import TranslationService, get_translation_service

router = APIRouter(
    prefix="/api/v1/translations",
    tags=["translation"],
    responses=error_responses({401: AUTH_ERRORS, 500: ["INTERNAL_SERVER_ERROR"]}),
)

Service = Annotated[TranslationService, Depends(get_translation_service)]
Caller = Annotated[CurrentUserDTO, Depends(get_current_user)]


@router.get("", response_model=TranslationState)
async def translation_state(user: Caller, service: Service) -> TranslationState:
    """Whether the translation is available to the caller (server and building)."""
    return await service.state(user)


@router.post(
    "",
    response_model=TranslationView,
    responses=error_responses(
        {
            403: ["OWN_CONTENT", "TRANSLATION_DISABLED"],
            404: ["SOURCE_NOT_FOUND"],
            422: ["VALIDATION_ERROR", "NOTHING_TO_TRANSLATE", "TEXT_TOO_LONG"],
            429: ["RATE_LIMITED"],
            503: ["AI_UNAVAILABLE"],
        }
    ),
)
async def translate(body: TranslationRequest, user: Caller, service: Service) -> TranslationView:
    """Translate a post, a comment, an issue report or a poll the caller may read into
    `target_locale` (the language of the interface). Never the caller's own text."""
    return await service.translate(user, body)
