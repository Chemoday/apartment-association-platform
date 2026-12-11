"""Request and response bodies of the setup wizard (docs/API.md section 1, "Setting up the
building in the app", epic E13 R7). A row's cells are text, as in the CSV: a number never
travels as a float."""

from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from src.app.filling.compare import RegisterWarningCode
from src.app.filling.draft import DEFAULT_METERS, MAX_APARTMENTS, MAX_OBJECTS
from src.app.filling.layout import COLUMNS, ProblemCode
from src.app.filling.service import SetupReason, SetupState
from src.app.filling.template import MAX_ROWS
from src.modules.meters.schemas import MeterUnit, ResourceType

MAX_CELL_LENGTH = 200
MAX_REF = 1_000_000
MAX_OPTION_LENGTH = 200


class SetupRow(BaseModel):
    """One row of the template: `ref` names it in problems."""

    model_config = ConfigDict(extra="forbid")

    ref: Annotated[int, Field(ge=1, le=MAX_REF)]
    # Capped before the cells are validated (audit DOS-10); room for some unknown columns, which
    # the check below names.
    cells: Annotated[
        dict[str, Annotated[str, Field(max_length=MAX_CELL_LENGTH)]],
        Field(max_length=2 * len(COLUMNS)),
    ]

    @field_validator("cells")
    @classmethod
    def _known_columns(cls, cells: dict[str, str]) -> dict[str, str]:
        unknown = sorted(set(cells) - set(COLUMNS))
        if unknown:
            raise ValueError("unknown columns: " + ", ".join(unknown[:10]))
        return cells


class RowsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rows: Annotated[list[SetupRow], Field(max_length=MAX_ROWS)]

    @field_validator("rows")
    @classmethod
    def _distinct_refs(cls, rows: list[SetupRow]) -> list[SetupRow]:
        refs = [row.ref for row in rows]
        if len(refs) != len(set(refs)):
            raise ValueError("two rows share one ref")
        return rows


class RegisterInfo(BaseModel):
    enabled: bool  # a register provider of the building's country is on
    has_block: bool  # the building has a stored register block: a REGISTER draft is possible


class ColumnInfo(BaseModel):
    name: str
    required: bool


class ResourceInfo(BaseModel):
    type: ResourceType
    units: list[MeterUnit]  # the first is the default
    default_unit: MeterUnit
    default_limit: Decimal  # max_monthly_delta of an apartment meter, in the default unit
    building_default_limit: Decimal  # of a building meter, before it grows with the building


class SetupStateResponse(BaseModel):
    state: SetupState
    reason: SetupReason | None
    # Named "register" in the JSON; `BaseModel.register` is taken by pydantic itself.
    register_info: RegisterInfo = Field(serialization_alias="register")
    columns: list[ColumnInfo]
    resources: list[ResourceInfo]


class DraftSource(StrEnum):
    REGISTER = "REGISTER"
    COUNT = "COUNT"


class DraftRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: DraftSource
    apartments: Annotated[int, Field(ge=1, le=MAX_APARTMENTS)] | None = None
    entrances: Annotated[str, Field(min_length=1, max_length=MAX_OPTION_LENGTH)] | None = None
    parking: Annotated[int, Field(ge=0, le=MAX_OBJECTS)] = 0
    garages: Annotated[int, Field(ge=0, le=MAX_OBJECTS)] = 0
    meters: Annotated[str, Field(min_length=1, max_length=MAX_OPTION_LENGTH)] = DEFAULT_METERS
    building_meters: bool = True

    @model_validator(mode="after")
    def _count_with_its_source(self) -> Self:
        if self.source == DraftSource.COUNT and self.apartments is None:
            raise ValueError("apartments is required with source COUNT")
        if self.source == DraftSource.REGISTER and self.apartments is not None:
            raise ValueError("apartments is only for source COUNT")
        return self


class LeftOutView(BaseModel):
    number: str | None
    reason: str


class DraftResponse(BaseModel):
    rows: list[SetupRow]
    left_out: list[LeftOutView]


class CsvResponse(BaseModel):
    rows: list[SetupRow]
    ignored_columns: list[str]


class ProblemView(BaseModel):
    ref: int  # 0: the layout as a whole
    column: str
    code: ProblemCode
    message: str  # English, the command's text
    details: dict[str, str | list[str]]


class RegisterWarningView(BaseModel):
    code: RegisterWarningCode
    numbers: list[str]
    area_m2: Decimal | None = None
    register_area_m2: Decimal | None = None


class SetupCounts(BaseModel):
    apartments: int = 0
    parking: int = 0
    garages: int = 0
    apartment_meters: int = 0  # the meters of every object
    building_meters: int = 0
    rounded_areas: int = 0


class CheckResponse(BaseModel):
    ok: bool
    problems: list[ProblemView]
    warnings: list[RegisterWarningView]
    counts: SetupCounts


class ApplyResponse(BaseModel):
    counts: SetupCounts
