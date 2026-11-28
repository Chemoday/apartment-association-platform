"""Notifications of the maintenance calendar: a task is due."""

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from src.modules.maintenance.events import MaintenanceTaskDue
from src.modules.maintenance.service import MaintenanceService
from src.modules.notifications.policies import maintenance_due_key
from src.modules.notifications.routing import Fanout, Fresh, SendContext, check, route
from src.modules.notifications.schemas import NotificationEventType, SubjectType
from src.modules.property.schemas import BOARD_ROLES
from src.modules.property.service import PropertyService


@route(MaintenanceTaskDue)
async def maintenance_due(
    session: AsyncSession, properties: PropertyService, event: MaintenanceTaskDue
) -> list[Fanout]:
    """The calendar published a task or reminded of it: the chairman and the board. Nobody acted,
    so nobody is left out; an occurrence closed meanwhile notifies nobody."""
    ref = await MaintenanceService(session, properties).get_occurrence_ref(event.occurrence_id)
    if ref is None or not ref.is_open or not ref.task_active:
        return []
    if ref.due_date != event.due_date:
        return []  # moved meanwhile: the move publishes or reminds again on its own
    return [
        Fanout(
            event_type=NotificationEventType.MAINTENANCE_DUE,
            recipients=await properties.users_with_roles(ref.building_id, BOARD_ROLES),
            dedup_key=maintenance_due_key(
                event.occurrence_id, event.due_date, event.reminder_number
            ),
            subject=(SubjectType.MAINTENANCE_TASK, ref.task_id),
            params={
                "occurrence_id": str(event.occurrence_id),
                "due_date": event.due_date.isoformat(),
                "overdue": event.overdue,
                "reminder_number": event.reminder_number,
            },
        )
    ]


@check(NotificationEventType.MAINTENANCE_DUE)
async def task_still_due(ctx: SendContext) -> str | Fresh:
    """Closed or paused meanwhile: the reminder is outdated. The title is read now, so a renamed
    task goes out with its new name."""
    ref = await MaintenanceService(ctx.session, ctx.properties).get_occurrence_ref(
        uuid.UUID(str(ctx.params.get("occurrence_id")))
    )
    user = await ctx.user()
    if ref is None or user is None or user.building_role not in BOARD_ROLES:
        return "SUBJECT_NOT_FOUND"
    if not ref.is_open:
        return "TASK_DONE"
    if not ref.task_active:
        return "TASK_NOT_ACTIVE"
    if ref.due_date.isoformat() != ctx.params.get("due_date"):
        return "TASK_MOVED"  # the move publishes or reminds again on its own
    return Fresh(params={**ctx.params, "title": ref.title})
