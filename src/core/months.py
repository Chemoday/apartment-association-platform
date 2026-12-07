"""The UTC month every count of the statistics `stats/1` is about, and the month of the AI
quota (docs/ARCHITECTURE.md section 19). A pure value: no database, no I/O."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime


@dataclass(frozen=True)
class UtcMonth:
    """A UTC month: counts are of `start <= time < end`."""

    start: datetime
    end: datetime

    @classmethod
    def of(cls, moment: datetime) -> UtcMonth:
        first = moment.astimezone(UTC).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        return cls(start=first, end=_shift(first, 1))

    def previous(self) -> UtcMonth:
        return UtcMonth(start=_shift(self.start, -1), end=self.start)

    @property
    def first_day(self) -> date:
        return self.start.date()

    @property
    def label(self) -> str:
        return f"{self.start.year:04d}-{self.start.month:02d}"


def _shift(first: datetime, months: int) -> datetime:
    """The first instant of the month `months` away from the month that `first` starts."""
    year, month = divmod(first.year * 12 + first.month - 1 + months, 12)
    return first.replace(year=year, month=month + 1)
