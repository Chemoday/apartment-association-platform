"""The routes and send-time checks are complete (docs/ARCHITECTURE.md 3.6): no event is left
without a route, no notification type without a check (or an explicit reason for none)."""

from src.core.event_bus import InMemoryEventBus
from src.modules.auth.events import BoardRoleChanged, JoinRequestSubmitted, UserAccountClosed
from src.modules.communication.events import (
    ApartmentMessagePosted,
    EmergencyAlertPublished,
    EmergencyAlertResolved,
    OfficialNoticePublished,
)
from src.modules.files.events import StorageUsageHigh
from src.modules.governance.events import PollOpened
from src.modules.issues.events import IssueMerged, IssueReported, IssueStatusChanged
from src.modules.maintenance.events import MaintenanceTaskDue
from src.modules.meters.events import ReadingPeriodStatusChanged
from src.modules.notifications.routing import CHECKS, NO_CHECK, ROUTES
from src.modules.notifications.schemas import NotificationEventType
from src.modules.notifications.service import NotificationsSubscriber
from src.modules.property.events import EnergyCertificateExpiring

ROUTED = {
    ReadingPeriodStatusChanged,
    ApartmentMessagePosted,
    PollOpened,
    IssueReported,
    IssueStatusChanged,
    IssueMerged,
    MaintenanceTaskDue,
    OfficialNoticePublished,
    StorageUsageHigh,
    EnergyCertificateExpiring,
    JoinRequestSubmitted,
    BoardRoleChanged,
}
# Not a plain fan-out: a share lock and a late-alert rule, a fan-out over sent rows, a deletion.
BESPOKE = {EmergencyAlertPublished, EmergencyAlertResolved, UserAccountClosed}


def test_every_handled_event_has_a_route_or_a_bespoke_handler() -> None:
    assert set(ROUTES) == ROUTED

    bus = InMemoryEventBus()
    NotificationsSubscriber(lambda: None, "et").subscribe(bus)

    subscribed = {event_type for event_type, handlers in bus._handlers.items() if handlers}
    assert subscribed == ROUTED | BESPOKE  # each of them, and nothing else


def test_no_routed_event_is_a_subclass_of_another_event() -> None:
    # The subscriber finds the route by the exact class, while the bus also hands an event to
    # the handlers of its base classes: a subclass would miss its route or be routed twice.
    for event_type in ROUTED:
        assert [base for base in event_type.__mro__[1:] if base in ROUTED | BESPOKE] == []


def test_every_notification_type_has_a_check_or_a_reason_for_none() -> None:
    assert set(CHECKS) | NO_CHECK == set(NotificationEventType)
    assert not set(CHECKS) & NO_CHECK
