"""The translation of user content (docs/API.md section 15; docs/ARCHITECTURE.md 18).

The text always comes from the owning module (sources.py), never from the request. The order of
a request: the switches, the source, own content, the length rules, the version, the clear case
of the same language, the cache (with the single flight), masking, AiGate, the checks of the
answer, unmasking, storing. Neither the source nor the translation goes into a log line, a span
or an error.
"""

import uuid
from typing import Any

from fastapi import Request
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.config import Settings
from src.core.database import DbSession
from src.core.exceptions import DomainError, not_found
from src.core.text_masking import mask, unmask
from src.modules.ai.schemas import AiLimits
from src.modules.ai.service import AiGate, ai_unavailable, get_ai_gate, is_ai_unavailable
from src.modules.building_settings.service import BuildingSettings
from src.modules.property.schemas import CurrentUserDTO
from src.modules.translation.flight import Flights
from src.modules.translation.models import TranslationCacheRow
from src.modules.translation.policies import (
    answer_problem,
    clearly_in,
    content_version,
    nothing_to_translate,
    shape,
    source_locale,
    total_length,
    translatable,
)
from src.modules.translation.schemas import (
    TranslationRequest,
    TranslationState,
    TranslationView,
)
from src.modules.translation.settings import TRANSLATION_ENABLED
from src.modules.translation.sources import SOURCES
from src.plugins.registry import Capability, PluginRegistry, TextTranslation

__all__ = ["TranslationService", "get_translation_service"]


def _disabled() -> DomainError:
    return DomainError(
        status_code=403,
        error_code="TRANSLATION_DISABLED",
        message="Translation is not available in this building.",
    )


def _own_content() -> DomainError:
    return DomainError(
        status_code=403, error_code="OWN_CONTENT", message="Your own texts are not translated."
    )


def _nothing() -> DomainError:
    return DomainError(
        status_code=422,
        error_code="NOTHING_TO_TRANSLATE",
        message="There is no text to translate here.",
    )


def _too_long(limit: int) -> DomainError:
    return DomainError(
        status_code=422,
        error_code="TEXT_TOO_LONG",
        message=f"Texts longer than {limit} characters are not translated.",
    )


