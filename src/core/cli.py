"""The common frame of the operator commands (docs/CONTRACT.md section 5, epic E17 H9).

Every command keeps its text for a person; with `--json` the standard output holds exactly one
line instead, an object of `operator-command/1`. The exit codes are the same for every command.
Neither the text nor the JSON carries personal data, and the logs go to standard error.
"""

import asyncio
import json
import sys
import traceback
from collections.abc import Awaitable, Callable
from typing import Any, TextIO

from sqlalchemy.ext.asyncio import AsyncEngine

from src.core.config import Settings
from src.core.database import DatabaseUnreachable, connect_waiting
from src.core.domain_events import SessionFactory
from src.core.exit_codes import (
    EXIT_DATABASE_UNREACHABLE,
    EXIT_FAILED,
    EXIT_INVALID,
    EXIT_NOT_CONFIGURED,
    EXIT_OK,
    EXIT_REFUSED,
    EXIT_UNAVAILABLE,
)
from src.core.telemetry import configure_logging

SCHEMA = "operator-command/1"

__all__ = [
    "EXIT_FAILED",
    "EXIT_INVALID",
    "EXIT_NOT_CONFIGURED",
    "EXIT_OK",
    "EXIT_REFUSED",
    "EXIT_UNAVAILABLE",
    "Report",
    "configure_cli_logging",
    "database_of",
    "run",
    "settings_failed",
]

ERROR_CODES = {
    EXIT_REFUSED: "REFUSED",
    EXIT_INVALID: "INVALID_INPUT",
    EXIT_UNAVAILABLE: "UNAVAILABLE",
    EXIT_NOT_CONFIGURED: "NOT_CONFIGURED",
    EXIT_FAILED: "FAILED",
    EXIT_DATABASE_UNREACHABLE: "DATABASE_UNREACHABLE",
}

# Shorter than the start-up's wait: an operator, or a tool, is waiting at the terminal.
DATABASE_WAIT_SECONDS = 10.0
DATABASE_RETRY_SECONDS = 1.0


class Report:
    """What one command says: lines for a person, or with `json_output` one JSON line at the
    end. A command calls `say` and `warn` on the way and ends with `done` or `fail`, whose
    return value is its exit code."""

    def __init__(self, command: str, *, json_output: bool, out: TextIO) -> None:
        self.command = command
        self.json_output = json_output
        self.out = out
        self.warnings: list[str] = []

    def say(self, text: str) -> None:
        if not self.json_output:
            print(text, file=self.out)

    def warn(self, text: str) -> None:
        self.warnings.append(text)
        self.say(f"warning: {text}")

    def done(self, result: dict[str, Any]) -> int:
        self._emit(EXIT_OK, result, None)
        return EXIT_OK

    def fail(
        self,
        exit_code: int,
        message: str,
        details: list[str] | None = None,
        *,
        text_details: list[str] | None = None,
    ) -> int:
        """`details` go into the JSON; the text shows `text_details` instead when given (the
        same problems, worded for a terminal)."""
        if not self.json_output:
            for line in (details if text_details is None else text_details) or []:
                print(line, file=self.out)
            print(f"error: {message}", file=self.out)
        error: dict[str, Any] = {"code": ERROR_CODES[exit_code], "message": message}
        if details is not None:
            error["details"] = details
        self._emit(exit_code, None, error)
        return exit_code

    def _emit(self, exit_code: int, result: dict[str, Any] | None, error: dict | None) -> None:
        if not self.json_output:
            return
        line = {
            "schema": SCHEMA,
            "command": self.command,
            "ok": exit_code == EXIT_OK,
            "exit_code": exit_code,
            "result": result,
            "warnings": self.warnings,
            "error": error,
        }
        print(json.dumps(line, ensure_ascii=False, sort_keys=True), file=self.out)


def configure_cli_logging(settings: Settings) -> None:
    """Logs of the commands go to standard error, never standard output: there the output is
    the JSON line, or a template written with `--out -`, and a log line would break it."""
    configure_logging(level=settings.LOG_LEVEL, json_logs=settings.LOG_JSON, stream=sys.stderr)


def database_of(
    make_factory: Callable[[], SessionFactory] | None,
) -> tuple[SessionFactory, AsyncEngine | None]:
    """The sessions of a command and the engine `run` checks first; a test hands in its own
    factory and no engine, so nothing connects twice."""
    if make_factory is not None:
        return make_factory(), None
    from src.core.database import async_session_factory, engine

    return async_session_factory, engine


def settings_failed(command: str, *, json_output: bool, out: TextIO | None = None) -> int:
    """The settings of the installation cannot be read or are incomplete: exit code 4, the
    reason on standard error (it may quote a setting, so never in the JSON)."""
    traceback.print_exc(file=sys.stderr)
    report = Report(command, json_output=json_output, out=out or sys.stdout)
    return report.fail(
        EXIT_NOT_CONFIGURED, "the settings are invalid or incomplete; see standard error"
    )


def run(
    command: str,
    work: Callable[[], Awaitable[int]],
    *,
    json_output: bool,
    database: AsyncEngine | None = None,
    out: TextIO | None = None,
) -> int:
    """Run one command to its exit code. With `database`, a connection is tried first, so that
    a database that is down is exit code 12 and not a traceback. An error the command did not
    expect is exit code 5, its traceback on standard error."""
    report = Report(command, json_output=json_output, out=out or sys.stdout)

    async def checked() -> int:
        if database is not None:
            connection = await connect_waiting(
                database, DATABASE_WAIT_SECONDS, interval_seconds=DATABASE_RETRY_SECONDS
            )
            await connection.close()
        return await work()

    try:
        return asyncio.run(checked())
    except DatabaseUnreachable:
        return report.fail(EXIT_DATABASE_UNREACHABLE, "the database cannot be reached")
    except Exception:
        traceback.print_exc(file=sys.stderr)
        return report.fail(
            EXIT_FAILED, "the command failed unexpectedly; the traceback is on standard error"
        )
