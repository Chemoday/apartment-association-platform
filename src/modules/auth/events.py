"""Domain events of module auth, stored durably in the transaction that raises them.

Payloads carry ids only: never an e-mail, a name or a token.
"""

import uuid
from dataclasses import dataclass

from src.core.event_bus import DomainEvent, EventOutbox
from src.modules.auth.policies import is_board_change
from src.modules.property.schemas import BuildingRole, ObjectKind


@dataclass(frozen=True, kw_only=True)
class UserAccountClosed(DomainEvent):
    """An account was closed (its personal data removed); notifications drops what it kept for
    the person: bindings, preferences, link codes and the feed."""

    user_id: uuid.UUID
    building_id: uuid.UUID


@dataclass(frozen=True, kw_only=True)
class BoardRoleChanged(DomainEvent):
    """A board role (CHAIRMAN or BOARD) was given or taken, by the chairman or by an accepted
    staff invitation; notifications tells the whole board (BOARD_ROLE_CHANGED, task 017, RT-04).
    Ids and roles only."""

    building_id: uuid.UUID
    user_id: uuid.UUID
    previous_role: BuildingRole
    building_role: BuildingRole
    changed_by: uuid.UUID | None


@dataclass(frozen=True, kw_only=True)
class JoinRequestSubmitted(DomainEvent):
    """Someone used a join code on paper (E13 R4c); notifications tells the chairmen
    (JOIN_REQUEST_SUBMITTED). Ids and the object's number and kind only, never what the person
    typed."""

    building_id: uuid.UUID
    request_id: uuid.UUID
    apartment_id: uuid.UUID
    apartment_number: str
    # Absent in events stored before epic E14: an apartment.
    apartment_kind: ObjectKind = ObjectKind.APARTMENT


def tell_board_of_role(
    outbox: EventOutbox | None,
    *,
    building_id: uuid.UUID,
    user_id: uuid.UUID,
    previous_role: BuildingRole | None,
    building_role: BuildingRole,
    changed_by: uuid.UUID | None,
) -> None:
    """BoardRoleChanged when a role into or out of the board changed (RT-04): every change of a
    board role is told to the whole board, so none can be made in silence."""
    if previous_role is None or not is_board_change(previous_role, building_role):
        return
    if outbox is None:  # a security notice is never dropped in silence
        raise RuntimeError("a change of a board role needs the event outbox")
    outbox.add(
        BoardRoleChanged(
            building_id=building_id,
            user_id=user_id,
            previous_role=previous_role,
            building_role=building_role,
            changed_by=changed_by,
        )
    )
