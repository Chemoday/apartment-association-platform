"""Invitations, registration and accepting (task E7/A4, docs/API.md section 7, "Invitations").

An invitation is the only way into the system and the only way to another apartment or a staff
role. No account exists until it is accepted: a new person registers through the link; a person
with an account signs in and accepts. Nothing here tells an inviter whether an e-mail has an
account: every invitation answers the same and sends the same e-mail.

Invitation e-mails go through the queue (epic E13 R4a, src/modules/auth/queue.py): an invitation
is stored with its e-mail due, and the link is made only when the queue sends it (claim_due), so
the plain token lives only in memory. The e-mails of resend_for_sign_in and of the first chairman
are returned as AuthMail values and sent right after the commit. Nothing personal is logged.

The package's public services (docs/ARCHITECTURE.md 4.1); its files are private to module auth.
"""

from src.modules.auth.invitations.acceptance import InvitationAcceptanceService
from src.modules.auth.invitations.bulk import BulkInvitationService
from src.modules.auth.invitations.delivery import InvitationQueueService, QueuedMail
from src.modules.auth.invitations.issuing import InvitationService
from src.modules.auth.invitations.store import delete_old_invitations, delivery_of, offered_locales

__all__ = [
    "BulkInvitationService",
    "InvitationAcceptanceService",
    "InvitationQueueService",
    "InvitationService",
    "QueuedMail",
    "delete_old_invitations",
    "delivery_of",
    "offered_locales",
]
