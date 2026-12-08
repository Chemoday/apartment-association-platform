"""The public services of module property (docs/ARCHITECTURE.md section 2). Other modules
import them from here only; the files of this package are private to the module.
"""

from src.core.database import DbSession
from src.modules.property.service.audience import AudienceService
from src.modules.property.service.badges import UNKNOWN_AUTHOR_BADGE, AuthorBadgeService, AuthorKey
from src.modules.property.service.buildings import BuildingService
from src.modules.property.service.contacts import ServiceContactService
from src.modules.property.service.end_requests import EndRequestService
from src.modules.property.service.memberships import LastChairmanError, MembershipService
from src.modules.property.service.people import PeopleService
from src.modules.property.service.profile import ProfileService
from src.modules.property.service.stats import account_counts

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
    "ServiceContactService",
    "UNKNOWN_AUTHOR_BADGE",
    "account_counts",
    "get_building_service",
    "get_contact_service",
    "get_profile_service",
]


def get_profile_service(session: DbSession) -> ProfileService:
    return ProfileService(session)


def get_building_service(session: DbSession) -> BuildingService:
    return BuildingService(session)


def get_contact_service(session: DbSession) -> ServiceContactService:
    return ServiceContactService(session)
