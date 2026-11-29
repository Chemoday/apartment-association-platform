"""The API of the building settings (docs/API.md section 9)."""

from typing import Annotated

from fastapi import APIRouter, Depends

from src.core.exceptions import AUTH_ERRORS, error_responses
from src.core.security import get_current_user
from src.modules.building_settings.service import (
    BuildingSettings,
    SettingsUpdate,
    SettingsView,
    get_building_settings,
)
from src.modules.property.schemas import CurrentUserDTO

router = APIRouter(
    prefix="/api/v1/settings",
    tags=["settings"],
    responses=error_responses(
        {401: AUTH_ERRORS, 403: ["FORBIDDEN"], 500: ["INTERNAL_SERVER_ERROR"]}
    ),
)

Service = Annotated[BuildingSettings, Depends(get_building_settings)]
Caller = Annotated[CurrentUserDTO, Depends(get_current_user)]


@router.get("", response_model=SettingsView)
async def read_settings(user: Caller, service: Service) -> SettingsView:
    """Every declared setting of the caller's building (the chairman and the board)."""
    return await service.view(user)


@router.put("", response_model=SettingsView, responses=error_responses({422: ["VALIDATION_ERROR"]}))
async def change_settings(body: SettingsUpdate, user: Caller, service: Service) -> SettingsView:
    """Change or reset (null) some settings at once (the chairman); all or nothing."""
    return await service.update(user, body)
