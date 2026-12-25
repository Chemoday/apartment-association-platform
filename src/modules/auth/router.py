"""Thin HTTP layer of the auth module (docs/API.md section 7): sessions (A2), e-mail links (A3),
invitations, registration, residents and the chairman's administration (A4), the password (A5).

Every sign-in ends in AuthService.start_session. E-mails go out by detached work after the
request's commit, so the plain token lives only in memory and never in a stored row.
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, Cookie, Depends, Header, Query, Request, Response
from fastapi.responses import JSONResponse

from src.core.database import DbSession, get_event_outbox
from src.core.event_bus import EventOutbox
from src.core.exceptions import AUTH_ERRORS, DomainError, domain_error_handler, error_responses
from src.core.security import TokenClaims, get_bearer_user
from src.core.validation import Offset
from src.modules.auth.accounts import AccountService
from src.modules.auth.connections import ConnectionService
from src.modules.auth.invitations import (
    BulkInvitationService,
    InvitationAcceptanceService,
    InvitationService,
)
from src.modules.auth.join import JoinService
from src.modules.auth.links import LinkService, deliver_magic_link
from src.modules.auth.mail import AuthMail, send_auth_mails
from src.modules.auth.owner_access import OwnerAccessService
from src.modules.auth.passwords import PasswordService
from src.modules.auth.policies import CSRF_HEADER, REFRESH_COOKIE, client_key
from src.modules.auth.schemas import (
    AcceptRequest,
    AcceptResponse,
    BulkInvitationReport,
    BulkInvitationRequest,
    ConnectionItem,
    ConnectionOverview,
    ConnectionStatus,
    CorrectionCreate,
    CorrectionsResponse,
    CorrectionView,
    EndRequestCreate,
    EndRequestsResponse,
    EndRequestView,
    InvitationCreate,
    InvitationView,
    IssuedSession,
    JoinAccepted,
    JoinCodesIssue,
    JoinCodesIssued,
    JoinCodeView,
    JoinDecisionView,
    JoinLookup,
    JoinRequestView,
    JoinSubmit,
    JoinTarget,
    MagicLinkAccepted,
    MagicLinkRequest,
    MembershipLogResponse,
    ObjectMembersResponse,
    OwnEndRequest,
    OwnEndResponse,
    PaperUpdate,
    PasswordLoginRequest,
    PasswordRemove,
    PasswordStatus,
    PasswordUpdate,
    PeopleResponse,
    PrivacyNotice,
    RedeemRequest,
    RegistrationRequest,
    ReplaceTenantRequest,
    ResendExpiredResponse,
    ResidentsResponse,
    RestoreResponse,
    RoleUpdate,
    RoleUpdateResponse,
    SessionResponse,
    SessionView,
    SignInResponse,
    SignInStatus,
    UndoResponse,
)
from src.modules.auth.service import AuthService, clear_refresh_cookie, set_refresh_cookie
from src.modules.property.schemas import CorrectionStatus, CurrentUserDTO, EndRequestStatus


def _never_stored(response: Response) -> None:
    """For every answer of this router: nearly all carry a token or personal data."""
    response.headers["Cache-Control"] = "no-store"


router = APIRouter(
    prefix="/api/v1/auth",
    tags=["auth"],
    dependencies=[Depends(_never_stored)],
    responses=error_responses({500: ["INTERNAL_SERVER_ERROR"]}),
)
CSRF_ERRORS = {403: ["CSRF_CHECK_FAILED"], 422: ["VALIDATION_ERROR"]}


def get_auth_service(request: Request, session: DbSession) -> AuthService:
    return AuthService(session, request.app.state.settings)


def require_csrf_header(
    x_requested_with: str | None = Header(default=None, alias=CSRF_HEADER),
) -> None:
    """Calls that use or set the refresh cookie must come from our own scripts: another site can
    send the cookie, but not a custom header without CORS, which this API never allows."""
    if not x_requested_with:
        raise DomainError(
            status_code=403,
            error_code="CSRF_CHECK_FAILED",
            message=f"The {CSRF_HEADER} header is required.",
        )


def get_link_service(request: Request, session: DbSession) -> LinkService:
    return LinkService(session, request.app.state.settings)


def client_address(request: Request) -> str:
    """The caller's address as uvicorn saw it (X-Forwarded-For from Caddy, --proxy-headers)."""
    return request.client.host if request.client else "unknown"


def _claims(request: Request) -> TokenClaims | None:
    return getattr(request.state, "auth_claims", None)


async def _error_clearing_cookie(request: Request, exc: DomainError) -> JSONResponse:
    response = await domain_error_handler(request, exc)
    clear_refresh_cookie(response)
    return response


@router.post(
    "/refresh",
    response_model=SessionResponse,
    responses=error_responses({401: ["SESSION_EXPIRED"], **CSRF_ERRORS}),
    dependencies=[Depends(require_csrf_header)],
)
async def refresh(
    request: Request,
    response: Response,
    refresh_token: str | None = Cookie(default=None, alias=REFRESH_COOKIE),
    auth: AuthService = Depends(get_auth_service),
) -> SessionResponse | JSONResponse:
    """A new access token for the refresh cookie, which is rotated (docs/API.md 7)."""
    try:
        issued = await auth.refresh(refresh_token)
    except DomainError as exc:
        if exc.error_code != "SESSION_EXPIRED":
            raise
        return await _error_clearing_cookie(request, exc)
    if issued.refresh_token is not None:  # None within the grace window: the cookie is current
        set_refresh_cookie(response, issued.refresh_token, issued.expires_at)
    return issued.response


