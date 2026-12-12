"""A burst of sign-in link redemptions from one address, with real concurrent transactions (task
012, audit H-5): the per-address limit holds, as it does for issuing links and for passwords."""

import asyncio
import secrets

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from src.core.config import get_settings
from src.core.exceptions import DomainError
from src.modules.auth import links
from src.modules.auth.invitations import InvitationAcceptanceService
from src.modules.auth.links import LinkService

LIMIT = 3
PARALLEL = 8
ADDRESS = "198.51.100.7"


async def test_a_burst_of_redemptions_cannot_slip_past_the_address_limit(
    engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(links, "REDEEMS_PER_IP_PER_HOUR", LIMIT)
    lock_invitation_of = InvitationAcceptanceService.lock_invitation_of

    async def slow(self: InvitationAcceptanceService, token_hash: str) -> None:
        # After the limit was checked and before the attempt is recorded: without one lock per
        # address, every request of the burst reads the count before any records one.
        await asyncio.sleep(0.2)
        await lock_invitation_of(self, token_hash)

    monkeypatch.setattr(InvitationAcceptanceService, "lock_invitation_of", slow)

    async def redeem() -> str:
        async with AsyncSession(engine, expire_on_commit=False) as session:
            try:
                await LinkService(session, get_settings()).redeem(
                    secrets.token_urlsafe(32), ADDRESS, None
                )
            except DomainError as exc:
                await session.rollback()
                return exc.error_code
            await session.commit()
            return "SIGNED_IN"

    async with asyncio.timeout(30):
        outcomes = sorted(await asyncio.gather(*(redeem() for _ in range(PARALLEL))))

    assert outcomes == ["INVALID_LINK"] * LIMIT + ["RATE_LIMITED"] * (PARALLEL - LIMIT)
