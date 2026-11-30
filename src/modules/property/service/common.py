"""SQL fragments the property services share (private to the module)."""

from sqlalchemy import case, func

from src.modules.property.models import Apartment, ApartmentMembership
from src.modules.property.schemas import ObjectKind, RelationType

# The SQL form of `object_sort_key` (kept equal to it by a test): the kind (apartments, parking
# spaces, garages), entrance (none last), then the number in natural order by code point,
# "2" < "10" < "14" < "14A" < "14a", whatever the database's collation.
APARTMENT_ORDER = (
    case(*((Apartment.kind == kind, index) for index, kind in enumerate(ObjectKind))),
    Apartment.entrance.asc().nulls_last(),
    func.length(Apartment.number),
    Apartment.number.collate("C"),
)
# Ended memberships are history: every query that resolves people filters them
# (docs/ARCHITECTURE.md 4.3).
ACTIVE_MEMBERSHIP = ApartmentMembership.ended_at.is_(None)
RELATION_ORDER = (RelationType.OWNER, RelationType.TENANT, RelationType.RESIDENT)
