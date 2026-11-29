"""The invitation queue's reads and writes (docs/ARCHITECTURE.md 4.9)."""

import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.config import Settings
from src.modules.auth.invitations.store import InvitationStore
from src.modules.auth.mail import AuthMail
from src.modules.auth.models import AuthAttempt, AuthInvitation
from src.modules.auth.policies import (
    INVITATION_MAX_FAILED_SENDS,
    INVITATION_RETRY_LAST,
    INVITATION_SEND_LEASE,
    INVITATION_TTL,
    INVITATION_UNAVAILABLE_RETRY,
    invitation_retry_delay,
)
from src.modules.auth.schemas import AttemptKind

# What the INVITATION_MAIL attempts of the queue's pacing count: the whole installation.
QUEUE_SUBJECT = "queue:invitation-mails"


@dataclass(frozen=True)
class QueuedMail:
    """A claimed e-mail of the invitation queue; `mail` holds the plain link, memory only."""

    invitation_id: uuid.UUID
    attempt: int
    failures: int  # refusals in a row before this attempt
    lease: datetime
    expires_at: datetime
    mail: AuthMail


class InvitationQueueService:
    """The queue worker's side: claim the due mails and record each send."""

    def __init__(self, session: AsyncSession, settings: Settings) -> None:
        self.session = session
        self.settings = settings
        self.store = InvitationStore(session, settings)

    async def claim_due(self, now: datetime, limit: int) -> tuple[list[QueuedMail], int]:
        """Step 1 of a queue tick: claim up to `limit` due e-mails under a lease and make their
        links; also how many due rows were looked at (a row that no longer applies is pushed back,
        not claimed). The caller commits, then sends with no transaction open."""
        rows = list(
            await self.session.scalars(
                select(AuthInvitation)
                .where(
                    AuthInvitation.send_due_at <= now,
                    AuthInvitation.accepted_at.is_(None),
                    AuthInvitation.expires_at > now,
                )
                .order_by(AuthInvitation.send_due_at, AuthInvitation.created_at)
                .limit(limit)
                .with_for_update(skip_locked=True)
            )
        )
        claimed = []
        cache: dict[object, bool] = {}
        for invitation in rows:
            if not await self.store.applies(invitation, cache):
                # It may apply again (a new chairman); never sent while it does not.
                invitation.send_due_at = now + INVITATION_RETRY_LAST
                continue
            invitation.send_attempts += 1
            invitation.send_due_at = now + INVITATION_SEND_LEASE
            expires_at = now + INVITATION_TTL
            token = await self.store.new_link(invitation, now, expires_at)
            place = await self.store.apartment_of(invitation)
            claimed.append(
                QueuedMail(
                    invitation_id=invitation.id,
                    attempt=invitation.send_attempts,
                    failures=invitation.send_failures,
                    lease=invitation.send_due_at,
                    expires_at=expires_at,
                    mail=await self.store.mail(invitation, place, token),
                )
            )
        await self.session.flush()
        return claimed, len(rows)

    async def record_send(self, queued: QueuedMail, *, outcome: str, now: datetime) -> bool:
        """Step 3: record one result ('sent', 'failed': the mail server refused or could not be
        reached, or 'unavailable': no working e-mail at all), fenced on the attempt and the lease,
        so a stale worker or a resend in between never gets overwritten. False when the row moved
        on. After INVITATION_MAX_FAILED_SENDS refusals in a row the queue gives up (FAILED)."""
        ok = outcome == "sent"
        values: dict[str, object]
        if ok:
            values = {
                "send_due_at": None,
                "send_failures": 0,
                "last_sent_at": now,
                "expires_at": queued.expires_at,
            }
        elif outcome == "unavailable":
            values = {"send_due_at": now + INVITATION_UNAVAILABLE_RETRY}
        else:
            failures = queued.failures + 1
            values = {
                "send_failures": failures,
                "send_due_at": None
                if failures >= INVITATION_MAX_FAILED_SENDS
                else now + invitation_retry_delay(failures),
            }
        if ok:  # the pacing counts e-mails that went out, whatever happens to the row
            self.session.add(
                AuthAttempt(
                    kind=AttemptKind.INVITATION_MAIL,
                    subject_hash=self.store.hash(QUEUE_SUBJECT),
                    succeeded=True,
                    attempted_at=now,
                )
            )
        result = await self.session.execute(
            update(AuthInvitation)
            .where(
                AuthInvitation.id == queued.invitation_id,
                AuthInvitation.send_attempts == queued.attempt,
                AuthInvitation.send_due_at == queued.lease,
                AuthInvitation.accepted_at.is_(None),
            )
            .values(**values)
            .execution_options(synchronize_session=False)
        )
        await self.session.flush()
        return bool(result.rowcount)
