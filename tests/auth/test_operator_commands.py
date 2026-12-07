# The fixtures of test_invitations are imported and then requested by name: shadowing them
# is what pytest expects, so F811 does not apply to this file.
# ruff: noqa: F811
"""The operator commands of module auth with --json, test-mail and --email - (docs/API.md
section 7, docs/CONTRACT.md section 5, epic E17 H9)."""

import asyncio
import io
import json
from contextlib import asynccontextmanager

import pytest
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.config import Settings
from src.modules.auth import __main__ as commands
from src.modules.property.models import User
from src.plugins.registry import (
    DeliveryResult,
    OutgoingMessage,
    PluginRegistry,
    build_plugin_registry,
)
from tests.auth.test_invitations import (  # noqa: F401 (fixtures used by name)
    SITE,
    World,
    mail_settings,
    unique,
    world,
)
from tests.smtp_server import SmtpServer, free_port


def _factory(session: AsyncSession):
    @asynccontextmanager
    async def factory():
        yield session

    return factory


async def _test_mail(session: AsyncSession, settings: Settings) -> tuple[int, dict]:
    out = io.StringIO()
    code = await commands.test_mail(
        _factory(session), settings, build_plugin_registry(settings), out=out, json_output=True
    )
    [line] = out.getvalue().splitlines()
    return code, json.loads(line)


async def test_the_test_mail_reaches_the_chairman_and_nobody_else(
    world: World, db_session: AsyncSession, mail_settings: Settings, smtp_server: SmtpServer
) -> None:
    code, line = await _test_mail(db_session, mail_settings)

    assert (code, line["result"]) == (0, {"chairmen": 1, "sent": 1})
    assert [message["To"] for message in smtp_server.messages] == [world.chairman.email]
    assert SITE in smtp_server.messages[0].get_content()
    assert world.chairman.email not in json.dumps(line)


async def test_the_test_mail_says_why_it_could_not_go_out(
    world: World, db_session: AsyncSession, mail_settings: Settings, log_capture
) -> None:
    unreachable = Settings(**{**mail_settings.model_dump(), "SMTP_PORT": free_port()})
    code, line = await _test_mail(db_session, unreachable)
    assert (code, line["error"]["code"]) == (3, "UNAVAILABLE")
    assert world.chairman.email not in log_capture.raw

    no_plugin = Settings(**{**mail_settings.model_dump(), "ENABLED_PLUGINS": "common.csv_export"})
    assert (await _test_mail(db_session, no_plugin))[0] == 4

    demo = Settings(
        **{**mail_settings.model_dump(), "DEMO_MODE_ENABLED": True, "AUTH_MAIL_IN_DEMO": False}
    )
    assert (await _test_mail(db_session, demo))[0] == 4

    await db_session.execute(
        update(User).where(User.id == world.chairman.id).values(is_active=False)
    )
    code, line = await _test_mail(db_session, mail_settings)
    assert (code, line["error"]["code"]) == (1, "REFUSED")


async def test_create_chairman_in_json_never_echoes_the_address(
    world: World, db_session: AsyncSession, mail_settings: Settings
) -> None:
    email = unique("new-chair")
    for print_link in (False, True):
        out = io.StringIO()
        code = await commands.create_chairman(
            _factory(db_session), mail_settings, build_plugin_registry(mail_settings),
            email=email, force=True, print_link=print_link, out=out, json_output=True,
        )  # fmt: skip
        [line] = out.getvalue().splitlines()
        result = json.loads(line)["result"]
        assert code == 0 and result["mail"] == "sent" and result["invitation_id"]
        assert ("link" in result) is print_link
        assert email not in line


def test_the_address_can_come_from_standard_input() -> None:
    assert commands._read_email("-", io.StringIO(" chair@example.com \nmore\n")) == (
        "chair@example.com"
    )
    assert commands._read_email("chair@example.com", io.StringIO("ignored\n")) == (
        "chair@example.com"
    )


def test_the_command_line_hands_the_address_and_json_to_the_command(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict] = []

    async def fake(factory, settings, plugins, **options):
        calls.append(options)
        return 0

    monkeypatch.setattr(commands, "create_chairman", fake)
    argv = ["create-chairman", "--email", "-", "--json", "--force"]

    assert commands.main(argv, lambda: None, stdin=io.StringIO("chair@example.com\n")) == 0

    [options] = calls
    assert (options["email"], options["json_output"], options["force"]) == (
        "chair@example.com", True, True,
    )  # fmt: skip


def test_settings_the_commands_cannot_use_are_4_with_a_json_line(
    monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    def refuse(settings, plugins) -> None:
        raise RuntimeError("JWT_SECRET_KEY of at least 32 bytes is required")

    monkeypatch.setattr(commands, "validate_auth_settings", refuse)

    assert commands.main(["test-mail", "--json"], lambda: None) == 4

    captured = capsys.readouterr()
    [line] = captured.out.splitlines()
    assert json.loads(line)["error"]["code"] == "NOT_CONFIGURED"
    assert "JWT_SECRET_KEY" in captured.err and "JWT_SECRET_KEY" not in line


def test_the_commands_count_their_emails_before_they_end(monkeypatch: pytest.MonkeyPatch) -> None:
    """stats/1: an e-mail of an operator command is counted, and the command waits for the count
    (the end of its event loop would cancel it)."""
    counted: list[bool] = []

    async def slow_count(ok: bool) -> None:
        await asyncio.sleep(0)  # still pending when the command returns
        counted.append(ok)

    class Channel:
        name = "email"

        async def send(self, message: OutgoingMessage) -> DeliveryResult:
            return DeliveryResult(ok=True)

    registry = PluginRegistry()
    registry.register_channel(Channel())
    monkeypatch.setattr(commands, "build_plugin_registry", lambda settings: registry)
    monkeypatch.setattr(commands, "validate_auth_settings", lambda settings, plugins: None)
    monkeypatch.setattr(commands, "EmailCounter", lambda session_factory: slow_count)

    async def sends(factory, settings, plugins, **options) -> int:
        channel = plugins.channel("email")
        await channel.send(OutgoingMessage(
            address={"email": "chair@example.com"}, locale="en", event_type="T", subject="s",
            body="b", deep_link="https://example.com",
        ))  # fmt: skip
        return 0

    monkeypatch.setattr(commands, "test_mail", sends)

    assert commands.main(["test-mail"], lambda: None) == 0
    assert counted == [True]
