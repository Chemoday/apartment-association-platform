"""Pure rules of the auth module (no database access; unit-tested directly).

docs/ARCHITECTURE.md section 4 and docs/API.md section 7.
"""

import hashlib
import hmac
import ipaddress
import math
import re
import secrets
import unicodedata
from collections.abc import Collection, Sequence
from datetime import datetime, timedelta
from enum import StrEnum
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING

from src.core.config import NON_PRODUCTION_ENVIRONMENTS, Settings
from src.modules.auth.schemas import (
    ConnectionStatus,
    DeviceKind,
    InvitationStatus,
    PasswordWeakness,
    StaffRole,
)
from src.modules.property.schemas import BOARD_ROLES, BoardMemberDTO, BuildingRole, Locale

if TYPE_CHECKING:
    from src.plugins.registry import PluginRegistry

MIN_SECRET_BYTES = 32
REFRESH_TOKEN_BYTES = 32
# Two tabs refreshing at once: the token just replaced still gets an access token (no cookie).
REFRESH_GRACE = timedelta(seconds=60)
# Environments that may run with test-only shortcuts (fail closed for any other name).
REFRESH_COOKIE = "__Secure-refresh"
REFRESH_COOKIE_PATH = "/api/v1/auth"
CSRF_HEADER = "X-Requested-With"
# Expired or revoked sessions are kept this long for the sessions list, then deleted.
SESSION_RETENTION = timedelta(days=7)
# stats/1 `active_last_7_days`: accounts with a session used this recently. An ended session is
# deleted SESSION_RETENTION after it ends, so the kept sessions answer for at most that long.
ACTIVE_WINDOW = timedelta(days=7)
EMAIL_PLUGIN = "common.email_smtp"

# Sign-in links (docs/API.md 7): valid this long, and the silent limits on asking for them.
MAGIC_LINK_TTL = timedelta(minutes=15)
LINK_PATH = "/login/link"
LINKS_PER_EMAIL_AND_IP_PER_HOUR = 5
LINKS_PER_EMAIL_PER_DAY = 20
LINKS_PER_IP_PER_HOUR = 20
REDEEMS_PER_IP_PER_HOUR = 20
ATTEMPT_RETENTION = timedelta(hours=24)

# Invitations (docs/API.md 7): the link lives a week, the registration form half an hour.
INVITATION_TTL = timedelta(days=7)
REGISTRATION_TTL = timedelta(minutes=30)
INVITATIONS_PER_INVITER_PER_HOUR = 10
# Expired, accepted or ended invitations are kept this long, then deleted (docs/SCHEMA.md 7).
INVITATION_RETENTION = timedelta(days=30)

# The invitation queue (E13 R4a, docs/ARCHITECTURE.md 4.9): a batch of claimed e-mails, each send
# cut off after the timeout; the lease outlasts a whole batch of timed-out sends, so no second run
# re-claims (and re-links) an e-mail still being sent. A claimed e-mail is due again after the
# lease (a crashed attempt); a failed one after these delays, then every INVITATION_RETRY_LAST.
INVITATION_SEND_BATCH = 10
INVITATION_SEND_TIMEOUT = timedelta(seconds=30)
INVITATION_SEND_LEASE = INVITATION_SEND_BATCH * INVITATION_SEND_TIMEOUT + timedelta(minutes=1)
INVITATION_RETRY_DELAYS = (
    timedelta(minutes=1),
    timedelta(minutes=5),
    timedelta(minutes=15),
    timedelta(minutes=60),
)
INVITATION_RETRY_LAST = timedelta(hours=3)
# After this many refusals of the mail server in a row the queue gives up: delivery FAILED until a
# resend (owner, 2026-11-22). Without any working e-mail (no plugin; demo mode without
# AUTH_MAIL_IN_DEMO) nothing counts: the invitation waits, tried again every hour.
INVITATION_MAX_FAILED_SENDS = 8
INVITATION_UNAVAILABLE_RETRY = timedelta(hours=1)


