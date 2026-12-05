"""Operator commands that fill a new building (docs/API.md section 1, epic E13 R3).

    uv run python -m src.app.filling building-template --out <file.csv>
        (--from-register [<building code>] | --apartments <N>)
        [--entrances <ranges>] [--meters <types>] [--no-building-meters]
    uv run python -m src.app.filling import-building --file <file.csv> [--dry-run]

Output and logs carry row numbers, counts, apartment numbers, areas and header names (printable
only, shortened), never cell values of persons: the template holds no personal data. Both take
--json (not building-template with --out -), the common format of docs/CONTRACT.md section 5.
"""

import argparse
import asyncio
import sys
from collections.abc import Callable
from pathlib import Path
from typing import BinaryIO, TextIO

from src.app.filling.compare import register_warnings
from src.app.filling.draft import (
    DEFAULT_METERS,
    DraftApartmentRow,
    DraftError,
    LeftOut,
    from_count,
    parse_entrances,
    parse_meters,
    template_rows,
)
from src.app.filling.layout import check_layout
from src.app.filling.register import apartment_draft, register_apartments, register_source
from src.app.filling.service import FillingRefused, filling_target, lay_out
from src.app.filling.template import (
    MAX_FILE_BYTES,
    MAX_SHOWN,
    TemplateError,
    read_template_report,
    shown,
    write_template,
)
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
from src.core.database import transaction
from src.core.domain_events import SessionFactory
from src.modules.property.schemas import ObjectKind
from src.plugins.registry import (
    RegistryBuildingNotFound,
    RegistryUnavailable,
    build_plugin_registry,
)

NO_REGISTER_BLOCK = object()  # the building has no block and no code was given


def _read_capped(path: Path) -> bytes:
    """At most one byte more than a template may have, so a huge file is never loaded."""
    with path.open("rb") as file:
        return file.read(MAX_FILE_BYTES + 1)


def _write_new(path: Path, text: str) -> None:
    """Write a file that must not exist yet (an existing one raises FileExistsError)."""
    with path.open("x", encoding="utf-8", newline="") as file:
        file.write(text)


class _Exit(Exception):
    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


async def _register_draft(
    session, settings: Settings, building_id, country_code: str, code: str | None
) -> tuple[list[DraftApartmentRow], list[LeftOut]]:
    source = await register_source(
        session, build_plugin_registry(settings), building_id, country_code
    )
    provider, block = source.provider, source.block
    if provider is None:
        raise _Exit(EXIT_NOT_CONFIGURED, f"no register provider of {country_code} is enabled")
    if code is not None:
        code = code.strip()
        stored_code = getattr(getattr(block, "source", None), "building_code", None)
        if block is not None and stored_code != code:
            # The operator names another building than the one stored (a wrong pick of the
            # lookup): fetch that one and keep it as the proposal instead of drafting the old.
            block = None
    if block is None:
        if code is None:
            raise _Exit(
                EXIT_INVALID,
                "--from-register needs the register's building code: the building has no "
                "passport block yet (find it with find-building)",
            )
        if not provider.valid_code(code):
            raise _Exit(EXIT_INVALID, "--from-register the building code has the wrong form")
        try:
            block = await source.registry.fetch_for_operator(building_id, provider, code)
        except RegistryBuildingNotFound:
            raise _Exit(
                EXIT_INVALID, "--from-register the register does not know this building"
            ) from None
        except RegistryUnavailable:
            raise _Exit(
                EXIT_UNAVAILABLE, "the register does not answer usably; try again later"
            ) from None
    return apartment_draft(provider, block)


