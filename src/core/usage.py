"""Counters per UTC month of what the installation keeps no rows of (docs/SCHEMA.md section 6,
`core_usage_months`), and the counting of rows in a UTC month for the statistics `stats/1`
(docs/API.md section 17, docs/ARCHITECTURE.md section 19).

Counts only: a counter never carries an address, a text or a user.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, date, datetime
from enum import StrEnum

import structlog
from sqlalchemy import BigInteger, CheckConstraint, ColumnElement, Date, String, cast, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute, Mapped, mapped_column

from src.core.database import Base, varchar_enum
from src.core.domain_events import SessionFactory
from src.core.months import UtcMonth

logger = structlog.get_logger(__name__)


class UsageCounter(StrEnum):
    EMAIL_SENT = "EMAIL_SENT"
    EMAIL_FAILED = "EMAIL_FAILED"
    CHAT_MESSAGES = "CHAT_MESSAGES"


class UsageMonthRecord(Base):
    """One counter of one UTC month."""

    __tablename__ = "core_usage_months"
    __table_args__ = (
        CheckConstraint("EXTRACT(DAY FROM month) = 1", name="ck_core_usage_months_first_day"),
        CheckConstraint("value >= 0", name="ck_core_usage_months_value"),
    )

    # A new counter changes the check of this column in its own migration.
    counter: Mapped[UsageCounter] = mapped_column(
        varchar_enum(UsageCounter, "ck_core_usage_months_counter"), primary_key=True
    )
    month: Mapped[date] = mapped_column(Date, primary_key=True)
    value: Mapped[int] = mapped_column(BigInteger, nullable=False)


async def rows_in_month(
    session: AsyncSession,
    column: InstrumentedAttribute[datetime] | InstrumentedAttribute[datetime | None],
    month: UtcMonth,
    *where: ColumnElement[bool],
) -> int:
    """The rows whose time `column` falls in the month: a module counts its own table with it."""
    statement = select(func.count(column)).where(column >= month.start, column < month.end, *where)
    return int(await session.scalar(statement) or 0)


async def add_usage(
    session: AsyncSession, counter: UsageCounter, *, now: datetime, amount: int = 1
) -> None:
    """Add to a counter of the month of `now`, in the caller's transaction (no commit)."""
    statement = insert(UsageMonthRecord).values(
        counter=counter, month=UtcMonth.of(now).first_day, value=amount
    )
    await session.execute(
        statement.on_conflict_do_update(
            index_elements=[UsageMonthRecord.counter, UsageMonthRecord.month],
            set_={"value": UsageMonthRecord.value + amount},
        )
    )


async def usage_of_month(session: AsyncSession, month: UtcMonth) -> dict[UsageCounter, int]:
    """Every counter of the month, 0 for one never added to. Read as text: a counter of a newer
    release (a rollback keeps the newer schema) is skipped, never a failure."""
    rows = (
        await session.execute(
            select(cast(UsageMonthRecord.counter, String), UsageMonthRecord.value).where(
                UsageMonthRecord.month == month.first_day
            )
        )
    ).all()
    found = {counter: int(value) for counter, value in rows}
    return {counter: found.get(counter.value, 0) for counter in UsageCounter}


def _now() -> datetime:
    return datetime.now(UTC)


class EmailCounter:
    """Counts each attempt of the e-mail channel (`PluginRegistry.count_email`): accepted by the
    mail server or failed. Written in a short transaction of its own, after the attempt; a
    failure to count is logged and never reaches the sender."""

    def __init__(self, session_factory: Callable[[], SessionFactory]) -> None:
        # Read on every count, so tests can swap the factory after the app is built.
        self._session_factory = session_factory

    async def __call__(self, ok: bool) -> None:
        counter = UsageCounter.EMAIL_SENT if ok else UsageCounter.EMAIL_FAILED
        try:
            async with self._session_factory()() as session:
                await add_usage(session, counter, now=_now())
                await session.commit()
        except Exception:  # counting must never fail an e-mail
            logger.warning("email_count_failed", counter=counter.value, exc_info=True)
