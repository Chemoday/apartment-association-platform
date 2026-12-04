"""End requests of owner access (epic E16, docs/ARCHITECTURE.md 4.11): the data module auth needs
to decide who may act, and the requests themselves. Who may act is auth's rule; this file only
reads and writes, under the people lock, and writes the log rows."""

import uuid
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from src.modules.property.models import (
    Apartment,
    ApartmentMembership,
    MembershipEndRequest,
    User,
)
from src.modules.property.schemas import (
    BOARD_ROLES,
    BoardMemberDTO,
    ConfirmOutcome,
    ConfirmResult,
    EndReason,
    EndRequestDTO,
    EndRequestStatus,
    MembershipAction,
    ObjectMemberDTO,
    ProposeOutcome,
    RelationType,
)
from src.modules.property.service.common import ACTIVE_MEMBERSHIP
from src.modules.property.service.memberships import MembershipService

_RELATION_ORDER = {RelationType.OWNER: 0, RelationType.TENANT: 1, RelationType.RESIDENT: 2}


def _dto(
    request: MembershipEndRequest, apartment_id: uuid.UUID, subject: uuid.UUID
) -> EndRequestDTO:
    return EndRequestDTO(
        request_id=request.id,
        building_id=request.building_id,
        membership_id=request.membership_id,
        apartment_id=apartment_id,
        subject_user_id=subject,
        relation_type_at_proposal=request.relation_type_at_proposal,
        membership_started_at=request.membership_started_at,
        reason_code=request.reason_code,
        status=request.status,
        proposed_by=request.proposed_by,
        proposed_by_is_party=request.proposed_by_is_party,
        proposed_at=request.proposed_at,
        decided_by=request.decided_by,
        decided_at=request.decided_at,
    )


