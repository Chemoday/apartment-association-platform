"""End requests of owner access (epic E16, docs/ARCHITECTURE.md 4.11): the data module auth needs
to decide who may act, and the requests themselves. Who may act is auth's rule; this file only
reads and writes, under the people lock, and writes the log rows."""

import uuid
from collections.abc import Collection
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from src.modules.property.models import (
    Apartment,
    ApartmentMembership,
    LogCorrection,
    MembershipEndRequest,
    MembershipLogEntry,
    User,
)
from src.modules.property.schemas import (
    BOARD_ROLES,
    BoardMemberDTO,
    ConfirmOutcome,
    ConfirmResult,
    CorrectionDTO,
    CorrectionStatus,
    EndReason,
    EndRequestDTO,
    EndRequestStatus,
    LogEntryDTO,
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
        rows = (
            await self.session.execute(
                select(User.id, User.building_role, User.last_active_at)
                .where(
                    User.building_id == building_id,
                    User.is_active.is_(True),
                    User.building_role.in_(BOARD_ROLES),
                )
                .order_by(User.id)
            )
        ).all()
        since = await self._board_since([uid for uid, _, _ in rows])
        return [
            BoardMemberDTO(
                user_id=uid, building_role=role, last_active_at=last, board_since=since.get(uid)
            )
            for uid, role, last in rows
        ]

    async def _board_since(self, user_ids: list[uuid.UUID]) -> dict[uuid.UUID, datetime]:
        """When each one last entered the board from outside it, by the ROLE_CHANGED rows of the
        log (every path that gives a role writes one). A switch inside the board (BOARD to
        CHAIRMAN and back) keeps the date; no row means a role older than the log."""
        if not user_ids:
            return {}
        rows = await self.session.execute(
            select(
                MembershipLogEntry.subject_user_id,
                MembershipLogEntry.building_role,
                MembershipLogEntry.created_at,
            )
            .where(
                MembershipLogEntry.subject_user_id.in_(user_ids),
                MembershipLogEntry.action == MembershipAction.ROLE_CHANGED,
            )
            .order_by(MembershipLogEntry.created_at, MembershipLogEntry.id)
        )
        entered: dict[uuid.UUID, datetime] = {}
        on_board: dict[uuid.UUID, bool] = {}
        for user_id, role, at in rows:
            now_on = role in BOARD_ROLES
            if now_on and not on_board.get(user_id, False):
                entered[user_id] = at
            on_board[user_id] = now_on
        return entered

    async def object_members(self, apartment_id: uuid.UUID) -> list[ObjectMemberDTO]:
        """The active memberships of an object, owners first, then by start."""
        return (await self.members_by_object({apartment_id})).get(apartment_id, [])

    async def members_by_object(
        self, apartment_ids: Collection[uuid.UUID]
    ) -> dict[uuid.UUID, list[ObjectMemberDTO]]:
        """The active memberships of several objects in one query, each list sorted like
        object_members."""
        if not apartment_ids:
            return {}
        rows = await self.session.execute(
            select(
                ApartmentMembership.apartment_id,
                ApartmentMembership.id,
                ApartmentMembership.user_id,
                ApartmentMembership.relation_type,
                ApartmentMembership.started_at,
            )
            .join(User, User.id == ApartmentMembership.user_id)
            .where(
                ApartmentMembership.apartment_id.in_(apartment_ids),
                ACTIVE_MEMBERSHIP,
                User.is_active.is_(True),
            )
        )
        found: dict[uuid.UUID, list[ObjectMemberDTO]] = {}
        for apartment_id, mid, uid, rel, since in rows:
            found.setdefault(apartment_id, []).append(
                ObjectMemberDTO(membership_id=mid, user_id=uid, relation_type=rel, since=since)
            )
        for members in found.values():
            members.sort(key=lambda m: (_RELATION_ORDER[m.relation_type], m.since, m.membership_id))
        return found

    async def pending_request_ids(self) -> list[uuid.UUID]:
        """Every pending request of the installation (few: one per membership at most)."""
        return list(
            await self.session.scalars(
                select(MembershipEndRequest.id).where(
                    MembershipEndRequest.status == EndRequestStatus.PENDING
                )
            )
        )

    async def pending_by_membership(
        self, membership_ids: Collection[uuid.UUID]
    ) -> dict[uuid.UUID, uuid.UUID]:
        """The pending request of each of these memberships, if any."""
        if not membership_ids:
            return {}
        rows = await self.session.execute(
            select(MembershipEndRequest.membership_id, MembershipEndRequest.id).where(
                MembershipEndRequest.membership_id.in_(membership_ids),
                MembershipEndRequest.status == EndRequestStatus.PENDING,
            )
        )
        return {membership_id: request_id for membership_id, request_id in rows}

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

    # --- The log: restore and corrections (task O4c) ---------------------------------------------

    async def log_entry(self, log_id: uuid.UUID) -> LogEntryDTO | None:
        row = (
            await self.session.execute(
                select(MembershipLogEntry, User.is_active)
                .join(User, User.id == MembershipLogEntry.subject_user_id)
                .where(MembershipLogEntry.id == log_id)
            )
        ).first()
        return _entry(row[0], row[1]) if row else None

    async def log_page(
        self, building_id: uuid.UUID, apartment_id: uuid.UUID | None, limit: int, offset: int
    ) -> tuple[list[LogEntryDTO], int]:
        """The building's log, newest first, optionally for one object."""
        conditions = [MembershipLogEntry.building_id == building_id]
        if apartment_id is not None:
            conditions.append(MembershipLogEntry.apartment_id == apartment_id)
        total = await self.session.scalar(
            select(func.count(MembershipLogEntry.id)).where(*conditions)
        )
        rows = await self.session.execute(
            select(MembershipLogEntry, User.is_active)
            .join(User, User.id == MembershipLogEntry.subject_user_id)
            .where(*conditions)
            .order_by(MembershipLogEntry.created_at.desc(), MembershipLogEntry.id.desc())
            .limit(limit)
            .offset(offset)
        )
        return [_entry(e, active) for e, active in rows], int(total or 0)

    async def last_change(self, membership_id: uuid.UUID) -> LogEntryDTO | None:
        """The newest row that changed the membership's state or relation (the undo of a
        mistaken invitation needs it to be the OPENED or REOPENED row of that invitation)."""
        row = (
            await self.session.execute(
                select(MembershipLogEntry, User.is_active)
                .join(User, User.id == MembershipLogEntry.subject_user_id)
                .where(
                    MembershipLogEntry.membership_id == membership_id,
                    MembershipLogEntry.action.in_(
                        (*_MEMBERSHIP_STATE_ACTIONS, MembershipAction.RAISED)
                    ),
                )
                .order_by(MembershipLogEntry.created_at.desc(), MembershipLogEntry.id.desc())
                .limit(1)
            )
        ).first()
        return _entry(row[0], row[1]) if row else None

    async def last_end(self, membership_id: uuid.UUID) -> LogEntryDTO | None:
        """The newest end of a membership (ENDED, END_CONFIRMED or ACCOUNT_CLOSED), if no
        restore or reopening came after it."""
        row = (
            await self.session.execute(
                select(MembershipLogEntry, User.is_active)
                .join(User, User.id == MembershipLogEntry.subject_user_id)
                .where(
                    MembershipLogEntry.membership_id == membership_id,
                    MembershipLogEntry.action.in_(_MEMBERSHIP_STATE_ACTIONS),
                )
                .order_by(MembershipLogEntry.created_at.desc(), MembershipLogEntry.id.desc())
                .limit(1)
            )
        ).first()
        if row is None or row[0].action not in _END_ACTIONS:
            return None
        return _entry(row[0], row[1])

    async def restore(
        self,
        membership_id: uuid.UUID,
        *,
        end: LogEntryDTO,
        actor: uuid.UUID,
        actor_is_party: bool,
        now: datetime,
    ) -> bool:
        """Give an ended membership back with its original start and privacy mode (RESTORED,
        pointing at the end row); cancels a pending erasure. Under the people lock, so it never
        races the clean-up's erasure. False when the account is gone or it is active again."""
        await self.memberships.lock_people(end.building_id)
        membership = await self.session.get(
            ApartmentMembership, membership_id, with_for_update=True, populate_existing=True
        )
        user = await self.session.get(
            User, end.subject_user_id, with_for_update=True, populate_existing=True
        )
        if membership is None or user is None or not user.is_active:
            return False
        if membership.ended_at is None:
            return False
        membership.ended_at = None
        user.close_due_at = None
        if end.end_request_id is not None:
            request = await self.session.get(
                MembershipEndRequest, end.end_request_id, with_for_update=True
            )
            if request is not None and request.status == EndRequestStatus.CONFIRMED:
                request.status = EndRequestStatus.RESTORED
        await self.session.flush()
        await self.memberships.log_change(
            end.building_id,
            end.subject_user_id,
            MembershipAction.RESTORED,
            apartment_id=membership.apartment_id,
            membership_id=membership_id,
            relation_type=membership.relation_type,
            actor=actor,
            actor_is_party=actor_is_party,
            end_request_id=end.end_request_id,
            corrects_log_id=end.log_id,
            now=now,
        )
        return True

    async def correct(
        self, entry: LogEntryDTO, *, reason: EndReason, actor: uuid.UUID, now: datetime
    ) -> CorrectionDTO:
        """A new reason for an end row: written at once while the person's account exists,
        else a pending correction that a second board member confirms."""
        if entry.subject_active:
            await self._write_correction(entry, reason=reason, actor=actor, now=now)
            return CorrectionDTO(
                correction_id=None,
                log_id=entry.log_id,
                building_id=entry.building_id,
                apartment_id=entry.apartment_id,
                reason_code=reason,
                status=CorrectionStatus.CONFIRMED,
                proposed_by=actor,
            )
        correction = LogCorrection(
            building_id=entry.building_id,
            log_id=entry.log_id,
            reason_code=reason,
            proposed_by=actor,
            proposed_at=now,
            status=CorrectionStatus.PENDING,
        )
        self.session.add(correction)
        await self.session.flush()
        return _correction(correction, entry.apartment_id)

    async def correction(self, correction_id: uuid.UUID) -> CorrectionDTO | None:
        row = (
            await self.session.execute(
                select(LogCorrection, MembershipLogEntry.apartment_id)
                .join(MembershipLogEntry, MembershipLogEntry.id == LogCorrection.log_id)
                .where(LogCorrection.id == correction_id)
                .execution_options(populate_existing=True)
            )
        ).first()
        return _correction(row[0], row[1]) if row else None

    async def corrections(
        self, building_id: uuid.UUID, status: CorrectionStatus | None
    ) -> list[CorrectionDTO]:
        conditions = [LogCorrection.building_id == building_id]
        if status is not None:
            conditions.append(LogCorrection.status == status)
        rows = await self.session.execute(
            select(LogCorrection, MembershipLogEntry.apartment_id)
            .join(MembershipLogEntry, MembershipLogEntry.id == LogCorrection.log_id)
            .where(*conditions)
            .order_by(LogCorrection.proposed_at.desc(), LogCorrection.id)
        )
        return [_correction(c, a) for c, a in rows]

    async def decide_correction(
        self, correction_id: uuid.UUID, *, confirm: bool, actor: uuid.UUID, now: datetime
    ) -> bool:
        correction = await self.session.get(
            LogCorrection, correction_id, with_for_update=True, populate_existing=True
        )
        if correction is None or correction.status != CorrectionStatus.PENDING:
            return False
        correction.status = CorrectionStatus.CONFIRMED if confirm else CorrectionStatus.REJECTED
        correction.decided_by = actor
        correction.decided_at = now
        await self.session.flush()
        if confirm:
            entry = await self.log_entry(correction.log_id)
            assert entry is not None
            await self._write_correction(entry, reason=correction.reason_code, actor=actor, now=now)
        return True

    async def _write_correction(
        self, entry: LogEntryDTO, *, reason: EndReason, actor: uuid.UUID, now: datetime
    ) -> None:
        await self.memberships.log_change(
            entry.building_id,
            entry.subject_user_id,
            MembershipAction.CORRECTED,
            apartment_id=entry.apartment_id,
            membership_id=entry.membership_id,
            relation_type=entry.relation_type,
            actor=actor,
            reason=reason,
            end_request_id=entry.end_request_id,
            corrects_log_id=entry.log_id,
            now=now,
        )


_END_ACTIONS = frozenset(
    {MembershipAction.ENDED, MembershipAction.END_CONFIRMED, MembershipAction.ACCOUNT_CLOSED}
)
# The actions that change whether a membership is active (the newest one decides).
_MEMBERSHIP_STATE_ACTIONS = tuple(
    _END_ACTIONS | {MembershipAction.OPENED, MembershipAction.REOPENED, MembershipAction.RESTORED}
)


def _entry(entry: MembershipLogEntry, subject_active: bool) -> LogEntryDTO:
    return LogEntryDTO(
        log_id=entry.id,
        building_id=entry.building_id,
        apartment_id=entry.apartment_id,
        membership_id=entry.membership_id,
        subject_user_id=entry.subject_user_id,
        subject_active=subject_active,
        relation_type=entry.relation_type,
        building_role=entry.building_role,
        action=entry.action,
        actor_user_id=entry.actor_user_id,
        actor_is_party=entry.actor_is_party,
        reason_code=entry.reason_code,
        end_request_id=entry.end_request_id,
        corrects_log_id=entry.corrects_log_id,
        created_at=entry.created_at,
    )


def _correction(correction: LogCorrection, apartment_id: uuid.UUID | None) -> CorrectionDTO:
    return CorrectionDTO(
        correction_id=correction.id,
        log_id=correction.log_id,
        building_id=correction.building_id,
        apartment_id=apartment_id,
        reason_code=correction.reason_code,
        status=correction.status,
        proposed_by=correction.proposed_by,
    )