# The e-mails of ending owner access are kept this long after they went out or found no address
# (docs/SCHEMA.md, auth_access_mails), except those of a request that is still pending.
ACCESS_MAIL_RETENTION = timedelta(days=90)


def invitation_retry_delay(attempt: int) -> timedelta:
    """The wait after failed attempt number `attempt` (from 1)."""
    if 1 <= attempt <= len(INVITATION_RETRY_DELAYS):
        return INVITATION_RETRY_DELAYS[attempt - 1]
    return INVITATION_RETRY_LAST


# Passwords (A5, docs/API.md 7). Lengths count Unicode code points after NFKC.
PASSWORD_PROVIDER = "password"
MIN_PASSWORD_LENGTH = 15
MAX_PASSWORD_LENGTH = 128
MAX_PASSWORD_FIELD = 1024  # longer request fields are a 422 VALIDATION_ERROR
MIN_DISTINCT_CHARACTERS = 5
COMMON_PASSWORDS_FILE = Path(__file__).with_name("common_passwords.txt")
# Changing or removing a password without the current one needs a sign-in this recent.
RECENT_SIGN_IN = timedelta(minutes=10)
# Login throttling: failures within the window, then a growing delay; never a lockout. The window
# is a day (owner decision, review of A5): a shorter one than the delay cap would let the delay
# start over before it reaches the cap.
PASSWORD_WINDOW = timedelta(hours=24)
PASSWORD_FAILURES_PER_EMAIL_AND_IP = 5
PASSWORD_FAILURES_PER_IP = 30
PASSWORD_FAILURES_PER_EMAIL_PER_DAY = 100  # then the password waits for an e-mail link sign-in
PASSWORD_FIRST_DELAY = timedelta(seconds=30)
PASSWORD_MAX_DELAY = timedelta(minutes=15)


def email_subject(email: str) -> str:
    return f"email:{email}"


def client_key(address: str) -> str:
    """What the per-address limits count: an IPv4 address, or the /64 of an IPv6 address (one
    household or device usually holds a whole /64, so counting /128s would be no limit)."""
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return address
    if ip.version == 6 and ip.ipv4_mapped is not None:  # "::ffff:198.51.100.1" is IPv4
        return str(ip.ipv4_mapped)
    if ip.version == 6:
        return str(ipaddress.ip_network(f"{ip}/64", strict=False))
    return str(ip)


def ip_subject(address: str) -> str:
    return f"ip:{client_key(address)}"


def pair_subject(email: str, address: str) -> str:
    return f"pair:{email}|{client_key(address)}"


def user_subject(user_id: object) -> str:
    return f"user:{user_id}"


def mask_email(email: str) -> str:
    """'nina@example.com' -> 'n***@example.com': enough to recognise, not to read."""
    local, _, domain = email.rpartition("@")
    return f"{local[:1]}***@{domain}" if local else f"***@{domain}"


def invitation_status(
    *, accepted: bool, applies: bool, expires_at: datetime, now: datetime
) -> InvitationStatus:
    """What an invitation looks like to the people who may see it."""
    if accepted:
        return InvitationStatus.ACCEPTED
    if not applies:
        return InvitationStatus.NO_LONGER_VALID
    if expires_at <= now:
        return InvitationStatus.EXPIRED
    return InvitationStatus.PENDING


# Join codes on paper (E13 R4c, docs/API.md 7): Crockford's Base32, 10 characters (~50 bits).
JOIN_CODE_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
JOIN_CODE_LENGTH = 10
JOINS_PER_IP_PER_HOUR = 20  # lookups and submits of the public join page together
JOIN_REQUEST_RETENTION = timedelta(days=30)  # an undecided request, then EXPIRED
JOIN_CODE_RETENTION = timedelta(days=30)  # a used, cancelled or expired code
_JOIN_CODE_LOOKALIKES = str.maketrans({"I": "1", "L": "1", "O": "0"})


