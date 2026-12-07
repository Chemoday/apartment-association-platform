"""Operator commands of module auth (docs/API.md section 7; --json and the exit codes:
docs/CONTRACT.md section 5).

    uv run python -m src.modules.auth create-chairman --email chair@example.com [--force]
        [--print-link] [--json]

It creates a STAFF invitation with CHAIRMAN on behalf of the system and sends it. It refuses when
the building already has an active chairman, unless --force (the only chairman lost their
mailbox). Without mail it warns; --print-link prints the link to this terminal, nowhere else.
`--email -` reads the address from the first line of standard input, so that it shows in no
process list.

    uv run python -m src.modules.auth test-mail [--json]

It sends one test e-mail to every active chairman of the building, and to nobody else.
"""

import argparse
import sys
from collections.abc import Awaitable, Callable
from typing import TextIO

from pydantic import TypeAdapter, ValidationError

from src.core.cli import (
    EXIT_INVALID,
    EXIT_NOT_CONFIGURED,
    EXIT_REFUSED,
    EXIT_UNAVAILABLE,
    Report,
    configure_cli_logging,
    database_of,
    run,
    settings_failed,
)
from src.core.config import Settings, get_settings
from src.core.domain_events import SessionFactory
from src.core.usage import EmailCounter
from src.modules.auth.invitations import InvitationService
from src.modules.auth.mail import AuthMail, mail_allowed, send_auth_email, send_queued_mail
from src.modules.auth.policies import validate_auth_settings
from src.modules.auth.schemas import EmailAddress
from src.modules.property.schemas import BuildingRole
from src.modules.property.service import AudienceService, BuildingService, PeopleService
from src.plugins.registry import PluginRegistry, build_plugin_registry

TEST_MAIL_KIND = "test_mail"


async def create_chairman(
    session_factory: SessionFactory,
    settings: Settings,
    plugins: PluginRegistry,
    *,
    email: str,
    force: bool,
    print_link: bool,
    out: TextIO,
    json_output: bool = False,
) -> int:
    """Returns the exit code."""
    report = Report("create-chairman", json_output=json_output, out=out)
    try:
        canonical = TypeAdapter(EmailAddress).validate_python(email)
    except ValidationError:
        return report.fail(EXIT_INVALID, "--email is not an e-mail address")
    async with session_factory() as session:
        building_ids = await BuildingService(session).building_ids()
        if len(building_ids) != 1:
            return report.fail(EXIT_REFUSED, f"expected one building, found {len(building_ids)}")
        building_id = building_ids[0]
        if await PeopleService(session).active_chairman_count(building_id) and not force:
            return report.fail(
                EXIT_REFUSED, "the building has an active chairman; use --force to recover"
            )
        invitation_id, mail = await InvitationService(session, settings).invite_first_chairman(
            building_id, canonical
        )
        await session.commit()
    report.say(f"invitation {invitation_id} created")
    if plugins.channel("email") is not None and mail_allowed(settings, canonical):
        if await send_auth_email(plugins, settings, mail):
            mail_status = "sent"
            report.say("invitation e-mail sent")
        else:  # refused or unreachable: the reason is in the log, never the address
            mail_status = "failed"
            report.warn("the invitation e-mail could not be sent")
    else:
        mail_status = "not_possible"
        report.warn("no e-mail can go out (no e-mail plugin, or demo mode)")
    result = {"invitation_id": str(invitation_id), "mail": mail_status}
    if print_link:
        report.say(f"link: {mail.link}")
        result["link"] = mail.link
    return report.done(result)