@router.post("/logout", status_code=204, responses=error_responses(CSRF_ERRORS))
async def logout(
    refresh_token: str | None = Cookie(default=None, alias=REFRESH_COOKIE),
    auth: AuthService = Depends(get_auth_service),
    _: None = Depends(require_csrf_header),
) -> Response:
    """End this session and clear the cookie; always 204."""
    await auth.logout(refresh_token)
    response = Response(status_code=204)
    clear_refresh_cookie(response)
    return response


@router.get(
    "/sessions",
    response_model=list[SessionView],
    responses=error_responses({401: AUTH_ERRORS, 422: ["VALIDATION_ERROR"]}),
)
async def list_sessions(
    request: Request,
    user: CurrentUserDTO = Depends(get_bearer_user),
    auth: AuthService = Depends(get_auth_service),
) -> list[SessionView]:
    """The caller's active sessions, newest first."""
    claims = _claims(request)
    return await auth.list_sessions(user.id, claims.session_id if claims else None)


@router.delete(
    "/sessions/{session_id}",
    status_code=204,
    responses=error_responses(
        {401: AUTH_ERRORS, 404: ["SESSION_NOT_FOUND"], 422: ["VALIDATION_ERROR"]}
    ),
)
async def end_session(
    session_id: uuid.UUID,
    user: CurrentUserDTO = Depends(get_bearer_user),
    auth: AuthService = Depends(get_auth_service),
) -> Response:
    await auth.revoke_session(user.id, session_id)
    return Response(status_code=204)


@router.delete(
    "/sessions",
    status_code=204,
    responses=error_responses({401: AUTH_ERRORS, **CSRF_ERRORS}),
)
async def end_all_sessions(
    user: CurrentUserDTO = Depends(get_bearer_user),
    auth: AuthService = Depends(get_auth_service),
    _: None = Depends(require_csrf_header),
) -> Response:
    """Sign out everywhere, this device included."""
    await auth.revoke_all(user.id)
    response = Response(status_code=204)
    clear_refresh_cookie(response)
    return response


# --- Sign in with an e-mail link (A3) -------------------------------------------------------------


@router.post(
    "/magic-link",
    status_code=202,
    response_model=MagicLinkAccepted,
    responses=error_responses({422: ["VALIDATION_ERROR"]}),
)
async def magic_link(body: MagicLinkRequest, request: Request) -> MagicLinkAccepted:
    """Always 202: the link is sent by detached work, if the e-mail has an account and no silent
    limit applies, so the answer and its timing are the same for every e-mail. An address over
    its hourly limit spawns no work at all, so a flood cannot fill the queue."""
    address = client_address(request)
    if request.app.state.magic_link_requests.admit(client_key(address)):
        request.app.state.auth_background.spawn(
            deliver_magic_link(request.app, body.email, address), name="magic-link"
        )
    return MagicLinkAccepted()


@router.post(
    "/magic-link/redeem",
    response_model=SignInResponse,
    responses=error_responses({400: ["INVALID_LINK"], 429: ["RATE_LIMITED"], **CSRF_ERRORS}),
    dependencies=[Depends(require_csrf_header)],
)
async def redeem_link(
    body: RedeemRequest,
    request: Request,
    response: Response,
    links: LinkService = Depends(get_link_service),
) -> SignInResponse:
    """Redeem an e-mail link. A sign-in link signs in and sets the refresh cookie; an invitation
    link answers REGISTRATION_REQUIRED or SIGN_IN_TO_ACCEPT, without a session."""
    answer, issued = await links.redeem(
        body.token, client_address(request), request.headers.get("user-agent")
    )
    if issued is not None:
        _set_new_session_cookie(response, issued)
    return answer


def _set_new_session_cookie(response: Response, issued: IssuedSession) -> None:
    if issued.refresh_token is None:  # a new session always has one
        raise RuntimeError("a new session has no refresh token")
    set_refresh_cookie(response, issued.refresh_token, issued.expires_at)


# --- Invitations and registration (A4) -----------------------------------------------------------

SIGNED_IN = {401: AUTH_ERRORS, 422: ["VALIDATION_ERROR"]}
INVITE_ERRORS = {
    **SIGNED_IN,
    403: ["FORBIDDEN"],
    404: ["APARTMENT_NOT_FOUND"],
    409: ["TENANT_LIMIT_REACHED", "INVITATION_ALREADY_PENDING"],
    429: ["RATE_LIMITED"],
}


def get_invitation_service(request: Request, session: DbSession) -> InvitationService:
    return InvitationService(session, request.app.state.settings)


def get_bulk_invitation_service(request: Request, session: DbSession) -> BulkInvitationService:
    return BulkInvitationService(session, request.app.state.settings)


