"""Texts of messages sent outside the app (pure functions; docs/ARCHITECTURE.md 3.2).

Two kinds (owner decision, E1 section 5):
- custom: an emergency is the post's title and body exactly as the board wrote them;
- system: every other text comes from messages.csv (`key,en,ru,et`), in the delivery's locale,
  with English when a cell is empty. The chairman cannot change them.

The catalog format and its loader live in src/core/messages.py (shared with module auth).
"""

__all__ = [
    "TEXTS",
    "MessageCatalog",
    "MessageCatalogError",
    "compose",
    "default_catalog",
    "email_text",
    "placeholders",
]

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, datetime
from functools import cache
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from src.core.messages import MessageCatalog, MessageCatalogError, placeholders
from src.modules.notifications.schemas import NotificationEventType
from src.modules.property.schemas import Locale
from src.plugins.registry import SIGNATURE_SEPARATOR

CATALOG_FILE = Path(__file__).with_name("messages.csv")
LOCALES = tuple(locale.value for locale in Locale)


@cache
def default_catalog() -> MessageCatalog:
    return MessageCatalog.from_csv(CATALOG_FILE, LOCALES)


@dataclass(frozen=True)
class RenderedMessage:
    subject: str
    text: str
    footer: str

    @property
    def body(self) -> str:
        """The text and the footer, as e-mail and Telegram show them."""
        return f"{self.text}{SIGNATURE_SEPARATOR}{self.footer}"


def _target(catalog: MessageCatalog, locale: str, params: Mapping[str, Any]) -> str:
    scope = params.get("target_scope") or "ALL_BUILDING"
    kinds = params.get("target_kinds") or []
    if scope == "KINDS" and kinds:  # "parking spaces and garages", in the order of kinds
        names = [catalog.render(f"kind.{kind}.plural", locale) for kind in kinds]
        conjunction = catalog.render("list.and", locale)
        return f" {conjunction} ".join(
            [", ".join(names[:-1]), names[-1]] if len(names) > 1 else names
        )
    return catalog.render(f"target.{scope}", locale, entrance=params.get("target_entrance"))


def _local_date(value: str, timezone: str) -> str:
    return datetime.fromisoformat(value).astimezone(ZoneInfo(timezone)).strftime("%d.%m.%Y")


def _short_date(value: str) -> str:
    """A calendar date (YYYY-MM-DD) as the texts write it."""
    return date.fromisoformat(value).strftime("%d.%m.%Y")


def _issue_location(catalog: MessageCatalog, locale: str, entrance: object) -> str:
    if entrance is None:
        return catalog.render("issue.location.OUTSIDE", locale)
    return catalog.render("target.ENTRANCE", locale, entrance=entrance)


@dataclass(frozen=True)
class _TextContext:
    """What a text function reads: the event's params, the language and the catalog."""

    event_type: NotificationEventType
    locale: str
    params: Mapping[str, Any]
    timezone: str
    title: str
    body: str
    catalog: MessageCatalog

    def render(self, key: str, **values: object) -> str:
        return self.catalog.render(key, self.locale, **values)

    def subject(self, **values: object) -> str:
        return self.render(f"subject.{self.event_type.value}", **values)

    def of_kind(self, key: str) -> str:
        """A sentence that names an object has a variant per kind; params stored before epic
        E14 carry no kind and mean an apartment."""
        return self.catalog.key_for_kind(key, self.params.get("apartment_kind"))

    def target(self) -> str:
        return _target(self.catalog, self.locale, self.params)

    def local_date(self, name: str) -> str:
        return _local_date(self.params[name], self.timezone)


def _emergency_published(t: _TextContext) -> tuple[str, str]:
    affected = t.render("line.affected", target=t.target())
    return t.subject(title=t.title), f"{t.body}\n\n{affected}"


def _emergency_resolved(t: _TextContext) -> tuple[str, str]:
    affected = t.render("line.affected", target=t.target())
    resolved = t.render("text.EMERGENCY_RESOLVED", title=t.title)
    return t.subject(title=t.title), f"{resolved}\n\n{affected}"


