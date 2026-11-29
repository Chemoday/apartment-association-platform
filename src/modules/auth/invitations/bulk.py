"""Invitations by list and from join requests (epic E13 R4a and R4c)."""

import uuid
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.config import Settings
from src.modules.auth.bulk import BulkListTooLong, ParsedRow, parse_bulk_list
from src.modules.auth.errors import bulk_list_too_long, forbidden, rate_limited
from src.modules.auth.invitations.store import InvitationStore, offered_locales
from src.modules.auth.models import AuthAttempt, AuthInvitation
from src.modules.auth.schemas import (
    AttemptKind,
    BulkInvitationReport,
    BulkInvitationRow,
    BulkRowOutcome,
    InvitationKind,
    InvitationStatus,
    InvitationView,
)
from src.modules.property.schemas import BuildingRole, CurrentUserDTO, Locale, ObjectRef
from src.modules.property.service import BuildingService, MembershipService

DAY = timedelta(hours=24)

# The building limit of bulk invitations (E13 R4a): this many per apartment in any 24 hours.
BULK_INVITATIONS_PER_APARTMENT_PER_DAY = 2


def _ref(row: ParsedRow) -> ObjectRef:
    """The object a valid bulk row names (its kind is known once the row has no outcome)."""
    assert row.apartment_number is not None and row.apartment_kind is not None
    return ObjectRef(row.apartment_kind, row.apartment_number)


