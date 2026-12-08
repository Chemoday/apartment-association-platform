"""The service contacts of a building (docs/API.md section 1, "Service contacts"; task 007).

Public: anyone reads the list of the installation's building without signing in. Only the
chairman changes it (the router requires the role). Who changed a contact is stored, never
returned, and the logs carry no name, phone or details.
"""

import uuid
from datetime import UTC, datetime

import structlog
from sqlalchemy import case, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.exceptions import DomainError, not_found
from src.modules.property.models import ServiceContact
from src.modules.property.policies import contact_problem
from src.modules.property.schemas import (
    CONTACT_POSITION_MAX,
    CONTACTS_PER_BUILDING,
    CurrentUserDTO,
    ServiceContactCreate,
    ServiceContactEdit,
    ServiceContactKind,
    ServiceContactList,
    ServiceContactView,
)
from src.modules.property.service.buildings import BuildingService

logger = structlog.get_logger(__name__)

# The emergency dispatch first, then the rest; each by position, then as added.
_ORDER = (
    case((ServiceContact.kind == ServiceContactKind.EMERGENCY_DISPATCH, 0), else_=1),
    ServiceContact.position,
    ServiceContact.created_at,
    ServiceContact.id,
)


def _view(contact: ServiceContact) -> ServiceContactView:
    return ServiceContactView(
        contact_id=contact.id,
        kind=contact.kind,
        name=contact.name,
        phone=contact.phone,
        details=contact.details,
        position=contact.position,
    )


def _check_complete(contact: ServiceContact) -> None:
    """Answered as 422 before the table's checks refuse the row."""
    problem = contact_problem(contact.kind, phone=contact.phone, details=contact.details)
    if problem is not None:
        raise DomainError(422, "CONTACT_INCOMPLETE", problem)


class ServiceContactService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def public_list(self) -> ServiceContactList:
        """The contacts of the installation's building (one per installation, BACKLOG B-1)."""
        building_id = await BuildingService(self.session).installation_building_id()
        if building_id is None:
            raise not_found("NOT_FOUND", "The installation has no building yet.")
        contacts = await self.session.scalars(
            select(ServiceContact)
            .where(ServiceContact.building_id == building_id)
            .order_by(*_ORDER)
        )
        return ServiceContactList(contacts=[_view(contact) for contact in contacts])

    async def create(
        self, user: CurrentUserDTO, request: ServiceContactCreate
    ) -> ServiceContactView:
        # One change of a building's list at a time, so two requests cannot pass the limit.
        await self.session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
            {"key": f"property:contacts:{user.building_id}"},
        )
        count, last = (
            await self.session.execute(
                select(func.count(), func.max(ServiceContact.position)).where(
                    ServiceContact.building_id == user.building_id
                )
            )
        ).one()
        if count >= CONTACTS_PER_BUILDING:
            raise DomainError(
                409,
                "CONTACT_LIMIT_REACHED",
                f"A building has at most {CONTACTS_PER_BUILDING} contacts.",
            )
        position = request.position
        if position is None:
            position = 0 if last is None else min(last + 1, CONTACT_POSITION_MAX)
        contact = ServiceContact(
            building_id=user.building_id,
            kind=request.kind,
            name=request.name,
            phone=request.phone,
            details=request.details,
            position=position,
            updated_by_user_id=user.id,
        )
        _check_complete(contact)
        self.session.add(contact)
        await self.session.flush()
        logger.info("service_contact_added", contact_id=str(contact.id), kind=contact.kind.value)
        return _view(contact)

    async def edit(
        self, user: CurrentUserDTO, contact_id: uuid.UUID, request: ServiceContactEdit
    ) -> ServiceContactView:
        contact = await self._contact(user, contact_id)
        for field in request.model_fields_set:
            setattr(contact, field, getattr(request, field))
        _check_complete(contact)
        contact.updated_at = datetime.now(UTC)
        contact.updated_by_user_id = user.id
        await self.session.flush()
        logger.info("service_contact_changed", contact_id=str(contact.id), kind=contact.kind.value)
        return _view(contact)

    async def delete(self, user: CurrentUserDTO, contact_id: uuid.UUID) -> None:
        contact = await self._contact(user, contact_id)
        await self.session.delete(contact)
        await self.session.flush()
        logger.info("service_contact_deleted", contact_id=str(contact_id))

    async def _contact(self, user: CurrentUserDTO, contact_id: uuid.UUID) -> ServiceContact:
        contact = await self.session.scalar(
            select(ServiceContact)
            .where(ServiceContact.id == contact_id, ServiceContact.building_id == user.building_id)
            .with_for_update()
        )
        if contact is None:
            raise not_found("CONTACT_NOT_FOUND", "No such contact in your building.")
        return contact
