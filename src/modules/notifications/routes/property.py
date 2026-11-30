"""Notifications of the property module: the building passport's energy certificate expires."""

from sqlalchemy.ext.asyncio import AsyncSession

from src.modules.notifications.policies import certificate_reminder_key
from src.modules.notifications.routing import Fanout, check, on_board, route
from src.modules.notifications.schemas import NotificationEventType, SubjectType
from src.modules.property.events import EnergyCertificateExpiring
from src.modules.property.schemas import BOARD_ROLES
from src.modules.property.service import AudienceService


@route(EnergyCertificateExpiring)
async def energy_certificate_expiring(
    session: AsyncSession, event: EnergyCertificateExpiring
) -> list[Fanout]:
    """The building passport's energy certificate reached a threshold: the chairman and the
    board."""
    audience = AudienceService(session)
    return [
        Fanout(
            event_type=NotificationEventType.ENERGY_CERTIFICATE_EXPIRING,
            recipients=await audience.users_with_roles(event.building_id, BOARD_ROLES),
            dedup_key=certificate_reminder_key(
                event.building_id, event.valid_until, event.threshold
            ),
            subject=(SubjectType.BUILDING, event.building_id),
            params={
                "valid_until": event.valid_until.isoformat(),
                "days_left": event.days_left,
                "threshold": event.threshold,
            },
        )
    ]


check(NotificationEventType.ENERGY_CERTIFICATE_EXPIRING)(on_board)
