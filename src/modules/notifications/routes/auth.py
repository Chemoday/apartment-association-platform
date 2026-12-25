"""Notifications of the auth module: someone used a join code on paper (epic E13 R4c); a board
role was given or taken (task 017, RT-04)."""

from sqlalchemy.ext.asyncio import AsyncSession

from src.modules.auth.events import BoardRoleChanged, JoinRequestSubmitted
from src.modules.notifications.policies import board_role_key, join_request_key
from src.modules.notifications.routing import (
    Fanout,
    Fresh,
    SendContext,
    check,
    route,
    serves_on_board,
)
from src.modules.notifications.schemas import NotificationEventType, SubjectType
from src.modules.property.schemas import BOARD_ROLES, BuildingRole
from src.modules.property.service import AudienceService


@route(JoinRequestSubmitted)
async def join_request_submitted(
    session: AsyncSession, event: JoinRequestSubmitted
) -> list[Fanout]:
    """A join request waits for a decision: the chairmen of the building."""
    audience = AudienceService(session)
    return [
        Fanout(
            event_type=NotificationEventType.JOIN_REQUEST_SUBMITTED,
            recipients=await audience.users_with_roles(event.building_id, {BuildingRole.CHAIRMAN}),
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


@route(BoardRoleChanged)
async def board_role_changed(session: AsyncSession, event: BoardRoleChanged) -> list[Fanout]:
    """Every member of the board and the person concerned (also one who lost the role, the most
    likely to object), but not whoever made the change: who may end owner access is never changed
    in silence. Roles and the person's id only, no name."""
    audience = AudienceService(session)
    board = await audience.users_with_roles(event.building_id, BOARD_ROLES)
    recipients = {r.user_id: r for r in board}
    if (concerned := await audience.get_recipient(event.user_id)) is not None:
        recipients[concerned.user_id] = concerned
    if event.changed_by is not None:
        recipients.pop(event.changed_by, None)
    return [
        Fanout(
            event_type=NotificationEventType.BOARD_ROLE_CHANGED,
            recipients=list(recipients.values()),
            dedup_key=board_role_key(event.event_id),
            subject=(SubjectType.BUILDING, event.building_id),
            params={
                "user_id": str(event.user_id),
                "previous_role": event.previous_role.value,
                "building_role": event.building_role.value,
            },
        )
    ]


@check(NotificationEventType.BOARD_ROLE_CHANGED)
async def still_on_the_board(ctx: SendContext) -> str | Fresh:
    """For the board and the person concerned: a board member who left it meanwhile is skipped,
    the person concerned never is."""
    user = await ctx.user()
    if user is None:
        return "SUBJECT_NOT_FOUND"
    concerned = str(user.id) == ctx.params.get("user_id")
    if not concerned and not serves_on_board(user, ctx.subject_id):
        return "SUBJECT_NOT_FOUND"
    return Fresh()
