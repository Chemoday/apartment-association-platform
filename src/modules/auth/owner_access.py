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
from src.modules.auth.access_mails import queue_access_mail, tell_other_owners
from src.modules.auth.errors import (
    actor_is_party,
    board_role_too_recent,
    end_request_not_found,
    end_request_pending,
    end_request_stale,
    forbidden,
    log_entry_not_found,
    membership_not_found,
    not_confirmable_yet,
    not_correctable,
    not_owner_access,
    not_restorable,
    not_undoable,
    proposer_not_allowed,
    restore_window_passed,
    undo_window_passed,
)
from src.modules.auth.invitations import InvitationService
from src.modules.auth.models import AccessMail
from src.modules.auth.policies import (
    BOARD_OF_ONE_WAIT,
    ERASURE_PAUSE,
    RESTORE_WINDOW,
    UNDO_WINDOW,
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
    EndRequestsPulse,
    EndRequestsResponse,
    EndRequestView,
    MailState,
    MembershipLogEntryView,
    MembershipLogResponse,
    ObjectMembersResponse,
    ObjectMemberView,
    RestoreResponse,
    UndoResponse,
)
from src.modules.property.schemas import (
    BOARD_ROLES,
    BoardMemberDTO,
    BuildingRole,
    ConfirmOutcome,
    CorrectionDTO,
    CorrectionStatus,
    CurrentUserDTO,
    EndReason,
    EndRequestDTO,
    EndRequestStatus,
    LogEntryDTO,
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
    PeopleService,
)

# Pending requests to end owner access are few (each waits for a second board member); a building
# with more counts `actionable` over the newest ones, as the list orders them (docs/API.md
# section 19).
PULSE_END_REQUESTS = 200


def _now() -> datetime:
    return datetime.now(UTC)


def _refused(rule: ActorRule) -> DomainError:
    if rule == ActorRule.ACTOR_IS_PARTY:
        return actor_is_party()
    if rule == ActorRule.PROPOSER_NOT_ALLOWED:
        return proposer_not_allowed()
    if rule == ActorRule.NOT_CONFIRMABLE_YET:
        return not_confirmable_yet()
    if rule == ActorRule.BOARD_ROLE_TOO_RECENT:
        return board_role_too_recent()
    return forbidden()


def _named(user_id: uuid.UUID | None, as_party: bool, board_ids: set[uuid.UUID]) -> bool:
    """The one rule of the log and the end requests (LOW 4): a board member who acted as one is
    named; one who acted as a party, or who has left the board since, shows by role."""
    return user_id in board_ids and not as_party


def _correction_view(correction: CorrectionDTO) -> CorrectionView:
    return CorrectionView(
        correction_id=correction.correction_id,
        log_id=correction.log_id,
        reason_code=correction.reason_code,
        status=correction.status,
    )


def _mail_state(mail: tuple[AccessMailOutcome, int] | None) -> MailState:
    """NOT_DUE before the e-mail is queued; SENDING while it was never tried (or waits for a
    working e-mail); RETRYING once an attempt did not get it out."""
    if mail is None:
        return MailState.NOT_DUE
    outcome, attempts = mail
    if outcome == AccessMailOutcome.SENT:
        return MailState.SENT
    if outcome == AccessMailOutcome.NO_ADDRESS:
        return MailState.NO_ADDRESS
    return MailState.RETRYING if attempts else MailState.SENDING