def _reading_deadline(t: _TextContext) -> tuple[str, str]:
    period_code = t.params["period_code"]
    text = t.render(
        "text.READING_DEADLINE", period_code=period_code, due_date=t.local_date("due_date")
    )
    return t.subject(period_code=period_code), text


def _period_review(t: _TextContext) -> tuple[str, str]:
    period_code = t.params["period_code"]
    return t.subject(period_code=period_code), t.render(
        "text.PERIOD_REVIEW", period_code=period_code
    )


def _apartment_message(t: _TextContext) -> tuple[str, str]:
    # Who wrote decides the wording; the message itself never leaves the app.
    key = "FROM_BOARD" if t.params.get("from_board") else "FROM_RESIDENT"
    return (
        t.render(t.of_kind(f"subject.APARTMENT_MESSAGE.{key}")),
        t.render(t.of_kind(f"text.APARTMENT_MESSAGE.{key}")),
    )


def _apartment_message_to_board(t: _TextContext) -> tuple[str, str]:
    number = t.params["apartment_number"]
    return (
        t.render(t.of_kind(f"subject.{t.event_type.value}"), apartment_number=number),
        t.render(t.of_kind("text.APARTMENT_MESSAGE_TO_BOARD"), apartment_number=number),
    )


def _poll_opened(t: _TextContext) -> tuple[str, str]:
    # No title and no questions, only the local deadline.
    return t.subject(), t.render("text.POLL_OPENED", closes_at=t.local_date("closes_at"))


def _maintenance_due(t: _TextContext) -> tuple[str, str]:
    # The board's own task title, to the board only.
    values = {"title": t.params["title"], "due_date": _short_date(t.params["due_date"])}
    if t.params.get("overdue"):
        number = t.params.get("reminder_number", 0)
        text = t.render("text.MAINTENANCE_DUE.OVERDUE", number=number, **values)
    else:
        text = t.render("text.MAINTENANCE_DUE", **values)
    return t.subject(**values), text


def _storage_almost_full(t: _TextContext) -> tuple[str, str]:
    used = t.params["used_percent"]
    return t.subject(used_percent=used), t.render("text.STORAGE_ALMOST_FULL", used_percent=used)


def _energy_certificate_expiring(t: _TextContext) -> tuple[str, str]:
    values = {"valid_until": _short_date(t.params["valid_until"])}
    days_left = int(t.params["days_left"])
    if days_left < 0:
        text = t.render("text.ENERGY_CERTIFICATE_EXPIRING.EXPIRED", **values)
    elif days_left == 0:
        text = t.render("text.ENERGY_CERTIFICATE_EXPIRING.TODAY", **values)
    else:
        text = t.render(
            "text.ENERGY_CERTIFICATE_EXPIRING", days_left=t.params["days_left"], **values
        )
    return t.subject(**values), text


def _join_request_submitted(t: _TextContext) -> tuple[str, str]:
    # The apartment only, never who asked.
    values = {"apartment": str(t.params["apartment_number"])}
    return (
        t.render(t.of_kind(f"subject.{t.event_type.value}"), **values),
        t.render(t.of_kind("text.JOIN_REQUEST_SUBMITTED"), **values),
    )


def _board_role_changed(t: _TextContext) -> tuple[str, str]:
    # The roles only, never who: the membership log on the site names it for the board.
    values = {
        "previous": t.render(f"role.{t.params['previous_role']}"),
        "role": t.render(f"role.{t.params['building_role']}"),
    }
    return t.subject(), t.render("text.BOARD_ROLE_CHANGED", **values)


def _notice_published(t: _TextContext) -> tuple[str, str]:
    # Only that there is a notice, never its text.
    return t.subject(), t.render("text.NOTICE_PUBLISHED")


