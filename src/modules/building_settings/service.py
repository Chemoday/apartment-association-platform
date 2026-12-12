"""Building settings: values of the association that the chairman changes in the app.

docs/ARCHITECTURE.md section 6, docs/SCHEMA.md section 9, docs/API.md section 9.
- A module declares its settings in its own `settings.py` (a tuple `SETTINGS` of `IntSetting` /
  `BoolSetting`); this module loads those files lazily from `_MODULE_SETTING_MODULES`, like the
  event registry, so it never imports another module's settings at import time.
- `BuildingSettings.get` gives a module the typed value of its building (the default while the
  chairman has not changed it). Only `PUT /api/v1/settings` writes, and every change is logged.
"""

import importlib
import unicodedata
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, Any, Literal, overload
from urllib.parse import urlsplit

import structlog
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr
from sqlalchemy import (
    ColumnElement,
    cast,
    exists,
    func,
    literal,
    or_,
    select,
)
from sqlalchemy.dialects.postgresql import JSONB, insert
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.database import DbSession
from src.core.exceptions import DomainError
from src.modules.building_settings.models import (
    KEY_MAX_LENGTH,
    BuildingSettingChange,
    BuildingSettingRecord,
)
from src.modules.property.schemas import BOARD_ROLES, BuildingRole, CurrentUserDTO

logger = structlog.get_logger(__name__)


def _utc_now() -> datetime:
    return datetime.now(UTC)


_MODULE_SETTING_MODULES = (
    "src.modules.auth.settings",
    "src.modules.issues.settings",
    "src.modules.maintenance.settings",
    "src.modules.chat.settings",
    "src.modules.translation.settings",
)

MAX_VALUES_PER_REQUEST = 50
_READERS = BOARD_ROLES


# --- Declarations --------------------------------------------------------------------------------


@dataclass(frozen=True)
class IntSetting:
    key: str
    default: int
    minimum: int
    maximum: int

    type: Literal["INTEGER"] = "INTEGER"

    def problem(self, value: object) -> str | None:
        """Why the value does not fit, or None (a bool is not an integer here)."""
        if not isinstance(value, int) or isinstance(value, bool):
            return "must be an integer"
        if not self.minimum <= value <= self.maximum:
            return f"must be between {self.minimum} and {self.maximum}"
        return None


@dataclass(frozen=True)
class BoolSetting:
    key: str
    default: bool

    type: Literal["BOOLEAN"] = "BOOLEAN"
    minimum: None = None
    maximum: None = None

    def problem(self, value: object) -> str | None:
        return None if isinstance(value, bool) else "must be true or false"


URL_MAX_LENGTH = 500


@dataclass(frozen=True)
class UrlSetting:
    """An https:// address of at most 500 characters without spaces, or "" for none (E13 R4c:
    the association's own privacy notice)."""

    key: str
    default: str = ""

    type: Literal["URL"] = "URL"
    minimum: None = None
    maximum: None = None

    def problem(self, value: object) -> str | None:
        if not isinstance(value, str):
            return "must be a string"
        if value == "":
            return None
        if len(value) > URL_MAX_LENGTH:
            return f"must be at most {URL_MAX_LENGTH} characters"
        if any(c.isspace() or unicodedata.category(c) in {"Cc", "Cf"} for c in value):
            return "must not contain spaces, control or format characters"
        try:  # urlsplit refuses some addresses itself ("https://[x"): a 422, never a 500
            parsed = urlsplit(value)
            hostname = parsed.hostname
        except ValueError:
            return "must be an https:// address"
        if parsed.scheme != "https" or not hostname:
            return "must be an https:// address"
        if parsed.username is not None or parsed.password is not None:
            return "must not contain a user name or password"
        try:
            parsed.port  # noqa: B018 (urlsplit checks the port only when it is read)
        except ValueError:
            return "must have a valid port"
        return None


type SettingSpec = IntSetting | BoolSetting | UrlSetting


