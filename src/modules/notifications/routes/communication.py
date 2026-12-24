"""Notifications of the communication module: apartment threads, official notices, emergencies.

The emergency alert's own fan-out stays in the subscriber (service.py): its share lock and its
one-hour window for external channels are not a plain fan-out. Its send-time check is here.
"""

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from src.modules.communication.events import ApartmentMessagePosted, OfficialNoticePublished
from src.modules.communication.service import CommunicationService
from src.modules.notifications.policies import (
    THREAD_EVENT_TYPES,
    THREAD_NOTICE_COOLDOWN,
    apartment_message_key,
    notice_published_key,
    split_message_recipients,
)
from src.modules.notifications.routing import (
    ExternalCooldown,
    Fanout,
    Fresh,
    SendContext,
    check,
    route,
)
from src.modules.notifications.schemas import NotificationEventType, SubjectType
from src.modules.property.schemas import BOARD_ROLES, TargetDTO, TargetScope
from src.modules.property.service import AudienceService, BuildingService, ProfileService

# Candidates for APARTMENT_MESSAGE_TO_BOARD; communication's visibility rule has the last word.
_THREAD_BOARD_ROLES = BOARD_ROLES
# The roles that see every post (communication's sees_all_targets), so the send-time check passes.
_NOTICE_BOARD_ROLES = BOARD_ROLES


async def _can_read(
    profile: ProfileService,
    communication: CommunicationService,
    user_id: uuid.UUID,
    post_id: uuid.UUID,
) -> bool:
    user = await profile.get_current_user(user_id)
    return user is not None and await communication.can_read_post(user, post_id)


def _cooldown(event: ApartmentMessagePosted) -> ExternalCooldown:
    """At most one external notice per person in THREAD_NOTICE_COOLDOWN (owner decision, task
    018): a resident's message counts every notice of the apartment's conversations, so new
    threads do not get around it; the board's counts only the board's own in the same thread, so
    residents never hold back the board, and a new thread of the board always goes out."""
    apartment = str(event.apartment_id)
    return ExternalCooldown(
        window=THREAD_NOTICE_COOLDOWN,
        event_types=THREAD_EVENT_TYPES,
        lock_key=f"apartment:{apartment}",
        params={"apartment_id": apartment} | ({"from_board": True} if event.from_board else {}),
        subject_id=event.post_id if event.from_board else None,
    )


@route(ApartmentMessagePosted)
async def apartment_message(session: AsyncSession, event: ApartmentMessagePosted) -> list[Fanout]:
    """A new thread or reply: the apartment's members who see it, and the board quietly.

    Candidates come from property, and communication's visibility rule decides who of them
    sees the thread (the "since moving in" rule included); the dispatcher asks again before
    sending. Every message reaches the feed; outside the app a message is
    held back by `_cooldown` (task 018), so one account cannot flood mailboxes.
    """
    audience = AudienceService(session)
    buildings = BuildingService(session)
    profile = ProfileService(session)
    communication = CommunicationService(session)
    thread = await communication.get_thread_ref(event.post_id)
    if thread is None:
        return []
    apartment = await buildings.apartment_ref(thread.apartment_id)
    if apartment is None:
        return []
    members = await audience.resolve_recipients(
        thread.building_id,
        TargetDTO.of(TargetScope.APARTMENT_LIST, None, [thread.apartment_id]),
    )
    board = await audience.users_with_roles(thread.building_id, _THREAD_BOARD_ROLES)
    candidates = {r.user_id: r for r in (*members, *board)}
    # Both groups pass the one visibility rule: the roles only narrow the candidates.
    readers = [
        r.user_id
        for r in members
        if await _can_read(profile, communication, r.user_id, thread.post_id)
    ]
    board_readers = [
        r.user_id
        for r in board
        if await _can_read(profile, communication, r.user_id, thread.post_id)
    ]
    residents, board_only = split_message_recipients(
        event.author_user_id, event.from_board, readers, board_readers
    )
    subject = (SubjectType.POST, thread.post_id)
    params = {
        "apartment_id": str(thread.apartment_id),
        "apartment_number": apartment.number,
        "apartment_kind": apartment.kind.value,
        "from_board": event.from_board,
    }
    dedup_key = apartment_message_key(thread.post_id, event.comment_id)
    return [
        Fanout(
            event_type=event_type,
            recipients=[candidates[user_id] for user_id in user_ids],
            dedup_key=dedup_key,
            subject=subject,
            params=params,
            external_cooldown=_cooldown(event),
        )
        for event_type, user_ids in (
            (NotificationEventType.APARTMENT_MESSAGE, residents),
            (NotificationEventType.APARTMENT_MESSAGE_TO_BOARD, board_only),
        )
    ]


@route(OfficialNoticePublished)
async def notice_published(session: AsyncSession, event: OfficialNoticePublished) -> list[Fanout]:
    """Every official notice: the active users of its target and the board (also without an
    apartment), once each, never its author. The text never leaves the app; the message says
    only that there is a notice."""
    audience = AudienceService(session)
    residents = await audience.resolve_recipients(
        event.building_id,
        TargetDTO.of(
            event.target_scope,
            event.target_entrance,
            event.target_apartment_ids,
            event.target_kinds,
        ),
    )
    board = await audience.users_with_roles(event.building_id, _NOTICE_BOARD_ROLES)
    recipients = {r.user_id: r for r in (*residents, *board)}
    recipients.pop(event.published_by_user_id, None)
    return [
        Fanout(
            event_type=NotificationEventType.NOTICE_PUBLISHED,
            recipients=list(recipients.values()),
            dedup_key=notice_published_key(event.post_id),
            subject=(SubjectType.POST, event.post_id),
            params={},
        )
    ]


@check(
    NotificationEventType.APARTMENT_MESSAGE,
    NotificationEventType.APARTMENT_MESSAGE_TO_BOARD,
    NotificationEventType.NOTICE_PUBLISHED,
)
async def post_still_readable(ctx: SendContext) -> str | Fresh:
    """The post's visibility rule again: someone who moved out of its target or left the board
    since it was posted is not told. The text never carries the message or the notice."""
    user = await ctx.user()
    communication = CommunicationService(ctx.session)
    if user is None or not await communication.can_read_post(user, ctx.subject_id):
        return "SUBJECT_NOT_FOUND"
    return Fresh()


@check(NotificationEventType.EMERGENCY_PUBLISHED, NotificationEventType.EMERGENCY_RESOLVED)
async def emergency_still_relevant(ctx: SendContext) -> str | Fresh:
    """An alert resolved meanwhile is not sent any more. The alert's own text goes out: its target
    must still hold the person (who moved out of the target meanwhile, or lost the role, is not
    told)."""
    communication = CommunicationService(ctx.session)
    ref = await communication.get_emergency_ref(ctx.subject_id)
    if ref is None:
        return "SUBJECT_NOT_FOUND"
    if ctx.event_type == NotificationEventType.EMERGENCY_PUBLISHED and not ref.is_active:
        return "POST_RESOLVED"
    # Both events: the "resolved" goes to whom the alert reached, but only while the person can
    # still read it (an account emptied meanwhile, epic E16 invariant 9, is told nothing).
    user = await ctx.user()
    if user is None or not await communication.can_read_post(user, ctx.subject_id):
        return "SUBJECT_NOT_FOUND"
    return Fresh(title=ref.title, body=ref.body)