def _issue(t: _TextContext) -> tuple[str, str]:
    # The category, the location and the status, never what a resident wrote.
    where = {
        "category": t.render(f"issue.category.{t.params['category']}"),
        "location": _issue_location(t.catalog, t.locale, t.params.get("entrance")),
    }
    if t.event_type != NotificationEventType.ISSUE_STATUS_CHANGED:
        text = t.render(f"text.{t.event_type.value}", **where)
    elif t.params.get("merged"):
        text = t.render("text.ISSUE_STATUS_CHANGED.MERGED", **where)
    else:
        status = t.render(f"issue.status.{t.params['status']}")
        text = t.render("text.ISSUE_STATUS_CHANGED", status=status, **where)
    return t.subject(**where), text


_E = NotificationEventType
# The subject and the text of every event type (tests/notifications/test_messages.py checks that
# none is missing, so a new type cannot fall into another one's wording).
TEXTS: dict[NotificationEventType, Callable[[_TextContext], tuple[str, str]]] = {
    _E.EMERGENCY_PUBLISHED: _emergency_published,
    _E.EMERGENCY_RESOLVED: _emergency_resolved,
    _E.READING_DEADLINE: _reading_deadline,
    _E.PERIOD_REVIEW: _period_review,
    _E.APARTMENT_MESSAGE: _apartment_message,
    _E.APARTMENT_MESSAGE_TO_BOARD: _apartment_message_to_board,
    _E.POLL_OPENED: _poll_opened,
    _E.ISSUE_REPORTED: _issue,
    _E.ISSUE_URGENT: _issue,
    _E.ISSUE_STATUS_CHANGED: _issue,
    _E.MAINTENANCE_DUE: _maintenance_due,
    _E.NOTICE_PUBLISHED: _notice_published,
    _E.STORAGE_ALMOST_FULL: _storage_almost_full,
    _E.ENERGY_CERTIFICATE_EXPIRING: _energy_certificate_expiring,
    _E.JOIN_REQUEST_SUBMITTED: _join_request_submitted,
    _E.BOARD_ROLE_CHANGED: _board_role_changed,
}

_MANDATORY_LINES = {
    _E.ISSUE_URGENT: "line.mandatory.ISSUE_URGENT",
    _E.BOARD_ROLE_CHANGED: "line.mandatory.BOARD_ROLE_CHANGED",
}


def compose(
    event_type: NotificationEventType,
    locale: str,
    params: Mapping[str, Any],
    *,
    site_url: str,
    timezone: str,
    title: str = "",
    body: str = "",
    catalog: MessageCatalog | None = None,
) -> RenderedMessage:
    """Subject and plain-text body of one external message.

    `title` and `body` are the emergency's own text (EMERGENCY_* only); everything else comes
    from the catalog. Every message ends with the footer that links to the site.
    """
    catalog = catalog or default_catalog()
    texts = _TextContext(event_type, locale, params, timezone, title, body, catalog)
    subject, text = TEXTS[event_type](texts)
    footer = catalog.render("footer", locale, site_url=site_url)
    # A subject is one line: a title may contain line breaks (also U+2028), which a mail header
    # cannot carry, and the mandatory alert must not fail because of them.
    subject = " ".join(subject.split())
    return RenderedMessage(subject=subject, text=text, footer=footer)


def email_text(
    event_type: NotificationEventType,
    locale: str,
    text: str,
    *,
    unsubscribe_link: str | None,
    catalog: MessageCatalog | None = None,
) -> str:
    """The text of an e-mail (N8): a non-mandatory one ends with its unsubscribe link, an
    emergency with the note that alerts cannot be switched off."""
    catalog = catalog or default_catalog()
    if unsubscribe_link is None:
        # A mandatory event says so in its own words; an emergency is the plain line.
        key = _MANDATORY_LINES.get(event_type, "line.mandatory")
        return f"{text}\n\n{catalog.render(key, locale)}"
    return f"{text}\n\n{catalog.render('line.unsubscribe', locale, link=unsubscribe_link)}"
