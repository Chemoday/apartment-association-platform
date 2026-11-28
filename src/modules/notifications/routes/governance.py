"""Notifications of the governance module: a poll was opened."""

from sqlalchemy.ext.asyncio import AsyncSession

from src.modules.governance.events import PollOpened
from src.modules.governance.service import GovernanceService
from src.modules.notifications.policies import poll_opened_key
from src.modules.notifications.routing import Fanout, Fresh, SendContext, check, route
from src.modules.notifications.schemas import NotificationEventType, SubjectType
from src.modules.property.service import PropertyService


@route(PollOpened)
async def poll_opened(
    session: AsyncSession, properties: PropertyService, event: PollOpened
) -> list[Fanout]:
    """A new poll: everyone who may answer it, never the board member who opened it.

    The audience comes from governance (the poll's snapshot and the current memberships). A
    poll closed or cancelled before the event is processed notifies nobody.
    """
    audience = await GovernanceService(session, properties).get_poll_audience(event.poll_id)
    if audience is None or not audience.is_open:
        return []
    recipients = await properties.get_recipients(
        user_id for user_id in audience.user_ids if user_id != event.opened_by_user_id
    )
    return [
        Fanout(
            event_type=NotificationEventType.POLL_OPENED,
            recipients=recipients,
            dedup_key=poll_opened_key(event.poll_id),
            subject=(SubjectType.POLL, event.poll_id),
            params={"closes_at": audience.closes_at.isoformat()},
        )
    ]


@check(NotificationEventType.POLL_OPENED)
async def poll_still_open(ctx: SendContext) -> str | Fresh:
    """A poll closed or cancelled since: nobody is asked to answer it any more. Someone who
    meanwhile moved out (or lost the owner membership) is not asked either. The text names the
    current deadline: the board may have extended it."""
    governance = GovernanceService(ctx.session, ctx.properties)
    poll = await governance.get_poll_ref(ctx.subject_id)
    if poll is None:
        return "SUBJECT_NOT_FOUND"
    if not poll.is_open:
        return "POLL_NOT_OPEN"
    user = await ctx.user()
    if user is None or not await governance.may_answer(user, ctx.subject_id):
        return "SUBJECT_NOT_FOUND"
    return Fresh(params={**ctx.params, "closes_at": poll.closes_at.isoformat()})