class SettingsRegistry:
    def __init__(self, specs: Sequence[SettingSpec] = ()) -> None:
        self._by_key: dict[str, SettingSpec] = {}
        for spec in specs:
            self.register(spec)

    def register(self, spec: SettingSpec) -> None:
        """A key once; its default must fit its own bounds; at most 64 characters."""
        if spec.key in self._by_key:
            raise ValueError(f"setting {spec.key!r} is declared twice")
        if not spec.key or len(spec.key) > KEY_MAX_LENGTH or "." not in spec.key:
            raise ValueError(f"setting key {spec.key!r} must be '<module>.<name>', 64 chars max")
        if problem := spec.problem(spec.default):
            raise ValueError(f"default of {spec.key!r} {problem}")
        self._by_key[spec.key] = spec

    def get(self, key: str) -> SettingSpec | None:
        return self._by_key.get(key)

    def specs(self) -> list[SettingSpec]:
        return [self._by_key[key] for key in sorted(self._by_key)]


def _load_module_settings(registry: SettingsRegistry) -> None:
    for module_name in _MODULE_SETTING_MODULES:
        for spec in importlib.import_module(module_name).SETTINGS:
            registry.register(spec)


_registry: SettingsRegistry | None = None


def get_settings_registry() -> SettingsRegistry:
    """The process-wide registry, with every module's settings declared on first use."""
    global _registry
    if _registry is None:
        registry = SettingsRegistry()
        _load_module_settings(registry)
        _registry = registry
    return _registry


# --- API shapes ----------------------------------------------------------------------------------


class SettingView(BaseModel):
    key: str
    type: Literal["INTEGER", "BOOLEAN", "URL"]
    value: int | bool | str
    default: int | bool | str
    minimum: int | None
    maximum: int | None
    is_default: bool
    updated_at: datetime | None


class SettingsView(BaseModel):
    settings: list[SettingView]


class SettingsUpdate(BaseModel):
    """Body of PUT /api/v1/settings: a value of the setting's type sets it, null resets it."""

    model_config = ConfigDict(extra="forbid")

    values: Annotated[
        dict[
            Annotated[str, Field(max_length=KEY_MAX_LENGTH)],
            StrictBool
            | StrictInt
            | Annotated[StrictStr, Field(max_length=URL_MAX_LENGTH + 1)]
            | None,
        ],
        Field(min_length=1, max_length=MAX_VALUES_PER_REQUEST),
    ]


# --- Reading and writing -------------------------------------------------------------------------


def _forbidden() -> DomainError:
    return DomainError(
        status_code=403, error_code="FORBIDDEN", message="Only the board sees these settings."
    )