def new_join_code() -> str:
    """A random code in its canonical form (no hyphens)."""
    return "".join(secrets.choice(JOIN_CODE_ALPHABET) for _ in range(JOIN_CODE_LENGTH))


def format_join_code(code: str) -> str:
    """`K7QFM3TX9R` -> `K7QF-M3TX-9R`, as printed."""
    return f"{code[:4]}-{code[4:8]}-{code[8:]}"


def normalise_join_code(typed: str) -> str | None:
    """The canonical form of what a person typed (case, hyphens and spaces ignored, look-alikes
    mapped), or None when it cannot be a code."""
    code = "".join(typed.split()).replace("-", "").upper().translate(_JOIN_CODE_LOOKALIKES)
    if len(code) != JOIN_CODE_LENGTH or any(c not in JOIN_CODE_ALPHABET for c in code):
        return None
    return code


def join_code_subject(code: str) -> str:
    """What the keyed hash of a join code is taken over."""
    return f"join:{code}"


def connection_status(
    *,
    owners: int,
    tenants: int,
    on_paper: bool,
    invited: bool,
    newest_expired_unused: bool,
    join_request: bool = False,
    code_issued: bool = False,
) -> ConnectionStatus:
    """The status of an apartment in the connection overview (E13 R4b, docs/API.md 7): the
    first that applies. `invited`: an OWNER invitation is pending; `join_request`: a join request
    waits (R4c); `code_issued`: an unused join code (R4c); `newest_expired_unused`: the newest of
    the OWNER invitations and join codes ran out unused."""
    if owners > 0:
        return ConnectionStatus.CONNECTED
    if join_request:
        return ConnectionStatus.JOIN_REQUEST
    if invited:
        return ConnectionStatus.INVITED
    if code_issued:
        return ConnectionStatus.CODE_ISSUED
    if tenants > 0:
        return ConnectionStatus.TENANT_ONLY
    if on_paper:
        return ConnectionStatus.PAPER
    if newest_expired_unused:
        return ConnectionStatus.EXPIRED
    return ConnectionStatus.NOT_INVITED


def staff_invitation_applies(current: BuildingRole, invited: StaffRole) -> bool:
    """Accepting never lowers anything: a staff role goes only to an account without one, except
    that a CHAIRMAN invitation raises any other role (the recovery of the first chairman)."""
    if current == BuildingRole.USER:
        return True
    return invited == StaffRole.CHAIRMAN and current != BuildingRole.CHAIRMAN


def sign_in_link(site_url: str, token: str) -> str:
    """The token travels in the fragment, so it never reaches a server or proxy log."""
    return f"{site_url}{LINK_PATH}#{token}"


def invitation_languages(locale: str) -> tuple[str, ...]:
    """The languages of an invitation e-mail, in order: its own, English, then the platform's
    other languages (docs/API.md section 7, "The language of an invitation"). The invitee may not
    read the e-mail's language, and nothing else tells which one they read."""
    order = [locale, Locale.EN.value, *(other.value for other in Locale)]
    return tuple(dict.fromkeys(order))


def demo_mail_allowed(email: str, domains: str) -> bool:
    """In demo mode with AUTH_DEMO_MAIL_DOMAINS set, only those recipient domains get mail."""
    allowed = {d.strip().lower() for d in domains.split(",") if d.strip()}
    return not allowed or email.rpartition("@")[2] in allowed


