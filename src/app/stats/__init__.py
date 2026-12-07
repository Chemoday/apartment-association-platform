"""The statistics of an installation, `stats/1` (docs/API.md section 17, docs/ARCHITECTURE.md
section 19): sizes, mail and translation volumes, the outbox, and counts of accounts and of
actions per UTC month.

Counts only. Each module counts its own rows through its public service; this file only puts
the numbers together, so it never reads a module's tables and never sees an id, an address or a
text.
"""

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.config import Settings
from src.core.domain_events import SessionFactory, outbox_counts
from src.core.months import UtcMonth
from src.core.usage import UsageCounter, usage_of_month
from src.modules.ai.service import translation_usage
from src.modules.auth.service import account_counts as auth_account_counts
from src.modules.communication.service import usage_counts as communication_usage
from src.modules.documents.service import usage_counts as documents_usage
from src.modules.files.service import LocalDisk, stored_file_count
from src.modules.files.service import usage_counts as files_usage
from src.modules.governance.service import usage_counts as governance_usage
from src.modules.issues.service import usage_counts as issues_usage
from src.modules.maintenance.service import usage_counts as maintenance_usage
from src.modules.meters.service import usage_counts as meters_usage
from src.modules.property.service import account_counts as property_account_counts

SCHEMA = "stats/1"

# The modules' own counts of a month; each names its own fields, never another module's.
MODULE_USAGE = (
    meters_usage,
    issues_usage,
    communication_usage,
    governance_usage,
    documents_usage,
    files_usage,
    maintenance_usage,
)


def _now() -> datetime:
    return datetime.now(UTC)


async def _month(session: AsyncSession, month: UtcMonth) -> dict[str, Any]:
    counters = await usage_of_month(session, month)
    usage = {"chat_messages": counters[UsageCounter.CHAT_MESSAGES]}
    for counts in MODULE_USAGE:
        module_counts = await counts(session, month)
        assert not usage.keys() & module_counts.keys(), "two modules count the same field"
        usage |= module_counts
    return {
        "month": month.label,
        "email": {
            "sent": counters[UsageCounter.EMAIL_SENT],
            "failed": counters[UsageCounter.EMAIL_FAILED],
        },
        "translation": await translation_usage(session, month),
        "usage": dict(sorted(usage.items())),
    }


async def collect_stats(
    session_factory: SessionFactory,
    settings: Settings,
    disk: LocalDisk,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """The object of `stats/1`. Read-only: one read transaction and a walk of the files
    directory, outside the event loop."""
    now = now or _now()
    current = UtcMonth.of(now)
    files_bytes = await asyncio.to_thread(disk.used_bytes)
    async with session_factory() as session:
        database_bytes = await session.scalar(
            select(func.pg_database_size(func.current_database()))
        )
        accounts = await property_account_counts(session) | await auth_account_counts(session, now)
        stats = {
            "schema": SCHEMA,
            "computed_at": now.astimezone(UTC).isoformat().replace("+00:00", "Z"),
            "database": {"bytes": int(database_bytes or 0)},
            "files": {"bytes": files_bytes, "count": await stored_file_count(session)},
            "accounts": accounts,
            "limits": {
                "translation_characters_per_month": settings.AI_TRANSLATION_CHARS_PER_MONTH or None
            },
            "last_24_hours": await outbox_counts(session, now - timedelta(hours=24)),
            "months": [
                await _month(session, current),
                await _month(session, current.previous()),
            ],
        }
    return stats
