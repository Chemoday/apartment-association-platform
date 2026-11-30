"""Notifications of the shared file storage: the association's files near their quota."""

from sqlalchemy.ext.asyncio import AsyncSession

from src.modules.files.events import StorageUsageHigh
from src.modules.notifications.policies import storage_alert_key
from src.modules.notifications.routing import Fanout, check, on_board, route
from src.modules.notifications.schemas import NotificationEventType, SubjectType
from src.modules.property.schemas import BOARD_ROLES
from src.modules.property.service import AudienceService


@route(StorageUsageHigh)
async def storage_usage_high(session: AsyncSession, event: StorageUsageHigh) -> list[Fanout]:
    """The association's files reached a threshold of its quota: the chairman and the board."""
    audience = AudienceService(session)
    return [
        Fanout(
            event_type=NotificationEventType.STORAGE_ALMOST_FULL,
            recipients=await audience.users_with_roles(event.building_id, BOARD_ROLES),
            dedup_key=storage_alert_key(event.event_id),
            subject=(SubjectType.STORAGE, event.building_id),
            params={"threshold": event.threshold, "used_percent": event.used_percent},
        )
    ]


check(NotificationEventType.STORAGE_ALMOST_FULL)(on_board)