async def building_template(
    session_factory: SessionFactory,
    settings: Settings,
    *,
    out_path: Path | None,
    from_register_code: str | None | object,
    apartments: int | None,
    entrances: str | None,
    meters: str,
    building_meters: bool,
    out: TextIO,
    template_out: TextIO | None = None,
    json_output: bool = False,
) -> int:
    """Returns the exit code (docs/API.md section 1, `building-template`). `out_path` None
    writes the template to `template_out` (`--out -`); the messages always go to `out`."""
    report = Report("building-template", json_output=json_output, out=out)
    try:
        meter_spec = parse_meters(meters)
    except DraftError as error:
        return report.fail(EXIT_INVALID, f"--meters {error}")
    try:
        async with session_factory() as session, transaction(session):
            target = await filling_target(session)
            if out_path is not None and await asyncio.to_thread(out_path.exists):
                raise _Exit(EXIT_REFUSED, f"{out_path} exists already; give another --out")
            if apartments is not None:
                try:
                    draft, left_out = from_count(apartments), []
                except DraftError as error:
                    raise _Exit(EXIT_INVALID, f"--apartments {error}") from None
            else:
                code = None if from_register_code is NO_REGISTER_BLOCK else from_register_code
                draft, left_out = await _register_draft(
                    session, settings, target.building_id, target.country_code, code
                )
                if not draft:
                    raise _Exit(
                        EXIT_REFUSED,
                        "the register lists no apartments for this building: use --apartments <N>",
                    )
            try:
                entrance_of = parse_entrances(entrances, len(draft)) if entrances else None
            except DraftError as error:
                raise _Exit(EXIT_INVALID, f"--entrances {error}") from None
            rows = template_rows(draft, entrance_of, meter_spec, building_meters)
            try:
                if out_path is None:
                    (template_out or sys.stdout).write(write_template(rows))
                else:
                    await asyncio.to_thread(_write_new, out_path, write_template(rows))
            except FileExistsError:
                raise _Exit(
                    EXIT_REFUSED, f"{out_path} exists already; give another --out"
                ) from None
            except OSError as error:
                raise _Exit(
                    EXIT_INVALID,
                    f"--out cannot be written ({error.strerror or 'error'}); inside the backend "
                    "container use --out - and redirect it on the host",
                ) from None
    except FillingRefused as refused:
        return report.fail(EXIT_REFUSED, refused.message)
    except _Exit as stop:
        return report.fail(stop.code, stop.message)
    apartment_rows = sum(1 for row in rows if row.cells.get("apartment"))
    report.say(
        f"template {out_path or '-'} written: {len(draft)} apartments, {len(rows)} meters "
        f"({apartment_rows} apartment, {len(rows) - apartment_rows} building)"
    )
    left = []
    for part in left_out:
        # Register text, never personal data, but shown on a terminal: printable only.
        number = "".join(c if c.isprintable() else "?" for c in part.number or "")
        left.append({"number": number or None, "reason": str(part.reason)})
        report.say(f"left out: part {number or 'without a number'} ({part.reason})")
    return report.done(
        {
            "file": str(out_path) if out_path is not None else "-",
            "apartments": len(draft),
            "apartment_meters": apartment_rows,
            "building_meters": len(rows) - apartment_rows,
            "left_out": left,
        }
    )


async def import_building(
    session_factory: SessionFactory,
    *,
    file_path: Path | None,
    dry_run: bool,
    out: TextIO,
    stdin: BinaryIO | None = None,
    settings: Settings | None = None,
    json_output: bool = False,
) -> int:
    """Returns the exit code (docs/API.md section 1, `import-building`). `file_path` None
    reads the template from `stdin` (`--file -`)."""
    report = Report("import-building", json_output=json_output, out=out)
    try:
        if file_path is None:
            data = await asyncio.to_thread((stdin or sys.stdin.buffer).read, MAX_FILE_BYTES + 1)
        else:
            data = await asyncio.to_thread(_read_capped, file_path)
    except OSError:
        return report.fail(EXIT_INVALID, "--file cannot be read")
    try:
        read = read_template_report(data)
    except TemplateError as error:
        return report.fail(EXIT_INVALID, str(error))
    layout, problems = check_layout(read.rows)
    if problems:
        return report.fail(
            EXIT_INVALID,
            f"{len(problems)} problems, nothing written",
            [problem.message if problem.ref == 0 else str(problem) for problem in problems],
            # On a terminal a problem of the whole file reads as an error of its own.
            text_details=[
                f"error: {problem.message}" if problem.ref == 0 else str(problem)
                for problem in problems
            ],
        )
    warnings = (
        [
            "column(s) ignored: "
            + ", ".join(shown(name) for name in read.ignored_columns[:MAX_SHOWN])
            + (
                f" and {len(read.ignored_columns) - MAX_SHOWN} more"
                if len(read.ignored_columns) > MAX_SHOWN
                else ""
            )
        ]
        if read.ignored_columns
        else []
    )
    try:
        async with session_factory() as session, transaction(session):
            target = await filling_target(session)
            warnings += await _register_check(session, settings or get_settings(), target, layout)
            if not dry_run:
                await lay_out(session, target, layout)
    except FillingRefused as refused:
        return report.fail(EXIT_REFUSED, refused.message)
    for warning in warnings:
        report.warn(warning)
    counts = (
        f"{layout.objects_of(ObjectKind.APARTMENT)} apartments, "
        f"{layout.objects_of(ObjectKind.PARKING)} parking spaces, "
        f"{layout.objects_of(ObjectKind.GARAGE)} garages, "
        f"{layout.apartment_meters} apartment meters, "
        f"{layout.building_meters} building meters, {layout.rounded_areas} areas rounded"
    )
    report.say(f"{'checked' if dry_run else 'imported'}: {counts}")
    return report.done(
        {
            "dry_run": dry_run,
            "apartments": layout.objects_of(ObjectKind.APARTMENT),
            "parking_spaces": layout.objects_of(ObjectKind.PARKING),
            "garages": layout.objects_of(ObjectKind.GARAGE),
            "apartment_meters": layout.apartment_meters,
            "building_meters": layout.building_meters,
            "areas_rounded": layout.rounded_areas,
        }
    )


