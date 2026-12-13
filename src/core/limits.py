"""The sliding window of the per-account limits (docs/API.md section 0, "All limits")."""

from datetime import datetime, timedelta


def window_wait(times: list[datetime], limit: int, window: timedelta, now: datetime) -> int | None:
    """The seconds until a sliding window holds fewer than `limit` of `times` (the moments of the
    actions it counts, any order), or None when another one fits now."""
    recent = sorted(t for t in times if t > now - window)
    if len(recent) < limit:
        return None
    oldest_to_leave = recent[len(recent) - limit]
    return max(int((oldest_to_leave + window - now).total_seconds()) + 1, 1)