def validate_auth_settings(settings: Settings, plugins: "PluginRegistry | None" = None) -> None:
    """Refuse to start without the secrets every sign-in depends on (docs/ARCHITECTURE.md 4.7).

    Called by create_app, not by a field validator: Settings() is built at import time, and tools
    such as migrations must keep working without a .env.
    """
    if len(settings.JWT_SECRET_KEY.get_secret_value().encode()) < MIN_SECRET_BYTES:
        raise RuntimeError(f"JWT_SECRET_KEY of at least {MIN_SECRET_BYTES} bytes is required")
    if len(settings.AUTH_HASH_SECRET.get_secret_value().encode()) < MIN_SECRET_BYTES:
        raise RuntimeError(f"AUTH_HASH_SECRET of at least {MIN_SECRET_BYTES} bytes is required")
    if (
        settings.AUTH_ALLOW_SESSIONLESS_TOKENS
        and settings.ENVIRONMENT not in NON_PRODUCTION_ENVIRONMENTS
    ):
        raise RuntimeError(
            "AUTH_ALLOW_SESSIONLESS_TOKENS is only allowed for ENVIRONMENT local, dev or test"
        )
    if settings.AUTH_SESSION_MAX_DAYS < settings.AUTH_SESSION_IDLE_DAYS:
        raise RuntimeError("AUTH_SESSION_MAX_DAYS must not be shorter than AUTH_SESSION_IDLE_DAYS")
    if settings.AUTH_MAIL_IN_DEMO and settings.ENVIRONMENT not in NON_PRODUCTION_ENVIRONMENTS:
        raise RuntimeError("AUTH_MAIL_IN_DEMO is only allowed for ENVIRONMENT local, dev or test")
    if plugins is not None and plugins.is_enabled(EMAIL_PLUGIN) and not settings.PUBLIC_BASE_URL:
        raise RuntimeError("PUBLIC_BASE_URL is required with common.email_smtp (sign-in links)")


def keyed_hash(secret: str, value: str) -> str:
    """Hex HMAC-SHA-256 of a token (or a prefixed subject such as "ip:..."); never stored plain."""
    return hmac.new(secret.encode(), value.encode(), hashlib.sha256).hexdigest()


def new_refresh_token() -> str:
    return secrets.token_urlsafe(REFRESH_TOKEN_BYTES)


_MOBILE = re.compile(r"Mobi|Android|iPhone|iPad|iPod", re.IGNORECASE)
_BROWSER = re.compile(r"Mozilla/|Opera/", re.IGNORECASE)


def device_kind(user_agent: str | None) -> DeviceKind:
    """A coarse device class for the sessions list; the header itself is never stored."""
    if not user_agent or not _BROWSER.search(user_agent):
        return DeviceKind.UNKNOWN
    return DeviceKind.MOBILE_BROWSER if _MOBILE.search(user_agent) else DeviceKind.DESKTOP_BROWSER


def session_expiry(now: datetime, max_expires_at: datetime, idle: timedelta) -> datetime:
    """When a session expires after a use at `now`: the idle period, never past the cap."""
    return min(now + idle, max_expires_at)


class RefreshDecision(StrEnum):
    ROTATE = "ROTATE"  # the current token: replace it
    GRACE = "GRACE"  # replaced moments ago (another tab): a new access token, no new cookie
    REUSE = "REUSE"  # replaced long ago: treat as stolen and revoke the session
    EXPIRED = "EXPIRED"  # the session ended (revoked, idle or capped)


def refresh_decision(
    *,
    now: datetime,
    rotated_at: datetime | None,
    session_revoked_at: datetime | None,
    session_expires_at: datetime,
) -> RefreshDecision:
    if session_revoked_at is not None or now >= session_expires_at:
        return RefreshDecision.EXPIRED
    if rotated_at is None:
        return RefreshDecision.ROTATE
    if now - rotated_at <= REFRESH_GRACE:
        return RefreshDecision.GRACE
    return RefreshDecision.REUSE


# --- Passwords (A5) -------------------------------------------------------------------------------


def normalize_password(password: str) -> str:
    """NFKC, so the same letter typed on different keyboards gives the same password. Spaces and
    every script are kept as typed."""
    return unicodedata.normalize("NFKC", password)