def get_invitation_acceptance_service(
    request: Request, session: DbSession, outbox: EventOutbox = Depends(get_event_outbox)
) -> InvitationAcceptanceService:
    return InvitationAcceptanceService(session, request.app.state.settings, outbox)


def get_account_service(
    request: Request, session: DbSession, outbox: EventOutbox = Depends(get_event_outbox)
) -> AccountService:
    return AccountService(session, request.app.state.settings, outbox)


async def _queue_after_commit(request: Request, session: DbSession) -> None:
    """Commit the queued invitations, then let the queue send them by detached work, so the
    answer never waits for the mail server (switched off in tests, which drain it by hand)."""
    await session.commit()
    app = request.app
    if app.state.settings.AUTH_INVITATION_QUEUE_ENABLED:
        app.state.auth_background.spawn(
            app.state.invitation_queue.drain(), name="auth-invitation-queue"
        )


async def _send_after_commit(request: Request, session: DbSession, mails: list[AuthMail]) -> None:
    """Commit first, so a link in an e-mail always exists; then send by detached work. These are
    security notices (a password set or removed): never dropped by a full queue."""
    await session.commit()
    app = request.app
    app.state.auth_background.spawn(
        send_auth_mails(app.state.plugin_registry, app.state.settings, mails),
        name="auth-mail",
        droppable=False,
    )


@router.post(
    "/invitations",
    status_code=201,
    response_model=InvitationView,
    responses=error_responses(INVITE_ERRORS),
)
async def create_invitation(
    body: InvitationCreate,
    request: Request,
    session: DbSession,
    user: CurrentUserDTO = Depends(get_bearer_user),
    invitations: InvitationService = Depends(get_invitation_service),
) -> InvitationView:
    """Invite an owner or staff (the chairman) or a tenant (an owner of the apartment). The
    answer is the same whether the e-mail has an account."""
    view = await invitations.create(user, body)
    await _queue_after_commit(request, session)
    return view


BULK_ERRORS = {
    **SIGNED_IN,
    403: ["FORBIDDEN"],
    422: ["VALIDATION_ERROR", "BULK_LIST_TOO_LONG"],
}


@router.post(
    "/invitations/bulk/preview",
    response_model=BulkInvitationReport,
    responses=error_responses(BULK_ERRORS),
)
async def preview_bulk_invitations(
    body: BulkInvitationRequest,
    user: CurrentUserDTO = Depends(get_bearer_user),
    invitations: BulkInvitationService = Depends(get_bulk_invitation_service),
) -> BulkInvitationReport:
    """The chairman: what a bulk list of owners would do, row by row; changes nothing."""
    return await invitations.bulk(user, body.text, send=False)


@router.post(
    "/invitations/bulk",
    response_model=BulkInvitationReport,
    responses=error_responses({**BULK_ERRORS, 429: ["RATE_LIMITED"]}),
)
async def send_bulk_invitations(
    body: BulkInvitationRequest,
    request: Request,
    session: DbSession,
    user: CurrentUserDTO = Depends(get_bearer_user),
    invitations: BulkInvitationService = Depends(get_bulk_invitation_service),
) -> BulkInvitationReport:
    """The chairman: invite the owners of a bulk list; every READY row, or none (429)."""
    report = await invitations.bulk(user, body.text, send=True)
    await _queue_after_commit(request, session)
    return report


@router.post(
    "/invitations/resend-expired",
    response_model=ResendExpiredResponse,
    responses=error_responses({**SIGNED_IN, 403: ["FORBIDDEN"], 429: ["RATE_LIMITED"]}),
)
async def resend_expired_invitations(
    request: Request,
    session: DbSession,
    user: CurrentUserDTO = Depends(get_bearer_user),
    invitations: BulkInvitationService = Depends(get_bulk_invitation_service),
) -> ResendExpiredResponse:
    """The chairman: queue the expired OWNER and STAFF invitations again, oldest first, as many
    as the building limit allows."""
    queued, left = await invitations.resend_expired(user)
    await _queue_after_commit(request, session)
    return ResendExpiredResponse(queued=queued, left=left)


@router.get(
    "/invitations", response_model=list[InvitationView], responses=error_responses(SIGNED_IN)
)
async def list_invitations(
    user: CurrentUserDTO = Depends(get_bearer_user),
    invitations: InvitationService = Depends(get_invitation_service),
) -> list[InvitationView]:
    """The chairman: the building's invitations; an owner: the TENANT invitations of their
    apartments. Newest first."""
    return await invitations.list_for(user)


@router.post(
    "/invitations/accept",
    response_model=AcceptResponse,
    responses=error_responses({**SIGNED_IN, 400: ["INVALID_LINK"]}),
)
async def accept_invitation(
    body: AcceptRequest,
    user: CurrentUserDTO = Depends(get_bearer_user),
    invitations: InvitationAcceptanceService = Depends(get_invitation_acceptance_service),
) -> AcceptResponse:
    """An existing account accepts an invitation after SIGN_IN_TO_ACCEPT."""
    return AcceptResponse(applied=await invitations.accept(user, body.token))


# --- The connection overview (E13 R4b) ----------------------------------------------------------


