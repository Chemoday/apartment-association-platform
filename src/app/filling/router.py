"""The setup wizard's endpoints: the first chairman lays the building out in the app (docs/API.md
section 1, "Setting up the building in the app", epic E13 R7).

Thin handlers over the same core as the operator commands (`__main__`): the rules live in
`layout`, the draft in `draft` and `register`, the writing in `service`. The server keeps no
draft; logs carry counts and codes, never a cell.
"""

from typing import Annotated

import structlog
from fastapi import APIRouter, Depends, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response
from sqlalchemy.ext.asyncio import AsyncSession

from src.app.filling.compare import register_differences
from src.app.filling.draft import (
    DraftError,
    LeftOut,
    from_count,
    object_rows,
    parse_entrances,
    parse_meters,
    template_rows,
)
from src.app.filling.layout import (
    COLUMNS,
    REQUIRED_COLUMNS,
    UNITS,
    BuildingLayout,
    Problem,
    RowInput,
    check_layout,
    default_limit,
)
from src.app.filling.register import apartment_draft, register_apartments, register_source
from src.app.filling.schemas import (
    MAX_CELL_LENGTH,
    ApplyResponse,
    CheckResponse,
    ColumnInfo,
    CsvResponse,
    DraftRequest,
    DraftResponse,
    DraftSource,
    LeftOutView,
    ProblemView,
    RegisterInfo,
    RegisterWarningView,
    ResourceInfo,
    RowsRequest,
    SetupCounts,
    SetupRow,
    SetupStateResponse,
)
from src.app.filling.service import (
    FillingRefused,
    FillingTarget,
    SetupState,
    SetupStatus,
    filling_target,
    lay_out,
    setup_status,
)
from src.app.filling.template import (
    MAX_FILE_BYTES,
    MAX_ROWS,
    FileProblem,
    TemplateError,
    TemplateRead,
    TemplateRow,
    read_template_report,
    write_template,
)
from src.core.database import DbSession
from src.core.exceptions import AUTH_ERRORS, DomainError, error_responses, not_found
from src.core.security import require_building_roles
from src.modules.files.service import declared_length, read_body
from src.modules.meters.schemas import ResourceType
from src.modules.property.schemas import BuildingRole, CurrentUserDTO, ObjectKind
from src.plugins.registry import PluginRegistry, get_plugin_registry

logger = structlog.get_logger(__name__)

router = APIRouter(
    prefix="/api/v1/setup",
    tags=["setup"],
    responses=error_responses(
        {401: AUTH_ERRORS, 403: ["FORBIDDEN"], 500: ["INTERNAL_SERVER_ERROR"]}
    ),
)
chairman_only = require_building_roles(BuildingRole.CHAIRMAN)
Chairman = Annotated[CurrentUserDTO, Depends(chairman_only)]
Plugins = Annotated[PluginRegistry, Depends(get_plugin_registry)]

_DRAFT_ERRORS = {
    404: ["REGISTRY_NOT_ENABLED"],
    409: ["SETUP_NOT_OPEN"],
    422: ["VALIDATION_ERROR", "SETUP_DRAFT_INVALID"],
}
_ROWS_ERRORS = {409: ["SETUP_NOT_OPEN"], 422: ["VALIDATION_ERROR"]}
_CSV_HEADERS = {"Content-Disposition": 'attachment; filename="building-template.csv"'}


def _not_open(status: SetupStatus) -> DomainError:
    return DomainError(
        409,
        "SETUP_NOT_OPEN",
        "The building cannot be set up now.",
        extra={"state": status.state.value, "reason": status.reason},
    )


def _draft_invalid(reason: str, message: str) -> DomainError:
    return DomainError(422, "SETUP_DRAFT_INVALID", message, extra={"reason": reason})


async def _open(session: AsyncSession, user: CurrentUserDTO) -> FillingTarget:
    """The chairman's building while the setup is open (no lock: `apply` decides under it)."""
    status = await setup_status(session)
    target = status.target
    if target is not None and target.building_id != user.building_id:
        # One building per installation: a chairman of another one cannot exist; refuse anyway.
        raise DomainError(403, "FORBIDDEN", "This is not your building.")
    if status.state != SetupState.OPEN or target is None:
        raise _not_open(status)
    return target


def _rows(rows: list[TemplateRow]) -> list[SetupRow]:
    return [SetupRow(ref=ref, cells=dict(row.cells)) for ref, row in enumerate(rows, start=1)]


