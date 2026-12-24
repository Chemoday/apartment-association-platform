"""Pure meter-reading rules on Decimal (no database access; unit-tested directly).

Rules: docs/ROADMAP_MVP.md, section C "Two-Step Anomaly Confirmation".
"""

import calendar
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, localcontext
from enum import StrEnum
from zoneinfo import ZoneInfo

from src.modules.meters.schemas import (
    METER_PRECISION,
    PeriodStatus,
    PreviousOrigin,
    ReadingSource,
    SubmissionStatus,
    canonical_meter_value,
)

ANOMALY_AVERAGE_FACTOR = Decimal(3)
ROLLING_WINDOW = 3  # "3-month average": the last three period deltas


class ReadingCheckStatus(StrEnum):
    OK = "OK"
    ERR_BELOW_PREV = "ERR_BELOW_PREV"
    WARN_STEP_1 = "WARN_STEP_1"
    WARN_STEP_2 = "WARN_STEP_2"


@dataclass(frozen=True)
class ReadingCheck:
    status: ReadingCheckStatus
    consumption_delta: Decimal
    is_anomaly: bool

    @property
    def is_anomaly_confirmed(self) -> bool:
        """True only for an anomalous delta the user confirmed twice (saved with the flag)."""
        return self.status == ReadingCheckStatus.OK and self.is_anomaly

    @property
    def required_confirmation_level(self) -> int | None:
        """The confirmation_level the client must send next, for the 409 payload."""
        return {ReadingCheckStatus.WARN_STEP_1: 1, ReadingCheckStatus.WARN_STEP_2: 2}.get(
            self.status
        )


def _require_decimal(name: str, value: object) -> Decimal:
    # Guardrail: floats never enter meter arithmetic (AGENTS.md, "Precision").
    if not isinstance(value, Decimal):
        raise TypeError(f"{name} must be a Decimal, got {type(value).__name__}")
    if not value.is_finite():
        raise ValueError(f"{name} must be finite")
    return canonical_meter_value(value)


def is_anomalous_delta(delta: Decimal, max_delta: Decimal, avg_delta: Decimal) -> bool:
    """Strictly above the meter limit, or above 3x the historical average when one exists."""
    if delta > max_delta:
        return True
    return avg_delta > 0 and delta > ANOMALY_AVERAGE_FACTOR * avg_delta


def validate_reading_delta(
    prev_value: Decimal,
    new_value: Decimal,
    max_delta: Decimal,
    avg_delta: Decimal,
    confirmation_level: int,
) -> ReadingCheck:
    """Decide what happens to a submitted reading.

    - new < prev                         -> ERR_BELOW_PREV (at any confirmation level)
    - normal delta                       -> OK
    - anomalous delta, confirmation 0    -> WARN_STEP_1 (popup #1)
    - anomalous delta, confirmation 1    -> WARN_STEP_2 (popup #2)
    - anomalous delta, confirmation >= 2 -> OK, is_anomaly_confirmed=True
    """
    prev_value = _require_decimal("prev_value", prev_value)
    new_value = _require_decimal("new_value", new_value)
    max_delta = _require_decimal("max_delta", max_delta)
    avg_delta = _require_decimal("avg_delta", avg_delta)
    if confirmation_level < 0:
        raise ValueError("confirmation_level must be >= 0")

    delta = canonical_meter_value(new_value - prev_value)
    if delta < 0:
        return ReadingCheck(ReadingCheckStatus.ERR_BELOW_PREV, delta, is_anomaly=False)
    if not is_anomalous_delta(delta, max_delta, avg_delta):
        return ReadingCheck(ReadingCheckStatus.OK, delta, is_anomaly=False)
    if confirmation_level == 0:
        return ReadingCheck(ReadingCheckStatus.WARN_STEP_1, delta, is_anomaly=True)
    if confirmation_level == 1:
        return ReadingCheck(ReadingCheckStatus.WARN_STEP_2, delta, is_anomaly=True)
    return ReadingCheck(ReadingCheckStatus.OK, delta, is_anomaly=True)