class EndRequestService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.memberships = MembershipService(session)

    # --- Reads for the rules of module auth --------------------------------------------------

    async def board_members(self, building_id: uuid.UUID) -> list[BoardMemberDTO]:
        rows = await self.session.execute(
            select(User.id, User.building_role, User.last_active_at)
            .where(
                User.building_id == building_id,
                User.is_active.is_(True),
                User.building_role.in_(BOARD_ROLES),
            )
            .order_by(User.id)
        )
        return [
            BoardMemberDTO(user_id=uid, building_role=role, last_active_at=last)
            for uid, role, last in rows
        ]

    async def object_members(self, apartment_id: uuid.UUID) -> list[ObjectMemberDTO]:
        """The active memberships of an object, owners first, then by start."""
        rows = await self.session.execute(
            select(
                ApartmentMembership.id,
                ApartmentMembership.user_id,
                ApartmentMembership.relation_type,
                ApartmentMembership.started_at,
            )
            .join(User, User.id == ApartmentMembership.user_id)
            .where(
                ApartmentMembership.apartment_id == apartment_id,
                ACTIVE_MEMBERSHIP,
                User.is_active.is_(True),
            )
        )
        members = [
            ObjectMemberDTO(membership_id=mid, user_id=uid, relation_type=rel, since=since)
            for mid, uid, rel, since in rows
        ]
        return sorted(
            members, key=lambda m: (_RELATION_ORDER[m.relation_type], m.since, m.membership_id)
        )

    async def object_of(self, membership_id: uuid.UUID) -> tuple[uuid.UUID, uuid.UUID] | None:
        """(apartment_id, building_id) of a membership, ended or not."""
        row = (
            await self.session.execute(
                select(ApartmentMembership.apartment_id, Apartment.building_id)
                .join(Apartment, Apartment.id == ApartmentMembership.apartment_id)
                .where(ApartmentMembership.id == membership_id)
            )
        ).first()
        return (row[0], row[1]) if row else None

    # --- Requests ------------------------------------------------------------------------------

    async def propose(
        self,
        membership_id: uuid.UUID,
        *,
        building_id: uuid.UUID,
        reason: EndReason,
        proposed_by: uuid.UUID,
        is_party: bool,
        now: datetime,
    ) -> tuple[ProposeOutcome, EndRequestDTO | None]:
        """A pending request for an active OWNER membership of the building (one per
        membership); writes END_PROPOSED. The caller decided who may propose."""
        await self.memberships.lock_people(building_id)
        membership = await self.session.get(
            ApartmentMembership, membership_id, with_for_update=True, populate_existing=True
        )
        place = await self.object_of(membership_id)
        if membership is None or membership.ended_at is not None or place is None:
            return ProposeOutcome.NOT_FOUND, None
        if place[1] != building_id:
            return ProposeOutcome.NOT_FOUND, None
        if membership.relation_type != RelationType.OWNER:
            return ProposeOutcome.NOT_OWNER, None
        request = MembershipEndRequest(
            building_id=building_id,
            membership_id=membership_id,
            membership_started_at=membership.started_at,
            relation_type_at_proposal=membership.relation_type,
            reason_code=reason,
            proposed_by=proposed_by,
            proposed_by_is_party=is_party,
            proposed_at=now,
            status=EndRequestStatus.PENDING,
        )
        try:
            async with self.session.begin_nested():
                self.session.add(request)
                await self.session.flush()
        except IntegrityError:  # the partial unique index: one pending request per membership
            return ProposeOutcome.PENDING_EXISTS, None
        await self.memberships.log_change(
            building_id,
            membership.user_id,
            MembershipAction.END_PROPOSED,
            apartment_id=place[0],
            membership_id=membership_id,
            relation_type=membership.relation_type,
            actor=proposed_by,
            actor_is_party=is_party,
            reason=reason,
            end_request_id=request.id,
            now=now,
        )
        return ProposeOutcome.CREATED, _dto(request, place[0], membership.user_id)

    async def get(self, request_id: uuid.UUID, *, lock: bool = False) -> EndRequestDTO | None:
        query = (
            select(
                MembershipEndRequest, ApartmentMembership.apartment_id, ApartmentMembership.user_id
            )
            .join(ApartmentMembership, ApartmentMembership.id == MembershipEndRequest.membership_id)
            .where(MembershipEndRequest.id == request_id)
            .execution_options(populate_existing=True)
        )
        if lock:
            query = query.with_for_update(of=MembershipEndRequest)
        row = (await self.session.execute(query)).first()
        return _dto(row[0], row[1], row[2]) if row else None

    async def list_requests(
        self,
        building_id: uuid.UUID,
        status: EndRequestStatus | None,
        limit: int,
        offset: int,
    ) -> tuple[list[EndRequestDTO], int]:
        conditions = [MembershipEndRequest.building_id == building_id]
        if status is not None:
            conditions.append(MembershipEndRequest.status == status)
        total = await self.session.scalar(
            select(func.count(MembershipEndRequest.id)).where(*conditions)
        )
        rows = await self.session.execute(
            select(
                MembershipEndRequest, ApartmentMembership.apartment_id, ApartmentMembership.user_id
            )
            .join(ApartmentMembership, ApartmentMembership.id == MembershipEndRequest.membership_id)
            .where(*conditions)
            .order_by(MembershipEndRequest.proposed_at.desc(), MembershipEndRequest.id)
            .limit(limit)
            .offset(offset)
        )
        return [_dto(r, a, u) for r, a, u in rows], int(total or 0)

    async def confirm(
        self, request_id: uuid.UUID, *, actor: uuid.UUID, now: datetime
    ) -> ConfirmResult:
        """End the membership of a pending request (END_CONFIRMED), only if it is still the
        period the request was made for: the same start and relation (a request never ends a
        later membership). The caller decided who may confirm."""
        request = await self.session.get(MembershipEndRequest, request_id)
        if request is None:
            return ConfirmResult(outcome=ConfirmOutcome.STALE)
        await self.memberships.lock_people(request.building_id)
        request = await self.session.get(
            MembershipEndRequest, request_id, with_for_update=True, populate_existing=True
        )
        membership = (
            await self.session.get(
                ApartmentMembership,
                request.membership_id,
                with_for_update=True,
                populate_existing=True,
            )
            if request is not None
            else None
        )
        if (
            request is None
            or membership is None
            or request.status != EndRequestStatus.PENDING
            or membership.ended_at is not None
            or membership.started_at != request.membership_started_at
            or membership.relation_type != request.relation_type_at_proposal
        ):
            return ConfirmResult(outcome=ConfirmOutcome.STALE)
        request.status = EndRequestStatus.CONFIRMED
        request.decided_by = actor
        request.decided_at = now
        await self.session.flush()
        still_active = await self.memberships.end_membership(
            membership.id,
            actor=actor,
            reason=request.reason_code,
            action=MembershipAction.END_CONFIRMED,
            end_request_id=request.id,
        )
        return ConfirmResult(outcome=ConfirmOutcome.CONFIRMED, account_left_empty=not still_active)

    async def reject(self, request_id: uuid.UUID, *, actor: uuid.UUID, now: datetime) -> bool:
        """Turn a pending request down; writes END_REJECTED. False when no longer pending."""
        return await self._close(
            request_id,
            status=EndRequestStatus.REJECTED,
            action=MembershipAction.END_REJECTED,
            actor=actor,
            now=now,
        )

    async def cancel(self, request_id: uuid.UUID, *, actor: uuid.UUID, now: datetime) -> bool:
        """The proposer withdraws a pending request; writes END_CANCELLED. False when it is not
        pending any more (the caller decided who may cancel)."""
        return await self._close(
            request_id,
            status=EndRequestStatus.CANCELLED,
            action=MembershipAction.END_CANCELLED,
            actor=actor,
            now=now,
        )

    async def _close(
        self,
        request_id: uuid.UUID,
        *,
        status: EndRequestStatus,
        action: MembershipAction,
        actor: uuid.UUID,
        now: datetime,
    ) -> bool:
        request = await self.session.get(
            MembershipEndRequest, request_id, with_for_update=True, populate_existing=True
        )
        if request is None or request.status != EndRequestStatus.PENDING:
            return False
        membership = await self.session.get(ApartmentMembership, request.membership_id)
        assert membership is not None
        request.status = status
        request.decided_by = actor
        request.decided_at = now
        await self.session.flush()
        await self.memberships.log_change(
            request.building_id,
            membership.user_id,
            action,
            apartment_id=membership.apartment_id,
            membership_id=membership.id,
            relation_type=membership.relation_type,
            actor=actor,
            reason=request.reason_code,
            end_request_id=request.id,
            now=now,
        )
        return True
