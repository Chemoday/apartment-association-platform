"""Thin HTTP layer of the meters module (docs/API.md, sections 2 and 3)."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query
from fastapi.responses import StreamingResponse

from src.core.exceptions import AUTH_ERRORS, error_responses, not_found
from src.core.security import get_current_user, require_building_roles
from src.core.validation import Offset
from src.modules.meters.schemas import (
    CONSUMPTION_MONTHS_DEFAULT,
    CONSUMPTION_MONTHS_MAX,
    PERIOD_CODE_PATTERN,
    ApartmentConsumptionResponse,
    ApartmentReadingsResponse,
    BuildingConsumptionResponse,
    DashboardResponse,
    EstimateResponse,
    MatrixResponse,
    PeriodListResponse,
    PeriodStatusUpdateRequest,
    PeriodStatusUpdateResponse,
    ReadingHistoryResponse,
    ReadingResponse,
    ReadingSubmitRequest,
)
from src.modules.meters.service import (
    ReadingDashboardService,
    ReadingEstimateService,
    ReadingHistoryService,
    ReadingMatrixService,
    ReadingPeriodService,
    ReadingSubmissionService,
    get_reading_dashboard_service,
    get_reading_estimate_service,
    get_reading_history_service,
    get_reading_matrix_service,
    get_reading_period_service,
    get_reading_submission_service,
)
from src.modules.property.schemas import (
    BILLING_ROLES,
    STAFF_ROLES,
    CurrentUserDTO,
    ObjectKind,
)
from src.plugins.registry import PluginRegistry, get_plugin_registry

router = APIRouter(
    prefix="/api/v1/meters",
    tags=["meters"],
    responses=error_responses({401: AUTH_ERRORS, 500: ["INTERNAL_SERVER_ERROR"]}),
)

PeriodCodePath = Annotated[str, Path(pattern=PERIOD_CODE_PATTERN, examples=["2026-10"])]

staff_viewer = require_building_roles(*sorted(STAFF_ROLES))
period_manager = require_building_roles(*sorted(BILLING_ROLES))


@router.get(
    "/my-dashboard",
    response_model=DashboardResponse,
    responses=error_responses({404: ["PERIOD_NOT_FOUND"], 422: ["VALIDATION_ERROR"]}),
)
async def my_dashboard(
    period_code: Annotated[str | None, Query(pattern=PERIOD_CODE_PATTERN)] = None,
    user: CurrentUserDTO = Depends(get_current_user),
    service: ReadingDashboardService = Depends(get_reading_dashboard_service),
) -> DashboardResponse:
    return await service.get_dashboard(user, period_code)


@router.post(
    "/readings",
    response_model=ReadingResponse,
    responses=error_responses(
        {
            429: ["RATE_LIMITED"],
            403: ["FORBIDDEN"],
            404: ["METER_NOT_FOUND", "PERIOD_NOT_FOUND"],
            409: [
                "ANOMALY_CONFIRMATION_STEP_1",
                "ANOMALY_CONFIRMATION_STEP_2",
                "PERIOD_CLOSED",
                "PERIOD_LOCKED",
                "READING_SET_BY_BOARD",
                "LATER_READING_EXISTS",
                "WRONG_PERIOD",
            ],
            422: ["VALIDATION_ERROR", "READING_BELOW_PREVIOUS", "REASON_REQUIRED"],
        }
    ),
)
async def submit_reading(
    body: ReadingSubmitRequest,
    user: CurrentUserDTO = Depends(get_current_user),
    service: ReadingSubmissionService = Depends(get_reading_submission_service),
) -> ReadingResponse:
    return await service.submit_reading(user, body)


@router.get(
    "/readings/{reading_id}/history",
    response_model=ReadingHistoryResponse,
    responses=error_responses({404: ["READING_NOT_FOUND"], 422: ["VALIDATION_ERROR"]}),
)
async def reading_history(
    reading_id: uuid.UUID,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Offset = 0,
    user: CurrentUserDTO = Depends(get_current_user),
    service: ReadingHistoryService = Depends(get_reading_history_service),
) -> ReadingHistoryResponse:
    return await service.get_history(user, reading_id, limit, offset)


@router.get(
    "/apartments/{apartment_id}/readings",
    response_model=ApartmentReadingsResponse,
    responses=error_responses({404: ["APARTMENT_NOT_FOUND"], 422: ["VALIDATION_ERROR"]}),
)
async def apartment_readings(
    apartment_id: uuid.UUID,
    user: CurrentUserDTO = Depends(get_current_user),
    service: ReadingHistoryService = Depends(get_reading_history_service),
) -> ApartmentReadingsResponse:
    """An apartment's readings across the latest periods: staff, or the apartment's members."""
    return await service.get_apartment_readings(user, apartment_id)


MonthsQuery = Annotated[
    int,
    Query(
        ge=1,
        le=CONSUMPTION_MONTHS_MAX,
        description="How many of the building's latest periods (1-24).",
    ),
]


@router.get(
    "/apartments/{apartment_id}/consumption",
    response_model=ApartmentConsumptionResponse,
    responses=error_responses({404: ["APARTMENT_NOT_FOUND"], 422: ["VALIDATION_ERROR"]}),
)
async def apartment_consumption(
    apartment_id: uuid.UUID,
    months: MonthsQuery = CONSUMPTION_MONTHS_DEFAULT,
    user: CurrentUserDTO = Depends(get_current_user),
    service: ReadingHistoryService = Depends(get_reading_history_service),
) -> ApartmentConsumptionResponse:
    """An apartment's consumption per month for a chart: staff, or the apartment's members."""
    return await service.get_apartment_consumption(user, apartment_id, months)


@router.get(
    "/consumption",
    response_model=BuildingConsumptionResponse,
    responses=error_responses({403: ["FORBIDDEN"], 422: ["VALIDATION_ERROR"]}),
)
async def building_consumption(
    months: MonthsQuery = CONSUMPTION_MONTHS_DEFAULT,
    user: CurrentUserDTO = Depends(staff_viewer),
    service: ReadingHistoryService = Depends(get_reading_history_service),
) -> BuildingConsumptionResponse:
    """The building's consumption and averages per month: chairman, board and accountant."""
    return await service.get_building_consumption(user, months)


