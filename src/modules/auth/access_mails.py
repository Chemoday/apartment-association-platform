"""The e-mails of ending owner access (epic E16, docs/API.md section 7, docs/ARCHITECTURE.md 4.11).

Queued in auth_access_mails in the transaction of the change and sent by the invitation queue's
drain, with its batch, lease, send and hourly pacing: claim due rows under a lease (commit), then
send each with no transaction open and record the result right away. A failed send is tried again
on the invitation schedule (1, 5, 15 and 60 minutes, then every 3 hours) while the account still
has an address, never given up; demo mode without AUTH_MAIL_IN_DEMO and a missing e-mail plugin
wait without counting. The address is read at the moment of sending and never stored
or logged; logs carry the row id, the kind and the attempt only.
"""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

import structlog
from opentelemetry import metrics
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.config import Settings
from src.core.domain_events import SessionFactory
from src.modules.auth.mail import AuthMail, send_queued_mail
from src.modules.auth.models import AccessMail
from src.modules.auth.policies import (
    ACCESS_MAIL_RETENTION,
    BOARD_OF_ONE_WAIT,
    INVITATION_SEND_BATCH,
    INVITATION_SEND_LEASE,
    RESTORE_WINDOW,
    invitation_retry_delay,
)
from src.modules.auth.schemas import AccessMailKind, AccessMailOutcome
from src.modules.property.schemas import RelationType, object_label
from src.modules.property.service import (
    AudienceService,
    BuildingService,
    EndRequestService,
    PeopleService,
)
from src.plugins.registry import PluginRegistry

logger = structlog.get_logger(__name__)

_meter = metrics.get_meter(__name__)
access_mails = _meter.create_counter(
    "auth.access_mails",
    description="E-mails of ending owner access by outcome: sent, failed, no_address, "
    "not_allowed, no_channel",
)


def _now() -> datetime:
    return datetime.now(UTC)


async def queue_access_mail(
    session: AsyncSession,
    *,
    kind: AccessMailKind,
    building_id: uuid.UUID,
    user_id: uuid.UUID,
    apartment_id: uuid.UUID,
    now: datetime,
    end_request_id: uuid.UUID | None = None,
    close_due_at: datetime | None = None,
) -> None:
    session.add(
        AccessMail(
            building_id=building_id,
            kind=kind,
            user_id=user_id,
            apartment_id=apartment_id,
            end_request_id=end_request_id,
            close_due_at=close_due_at,
            due_at=now,
            attempts=0,
            outcome=AccessMailOutcome.DUE,
            created_at=now,
        )
    )
    await session.flush()


async def tell_other_owners(
    session: AsyncSession,
    *,
    building_id: uuid.UUID,
    apartment_id: uuid.UUID,
    new_owner: uuid.UUID,
    now: datetime,
) -> None:
    """The OWNER_ADDED e-mail, without names, to every other owner of the object: an owner added
    by an invitation or a join code, or owner access restored. In a sale it prompts the seller
    to end their own access; it is also the only signal of a co-owner added by one person."""
    for member in await EndRequestService(session).object_members(apartment_id):
        if member.relation_type == RelationType.OWNER and member.user_id != new_owner:
            await queue_access_mail(
                session,
                kind=AccessMailKind.OWNER_ADDED,
                building_id=building_id,
                user_id=member.user_id,
                apartment_id=apartment_id,
                now=now,
            )


@dataclass(frozen=True)
class _Claimed:
    mail_id: uuid.UUID
    kind: AccessMailKind
    user_id: uuid.UUID
    apartment_id: uuid.UUID
    close_due_at: datetime | None
    created_for: datetime  # the proposal or end time the dates in the text count from
    attempt: int


_KEYS = {
    AccessMailKind.PROPOSED: "owner_end_proposed",
    AccessMailKind.OWNER_ADDED: "owner_added",
}


