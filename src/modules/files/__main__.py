"""Operator commands of module files (docs/API.md section 12; --json and the exit codes:
docs/CONTRACT.md section 5).

    uv run python -m src.modules.files erase-deleted [--json]

It erases at once every file already deleted, which otherwise uses the disk for 14 days more
(docs/API.md section 12, "Deleted files"): blob first, then its row, under the janitor's lock.
It refuses while the installation is read-only; when the janitor is running, it erases what it
can and asks to run it again.
"""

import argparse
import sys
from collections.abc import Callable
from pathlib import Path
from typing import TextIO

from src.core.cli import (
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
from src.modules.files.service import LocalDisk, WritesPausedError, erase_deleted


async def erase_deleted_files(
    session_factory: SessionFactory, settings: Settings, *, out: TextIO, json_output: bool = False
) -> int:
    """Returns the exit code."""
    report = Report("erase-deleted", json_output=json_output, out=out)
    try:
        erased, complete = await erase_deleted(session_factory, LocalDisk(Path(settings.FILES_DIR)))
    except WritesPausedError as paused:
        return report.fail(
            EXIT_REFUSED, f"the installation is read-only; {paused.erased} deleted files erased"
        )
    if not complete:
        return report.fail(
            EXIT_UNAVAILABLE,
            f"the janitor is running; {erased} deleted files erased, run the command again",
        )
    report.say(f"{erased} deleted files erased")
    return report.done({"erased": erased})


def main(
    argv: list[str] | None = None, session_factory: Callable[[], SessionFactory] | None = None
) -> int:
    parser = argparse.ArgumentParser(prog="python -m src.modules.files")
    commands = parser.add_subparsers(dest="command", required=True)
    erase = commands.add_parser("erase-deleted", help="erase the deleted files now")
    erase.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    try:
        settings = get_settings()
        configure_cli_logging(settings)
    except Exception:
        return settings_failed(args.command, json_output=args.json)
    factory, database = database_of(session_factory)
    return run(
        "erase-deleted",
        lambda: erase_deleted_files(factory, settings, out=sys.stdout, json_output=args.json),
        json_output=args.json,
        database=database,
    )


if __name__ == "__main__":
    sys.exit(main())