async def _register_check(session, settings: Settings, target, layout) -> list[str]:
    """Warnings where the file differs from the building's register block, if there is one and
    its provider is enabled; never a call to the register."""
    apartments = await register_apartments(
        session, build_plugin_registry(settings), target.building_id, target.country_code
    )
    return [] if apartments is None else register_warnings(layout, apartments)


def main(
    argv: list[str] | None = None,
    session_factory: Callable[[], SessionFactory] | None = None,
) -> int:
    parser = argparse.ArgumentParser(prog="python -m src.app.filling")
    commands = parser.add_subparsers(dest="command", required=True)
    template = commands.add_parser("building-template", help="write the building template")
    template.add_argument("--out", required=True, help="a new file, or - for standard output")
    source = template.add_mutually_exclusive_group(required=True)
    source.add_argument("--from-register", nargs="?", const=NO_REGISTER_BLOCK, default=None)
    source.add_argument("--apartments", type=int)
    template.add_argument("--entrances")
    template.add_argument("--meters", default=DEFAULT_METERS)
    template.add_argument("--no-building-meters", action="store_true")
    template.add_argument("--json", action="store_true")
    importer = commands.add_parser("import-building", help="lay the building out from a file")
    importer.add_argument("--file", required=True, help="the filled template, or - for stdin")
    importer.add_argument("--dry-run", action="store_true")
    importer.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    if args.command == "building-template" and args.json and args.out == "-":
        # The standard output is the template itself then: no room for the JSON line.
        parser.error("building-template: --json needs --out <file>, not --out -")
    try:
        settings = get_settings()
        configure_cli_logging(settings)
    except Exception:
        # With --out - the standard output is the template: the error goes where the messages go.
        template_on_stdout = args.command == "building-template" and args.out == "-"
        return settings_failed(
            args.command, json_output=args.json, out=sys.stderr if template_on_stdout else None
        )
    factory, database = database_of(session_factory)
    if args.command == "building-template":
        return run(
            "building-template",
            lambda: building_template(
                factory,
                settings,
                out_path=None if args.out == "-" else Path(args.out),
                from_register_code=args.from_register,
                apartments=args.apartments,
                entrances=args.entrances,
                meters=args.meters,
                building_meters=not args.no_building_meters,
                # With --out - the template is the standard output, so the messages move aside.
                out=sys.stderr if args.out == "-" else sys.stdout,
                template_out=sys.stdout,
                json_output=args.json,
            ),
            json_output=args.json,
            database=database,
            out=sys.stderr if args.out == "-" else sys.stdout,
        )
    return run(
        "import-building",
        lambda: import_building(
            factory,
            file_path=None if args.file == "-" else Path(args.file),
            dry_run=args.dry_run,
            out=sys.stdout,
            settings=settings,
            json_output=args.json,
        ),
        json_output=args.json,
        database=database,
    )


if __name__ == "__main__":
    sys.exit(main())
