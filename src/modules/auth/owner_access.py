"""Ending owner access with four eyes (epic E16, docs/API.md section 7, "Ending owner access";
docs/ARCHITECTURE.md 4.11). The rules of who may act are the pure functions of policies.py; the
data and the log rows are module property's (EndRequestService). Names of acting board members
appear only to the board; the person concerned is shown by the badge rules."""

import uuid
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.config import Settings
from src.core.exceptions import DomainError
from src.modules.auth.access_mails import queue_access_mail
from src.modules.auth.errors import forbidden, membership_not_found
from src.modules.auth.invitations import InvitationService
from src.modules.auth.models import AccessMail
from src.modules.auth.policies import (
    BOARD_OF_ONE_WAIT,
    ERASURE_PAUSE,
    RESTORE_WINDOW,
    ActorRule,
    confirm_rule,
    other_confirmer_exists,
    proposer_rule,
    reject_rule,
)
from src.modules.auth.schemas import (
    AccessMailKind,
    AccessMailOutcome,
    CorrectionsResponse,
    CorrectionView,
    EndRequestMails,
    EndRequestsResponse,
    EndRequestView,
    MailState,
    ObjectMembersResponse,
    ObjectMemberView,
    RestoreResponse,
)
from src.modules.property.schemas import (
    BOARD_ROLES,
    BoardMemberDTO,
    ConfirmOutcome,
    CorrectionDTO,
    CorrectionStatus,
    CurrentUserDTO,
    EndReason,
    EndRequestDTO,
    EndRequestStatus,
    MembershipAction,
    ProposeOutcome,
    RelationType,
    object_label,
)
from src.modules.property.service import (
    AuthorBadgeService,
    BuildingService,
    EndRequestService,
    MembershipService,
)


def _now() -> datetime:
    return datetime.now(UTC)


def _refused(rule: ActorRule) -> DomainError:
    if rule == ActorRule.ACTOR_IS_PARTY:
        return DomainError(
            403, "ACTOR_IS_PARTY", "You have this object yourself: another board member decides."
        )
    if rule == ActorRule.PROPOSER_NOT_ALLOWED:
        return DomainError(403, "PROPOSER_NOT_ALLOWED", "The chairman proposes this.")
    if rule == ActorRule.NOT_CONFIRMABLE_YET:
        return DomainError(
            409,
            "NOT_CONFIRMABLE_YET",
            "Another board member confirms this, or you once the wait is over.",
        )
    return forbidden()


def _not_restorable() -> DomainError:
    return DomainError(
        409, "NOT_RESTORABLE", "The membership is active, or the account was already erased."
    )


def _correction_view(correction: CorrectionDTO) -> CorrectionView:
    return CorrectionView(
        correction_id=correction.correction_id,
        log_id=correction.log_id,
        reason_code=correction.reason_code,
        status=correction.status,
    )


def end_request_not_found() -> DomainError:
    return DomainError(404, "END_REQUEST_NOT_FOUND", "No such end request.")


def end_request_stale() -> DomainError:
    return DomainError(409, "END_REQUEST_STALE", "The request is no longer pending; reload.")


_MAIL_STATES = {
    AccessMailOutcome.SENT: MailState.SENT,
    AccessMailOutcome.NO_ADDRESS: MailState.NO_ADDRESS,
    AccessMailOutcome.DUE: MailState.RETRYING,
}