def _date(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%d")


async def _compose(session: AsyncSession, settings: Settings, claimed: _Claimed) -> AuthMail | None:
    """The e-mail in the person's language, or None without an address."""
    contact = await AudienceService(session).get_delivery_contact(claimed.user_id)
    if contact is None:
        return None
    ref = await PeopleService(session).user_ref(claimed.user_id)
    apartment = await BuildingService(session).apartment_ref(claimed.apartment_id)
    if apartment is None:
        return None
    values = {"object": object_label(apartment.kind, apartment.number)}
    if claimed.kind == AccessMailKind.PROPOSED:
        key = _KEYS[claimed.kind]
        values["date"] = _date(claimed.created_for + BOARD_OF_ONE_WAIT)
    elif claimed.kind == AccessMailKind.ENDED:
        values["date"] = _date(claimed.created_for + RESTORE_WINDOW)
        if claimed.close_due_at is not None:
            key = "owner_end_ended_closing"
            values["close_date"] = _date(claimed.close_due_at)
        else:
            key = "owner_end_ended"
    else:
        key = _KEYS[claimed.kind]
    locale = (ref.locale if ref else None) or settings.DEFAULT_LOCALE
    return AuthMail(
        email=contact.email, kind=key, link=settings.PUBLIC_BASE_URL, texts={locale: values}
    )


async def _claim(session: AsyncSession, now: datetime, limit: int) -> list[_Claimed]:
    rows = list(
        await session.scalars(
            select(AccessMail)
            .where(AccessMail.outcome == AccessMailOutcome.DUE, AccessMail.due_at <= now)
            .order_by(AccessMail.due_at)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
    )
    claimed = []
    for row in rows:
        row.attempts += 1
        row.due_at = now + INVITATION_SEND_LEASE
        claimed.append(
            _Claimed(
                mail_id=row.id,
                kind=row.kind,
                user_id=row.user_id,
                apartment_id=row.apartment_id,
                close_due_at=row.close_due_at,
                created_for=row.created_at,
                attempt=row.attempts,
            )
        )
    await session.flush()
    return claimed


async def _record(session: AsyncSession, claimed: _Claimed, outcome: str, now: datetime) -> None:
    values: dict = {}
    if outcome == "sent":
        values = {"outcome": AccessMailOutcome.SENT, "sent_at": now}
    elif outcome in ("no_address", "no_channel", "not_allowed"):
        # Nobody can be told by e-mail: the person has no address, or this installation sends no
        # e-mail (no plugin, or demo mode without AUTH_MAIL_IN_DEMO). An access e-mail is for now
        # or never, and a confirmation waits for it (task 017): it is recorded as not sendable.
        values = {"outcome": AccessMailOutcome.NO_ADDRESS}
    else:  # failed: the mail server refused or did not answer; retried later
        values = {"due_at": now + invitation_retry_delay(claimed.attempt)}
    await session.execute(
        update(AccessMail)
        .where(AccessMail.id == claimed.mail_id, AccessMail.attempts == claimed.attempt)
        .values(**values)
        .execution_options(synchronize_session=False)
    )


async def access_mail_tick(
    session_factory: SessionFactory,
    plugins: PluginRegistry,
    settings: Settings,
    *,
    limit: int = INVITATION_SEND_BATCH,
) -> int:
    """Claim, send and record one batch of at most `limit` (what the pacing allows); returns how
    many rows it claimed."""
    now = _now()
    async with session_factory() as session:
        claimed = await _claim(session, now, limit)
        await session.commit()
    for item in claimed:
        async with session_factory() as session:
            mail = await _compose(session, settings, item)
        outcome = "no_address" if mail is None else await send_queued_mail(plugins, settings, mail)
        async with session_factory() as session:
            await _record(session, item, outcome, _now())
            await session.commit()
        access_mails.add(1, {"outcome": outcome})
        log = logger.info if outcome != "failed" else logger.warning
        log(
            "auth_access_mail",
            mail_id=str(item.mail_id),
            kind=item.kind.value,
            attempt=item.attempt,
            outcome=outcome,
        )
    return len(claimed)


async def delete_old_access_mails(session: AsyncSession, now: datetime) -> int:
    """The clean-up: e-mails that went out or found no address more than 90 days ago, unless their
    request is still pending (its board view and the board-of-one wait read the first e-mail)."""
    pending = await EndRequestService(session).pending_request_ids()
    conditions = [
        AccessMail.outcome != AccessMailOutcome.DUE,
        func.coalesce(AccessMail.sent_at, AccessMail.created_at) < now - ACCESS_MAIL_RETENTION,
    ]
    if pending:
        conditions.append(
            or_(AccessMail.end_request_id.is_(None), AccessMail.end_request_id.not_in(pending))
        )
    result = await session.execute(
        delete(AccessMail).where(*conditions).execution_options(synchronize_session=False)
    )
    return result.rowcount or 0  # type: ignore[attr-defined]