def _counts(layout: BuildingLayout) -> SetupCounts:
    return SetupCounts(
        apartments=layout.objects_of(ObjectKind.APARTMENT),
        parking=layout.objects_of(ObjectKind.PARKING),
        garages=layout.objects_of(ObjectKind.GARAGE),
        apartment_meters=layout.apartment_meters,
        building_meters=layout.building_meters,
        rounded_areas=layout.rounded_areas,
    )


def _problems(problems: list[Problem]) -> list[ProblemView]:
    return [
        ProblemView(
            ref=p.ref, column=p.column, code=p.code, message=p.message, details=dict(p.details)
        )
        for p in problems
    ]


async def _check(body: RowsRequest) -> tuple[BuildingLayout, list[Problem]]:
    """Off the event loop: 10000 rows take a noticeable fraction of a second."""
    rows = [RowInput(ref=row.ref, cells=row.cells) for row in body.rows]
    return await run_in_threadpool(check_layout, rows)


@router.get("", response_model=SetupStateResponse)
async def get_setup(session: DbSession, plugins: Plugins, user: Chairman) -> SetupStateResponse:
    """Whether the building may be set up now, and what the wizard needs to draw its steps."""
    status = await setup_status(session)
    register = RegisterInfo(enabled=False, has_block=False)
    if status.target is not None:
        source = await register_source(
            session, plugins, status.target.building_id, status.target.country_code
        )
        register = RegisterInfo(
            enabled=source.provider is not None, has_block=source.block is not None
        )
    return SetupStateResponse(
        state=status.state,
        reason=status.reason,
        register_info=register,
        columns=[ColumnInfo(name=c, required=c in REQUIRED_COLUMNS) for c in COLUMNS],
        resources=[
            ResourceInfo(
                type=resource,
                units=list(UNITS[resource]),
                default_unit=UNITS[resource][0],
                default_limit=default_limit(resource, UNITS[resource][0], building=False),
                building_default_limit=default_limit(resource, UNITS[resource][0], building=True),
            )
            for resource in ResourceType
        ],
    )


async def _draft(
    body: DraftRequest, session: AsyncSession, plugins: PluginRegistry, user: CurrentUserDTO
) -> tuple[list[TemplateRow], list[LeftOut]]:
    """The rows of `building-template` with the same options, plus parking spaces and garages."""
    target = await _open(session, user)
    try:
        meters = parse_meters(body.meters)
    except DraftError as error:
        raise _draft_invalid("INVALID_METERS", str(error)) from None
    if body.source == DraftSource.COUNT:
        apartments, left_out = from_count(body.apartments or 0), []
    else:
        source = await register_source(session, plugins, target.building_id, target.country_code)
        if source.provider is None:
            raise not_found(
                "REGISTRY_NOT_ENABLED",
                "No building register is available for the country of this building.",
            )
        if source.block is None:
            raise _draft_invalid(
                "NO_REGISTER_BLOCK", "The building has no register block yet: find it first."
            )
        apartments, left_out = apartment_draft(source.provider, source.block)
        if not apartments:
            raise _draft_invalid(
                "REGISTER_EMPTY", "The register lists no apartment for this building."
            )
    try:
        entrances = parse_entrances(body.entrances, len(apartments)) if body.entrances else None
    except DraftError as error:
        raise _draft_invalid("INVALID_ENTRANCES", str(error)) from None
    objects = object_rows(ObjectKind.PARKING, body.parking) + object_rows(
        ObjectKind.GARAGE, body.garages
    )
    rows = template_rows(apartments, entrances, meters, body.building_meters, objects)
    if len(rows) > MAX_ROWS:  # the check would refuse them: never offer a draft it cannot take
        raise _draft_invalid(
            "TOO_MANY_ROWS", f"The draft has {len(rows)} rows; at most {MAX_ROWS} can be checked."
        )
    return rows, left_out


@router.post("/draft", response_model=DraftResponse, responses=error_responses(_DRAFT_ERRORS))
async def draft(
    body: DraftRequest, session: DbSession, plugins: Plugins, user: Chairman
) -> DraftResponse:
    """A draft of rows from the register's block or a count; never a call to the register."""
    rows, left_out = await _draft(body, session, plugins, user)
    return DraftResponse(
        rows=_rows(rows),
        left_out=[LeftOutView(number=part.number, reason=part.reason) for part in left_out],
    )


