"""Errors shared by the flows of module auth (docs/API.md section 7, "Error codes")."""

from src.core.exceptions import DomainError, not_found
from src.modules.auth.schemas import PasswordWeakness


def invalid_link() -> DomainError:
    # One answer for unknown, used, expired or no longer applicable links: the cause is never told.
    return DomainError(
        status_code=400, error_code="INVALID_LINK", message="This link cannot be used."
    )


def rate_limited(wait: int) -> DomainError:
    return DomainError(
        status_code=429,
        error_code="RATE_LIMITED",
        message="Too many attempts; try again later.",
        extra={"retry_after_seconds": wait},
        headers={"Retry-After": str(wait)},
    )


def forbidden() -> DomainError:
    return DomainError(status_code=403, error_code="FORBIDDEN", message="You cannot do this.")


def conflict(error_code: str, message: str) -> DomainError:
    return DomainError(status_code=409, error_code=error_code, message=message)


def invitation_not_found() -> DomainError:
    return not_found("INVITATION_NOT_FOUND", "No such invitation.")


def apartment_not_found() -> DomainError:
    return not_found("APARTMENT_NOT_FOUND", "No such apartment.")


def membership_not_found() -> DomainError:
    return not_found("MEMBERSHIP_NOT_FOUND", "No such membership.")


def user_not_found() -> DomainError:
    return not_found("USER_NOT_FOUND", "No such person.")


def invalid_credentials() -> DomainError:
    # One answer for every failed password login: the cause is never told.
    return DomainError(
        status_code=401,
        error_code="INVALID_CREDENTIALS",
        message="The e-mail or the password is wrong.",
    )


def reauthentication_required() -> DomainError:
    return DomainError(
        status_code=403,
        error_code="REAUTHENTICATION_REQUIRED",
        message="Enter the current password, or sign in again with an e-mail link.",
    )


def password_too_weak(reason: PasswordWeakness) -> DomainError:
    return DomainError(
        status_code=422,
        error_code="PASSWORD_TOO_WEAK",
        message="Choose a longer or less common password; a phrase of a few words works well.",
        extra={"reason": reason.value},
    )


def unknown_user() -> DomainError:
    # The same answer get_current_user gives for a closed account.
    return DomainError(
        status_code=401,
        error_code="UNKNOWN_USER",
        message="The user does not exist or is deactivated.",
        headers={"WWW-Authenticate": "Bearer"},
    )


def locale_not_offered() -> DomainError:
    """A language other than the instance default or en (docs/API.md 7, E13 R4a)."""
    return DomainError(
        status_code=422,
        error_code="VALIDATION_ERROR",
        message="The request is invalid.",
        extra={
            "errors": [
                {
                    "loc": ["body", "locale"],
                    "message": "this language is not offered",
                    "type": "value_error",
                }
            ]
        },
    )


def bulk_list_too_long() -> DomainError:
    return DomainError(
        status_code=422,
        error_code="BULK_LIST_TOO_LONG",
        message="The list is longer than 1 MB or than twice the number of apartments.",
    )


def four_eyes_required() -> DomainError:
    """Epic E16: owner access ends only through an end request or by the owner themselves."""
    return DomainError(
        status_code=409,
        error_code="FOUR_EYES_REQUIRED",
        message="Owner access ends through an end request that another board member confirms.",
    )


# --- Ending owner access (epic E16, docs/API.md section 7) ----------------------------------------


def actor_is_party() -> DomainError:
    return DomainError(
        403, "ACTOR_IS_PARTY", "You have this object yourself: another board member decides."
    )


def proposer_not_allowed() -> DomainError:
    return DomainError(403, "PROPOSER_NOT_ALLOWED", "The chairman proposes this.")


def not_confirmable_yet() -> DomainError:
    return DomainError(
        409,
        "NOT_CONFIRMABLE_YET",
        "Another board member confirms this, or you once the wait is over.",
    )


def board_role_too_recent() -> DomainError:
    return DomainError(
        403,
        "BOARD_ROLE_TOO_RECENT",
        "Only someone who was on the board before this was proposed confirms it.",
    )


def not_owner_access() -> DomainError:
    return DomainError(
        409, "NOT_OWNER_ACCESS", "Only owner access needs a request; end it directly."
    )


def end_request_pending() -> DomainError:
    return DomainError(409, "END_REQUEST_PENDING", "A change is already pending for this person.")


def end_request_not_found() -> DomainError:
    return DomainError(404, "END_REQUEST_NOT_FOUND", "No such end request.")


def end_request_stale() -> DomainError:
    """Also answers a correction that is no longer pending (docs/API.md section 7)."""
    return DomainError(409, "END_REQUEST_STALE", "The request is no longer pending; reload.")


def not_restorable() -> DomainError:
    return DomainError(
        409,
        "NOT_RESTORABLE",
        "The membership is active, the person ended it themselves, or the account was erased.",
    )


def restore_window_passed() -> DomainError:
    return DomainError(409, "RESTORE_WINDOW_PASSED", "More than 14 days have passed.")


def not_undoable() -> DomainError:
    return DomainError(
        409, "NOT_UNDOABLE", "Only a membership your invitation opened can be undone."
    )


def undo_window_passed() -> DomainError:
    return DomainError(409, "UNDO_WINDOW_PASSED", "More than 72 hours have passed.")


def log_entry_not_found() -> DomainError:
    """Also answers an unknown correction (docs/API.md section 7)."""
    return DomainError(404, "LOG_ENTRY_NOT_FOUND", "No such log entry.")


def not_correctable() -> DomainError:
    return DomainError(409, "NOT_CORRECTABLE", "Only the reason of an end is corrected.")