class OwnerAccessService:
    def __init__(self, session: AsyncSession, settings: Settings) -> None:
        self.session = session
        self.settings = settings
        self.requests = EndRequestService(session)
        self.memberships = MembershipService(session)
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
        by_membership = await self.requests.pending_by_membership(
            [m.membership_id for m in members]
        )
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
        # Every action decides under the people lock (re-entrant), on what stays put.
        await self.memberships.lock_people(caller.building_id)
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
            raise not_owner_access()
        if outcome == ProposeOutcome.PENDING_EXISTS:
            raise end_request_pending()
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
        await self.memberships.lock_people(caller.building_id)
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
            close_due = await self.memberships.schedule_close(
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
        await self.memberships.lock_people(caller.building_id)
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
        await self.memberships.lock_people(caller.building_id)
        request = await self._request(caller, request_id)
        if request.proposed_by != caller.id:
            raise forbidden()
        if not await self.requests.cancel(request_id, actor=caller.id, now=_now()):
            raise end_request_stale()
        return await self._view(caller, request_id)

    # --- The undo of a mistaken invitation (task O4e) -------------------------------------------

    async def undo_invitation(
        self, caller: CurrentUserDTO, membership_id: uuid.UUID
    ) -> UndoResponse:
        """The chairman whose invitation (or confirmed join code) opened this membership ends it
        alone within 72 hours, as WRONG_PERSON; never a tenant raised to owner. The person gets
        the second e-mail and an account left empty waits out the pause."""
        if caller.building_role != BuildingRole.CHAIRMAN:
            raise forbidden()
        now = _now()
        # Under the lock a second click finds the membership ended (MEMBERSHIP_NOT_FOUND).
        await self.memberships.lock_people(caller.building_id)
        membership = await PeopleService(self.session).membership_ref(membership_id)
        if membership is None or membership.building_id != caller.building_id:
            raise membership_not_found()
        change = await self.requests.last_change(membership_id)
        if change is None or change.action not in (
            MembershipAction.OPENED,
            MembershipAction.REOPENED,
        ):
            raise not_undoable()
        if change.actor_user_id != caller.id:
            raise forbidden()
        if now > change.created_at + UNDO_WINDOW:
            raise undo_window_passed()
        still_active = await self.memberships.end_membership(
            membership_id, actor=caller.id, reason=EndReason.WRONG_PERSON
        )
        await InvitationService(self.session, self.settings).drop_owner_invitations(
            membership.user_id, membership.apartment_id, caller.building_id
        )
        close_due = None
        if not still_active:
            close_due = await self.memberships.schedule_close(
                membership.user_id, now + ERASURE_PAUSE
            )
        await queue_access_mail(
            self.session,
            kind=AccessMailKind.ENDED,
            building_id=caller.building_id,
            user_id=membership.user_id,
            apartment_id=membership.apartment_id,
            close_due_at=close_due,
            now=now,
        )
        return UndoResponse(account_close_due_at=close_due)

    # --- Restore and corrections (task O4c) -----------------------------------------------------

    async def restore(self, caller: CurrentUserDTO, membership_id: uuid.UUID) -> RestoreResponse:
        """Within 14 days of an end someone else made, give the membership back with its start
        and privacy mode. A proposer under the rules restores it alone, never the person
        concerned; an owner's end of their own tenant is restored only by that owner while they
        still own the object. Restored owner access tells the object's other owners, like an
        added owner (they may have bought it meanwhile)."""
        now = _now()
        await self.memberships.lock_people(caller.building_id)
        place = await self.requests.object_of(membership_id)
        if place is None or place[1] != caller.building_id:
            raise membership_not_found()
        apartment_id = place[0]
        end = await self.requests.last_end(membership_id)
        if (
            end is None
            or end.action == MembershipAction.ACCOUNT_CLOSED
            or not end.subject_active
            or end.actor_user_id == end.subject_user_id  # given up by the person: not undone
        ):
            raise not_restorable()
        if now > end.created_at + RESTORE_WINDOW:
            raise restore_window_passed()
        if caller.id == end.subject_user_id:  # also a sole chairman: never their own access
            raise actor_is_party()
        people = PeopleService(self.session)
        actor_owns = end.actor_user_id is not None and await people.is_owner_of(
            end.actor_user_id, apartment_id
        )
        is_party = False
        if (
            end.relation_type == RelationType.TENANT
            and end.actor_is_party
            and (actor_owns or caller.id == end.actor_user_id)
        ):
            # An owner ended their own tenant: only that owner, while they still own the object.
            if caller.id != end.actor_user_id or not actor_owns:
                raise forbidden()
            is_party = True
        else:
            board = await self.requests.board_members(caller.building_id)
            parties = {m.user_id for m in await self.requests.object_members(apartment_id)}
            parties.add(end.subject_user_id)  # no longer a member, still the person concerned
            rule = proposer_rule(caller.id, board, parties, now)
            if rule not in (ActorRule.OK, ActorRule.OK_AS_PARTY):
                raise _refused(rule)
            is_party = rule == ActorRule.OK_AS_PARTY
        restored = await self.requests.restore(
            membership_id, end=end, actor=caller.id, actor_is_party=is_party, now=now
        )
        if not restored:
            raise not_restorable()
        if end.relation_type == RelationType.OWNER:
            await tell_other_owners(
                self.session,
                building_id=caller.building_id,
                apartment_id=apartment_id,
                new_owner=end.subject_user_id,
                now=now,
            )
        return RestoreResponse(membership_id=membership_id)

    async def correct(
        self, caller: CurrentUserDTO, log_id: uuid.UUID, reason: EndReason
    ) -> tuple[CorrectionView, bool]:
        """A new reason for an end row; returns the view and whether it is still pending (the
        person's account was erased: a second board member confirms)."""
        self._board_member(caller)
        await self.memberships.lock_people(caller.building_id)
        entry = await self.requests.log_entry(log_id)
        if entry is None or entry.building_id != caller.building_id:
            raise log_entry_not_found()
        if entry.action not in (MembershipAction.ENDED, MembershipAction.END_CONFIRMED):
            raise not_correctable()
        await self._not_a_party(caller, entry.apartment_id, entry.subject_user_id)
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
        await self.memberships.lock_people(caller.building_id)
        correction = await self.requests.correction(correction_id)
        if correction is None or correction.building_id != caller.building_id:
            raise log_entry_not_found()
        if correction.proposed_by == caller.id:
            raise forbidden()
        entry = await self.requests.log_entry(correction.log_id)
        subject = entry.subject_user_id if entry is not None else None
        await self._not_a_party(caller, correction.apartment_id, subject)
        if not await self.requests.decide_correction(
            correction_id, confirm=confirm, actor=caller.id, now=_now()
        ):
            raise end_request_stale()
        decided = await self.requests.correction(correction_id)
        assert decided is not None
        return _correction_view(decided)

    async def _not_a_party(
        self,
        caller: CurrentUserDTO,
        apartment_id: uuid.UUID | None,
        subject_user_id: uuid.UUID | None,
    ) -> None:
        """The members of the object are parties, and so is the person the row is about, also
        once their membership ended (RT-03: a board member removed from their own flat never
        corrects the reason of their own removal), as `restore` counts them."""
        if subject_user_id == caller.id:
            raise _refused(ActorRule.ACTOR_IS_PARTY)
        if apartment_id is None:
            return
        members = await self.requests.object_members(apartment_id)
        if any(m.user_id == caller.id for m in members):
            raise _refused(ActorRule.ACTOR_IS_PARTY)

    # --- Reading the log (task O5) --------------------------------------------------------------

    async def log(
        self,
        caller: CurrentUserDTO,
        apartment_id: uuid.UUID | None,
        limit: int,
        offset: int,
    ) -> MembershipLogResponse:
        """The board reads every change of people: subjects masked, acting board members by
        full name (the AGENTS.md exception of epic E16), anyone else by role. A board member who
        acted as a party (their own object, their own tenant) is shown by role too, so the name
        never tells which object a board member holds. A former board member shows by role."""
        self._board_member(caller)
        entries, total = await self.requests.log_page(
            caller.building_id, apartment_id, limit, offset
        )
        board_ids = {m.user_id for m in await self.requests.board_members(caller.building_id)}

        def named(entry: LogEntryDTO) -> bool:
            return _named(entry.actor_user_id, entry.actor_is_party, board_ids)

        names = await self.badges.get_named_author_badges(
            caller.building_id, {e.actor_user_id for e in entries if named(e)}
        )
        keys = [(e.subject_user_id, e.apartment_id) for e in entries]
        keys += [(a, e.apartment_id) for e in entries if (a := e.actor_user_id) is not None]
        masked = await self.badges.get_masked_author_badges(keys)
        labels = await self._labels(caller.building_id)

        def actor(entry: LogEntryDTO) -> str | None:
            if entry.actor_user_id is None:
                return None
            if named(entry):
                return names[entry.actor_user_id].display_label
            return masked[(entry.actor_user_id, entry.apartment_id)].role_badge.value.title()

        return MembershipLogResponse(
            entries=[
                MembershipLogEntryView(
                    log_id=e.log_id,
                    created_at=e.created_at,
                    action=e.action,
                    apartment_id=e.apartment_id,
                    apartment_label=labels.get(e.apartment_id) if e.apartment_id else None,
                    relation_type=e.relation_type,
                    subject_label=masked[(e.subject_user_id, e.apartment_id)].display_label,
                    actor=actor(e),
                    actor_is_party=e.actor_is_party,
                    reason_code=e.reason_code,
                    building_role=e.building_role,
                    end_request_id=e.end_request_id,
                    corrects_log_id=e.corrects_log_id,
                )
                for e in entries
            ],
            total=total,
        )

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

    async def _labels(self, building_id: uuid.UUID) -> dict[uuid.UUID, str]:
        """The object labels of the building, in one query."""
        return {
            a.id: object_label(a.kind, a.number)
            for a in await self.buildings.list_apartments(building_id)
        }

    async def _mails(
        self, request_ids: list[uuid.UUID]
    ) -> dict[tuple[uuid.UUID, AccessMailKind], tuple[AccessMailOutcome, int]]:
        if not request_ids:
            return {}
        rows = await self.session.execute(
            select(
                AccessMail.end_request_id, AccessMail.kind, AccessMail.outcome, AccessMail.attempts
            ).where(AccessMail.end_request_id.in_(request_ids))
        )
        return {
            (rid, kind): (outcome, attempts)
            for rid, kind, outcome, attempts in rows
            if rid is not None
        }

    @staticmethod
    def _done(mail: tuple[AccessMailOutcome, int] | None) -> bool:
        return mail is not None and mail[0] in (
            AccessMailOutcome.SENT,
            AccessMailOutcome.NO_ADDRESS,
        )

    async def proposal_mail_done(self, request_id: uuid.UUID) -> bool:
        mails = await self._mails([request_id])
        return self._done(mails.get((request_id, AccessMailKind.PROPOSED)))

    @staticmethod
    def _actions(
        caller: CurrentUserDTO,
        request: EndRequestDTO,
        board: list[BoardMemberDTO],
        parties: set[uuid.UUID],
        proposal_mail_done: bool,
        now: datetime,
    ) -> tuple[bool, bool]:
        """Whether the caller can confirm, and reject, the request now: the rules of the list
        and of the management pulse alike."""
        if request.status != EndRequestStatus.PENDING:
            return False, False
        can_confirm = (
            confirm_rule(
                caller.id,
                proposer=request.proposed_by,
                proposer_is_party=request.proposed_by_is_party,
                proposed_at=request.proposed_at,
                proposal_mail_done=proposal_mail_done,
                board=board,
                parties=parties,
                now=now,
            )
            == ActorRule.OK
        )
        can_reject = (
            reject_rule(caller.id, proposer=request.proposed_by, board=board, parties=parties)
            == ActorRule.OK
        )
        return can_confirm, can_reject

    async def pulse(self, caller: CurrentUserDTO) -> EndRequestsPulse:
        """For the management pulse (a board member): the pending requests, and those the caller
        can confirm or reject now. Counts only: no badge, label or name is built."""
        self._board_member(caller)
        now = _now()
        requests, total = await self.requests.list_requests(
            caller.building_id, EndRequestStatus.PENDING, PULSE_END_REQUESTS, 0
        )
        board = await self.requests.board_members(caller.building_id)
        mails = await self._mails([r.request_id for r in requests])
        members = await self.requests.members_by_object({r.apartment_id for r in requests})
        actionable = 0
        for request in requests:
            parties = {m.user_id for m in members.get(request.apartment_id, [])}
            done = self._done(mails.get((request.request_id, AccessMailKind.PROPOSED)))
            if any(self._actions(caller, request, board, parties, done, now)):
                actionable += 1
        return EndRequestsPulse(pending=total, actionable=actionable)

    async def _views(
        self,
        caller: CurrentUserDTO,
        requests: list[EndRequestDTO],
        board: list[BoardMemberDTO],
    ) -> list[EndRequestView]:
        now = _now()
        mails = await self._mails([r.request_id for r in requests])
        # The rule of the log (LOW 4): a board member who acted as board member is named; one who
        # acted as a party, or who left the board since, shows by role.
        board_ids = {m.user_id for m in board}

        def named(user_id: uuid.UUID, as_party: bool) -> bool:
            return _named(user_id, as_party, board_ids)

        names = await self.badges.get_named_author_badges(
            caller.building_id,
            {r.proposed_by for r in requests if named(r.proposed_by, r.proposed_by_is_party)}
            | {r.decided_by for r in requests if r.decided_by and named(r.decided_by, False)},
        )
        actors = [(r.proposed_by, r.apartment_id) for r in requests]
        actors += [(r.decided_by, r.apartment_id) for r in requests if r.decided_by]
        subjects = await self.badges.get_masked_author_badges(
            [(r.subject_user_id, r.apartment_id) for r in requests] + actors
        )

        def actor(user_id: uuid.UUID, apartment_id: uuid.UUID, as_party: bool) -> str:
            if named(user_id, as_party):
                return names[user_id].display_label
            return subjects[(user_id, apartment_id)].role_badge.value.title()

        labels = await self._labels(caller.building_id)
        members = await self.requests.members_by_object({r.apartment_id for r in requests})
        views = []
        for request in requests:
            parties = {m.user_id for m in members.get(request.apartment_id, [])}
            pending = request.status == EndRequestStatus.PENDING
            proposal = mails.get((request.request_id, AccessMailKind.PROPOSED))
            confirmed = mails.get((request.request_id, AccessMailKind.ENDED))
            can_confirm, can_reject = self._actions(
                caller, request, board, parties, self._done(proposal), now
            )
            alone = not other_confirmer_exists(
                request.proposed_by, board, parties, now, request.proposed_at
            )
            views.append(
                EndRequestView(
                    request_id=request.request_id,
                    membership_id=request.membership_id,
                    apartment_id=request.apartment_id,
                    apartment_label=labels[request.apartment_id],
                    subject_label=subjects[
                        (request.subject_user_id, request.apartment_id)
                    ].display_label,
                    reason_code=request.reason_code,
                    status=request.status,
                    proposed_by=actor(
                        request.proposed_by, request.apartment_id, request.proposed_by_is_party
                    ),
                    proposed_by_is_party=request.proposed_by_is_party,
                    proposed_at=request.proposed_at,
                    decided_by=actor(request.decided_by, request.apartment_id, False)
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
                        proposed=_mail_state(proposal), confirmed=_mail_state(confirmed)
                    ),
                )
            )
        return views