class BulkInvitationService:
    """The chairman's lists of invitations and the join requests (epic E13 R4a, R4c)."""

    def __init__(self, session: AsyncSession, settings: Settings) -> None:
        self.session = session
        self.settings = settings
        self.store = InvitationStore(session, settings)
        self.buildings = BuildingService(session)
        self.memberships = MembershipService(session)

    async def bulk(
        self, caller: CurrentUserDTO, list_text: str, *, send: bool
    ) -> BulkInvitationReport:
        """The preview (send=False, changes nothing) or the send of a bulk list of owners. The
        send checks every row again and creates all READY rows in this transaction, or nothing
        (429) when the building limit does not allow them all."""
        if caller.building_role != BuildingRole.CHAIRMAN:
            raise forbidden()
        now = self.store.now()
        if send:
            await self.memberships.lock_people(caller.building_id)  # rows and limit stay put
        objects = await self.buildings.list_apartments(caller.building_id)
        # A number names an object only with its kind (epic E14); the limit counts every object.
        apartments = {ObjectRef(a.kind, a.number): a.id for a in objects}
        limit = BULK_INVITATIONS_PER_APARTMENT_PER_DAY * len(objects)
        try:
            parsed = parse_bulk_list(
                list_text, max_rows=limit, offered_locales=offered_locales(self.settings)
            )
        except BulkListTooLong:
            raise bulk_list_too_long() from None
        outcomes = await self._bulk_outcomes(caller, parsed, apartments, now)
        used = await self._bulk_used(caller.building_id, now)
        ready = [row for row, outcome in zip(parsed, outcomes, strict=True) if outcome is None]
        remaining = max(limit - len(used), 0)
        if send:
            self._check_bulk_limit(used, len(ready), limit, now)
            for row in ready:
                assert row.email is not None and row.apartment_number is not None
                await self.store.open(
                    caller,
                    kind=InvitationKind.OWNER,
                    email=row.email,
                    apartment_id=apartments[_ref(row)],
                    building_role=None,
                    locale=Locale(row.locale) if row.locale else None,
                    now=now,
                )
            self._record_bulk(caller.building_id, len(ready), now)
            await self.session.flush()
            remaining -= len(ready)
        done = BulkRowOutcome.INVITED if send else BulkRowOutcome.READY
        rows = [
            BulkInvitationRow(
                line=row.line,
                apartment_number=row.apartment_number,
                apartment_kind=row.apartment_kind,
                email=row.email,
                locale=row.locale,
                outcome=outcome or done,
            )
            for row, outcome in zip(parsed, outcomes, strict=True)
        ]
        counts: dict[BulkRowOutcome, int] = {}
        for row_view in rows:
            counts[row_view.outcome] = counts.get(row_view.outcome, 0) + 1
        return BulkInvitationReport(rows=rows, counts=counts, limit_remaining=remaining)

    async def _bulk_outcomes(
        self,
        caller: CurrentUserDTO,
        parsed: list[ParsedRow],
        apartments: dict[ObjectRef, uuid.UUID],
        now: datetime,
    ) -> list[BulkRowOutcome | None]:
        """The outcome of each row that is not READY, in the order of the contract."""
        emails = {row.email for row in parsed if row.outcome is None and row.email}
        open_rows = (
            list(
                await self.session.scalars(
                    select(AuthInvitation).where(
                        AuthInvitation.building_id == caller.building_id,
                        AuthInvitation.kind == InvitationKind.OWNER,
                        AuthInvitation.email.in_(emails),
                        AuthInvitation.accepted_at.is_(None),
                    )
                )
            )
            if emails
            else []
        )
        cache: dict[object, bool] = {}
        pending = {
            (invitation.email, invitation.apartment_id)
            for invitation in open_rows
            if await self.store.status(invitation, now, cache) == InvitationStatus.PENDING
        }
        seen: set[tuple[str, uuid.UUID]] = set()
        outcomes: list[BulkRowOutcome | None] = []
        for row in parsed:
            if row.outcome is not None:
                outcomes.append(row.outcome)
                continue
            assert row.email is not None and row.apartment_number is not None
            apartment_id = apartments.get(_ref(row))
            if apartment_id is None:
                outcomes.append(BulkRowOutcome.APARTMENT_NOT_FOUND)
            elif (row.email, apartment_id) in seen:
                outcomes.append(BulkRowOutcome.DUPLICATE_IN_LIST)
            elif (row.email, apartment_id) in pending:
                seen.add((row.email, apartment_id))
                outcomes.append(BulkRowOutcome.ALREADY_PENDING)
            else:
                seen.add((row.email, apartment_id))
                outcomes.append(None)
        return outcomes

    async def resend_expired(self, caller: CurrentUserDTO) -> tuple[int, int]:
        """Queue the expired OWNER and STAFF invitations of the building that still apply, oldest
        first, as many as the building limit still allows; returns (queued, left). 429 when it
        allows none."""
        if caller.building_role != BuildingRole.CHAIRMAN:
            raise forbidden()
        now = self.store.now()
        await self.memberships.lock_people(caller.building_id)
        rows = list(
            await self.session.scalars(
                select(AuthInvitation)
                .where(
                    AuthInvitation.building_id == caller.building_id,
                    AuthInvitation.kind.in_([InvitationKind.OWNER, InvitationKind.STAFF]),
                    AuthInvitation.accepted_at.is_(None),
                    AuthInvitation.expires_at <= now,
                )
                .order_by(AuthInvitation.created_at, AuthInvitation.id)
                .with_for_update()
            )
        )
        cache: dict[object, bool] = {}
        expired = [row for row in rows if await self.store.applies(row, cache)]
        apartments = len(await self.buildings.list_apartments(caller.building_id))
        limit = BULK_INVITATIONS_PER_APARTMENT_PER_DAY * apartments
        used = await self._bulk_used(caller.building_id, now)
        remaining = max(limit - len(used), 0)
        if expired and remaining == 0:
            self._check_bulk_limit(used, 1, limit, now)  # 429 until the oldest one ages out
        chosen = expired[:remaining]
        for invitation in chosen:
            await self.store.drop_links(invitation.id)
            self.store.queue(invitation, now)
        self._record_bulk(caller.building_id, len(chosen), now)
        await self.session.flush()
        return len(chosen), len(expired) - len(chosen)

    async def invite_from_join(
        self,
        caller: CurrentUserDTO,
        email: str,
        apartment_id: uuid.UUID,
        locale: Locale | None,
    ) -> InvitationView:
        """A confirmed join request (E13 R4c): an OWNER invitation by the confirming chairman,
        queued, counted against the building limit (429 leaves the request waiting). A pending
        OWNER invitation of that e-mail and apartment is resent instead: it keeps its inviter and
        takes the request's language."""
        now = self.store.now()
        await self.memberships.lock_people(caller.building_id)  # the caller's lock is re-entrant
        apartments = len(await self.buildings.list_apartments(caller.building_id))
        limit = BULK_INVITATIONS_PER_APARTMENT_PER_DAY * apartments
        self._check_bulk_limit(await self._bulk_used(caller.building_id, now), 1, limit, now)
        existing = await self.session.scalar(
            select(AuthInvitation)
            .where(
                AuthInvitation.building_id == caller.building_id,
                AuthInvitation.kind == InvitationKind.OWNER,
                AuthInvitation.email == email,
                AuthInvitation.apartment_id == apartment_id,
                AuthInvitation.accepted_at.is_(None),
            )
            .with_for_update()
        )
        if (
            existing is not None
            and await self.store.status(existing, now, {}) == InvitationStatus.PENDING
        ):
            invitation = existing
            await self.store.drop_links(invitation.id)
            self.store.queue(invitation, now)
            invitation.locale = locale
        else:
            invitation = await self.store.open(
                caller,
                kind=InvitationKind.OWNER,
                email=email,
                apartment_id=apartment_id,
                building_role=None,
                locale=locale,
                now=now,
            )
        self._record_bulk(caller.building_id, 1, now)
        await self.session.flush()
        return (await self.store.views([invitation], caller.id, now))[0]

    def _bulk_subject(self, building_id: uuid.UUID) -> str:
        return self.store.hash(f"building:{building_id}")

    async def _bulk_used(self, building_id: uuid.UUID, now: datetime) -> list[datetime]:
        """When each invitation counted against the building limit in the last 24 hours."""
        return list(
            await self.session.scalars(
                select(AuthAttempt.attempted_at)
                .where(
                    AuthAttempt.kind == AttemptKind.BULK_INVITATION,
                    AuthAttempt.subject_hash == self._bulk_subject(building_id),
                    AuthAttempt.attempted_at > now - DAY,
                )
                .order_by(AuthAttempt.attempted_at)
            )
        )

    @staticmethod
    def _check_bulk_limit(used: list[datetime], wanted: int, limit: int, now: datetime) -> None:
        """429 when `wanted` more do not fit; Retry-After is when enough old ones have aged out."""
        over = len(used) + wanted - limit
        if wanted == 0 or over <= 0:
            return
        if over > len(used):  # more than the whole limit: never fits (the bulk row cap prevents it)
            raise rate_limited(int(DAY.total_seconds()))
        raise rate_limited(max(int((used[over - 1] + DAY - now).total_seconds()), 1))

    def _record_bulk(self, building_id: uuid.UUID, count: int, now: datetime) -> None:
        subject = self._bulk_subject(building_id)
        self.session.add_all(
            AuthAttempt(
                kind=AttemptKind.BULK_INVITATION,
                subject_hash=subject,
                succeeded=True,
                attempted_at=now,
            )
            for _ in range(count)
        )
