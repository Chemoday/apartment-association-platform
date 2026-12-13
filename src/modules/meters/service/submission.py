"""Submitting a reading (docs/API.md section 3): the checks, the locks and the audit row."""

import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import NamedTuple

from opentelemetry import trace
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.event_bus import EventOutbox
from src.core.exceptions import DomainError, not_found, rate_limited
from src.core.limits import window_wait
from src.modules.meters.models import MeterDevice, MeterReading, MeterReadingLog, ReadingPeriod
from src.modules.meters.policies import (
    CHANGES_WINDOW,
    READING_CHANGES_PER_METER_PER_DAY,
    ReadingCheckStatus,
    SubmissionTarget,
    calculate_rolling_average_delta,
    reading_start,
    rolling_average_delta,
    validate_reading_delta,
)
from src.modules.meters.schemas import (
    MeterUnit,
    PeriodStatus,
    PreviousOrigin,
    ReadingResponse,
    ReadingSource,
    ReadingSubmitRequest,
)
from src.modules.meters.service.common import (
    NO_HISTORY_AVERAGE,
    STAFF_VIEW_ROLES,
    first_period_for,
)
from src.modules.meters.service.store import ReadingStore
from src.modules.property.schemas import BILLING_ROLES, ApartmentMembershipDTO, CurrentUserDTO

OVERRIDE_ROLES = BILLING_ROLES

tracer = trace.get_tracer(__name__)


class _ReadingState(NamedTuple):
    """What a submission writes into a reading; equal states mean nothing would change."""

    value: Decimal
    previous_value: Decimal
    previous_origin: PreviousOrigin
    consumption_delta: Decimal
    source: ReadingSource
    is_anomaly_confirmed: bool
    submitted_by_user_id: uuid.UUID | None


def _drops_previous(request: ReadingSubmitRequest) -> bool:
    """An explicit `"previous_value": null`: drop the bill's reading of a first reading."""
    return "previous_value" in request.model_fields_set and request.previous_value is None