@router.get(
    "/connections",
    response_model=ConnectionOverview,
    responses=error_responses({**SIGNED_IN, 403: ["FORBIDDEN"]}),
)
async def connection_overview(
    session: DbSession,
    status: ConnectionStatus | None = None,
    limit: int = Query(default=50, ge=1, le=500),
    offset: Offset = 0,
    user: CurrentUserDTO = Depends(get_bearer_user),
) -> ConnectionOverview:
    """The chairman: every apartment with its status and counts, never names or e-mails."""
    return await ConnectionService(session).overview(user, status, limit, offset)


@router.put(
    "/connections/{apartment_id}/paper",
    response_model=ConnectionItem,
    responses=error_responses({**SIGNED_IN, 403: ["FORBIDDEN"], 404: ["APARTMENT_NOT_FOUND"]}),
)
async def set_paper_mark(
    apartment_id: uuid.UUID,
    body: PaperUpdate,
    session: DbSession,
    user: CurrentUserDTO = Depends(get_bearer_user),
) -> ConnectionItem:
    """The chairman marks an apartment as worked on paper, or takes the mark away."""
    return await ConnectionService(session).set_paper(user, apartment_id, body.on_paper)


@router.post(
    "/invitations/{invitation_id}/resend",
    response_model=InvitationView,
    responses=error_responses(
        {
            **SIGNED_IN,
            404: ["INVITATION_NOT_FOUND"],
            409: ["INVITATION_ACCEPTED", "INVITATION_NO_LONGER_VALID", "TENANT_LIMIT_REACHED"],
            429: ["RATE_LIMITED"],
        }
    ),
)
async def resend_invitation(
    invitation_id: uuid.UUID,
    request: Request,
    session: DbSession,
    user: CurrentUserDTO = Depends(get_bearer_user),
    invitations: InvitationService = Depends(get_invitation_service),
) -> InvitationView:
    view = await invitations.resend(user, invitation_id)
    await _queue_after_commit(request, session)
    return view


@router.delete(
    "/invitations/{invitation_id}",
    status_code=204,
    responses=error_responses(
        {**SIGNED_IN, 404: ["INVITATION_NOT_FOUND"], 409: ["INVITATION_ACCEPTED"]}
    ),
)
async def delete_invitation(
    invitation_id: uuid.UUID,
    user: CurrentUserDTO = Depends(get_bearer_user),
    invitations: InvitationService = Depends(get_invitation_service),
) -> Response:
    await invitations.delete(user, invitation_id)
    return Response(status_code=204)


@router.post(
    "/registration",
    response_model=SignInResponse,
    responses=error_responses(
        {400: ["INVALID_LINK"], 409: ["EMAIL_ALREADY_REGISTERED"], **CSRF_ERRORS}
    ),
    dependencies=[Depends(require_csrf_header)],
)
async def register(
    body: RegistrationRequest,
    request: Request,
    response: Response,
    invitations: InvitationAcceptanceService = Depends(get_invitation_acceptance_service),
) -> SignInResponse:
    """Complete the registration of an invited person and sign them in (sets the cookie)."""
    issued = await invitations.register(body, request.headers.get("user-agent"))
    _set_new_session_cookie(response, issued)
    return SignInResponse(status=SignInStatus.SIGNED_IN, session=issued.response)


# --- Residents, roles and closing accounts (A4) --------------------------------------------------


@router.get(
    "/apartments/{apartment_id}/residents",
    response_model=ResidentsResponse,
    responses=error_responses({**SIGNED_IN, 403: ["FORBIDDEN"]}),
)
async def apartment_residents(
    apartment_id: uuid.UUID,
    user: CurrentUserDTO = Depends(get_bearer_user),
    accounts: AccountService = Depends(get_account_service),
) -> ResidentsResponse:
    """For "My residents": an owner of the apartment, or the chairman."""
    return await accounts.residents(user, apartment_id)


@router.delete(
    "/apartments/{apartment_id}/tenants/{user_id}",
    status_code=204,
    responses=error_responses({**SIGNED_IN, 403: ["FORBIDDEN"], 404: ["MEMBERSHIP_NOT_FOUND"]}),
)
async def remove_tenant(
    apartment_id: uuid.UUID,
    user_id: uuid.UUID,
    user: CurrentUserDTO = Depends(get_bearer_user),
    accounts: AccountService = Depends(get_account_service),
) -> Response:
    await accounts.remove_tenant(user, apartment_id, user_id)
    return Response(status_code=204)


@router.post(
    "/apartments/{apartment_id}/tenants/{user_id}/replace",
    status_code=201,
    response_model=InvitationView,
    responses=error_responses(
        {
            **SIGNED_IN,
            403: ["FORBIDDEN"],
            404: ["MEMBERSHIP_NOT_FOUND"],
            409: ["TENANT_LIMIT_REACHED", "INVITATION_ALREADY_PENDING"],
            429: ["RATE_LIMITED"],
        }
    ),
)
async def replace_tenant(
    apartment_id: uuid.UUID,
    user_id: uuid.UUID,
    body: ReplaceTenantRequest,
    request: Request,
    session: DbSession,
    user: CurrentUserDTO = Depends(get_bearer_user),
    accounts: AccountService = Depends(get_account_service),
) -> InvitationView:
    """End a tenant's membership and invite the new e-mail, in one transaction."""
    view = await accounts.replace_tenant(user, apartment_id, user_id, body.email)
    await _queue_after_commit(request, session)
    return view


