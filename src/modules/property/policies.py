"""Pure rules of the property module (no database access; unit-tested directly): privacy
masking. The rules other modules share (labels, targets, the default object) are in schemas.py.

Badge texts are English, like everything the backend returns (see docs/API.md,
"Author badge rules").
"""

from collections.abc import Iterable

from src.modules.property.schemas import (
    BOARD_ROLES,
    AuthorBadgeDTO,
    BuildingRole,
    DisplayMode,
    ObjectRef,
    RelationType,
    RoleBadge,
    ServiceContactKind,
    object_label,
)

# Shown instead of a name when there is no apartment context and the user keeps the default mode.
BUILDING_ROLE_LABELS: dict[BuildingRole, str] = {
    BuildingRole.CHAIRMAN: "Chairman",
    BuildingRole.BOARD: "Board",
    BuildingRole.ACCOUNTANT: "Accountant",
    BuildingRole.USER: "Resident",
}


# Who sees the apartment cards (epic E8): the board, not the accountant (docs/API.md section 1).
CARD_VIEWER_ROLES = BOARD_ROLES

# From most private to least private.
_PRIVACY_ORDER = (DisplayMode.APARTMENT_ONLY, DisplayMode.INITIALS, DisplayMode.FULL_NAME)


def most_private_display_mode(modes: Iterable[DisplayMode]) -> DisplayMode:
    """The strictest of the given modes (APARTMENT_ONLY when there are none).

    Used wherever no single apartment decides: consenting to be named in one apartment's
    context must never reveal the name in another.
    """
    return min(modes, key=_PRIVACY_ORDER.index, default=DisplayMode.APARTMENT_ONLY)


def format_initials(full_name: str) -> str:
    """'Ivan Petrov' -> 'I. P.'; extra whitespace is ignored."""
    return " ".join(f"{part[0].upper()}." for part in full_name.split())


def resolve_role_badge(
    relation_type: RelationType | None, building_role: BuildingRole
) -> RoleBadge:
    """Board membership takes precedence, so neighbours know they are talking to the board."""
    if building_role in BOARD_ROLES:
        return RoleBadge.BOARD
    if building_role == BuildingRole.ACCOUNTANT:
        return RoleBadge.ACCOUNTANT
    if relation_type == RelationType.OWNER:
        return RoleBadge.OWNER
    return RoleBadge.RESIDENT


def format_author_badge(
    full_name: str,
    apartment: ObjectRef | None,
    relation_type: RelationType | None,
    building_role: BuildingRole,
    display_mode: DisplayMode,
) -> AuthorBadgeDTO:
    """Build the only representation of a person that other residents may ever see.

    APARTMENT_ONLY -> "Apt. 14" (a parking space "P14", a garage "G12": `object_label`)
    INITIALS       -> "I. P. (Apt. 14)"
    FULL_NAME      -> "Ivan Petrov (Apt. 14)"
    Without an object the name stands alone, or the building role label is used.
    """
    place = object_label(apartment.kind, apartment.number) if apartment else None

    name: str | None = None
    if display_mode == DisplayMode.INITIALS:
        name = format_initials(full_name) or None
    elif display_mode == DisplayMode.FULL_NAME:
        name = " ".join(full_name.split()) or None

    if name and place:
        label = f"{name} ({place})"
    else:
        label = name or place or BUILDING_ROLE_LABELS[building_role]

    return AuthorBadgeDTO(
        display_label=label,
        role_badge=resolve_role_badge(relation_type, building_role),
    )


def format_named_badge(full_name: str, building_role: BuildingRole) -> AuthorBadgeDTO:
    """The author of a board topic, as the board sees them: the full name, never an apartment.

    The one place a name is shown without the person's privacy choice (owner decision, epic E8):
    board members know each other and act publicly for the association. A blank name falls back
    to the role label.
    """
    return AuthorBadgeDTO(
        display_label=" ".join(full_name.split()) or BUILDING_ROLE_LABELS[building_role],
        role_badge=resolve_role_badge(None, building_role),
    )


def contact_problem(
    kind: ServiceContactKind, *, phone: str | None, details: str | None
) -> str | None:
    """Why a service contact is incomplete, or None (docs/API.md section 1, "Service contacts"):
    it needs a phone or details, and the emergency dispatch a phone."""
    if phone is None and details is None:
        return "A contact needs a phone or details."
    if kind == ServiceContactKind.EMERGENCY_DISPATCH and phone is None:
        return "An emergency dispatch contact needs a phone."
    return None