def _common_form(password: str) -> str:
    """How passwords are compared with the list: case and spaces ignored."""
    return "".join(password.casefold().split())


@cache
def common_passwords() -> frozenset[str]:
    lines = COMMON_PASSWORDS_FILE.read_text(encoding="ascii").splitlines()
    return frozenset(
        _common_form(line) for line in lines if line.strip() and not line.startswith("#")
    )


def password_weakness(
    password: str, common: Collection[str] | None = None
) -> PasswordWeakness | None:
    """Why a new (normalized) password is refused, or None. No composition rules: a long phrase
    of words is the advice."""
    if len(password) < MIN_PASSWORD_LENGTH:
        return PasswordWeakness.TOO_SHORT
    if len(password) > MAX_PASSWORD_LENGTH:
        return PasswordWeakness.TOO_LONG
    common = common_passwords() if common is None else common
    if len(set(password)) < MIN_DISTINCT_CHARACTERS or _common_form(password) in common:
        return PasswordWeakness.TOO_COMMON
    return None


def is_recent_sign_in(auth_time: datetime | None, now: datetime) -> bool:
    """A token without auth_time never counts as recent."""
    return auth_time is not None and now - auth_time <= RECENT_SIGN_IN


def password_wait(failures: Sequence[datetime], limit: int, now: datetime) -> int | None:
    """Seconds to wait before the next password attempt, or None.

    `failures` are the counted failures in the window, oldest first. From `limit` failures on,
    the next attempt waits PASSWORD_FIRST_DELAY after the last failure, doubling with each further
    failure, at most PASSWORD_MAX_DELAY.
    """
    if len(failures) < limit:
        return None
    doublings = min(len(failures) - limit, 16)  # 30 s * 2**16 is far past the cap already
    delay = min(PASSWORD_FIRST_DELAY * 2**doublings, PASSWORD_MAX_DELAY)
    remaining = (failures[-1] + delay - now).total_seconds()
    return math.ceil(remaining) if remaining > 0 else None


# --- Ending owner access (epic E16, docs/API.md section 7) ---------------------------------------

ABSENCE = timedelta(days=30)  # a chairman signs in at least once per monthly reading period
BOARD_OF_ONE_WAIT = timedelta(days=14)  # the proposer confirms alone after this
ERASURE_PAUSE = timedelta(days=14)  # between someone else's end and the erasure of an empty account
RESTORE_WINDOW = timedelta(days=14)  # a restore within this of the end
UNDO_WINDOW = timedelta(hours=72)  # the undo of a mistaken invitation


class ActorRule(StrEnum):
    OK = "OK"
    OK_AS_PARTY = "OK_AS_PARTY"  # a sole chairman who is a party (decision 3 of E16)
    FORBIDDEN = "FORBIDDEN"
    ACTOR_IS_PARTY = "ACTOR_IS_PARTY"
    PROPOSER_NOT_ALLOWED = "PROPOSER_NOT_ALLOWED"
    NOT_CONFIRMABLE_YET = "NOT_CONFIRMABLE_YET"
    BOARD_ROLE_TOO_RECENT = "BOARD_ROLE_TOO_RECENT"  # joined the board after the proposal


def is_absent(last_active_at: datetime | None, now: datetime) -> bool:
    """A chairman is absent after 30 days without a sign-in or a refresh; no record is never
    absence (signing out changes nothing, demo mode never records)."""
    return last_active_at is not None and last_active_at < now - ABSENCE


def _member(board: Sequence[BoardMemberDTO], user_id: object) -> BoardMemberDTO | None:
    return next((member for member in board if member.user_id == user_id), None)


