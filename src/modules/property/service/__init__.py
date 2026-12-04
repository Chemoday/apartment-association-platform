"""The public services of module property (docs/ARCHITECTURE.md section 2). Other modules
import them from here only; the files of this package are private to the module.
"""

from src.core.database import DbSession
from src.modules.property.service.audience import AudienceService
from src.modules.property.service.badges import UNKNOWN_AUTHOR_BADGE, AuthorBadgeService, AuthorKey
from src.modules.property.service.buildings import BuildingService
from src.modules.property.service.end_requests import EndRequestService
from src.modules.property.service.memberships import LastChairmanError, MembershipService
from src.modules.property.service.people import PeopleService
from src.modules.property.service.profile import ProfileService

__all__ = [
    "AudienceService",
    "AuthorBadgeService",
    "AuthorKey",
    "BuildingService",
    "EndRequestService",
    "LastChairmanError",
    "MembershipService",
    "PeopleService",
    "ProfileService",
    "UNKNOWN_AUTHOR_BADGE",
    "get_building_service",
    "get_profile_service",
]


def get_profile_service(session: DbSession) -> ProfileService:
    return ProfileService(session)


def get_building_service(session: DbSession) -> BuildingService:
    return BuildingService(session)