@router.get(
    "/users",
    response_model=PeopleResponse,
    responses=error_responses({**SIGNED_IN, 403: ["FORBIDDEN"]}),
)
async def list_people(
    user: CurrentUserDTO = Depends(get_bearer_user),
    accounts: AccountService = Depends(get_account_service),
) -> PeopleResponse:
    """The chairman's list of people, under the badge rules (no name beyond consent)."""
    return await accounts.people(user)


@router.delete(
    "/users/{user_id}/memberships/{membership_id}",
    status_code=204,
    responses=error_responses(
        {
            **SIGNED_IN,
            403: ["FORBIDDEN"],
            404: ["MEMBERSHIP_NOT_FOUND", "USER_NOT_FOUND"],
            409: ["FOUR_EYES_REQUIRED"],
        }
    ),
)
async def end_membership(
    user_id: uuid.UUID,
    membership_id: uuid.UUID,
    user: CurrentUserDTO = Depends(get_bearer_user),
    accounts: AccountService = Depends(get_account_service),
) -> Response:
    await accounts.end_membership(user, user_id, membership_id)
    return Response(status_code=204)


@router.put(
    "/users/{user_id}/role",
    response_model=RoleUpdateResponse,
    responses=error_responses(
        {**SIGNED_IN, 403: ["FORBIDDEN"], 404: ["USER_NOT_FOUND"], 409: ["LAST_CHAIRMAN"]}
    ),
)
async def set_role(
    user_id: uuid.UUID,
    body: RoleUpdate,
    user: CurrentUserDTO = Depends(get_bearer_user),
    accounts: AccountService = Depends(get_account_service),
) -> RoleUpdateResponse:
    return await accounts.set_role(user, user_id, body.building_role)


@router.delete(
    "/users/{user_id}",
    status_code=204,
    responses=error_responses(
        {
            **SIGNED_IN,
            403: ["FORBIDDEN"],
            404: ["USER_NOT_FOUND"],
            409: ["LAST_CHAIRMAN", "FOUR_EYES_REQUIRED"],
        }
    ),
)
async def close_account(
    user_id: uuid.UUID,
    user: CurrentUserDTO = Depends(get_bearer_user),
    accounts: AccountService = Depends(get_account_service),
) -> Response:
    """Close an account: signed out everywhere, personal data removed."""
    await accounts.close(user, user_id)
    return Response(status_code=204)


# --- Ending owner access (epic E16) --------------------------------------------------------------


@router.post(
    "/me/memberships/{membership_id}/end",
    response_model=OwnEndResponse,
    responses=error_responses(
        {**SIGNED_IN, 403: ["REAUTHENTICATION_REQUIRED"], 404: ["MEMBERSHIP_NOT_FOUND"]}
    ),
)
async def end_own_membership(
    membership_id: uuid.UUID,
    body: OwnEndRequest,
    request: Request,
    user: CurrentUserDTO = Depends(get_bearer_user),
    accounts: AccountService = Depends(get_account_service),
) -> OwnEndResponse:
    """End one's own membership ("I no longer have this object"); needs a fresh sign-in."""
    return await accounts.end_own(user, _claims(request), membership_id, body.reason_code)


def get_owner_access_service(request: Request, session: DbSession) -> OwnerAccessService:
    return OwnerAccessService(session, request.app.state.settings)


OWNER_ACCESS_ERRORS = {
    **SIGNED_IN,
    403: ["FORBIDDEN", "ACTOR_IS_PARTY", "PROPOSER_NOT_ALLOWED"],
}


@router.get(
    "/apartments/{apartment_id}/memberships",
    response_model=ObjectMembersResponse,
    responses=error_responses(OWNER_ACCESS_ERRORS),
)
async def object_memberships(
    apartment_id: uuid.UUID,
    user: CurrentUserDTO = Depends(get_bearer_user),
    service: OwnerAccessService = Depends(get_owner_access_service),
) -> ObjectMembersResponse:
    """The object's active memberships, for a board member who may propose an end."""
    return await service.members(user, apartment_id)


@router.post(
    "/memberships/{membership_id}/end-requests",
    status_code=201,
    response_model=EndRequestView,
    responses=error_responses(
        {
            **OWNER_ACCESS_ERRORS,
            404: ["MEMBERSHIP_NOT_FOUND"],
            409: ["END_REQUEST_PENDING", "NOT_OWNER_ACCESS"],
        }
    ),
)
async def propose_end(
    membership_id: uuid.UUID,
    body: EndRequestCreate,
    user: CurrentUserDTO = Depends(get_bearer_user),
    service: OwnerAccessService = Depends(get_owner_access_service),
) -> EndRequestView:
    """Propose ending someone's owner access; another board member confirms."""
    return await service.propose(user, membership_id, body.reason_code)


@router.get(
    "/end-requests",
    response_model=EndRequestsResponse,
    responses=error_responses({**SIGNED_IN, 403: ["FORBIDDEN"]}),
)
async def end_requests(
    status: EndRequestStatus | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Offset = 0,
    user: CurrentUserDTO = Depends(get_bearer_user),
    service: OwnerAccessService = Depends(get_owner_access_service),
) -> EndRequestsResponse:
    """End requests of the building, newest first, for the board."""
    return await service.list_requests(user, status, limit, offset)


