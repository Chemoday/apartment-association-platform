"""The statistics of an installation (docs/API.md section 17;
--json and the exit codes: docs/CONTRACT.md section 5).

    uv run python -m src.app.stats [--json]

Read-only. Counts only: no name, address, apartment number, text or id, in the text and in the
JSON alike.
"""

import argparse
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any, TextIO

from src.app.stats import collect_stats
from src.core.cli import Report, configure_cli_logging, database_of, run, settings_failed
from src.core.config import Settings, get_settings
from src.core.domain_events import SessionFactory
from src.modules.files.service import LocalDisk

COMMAND = "stats"


def _lines(stats: dict[str, Any]) -> list[str]:
    """The numbers as text for a person: one `name: value` line per number."""
    lines = [f"computed at {stats['computed_at']}"]

    def walk(prefix: str, value: Any) -> None:
        if isinstance(value, dict):
            for key, inner in value.items():
                walk(f"{prefix}.{key}" if prefix else key, inner)
        else:
            lines.append(f"{prefix}: {'none' if value is None else value}")

    for key in ("database", "files", "accounts", "limits", "last_24_hours"):
        walk(key, stats[key])
    for month in stats["months"]:
        walk(month["month"], {key: value for key, value in month.items() if key != "month"})
    return lines


async def show_stats(
    session_factory: SessionFactory,
    settings: Settings,
    *,
    out: TextIO,
    json_output: bool = False,
) -> int:
    """Returns the exit code."""
    report = Report(COMMAND, json_output=json_output, out=out)
    stats = await collect_stats(session_factory, settings, LocalDisk(Path(settings.FILES_DIR)))
    for line in _lines(stats):
        report.say(line)
    return report.done(stats)


def main(
    argv: list[str] | None = None,
    session_factory: Callable[[], SessionFactory] | None = None,
) -> int:
    parser = argparse.ArgumentParser(prog="python -m src.app.stats")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        settings = get_settings()
        configure_cli_logging(settings)
    except Exception:
        return settings_failed(COMMAND, json_output=args.json)
    factory, database = database_of(session_factory)
    return run(
        COMMAND,
        lambda: show_stats(factory, settings, out=sys.stdout, json_output=args.json),
        json_output=args.json,
        database=database,
    )


if __name__ == "__main__":
    sys.exit(main())