class TranslationService:
    def __init__(
        self,
        session: AsyncSession,
        gate: AiGate,
        plugins: PluginRegistry,
        settings: Settings,
        flights: Flights,
    ) -> None:
        self.session = session
        self.gate = gate
        self.plugins = plugins
        self.settings = settings
        self.flights = flights
        self.building_settings = BuildingSettings(session)

    async def state(self, user: CurrentUserDTO) -> TranslationState:
        return TranslationState(
            available=await self._translator(user) is not None,
            max_chars=self.settings.AI_TRANSLATION_MAX_CHARS,
        )

    async def translate(self, user: CurrentUserDTO, request: TranslationRequest) -> TranslationView:
        translator = await self._translator(user)
        if translator is None:
            raise _disabled()
        source = await SOURCES[request.entity_type](self.session, user, request.entity_id)
        if source is None:
            raise not_found("SOURCE_NOT_FOUND", "No such text, or it is not visible to you.")
        if source.is_own:
            raise _own_content()
        fields = translatable(source.fields)
        if nothing_to_translate(fields):
            raise _nothing()
        if total_length(fields) > self.settings.AI_TRANSLATION_MAX_CHARS:
            raise _too_long(self.settings.AI_TRANSLATION_MAX_CHARS)
        version = content_version(source.fields)

        def view(found_locale: str, translated: dict[str, str]) -> TranslationView:
            return TranslationView(
                entity_type=request.entity_type,
                entity_id=request.entity_id,
                target_locale=request.target_locale,
                source_locale=found_locale,  # type: ignore[arg-type]
                same_language=found_locale == request.target_locale,
                content_version=version,
                fields=shape({**source.fields, **translated}),
            )

        if clearly_in(request.target_locale, fields):
            return view(request.target_locale, {})
        key = (
            request.entity_type.value,
            request.entity_id,
            request.target_locale,
            version,
            translator.prompt_version,
        )
        # A follower waits for the leader and reads its row. It ends its read transaction first:
        # waiting must not hold a database connection for the whole call of the provider.
        while True:
            cached = await self._cached(key)
            if cached is not None:
                return view(cached.source_locale, cached.fields)
            if not self.flights.running(key):
                break
            await self.session.rollback()  # only reads so far
            flight = await self.flights.follow(key)
            if flight is not None and flight.unavailable:
                raise ai_unavailable()
        with self.flights.lead(key) as flight:
            cached = await self._cached(key)  # a leader may have finished just before
            if cached is not None:
                return view(cached.source_locale, cached.fields)
            try:
                found, translated = await self._ask(user, translator, fields, request)
            except DomainError as failure:
                flight.unavailable = is_ai_unavailable(failure)
                raise
            await self._store(key, found, translated)
        return view(found, translated)

    async def _translator(self, user: CurrentUserDTO) -> TextTranslation | None:
        """The provider's translation when the server and the building have it on."""
        translator = self.plugins.text_translation()
        if translator is None or not self.gate.available(Capability.TRANSLATION):
            return None
        if not await self.building_settings.get(user.building_id, TRANSLATION_ENABLED):
            return None
        return translator

    async def _cached(self, key: tuple[Any, ...]) -> TranslationCacheRow | None:
        entity_type, entity_id, target, version, prompt_version = key
        return await self.session.scalar(
            select(TranslationCacheRow).where(
                TranslationCacheRow.entity_type == entity_type,
                TranslationCacheRow.entity_id == entity_id,
                TranslationCacheRow.target_locale == target,
                TranslationCacheRow.content_sha256 == version,
                TranslationCacheRow.prompt_version == prompt_version,
            )
        )

    async def _ask(
        self,
        user: CurrentUserDTO,
        translator: TextTranslation,
        fields: dict[str, str],
        request: TranslationRequest,
    ) -> tuple[str, dict[str, str]]:
        """Charge, call, check; the translated fields unmasked (empty when the model found the
        text already in the target language)."""
        masked = mask(fields)
        result = await self.gate.run(
            user.id,
            Capability.TRANSLATION,
            total_length(masked.fields),
            self._limits(),
            lambda: translator.translate(masked.fields, request.target_locale),
        )
        found = source_locale(result.source_locale)
        if found == request.target_locale:
            return found, {}
        problem = answer_problem(masked.fields, result.fields)
        if problem is not None:
            raise self.gate.failed_check(Capability.TRANSLATION, result.usage, problem)
        return found, {key: unmask(value, masked.originals) for key, value in result.fields.items()}

    async def _store(
        self, key: tuple[Any, ...], source_locale: str, translated: dict[str, str]
    ) -> None:
        """Store the row, drop the entity's rows of older versions and commit, so followers find
        it when the flight ends."""
        entity_type, entity_id, target, version, prompt_version = key
        await self.session.execute(
            delete(TranslationCacheRow).where(
                TranslationCacheRow.entity_type == entity_type,
                TranslationCacheRow.entity_id == entity_id,
                TranslationCacheRow.content_sha256 != version,
            )
        )
        await self.session.execute(
            pg_insert(TranslationCacheRow)
            .values(
                id=uuid.uuid4(),
                entity_type=entity_type,
                entity_id=entity_id,
                target_locale=target,
                content_sha256=version,
                prompt_version=prompt_version,
                source_locale=source_locale,
                fields=translated,
            )
            .on_conflict_do_nothing(constraint="uq_trans_cache_key")
        )
        await self.session.commit()

    def _limits(self) -> AiLimits:
        return AiLimits(
            calls_per_user_hour=self.settings.AI_TRANSLATION_USER_CALLS_PER_HOUR,
            units_per_user_day=self.settings.AI_TRANSLATION_USER_CHARS_PER_DAY,
            units_per_month=self.settings.AI_TRANSLATION_CHARS_PER_MONTH or None,
        )


def get_translation_service(request: Request, session: DbSession) -> TranslationService:
    state = request.app.state
    return TranslationService(
        session,
        get_ai_gate(request, session),
        state.plugin_registry,
        state.settings,
        state.translation_flights,
    )