DECIDE_ERRORS = {
    **SIGNED_IN,
    403: ["FORBIDDEN", "ACTOR_IS_PARTY", "BOARD_ROLE_TOO_RECENT"],
    404: ["END_REQUEST_NOT_FOUND"],
    409: ["END_REQUEST_STALE", "NOT_CONFIRMABLE_YET"],
}


@router.post(
    "/end-requests/{request_id}/confirm",
    response_model=EndRequestView,
    responses=error_responses(DECIDE_ERRORS),
)
async def confirm_end_request(
    request_id: uuid.UUID,
    user: CurrentUserDTO = Depends(get_bearer_user),
    service: OwnerAccessService = Depends(get_owner_access_service),
) -> EndRequestView:
    """A second board member ends the owner access (a board of one: the proposer after 14 days)."""
    return await service.confirm(user, request_id)


@router.post(
    "/end-requests/{request_id}/reject",
    response_model=EndRequestView,
    responses=error_responses(DECIDE_ERRORS),
)
async def reject_end_request(
    request_id: uuid.UUID,
    user: CurrentUserDTO = Depends(get_bearer_user),
    service: OwnerAccessService = Depends(get_owner_access_service),
) -> EndRequestView:
    """Another board member turns the proposal down; the person is not told."""
    return await service.reject(user, request_id)


@router.post(
    "/end-requests/{request_id}/cancel",
    response_model=EndRequestView,
    responses=error_responses(
        {
            **SIGNED_IN,
            403: ["FORBIDDEN"],
            404: ["END_REQUEST_NOT_FOUND"],
            409: ["END_REQUEST_STALE"],
        }
    ),
)
async def cancel_end_request(
    request_id: uuid.UUID,
    user: CurrentUserDTO = Depends(get_bearer_user),
    service: OwnerAccessService = Depends(get_owner_access_service),
) -> EndRequestView:
    """The proposer withdraws a pending request."""
    return await service.cancel(user, request_id)


@router.post(
    "/memberships/{membership_id}/restore",
    response_model=RestoreResponse,
    responses=error_responses(
        {
            **OWNER_ACCESS_ERRORS,
            404: ["MEMBERSHIP_NOT_FOUND"],
            409: ["RESTORE_WINDOW_PASSED", "NOT_RESTORABLE"],
        }
    ),
)
async def restore_membership(
    membership_id: uuid.UUID,
    user: CurrentUserDTO = Depends(get_bearer_user),
    service: OwnerAccessService = Depends(get_owner_access_service),
) -> RestoreResponse:
    """Within 14 days of an end, give the membership back with its start and privacy mode."""
    return await service.restore(user, membership_id)


@router.post(
    "/memberships/{membership_id}/undo-invitation",
    response_model=UndoResponse,
    responses=error_responses(
        {
            **SIGNED_IN,
            403: ["FORBIDDEN"],
            404: ["MEMBERSHIP_NOT_FOUND"],
            409: ["UNDO_WINDOW_PASSED", "NOT_UNDOABLE"],
        }
    ),
)
async def undo_invitation(
    membership_id: uuid.UUID,
    user: CurrentUserDTO = Depends(get_bearer_user),
    service: OwnerAccessService = Depends(get_owner_access_service),
) -> UndoResponse:
    """The chairman undoes their own mistaken invitation within 72 hours."""
    return await service.undo_invitation(user, membership_id)


@router.get(
    "/membership-log",
    response_model=MembershipLogResponse,
    responses=error_responses({**SIGNED_IN, 403: ["FORBIDDEN"]}),
)
async def membership_log(
    apartment_id: uuid.UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Offset = 0,
    user: CurrentUserDTO = Depends(get_bearer_user),
    service: OwnerAccessService = Depends(get_owner_access_service),
) -> MembershipLogResponse:
    """Every change of people, newest first, for the board."""
    return await service.log(user, apartment_id, limit, offset)


CORRECTION_ERRORS = {
    **SIGNED_IN,
    403: ["FORBIDDEN", "ACTOR_IS_PARTY"],
    404: ["LOG_ENTRY_NOT_FOUND"],
    409: ["NOT_CORRECTABLE", "END_REQUEST_STALE"],
}


@router.post(
    "/membership-log/{log_id}/corrections",
    response_model=CorrectionView,
    responses={202: {"model": CorrectionView}, **error_responses(CORRECTION_ERRORS)},
)
async def correct_log_entry(
    log_id: uuid.UUID,
    body: CorrectionCreate,
    response: Response,
    user: CurrentUserDTO = Depends(get_bearer_user),
    service: OwnerAccessService = Depends(get_owner_access_service),
) -> CorrectionView:
    """A new reason for an end: at once while the account exists (200), else pending for a
    second board member (202)."""
    view, pending = await service.correct(user, log_id, body.reason_code)
    if pending:
        response.status_code = 202
    return view