@router.get("/periods", response_model=PeriodListResponse)
async def list_periods(
    user: CurrentUserDTO = Depends(get_current_user),
    service: ReadingPeriodService = Depends(get_reading_period_service),
) -> PeriodListResponse:
    return await service.list_periods(user)


@router.get(
    "/periods/{period_code}/matrix",
    response_model=MatrixResponse,
    responses=error_responses(
        {403: ["FORBIDDEN"], 404: ["PERIOD_NOT_FOUND"], 422: ["VALIDATION_ERROR"]}
    ),
)
async def period_matrix(
    period_code: PeriodCodePath,
    kind: ObjectKind | None = Query(
        None, description="Only the objects of this kind (the balances stay the building's)."
    ),
    user: CurrentUserDTO = Depends(staff_viewer),
    service: ReadingMatrixService = Depends(get_reading_matrix_service),
) -> MatrixResponse:
    return await service.get_matrix(user, period_code, kind)


@router.post(
    "/periods/{period_code}/estimate-missing",
    response_model=EstimateResponse,
    responses=error_responses(
        {
            403: ["FORBIDDEN"],
            404: ["PERIOD_NOT_FOUND"],
            409: ["PERIOD_NOT_IN_REVIEW"],
            422: ["VALIDATION_ERROR", "ESTIMATE_OUT_OF_RANGE"],
        }
    ),
)
async def estimate_missing(
    period_code: PeriodCodePath,
    user: CurrentUserDTO = Depends(period_manager),
    service: ReadingEstimateService = Depends(get_reading_estimate_service),
) -> EstimateResponse:
    return await service.estimate_missing(user, period_code)


@router.patch(
    "/periods/{period_code}/status",
    response_model=PeriodStatusUpdateResponse,
    responses=error_responses(
        {
            403: ["FORBIDDEN"],
            404: ["PERIOD_NOT_FOUND"],
            409: ["INVALID_PERIOD_TRANSITION"],
            422: ["VALIDATION_ERROR"],
        }
    ),
)
async def change_period_status(
    period_code: PeriodCodePath,
    body: PeriodStatusUpdateRequest,
    user: CurrentUserDTO = Depends(period_manager),
    service: ReadingPeriodService = Depends(get_reading_period_service),
) -> PeriodStatusUpdateResponse:
    return await service.change_period_status(user, period_code, body.status)


@router.get(
    "/periods/{period_code}/export-csv",
    response_class=StreamingResponse,
    responses={
        200: {
            "description": "CSV file of the period's readings (attachment).",
            "content": {"text/csv": {"schema": {"type": "string"}}},
        },
        **error_responses(
            {
                403: ["FORBIDDEN"],
                404: ["PERIOD_NOT_FOUND", "EXPORTER_NOT_ENABLED"],
                422: ["VALIDATION_ERROR"],
            }
        ),
    },
)
async def export_csv(
    period_code: PeriodCodePath,
    user: CurrentUserDTO = Depends(staff_viewer),
    service: ReadingMatrixService = Depends(get_reading_matrix_service),
    plugins: PluginRegistry = Depends(get_plugin_registry),
) -> StreamingResponse:
    try:
        exporter = plugins.exporter("csv")
    except LookupError as error:
        raise not_found(
            "EXPORTER_NOT_ENABLED", "CSV export is not enabled on this instance (ENABLED_PLUGINS)."
        ) from error
    # Rows are loaded before streaming starts: the DB session is closed once the response begins.
    rows = await service.export_rows(user, period_code)
    filename = service.export_filename(period_code, exporter)
    return StreamingResponse(
        exporter.render(rows),
        media_type=exporter.media_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
