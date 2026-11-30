"""Where the text of each entity type comes from (docs/ARCHITECTURE.md 18).

Each entry calls the owning module's public read method, which applies that module's own
visibility (the same as its GET) and returns None for what the caller may not read. The modules
of the content do not know the translation.
"""

import uuid
from collections.abc import Awaitable, Callable

from sqlalchemy.ext.asyncio import AsyncSession

from src.core.translatable import TranslatableText
from src.modules.communication.service import CommunicationService
from src.modules.governance.service import GovernanceService
from src.modules.issues.service import IssuesService
from src.modules.property.schemas import CurrentUserDTO
from src.modules.translation.schemas import EntityType

Source = Callable[[AsyncSession, CurrentUserDTO, uuid.UUID], Awaitable[TranslatableText | None]]


async def _post(
    session: AsyncSession, user: CurrentUserDTO, ident: uuid.UUID
) -> TranslatableText | None:
    return await CommunicationService(session).translatable_post(user, ident)


async def _comment(
    session: AsyncSession, user: CurrentUserDTO, ident: uuid.UUID
) -> TranslatableText | None:
    return await CommunicationService(session).translatable_comment(user, ident)


async def _issue(
    session: AsyncSession, user: CurrentUserDTO, ident: uuid.UUID
) -> TranslatableText | None:
    return await IssuesService(session).translatable_issue(user, ident)


async def _poll(
    session: AsyncSession, user: CurrentUserDTO, ident: uuid.UUID
) -> TranslatableText | None:
    return await GovernanceService(session).translatable_poll(user, ident)


SOURCES: dict[EntityType, Source] = {
    EntityType.POST: _post,
    EntityType.COMMENT: _comment,
    EntityType.ISSUE: _issue,
    EntityType.POLL: _poll,
}