def calculate_rolling_average_delta(
    historical_deltas: Sequence[Decimal], default_delta: Decimal
) -> Decimal:
    """Mean of the last ROLLING_WINDOW period deltas (chronological order, oldest first).

    Negative deltas inside the window are correction artefacts and are dropped; the window never
    reaches further back. Without usable deltas the caller's default applies (see
    docs/ROADMAP_MVP.md for which readings count as history). Rounded half-up to 0.001.
    """
    default_delta = _require_decimal("default_delta", default_delta)
    average = rolling_average_delta(historical_deltas)
    return default_delta if average is None else average


def rolling_average_delta(historical_deltas: Sequence[Decimal]) -> Decimal | None:
    """The same mean as calculate_rolling_average_delta, or None without usable deltas."""
    checked = [_require_decimal("historical delta", delta) for delta in historical_deltas]
    usable = [delta for delta in checked[-ROLLING_WINDOW:] if delta >= 0]
    if not usable:
        return None
    average = sum(usable, start=Decimal(0)) / len(usable)
    return canonical_meter_value(average.quantize(METER_PRECISION, rounding=ROUND_HALF_UP))


# --- Consumption per month (docs/API.md section 3) ----------------------------------------------

AREA_RATE_PRECISION = Decimal("0.0001")  # consumption per m2: 4 decimals
_CONSUMPTION_DIGITS = 60  # any building's sums and areas, far beyond NUMERIC(12, 3)


def total_consumption(deltas: Iterable[Decimal]) -> Decimal:
    """The exact sum of consumption deltas with 3 decimals (never -0)."""
    with localcontext() as context:
        context.prec = _CONSUMPTION_DIGITS
        total = sum((_require_decimal("delta", delta) for delta in deltas), start=Decimal("0.000"))
    return canonical_meter_value(total.quantize(METER_PRECISION))


def average_per_apartment(total: Decimal, apartments: int) -> Decimal | None:
    """The total over the apartments that have a reading, 3 decimals rounded half up."""
    if apartments <= 0:
        return None
    with localcontext() as context:
        context.prec = _CONSUMPTION_DIGITS
        average = (_require_decimal("total", total) / apartments).quantize(
            METER_PRECISION, rounding=ROUND_HALF_UP
        )
    return canonical_meter_value(average)


def consumption_per_area(total: Decimal, area_m2: Decimal) -> Decimal | None:
    """The total per m2 of the counted apartments, 4 decimals rounded half up; None without area."""
    area_m2 = _require_decimal("area_m2", area_m2)
    if area_m2 <= 0:
        return None
    with localcontext() as context:
        context.prec = _CONSUMPTION_DIGITS
        rate = (_require_decimal("total", total) / area_m2).quantize(
            AREA_RATE_PRECISION, rounding=ROUND_HALF_UP
        )
    return rate.copy_abs() if rate.is_zero() else rate


# --- Period state machine ------------------------------------------------------------------------

PERIOD_TRANSITIONS: dict[PeriodStatus, frozenset[PeriodStatus]] = {
    PeriodStatus.OPEN_FOR_RESIDENTS: frozenset({PeriodStatus.REVIEW_BY_BOARD}),
    PeriodStatus.REVIEW_BY_BOARD: frozenset({PeriodStatus.OPEN_FOR_RESIDENTS, PeriodStatus.LOCKED}),
    # Reopen before invoices are sent; never straight back to residents.
    PeriodStatus.LOCKED: frozenset({PeriodStatus.REVIEW_BY_BOARD}),
}


def can_transition_period(current: PeriodStatus, target: PeriodStatus) -> bool:
    return target in PERIOD_TRANSITIONS[PeriodStatus(current)]


# --- Matrix statuses -----------------------------------------------------------------------------

# Most urgent first: what the chairman must look at before an apartment counts as done.
_URGENCY = (
    SubmissionStatus.MISSING,
    SubmissionStatus.ANOMALY_CONFIRMED,
    SubmissionStatus.AUTO_ESTIMATED,
    SubmissionStatus.SUBMITTED,
)


def meter_submission_status(
    source: ReadingSource | None, is_anomaly_confirmed: bool
) -> SubmissionStatus:
    """Status of one meter in a period; source None means there is no reading."""
    if source is None:
        return SubmissionStatus.MISSING
    if is_anomaly_confirmed:
        return SubmissionStatus.ANOMALY_CONFIRMED
    if source == ReadingSource.AUTO_ESTIMATED:
        return SubmissionStatus.AUTO_ESTIMATED
    return SubmissionStatus.SUBMITTED


