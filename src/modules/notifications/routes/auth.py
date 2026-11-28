"""Notifications of the auth module: someone used a join code on paper (epic E13 R4c)."""

from sqlalchemy.ext.asyncio import AsyncSession

from src.modules.auth.events import JoinRequestSubmitted
from src.modules.notifications.policies import join_request_key
from src.modules.notifications.routing import Fanout, Fresh, SendContext, check, route
from src.modules.notifications.schemas import NotificationEventType, SubjectType
from src.modules.property.schemas import BuildingRole
from src.modules.property.service import PropertyService


@route(JoinRequestSubmitted)
async def join_request_submitted(
    session: AsyncSession, properties: PropertyService, event: JoinRequestSubmitted
) -> list[Fanout]:
    """A join request waits for a decision: the chairmen of the building."""
    return [
        Fanout(
            event_type=NotificationEventType.JOIN_REQUEST_SUBMITTED,
            recipients=await properties.users_with_roles(
                event.building_id, {BuildingRole.CHAIRMAN}
            ),
            dedup_key=join_request_key(event.request_id),
            subject=(SubjectType.JOIN_REQUEST, event.request_id),
            params={
                "apartment_number": event.apartment_number,
                "apartment_kind": event.apartment_kind.value,
            },
        )
    ]


@check(NotificationEventType.JOIN_REQUEST_SUBMITTED)
async def still_chairman(ctx: SendContext) -> str | Fresh:
    """Only a chairman decides; someone who stopped being one meanwhile is skipped."""
    user = await ctx.user()
    if user is None or user.building_role != BuildingRole.CHAIRMAN:
        return "SUBJECT_NOT_FOUND"
    return Fresh()