@router.post(
    "/draft/csv",
    response_class=Response,
    responses={
        200: {"content": {"text/csv": {"schema": {"type": "string"}}}, "description": "CSV"},
        **error_responses(_DRAFT_ERRORS),
    },
)
async def draft_csv(
    body: DraftRequest, session: DbSession, plugins: Plugins, user: Chairman
) -> Response:
    """The same draft as the template file, for a chairman who prefers a spreadsheet."""
    rows, _ = await _draft(body, session, plugins, user)
    return Response(
        content=write_template(rows).encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers=_CSV_HEADERS,
    )


def _invalid_file(error: TemplateError) -> DomainError:
    return DomainError(
        422, "INVALID_FILE", error.message, extra={"reason": error.reason.value, "row": error.row}
    )


def _read_file(data: bytes) -> TemplateRead:
    read = read_template_report(data)
    for row in read.rows:
        if any(len(cell) > MAX_CELL_LENGTH for cell in row.cells.values()):
            raise TemplateError(
                f"row {row.ref}: a cell longer than {MAX_CELL_LENGTH} characters",
                FileProblem.CELL_TOO_LONG,
                row.ref,
            )
    return read


@router.post(
    "/csv",
    response_model=CsvResponse,
    responses=error_responses(
        {
            400: ["UPLOAD_INTERRUPTED"],
            408: ["UPLOAD_TIMEOUT"],
            409: ["SETUP_NOT_OPEN"],
            411: ["LENGTH_REQUIRED"],
            413: ["FILE_TOO_LARGE"],
            422: ["VALIDATION_ERROR", "INVALID_FILE"],
        }
    ),
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {"text/csv": {"schema": {"type": "string", "format": "binary"}}},
        }
    },
)
async def upload_csv(request: Request, session: DbSession, user: Chairman) -> CsvResponse:
    """The chairman's own file, read like `import-building` reads it; nothing checked yet."""
    await _open(session, user)
    # No transaction (and no pooled connection) is held while a slow upload arrives (M-15).
    await session.commit()
    # The transport as for every upload (section 12): Content-Length first, then a capped read.
    data = await read_body(request, declared_length(request, MAX_FILE_BYTES), MAX_FILE_BYTES)
    try:
        read = await run_in_threadpool(_read_file, data)  # 5 MiB: off the event loop
    except TemplateError as error:
        raise _invalid_file(error) from None
    return CsvResponse(
        rows=[SetupRow(ref=row.ref, cells=row.cells) for row in read.rows],
        ignored_columns=read.ignored_columns,
    )


@router.post("/check", response_model=CheckResponse, responses=error_responses(_ROWS_ERRORS))
async def check(
    body: RowsRequest, session: DbSession, plugins: Plugins, user: Chairman
) -> CheckResponse:
    """Every problem of the rows, the register's differences and the counts; writes nothing."""
    target = await _open(session, user)
    layout, problems = await _check(body)
    if problems:
        return CheckResponse(
            ok=False, problems=_problems(problems), warnings=[], counts=SetupCounts()
        )
    apartments = await register_apartments(
        session, plugins, target.building_id, target.country_code
    )
    warnings = [] if apartments is None else register_differences(layout, apartments)
    return CheckResponse(
        ok=True,
        problems=[],
        warnings=[
            RegisterWarningView(
                code=w.code,
                numbers=w.numbers,
                area_m2=w.area_m2,
                register_area_m2=w.register_area_m2,
            )
            for w in warnings
        ],
        counts=_counts(layout),
    )


@router.post(
    "/apply",
    response_model=ApplyResponse,
    responses=error_responses(
        {409: ["SETUP_NOT_OPEN"], 422: ["VALIDATION_ERROR", "LAYOUT_INVALID"]}
    ),
)
async def apply(body: RowsRequest, session: DbSession, user: Chairman) -> ApplyResponse:
    """Lay the building out in the request's one transaction, or write nothing."""
    await _open(session, user)
    layout, problems = await _check(body)
    if problems:
        raise DomainError(
            422,
            "LAYOUT_INVALID",
            "The rows have problems; nothing was written.",
            extra={"problems": [p.model_dump(mode="json") for p in _problems(problems)]},
        )
    try:
        target = await filling_target(session)
    except FillingRefused as refused:
        raise _not_open(refused.status) from None
    await lay_out(session, target, layout)
    counts = _counts(layout)
    logger.info("building_set_up", **counts.model_dump())
    return ApplyResponse(counts=counts)
