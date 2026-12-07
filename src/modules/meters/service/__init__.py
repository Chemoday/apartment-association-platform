"""The public services of module meters (docs/ARCHITECTURE.md section 2). Other modules import
them from here only; the files of this package are private to the module.
"""

from fastapi import Depends

from src.core.database import DbSession, get_event_outbox
from src.core.event_bus import EventOutbox
from src.modules.meters.service.dashboard import ReadingDashboardService
from src.modules.meters.service.devices import MeterDeviceService
from src.modules.meters.service.estimates import ReadingEstimateService
from src.modules.meters.service.history import ReadingHistoryService
from src.modules.meters.service.matrix import ReadingMatrixService
from src.modules.meters.service.periods import ReadingPeriodService
from src.modules.meters.service.stats import usage_counts
from src.modules.meters.service.submission import ReadingSubmissionService

__all__ = [
    "MeterDeviceService",
    "ReadingDashboardService",
    "ReadingEstimateService",
    "ReadingHistoryService",
    "ReadingMatrixService",
    "ReadingPeriodService",
    "ReadingSubmissionService",
    "get_reading_dashboard_service",
    "get_reading_estimate_service",
    "get_reading_history_service",
    "get_reading_matrix_service",
    "get_reading_period_service",
    "get_reading_submission_service",
    "usage_counts",
]


def get_reading_period_service(
    session: DbSession, outbox: EventOutbox = Depends(get_event_outbox)
) -> ReadingPeriodService:
    return ReadingPeriodService(session, outbox)


def get_reading_submission_service(
    session: DbSession, outbox: EventOutbox = Depends(get_event_outbox)
) -> ReadingSubmissionService:
    return ReadingSubmissionService(session, outbox)


def get_reading_estimate_service(
    session: DbSession, outbox: EventOutbox = Depends(get_event_outbox)
) -> ReadingEstimateService:
    return ReadingEstimateService(session, outbox)


def get_reading_dashboard_service(session: DbSession) -> ReadingDashboardService:
    return ReadingDashboardService(session)


def get_reading_matrix_service(session: DbSession) -> ReadingMatrixService:
    return ReadingMatrixService(session)


def get_reading_history_service(session: DbSession) -> ReadingHistoryService:
    return ReadingHistoryService(session)