@router.get(
    "/membership-log/corrections",
    response_model=CorrectionsResponse,
    responses=error_responses({**SIGNED_IN, 403: ["FORBIDDEN"]}),
)
async def log_corrections(
    status: CorrectionStatus | None = None,
    user: CurrentUserDTO = Depends(get_bearer_user),
    service: OwnerAccessService = Depends(get_owner_access_service),
) -> CorrectionsResponse:
    """Corrections of the log, for the board (pending ones wait for a second board member)."""
    return await service.corrections(user, status)


@router.post(
    "/membership-log/corrections/{correction_id}/confirm",
    response_model=CorrectionView,
    responses=error_responses(CORRECTION_ERRORS),
)
async def confirm_correction(
    correction_id: uuid.UUID,
    user: CurrentUserDTO = Depends(get_bearer_user),
    service: OwnerAccessService = Depends(get_owner_access_service),
) -> CorrectionView:
    return await service.decide_correction(user, correction_id, confirm=True)


@router.post(
    "/membership-log/corrections/{correction_id}/reject",
    response_model=CorrectionView,
    responses=error_responses(CORRECTION_ERRORS),
)
async def reject_correction(
    correction_id: uuid.UUID,
    user: CurrentUserDTO = Depends(get_bearer_user),
    service: OwnerAccessService = Depends(get_owner_access_service),
) -> CorrectionView:
    return await service.decide_correction(user, correction_id, confirm=False)


# --- Password (A5) -------------------------------------------------------------------------------


def get_password_service(request: Request, session: DbSession) -> PasswordService:
    return PasswordService(session, request.app.state.settings, request.app.state.auth_passwords)


REAUTH_ERRORS = {
    **SIGNED_IN,
    403: ["REAUTHENTICATION_REQUIRED"],
    422: ["VALIDATION_ERROR", "PASSWORD_TOO_WEAK"],
    429: ["RATE_LIMITED"],
}


@router.post(
    "/password/login",
    response_model=SessionResponse,
    responses=error_responses({401: ["INVALID_CREDENTIALS"], 429: ["RATE_LIMITED"], **CSRF_ERRORS}),
    dependencies=[Depends(require_csrf_header)],
)
async def password_login(
    body: PasswordLoginRequest,
    request: Request,
    response: Response,
    passwords: PasswordService = Depends(get_password_service),
) -> SessionResponse:
    """Sign in with the e-mail and the password; one generic 401 for every failure."""
    issued = await passwords.login(
        body.email, body.password, client_address(request), request.headers.get("user-agent")
    )
    _set_new_session_cookie(response, issued)
    return issued.response


@router.get("/password", response_model=PasswordStatus, responses=error_responses(SIGNED_IN))
async def password_status(
    user: CurrentUserDTO = Depends(get_bearer_user),
    passwords: PasswordService = Depends(get_password_service),
) -> PasswordStatus:
    """Whether the caller's own account has a password (the Security page)."""
    return PasswordStatus(is_set=await passwords.is_set(user.id))


@router.put("/password", status_code=204, responses=error_responses(REAUTH_ERRORS))
async def set_password(
    body: PasswordUpdate,
    request: Request,
    session: DbSession,
    user: CurrentUserDTO = Depends(get_bearer_user),
    passwords: PasswordService = Depends(get_password_service),
) -> Response:
    """Set or change the password: a recent sign-in or the current password. The other sessions
    end and a notice goes to the e-mail."""
    mail = await passwords.set_password(
        user, _claims(request), body.new_password, body.current_password, client_address(request)
    )
    await _send_after_commit(request, session, [mail] if mail else [])
    return Response(status_code=204)


@router.delete("/password", status_code=204, responses=error_responses(REAUTH_ERRORS))
async def remove_password(
    request: Request,
    session: DbSession,
    body: PasswordRemove | None = None,
    user: CurrentUserDTO = Depends(get_bearer_user),
    passwords: PasswordService = Depends(get_password_service),
) -> Response:
    """Remove the password, so only the e-mail link signs in."""
    mail = await passwords.remove_password(
        user,
        _claims(request),
        body.current_password if body else None,
        client_address(request),
    )
    await _send_after_commit(request, session, [mail] if mail else [])
    return Response(status_code=204)


# --- Join codes on paper (E13 R4c) -------------------------------------------------------------

DEMO_NOT_FOUND = {404: ["NOT_FOUND"]}


def get_join_service(
    request: Request, session: DbSession, outbox: EventOutbox = Depends(get_event_outbox)
) -> JoinService:
    """404 NOT_FOUND in demo mode (raised by the service), like an unknown route."""
    return JoinService(session, request.app.state.settings, outbox)


@router.post(
    "/join-codes",
    status_code=201,
    response_model=JoinCodesIssued,
    responses=error_responses(
        {**SIGNED_IN, 403: ["FORBIDDEN"], 404: ["APARTMENT_NOT_FOUND", "NOT_FOUND"]}
    ),
)
async def issue_join_codes(
    body: JoinCodesIssue,
    join: JoinService = Depends(get_join_service),  # first: 404 in demo mode before 401
    user: CurrentUserDTO = Depends(get_bearer_user),
) -> JoinCodesIssued:
    """The chairman: one new code per apartment, shown only in this answer."""
    return await join.issue(user, body.apartment_ids)