class BuildingSettings:
    def __init__(self, session: AsyncSession, registry: SettingsRegistry | None = None):
        self.session = session
        self.registry = registry or get_settings_registry()

    @overload
    async def get(self, building_id: uuid.UUID, spec: IntSetting) -> int: ...
    @overload
    async def get(self, building_id: uuid.UUID, spec: BoolSetting) -> bool: ...
    @overload
    async def get(self, building_id: uuid.UUID, spec: UrlSetting) -> str: ...
    async def get(self, building_id: uuid.UUID, spec: SettingSpec) -> int | bool | str:
        """The building's value of a declared setting; the default when it is not set (or a
        stored value no longer fits the declaration, e.g. after its bounds were narrowed)."""
        value = await self.session.scalar(
            select(BuildingSettingRecord.value).where(
                BuildingSettingRecord.building_id == building_id,
                BuildingSettingRecord.key == spec.key,
            )
        )
        return spec.default if value is None or spec.problem(value) else value

    @staticmethod
    def holds_since(spec: BoolSetting, building_id: Any, moment: Any) -> ColumnElement[bool]:
        """SQL: the setting of `building_id` is true and has been since `moment` or earlier (both
        column expressions). The same rule as `get_with_time`, for a bulk statement such as the
        chat's purge: a stored `true` counts from its `updated_at`; with a default of `true`, a
        building without a row counts as true from always."""
        row = select(BuildingSettingRecord.building_id).where(
            BuildingSettingRecord.building_id == building_id,
            BuildingSettingRecord.key == spec.key,
        )
        true_since = exists(
            row.where(
                BuildingSettingRecord.value == cast(literal("true"), JSONB),
                BuildingSettingRecord.updated_at <= moment,
            )
        )
        return or_(true_since, ~exists(row)) if spec.default else true_since

    async def get_with_time(
        self, building_id: uuid.UUID, spec: BoolSetting
    ) -> tuple[bool, datetime | None]:
        """The value and since when it holds: the time of the chairman's last change, or `None`
        while it is the default (e.g. the chat counts its messages only from being turned on)."""
        row = (
            await self.session.execute(
                select(BuildingSettingRecord.value, BuildingSettingRecord.updated_at).where(
                    BuildingSettingRecord.building_id == building_id,
                    BuildingSettingRecord.key == spec.key,
                )
            )
        ).first()
        if row is None or spec.problem(row.value):
            return spec.default, None
        return row.value, row.updated_at

    async def view(self, user: CurrentUserDTO) -> SettingsView:
        if user.building_role not in _READERS:
            raise _forbidden()
        return await self._view(user.building_id)

    async def update(self, user: CurrentUserDTO, request: SettingsUpdate) -> SettingsView:
        """All or nothing; changes of one building run one after another, so the log keeps the
        real old values."""
        if user.building_role != BuildingRole.CHAIRMAN:
            raise DomainError(
                status_code=403,
                error_code="FORBIDDEN",
                message="Only the chairman changes these settings.",
            )
        problems: list[dict[str, Any]] = []
        specs: dict[str, SettingSpec] = {}
        for key, value in request.values.items():
            spec = self.registry.get(key)
            if spec is not None:
                specs[key] = spec
            if spec is None:
                problems.append(_problem(key, "unknown setting"))
            elif value is not None and (problem := spec.problem(value)):
                problems.append(_problem(key, problem))
        if problems:
            raise DomainError(
                status_code=422,
                error_code="VALIDATION_ERROR",
                message="The request is invalid.",
                extra={"errors": problems},
            )

        # One writer per building at a time: a row lock alone would not cover keys that have
        # no row yet, so two first changes of one key would both log "from the default".
        await self.session.execute(
            select(
                func.pg_advisory_xact_lock(
                    func.hashtextextended(f"core:settings:{user.building_id}", 0)
                )
            )
        )
        current = await self._stored(user.building_id)
        now = _utc_now()
        for key, value in sorted(request.values.items()):
            old = current.get(key)
            if _same(None if old is None else old.value, value) or (
                old is None and _same(specs[key].default, value)
            ):
                # The current value (a missing row is the default). Never touch updated_at then:
                # it is "since when the value holds" (get_with_time); the chat counts its
                # messages from it, so re-saving `true` must not empty the chat.
                continue
            if old is not None and value is None:
                await self.session.delete(old)
            elif value is not None:
                await self.session.execute(
                    insert(BuildingSettingRecord)
                    .values(
                        building_id=user.building_id,
                        key=key,
                        value=value,
                        updated_at=now,
                        updated_by_user_id=user.id,
                    )
                    .on_conflict_do_update(
                        index_elements=["building_id", "key"],
                        set_={"value": value, "updated_at": now, "updated_by_user_id": user.id},
                    )
                )
            self.session.add(
                BuildingSettingChange(
                    building_id=user.building_id,
                    key=key,
                    old_value=None if old is None else old.value,
                    new_value=value,
                    changed_by_user_id=user.id,
                    changed_at=now,
                )
            )
            logger.info("building_setting_changed", key=key)
        await self.session.flush()
        return await self._view(user.building_id)

    async def _stored(self, building_id: uuid.UUID) -> dict[str, BuildingSettingRecord]:
        """The building's rows as the database has them now (an upsert above does not refresh
        objects already loaded into the session)."""
        statement = (
            select(BuildingSettingRecord)
            .where(BuildingSettingRecord.building_id == building_id)
            .execution_options(populate_existing=True)
        )
        return {row.key: row for row in await self.session.scalars(statement)}

    async def _view(self, building_id: uuid.UUID) -> SettingsView:
        stored = await self._stored(building_id)
        views = []
        for spec in self.registry.specs():
            row = stored.get(spec.key)
            valid = row is not None and spec.problem(row.value) is None
            views.append(
                SettingView(
                    key=spec.key,
                    type=spec.type,
                    value=row.value if valid and row is not None else spec.default,
                    default=spec.default,
                    minimum=spec.minimum,
                    maximum=spec.maximum,
                    is_default=not valid,
                    updated_at=row.updated_at if valid and row is not None else None,
                )
            )
        return SettingsView(settings=views)


def _same(old: object, new: object) -> bool:
    """No change: also None == None; True and 1 differ (JSON keeps their types)."""
    return type(old) is type(new) and old == new


def _problem(key: str, message: str) -> dict[str, Any]:
    return {"loc": ["body", "values", key], "message": message, "type": "value_error"}


def get_building_settings(session: DbSession) -> BuildingSettings:
    return BuildingSettings(session)
