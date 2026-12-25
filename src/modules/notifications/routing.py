"""Where each notification event's rules live (docs/ARCHITECTURE.md 3.6).

A route says who gets a notification when a domain event comes in: it returns fan-outs, and the
subscriber stores them (service.py). A check says whether a stored notification still matters
right before the dispatcher sends it (dispatcher.py). Both are registered here by the files of
`routes/`, one file per source module, so everything about one event is in one place.
"""

import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from src.core.event_bus import DomainEvent
from src.modules.notifications.schemas import NotificationEventType, SubjectType
from src.modules.property.schemas import BOARD_ROLES, CurrentUserDTO, RecipientDTO
from src.modules.property.service import ProfileService


@dataclass(frozen=True)
class ExternalCooldown:
    """Someone who got an external notice (e-mail, Telegram, push) of these event types within
    `window` gets this one in the app only; the feed keeps every one (task 018). Counted are the
    notices whose params contain `params`, of the subject `subject_id` when it is given."""

    window: timedelta
    event_types: frozenset[NotificationEventType]
    lock_key: str  # what is counted one at a time, so two notices at once cannot both pass
    params: Mapping[str, Any]
    subject_id: uuid.UUID | None = None


@dataclass(frozen=True)
class Fanout:
    """One notification for these recipients, as `NotificationsSubscriber.notify` stores it."""

    event_type: NotificationEventType
    recipients: Sequence[RecipientDTO]
    dedup_key: str
    subject: tuple[SubjectType, uuid.UUID]
    params: dict[str, Any]
    external_cooldown: ExternalCooldown | None = None


@dataclass(frozen=True)
class Fresh:
    """A notification that still matters, with what to render it with: `params` (None: the
    stored ones), and the title and body of an emergency, which go out as written."""

    params: dict[str, Any] | None = None
    title: str = ""
    body: str = ""


@dataclass
class SendContext:
    """What a check reads: the claimed delivery and the database, right before sending."""

    session: AsyncSession
    user_id: uuid.UUID
    event_type: NotificationEventType
    subject_id: uuid.UUID
    params: Mapping[str, Any]
    _user: CurrentUserDTO | None = field(default=None, init=False)
    _user_loaded: bool = field(default=False, init=False)

    async def user(self) -> CurrentUserDTO | None:
        """The person as an active user with their memberships now, or None; loaded once."""
        if not self._user_loaded:
            self._user = await ProfileService(self.session).get_current_user(self.user_id)
            self._user_loaded = True
        return self._user


type Route = Callable[[AsyncSession, Any], Awaitable[list[Fanout]]]
# A skip code (the delivery is SKIPPED with it), or Fresh.
type Check = Callable[[SendContext], Awaitable[str | Fresh]]

ROUTES: dict[type[DomainEvent], Route] = {}
CHECKS: dict[NotificationEventType, Check] = {}

# Notifications without a check of their own: a reading reminder has the dispatcher's deadline
# rule (it never goes out after the deadline or at night), and a period sent for review stays
# worth knowing even after the board moved it on.
NO_CHECK = frozenset({NotificationEventType.READING_DEADLINE, NotificationEventType.PERIOD_REVIEW})


def route[H: Route](event_type: type[DomainEvent]) -> Callable[[H], H]:
    """Register who gets notified when `event_type` comes in (one route per domain event)."""

    def register(handler: H) -> H:
        if event_type in ROUTES:
            raise RuntimeError(f"{event_type.__name__} already has a route")
        ROUTES[event_type] = handler
        return handler

    return register


def check(*event_types: NotificationEventType) -> Callable[[Check], Check]:
    """Register the send-time check of these notification types (one check per type)."""

    def register(handler: Check) -> Check:
        for event_type in event_types:
            if event_type in NO_CHECK:
                raise RuntimeError(f"{event_type.value} is in NO_CHECK")
            if event_type in CHECKS:
                raise RuntimeError(f"{event_type.value} already has a check")
            CHECKS[event_type] = handler
        return handler

    return register


def serves_on_board(user: CurrentUserDTO | None, building_id: uuid.UUID) -> bool:
    return (
        user is not None and user.building_id == building_id and user.building_role in BOARD_ROLES
    )


async def on_board(ctx: SendContext) -> str | Fresh:
    """A notification for the board only, with the building as its subject: someone who left the
    board meanwhile is skipped."""
    return Fresh() if serves_on_board(await ctx.user(), ctx.subject_id) else "SUBJECT_NOT_FOUND"
