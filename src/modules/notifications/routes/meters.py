"""Notifications of the meters module: a reading period went to the board for review."""

from sqlalchemy.ext.asyncio import AsyncSession

from src.modules.meters.events import ReadingPeriodStatusChanged
from src.modules.meters.schemas import PeriodStatus
from src.modules.notifications.policies import period_review_key
from src.modules.notifications.routing import Fanout, route
from src.modules.notifications.schemas import NotificationEventType, SubjectType
from src.modules.property.schemas import BILLING_ROLES
from src.modules.property.service import AudienceService

_PERIOD_REVIEW_ROLES = BILLING_ROLES


@route(ReadingPeriodStatusChanged)
async def period_status_changed(
    session: AsyncSession, event: ReadingPeriodStatusChanged
) -> list[Fanout]:
    """A period moved to the board's review: the chairman and the accountants, never who moved
    it. Other moves notify nobody. No send-time check (routing.NO_CHECK)."""
    audience = AudienceService(session)
    if event.new_status != PeriodStatus.REVIEW_BY_BOARD:
        return []
    staff = await audience.users_with_roles(event.building_id, _PERIOD_REVIEW_ROLES)
    return [
        Fanout(
            event_type=NotificationEventType.PERIOD_REVIEW,
            recipients=[r for r in staff if r.user_id != event.changed_by_user_id],
            dedup_key=period_review_key(event.period_id, event.event_id),
            subject=(SubjectType.PERIOD, event.period_id),
            params={"period_code": event.period_code},
        )
    ]