class ReadingSubmissionService:
    """Submitting a reading: the resident's and the board's (POST /readings)."""

    def __init__(self, session: AsyncSession, outbox: EventOutbox | None = None) -> None:
        self.session = session
        self.store = ReadingStore(session, outbox)

    async def submit_reading(
        self, user: CurrentUserDTO, request: ReadingSubmitRequest
    ) -> ReadingResponse:
        """POST /readings. Every exit sets meters.outcome on a dedicated span (Task 8)."""
        self.store.writer_outbox()  # before any change
        with tracer.start_as_current_span(
            "meters.submit_reading", record_exception=False, set_status_on_exception=False
        ) as span:
            span.set_attributes(
                {
                    "meters.meter_id": str(request.meter_id),
                    "meters.period_code": request.period_code,
                    "meters.confirmation_level": request.confirmation_level,
                }
            )
            try:
                response, outcome = await self._submit(user, request, span)
            except DomainError as error:
                span.set_attribute("meters.outcome", error.error_code)  # an expected 4xx
                raise
            except Exception as error:
                span.record_exception(error)
                span.set_status(trace.Status(trace.StatusCode.ERROR, type(error).__name__))
                span.set_attribute("meters.outcome", "ERROR")
                raise
            span.set_attributes(
                {
                    "meters.outcome": outcome,
                    "meters.anomaly_confirmed": response.is_anomaly_confirmed,
                }
            )
            return response

    async def _submit(
        self, user: CurrentUserDTO, request: ReadingSubmitRequest, span
    ) -> tuple[ReadingResponse, str]:
        # 1. Visibility and role, before any lock: nobody can hold locks on meters they cannot see.
        meter, membership = await self._submittable_meter(user, request.meter_id)
        # 2. Locks, always period first, then meter (the same order as status changes and
        # estimates, so they can never deadlock).
        period, meter, existing = await self._lock_for_submit(user, meter, request.period_code)

        # 3. Business rules. The month is decided under the locks: a second submission of this
        # meter or a status change of the requested period waits for this one. For the chairman
        # and the accountant, who always write as the board, the target only serves the retry of
        # an own reading stored as a resident's (before they wrote as the board).
        target = (
            (await self.store.targets(user.building_id, [meter.id], self.store.now()))[meter.id]
            if membership is not None and membership.can_submit_readings
            else None
        )
        if self._is_own_retry(user, request, period, target, existing):
            span.set_attribute("meters.reading_source", ReadingSource.RESIDENT.value)
            return self._reading_response(existing, period), "unchanged"
        source = self._authorize_submission(user, membership, period, target)
        span.set_attribute("meters.reading_source", source.value)
        await self._check_reading_is_free(source, existing, meter, period)
        previous_value, origin = await self._reading_start(meter, period, request, existing)
        average = calculate_rolling_average_delta(
            await self.store.history_deltas(meter.id, period), NO_HISTORY_AVERAGE
        )
        check = validate_reading_delta(
            previous_value,
            request.value,
            meter.max_monthly_delta,
            average,
            request.confirmation_level,
        )
        if check.status == ReadingCheckStatus.ERR_BELOW_PREV:
            self._raise_for_check(check, previous_value, request.value, average, meter)

        # 4. Nothing would change (a double click): no audit row, no event.
        new_state = _ReadingState(
            value=request.value,
            previous_value=previous_value,
            previous_origin=origin,
            consumption_delta=check.consumption_delta,
            source=source,
            is_anomaly_confirmed=check.is_anomaly_confirmed,
            submitted_by_user_id=user.id,
        )
        if (
            existing is not None
            and check.status == ReadingCheckStatus.OK
            and request.reason is None
            and self._state_of(existing) == new_state
        ):
            return self._reading_response(existing, period), "unchanged"
        if source == ReadingSource.ADMIN_OVERRIDE and existing is not None and not request.reason:
            raise DomainError(
                status_code=422,
                error_code="REASON_REQUIRED",
                message="A board change to an existing reading needs a reason.",
            )
        if check.status == ReadingCheckStatus.WARN_STEP_1:
            average = await self._shown_average(user, membership, meter, period, average)
        self._raise_for_check(check, previous_value, request.value, average, meter)
        if source == ReadingSource.RESIDENT and existing is not None:
            await self._within_daily_changes(existing, user.id)

        # 5. Upsert, audit row, event.
        old_value = existing.value if existing is not None else None
        reading = await self._store_reading(meter, period, existing, new_state)
        reason = request.reason or self._default_reason(source, old_value)
        self.store.log_change(reading, old_value, source, user.id, reason)
        await self.session.flush()
        self.store.add_submitted_event(reading, meter, period)
        return self._reading_response(reading, period), (
            "created" if existing is None else "updated"
        )

    async def _within_daily_changes(self, reading: MeterReading, user_id: uuid.UUID) -> None:
        """A resident changes one reading at most READING_CHANGES_PER_METER_PER_DAY times a day
        (task 018, DOS-06): every change is an undeletable log row. Per person, so nobody uses up
        the changes of the others in the apartment; the first entry is no change. The meter row is
        locked, so counting and writing cannot interleave; board corrections are never limited."""
        now = datetime.now(UTC)
        times = list(
            await self.session.scalars(
                select(MeterReadingLog.changed_at).where(
                    MeterReadingLog.reading_id == reading.id,
                    MeterReadingLog.source == ReadingSource.RESIDENT,
                    MeterReadingLog.old_value.is_not(None),
                    MeterReadingLog.changed_by_user_id == user_id,
                    MeterReadingLog.changed_at > now - CHANGES_WINDOW,
                )
            )
        )
        wait = window_wait(times, READING_CHANGES_PER_METER_PER_DAY, CHANGES_WINDOW, now)
        if wait is not None:
            raise rate_limited(
                wait, "This reading was changed too often today; try again later.",
                reason="READING_CHANGES",
            )  # fmt: skip

    async def _submittable_meter(
        self, user: CurrentUserDTO, meter_id: uuid.UUID
    ) -> tuple[MeterDevice, ApartmentMembershipDTO | None]:
        """The meter as the caller may see it, and the caller's membership of its apartment;
        a meter they cannot see does not exist, and the board without one may only look."""
        meter = await self.session.scalar(
            select(MeterDevice).where(
                MeterDevice.id == meter_id, MeterDevice.building_id == user.building_id
            )
        )
        membership = (
            user.membership_for(meter.apartment_id) if meter and meter.apartment_id else None
        )
        if meter is None or (membership is None and user.building_role not in STAFF_VIEW_ROLES):
            raise not_found("METER_NOT_FOUND", "Meter not found.")
        if membership is None and user.building_role not in OVERRIDE_ROLES:
            raise DomainError(
                status_code=403,
                error_code="FORBIDDEN",
                message="Board members can view readings but not submit them.",
            )
        return meter, membership

    async def _lock_for_submit(
        self, user: CurrentUserDTO, meter: MeterDevice, period_code: str
    ) -> tuple[ReadingPeriod, MeterDevice, MeterReading | None]:
        """The period FOR SHARE (a concurrent status change waits until this reading is
        committed, and vice versa), then the meter FOR UPDATE, and the reading it already has."""
        period = await self.store.period(user.building_id, period_code, lock="share")
        meter = await self.session.scalar(
            select(MeterDevice)
            .where(MeterDevice.id == meter.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        existing = await self.session.scalar(
            select(MeterReading).where(
                MeterReading.meter_id == meter.id, MeterReading.period_id == period.id
            )
        )
        if not meter.is_active and not (
            user.building_role in OVERRIDE_ROLES and existing is not None
        ):
            # A replaced meter only accepts board corrections of readings it already has.
            raise not_found("METER_NOT_FOUND", "Meter not found.")
        return period, meter, existing

    def _is_own_retry(
        self,
        user: CurrentUserDTO,
        request: ReadingSubmitRequest,
        period: ReadingPeriod,
        target: SubmissionTarget | None,
        existing: MeterReading | None,
    ) -> bool:
        """A retry (double click, timeout) of the resident's own reading, e.g. the final one for
        last month after which the target moved on: nothing to change."""
        return (
            target is not None
            and target.period_code != period.period_code
            and period.status == PeriodStatus.OPEN_FOR_RESIDENTS
            and existing is not None
            and existing.source == ReadingSource.RESIDENT
            and existing.submitted_by_user_id == user.id
            and existing.value == request.value
            and request.reason is None
            # The same start too: adding, changing or dropping the bill's reading is a change.
            and self._keeps_start(request, existing)
        )

    async def _check_reading_is_free(
        self,
        source: ReadingSource,
        existing: MeterReading | None,
        meter: MeterDevice,
        period: ReadingPeriod,
    ) -> None:
        """A resident cannot change the board's correction, and nobody a month before a later
        reading of the meter."""
        if (
            source == ReadingSource.RESIDENT
            and existing is not None
            and existing.source == ReadingSource.ADMIN_OVERRIDE
        ):
            raise DomainError(
                status_code=409,
                error_code="READING_SET_BY_BOARD",
                message="The board has corrected this reading; contact the board to change it.",
            )
        if await self._has_later_reading(meter.id, period):
            raise DomainError(
                status_code=409,
                error_code="LATER_READING_EXISTS",
                message="A later period already has a reading for this meter.",
            )

    async def _reading_start(
        self,
        meter: MeterDevice,
        period: ReadingPeriod,
        request: ReadingSubmitRequest,
        existing: MeterReading | None,
    ) -> tuple[Decimal, PreviousOrigin]:
        """Where the reading's consumption starts (the rule: `reading_start` in policies.py)."""
        known_value, known_origin = await self.store.previous(meter, period)
        kept = (
            existing.previous_value
            if existing is not None and existing.previous_origin == PreviousOrigin.SUBMITTED
            else None
        )
        start = reading_start(
            (known_value, known_origin) if known_value is not None else None,
            value=request.value,
            given=request.previous_value,
            drops_given=_drops_previous(request),
            kept=kept,
        )
        if start is None:
            raise DomainError(
                status_code=422,
                error_code="PREVIOUS_VALUE_NOT_ALLOWED",
                message="Only the first reading of a meter without a start takes a previous value.",
            )
        return start

    async def _store_reading(
        self,
        meter: MeterDevice,
        period: ReadingPeriod,
        existing: MeterReading | None,
        state: _ReadingState,
    ) -> MeterReading:
        """The meter's reading of the period with this state, new or updated."""
        reading = existing or MeterReading(
            building_id=meter.building_id, meter_id=meter.id, period_id=period.id
        )
        for field, value in state._asdict().items():
            setattr(reading, field, value)
        if existing is None:
            self.session.add(reading)
        await self.session.flush()
        return reading

    @staticmethod
    def _keeps_start(request: ReadingSubmitRequest, existing: MeterReading) -> bool:
        """Whether the request leaves the reading's start as it is: the same bill reading, or
        none where there is none; an omitted one keeps a SUBMITTED start."""
        submitted = existing.previous_origin == PreviousOrigin.SUBMITTED
        if request.previous_value is not None:
            return submitted and request.previous_value == existing.previous_value
        return not (submitted and _drops_previous(request))

    @staticmethod
    def _state_of(reading: MeterReading) -> _ReadingState:
        return _ReadingState(*(getattr(reading, field) for field in _ReadingState._fields))

    @staticmethod
    def _authorize_submission(
        user: CurrentUserDTO, membership, period: ReadingPeriod, target: SubmissionTarget | None
    ) -> ReadingSource:
        """Who may write in which period and status (docs/API.md, POST /readings).

        `target` is the meter's next resident period, given when the user may submit for the
        apartment. The chairman and the accountant always write as the board, in their own
        apartment too (owner decision 2026-12-11, audit M-9)."""
        if user.building_role in OVERRIDE_ROLES:
            if period.status == PeriodStatus.LOCKED:
                raise DomainError(
                    status_code=409,
                    error_code="PERIOD_LOCKED",
                    message="The period is locked. Reopen it for review to change readings.",
                )
            return ReadingSource.ADMIN_OVERRIDE
        on_target = target is not None and target.period_code == period.period_code
        if on_target and period.status == PeriodStatus.OPEN_FOR_RESIDENTS:
            return ReadingSource.RESIDENT
        if membership is not None and not membership.can_submit_readings:
            raise DomainError(
                status_code=403,
                error_code="FORBIDDEN",
                message="You are not allowed to submit readings for this apartment.",
            )
        if target is not None and not on_target:
            raise DomainError(
                status_code=409,
                error_code="WRONG_PERIOD",
                message=f"This reading belongs to period {target.period_code}.",
                extra={"target_period_code": target.period_code},
            )
        raise DomainError(
            status_code=409,
            error_code="PERIOD_CLOSED",
            message="The reading period is closed for residents.",
            extra={"period_status": PeriodStatus(period.status).value},
        )

    async def _shown_average(
        self, user: CurrentUserDTO, membership, meter: MeterDevice, period: ReadingPeriod, average
    ) -> Decimal | None:
        """The check uses the meter's whole history; a member is shown only the average of the
        periods they see (epic E16, decision 9), or none."""
        if membership is None or meter.apartment_id is None:
            return average
        first = first_period_for(user, meter.apartment_id, self.store.timezone)
        if first is None:
            return average
        return rolling_average_delta(await self.store.history_deltas(meter.id, period, first))

    @staticmethod
    def _raise_for_check(check, previous_value, submitted_value, average, meter) -> None:
        delta = check.consumption_delta
        if check.status == ReadingCheckStatus.ERR_BELOW_PREV:
            raise DomainError(
                status_code=422,
                error_code="READING_BELOW_PREVIOUS",
                message=f"New reading cannot be lower than previous reading ({previous_value}).",
                extra={
                    "previous_value": str(previous_value),
                    "submitted_value": str(submitted_value),
                },
            )
        # Messages are English only; the frontend localizes them by error_code.
        unit = MeterUnit(meter.unit).value
        if check.status == ReadingCheckStatus.WARN_STEP_1:
            raise DomainError(
                status_code=409,
                error_code="ANOMALY_CONFIRMATION_STEP_1",
                message=f"Value is unusually high (consumption {delta} {unit}), are you sure?",
                extra={
                    "required_confirmation_level": check.required_confirmation_level,
                    "consumption_delta": str(delta),
                    "average_delta": str(average) if average is not None else None,
                    "max_reasonable_delta": str(meter.max_monthly_delta),
                },
            )
        if check.status == ReadingCheckStatus.WARN_STEP_2:
            raise DomainError(
                status_code=409,
                error_code="ANOMALY_CONFIRMATION_STEP_2",
                message="Please double-check the digits; this goes directly to billing!",
                extra={
                    "required_confirmation_level": check.required_confirmation_level,
                    "consumption_delta": str(delta),
                },
            )

    @staticmethod
    def _default_reason(source: ReadingSource, old_value: Decimal | None) -> str:
        if source == ReadingSource.RESIDENT:
            return "Resident submission" if old_value is None else "Resident update"
        return "Board entry" if old_value is None else "Board correction"

    async def _has_later_reading(self, meter_id: uuid.UUID, period: ReadingPeriod) -> bool:
        """Changing a reading would silently break the next period's previous_value snapshot."""
        later = await self.session.scalar(
            select(MeterReading.id)
            .join(ReadingPeriod, ReadingPeriod.id == MeterReading.period_id)
            .where(
                MeterReading.meter_id == meter_id, ReadingPeriod.period_code > period.period_code
            )
            .limit(1)
        )
        return later is not None

    @staticmethod
    def _reading_response(reading: MeterReading, period: ReadingPeriod) -> ReadingResponse:
        return ReadingResponse(
            reading_id=reading.id,
            meter_id=reading.meter_id,
            period_code=period.period_code,
            value=reading.value,
            consumption_delta=reading.consumption_delta,
            source=reading.source,
            is_anomaly_confirmed=reading.is_anomaly_confirmed,
            previous_origin=reading.previous_origin,
        )
