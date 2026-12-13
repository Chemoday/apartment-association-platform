"""The texts of BOARD_ROLE_CHANGED (task 017, RT-04): roles only, and its own mandatory line."""

import pytest

from src.modules.notifications.messages import compose, default_catalog, email_text
from src.modules.notifications.schemas import NotificationEventType as E

PARAMS = {"user_id": "00000000-0000-0000-0000-000000000001", "previous_role": "USER",
          "building_role": "BOARD"}  # fmt: skip


@pytest.mark.parametrize("locale", ["en", "ru", "et"])
def test_the_board_role_notice_names_the_roles_in_the_language(locale: str) -> None:
    message = compose(
        E.BOARD_ROLE_CHANGED, locale, PARAMS, site_url="https://x.example", timezone="UTC"
    )

    catalog = default_catalog()
    assert catalog.render("role.BOARD", locale) in message.text
    assert catalog.render("role.USER", locale) in message.text
    assert "00000000" not in message.text and "00000000" not in message.subject


def test_its_email_says_changes_of_the_board_cannot_be_switched_off() -> None:
    text = email_text(E.BOARD_ROLE_CHANGED, "en", "body", unsubscribe_link=None)

    assert text.endswith("Changes of the board cannot be turned off in the settings.")
    assert "Emergency" not in text
