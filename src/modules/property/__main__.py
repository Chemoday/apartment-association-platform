"""Operator commands of module property (docs/API.md section 1, "The building of a new
installation").

    uv run python -m src.modules.property create-building --name "KÜ Näide 5"
        --address "Näide tn 5, Tallinn" [--registry-code 80123456] [--country EE]
        [--reading-deadline-day 4]

It creates the building of a new installation without the demo seed, so that
`python -m src.modules.auth create-chairman` can invite its first chairman. Every field is checked
before anything is written; it refuses when the installation already has a building.

    uv run python -m src.modules.property find-building --address "Näide tn 5, Tallinn"
        [--country EE]

It asks the register provider of the country for matching buildings and prints one line of JSON
(docs/API.md section 1, "Looking a building up in the register"), for the installer. No database.

Both take --json, the common format of docs/CONTRACT.md section 5, with its exit codes.
"""

import argparse
import json
import sys
from collections.abc import Callable
from typing import TextIO

from pydantic import ValidationError

from src.core.cli import (
    EXIT_INVALID,
    EXIT_NOT_CONFIGURED,
    EXIT_OK,
    EXIT_REFUSED,
    EXIT_UNAVAILABLE,
    Report,
    configure_cli_logging,
    database_of,
    run,
    settings_failed,
)
from src.core.config import Settings, get_settings
from src.core.database import transaction
from src.core.domain_events import SessionFactory
from src.core.exceptions import DomainError
from src.modules.property.schemas import NewBuilding, RegistryLookup
from src.modules.property.service import BuildingService
from src.plugins.registry import RegistryUnavailable, build_plugin_registry

# The command's option for each field, so that an error names what the operator typed.
_OPTION = {
    "name": "--name",
    "address": "--address",
    "country_code": "--country",
    "registry_code": "--registry-code",
    "reading_deadline_day": "--reading-deadline-day",
}


_REFUSALS = {
    "NOT_A_REAL_INSTALLATION": (
        "the installation is not marked as a real one (start the backend once without demo mode "
        "and without the seed)"
    ),
    "BUILDING_EXISTS": "the installation already has a building",
}


def _first_error(error: ValidationError) -> str:
    detail = error.errors()[0]
    field = str(detail["loc"][0]) if detail["loc"] else ""
    message = str(detail["msg"]).removeprefix("Value error, ")
    if not field and message.startswith("registry_code: "):
        field, message = "registry_code", message.removeprefix("registry_code: ")
    return f"{_OPTION.get(field, field)} {message}"


async def create_building(
    session_factory: SessionFactory,
    *,
    name: str,
    address: str,
    country: str,
    registry_code: str | None,
    reading_deadline_day: int | str,
    out: TextIO,
    json_output: bool = False,
) -> int:
    """Returns the exit code."""
    report = Report("create-building", json_output=json_output, out=out)
    try:
        building = NewBuilding(
            name=name,
            address=address,
            country_code=country,
            registry_code=registry_code,
            reading_deadline_day=reading_deadline_day,
        )
    except ValidationError as error:
        return report.fail(EXIT_INVALID, _first_error(error))
    try:
        async with session_factory() as session, transaction(session):
            building_id = await BuildingService(session).create_first_building(building)
    except DomainError as refused:
        return report.fail(EXIT_REFUSED, _REFUSALS[refused.error_code])
    report.say(f"building {building_id} created")
    return report.done({"building_id": str(building_id)})


async def find_building(
    settings: Settings, *, address: str, country: str, out: TextIO, json_output: bool = False
) -> int:
    """Returns the exit code: 0 found (maybe nothing), 2 invalid, 3 unavailable, 4 no provider.
    Without --json it prints its own JSON line, which older installers read."""
    report = Report("find-building", json_output=json_output, out=out)

    def answer(exit_code: int, status: str, message: str = "", found: list | None = None) -> int:
        if not json_output:  # the line of older installers
            line = {"status": status} if found is None else {"status": status, "candidates": found}
            print(json.dumps(line, ensure_ascii=False), file=out)
            return exit_code
        return (
            report.done({"candidates": found})
            if found is not None
            else report.fail(exit_code, message)
        )

    try:
        lookup = RegistryLookup(address=address, country_code=country)
    except ValidationError as error:
        return report.fail(EXIT_INVALID, _first_error(error))
    provider = build_plugin_registry(settings).building_registry(lookup.country_code)
    if provider is None:
        message = f"no register provider of {lookup.country_code}"
        return answer(EXIT_NOT_CONFIGURED, "no_provider", message)
    try:
        candidates = await provider.search(lookup.address)
    except RegistryUnavailable:
        return answer(EXIT_UNAVAILABLE, "unavailable", "the register does not answer usably")
    found = [{"code": c.code, "address": c.address} for c in candidates[:10]]
    return answer(EXIT_OK, "found", found=found)


def main(
    argv: list[str] | None = None,
    session_factory: Callable[[], SessionFactory] | None = None,
) -> int:
    parser = argparse.ArgumentParser(prog="python -m src.modules.property")
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("create-building", help="the building of a new installation")
    create.add_argument("--name", required=True)
    create.add_argument("--address", required=True)
    create.add_argument("--country", default="EE")
    create.add_argument("--registry-code")
    # Read as text: NewBuilding checks it, so its error looks like those of the other fields.
    create.add_argument("--reading-deadline-day", default="4")
    create.add_argument("--json", action="store_true")
    find = commands.add_parser("find-building", help="look a building up in the register")
    find.add_argument("--address", required=True)
    find.add_argument("--country", default="EE")
    find.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        settings = get_settings()
        configure_cli_logging(settings)
    except Exception:
        return settings_failed(args.command, json_output=args.json)

    if args.command == "find-building":
        return run(
            "find-building",
            lambda: find_building(
                settings,
                address=args.address,
                country=args.country,
                out=sys.stdout,
                json_output=args.json,
            ),
            json_output=args.json,
        )

    factory, database = database_of(session_factory)
    return run(
        "create-building",
        lambda: create_building(
            factory,
            name=args.name,
            address=args.address,
            country=args.country,
            registry_code=args.registry_code,
            reading_deadline_day=args.reading_deadline_day,
            out=sys.stdout,
            json_output=args.json,
        ),
        json_output=args.json,
        database=database,
    )


if __name__ == "__main__":
    sys.exit(main())