@router.get(
    "/join-codes",
    response_model=list[JoinCodeView],
    responses=error_responses({**SIGNED_IN, 403: ["FORBIDDEN"], **DEMO_NOT_FOUND}),
)
async def list_join_codes(
    join: JoinService = Depends(get_join_service),  # first: 404 in demo mode before 401
    user: CurrentUserDTO = Depends(get_bearer_user),
) -> list[JoinCodeView]:
    """The chairman: the unused, unexpired codes, without the codes themselves."""
    return await join.codes(user)


@router.delete(
    "/join-codes/{code_id}",
    status_code=204,
    responses=error_responses(
        {**SIGNED_IN, 403: ["FORBIDDEN"], 404: ["JOIN_CODE_NOT_FOUND", "NOT_FOUND"]}
    ),
)
async def cancel_join_code(
    code_id: uuid.UUID,
    join: JoinService = Depends(get_join_service),  # first: 404 in demo mode before 401
    user: CurrentUserDTO = Depends(get_bearer_user),
) -> Response:
    await join.cancel(user, code_id)
    return Response(status_code=204)


@router.get(
    "/join/privacy-notice",
    response_model=PrivacyNotice,
    responses=error_responses({**DEMO_NOT_FOUND, 422: ["VALIDATION_ERROR"]}),
)
async def join_privacy_notice(
    locale: str | None = None,  # any value other than et or en gets en
    join: JoinService = Depends(get_join_service),
) -> PrivacyNotice:
    """No sign-in: the association's own notice, or the platform's template."""
    return await join.privacy_notice(locale)


@router.post(
    "/join/lookup",
    response_model=JoinTarget,
    responses=error_responses(
        {
            400: ["INVALID_JOIN_CODE"],
            **DEMO_NOT_FOUND,
            422: ["VALIDATION_ERROR"],
            429: ["RATE_LIMITED"],
        }
    ),
)
async def join_lookup(
    body: JoinLookup, request: Request, join: JoinService = Depends(get_join_service)
) -> JoinTarget:
    """No sign-in, step 1: the building and the apartment of a code, for the person to confirm."""
    return await join.lookup(body.join_code, client_address(request))


@router.post(
    "/join",
    status_code=202,
    response_model=JoinAccepted,
    responses=error_responses(
        {
            400: ["INVALID_JOIN_CODE"],
            **DEMO_NOT_FOUND,
            422: ["VALIDATION_ERROR"],
            429: ["RATE_LIMITED"],
        }
    ),
)
async def join_submit(
    body: JoinSubmit, request: Request, join: JoinService = Depends(get_join_service)
) -> JoinAccepted:
    """No sign-in, step 2: use the code up and leave a request for the chairman."""
    await join.submit(body, client_address(request))
    return JoinAccepted()


@router.get(
    "/join-requests",
    response_model=list[JoinRequestView],
    responses=error_responses({**SIGNED_IN, 403: ["FORBIDDEN"], **DEMO_NOT_FOUND}),
)
async def list_join_requests(
    join: JoinService = Depends(get_join_service),  # first: 404 in demo mode before 401
    user: CurrentUserDTO = Depends(get_bearer_user),
) -> list[JoinRequestView]:
    """The chairman: the waiting requests with what each person typed, until the decision."""
    return await join.requests(user)


@router.post(
    "/join-requests/{request_id}/confirm",
    response_model=InvitationView,
    responses=error_responses(
        {
            **SIGNED_IN,
            403: ["FORBIDDEN"],
            404: ["JOIN_REQUEST_NOT_FOUND", "NOT_FOUND"],
            429: ["RATE_LIMITED"],
        }
    ),
)
async def confirm_join_request(
    request_id: uuid.UUID,
    request: Request,
    session: DbSession,
    join: JoinService = Depends(get_join_service),  # first: 404 in demo mode before 401
    user: CurrentUserDTO = Depends(get_bearer_user),
) -> InvitationView:
    """The chairman: an ordinary OWNER invitation to the request's e-mail, queued."""
    view = await join.confirm(user, request_id)
    await _queue_after_commit(request, session)
    return view


@router.post(
    "/join-requests/{request_id}/reject",
    status_code=204,
    responses=error_responses(
        {**SIGNED_IN, 403: ["FORBIDDEN"], 404: ["JOIN_REQUEST_NOT_FOUND", "NOT_FOUND"]}
    ),
)
async def reject_join_request(
    request_id: uuid.UUID,
    join: JoinService = Depends(get_join_service),  # first: 404 in demo mode before 401
    user: CurrentUserDTO = Depends(get_bearer_user),
) -> Response:
    await join.reject(user, request_id)
    return Response(status_code=204)


@router.get(
    "/join-decisions",
    response_model=list[JoinDecisionView],
    responses=error_responses({**SIGNED_IN, 403: ["FORBIDDEN"], **DEMO_NOT_FOUND}),
)
async def list_join_decisions(
    limit: int = Query(default=50, ge=1, le=100),
    offset: Offset = 0,
    join: JoinService = Depends(get_join_service),  # first: 404 in demo mode before 401
    user: CurrentUserDTO = Depends(get_bearer_user),
) -> list[JoinDecisionView]:
    """The chairman and the board: what was decided, without personal data."""
    return await join.decisions(user, limit, offset)
