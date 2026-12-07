"""The counts of module meters for the statistics stats/1 (docs/API.md section 17)."""

from sqlalchemy.ext.asyncio import AsyncSession

from src.core.months import UtcMonth
from src.core.usage import rows_in_month
from src.modules.meters.models import MeterReadingLog
from src.modules.meters.schemas import ReadingSource


async def usage_counts(session: AsyncSession, month: UtcMonth) -> dict[str, int]:
    """Readings entered by residents in the month, corrections included (a count, never who)."""
    readings = await rows_in_month(
        session,
        MeterReadingLog.changed_at,
        month,
        MeterReadingLog.source == ReadingSource.RESIDENT,
    )
    return {"readings_submitted": readings}