async def test_mail(
    session_factory: SessionFactory,
    settings: Settings,
    plugins: PluginRegistry,
    *,
    out: TextIO,
    json_output: bool = False,
) -> int:
    """One test e-mail to every active chairman (docs/API.md section 7); never to anyone else.
    Returns the exit code."""
    report = Report("test-mail", json_output=json_output, out=out)
    if plugins.channel("email") is None:
        return report.fail(EXIT_NOT_CONFIGURED, "no e-mail plugin is enabled")
    async with session_factory() as session:
        building_ids = await BuildingService(session).building_ids()
        if len(building_ids) != 1:
            return report.fail(EXIT_REFUSED, f"expected one building, found {len(building_ids)}")
        audience = AudienceService(session)
        chairmen = await audience.users_with_roles(building_ids[0], [BuildingRole.CHAIRMAN])
        mails = []
        for chairman in chairmen:
            contact = await audience.get_delivery_contact(chairman.user_id)
            if contact is not None:
                locale = chairman.locale or settings.DEFAULT_LOCALE
                mails.append(
                    AuthMail.single(contact.email, locale, TEST_MAIL_KIND, settings.PUBLIC_BASE_URL)
                )
    if not mails:
        return report.fail(EXIT_REFUSED, "the building has no active chairman with an e-mail")
    # Checked for all before the first send (send_queued_mail checks each again), so that a
    # chairman never gets a test e-mail that another chairman of the same run does not.
    if not all(mail_allowed(settings, mail.email) for mail in mails):
        return report.fail(
            EXIT_NOT_CONFIGURED, "demo mode sends no e-mail to the chairman (AUTH_MAIL_IN_DEMO)"
        )
    outcomes = [await send_queued_mail(plugins, settings, mail) for mail in mails]
    sent = outcomes.count("sent")
    if sent < len(mails):  # the reason is in the log, never the address
        return report.fail(
            EXIT_UNAVAILABLE,
            f"{len(mails) - sent} of {len(mails)} test e-mails could not be sent; "
            "the reason is in the log",
        )
    report.say(f"test e-mail sent to {sent} chairman(s)")
    return report.done({"chairmen": len(mails), "sent": sent})


def _read_email(argument: str, stdin: TextIO) -> str:
    """`-` reads the first line of standard input (the address is then on no command line)."""
    return stdin.readline().strip() if argument == "-" else argument


def main(
    argv: list[str] | None = None,
    session_factory: Callable[[], SessionFactory] | None = None,
    stdin: TextIO | None = None,
) -> int:
    parser = argparse.ArgumentParser(prog="python -m src.modules.auth")
    commands = parser.add_subparsers(dest="command", required=True)
    chairman = commands.add_parser("create-chairman", help="invite the first chairman")
    chairman.add_argument("--email", required=True, help="the address, or - for standard input")
    chairman.add_argument("--force", action="store_true")
    chairman.add_argument("--print-link", action="store_true")
    chairman.add_argument("--json", action="store_true")
    mail_test = commands.add_parser("test-mail", help="a test e-mail to the chairman")
    mail_test.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    try:
        settings = get_settings()
        configure_cli_logging(settings)
        plugins = build_plugin_registry(settings)
        validate_auth_settings(settings, plugins)  # the link needs AUTH_HASH_SECRET
    except Exception:
        return settings_failed(args.command, json_output=args.json)
    factory, database = database_of(session_factory)
    plugins.count_email(EmailCounter(lambda: factory))  # stats/1 counts these e-mails too

    async def with_counts(work: Awaitable[int]) -> int:
        """The command, then the counts of its e-mails, which the loop's end would cancel."""
        try:
            return await work
        finally:
            await plugins.counted()

    if args.command == "test-mail":
        return run(
            "test-mail",
            lambda: with_counts(
                test_mail(factory, settings, plugins, out=sys.stdout, json_output=args.json)
            ),
            json_output=args.json,
            database=database,
        )
    email = _read_email(args.email, stdin or sys.stdin)
    return run(
        "create-chairman",
        lambda: with_counts(
            create_chairman(
                factory,
                settings,
                plugins,
                email=email,
                force=args.force,
                print_link=args.print_link,
                out=sys.stdout,
                json_output=args.json,
            )
        ),
        json_output=args.json,
        database=database,
    )


if __name__ == "__main__":
    sys.exit(main())
