"""The storage usage of the association (task F4; docs/API.md section 12)."""

from fastapi import APIRouter, Depends, Request

from src.core.database import DbSession
from src.core.exceptions import AUTH_ERRORS, error_responses
from src.core.security import require_building_roles
from src.modules.files.schemas import FileUsage
from src.modules.files.service import get_file_store_factory
from src.modules.property.schemas import BOARD_ROLES, CurrentUserDTO

router = APIRouter(
    prefix="/api/v1/files",
    tags=["files"],
    responses=error_responses(
        {401: AUTH_ERRORS, 403: ["FORBIDDEN"], 500: ["INTERNAL_SERVER_ERROR"]}
    ),
)


_usage_viewer = require_building_roles(*sorted(BOARD_ROLES))


@router.get("/usage", response_model=FileUsage)
async def get_usage(
    request: Request,
    session: DbSession,
    user: CurrentUserDTO = Depends(_usage_viewer),
) -> FileUsage:
    """How much of the association's quota its files use (the chairman and the board)."""
    return await get_file_store_factory(request)(session).usage(user.building_id)