def proposer_rule(
    caller: object, board: Sequence[BoardMemberDTO], parties: Collection[object], now: datetime
) -> ActorRule:
    """Who may propose ending owner access to an object: a chairman who is not a party; a board
    member only when every active chairman is a party or absent; a chairman who is a party only
    when no other board member exists."""
    member = _member(board, caller)
    if member is None:
        return ActorRule.FORBIDDEN
    if caller in parties:
        alone = all(other.user_id == caller for other in board)
        if member.building_role == BuildingRole.CHAIRMAN and alone:
            return ActorRule.OK_AS_PARTY
        return ActorRule.ACTOR_IS_PARTY
    if member.building_role == BuildingRole.CHAIRMAN:
        return ActorRule.OK
    chairmen = [m for m in board if m.building_role == BuildingRole.CHAIRMAN]
    if all(c.user_id in parties or is_absent(c.last_active_at, now) for c in chairmen):
        return ActorRule.OK
    return ActorRule.PROPOSER_NOT_ALLOWED


def on_board_before(member: BoardMemberDTO, moment: datetime) -> bool:
    """Whether the member already held their board role at `moment` (RT-04): a role given after a
    proposal never confirms it, so a chairman cannot make the second pair of eyes themselves. A
    role without a record in the log is older than the log, so it counts."""
    return member.board_since is None or member.board_since < moment


def other_confirmer_exists(
    proposer: object,
    board: Sequence[BoardMemberDTO],
    parties: Collection[object],
    now: datetime,
    proposed_at: datetime,
) -> bool:
    """Someone besides the proposer who could confirm: a board member who is no party, not
    absent, and on the board before the proposal. An absent chairman does not count, or the board
    member who proposes in their place could never get the change confirmed (it waits like a
    board of one instead); one who comes back may still confirm."""
    return any(
        m.user_id != proposer
        and m.user_id not in parties
        and not is_absent(m.last_active_at, now)
        and on_board_before(m, proposed_at)
        for m in board
    )


def confirm_rule(
    caller: object,
    *,
    proposer: object,
    proposer_is_party: bool,
    proposed_at: datetime,
    proposal_mail_done: bool,
    board: Sequence[BoardMemberDTO],
    parties: Collection[object],
    now: datetime,
) -> ActorRule:
    """A confirmer is a board member who is neither the proposer nor a party, was on the board
    before the proposal, and confirms only once the first e-mail to the subject went out (or the
    subject has no address): the person hears of it before anyone can end their access (RT-04).
    When nobody else qualifies (a board of one, or the others absent), the proposer confirms
    after 14 days, under the same e-mail rule."""
    member = _member(board, caller)
    if member is None:
        return ActorRule.FORBIDDEN
    if caller != proposer:
        if caller in parties:
            return ActorRule.ACTOR_IS_PARTY
        if not on_board_before(member, proposed_at):
            return ActorRule.BOARD_ROLE_TOO_RECENT
        return ActorRule.OK if proposal_mail_done else ActorRule.NOT_CONFIRMABLE_YET
    if caller in parties and not proposer_is_party:
        return ActorRule.ACTOR_IS_PARTY
    if other_confirmer_exists(proposer, board, parties, now, proposed_at):
        return ActorRule.NOT_CONFIRMABLE_YET
    if now < proposed_at + BOARD_OF_ONE_WAIT or not proposal_mail_done:
        return ActorRule.NOT_CONFIRMABLE_YET
    return ActorRule.OK


def reject_rule(
    caller: object,
    *,
    proposer: object,
    board: Sequence[BoardMemberDTO],
    parties: Collection[object],
) -> ActorRule:
    """Any board member who is neither the proposer (who cancels instead) nor a party."""
    if _member(board, caller) is None or caller == proposer:
        return ActorRule.FORBIDDEN
    return ActorRule.ACTOR_IS_PARTY if caller in parties else ActorRule.OK


def is_board_change(previous_role: BuildingRole, building_role: BuildingRole) -> bool:
    """A role given into or taken out of the board (task 017, RT-04): told to the whole board."""
    return previous_role != building_role and (
        previous_role in BOARD_ROLES or building_role in BOARD_ROLES
    )
