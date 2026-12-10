"""The management pulse (backend task 010; docs/API.md section 19, docs/ARCHITECTURE.md 21).

The counts of the dashboard's management strip for the chairman and the board, in one request.
A composition root: each module counts through the `pulse` of its public service, by the rules
of the list the count stands for, and decides itself who may read it; this file only gathers
the blocks. Counts only, never a list or personal data.
"""

from fastapi import APIRouter, Depends, Request, Response
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel

from src.core.database import DbSession
from src.core.exceptions import AUTH_ERRORS, error_responses
from src.core.security import bearer_scheme, require_building_roles
from src.modules.auth.schemas import ConnectionsPulse, EndRequestsPulse, JoinRequestsPulse
from src.modules.auth.service import pulse as auth_pulse
from src.modules.files.schemas import StoragePulse
from src.modules.files.service import get_file_store_factory
from src.modules.maintenance.schemas import MaintenancePulse
from src.modules.maintenance.service import MaintenanceService
from src.modules.property.schemas import BOARD_ROLES, CurrentUserDTO

router = APIRouter(prefix="/api/v1/management", tags=["management"])

_board = require_building_roles(*sorted(BOARD_ROLES))


class ManagementPulse(BaseModel):
    """A block the caller may not read is null (docs/API.md section 19)."""

    join_requests: JoinRequestsPulse | None
    end_requests: EndRequestsPulse | None
    maintenance: MaintenancePulse
    connections: ConnectionsPulse | None
    storage: StoragePulse


@router.get(
    "/pulse",
    response_model=ManagementPulse,
    responses=error_responses(
        {401: list(AUTH_ERRORS), 403: ["FORBIDDEN"], 500: ["INTERNAL_SERVER_ERROR"]}
    ),
)
async def management_pulse(
    request: Request,
    response: Response,
    session: DbSession,
    user: CurrentUserDTO = Depends(_board),
    bearer: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
) -> ManagementPulse:
    """The chairman and the board: what waits for them, as counts."""
    response.headers["Cache-Control"] = "no-store"
    # The demo header reaches no account endpoint (docs/API.md section 7): neither their counts.
    # A Bearer header that authenticated wins over the demo header (src/core/security.py).
    auth = await auth_pulse(session, request.app.state.settings, user, signed_in=bearer is not None)
    return ManagementPulse(
        join_requests=auth.join_requests,
        end_requests=auth.end_requests,
        maintenance=await MaintenanceService(session).pulse(user),
        connections=auth.connections,
        storage=await get_file_store_factory(request)(session).pulse(user),
    )
