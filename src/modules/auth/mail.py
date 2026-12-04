"""E-mails of module auth (docs/ARCHITECTURE.md 4.5).

Sent through the e-mail plugin directly, not through notifications: signing in must not depend on
NOTIFICATIONS_ENABLED, and a token must never be stored in a delivery row. They are transactional
and carry no unsubscribe link. The texts come from src/modules/auth/messages.csv.
"""

import asyncio
from dataclasses import dataclass
from functools import cache
from pathlib import Path

import structlog

from src.core.config import Settings
from src.core.messages import MessageCatalog
from src.modules.auth.policies import INVITATION_SEND_TIMEOUT, demo_mail_allowed
from src.modules.property.schemas import Locale, ObjectRef
from src.plugins.registry import OutgoingMessage, PluginRegistry

CATALOG_FILE = Path(__file__).with_name("messages.csv")
EMAIL_CHANNEL = "email"
# An e-mail in several languages: the blocks of its text, and its subjects.
LANGUAGE_SEPARATOR = "\n\n---\n\n"
SUBJECT_JOINER = " / "
logger = structlog.get_logger(__name__)


@cache
def auth_catalog() -> MessageCatalog:
    return MessageCatalog.from_csv(CATALOG_FILE, [locale.value for locale in Locale])


def mail_allowed(settings: Settings, email: str) -> bool:
    """Demo mode sends login e-mails only with AUTH_MAIL_IN_DEMO (anyone can act as anyone)."""
    if not settings.DEMO_MODE_ENABLED:
        return True
    return settings.AUTH_MAIL_IN_DEMO and demo_mail_allowed(email, settings.AUTH_DEMO_MAIL_DOMAINS)


@dataclass(frozen=True)
class AuthMail:
    """One login e-mail waiting to be sent after its transaction committed. It holds a plain
    token inside `link`, so it lives only in memory and never prints its contents.

    `texts` maps each language of the e-mail, in order, to the values of its placeholders; the
    first is the e-mail's own language. Only an invitation has more than one (docs/API.md 7)."""

    email: str
    kind: str
    link: str
    texts: dict[str, dict[str, str]]

    @classmethod
    def single(cls, email: str, locale: str, kind: str, link: str) -> "AuthMail":
        """A login e-mail in one language, without other placeholders."""
        return cls(email=email, kind=kind, link=link, texts={locale: {}})

    @property
    def locale(self) -> str:
        return next(iter(self.texts))

    def __repr__(self) -> str:
        return f"AuthMail(kind={self.kind!r}, email=***, link=***)"

    __str__ = __repr__


async def send_auth_email(plugins: PluginRegistry, settings: Settings, mail: AuthMail) -> bool:
    """Send one login e-mail; True when it went out. `mail.kind` names its texts in the catalog,
    each language of `mail.texts` gets a block of the text with its own values (an invitation,
    docs/API.md section 7).

    The address, the link and the texts never reach a log line: only the kind and the error code.
    """
    channel = plugins.channel(EMAIL_CHANNEL)
    if channel is None:
        logger.warning("auth_mail_unavailable", kind=mail.kind)
        return False
    try:
        catalog = auth_catalog()
        message = OutgoingMessage(
            address={"email": mail.email},
            locale=mail.locale,
            event_type=f"AUTH_{mail.kind.upper()}",
            subject=SUBJECT_JOINER.join(
                catalog.render(f"{mail.kind}.subject", locale) for locale in mail.texts
            ),
            body=LANGUAGE_SEPARATOR.join(
                catalog.render(f"{mail.kind}.text", locale, link=mail.link, **values)
                for locale, values in mail.texts.items()
            ),
            footer=catalog.render("footer", mail.locale, site_url=settings.PUBLIC_BASE_URL),
            deep_link=mail.link,
        )
        result = await channel.send(message)
    except Exception:  # a plugin bug must not turn into a 500 of an already answered request
        logger.exception("auth_mail_failed", kind=mail.kind)
        return False
    if not result.ok:
        logger.warning("auth_mail_failed", kind=mail.kind, error_code=result.error_code)
    return result.ok


async def send_queued_mail(plugins: PluginRegistry, settings: Settings, mail: AuthMail) -> str:
    """The send of a queued e-mail (invitations, epic E16 access e-mails): 'sent'; 'failed'
    (refused or unreachable: counts toward the retries); or, without any working e-mail,
    'not_allowed' (demo mode without AUTH_MAIL_IN_DEMO) and 'no_channel' (no e-mail plugin),
    which wait and never count as a broken mail server."""
    if not mail_allowed(settings, mail.email):
        return "not_allowed"
    if plugins.channel(EMAIL_CHANNEL) is None:
        return "no_channel"
    try:
        async with asyncio.timeout(INVITATION_SEND_TIMEOUT.total_seconds()):
            ok = await send_auth_email(plugins, settings, mail)
    except TimeoutError:
        ok = False
    return "sent" if ok else "failed"


def invitation_target(
    locale: str, kind: str, place: ObjectRef | None, building_role: str | None
) -> str:
    """ "as the owner of apartment 14", "of garage 12", "as a board member" … in the
    recipient's language; each kind of object has a sentence of its own."""
    key = building_role.lower() if kind == "STAFF" and building_role else kind.lower()
    catalog = auth_catalog()
    return catalog.render(
        catalog.key_for_kind(f"invitation.target.{key}", place.kind if place else None),
        locale,
        apartment=place.number if place else None,
    )


async def send_auth_mails(
    plugins: PluginRegistry, settings: Settings, mails: list[AuthMail]
) -> None:
    """Send each mail the demo-mode rule allows (detached work, after the commit)."""
    for mail in mails:
        if not mail_allowed(settings, mail.email):
            continue
        await send_auth_email(plugins, settings, mail)
