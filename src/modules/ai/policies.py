"""Pure rules of the AI layer: the windows of the quotas and how long to wait (no I/O)."""

import math
from datetime import UTC, date, datetime, timedelta

from src.modules.ai.schemas import QuotaReason


def hour_start(now: datetime) -> datetime:
    return now.astimezone(UTC).replace(minute=0, second=0, microsecond=0)


def day_start(now: datetime) -> datetime:
    return hour_start(now).replace(hour=0)


def month_start(now: datetime) -> date:
    return now.astimezone(UTC).date().replace(day=1)


def next_month_start(now: datetime) -> datetime:
    first = month_start(now)
    following = (
        date(first.year + 1, 1, 1)
        if first.month == 12
        else first.replace(day=28) + timedelta(days=4)
    )
    return datetime.combine(following.replace(day=1), datetime.min.time(), tzinfo=UTC)


def seconds_until(moment: datetime, now: datetime) -> int:
    """Whole seconds until `moment`, at least 1 (the Retry-After of a quota)."""
    return max(1, math.ceil((moment - now).total_seconds()))


def wait_for(reason: QuotaReason, now: datetime) -> int:
    """Seconds until the quota named by `reason` starts again."""
    if reason is QuotaReason.USER_HOURLY:
        return seconds_until(hour_start(now) + timedelta(hours=1), now)
    if reason is QuotaReason.USER_DAILY:
        return seconds_until(day_start(now) + timedelta(days=1), now)
    return seconds_until(next_month_start(now), now)