def apartment_submission_status(meter_statuses: Iterable[SubmissionStatus]) -> SubmissionStatus:
    """The most urgent status among the apartment's meters."""
    statuses = set(meter_statuses)
    return next((status for status in _URGENCY if status in statuses), SubmissionStatus.MISSING)


def period_due_date(period_code: str, deadline_day: int, timezone: str) -> datetime:
    """End of the local deadline day in the month after the period, in UTC.

    "2026-10" with day 4 in Europe/Tallinn is 2026-11-04 23:59:59 local = 21:59:59 UTC
    (docs/SCHEMA.md, meters_periods.due_date).
    """
    year, month = (int(part) for part in next_period_code(period_code).split("-"))
    # A day past the month's end is its last day (the column has no range check).
    day = min(deadline_day, calendar.monthrange(year, month)[1])
    local = datetime(year, month, day, 23, 59, 59, tzinfo=ZoneInfo(timezone))
    return local.astimezone(UTC)


# --- Which month a resident's reading belongs to (docs/API.md section 2) ------------------------


def period_code_of(day: date) -> str:
    return f"{day.year:04d}-{day.month:02d}"


def next_period_code(period_code: str) -> str:
    year, month = (int(part) for part in period_code.split("-"))
    return f"{year + 1:04d}-01" if month == 12 else f"{year:04d}-{month + 1:02d}"


def previous_period_code(period_code: str) -> str:
    year, month = (int(part) for part in period_code.split("-"))
    return f"{year - 1:04d}-12" if month == 1 else f"{year:04d}-{month - 1:02d}"


def first_visible_period(since: datetime, timezone: ZoneInfo) -> str:
    """The first period a member sees (epic E16, decision 9): the month before the month their
    membership started, in the installation's time zone (the handover reading)."""
    return previous_period_code(period_code_of(since.astimezone(timezone).date()))


@dataclass(frozen=True)
class PreviousPeriod:
    """The state of the month before the current one, as the rule needs it."""

    status: PeriodStatus
    due_date: datetime


@dataclass(frozen=True)
class SubmissionTarget:
    period_code: str
    final: bool  # a late reading for the previous month; the resident cannot change it afterwards


def submission_target(
    now: datetime,
    timezone: ZoneInfo,
    previous: PreviousPeriod | None,
    has_previous_reading: bool,
) -> SubmissionTarget:
    """The period a resident's next reading of one meter goes to.

    `previous` is the period of the month before the current local month (None if it does not
    exist); `has_previous_reading` is true when the meter has a reading for it (an estimate does
    not count) or for any later period. Until the previous month's due date, a meter without
    such a reading submits for the previous month, and that reading is final for the resident.
    """
    current = period_code_of(now.astimezone(timezone).date())
    if (
        previous is not None
        and previous.status == PeriodStatus.OPEN_FOR_RESIDENTS
        and now <= previous.due_date
        and not has_previous_reading
    ):
        return SubmissionTarget(previous_period_code(current), final=True)
    return SubmissionTarget(current, final=False)


def reading_start(
    known: tuple[Decimal, PreviousOrigin] | None,
    *,
    value: Decimal,
    given: Decimal | None,
    drops_given: bool,
    kept: Decimal | None,
) -> tuple[Decimal, PreviousOrigin] | None:
    """Where a reading's consumption starts, as (previous value, its origin).

    `known` is the meter's own start (its latest earlier reading or its initial value), None for
    a meter without a start (epic E13 R3b). Such a meter starts at the reading of the last bill
    when one is `given`, else at the bill's reading `kept` by the reading being corrected (a
    correction that leaves it out keeps it; only an explicit null, `drops_given`, drops it:
    owner, 2026-11-21), else at the reading itself (no consumption, so no anomaly check).
    None: a previous value was given for a meter that has a start (PREVIOUS_VALUE_NOT_ALLOWED).
    """
    if known is not None:
        return None if given is not None else known
    if given is not None:
        return given, PreviousOrigin.SUBMITTED
    if not drops_given and kept is not None:
        return kept, PreviousOrigin.SUBMITTED
    return value, PreviousOrigin.START


# A resident changes one reading at most this often a day (task 018, DOS-06): every change is an
# undeletable log row. Board corrections are never limited.
READING_CHANGES_PER_METER_PER_DAY = 10
CHANGES_WINDOW = timedelta(days=1)