class OwnerAccessService:
    def __init__(self, session: AsyncSession, settings: Settings) -> None:
        self.session = session
        self.settings = settings
        self.requests = EndRequestService(session)
        self.buildings = BuildingService(session)
        self.badges = AuthorBadgeService(session)

    # --- The list a proposer works from ----------------------------------------------------------

    async def members(
        self, caller: CurrentUserDTO, apartment_id: uuid.UUID
    ) -> ObjectMembersResponse:
        apartment = await self.buildings.apartment_ref(apartment_id)
        if apartment is None or apartment.building_id != caller.building_id:
            raise forbidden()
        members = await self.requests.object_members(apartment_id)
        board = await self.requests.board_members(caller.building_id)
        rule = proposer_rule(caller.id, board, {m.user_id for m in members}, _now())
        if rule not in (ActorRule.OK, ActorRule.OK_AS_PARTY):
            raise _refused(rule)
        badges = await self.badges.get_masked_author_badges(
            [(m.user_id, apartment_id) for m in members]
        )
        pending, _ = await self.requests.list_requests(
            caller.building_id, EndRequestStatus.PENDING, limit=500, offset=0
        )
        by_membership = {r.membership_id: r.request_id for r in pending}
        return ObjectMembersResponse(
            memberships=[
                ObjectMemberView(
                    membership_id=m.membership_id,
                    user_id=m.user_id,
                    relation_type=m.relation_type,
                    since=m.since,
                    display_label=badges[(m.user_id, apartment_id)].display_label,
                    pending_request_id=by_membership.get(m.membership_id),
                )
                for m in members
            ]
        )

    # --- Requests ------------------------------------------------------------------------------

    async def propose(
        self, caller: CurrentUserDTO, membership_id: uuid.UUID, reason: EndReason
    ) -> EndRequestView:
        now = _now()
        place = await self.requests.object_of(membership_id)
        if place is None or place[1] != caller.building_id:
            raise membership_not_found()
        members = await self.requests.object_members(place[0])
        board = await self.requests.board_members(caller.building_id)
        rule = proposer_rule(caller.id, board, {m.user_id for m in members}, now)
        if rule not in (ActorRule.OK, ActorRule.OK_AS_PARTY):
            raise _refused(rule)
        outcome, request = await self.requests.propose(
            membership_id,
            building_id=caller.building_id,
            reason=reason,
            proposed_by=caller.id,
            is_party=rule == ActorRule.OK_AS_PARTY,
            now=now,
        )
        if outcome == ProposeOutcome.NOT_FOUND:
            raise membership_not_found()
        if outcome == ProposeOutcome.NOT_OWNER:
            raise DomainError(
                409, "NOT_OWNER_ACCESS", "Only owner access needs a request; end it directly."
            )
        if outcome == ProposeOutcome.PENDING_EXISTS:
            raise DomainError(
                409, "END_REQUEST_PENDING", "A change is already pending for this person."
            )
        assert request is not None
        await queue_access_mail(
            self.session,
            kind=AccessMailKind.PROPOSED,
            building_id=caller.building_id,
            user_id=request.subject_user_id,
            apartment_id=request.apartment_id,
            end_request_id=request.request_id,
            now=now,
        )
        return (await self._views(caller, [request], board))[0]

    async def list_requests(
        self,
        caller: CurrentUserDTO,
        status: EndRequestStatus | None,
        limit: int,
        offset: int,
    ) -> EndRequestsResponse:
        self._board_member(caller)
        requests, total = await self.requests.list_requests(
            caller.building_id, status, limit, offset
        )
        board = await self.requests.board_members(caller.building_id)
        return EndRequestsResponse(requests=await self._views(caller, requests, board), total=total)

    async def confirm(self, caller: CurrentUserDTO, request_id: uuid.UUID) -> EndRequestView:
        """A second board member (or, in a board of one, the proposer after the wait) ends the
        owner access: pending owner invitations of the person for that object go, an account
        left empty is erased after the pause, and the person gets the second e-mail."""
        now = _now()
        request = await self._request(caller, request_id)
        if request.status != EndRequestStatus.PENDING:
            raise end_request_stale()
        board = await self.requests.board_members(caller.building_id)
        parties = {m.user_id for m in await self.requests.object_members(request.apartment_id)}
        rule = confirm_rule(
            caller.id,
            proposer=request.proposed_by,
            proposer_is_party=request.proposed_by_is_party,
            proposed_at=request.proposed_at,
            proposal_mail_done=await self.proposal_mail_done(request_id),
            board=board,
            parties=parties,
            now=now,
        )
        if rule != ActorRule.OK:
            raise _refused(rule)
        result = await self.requests.confirm(request_id, actor=caller.id, now=now)
        if result.outcome == ConfirmOutcome.STALE:
            raise end_request_stale()
        await InvitationService(self.session, self.settings).drop_owner_invitations(
            request.subject_user_id, request.apartment_id, caller.building_id
        )
        close_due = None
        if result.account_left_empty:
            close_due = await MembershipService(self.session).schedule_close(
                request.subject_user_id, now + ERASURE_PAUSE
            )
        await queue_access_mail(
            self.session,
            kind=AccessMailKind.ENDED,
            building_id=caller.building_id,
            user_id=request.subject_user_id,
            apartment_id=request.apartment_id,
            end_request_id=request_id,
            close_due_at=close_due,
            now=now,
        )
        return await self._view(caller, request_id)

    async def reject(self, caller: CurrentUserDTO, request_id: uuid.UUID) -> EndRequestView:
        request = await self._request(caller, request_id)
        board = await self.requests.board_members(caller.building_id)
        parties = {m.user_id for m in await self.requests.object_members(request.apartment_id)}
        rule = reject_rule(caller.id, proposer=request.proposed_by, board=board, parties=parties)
        if rule != ActorRule.OK:
            raise _refused(rule)
        if not await self.requests.reject(request_id, actor=caller.id, now=_now()):
            raise end_request_stale()
        return await self._view(caller, request_id)

    async def cancel(self, caller: CurrentUserDTO, request_id: uuid.UUID) -> EndRequestView:
        self._board_member(caller)
        request = await self._request(caller, request_id)
        if request.proposed_by != caller.id:
            raise forbidden()
        if not await self.requests.cancel(request_id, actor=caller.id, now=_now()):
            raise end_request_stale()
        return await self._view(caller, request_id)

    # --- Restore and corrections (task O4c) -----------------------------------------------------

    async def restore(self, caller: CurrentUserDTO, membership_id: uuid.UUID) -> RestoreResponse:
        """Within 14 days of an end, give the membership back with its start and privacy mode.
        A proposer under the rules restores it alone, except that an owner's end of their own
        tenant is restored only by that owner."""
        now = _now()
        place = await self.requests.object_of(membership_id)
        if place is None or place[1] != caller.building_id:
            raise membership_not_found()
        end = await self.requests.last_end(membership_id)
        if end is None or end.action == MembershipAction.ACCOUNT_CLOSED or not end.subject_active:
            raise _not_restorable()
        if now > end.created_at + RESTORE_WINDOW:
            raise DomainError(409, "RESTORE_WINDOW_PASSED", "More than 14 days have passed.")
        board = await self.requests.board_members(caller.building_id)
        is_party = False
        ended_by_owner = (
            end.relation_type == RelationType.TENANT
            and end.actor_user_id is not None
            and end.actor_user_id != end.subject_user_id
            and all(m.user_id != end.actor_user_id for m in board)
        )
        if ended_by_owner:
            if caller.id != end.actor_user_id:
                raise forbidden()
        else:
            parties = {m.user_id for m in await self.requests.object_members(place[0])}
            rule = proposer_rule(caller.id, board, parties, now)
            if rule not in (ActorRule.OK, ActorRule.OK_AS_PARTY):
                raise _refused(rule)
            is_party = rule == ActorRule.OK_AS_PARTY
        restored = await self.requests.restore(
            membership_id, end=end, actor=caller.id, actor_is_party=is_party, now=now
        )
        if not restored:
            raise _not_restorable()
        return RestoreResponse(membership_id=membership_id)

    async def correct(
        self, caller: CurrentUserDTO, log_id: uuid.UUID, reason: EndReason
    ) -> tuple[CorrectionView, bool]:
        """A new reason for an end row; returns the view and whether it is still pending (the
        person's account was erased: a second board member confirms)."""
        self._board_member(caller)
        entry = await self.requests.log_entry(log_id)
        if entry is None or entry.building_id != caller.building_id:
            raise DomainError(404, "LOG_ENTRY_NOT_FOUND", "No such log entry.")
        if entry.action not in (MembershipAction.ENDED, MembershipAction.END_CONFIRMED):
            raise DomainError(409, "NOT_CORRECTABLE", "Only the reason of an end is corrected.")
        await self._not_a_party(caller, entry.apartment_id)
        correction = await self.requests.correct(entry, reason=reason, actor=caller.id, now=_now())
        return _correction_view(correction), correction.status == CorrectionStatus.PENDING

    async def corrections(
        self, caller: CurrentUserDTO, status: CorrectionStatus | None
    ) -> CorrectionsResponse:
        self._board_member(caller)
        found = await self.requests.corrections(caller.building_id, status)
        return CorrectionsResponse(corrections=[_correction_view(c) for c in found])

    async def decide_correction(
        self, caller: CurrentUserDTO, correction_id: uuid.UUID, *, confirm: bool
    ) -> CorrectionView:
        """A second board member, neither the proposer nor a party, confirms or rejects."""
        self._board_member(caller)
        correction = await self.requests.correction(correction_id)
        if correction is None or correction.building_id != caller.building_id:
            raise DomainError(404, "LOG_ENTRY_NOT_FOUND", "No such correction.")
        if correction.proposed_by == caller.id:
            raise forbidden()
        await self._not_a_party(caller, correction.apartment_id)
        if not await self.requests.decide_correction(
            correction_id, confirm=confirm, actor=caller.id, now=_now()
        ):
            raise end_request_stale()
        decided = await self.requests.correction(correction_id)
        assert decided is not None
        return _correction_view(decided)

    async def _not_a_party(self, caller: CurrentUserDTO, apartment_id: uuid.UUID | None) -> None:
        if apartment_id is None:
            return
        members = await self.requests.object_members(apartment_id)
        if any(m.user_id == caller.id for m in members):
            raise _refused(ActorRule.ACTOR_IS_PARTY)

    # --- Views -----------------------------------------------------------------------------------

    @staticmethod
    def _board_member(caller: CurrentUserDTO) -> None:
        if caller.building_role not in BOARD_ROLES:
            raise forbidden()

    async def _request(self, caller: CurrentUserDTO, request_id: uuid.UUID) -> EndRequestDTO:
        request = await self.requests.get(request_id)
        if request is None or request.building_id != caller.building_id:
            raise end_request_not_found()
        return request

    async def _view(self, caller: CurrentUserDTO, request_id: uuid.UUID) -> EndRequestView:
        request = await self._request(caller, request_id)
        board = await self.requests.board_members(caller.building_id)
        return (await self._views(caller, [request], board))[0]

    async def _mails(
        self, request_ids: list[uuid.UUID]
    ) -> dict[tuple[uuid.UUID, AccessMailKind], AccessMailOutcome]:
        if not request_ids:
            return {}
        rows = await self.session.execute(
            select(AccessMail.end_request_id, AccessMail.kind, AccessMail.outcome).where(
                AccessMail.end_request_id.in_(request_ids)
            )
        )
        return {(rid, kind): outcome for rid, kind, outcome in rows if rid is not None}

    async def proposal_mail_done(self, request_id: uuid.UUID) -> bool:
        outcome = (await self._mails([request_id])).get((request_id, AccessMailKind.PROPOSED))
        return outcome in (AccessMailOutcome.SENT, AccessMailOutcome.NO_ADDRESS)

    async def _views(
        self,
        caller: CurrentUserDTO,
        requests: list[EndRequestDTO],
        board: list[BoardMemberDTO],
    ) -> list[EndRequestView]:
        now = _now()
        mails = await self._mails([r.request_id for r in requests])
        names = await self.badges.get_named_author_badges(
            caller.building_id,
            {r.proposed_by for r in requests} | {r.decided_by for r in requests if r.decided_by},
        )
        subjects = await self.badges.get_masked_author_badges(
            [(r.subject_user_id, r.apartment_id) for r in requests]
        )
        views = []
        for request in requests:
            apartment = await self.buildings.apartment_ref(request.apartment_id)
            assert apartment is not None
            parties = {m.user_id for m in await self.requests.object_members(request.apartment_id)}
            pending = request.status == EndRequestStatus.PENDING
            proposal = mails.get((request.request_id, AccessMailKind.PROPOSED))
            confirmed = mails.get((request.request_id, AccessMailKind.ENDED))
            mail_done = proposal in (AccessMailOutcome.SENT, AccessMailOutcome.NO_ADDRESS)
            can_confirm = pending and (
                confirm_rule(
                    caller.id,
                    proposer=request.proposed_by,
                    proposer_is_party=request.proposed_by_is_party,
                    proposed_at=request.proposed_at,
                    proposal_mail_done=mail_done,
                    board=board,
                    parties=parties,
                    now=now,
                )
                == ActorRule.OK
            )
            can_reject = pending and (
                reject_rule(caller.id, proposer=request.proposed_by, board=board, parties=parties)
                == ActorRule.OK
            )
            alone = not other_confirmer_exists(request.proposed_by, board, parties)
            views.append(
                EndRequestView(
                    request_id=request.request_id,
                    membership_id=request.membership_id,
                    apartment_id=request.apartment_id,
                    apartment_label=object_label(apartment.kind, apartment.number),
                    subject_label=subjects[
                        (request.subject_user_id, request.apartment_id)
                    ].display_label,
                    reason_code=request.reason_code,
                    status=request.status,
                    proposed_by=names[request.proposed_by].display_label,
                    proposed_by_is_party=request.proposed_by_is_party,
                    proposed_at=request.proposed_at,
                    decided_by=names[request.decided_by].display_label
                    if request.decided_by
                    else None,
                    decided_at=request.decided_at,
                    self_confirmable_from=(
                        request.proposed_at + BOARD_OF_ONE_WAIT if pending and alone else None
                    ),
                    can_confirm=can_confirm,
                    can_reject=can_reject,
                    can_cancel=pending and request.proposed_by == caller.id,
                    mails=EndRequestMails(
                        proposed=_MAIL_STATES.get(proposal, MailState.NOT_DUE)
                        if proposal
                        else MailState.NOT_DUE,
                        confirmed=_MAIL_STATES.get(confirmed, MailState.NOT_DUE)
                        if confirmed
                        else MailState.NOT_DUE,
                    ),
                )
            )
        return views
